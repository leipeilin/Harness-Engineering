"""C6：BaseAgent LLM 重试机制的单元测试。

覆盖：
1. _resolve_llm_max_retries 优先级（contract > per-agent env > global env > 0）
2. _invoke_llm_with_retry 在 LLMError 时按指数退避重试，达到上限抛出最后异常
3. BudgetExceededError / NotImplementedError 不被重试
4. 重试次数透传到 result.metrics.llm_retry_attempts
5. 全部重试失败后按 fallback=stub 降级，retry 次数计入降级 reason
"""
from __future__ import annotations

from pathlib import Path

import pytest

from harness.agents import AgentContext
from harness.agents.base import BaseAgent
from harness.contracts.hemcp import AgentResult, new_message
from harness.contracts.states import AgentStatus, Verdict
from harness.llm.errors import (
    BudgetExceededError,
    LLMError,
    SchemaViolationError,
)


class _DummyAgent(BaseAgent):
    """测试桩 Agent：通过类属性控制 LLM 行为。"""

    name = "Generator"  # 复用合法 AgentName

    # 类属性可被测试覆盖
    fail_times: int = 0
    raise_cls: type[BaseException] = LLMError
    call_count: int = 0

    def _llm_enabled(self) -> bool:  # type: ignore[override]
        return True

    def _act(self, msg, ctx) -> AgentResult:
        return AgentResult(
            status=AgentStatus.OK,
            verdict=Verdict.PASS,
            artifacts=[],
            reason_chain=["stub-act"],
            metrics={"source": "stub"},
        )

    def _act_llm(self, msg, ctx) -> AgentResult:
        type(self).call_count += 1
        if type(self).call_count <= type(self).fail_times:
            raise type(self).raise_cls(f"simulated #{type(self).call_count}")
        return AgentResult(
            status=AgentStatus.OK,
            verdict=Verdict.PASS,
            artifacts=[],
            reason_chain=[f"llm-success-on-attempt-{type(self).call_count}"],
            metrics={"source": "llm"},
        )


@pytest.fixture(autouse=True)
def _disable_backoff_sleep(monkeypatch):
    """加快测试：跳过实际 sleep。"""
    monkeypatch.setenv("HARNESS_LLM_RETRY_BACKOFF_DISABLE", "on")


@pytest.fixture(autouse=True)
def _reset_dummy_state():
    _DummyAgent.fail_times = 0
    _DummyAgent.call_count = 0
    _DummyAgent.raise_cls = LLMError
    yield
    _DummyAgent.fail_times = 0
    _DummyAgent.call_count = 0


@pytest.fixture()
def dummy_ctx(tmp_path: Path) -> tuple[_DummyAgent, AgentContext]:
    contract = {
        "agent": "Generator",
        "model_tier": "medium",
        "must_read": [],
        "must_write": [],
        "llm_max_retries": 2,
    }
    agent = _DummyAgent(contract)
    art_root = tmp_path / "artifacts"
    ctx = AgentContext(
        task_id="t-retry-test",
        gate="G3_Gen",
        artifacts_root=art_root,
        contract=contract,
    )
    ctx.task_dir.mkdir(parents=True, exist_ok=True)
    return agent, ctx


def _msg(task_id: str):
    return new_message(
        from_="Orchestrator", to="Generator", gate="G3_Gen", intent="execute"
    )


# ── 1. 优先级解析 ─────────────────────────────────────────
def test_resolve_max_retries_from_contract():
    agent = _DummyAgent({"agent": "Generator", "model_tier": "medium",
                          "must_read": [], "must_write": [],
                          "llm_max_retries": 5})
    assert agent._resolve_llm_max_retries() == 5


def test_resolve_max_retries_from_per_agent_env(monkeypatch):
    monkeypatch.setenv("HARNESS_LLM_MAX_RETRIES_GENERATOR", "3")
    agent = _DummyAgent({"agent": "Generator", "model_tier": "medium",
                          "must_read": [], "must_write": []})
    assert agent._resolve_llm_max_retries() == 3


def test_resolve_max_retries_from_global_env(monkeypatch):
    monkeypatch.delenv("HARNESS_LLM_MAX_RETRIES_GENERATOR", raising=False)
    monkeypatch.setenv("HARNESS_LLM_MAX_RETRIES", "1")
    agent = _DummyAgent({"agent": "Generator", "model_tier": "medium",
                          "must_read": [], "must_write": []})
    assert agent._resolve_llm_max_retries() == 1


def test_resolve_max_retries_default_zero(monkeypatch):
    monkeypatch.delenv("HARNESS_LLM_MAX_RETRIES_GENERATOR", raising=False)
    monkeypatch.delenv("HARNESS_LLM_MAX_RETRIES", raising=False)
    agent = _DummyAgent({"agent": "Generator", "model_tier": "medium",
                          "must_read": [], "must_write": []})
    assert agent._resolve_llm_max_retries() == 0


# ── 2. 重试到成功 ────────────────────────────────────────
def test_retry_recovers_after_n_failures(dummy_ctx):
    agent, ctx = dummy_ctx
    _DummyAgent.fail_times = 2  # 前 2 次失败，第 3 次（首次+2 重试）成功
    msg = _msg(ctx.task_id)
    result = agent.run(msg, ctx)
    assert result.status == AgentStatus.OK
    assert result.metrics.get("source") == "llm"  # 真走到了 _act_llm 成功路径
    assert result.metrics.get("llm_retry_attempts") == 2
    assert _DummyAgent.call_count == 3


def test_retry_exhausted_falls_back_to_stub(dummy_ctx, monkeypatch):
    agent, ctx = dummy_ctx
    _DummyAgent.fail_times = 99   # 永远失败
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "stub")  # 显式开 stub fallback
    result = agent.run(_msg(ctx.task_id), ctx)
    assert result.status == AgentStatus.OK
    # 走到 stub 而不是 LLM
    assert result.metrics.get("llm_fallback") is True
    # 重试 2 次后再降级
    assert result.metrics.get("llm_retry_attempts") == 2
    assert _DummyAgent.call_count == 3
    # reason 里能看到"已重试 2 次"
    reason = " ".join(result.reason_chain)
    assert "重试" in reason and "2" in reason


# ── 3. 不可重试异常立即抛 ────────────────────────────────
def test_budget_exceeded_not_retried(dummy_ctx):
    agent, ctx = dummy_ctx
    _DummyAgent.fail_times = 99
    _DummyAgent.raise_cls = lambda msg: BudgetExceededError(  # type: ignore[assignment]
        used_usd=1.0, budget_usd=0.5, message=msg
    )
    with pytest.raises(BudgetExceededError):
        agent.run(_msg(ctx.task_id), ctx)
    # 第一次就抛出，未触发重试
    assert _DummyAgent.call_count == 1


def test_schema_violation_is_retryable(dummy_ctx):
    """SchemaViolationError 是 LLMError 的子类，应被重试。"""
    agent, ctx = dummy_ctx
    _DummyAgent.fail_times = 1
    _DummyAgent.raise_cls = SchemaViolationError
    result = agent.run(_msg(ctx.task_id), ctx)
    assert result.metrics.get("source") == "llm"
    assert result.metrics.get("llm_retry_attempts") == 1
