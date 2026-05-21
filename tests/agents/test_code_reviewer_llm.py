"""Phase 2d: CodeReviewer `_act_llm` 单元测试。

覆盖：
  1) happy path：LLM 返回合法 JSON → review_report.md 结构正确，verdict=PASS
  2) FAIL 分支：contract_alignment=FAIL → verdict=FAIL，报告里记录 FAIL
  3) 上游无源码：降级 Stub（不调 LLM，不阻塞 pipeline）
  4) fallback=stub：LLM 抛错 → 回退 Stub，仍产出 review_report.md
  5) findings 渲染：high/medium 条目出现在表格中，snippet 带代码块
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from harness.agents import build_agent
from harness.agents.base import AgentContext
from harness.contracts.hemcp import HEMessage
from harness.contracts.loader import load_all
from harness.llm import client as llm_client_mod
from harness.llm.config import reset_config
from harness.storage import db as db_mod
from harness.storage import repo
from harness.storage.models import LLMCall


# ── Fixtures ────────────────────────────────────────────────
@pytest.fixture()
def temp_env(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "harness.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(tmp_path / "artifacts"))
    monkeypatch.setenv("HARNESS_LLM_AGENT_CODEREVIEWER", "on")
    db_mod.reset_engine()
    db_mod.init_db()
    reset_config()
    llm_client_mod.reset_default_client()
    yield tmp_path
    db_mod.reset_engine()
    reset_config()
    llm_client_mod.reset_default_client()


@pytest.fixture()
def reviewer_ctx(temp_env, tmp_path):
    task_id = "019df400-0000-0000-0000-000000000001"
    repo.create_task(task_id, "Add hello() returning greeting=Hello World")
    loaded = load_all()
    contract = loaded.contracts["code_reviewer"]
    agent = build_agent("CodeReviewer", contract)
    ctx = AgentContext(
        task_id=task_id,
        gate="G5_Review",
        artifacts_root=tmp_path / "artifacts",
        contract=contract,
    )
    ctx.task_dir.mkdir(parents=True, exist_ok=True)
    (ctx.task_dir / "taskcard.json").write_text(
        json.dumps({"title": "Hello World CLI"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (ctx.task_dir / "spec.md").write_text(
        "# Spec\n\n## §4\n\n### FR-01-hello\n\n"
        "```yaml\ncontract:\n  fr_id: FR-01-hello\n"
        "  endpoint: POST /api/v1/hello\n"
        "  output:\n    greeting: string/required\n"
        "  postconditions:\n  - 响应体 output.greeting 等于 'Hello World'\n"
        "  errors: [E_VALIDATION_ERROR]\n```\n",
        encoding="utf-8",
    )
    (ctx.task_dir / "interfaces.yaml").write_text(
        "version: 1\nendpoints:\n  - fr_id: FR-01-hello\n    method: POST\n"
        "    path: /api/v1/hello\n    response: {greeting: string}\n",
        encoding="utf-8",
    )
    (ctx.task_dir / "CHANGES.md").write_text(
        "# CHANGES\n- 新增 hello() 返回 {'greeting': 'Hello World'}\n",
        encoding="utf-8",
    )
    (ctx.task_dir / "impl_plan.md").write_text(
        "# Implementation Plan\n## 技术栈\n- Python 3.11 stdlib\n",
        encoding="utf-8",
    )
    (ctx.task_dir / "src").mkdir(parents=True, exist_ok=True)
    (ctx.task_dir / "src" / f"{task_id}_hello.py").write_text(
        '"""FR-01-hello impl."""\n\n\n'
        "def hello(name: str) -> dict[str, str]:\n"
        '    return {"greeting": "Hello World"}\n',
        encoding="utf-8",
    )
    msg = HEMessage(
        **{"from": "Orchestrator"},
        to="CodeReviewer",
        gate="G5_Review",
        intent="review_code",
        payload={},
    )
    return agent, ctx, msg


# ── helpers ─────────────────────────────────────────────────
def _fake_fn(payload: dict[str, Any], *, tokens_in: int = 600, tokens_out: int = 200):
    def _fn(**kwargs):
        return {
            "choices": [{"message": {"content": json.dumps(payload)}}],
            "usage": {
                "prompt_tokens": tokens_in,
                "completion_tokens": tokens_out,
                "total_tokens": tokens_in + tokens_out,
            },
        }

    return _fn


def _inject_completion(fn):
    client = llm_client_mod.get_default_client()
    client._completion_fn = fn


def _pass_payload(**overrides) -> dict[str, Any]:
    base = {
        "verdict": "PASS",
        "summary": "代码与 spec 的 contract 块自洽，返回值正确。",
        "findings": [],
        "contract_alignment": "PASS",
        "readability": "PASS",
        "testability": "PASS",
    }
    base.update(overrides)
    return base


# ── 用例 ────────────────────────────────────────────────────
def test_code_reviewer_llm_happy_path(reviewer_ctx):
    agent, ctx, msg = reviewer_ctx
    _inject_completion(_fake_fn(_pass_payload(), tokens_in=650, tokens_out=180))

    result = agent.run(msg, ctx)

    assert result.status == "ok"
    assert result.verdict == "PASS"
    paths = {a.path for a in result.artifacts}
    assert paths == {"review_report.md"}

    report = (ctx.task_dir / "review_report.md").read_text("utf-8")
    assert "verdict: PASS" in report
    assert "契约一致性 (contract_alignment) | PASS" in report
    assert "可读性 (readability) | PASS" in report
    assert "可测试性 (testability) | PASS" in report
    assert "（空）—— 未检出问题" in report

    # 计费
    from sqlmodel import select

    with db_mod.session_scope() as s:
        rows = list(s.exec(select(LLMCall).where(LLMCall.task_id == ctx.task_id)).all())
    assert len(rows) == 1
    assert rows[0].agent == "CodeReviewer"
    assert rows[0].gate == "G5_Review"
    assert rows[0].tokens_in == 650
    assert rows[0].usd > 0


def test_code_reviewer_llm_fail_verdict_flows_through(reviewer_ctx):
    agent, ctx, msg = reviewer_ctx
    payload = _pass_payload(
        verdict="FAIL",
        contract_alignment="FAIL",
        findings=[
            {
                "severity": "high",
                "category": "contract",
                "message": "hello() 返回字段名与 spec 不一致",
                "file": f"src/{ctx.task_id}_hello.py",
                "snippet": 'return {"stdout": "x"}',
            }
        ],
    )
    _inject_completion(_fake_fn(payload))

    result = agent.run(msg, ctx)

    assert result.verdict == "FAIL"
    report = (ctx.task_dir / "review_report.md").read_text("utf-8")
    assert "verdict: FAIL" in report
    assert "契约一致性 (contract_alignment) | FAIL" in report
    # findings 表格渲染
    assert "| high | contract |" in report
    # snippet 被独立 code block 渲染
    assert '```\nreturn {"stdout"' in report


def test_code_reviewer_llm_no_source_falls_back_to_stub(reviewer_ctx):
    """上游 src/ 为空时，不调 LLM，走 Stub 兜底。"""
    agent, ctx, msg = reviewer_ctx
    # 清空 src/
    for p in (ctx.task_dir / "src").glob("*.py"):
        p.unlink()

    called = {"n": 0}

    def _should_not_be_called(**kwargs):
        called["n"] += 1
        return {"choices": [{"message": {"content": "{}"}}], "usage": {}}

    _inject_completion(_should_not_be_called)

    result = agent.run(msg, ctx)

    assert called["n"] == 0
    assert result.verdict == "PASS"
    # Stub 产出
    report = (ctx.task_dir / "review_report.md").read_text("utf-8")
    assert "reviewer: CodeReviewer (stub)" in report

    # 无计费
    from sqlmodel import select

    with db_mod.session_scope() as s:
        rows = list(s.exec(select(LLMCall).where(LLMCall.task_id == ctx.task_id)).all())
    assert len(rows) == 0


def test_code_reviewer_llm_fallback_to_stub_on_error(reviewer_ctx, monkeypatch):
    agent, ctx, msg = reviewer_ctx

    def _boom(**kwargs):
        raise RuntimeError("simulated upstream failure")

    _inject_completion(_boom)
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "stub")
    reset_config()

    result = agent.run(msg, ctx)

    assert result.status == "ok"
    assert result.verdict == "PASS"
    report = (ctx.task_dir / "review_report.md").read_text("utf-8")
    assert "reviewer: CodeReviewer (stub)" in report


def test_code_reviewer_llm_multi_findings_rendered(reviewer_ctx):
    """多条 findings（含不同 severity）都要渲染到表格中。"""
    agent, ctx, msg = reviewer_ctx
    findings = [
        {
            "severity": "medium",
            "category": "readability",
            "message": "docstring 缺失",
            "file": f"src/{ctx.task_id}_hello.py",
            "snippet": "",
        },
        {
            "severity": "low",
            "category": "naming",
            "message": "参数名 name 未使用",
            "file": f"src/{ctx.task_id}_hello.py",
            "snippet": "",
        },
        {
            "severity": "info",
            "category": "other",
            "message": "建议加 __all__",
            "file": "",
            "snippet": "",
        },
    ]
    payload = _pass_payload(
        findings=findings,
        readability="WARN",
    )
    _inject_completion(_fake_fn(payload))

    result = agent.run(msg, ctx)

    assert result.verdict == "PASS"  # WARN 不阻断
    report = (ctx.task_dir / "review_report.md").read_text("utf-8")
    assert "| medium | readability |" in report
    assert "| low | naming |" in report
    assert "| info | other |" in report
    assert result.metrics["findings_total"] == 3
    assert result.metrics["findings_high"] == 0
