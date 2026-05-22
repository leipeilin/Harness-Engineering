"""SessionManager 单元测试 (P2)。

只测纯逻辑层；不真起 HTTP 进程，只用 Popen 起一个 ``sleep`` 子进程作为 stub。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from harness.sandbox.session import (
    SandboxSession,
    SessionManager,
    get_session_manager,
)


def _spawn_dummy() -> subprocess.Popen:
    """起一个会乖乖等终止的子进程（跨平台用 sys.executable 跑 sleep）。"""
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
    )


def _make_session(tid: str, port: int = 12345) -> tuple[SandboxSession, subprocess.Popen]:
    proc = _spawn_dummy()
    cleaned = {"flag": False}

    def _cleanup() -> None:
        cleaned["flag"] = True
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()

    now = time.time()
    sess = SandboxSession(
        task_id=tid,
        port=port,
        pid=proc.pid,
        started_at=now,
        last_access_at=now,
        runtime_kind="python_http",
        isolation="subprocess",
        proc=proc,
        _cleanup=_cleanup,
    )
    sess._cleanup_flag = cleaned  # type: ignore[attr-defined]  仅供测试取用
    return sess, proc


@pytest.fixture
def fresh_manager(monkeypatch):
    """每个用例都拿一个干净的 SessionManager（重置类单例 + 容量）。"""
    # 容量调小便于测试
    monkeypatch.setenv("HARNESS_SANDBOX_MAX_SESSIONS", "2")
    monkeypatch.setenv("HARNESS_SANDBOX_SESSION_TTL_SEC", "60")
    # 重要：必须重新导入模块让 env 生效
    import importlib

    import harness.sandbox.session as session_mod

    importlib.reload(session_mod)

    mgr = session_mod.SessionManager()
    yield mgr, session_mod
    mgr.shutdown()


def test_register_and_get(fresh_manager):
    mgr, mod = fresh_manager
    sess, proc = _make_session("task-A")
    try:
        mgr.register(sess)
        got = mgr.get("task-A")
        assert got is sess
        assert got.alive
    finally:
        mgr.stop("task-A")
        proc.wait(timeout=5)


def test_register_replaces_existing(fresh_manager):
    """同 task_id 再次 register 会回收旧会话。"""
    mgr, mod = fresh_manager
    sess1, p1 = _make_session("task-X")
    sess2, p2 = _make_session("task-X", port=22222)
    try:
        mgr.register(sess1)
        mgr.register(sess2)
        # 旧会话应该被 cleanup
        assert sess1._cleanup_flag["flag"] is True  # type: ignore[attr-defined]
        # 当前持有的是新会话
        assert mgr.get("task-X") is sess2
    finally:
        mgr.stop("task-X")
        p1.wait(timeout=5)
        p2.wait(timeout=5)


def test_capacity_limit(fresh_manager):
    """容量满时 register 抛 RuntimeError，且不污染现有会话。"""
    mgr, mod = fresh_manager
    sa, pa = _make_session("a")
    sb, pb = _make_session("b")
    sc, pc = _make_session("c")
    try:
        mgr.register(sa)
        mgr.register(sb)
        with pytest.raises(RuntimeError, match="limit"):
            mgr.register(sc)
        # 旧会话仍在
        assert mgr.get("a") is sa
        assert mgr.get("b") is sb
    finally:
        # 第三个没注册成功，自己 kill 掉
        if pc.poll() is None:
            pc.terminate()
            pc.wait(timeout=5)
        mgr.shutdown()
        pa.wait(timeout=5)
        pb.wait(timeout=5)


def test_dead_proc_dropped_on_get(fresh_manager):
    """会话进程意外退出后，下一次 get 会自动剔除并返回 None。"""
    mgr, mod = fresh_manager
    sess, proc = _make_session("dead")
    mgr.register(sess)
    proc.terminate()
    proc.wait(timeout=5)
    assert mgr.get("dead") is None
    assert mgr.get("dead") is None  # 幂等


def test_stop_is_idempotent(fresh_manager):
    mgr, mod = fresh_manager
    sess, proc = _make_session("S")
    mgr.register(sess)
    assert mgr.stop("S") is True
    assert mgr.stop("S") is False
    proc.wait(timeout=5)


def test_touch_updates_last_access(fresh_manager):
    mgr, mod = fresh_manager
    sess, proc = _make_session("T")
    try:
        mgr.register(sess)
        t0 = sess.last_access_at
        time.sleep(0.05)
        mgr.get("T")  # 默认 touch=True
        assert sess.last_access_at > t0
    finally:
        mgr.stop("T")
        proc.wait(timeout=5)


def test_shutdown_kills_all(fresh_manager):
    mgr, mod = fresh_manager
    sa, pa = _make_session("a")
    sb, pb = _make_session("b")
    mgr.register(sa)
    mgr.register(sb)
    mgr.shutdown()
    pa.wait(timeout=5)
    pb.wait(timeout=5)
    assert sa._cleanup_flag["flag"] is True  # type: ignore[attr-defined]
    assert sb._cleanup_flag["flag"] is True  # type: ignore[attr-defined]


def test_singleton():
    """instance() 始终返回同一个对象。"""
    a = get_session_manager()
    b = get_session_manager()
    assert a is b
