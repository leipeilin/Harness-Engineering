"""E 项：预算硬熔断（100% 线）测试。

验证点：
1. CostMeter.record 超过 hard_suspend_ratio 时抛 BudgetExceededError
2. 同一 CostMeter 实例只落一次 budget_exceeded 事件
3. BaseAgent.run 在 fallback=stub 下不会吞 BudgetExceededError，仍向上抛
4. Orchestrator 捕获后终止任务为 BUDGET_EXCEEDED
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.agents import AgentContext
from harness.agents.planner import Planner
from harness.contracts.hemcp import new_message
from harness.contracts.loader import load_all
from harness.llm import LLMClient, NullCache, PlannerOutput
from harness.llm.config import load_llm_config, reset_config
from harness.llm.cost import CostMeter
from harness.llm.errors import BudgetExceededError
from harness.orchestrator import Orchestrator
from harness.storage import db as db_mod
from harness.storage import repo


@pytest.fixture
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    dbp = tmp_path / "harness.db"
    art_root = tmp_path / "artifacts"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbp}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(art_root))
    db_mod.reset_engine()
    db_mod.init_db()
    reset_config()
    yield tmp_path
    db_mod.reset_engine()
    reset_config()


def _fake_completion(payload: dict, tokens_in: int, tokens_out: int):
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


def test_cost_meter_hard_budget_raises(iso_env, monkeypatch):
    """第一次调用就超 100% 预算 → 抛 BudgetExceededError + 落一次 budget_exceeded 事件。"""
    monkeypatch.setenv("HARNESS_TASK_BUDGET_USD", "0.0000001")  # 极小预算
    reset_config()

    task_id = "019df000-bud-0001"
    repo.create_task(task_id, "budget hard limit test")

    payload = {
        "title": "t",
        "write_scope": ["artifacts/<task_id>/src/"],
        "acceptance_criteria": ["a", "b"],
        "reasoning": "r",
    }
    client = LLMClient(
        cache=NullCache(),
        completion_fn=_fake_completion(payload, tokens_in=10_000, tokens_out=5_000),
    )

    with pytest.raises(BudgetExceededError) as ei:
        client.call(
            agent="Planner",
            task_id=task_id,
            gate="G1_Plan",
            tier="small",
            system="s",
            user="u",
            response_schema=PlannerOutput,
        )
    assert ei.value.used_usd > 0
    assert ei.value.budget_usd > 0
    assert ei.value.used_usd >= ei.value.budget_usd

    # 事件：应有 budget_warning + budget_exceeded 各一条
    events = repo.list_events(task_id)
    kinds = [e.kind for e in events]
    assert "budget_exceeded" in kinds, f"缺 budget_exceeded；kinds={kinds}"
    # budget_exceeded 应只落一次（同 CostMeter 实例内）
    assert kinds.count("budget_exceeded") == 1


def test_cost_meter_only_fires_once_per_instance(iso_env, monkeypatch):
    """同一个 CostMeter 实例超阈后多次调用 record，事件仍只落一条。"""
    monkeypatch.setenv("HARNESS_TASK_BUDGET_USD", "0.00001")
    reset_config()
    task_id = "019df000-bud-0002"
    repo.create_task(task_id, "t")

    meter = CostMeter(task_id)
    cfg = load_llm_config()
    # 直接大额记账，必然击穿
    usd = cfg.task_budget_usd() * 2.0

    with pytest.raises(BudgetExceededError):
        meter.record(
            call_id="c1", agent="Planner", gate="G1_Plan", model="m",
            tokens_in=100, tokens_out=50, usd=usd, cache_hit=False,
            status="ok", prompt_hash="h", duration_ms=1,
        )
    # 再一次（同一实例）应再次抛，但不再重复落事件
    with pytest.raises(BudgetExceededError):
        meter.record(
            call_id="c2", agent="Planner", gate="G1_Plan", model="m",
            tokens_in=1, tokens_out=1, usd=usd, cache_hit=False,
            status="ok", prompt_hash="h", duration_ms=1,
        )
    events = repo.list_events(task_id)
    bx = [e for e in events if e.kind == "budget_exceeded"]
    assert len(bx) == 1, f"budget_exceeded 应只落一次，实际 {len(bx)}"


def test_base_agent_fallback_does_not_swallow_budget_error(iso_env, monkeypatch):
    """即使 fallback=stub 默认会把 LLM 异常降级 Stub，BudgetExceededError 也必须向上抛。"""
    # 打开 Planner 的 LLM 开关但让 _act_llm 抛 BudgetExceededError
    monkeypatch.setenv("HARNESS_LLM_AGENT_PLANNER", "on")
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "stub")
    reset_config()

    task_id = "019df000-bud-0003"
    repo.create_task(task_id, "r")

    loaded = load_all()
    contract = loaded.contracts["planner"]
    agent = Planner(contract)

    def boom(self, msg, ctx):
        raise BudgetExceededError("boom", used_usd=1.0, budget_usd=0.5)

    monkeypatch.setattr(Planner, "_act_llm", boom)

    # 构造 requirement.txt（Planner 的 pre_run 需要它）
    repo.write_artifact(
        task_id=task_id, rel_path="requirement.txt",
        data=b"req", owner_agent="Orchestrator",
        root=iso_env / "artifacts",
    )

    ctx = AgentContext(
        task_id=task_id, gate="G1_Plan",
        artifacts_root=iso_env / "artifacts", contract=contract,
    )
    msg = new_message(
        from_="Orchestrator", to="Planner",
        gate="G1_Plan", intent="run",
        payload={"task_id": task_id, "requirement": "r"},
    )
    with pytest.raises(BudgetExceededError):
        agent.run(msg, ctx)


def test_orchestrator_terminates_task_on_budget_exceeded(iso_env, monkeypatch):
    """Orchestrator 捕获 BudgetExceededError → 任务 FAILED 且 reason 含 BUDGET_EXCEEDED。"""
    # 让 Planner 在 G1_Plan 直接抛 BudgetExceededError
    from harness.agents.planner import Planner as _Planner

    def boom(self, msg, ctx):
        raise BudgetExceededError(
            "budget cut", used_usd=0.99, budget_usd=0.50,
        )

    monkeypatch.setattr(_Planner, "_act", boom)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("budget exceed at G1_Plan")
    orch.run_to_end(tid)

    task = repo.get_task(tid)
    assert task is not None
    assert task.status == "FAILED", f"应 FAILED，实际 {task.status}"

    events = repo.list_events(tid)
    finals = [e for e in events if e.kind == "task_final"]
    assert finals, "应落 task_final"
    reason = finals[-1].payload.get("reason", "")
    assert "BUDGET_EXCEEDED" in reason, f"reason 应含 BUDGET_EXCEEDED，实际 {reason}"

    # agent_end 应记录 status=budget_exceeded
    agent_ends = [e for e in events if e.kind == "agent_end" and e.agent == "Planner"]
    assert any(e.payload.get("status") == "budget_exceeded" for e in agent_ends), (
        f"Planner agent_end 应至少一条 status=budget_exceeded，实际 {[e.payload for e in agent_ends]}"
    )
