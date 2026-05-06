"""D 项：Artifact 越权写入拦截 + violation 事件落账。

repo.write_artifact 已实现 owner 冲突检测：
- 同 (task_id, path) 但 owner_agent 不同时抛 OwnershipViolation
- 拒写前先 append 一条 kind=violation 的事件作为审计证据
"""
from __future__ import annotations

from pathlib import Path

import pytest

from harness.storage import db as db_mod
from harness.storage import repo
from harness.storage.repo import OwnershipViolation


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


def test_cross_agent_write_raises_and_logs_violation(iso_env):
    tid = "019df000-viol-0001"
    repo.create_task(tid, "ownership violation test")

    # 第一次由 Generator 写入成功
    repo.write_artifact(
        task_id=tid, rel_path="spec.md",
        data=b"v1", owner_agent="Generator",
        root=iso_env,
    )

    # 第二次由 CodeReviewer 试图覆盖同一路径 → 应抛 + 写 violation 事件
    with pytest.raises(OwnershipViolation):
        repo.write_artifact(
            task_id=tid, rel_path="spec.md",
            data=b"v2", owner_agent="CodeReviewer",
            root=iso_env,
        )

    events = repo.list_events(tid)
    violations = [e for e in events if e.kind == "violation"]
    assert len(violations) == 1, (
        f"应有 1 条 violation 事件，实际 {[e.kind for e in events]}"
    )
    v = violations[0]
    assert v.agent == "CodeReviewer", f"violation.agent 应为 CodeReviewer，实际 {v.agent}"
    assert v.payload.get("kind") == "OwnershipViolation"
    assert v.payload.get("path") == "spec.md"
    assert v.payload.get("prior_owner") == "Generator"

    # 磁盘文件应仍为 v1（未被覆盖）
    content = (iso_env / tid / "spec.md").read_bytes()
    assert content == b"v1", "磁盘内容不该被越权 Agent 覆盖"


def test_same_agent_rewrite_is_allowed(iso_env):
    """同一 agent 重写同一路径不应触发 violation。"""
    tid = "019df000-viol-0002"
    repo.create_task(tid, "same owner rewrite")

    repo.write_artifact(
        task_id=tid, rel_path="spec.md",
        data=b"v1", owner_agent="Generator",
        root=iso_env,
    )
    # 同 owner 写入新内容 → 合法
    repo.write_artifact(
        task_id=tid, rel_path="spec.md",
        data=b"v2-updated", owner_agent="Generator",
        root=iso_env,
    )
    events = repo.list_events(tid)
    assert not any(e.kind == "violation" for e in events)
    assert (iso_env / tid / "spec.md").read_bytes() == b"v2-updated"


def test_same_content_same_owner_is_noop(iso_env):
    """同 owner 同内容再写一次 → no-op，不产生 violation。"""
    tid = "019df000-viol-0003"
    repo.create_task(tid, "noop rewrite")

    repo.write_artifact(
        task_id=tid, rel_path="spec.md",
        data=b"v1", owner_agent="Generator",
        root=iso_env,
    )
    repo.write_artifact(
        task_id=tid, rel_path="spec.md",
        data=b"v1", owner_agent="Generator",
        root=iso_env,
    )
    events = repo.list_events(tid)
    assert not any(e.kind == "violation" for e in events)
