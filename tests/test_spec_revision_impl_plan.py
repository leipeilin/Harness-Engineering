"""Feature2 回归测试：SpecRevision.impl_plan_content 字段端到端贯通。

覆盖：
1. create_spec_revision 接受 impl_plan_content 并持久化
2. get_latest_spec_revision / 按版本读回时 impl_plan_content 字段保留
3. _rev_to_resp 把 impl_plan_content 转给前端 API（含老数据兜底为空字符串）
4. 默认值（不传 impl_plan_content）时为空字符串，老数据库行为兼容
"""
from __future__ import annotations

from pathlib import Path

import pytest

from harness.storage import db as db_mod
from harness.storage import repo
from harness.storage.models import SpecRevision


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


def _make_task(tid: str = "019df333-impl-plan-0001") -> str:
    repo.create_task(tid, "impl_plan test")
    return tid


# ─────────────────────────────────────────────
# 1. create_spec_revision 持久化 impl_plan_content
# ─────────────────────────────────────────────
def test_create_spec_revision_with_impl_plan(iso_env):
    tid = _make_task()
    rev = repo.create_spec_revision(
        tid,
        spec_content="# spec",
        interfaces_content="api: {}",
        feasibility_content="# feasibility",
        impl_plan_content="# impl plan\n## stack\n- python",
    )
    assert rev.version == 1
    assert rev.impl_plan_content == "# impl plan\n## stack\n- python"


def test_create_spec_revision_default_empty_impl_plan(iso_env):
    """不传 impl_plan_content 时默认空字符串，与老调用兼容。"""
    tid = _make_task("019df333-default-0001")
    rev = repo.create_spec_revision(
        tid,
        spec_content="# spec",
    )
    assert rev.impl_plan_content == ""


# ─────────────────────────────────────────────
# 2. 读回流程保留 impl_plan_content
# ─────────────────────────────────────────────
def test_get_latest_spec_revision_returns_impl_plan(iso_env):
    tid = _make_task("019df333-readback-0001")
    repo.create_spec_revision(
        tid,
        spec_content="v1",
        impl_plan_content="v1 plan",
    )
    repo.create_spec_revision(
        tid,
        spec_content="v2",
        impl_plan_content="v2 plan",
    )
    latest = repo.get_latest_spec_revision(tid)
    assert latest is not None
    assert latest.version == 2
    assert latest.impl_plan_content == "v2 plan"


# ─────────────────────────────────────────────
# 3. web 层 _rev_to_resp 透传字段（含老数据兜底）
# ─────────────────────────────────────────────
def test_rev_to_resp_passes_impl_plan(iso_env):
    from web.server import _rev_to_resp

    tid = _make_task("019df333-resp-0001")
    rev = repo.create_spec_revision(
        tid,
        spec_content="# s",
        impl_plan_content="# plan content",
    )
    resp = _rev_to_resp(rev)
    assert resp.impl_plan_content == "# plan content"
    assert resp.spec_content == "# s"


def test_rev_to_resp_legacy_row_without_impl_plan_attr(iso_env):
    """老数据库迁移过来的 row 可能没有 impl_plan_content 属性，应兜底为空。"""
    from web.server import _rev_to_resp

    # 模拟一个 ORM-detached 的轻量对象，没有 impl_plan_content 属性
    class _LegacyRow:
        id = 99
        task_id = "legacy-task"
        version = 1
        status = "approved"
        feedback = None
        spec_content = "old spec"
        interfaces_content = "old api"
        feasibility_content = "old feas"
        # 故意不定义 impl_plan_content
        from datetime import datetime
        created_at = datetime(2025, 1, 1, 0, 0, 0)

    resp = _rev_to_resp(_LegacyRow())
    assert resp.impl_plan_content == ""  # 兜底
    assert resp.spec_content == "old spec"


# ─────────────────────────────────────────────
# 4. SpecRevision 模型字段声明完整
# ─────────────────────────────────────────────
def test_spec_revision_model_has_impl_plan_field():
    """schema 校验：SpecRevision 必须有 impl_plan_content 字段。"""
    fields = SpecRevision.model_fields
    assert "impl_plan_content" in fields
    # 默认值是空字符串
    inst = SpecRevision(task_id="x", spec_content="")
    assert inst.impl_plan_content == ""
