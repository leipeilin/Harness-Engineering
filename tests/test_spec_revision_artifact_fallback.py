"""Feature2 兜底回填测试：DB 字段空但 artifacts 文件存在时自动回读。

历史背景：在 commit eef5c64 加 impl_plan_content 字段、commit 025c0d9 加
_migrate 自动 ALTER 之间存在一段窗口，期间产生的 SpecRevision 行会出现
"artifacts/impl_plan.md 已写、DB 列为空"的边缘态。本测试覆盖 _rev_to_resp
的兜底+自愈式回填行为。
"""
from __future__ import annotations

from pathlib import Path

import pytest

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


def _make_task_with_revision(art_root: Path, *, impl_plan_in_db: bool = False) -> str:
    tid = "019df333-fallback-0001"
    repo.create_task(tid, "fallback test")

    impl_plan_text = "# Impl Plan v1\n\n## stack\n- Python 3.11\n- FastAPI"

    # 写 artifacts 文件（模拟 Architect 已写入磁盘；直接落盘避开 owner_agent 限制）
    _write_raw_artifact(art_root, tid, "impl_plan.md", impl_plan_text)

    # 创建 revision，但**模拟历史窗口期**：DB 字段为空
    repo.create_spec_revision(
        tid,
        spec_content="# spec",
        interfaces_content="api: {}",
        feasibility_content="# feasibility",
        impl_plan_content=impl_plan_text if impl_plan_in_db else "",
    )
    return tid


def _write_raw_artifact(art_root: Path, task_id: str, rel_path: str, content: str) -> None:
    """直接在文件系统写 artifact，不走 DB 登记。

    这更贴近真实场景——“DB 与 artifacts 不同步”的边缘态下，
    文件系统存在但 DB Artifact 表可能是空的。
    """
    p = art_root / task_id / rel_path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")


def test_rev_to_resp_falls_back_to_artifact_when_db_empty(iso_env):
    """DB 字段为空 + artifacts 文件存在 → 透明回读文件内容。"""
    from web.server import _rev_to_resp

    art_root = iso_env
    tid = _make_task_with_revision(art_root, impl_plan_in_db=False)
    rev = repo.get_latest_spec_revision(tid)
    assert rev is not None
    assert rev.impl_plan_content == ""  # 前置条件：DB 字段确实为空

    resp = _rev_to_resp(rev)
    assert resp.impl_plan_content.startswith("# Impl Plan v1")
    assert "FastAPI" in resp.impl_plan_content


def test_rev_to_resp_backfills_db_after_fallback(iso_env):
    """兜底命中后会把内容回填到 DB，下次直接命中 DB 路径。"""
    from web.server import _rev_to_resp

    art_root = iso_env
    tid = _make_task_with_revision(art_root, impl_plan_in_db=False)

    # 第一次访问触发兜底+回填
    rev1 = repo.get_latest_spec_revision(tid)
    _rev_to_resp(rev1)

    # 第二次直接读 DB 应该已经有内容了
    rev2 = repo.get_latest_spec_revision(tid)
    assert rev2.impl_plan_content.startswith("# Impl Plan v1")


def test_rev_to_resp_no_fallback_when_artifact_missing(iso_env):
    """DB 字段空 + 文件不存在 → 静默降级返回空字符串，不抛错。"""
    from web.server import _rev_to_resp

    tid = "019df333-no-art-0001"
    repo.create_task(tid, "no artifact test")
    repo.create_spec_revision(tid, spec_content="# s", impl_plan_content="")

    rev = repo.get_latest_spec_revision(tid)
    resp = _rev_to_resp(rev)
    assert resp.impl_plan_content == ""  # 降级而不抛错


def test_rev_to_resp_db_path_priority_over_fallback(iso_env):
    """DB 字段已有值时不读文件（避免无谓 I/O），直接用 DB 内容。"""
    from web.server import _rev_to_resp

    art_root = iso_env
    tid = "019df333-db-priority-0001"
    repo.create_task(tid, "db priority test")
    _write_raw_artifact(art_root, tid, "impl_plan.md", "# from artifact")
    repo.create_spec_revision(
        tid,
        spec_content="# s",
        impl_plan_content="# from db",  # DB 里有值
    )

    rev = repo.get_latest_spec_revision(tid)
    resp = _rev_to_resp(rev)
    assert resp.impl_plan_content == "# from db"  # 优先 DB


def test_rev_to_resp_only_fallback_for_latest_version(iso_env):
    """非最新版本不做文件兜底——artifacts 目录会被覆盖，回读会污染数据。"""
    from web.server import _rev_to_resp

    art_root = iso_env
    tid = "019df333-old-version-0001"
    repo.create_task(tid, "old version test")

    # v1：DB 与文件都存在，但都是 v1 内容
    _write_raw_artifact(art_root, tid, "impl_plan.md", "# v1 plan")
    repo.create_spec_revision(tid, spec_content="# s1", impl_plan_content="")
    rev_v1 = repo.get_latest_spec_revision(tid)

    # v2：现在是 latest，artifacts 已被新版本覆盖
    _write_raw_artifact(art_root, tid, "impl_plan.md", "# v2 plan")
    repo.create_spec_revision(tid, spec_content="# s2", impl_plan_content="# v2 plan")

    # 访问 v1（非最新）→ 不做兜底
    resp_v1 = _rev_to_resp(rev_v1)
    assert resp_v1.impl_plan_content == ""  # 不读 artifacts，避免读到错误的 v2 内容
