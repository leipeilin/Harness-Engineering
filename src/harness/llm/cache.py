"""Prompt 缓存协议与默认 SQLite 实现。

协议设计刻意简单，便于未来替换：
- ``get(key) -> CachedResponse | None``
- ``put(key, value, ttl_sec)``
- ``stats()`` —— hit/miss/size，可选

升级路径（都不需要改 LLMClient）：
- ``RedisCache`` —— 分布式部署
- ``SemanticCache`` —— 基于 embedding 的相似度匹配
- ``TieredCache`` —— 多级组合
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Protocol, runtime_checkable

from sqlmodel import select

from harness.llm.schemas import CachedResponse
from harness.storage.db import session_scope
from harness.storage.models import LLMCache

logger = logging.getLogger("harness.llm.cache")


def make_cache_key(
    *,
    model: str,
    system: str,
    user: str,
    temperature: float,
    schema_name: str,
) -> str:
    """稳定 hash；**不含 task_id**，便于跨任务复用同 prompt。"""
    raw = f"{model}||{temperature:.4f}||{schema_name}||{system}||{user}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@runtime_checkable
class PromptCache(Protocol):
    """所有缓存后端只需实现两个方法。"""

    def get(self, key: str) -> CachedResponse | None: ...

    def put(self, key: str, value: CachedResponse, ttl_sec: int | None = None) -> None: ...


class NullCache:
    """禁用缓存（CI/测试）。"""

    def get(self, key: str) -> CachedResponse | None:  # noqa: ARG002
        return None

    def put(  # noqa: ARG002
        self, key: str, value: CachedResponse, ttl_sec: int | None = None
    ) -> None:
        return None


class SQLiteCache:
    """复用 harness.db 的一张 ``llm_cache`` 表。~40 行，够用。"""

    def __init__(self, default_ttl_sec: int = 7 * 86400):
        self.default_ttl_sec = default_ttl_sec

    def get(self, key: str) -> CachedResponse | None:
        with session_scope() as s:
            row = s.get(LLMCache, key)
            if row is None:
                return None
            if row.expires_at is not None and row.expires_at < _utcnow():
                # 过期就删
                s.delete(row)
                return None
            return CachedResponse(
                model=row.model,
                response_json=row.response_json,
                tokens_in=row.tokens_in,
                tokens_out=row.tokens_out,
            )

    def put(self, key: str, value: CachedResponse, ttl_sec: int | None = None) -> None:
        ttl = ttl_sec if ttl_sec is not None else self.default_ttl_sec
        expires = _utcnow() + timedelta(seconds=ttl) if ttl > 0 else None
        with session_scope() as s:
            row = s.get(LLMCache, key)
            if row is None:
                row = LLMCache(
                    cache_key=key,
                    model=value.model,
                    response_json=value.response_json,
                    tokens_in=value.tokens_in,
                    tokens_out=value.tokens_out,
                    expires_at=expires,
                )
            else:
                row.model = value.model
                row.response_json = value.response_json
                row.tokens_in = value.tokens_in
                row.tokens_out = value.tokens_out
                row.expires_at = expires
                row.created_at = _utcnow()
            s.add(row)

    # 便捷：清库（测试用）
    def clear(self) -> int:
        with session_scope() as s:
            rows = list(s.exec(select(LLMCache)).all())
            for r in rows:
                s.delete(r)
            return len(rows)


def build_cache(backend: str = "sqlite", *, ttl_sec: int = 7 * 86400) -> PromptCache:
    """根据配置造一个缓存实例。未实现的 backend 降级为 Null。"""
    if backend == "sqlite":
        return SQLiteCache(default_ttl_sec=ttl_sec)
    if backend in ("null", "none", "off"):
        return NullCache()
    if backend == "redis":  # pragma: no cover
        logger.warning("redis cache 尚未实现，退回 SQLiteCache")
        return SQLiteCache(default_ttl_sec=ttl_sec)
    if backend == "semantic":  # pragma: no cover
        logger.warning("semantic cache 尚未实现，退回 SQLiteCache")
        return SQLiteCache(default_ttl_sec=ttl_sec)
    logger.warning("未知 cache backend=%r，退回 NullCache", backend)
    return NullCache()


__all__ = [
    "PromptCache",
    "NullCache",
    "SQLiteCache",
    "build_cache",
    "make_cache_key",
]
