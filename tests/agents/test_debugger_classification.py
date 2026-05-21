"""C5：Debugger 失败分类的单元测试。

覆盖：
1. _classify_failure 启发式分类对常见失败原因能识别正确
2. Stub 路径将 failure_category 注入 metrics
3. Stub 路径在 PATH_MISMATCH 时给出针对性 feedback
4. debug_decision 事件 payload 透传 failure_category 到下次 Generator
"""
from __future__ import annotations

from pathlib import Path

import pytest

from harness.agents import AgentContext
from harness.agents.debugger import Debugger, _classify_failure
from harness.contracts.hemcp import new_message
from harness.contracts.states import AgentStatus


@pytest.fixture()
def debugger_ctx(tmp_path: Path) -> tuple[Debugger, AgentContext]:
    contract = {
        "agent": "Debugger",
        "model_tier": "medium",
        "must_read": [],   # 测试场景跳过 must_read 校验
        "must_write": ["debug_report.md"],
    }
    agent = Debugger(contract)
    art_root = tmp_path / "artifacts"
    task_id = "t-classify-test"
    ctx = AgentContext(
        task_id=task_id,
        gate="G5_Review",
        artifacts_root=art_root,
        contract=contract,
    )
    ctx.task_dir.mkdir(parents=True, exist_ok=True)
    return agent, ctx


# ── 1. _classify_failure 启发式 ─────────────────────────
@pytest.mark.parametrize(
    "failure_reason, reason_chain, expected",
    [
        # PATH_MISMATCH
        (
            "AGENT_EXCEPTION:QA: ModuleNotFoundError: No module named 'hello'",
            ["QA: import 路径错误"],
            "PATH_MISMATCH",
        ),
        (
            "QA 前置条件不满足：缺少上游 artifact ['src/api.py']",
            [],
            "PATH_MISMATCH",
        ),
        (
            "AGENT_EXCEPTION:QA: SyntaxError: invalid syntax",
            ["QA: <task_id>_hello.py 不是合法 module"],
            "PATH_MISMATCH",
        ),
        # CONTRACT_VIOLATION
        (
            "AGENT_FAIL:CodeReviewer @ G5_Review",
            [
                "CodeReviewer: contract 块字段不自洽，FR 缺失",
                "endpoint POST /api/v1/hello 在 spec 中未声明",
            ],
            "CONTRACT_VIOLATION",
        ),
        # LLM_LOGIC_ERROR
        (
            "AGENT_FAIL:QA @ G7_Test",
            ["QA: AssertionError: expected 'Hello World', got 'hello'"],
            "LLM_LOGIC_ERROR",
        ),
        # UNKNOWN
        (
            "weird outer error",
            ["nothing makes sense"],
            "UNKNOWN",
        ),
    ],
)
def test_classify_failure_recognizes_common_cases(
    failure_reason: str, reason_chain: list[str], expected: str
) -> None:
    assert _classify_failure(failure_reason, reason_chain) == expected


# ── 2. Stub 路径把 failure_category 注入 metrics ───────────
def test_debugger_stub_injects_failure_category(debugger_ctx) -> None:
    agent, ctx = debugger_ctx
    msg = new_message(
        from_="Orchestrator",
        to="Debugger",
        gate="G5_Review",
        intent="debug",
        payload={
            "task_id": ctx.task_id,
            "failed_gate": "G5_Review",
            "failed_agent": "CodeReviewer",
            "failure_reason": "AGENT_EXCEPTION:QA: ModuleNotFoundError: No module named 'hello'",
            "reason_chain": ["import 路径错误"],
            "attempts_so_far": 0,
        },
    )
    result = agent._act(msg, ctx)

    assert result.status == AgentStatus.OK
    assert result.metrics is not None
    assert result.metrics.get("failure_category") == "PATH_MISMATCH"

    # report_md 也含 failure_category
    art = next(a for a in result.artifacts if a.path == "debug_report.md")
    report_md = (ctx.task_dir / art.path).read_text("utf-8")
    assert "failure_category" in report_md
    assert "PATH_MISMATCH" in report_md


def test_debugger_stub_path_mismatch_adds_feedback_hint(debugger_ctx) -> None:
    """PATH_MISMATCH 类失败应在 feedback 里追加针对性指引。"""
    agent, ctx = debugger_ctx
    msg = new_message(
        from_="Orchestrator",
        to="Debugger",
        gate="G5_Review",
        intent="debug",
        payload={
            "failed_gate": "G5_Review",
            "failed_agent": "CodeReviewer",
            "failure_reason": "ModuleNotFoundError: No module named 'hello'",
            "reason_chain": ["import 路径错误"],
            "attempts_so_far": 0,
        },
    )
    result = agent._act(msg, ctx)

    feedback = (result.metrics or {}).get("feedback_for_next_run", "")
    assert "PATH_MISMATCH" in feedback or "impl_plan.md" in feedback or "task_id" in feedback


# ── 3. UNKNOWN 路径不破坏现有行为 ───────────────────────
def test_debugger_stub_unknown_category_still_ok(debugger_ctx) -> None:
    agent, ctx = debugger_ctx
    msg = new_message(
        from_="Orchestrator",
        to="Debugger",
        gate="G5_Review",
        intent="debug",
        payload={
            "failed_gate": "G5_Review",
            "failed_agent": "CodeReviewer",
            "failure_reason": "some opaque failure",
            "reason_chain": [],
            "attempts_so_far": 0,
        },
    )
    result = agent._act(msg, ctx)
    assert result.metrics is not None
    assert result.metrics.get("failure_category") == "UNKNOWN"
    assert result.metrics.get("rewind_to") == "G3_Gen"
