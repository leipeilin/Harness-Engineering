"""storage 层测试：幂等建库、append-only、OwnershipViolation。"""
from __future__ import annotations

from pathlib import Path

import pytest

from harness.storage import db as db_mod
from harness.storage import repo


@pytest.fixture(autouse=True)
def _isolate_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """每条用例一个独立的 SQLite + artifacts 目录。"""
    dbp = tmp_path / "harness.db"
    art_root = tmp_path / "artifacts"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbp}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(art_root))
    db_mod.reset_engine()
    db_mod.init_db()
    yield
    db_mod.reset_engine()


def test_init_db_idempotent() -> None:
    db_mod.init_db()
    db_mod.init_db()  # 第二次不应抛
    # 还能正常用
    repo.create_task("t1", "do x")
    assert repo.get_task("t1") is not None


def test_event_append_only_monotonic_seq() -> None:
    repo.create_task("t1", "req")
    ev1 = repo.append_event("t1", "task_init")
    ev2 = repo.append_event("t1", "gate_enter", gate="G0_Intake")
    ev3 = repo.append_event("t1", "gate_exit", gate="G0_Intake")
    assert [ev1.seq, ev2.seq, ev3.seq] == [1, 2, 3]
    evs = repo.list_events("t1")
    assert [e.kind for e in evs] == ["task_init", "gate_enter", "gate_exit"]


def test_artifact_ownership_violation() -> None:
    repo.create_task("t1", "req")
    a1 = repo.write_artifact(
        task_id="t1",
        rel_path="taskcard.json",
        data=b'{"id":"t1"}',
        owner_agent="Planner",
    )
    assert a1.owner_agent == "Planner"

    # 同路径、同 owner、同内容 → no-op
    a2 = repo.write_artifact(
        task_id="t1",
        rel_path="taskcard.json",
        data=b'{"id":"t1"}',
        owner_agent="Planner",
    )
    assert a2.hash == a1.hash

    # 换 owner → OwnershipViolation
    with pytest.raises(repo.OwnershipViolation):
        repo.write_artifact(
            task_id="t1",
            rel_path="taskcard.json",
            data=b'{"id":"t1","modified":true}',
            owner_agent="Generator",
        )
    # 违规事件应被记录
    kinds = [e.kind for e in repo.list_events("t1")]
    assert "violation" in kinds


def test_artifact_update_same_owner() -> None:
    """同 owner 更新同路径 artifact —— 允许，但 hash 应更新。"""
    repo.create_task("t1", "req")
    a1 = repo.write_artifact(
        task_id="t1",
        rel_path="spec.md",
        data=b"v1",
        owner_agent="Architect",
    )
    a2 = repo.write_artifact(
        task_id="t1",
        rel_path="spec.md",
        data=b"v2",
        owner_agent="Architect",
    )
    assert a2.hash != a1.hash
    content = repo.read_artifact("t1", "spec.md")
    assert content == b"v2"
