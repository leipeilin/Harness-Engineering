"""Phase 2d: SecurityReviewer `_act_llm` 单元测试。

覆盖：
  1) happy path：无 finding → verdict=PASS，checks 五维 PASS
  2) P0 命中：LLM 给 PASS 但我们必须 agent 端兜底强制 FAIL
  3) P1 ≥ 2 命中：同上兜底机制
  4) fallback=stub：LLM 抛错 → 回退 Stub
  5) findings 表格与 checks 表格渲染完整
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


# ── Fixtures ────────────────────────────────────────────────
@pytest.fixture()
def temp_env(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "harness.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(tmp_path / "artifacts"))
    monkeypatch.setenv("HARNESS_LLM_AGENT_SECURITYREVIEWER", "on")
    db_mod.reset_engine()
    db_mod.init_db()
    reset_config()
    llm_client_mod.reset_default_client()
    yield tmp_path
    db_mod.reset_engine()
    reset_config()
    llm_client_mod.reset_default_client()


@pytest.fixture()
def sec_ctx(temp_env, tmp_path):
    task_id = "019df401-0000-0000-0000-000000000001"
    repo.create_task(task_id, "Hello World")
    loaded = load_all()
    contract = loaded.contracts["security_reviewer"]
    agent = build_agent("SecurityReviewer", contract)
    ctx = AgentContext(
        task_id=task_id,
        gate="G6_Security",
        artifacts_root=tmp_path / "artifacts",
        contract=contract,
    )
    ctx.task_dir.mkdir(parents=True, exist_ok=True)
    # must_read: CHANGES.md + review_report.md + impl_plan.md
    (ctx.task_dir / "CHANGES.md").write_text("# CHANGES\n- hello()", encoding="utf-8")
    (ctx.task_dir / "review_report.md").write_text(
        "# Code Review Report\n- verdict: PASS\n", encoding="utf-8"
    )
    (ctx.task_dir / "impl_plan.md").write_text(
        "# Implementation Plan\n## 技术栈\n- Python 3.11 stdlib\n", encoding="utf-8"
    )
    (ctx.task_dir / "src").mkdir(parents=True, exist_ok=True)
    (ctx.task_dir / "src" / f"{task_id}_hello.py").write_text(
        '"""hello impl."""\n\ndef hello() -> str:\n    return "Hello World"\n',
        encoding="utf-8",
    )
    (ctx.task_dir / "taskcard.json").write_text(
        json.dumps({"title": "Hello World"}), encoding="utf-8"
    )
    msg = HEMessage(
        **{"from": "Orchestrator"},
        to="SecurityReviewer",
        gate="G6_Security",
        intent="security_review",
        payload={},
    )
    return agent, ctx, msg


# ── helpers ─────────────────────────────────────────────────
def _fake_fn(payload: dict[str, Any], *, tokens_in: int = 500, tokens_out: int = 150):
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
        "summary": "代码仅使用标准库，无敏感信息。",
        "findings": [],
        "checks": {
            "hardcoded_secret": "PASS",
            "injection": "PASS",
            "network_call": "PASS",
            "deps_allowlist": "PASS",
            "log_privacy": "PASS",
        },
    }
    base.update(overrides)
    return base


# ── 用例 ────────────────────────────────────────────────────
def test_security_llm_happy_path(sec_ctx):
    agent, ctx, msg = sec_ctx
    _inject_completion(_fake_fn(_pass_payload()))

    result = agent.run(msg, ctx)

    assert result.verdict == "PASS"
    report = (ctx.task_dir / "review_report_security.md").read_text("utf-8")
    assert "verdict: PASS" in report
    # 5 维都 PASS（label 可能含子标题如"注入面（SQLi/RCE）"，所以宽松匹配）
    for label in ("硬编码密钥", "注入面", "外部网络调用", "依赖合规", "日志隐私"):
        # 对应行应该同时包含 label 和 "| PASS |"
        lines_with_label = [ln for ln in report.splitlines() if label in ln]
        assert lines_with_label and any("| PASS |" in ln for ln in lines_with_label), (
            f"{label} 维度未渲染为 PASS，report=\n{report}"
        )
    assert "（空）—— 未检出问题" in report


def test_security_llm_p0_forces_fail_even_if_llm_says_pass(sec_ctx):
    """LLM 报了 P0 finding 但自评 PASS → Agent 必须兜底改 FAIL。"""
    agent, ctx, msg = sec_ctx
    payload = _pass_payload(
        verdict="PASS",  # LLM 自己判定 PASS（故意错判）
        findings=[
            {
                "severity": "P0",
                "category": "secret",
                "message": "检出硬编码 API key 'sk-xxx'（示例被 redact）",
                "file": f"src/{ctx.task_id}_hello.py",
                "snippet": "",
                "recommendation": "改用 env",
            }
        ],
        checks={
            "hardcoded_secret": "FAIL",
            "injection": "PASS",
            "network_call": "PASS",
            "deps_allowlist": "PASS",
            "log_privacy": "PASS",
        },
    )
    _inject_completion(_fake_fn(payload))

    result = agent.run(msg, ctx)

    # Agent 兜底强制 FAIL
    assert result.verdict == "FAIL"
    assert result.metrics["p0"] == 1
    report = (ctx.task_dir / "review_report_security.md").read_text("utf-8")
    assert "verdict: FAIL" in report
    assert "Agent 兜底" in report
    assert "llm_original_verdict: PASS" in report
    assert "| P0 | secret |" in report


def test_security_llm_two_p1_forces_fail(sec_ctx):
    """2 条 P1 也应触发 agent 兜底 FAIL。"""
    agent, ctx, msg = sec_ctx
    payload = _pass_payload(
        verdict="PASS",
        findings=[
            {
                "severity": "P1",
                "category": "network",
                "message": "未声明的 HTTP 调用 A",
                "file": f"src/{ctx.task_id}_hello.py",
                "snippet": "",
                "recommendation": "",
            },
            {
                "severity": "P1",
                "category": "deps",
                "message": "使用 subprocess shell=True",
                "file": f"src/{ctx.task_id}_hello.py",
                "snippet": "",
                "recommendation": "改用列表参数",
            },
        ],
        checks={
            "hardcoded_secret": "PASS",
            "injection": "PASS",
            "network_call": "FAIL",
            "deps_allowlist": "FAIL",
            "log_privacy": "PASS",
        },
    )
    _inject_completion(_fake_fn(payload))

    result = agent.run(msg, ctx)

    assert result.verdict == "FAIL"
    assert result.metrics["p1"] == 2
    report = (ctx.task_dir / "review_report_security.md").read_text("utf-8")
    assert "P1" in report
    # 渲染了 2 条 P1
    assert report.count("| P1 |") == 2


def test_security_llm_fallback_to_stub_on_error(sec_ctx, monkeypatch):
    agent, ctx, msg = sec_ctx

    def _boom(**kwargs):
        raise RuntimeError("simulated upstream failure")

    _inject_completion(_boom)
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "stub")
    reset_config()

    result = agent.run(msg, ctx)

    assert result.verdict == "PASS"
    report = (ctx.task_dir / "review_report_security.md").read_text("utf-8")
    assert "reviewer: SecurityReviewer (stub)" in report


def test_security_llm_no_source_falls_back_to_stub(sec_ctx):
    """src/ 为空 → 不调 LLM。"""
    agent, ctx, msg = sec_ctx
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
    report = (ctx.task_dir / "review_report_security.md").read_text("utf-8")
    assert "reviewer: SecurityReviewer (stub)" in report
