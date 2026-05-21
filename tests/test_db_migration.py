"""SQLite schema 增量迁移回归测试。

防止"模型加列了但 _migrate() 忘记同步"的低级错误（曾经在 spec_revisions.impl_plan_content
上发生过：模型代码新增列，但运行中的 SQLite 老库没有该列，导致 SELECT 报错
``no such column``）。

策略：
1. **真实老库重现**：用裸 SQL 创建一张缺列的旧 spec_revisions 表，跑 init_db()，断言
   迁移后老行可读、新列默认值为空字符串
2. **幂等性**：连跑两次 init_db() 不应抛错（ALTER TABLE 不会重复加列）
3. **未来防漏**：扫描所有 SQLModel 表，断言每个表的 SQLModel 字段都能被 SELECT
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
import sqlalchemy as sa

from harness.storage import db as db_mod
from harness.storage import repo


@pytest.fixture
def legacy_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """构造一个"老版本"数据库：spec_revisions 表故意缺少 impl_plan_content 列。"""
    dbp = tmp_path / "legacy.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbp}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(tmp_path / "artifacts"))

    # 用裸 sqlite3 建一张老 schema 的表（没有 impl_plan_content）
    conn = sqlite3.connect(dbp)
    conn.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            requirement TEXT,
            status TEXT,
            current_gate TEXT,
            attempts_total INTEGER DEFAULT 0,
            created_at TEXT,
            updated_at TEXT
        );
        CREATE TABLE spec_revisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT,
            version INTEGER DEFAULT 1,
            spec_content TEXT DEFAULT '',
            interfaces_content TEXT DEFAULT '',
            feasibility_content TEXT DEFAULT '',
            status TEXT DEFAULT 'pending_review',
            feedback TEXT,
            created_at TEXT
        );
        INSERT INTO tasks (id, requirement, status, current_gate, created_at, updated_at)
        VALUES ('legacy-task', 'old', 'DONE', 'G8_Deliver', '2025-01-01', '2025-01-01');
        INSERT INTO spec_revisions (task_id, version, spec_content, status, created_at)
        VALUES ('legacy-task', 1, '# old spec', 'approved', '2025-01-01');
        """
    )
    conn.commit()
    conn.close()

    db_mod.reset_engine()
    yield dbp
    db_mod.reset_engine()


def test_migrate_adds_missing_impl_plan_column(legacy_db):
    """老库无 impl_plan_content 列 → init_db 自动加列 → 老行可读。"""
    # 迁移前确认列不存在
    conn = sqlite3.connect(legacy_db)
    cols_before = {row[1] for row in conn.execute("PRAGMA table_info(spec_revisions)")}
    assert "impl_plan_content" not in cols_before
    conn.close()

    # 触发迁移
    db_mod.init_db()

    # 迁移后列存在
    conn = sqlite3.connect(legacy_db)
    cols_after = {row[1] for row in conn.execute("PRAGMA table_info(spec_revisions)")}
    assert "impl_plan_content" in cols_after
    conn.close()

    # 老行依然可读，且新列默认空字符串
    rev = repo.get_latest_spec_revision("legacy-task")
    assert rev is not None
    assert rev.spec_content == "# old spec"
    assert rev.impl_plan_content == ""


def test_migrate_idempotent(legacy_db):
    """连续两次 init_db 不应抛 ALTER 重复加列错。"""
    db_mod.init_db()
    db_mod.reset_engine()
    db_mod.init_db()  # 不抛错即可
    rev = repo.get_latest_spec_revision("legacy-task")
    assert rev is not None


def test_all_model_columns_exist_after_init_db(tmp_path, monkeypatch):
    """元规则：fresh init 后，每个 SQLModel 表的 SELECT * 都不能因缺列报错。

    这个断言是"未来加列但忘记加迁移"的早期预警——pytest 一跑就立刻爆红。
    """
    dbp = tmp_path / "fresh.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbp}")
    db_mod.reset_engine()
    db_mod.init_db()

    from harness.storage.models import (
        Artifact,
        LLMCache,
        LLMCall,
        Message,
        SpecRevision,
        Task,
        TaskEvent,
    )

    engine = db_mod.get_engine()
    for model in (Task, TaskEvent, Message, Artifact, LLMCall, LLMCache, SpecRevision):
        table = model.__tablename__
        with engine.connect() as conn:
            db_cols = {
                row[1] for row in conn.execute(sa.text(f"PRAGMA table_info({table})"))
            }
            model_cols = set(model.model_fields.keys())
            missing = model_cols - db_cols
            assert not missing, (
                f"模型 {model.__name__} 在 SQLite 表 {table} 中缺少列 {missing}；"
                "请在 src/harness/storage/db.py 的 _migrate() 中添加 ALTER 项。"
            )
    db_mod.reset_engine()
