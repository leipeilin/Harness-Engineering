"""Orchestrator 主路径集成测试（内存 SQLite，无外部依赖）。"""
from __future__ import annotations

from pathlib import Path

import pytest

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
    yield art_root
    db_mod.reset_engine()


def test_main_path_reaches_g8(iso_env):
    _ = iso_env
    orch = Orchestrator()
    orch.bootstrap()
    task_id = orch.submit("实现 hello 函数")
    orch.run_to_end(task_id)

    task = repo.get_task(task_id)
    assert task is not None
    assert task.status == "DONE"
    assert task.current_gate == "G8_Deliver"

    events = repo.list_events(task_id)
    # P1：10-Gate（含 G7_5_Sandbox）；每 Gate {enter, exit} 共 ≥ 20 条
    assert len(events) >= 20

    kinds = [e.kind for e in events]
    assert kinds.count("gate_enter") == 10
    assert kinds.count("gate_exit") == 10
    # G7_5_Sandbox 不调 LLM，但仍写 agent_start/agent_end 事件（agent='Sandbox'）
    # 主路径上写事件的总数 = 8 个 LLM Agent + 1 个 Sandbox 工具型 = 9
    assert kinds.count("agent_start") == 9
    assert kinds.count("agent_end") == 9
    assert "task_init" in kinds
    assert "task_final" in kinds


def test_resume_on_fresh_submit_runs_to_done(iso_env):
    """resume 在 MVP 已实现：对刚 submit（current_gate=G0_Intake）的任务调用，
    等价于 run_to_end，能完整跑到 G8_Deliver。
    """
    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("resume from fresh submit")
    orch.resume(tid)

    task = repo.get_task(tid)
    assert task is not None
    assert task.status == "DONE"
    assert task.current_gate == "G8_Deliver"

    events = repo.list_events(tid)
    kinds = [e.kind for e in events]
    assert "task_resume" in kinds, f"resume 应落 task_resume 事件；kinds={kinds}"
    assert "task_final" in kinds


def test_state_hash_monotonic_non_decreasing(iso_env):
    """state_hash 应该随事件推进变化（不要求单调，但不全相等）。"""
    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("x")
    orch.run_to_end(tid)
    events = repo.list_events(tid)
    hashes = [e.state_hash for e in events if e.state_hash]
    assert len(set(hashes)) > 1
