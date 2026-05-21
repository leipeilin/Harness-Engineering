"""Phase 2e-2: QA 真跑 pytest 集成测试（与 runner 端到端）。

这些用例不关闭 ``HARNESS_QA_EXEC``，让 QA Agent 真的调 subprocess 跑 LLM 生成的
测试文件，验证：
  1) 真跑 happy：verdict=PASS；report 含 real_passed / real_coverage
  2) LLM 生成的测试真跑失败 → QA 兜底 FAIL
  3) LLM 给的 coverage_estimate=0.9 但真跑 coverage=0（src 完全不被 import）→ FAIL
  4) runner 超时（HARNESS_QA_TIMEOUT_SEC=1, 测试 sleep 3s）→ report 标 TIMEOUT
"""
from __future__ import annotations

import json
from pathlib import Path
from textwrap import dedent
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


@pytest.fixture()
def temp_env(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "harness.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(tmp_path / "artifacts"))
    monkeypatch.setenv("HARNESS_LLM_AGENT_QA", "on")
    # 明确打开真跑
    monkeypatch.setenv("HARNESS_QA_EXEC", "on")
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
    task_id = "019df700-0000-0000-0000-000000000001"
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
        "# Spec\n## §4\n### FR-01-hello\n- 返回 greeting=Hello World",
        encoding="utf-8",
    )
    (ctx.task_dir / "interfaces.yaml").write_text("version: 1\n", encoding="utf-8")
    (ctx.task_dir / "CHANGES.md").write_text("# CHANGES", encoding="utf-8")
    (ctx.task_dir / "impl_plan.md").write_text(
        "# Implementation Plan\n## 技术栈\n- Python 3.11 stdlib\n", encoding="utf-8"
    )
    (ctx.task_dir / "src").mkdir(parents=True, exist_ok=True)
    (ctx.task_dir / "src" / f"{task_id}_hello.py").write_text(
        dedent(
            '''
            """impl."""


            def hello():
                return {"greeting": "Hello World"}


            def add(a, b):
                return a + b
            '''
        ),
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


def _fake_fn(payload: dict[str, Any]):
    def _fn(**kwargs):
        return {
            "choices": [{"message": {"content": json.dumps(payload)}}],
            "usage": {
                "prompt_tokens": 800,
                "completion_tokens": 400,
                "total_tokens": 1200,
            },
        }

    return _fn


def _inject(fn):
    llm_client_mod.get_default_client()._completion_fn = fn


def _test_content_happy(task_id: str) -> str:
    return dedent(
        f'''
        import importlib.util
        from pathlib import Path
        _SRC = Path(__file__).resolve().parent.parent / "src" / "{task_id}_hello.py"
        _spec = importlib.util.spec_from_file_location("impl", _SRC)
        impl = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(impl)


        def test_hello_happy():
            assert impl.hello()["greeting"] == "Hello World"


        def test_add_happy():
            assert impl.add(1, 2) == 3
        '''
    )


def _test_content_failing(task_id: str) -> str:
    return dedent(
        f'''
        import importlib.util
        from pathlib import Path
        _SRC = Path(__file__).resolve().parent.parent / "src" / "{task_id}_hello.py"
        _spec = importlib.util.spec_from_file_location("impl", _SRC)
        impl = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(impl)


        def test_hello_happy():
            assert impl.hello()["greeting"] == "Hello World"


        def test_wrong_assertion():
            assert impl.add(1, 2) == 999
        '''
    )


def _test_content_slow(_task_id: str) -> str:
    return dedent(
        '''
        import time


        def test_slow_forever():
            time.sleep(5)
        '''
    )


def _test_content_not_importing(_task_id: str) -> str:
    """只做断言，完全不 import src，coverage 会是 0。"""
    return dedent(
        '''
        def test_something_trivial():
            assert 1 == 1
        '''
    )


def _payload(task_id: str, content: str, *, coverage_estimate: float = 0.9) -> dict[str, Any]:
    return {
        "verdict": "PASS",
        "summary": "真跑集成测试的 payload。",
        "test_cases": [
            {
                "path": f"tests/{task_id}_test_real.py",
                "description": "real-run integration",
                "covers_fr": "FR-01-hello",
                "content": content,
            }
        ],
        "coverage_estimate": coverage_estimate,
        "coverage_threshold": 0.8,
        "missing_coverage": [],
    }


# ── 1. 真跑 happy ───────────────────────────────────────────
def test_qa_real_run_happy(qa_ctx):
    agent, ctx, msg = qa_ctx
    _inject(_fake_fn(_payload(ctx.task_id, _test_content_happy(ctx.task_id))))

    result = agent.run(msg, ctx)

    assert result.verdict == "PASS"
    report = (ctx.task_dir / "test_report.md").read_text("utf-8")
    assert "real-run + coverage.py" in report
    assert "real_passed: 2" in report
    assert "real_failed: 0" in report
    assert "real_coverage:" in report

    cov = json.loads((ctx.task_dir / "coverage_report.json").read_text("utf-8"))
    assert cov["executed"] is True
    assert cov["source"] == "pytest_real_run"
    assert cov["real_run"]["passed"] == 2
    assert cov["real_run"]["failed"] == 0
    assert cov["line_coverage"] > 0.5  # 真实覆盖率

    assert result.metrics["real_passed"] == 2
    assert result.metrics["real_failed"] == 0


# ── 2. 真跑失败 → 兜底 FAIL ─────────────────────────────────
def test_qa_real_run_failure_forces_fail(qa_ctx):
    agent, ctx, msg = qa_ctx
    _inject(_fake_fn(_payload(ctx.task_id, _test_content_failing(ctx.task_id))))

    result = agent.run(msg, ctx)

    assert result.verdict == "FAIL"
    report = (ctx.task_dir / "test_report.md").read_text("utf-8")
    assert "verdict: FAIL" in report
    assert "Agent 兜底" in report
    assert "real_failed: 1" in report
    assert "## 真跑失败的测试" in report

    cov = json.loads((ctx.task_dir / "coverage_report.json").read_text("utf-8"))
    assert cov["status"] == "FAIL"
    assert cov["real_run"]["failed"] == 1
    assert len(cov["real_run"]["failed_tests"]) == 1


# ── 3. LLM 自评高 coverage，但真跑 coverage=0 → 兜底 FAIL ──
def test_qa_real_coverage_below_threshold_forces_fail(qa_ctx):
    agent, ctx, msg = qa_ctx
    _inject(
        _fake_fn(
            _payload(
                ctx.task_id,
                _test_content_not_importing(ctx.task_id),
                coverage_estimate=0.9,  # LLM 自评高，但真跑 src 根本没被 import
            )
        )
    )

    result = agent.run(msg, ctx)

    assert result.verdict == "FAIL"
    report = (ctx.task_dir / "test_report.md").read_text("utf-8")
    assert "verdict: FAIL" in report
    # 兜底原因来自真跑 coverage 低于阈值
    assert "coverage" in report and "低于阈值" in report

    cov = json.loads((ctx.task_dir / "coverage_report.json").read_text("utf-8"))
    assert cov["status"] == "FAIL"
    # 真跑的真实覆盖率应显著低于 LLM 的 0.9
    assert cov["line_coverage"] < 0.6


# ── 4. runner 超时 ─────────────────────────────────────────
def test_qa_real_run_timeout(qa_ctx, monkeypatch):
    agent, ctx, msg = qa_ctx
    monkeypatch.setenv("HARNESS_QA_TIMEOUT_SEC", "1")
    _inject(_fake_fn(_payload(ctx.task_id, _test_content_slow(ctx.task_id))))

    result = agent.run(msg, ctx)

    # 超时的 status 不是 ok/failed，QA 走降级路径（用 LLM 自评估 coverage_estimate=0.9 >= 0.6）
    # 所以 verdict=PASS（LLM 的），且 report 里标注 real_exec 异常 or timeout 信息
    report = (ctx.task_dir / "test_report.md").read_text("utf-8")
    # 降级到 A 方案时，framework 会标 "not executed"
    assert "not executed" in report
    cov = json.loads((ctx.task_dir / "coverage_report.json").read_text("utf-8"))
    # 降级：executed=False，source=llm_self_estimate
    assert cov["executed"] is False
    assert cov["source"] == "llm_self_estimate"
    # real_run 字段仍被写入（带 status=timeout）
    assert cov["real_run"]["status"] == "timeout"
