"""Phase 2e-1: QA `_act_llm` 单元测试。

覆盖：
  1) happy path：LLM 返回合法 JSON → 产出 tests/*.py + test_report.md + coverage_report.json
  2) 多测试文件：全部落盘；report 表格正确
  3) coverage 低于阈值：agent 端兜底 FAIL
  4) 越界路径：非 tests/ 前缀的测试文件被过滤；如全部非法则降级 Stub
  5) 上游无源码 / LLM 抛错：降级 Stub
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
    monkeypatch.setenv("HARNESS_LLM_AGENT_QA", "on")
    # Phase 2e-2 单测：关闭真跑 pytest，保持 A 方案行为（LLM 自评估）
    monkeypatch.setenv("HARNESS_QA_EXEC", "off")
    db_mod.reset_engine()
    db_mod.init_db()
    reset_config()
    llm_client_mod.reset_default_client()
    yield tmp_path
    db_mod.reset_engine()
    reset_config()
    llm_client_mod.reset_default_client()


@pytest.fixture()
def qa_ctx(temp_env, tmp_path):
    task_id = "019df500-0000-0000-0000-000000000001"
    repo.create_task(task_id, "Hello World")
    loaded = load_all()
    contract = loaded.contracts["qa"]
    agent = build_agent("QA", contract)
    ctx = AgentContext(
        task_id=task_id,
        gate="G7_Test",
        artifacts_root=tmp_path / "artifacts",
        contract=contract,
    )
    ctx.task_dir.mkdir(parents=True, exist_ok=True)
    (ctx.task_dir / "taskcard.json").write_text(
        json.dumps({"title": "Hello World"}), encoding="utf-8"
    )
    (ctx.task_dir / "spec.md").write_text(
        "# Spec\n## §4\n### FR-01-hello\n"
        "```yaml\ncontract:\n  fr_id: FR-01-hello\n"
        "  endpoint: POST /api/v1/hello\n"
        "  output:\n    greeting: string/required\n"
        "  postconditions:\n  - 响应体 output.greeting 等于 'Hello World'\n"
        "  errors: [E_VALIDATION_ERROR]\n```\n",
        encoding="utf-8",
    )
    (ctx.task_dir / "interfaces.yaml").write_text("version: 1\n", encoding="utf-8")
    (ctx.task_dir / "CHANGES.md").write_text("# CHANGES\n- hello()", encoding="utf-8")
    (ctx.task_dir / "impl_plan.md").write_text(
        "# Implementation Plan\n## 技术栈\n- Python 3.11 stdlib\n", encoding="utf-8"
    )
    (ctx.task_dir / "src").mkdir(parents=True, exist_ok=True)
    (ctx.task_dir / "src" / f"{task_id}_hello.py").write_text(
        '"""impl."""\n\n\ndef hello(name: str) -> dict[str, str]:\n'
        '    return {"greeting": "Hello World"}\n',
        encoding="utf-8",
    )
    msg = HEMessage(
        **{"from": "Orchestrator"},
        to="QA",
        gate="G7_Test",
        intent="run_tests",
        payload={},
    )
    return agent, ctx, msg


# ── helpers ─────────────────────────────────────────────────
def _fake_fn(payload: dict[str, Any], *, tokens_in: int = 700, tokens_out: int = 500):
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
    llm_client_mod.get_default_client()._completion_fn = fn


def _one_test_case(task_id: str, **overrides) -> dict[str, Any]:
    base = {
        "path": f"tests/{task_id}_test_hello.py",
        "description": "验证 hello() 返回 greeting=Hello World",
        "covers_fr": "FR-01-hello",
        "content": (
            "import importlib.util\n"
            "from pathlib import Path\n"
            "_SRC_FILE = Path(__file__).resolve().parent.parent / 'src' "
            f"/ '{task_id}_hello.py'\n"
            "_spec = importlib.util.spec_from_file_location('impl', _SRC_FILE)\n"
            "impl = importlib.util.module_from_spec(_spec)\n"
            "_spec.loader.exec_module(impl)\n"
            "\n"
            "def test_hello_happy():\n"
            "    '''验证 happy path'''\n"
            "    assert impl.hello('x')['greeting'] == 'Hello World'\n"
        ),
    }
    base.update(overrides)
    return base


def _ok_payload(task_id: str, **overrides) -> dict[str, Any]:
    base = {
        "verdict": "PASS",
        "summary": "覆盖 FR-01-hello 的 happy path。",
        "test_cases": [_one_test_case(task_id)],
        "coverage_estimate": 0.9,
        "coverage_threshold": 0.8,
        "missing_coverage": [],
    }
    base.update(overrides)
    return base


# ── 用例 ────────────────────────────────────────────────────
def test_qa_llm_happy_path(qa_ctx):
    agent, ctx, msg = qa_ctx
    _inject_completion(_fake_fn(_ok_payload(ctx.task_id)))

    result = agent.run(msg, ctx)

    assert result.status == "ok"
    assert result.verdict == "PASS"
    paths = {a.path for a in result.artifacts}
    # 3 个硬依赖 artifact 必须都产出
    assert "test_report.md" in paths
    assert "coverage_report.json" in paths
    assert any(p.startswith("tests/") and p.endswith(".py") for p in paths)

    report = (ctx.task_dir / "test_report.md").read_text("utf-8")
    assert "verdict: PASS" in report
    assert "coverage_estimate (LLM): 90.0%" in report
    assert "coverage_threshold: 80%" in report

    cov = json.loads((ctx.task_dir / "coverage_report.json").read_text("utf-8"))
    assert cov["status"] == "PASS"
    assert cov["executed"] is False
    assert cov["line_coverage"] == pytest.approx(0.9)
    assert cov["threshold"] == pytest.approx(0.8)
    assert len(cov["test_files"]) == 1

    assert result.metrics["test_files"] == 1
    assert result.metrics["coverage"] == pytest.approx(0.9)


def test_qa_llm_multi_test_files(qa_ctx):
    agent, ctx, msg = qa_ctx
    tc1 = _one_test_case(ctx.task_id, path=f"tests/{ctx.task_id}_test_a.py")
    tc2 = _one_test_case(
        ctx.task_id,
        path=f"tests/{ctx.task_id}_test_b.py",
        description="错误路径（xfail）",
        covers_fr="FR-01-hello",
    )
    payload = _ok_payload(ctx.task_id, test_cases=[tc1, tc2], coverage_estimate=0.85)
    _inject_completion(_fake_fn(payload))

    result = agent.run(msg, ctx)

    assert result.verdict == "PASS"
    paths = {a.path for a in result.artifacts}
    assert f"tests/{ctx.task_id}_test_a.py" in paths
    assert f"tests/{ctx.task_id}_test_b.py" in paths
    report = (ctx.task_dir / "test_report.md").read_text("utf-8")
    assert f"`tests/{ctx.task_id}_test_a.py`" in report
    assert f"`tests/{ctx.task_id}_test_b.py`" in report
    assert result.metrics["test_files"] == 2


def test_qa_llm_low_coverage_forces_fail(qa_ctx):
    """coverage_estimate < threshold → agent 兜底 FAIL，即使 LLM 自评 PASS。"""
    agent, ctx, msg = qa_ctx
    payload = _ok_payload(
        ctx.task_id,
        verdict="PASS",  # LLM 错判
        coverage_estimate=0.3,  # 低于 0.6
        missing_coverage=["错误路径 E_VALIDATION_ERROR 未覆盖"],
    )
    _inject_completion(_fake_fn(payload))

    result = agent.run(msg, ctx)

    assert result.verdict == "FAIL"
    report = (ctx.task_dir / "test_report.md").read_text("utf-8")
    assert "verdict: FAIL" in report
    assert "Agent 兜底" in report
    assert "llm_original_verdict: PASS" in report
    assert "未覆盖项" in report

    cov = json.loads((ctx.task_dir / "coverage_report.json").read_text("utf-8"))
    assert cov["status"] == "FAIL"


def test_qa_llm_filters_out_of_scope_paths(qa_ctx):
    """越界路径（非 tests/ 前缀）应被过滤；保留合法路径。"""
    agent, ctx, msg = qa_ctx
    good = _one_test_case(ctx.task_id, path=f"tests/{ctx.task_id}_test_good.py")
    bad1 = _one_test_case(ctx.task_id, path=f"src/{ctx.task_id}_evil.py")
    bad2 = _one_test_case(ctx.task_id, path="../../etc/passwd.py")
    payload = _ok_payload(ctx.task_id, test_cases=[good, bad1, bad2])
    _inject_completion(_fake_fn(payload))

    result = agent.run(msg, ctx)

    assert result.verdict == "PASS"
    paths = {a.path for a in result.artifacts}
    # 合法路径落盘
    assert f"tests/{ctx.task_id}_test_good.py" in paths
    # 越界路径被过滤，不会出现在 artifacts 里
    assert f"src/{ctx.task_id}_evil.py" not in paths
    assert not any("passwd" in p for p in paths)
    assert result.metrics["test_files"] == 1


def test_qa_llm_fallback_to_stub_on_error(qa_ctx, monkeypatch):
    agent, ctx, msg = qa_ctx

    def _boom(**kwargs):
        raise RuntimeError("simulated upstream failure")

    _inject_completion(_boom)
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "stub")
    reset_config()

    result = agent.run(msg, ctx)

    assert result.status == "ok"
    assert result.verdict == "PASS"
    paths = {a.path for a in result.artifacts}
    assert "test_report.md" in paths
    assert "coverage_report.json" in paths
    report = (ctx.task_dir / "test_report.md").read_text("utf-8")
    assert "framework: pytest (stub)" in report


def test_qa_llm_no_source_falls_back_to_stub(qa_ctx):
    """src/ 为空 → 不调 LLM。"""
    agent, ctx, msg = qa_ctx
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
    report = (ctx.task_dir / "test_report.md").read_text("utf-8")
    assert "framework: pytest (stub)" in report
