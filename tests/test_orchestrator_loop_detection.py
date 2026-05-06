"""C 项：state_hash 连续相同死循环检测。

验证：同一 (agent, gate) 的最近 LOOP_THRESHOLD 次 agent_end 的 state_hash 全相同
→ Orchestrator 终止任务为 LOOP_DETECTED。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from harness.orchestrator import Orchestrator
from harness.orchestrator.engine import LOOP_THRESHOLD
from harness.storage import db as db_mod
from harness.storage import repo


@pytest.fixture
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    dbp = tmp_path / "harness.db"
    art_root = tmp_path / "artifacts"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbp}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(art_root))
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "stub")
    for name in [
        "Planner", "Architect", "Generator", "CodeReviewer",
        "SecurityReviewer", "QA", "Debugger", "Observer",
    ]:
        monkeypatch.setenv(f"HARNESS_LLM_AGENT_{name.upper()}", "off")
    db_mod.reset_engine()
    db_mod.init_db()
    yield tmp_path
    db_mod.reset_engine()


def test_detect_stuck_state_method_direct(iso_env):
    """直接单测 _detect_stuck_state：伪造 agent_end 事件验证阈值判定。"""
    tid = "019df000-loop-0001"
    repo.create_task(tid, "loop detect direct")

    orch = Orchestrator()
    orch.bootstrap()

    # 小于阈值 → False
    for _ in range(LOOP_THRESHOLD - 1):
        repo.append_event(
            tid, "agent_end", gate="G3_Gen", agent="Generator",
            state_hash="SAME_HASH",
        )
    assert orch._detect_stuck_state(tid, "Generator", "G3_Gen") is False

    # 再补一条到阈值 → True
    repo.append_event(
        tid, "agent_end", gate="G3_Gen", agent="Generator",
        state_hash="SAME_HASH",
    )
    assert orch._detect_stuck_state(tid, "Generator", "G3_Gen") is True

    # 换一个 hash 插进来 → 最近 N 次不全相同 → False
    repo.append_event(
        tid, "agent_end", gate="G3_Gen", agent="Generator",
        state_hash="DIFFERENT",
    )
    assert orch._detect_stuck_state(tid, "Generator", "G3_Gen") is False


def test_detect_stuck_state_separated_by_agent_or_gate(iso_env):
    """不同 (agent, gate) 的同 hash 不应触发死循环判定。"""
    tid = "019df000-loop-0002"
    repo.create_task(tid, "loop detect scope")

    orch = Orchestrator()
    orch.bootstrap()

    for _ in range(LOOP_THRESHOLD):
        repo.append_event(
            tid, "agent_end", gate="G3_Gen", agent="Generator",
            state_hash="X",
        )
        repo.append_event(
            tid, "agent_end", gate="G5_Review", agent="CodeReviewer",
            state_hash="X",
        )

    # Generator@G3 自成 LOOP_THRESHOLD 次，应判定为 True
    assert orch._detect_stuck_state(tid, "Generator", "G3_Gen") is True
    # 但是查询一个没有任何事件的 (agent,gate) 组合应 False
    assert orch._detect_stuck_state(tid, "Planner", "G1_Plan") is False
