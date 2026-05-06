"""SQLite 初始化与会话上下文。"""
from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlmodel import Session, SQLModel, create_engine

from harness.storage import models  # noqa: F401  —— 保证 metadata 被注册

DEFAULT_DB_PATH = Path("./var/harness.db")
_engine = None
_current_url: str | None = None


def _build_url(path: Path | str | None) -> str:
    env = os.environ.get("DATABASE_URL")
    if env:
        return env
    if path is None:
        path = DEFAULT_DB_PATH
    p = Path(path)
    return f"sqlite:///{p}"


def init_db(path: Path | str | None = None) -> None:
    """建库 + 建表；幂等。"""
    global _engine, _current_url
    url = _build_url(path)
    if url.startswith("sqlite:///"):
        db_file = Path(url.removeprefix("sqlite:///"))
        db_file.parent.mkdir(parents=True, exist_ok=True)
    _engine = create_engine(url, echo=False, connect_args={"check_same_thread": False})
    _current_url = url
    SQLModel.metadata.create_all(_engine)


def get_engine():
    if _engine is None:
        init_db()
    return _engine


@contextmanager
def session_scope() -> Iterator[Session]:
    engine = get_engine()
    session = Session(engine, expire_on_commit=False)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def reset_engine() -> None:
    """测试用：重置全局 engine，下一次 init_db 换库。"""
    global _engine, _current_url
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _current_url = None
