"""P2: Sandbox 会话管理器（进程级单例）。

P1 的 subprocess_runner 探活成功后立即 stop —— 满足"判定能不能起得来"的需求。
P2 起，HTTP 类沙箱**保留进程**，让前端能通过反向代理实时访问。

核心抽象：
- :class:`SandboxSession` —— 一次会话的句柄（task_id + popen + 端口 + TTL）
- :class:`SessionManager` —— 全局单例，登记/查询/回收会话；保证：
  - 同一 task_id 仅持有一个活跃会话（再次启动会先回收旧的）
  - 全局并发上限（`HARNESS_SANDBOX_MAX_SESSIONS`，默认 4）
  - 空闲 TTL（`HARNESS_SANDBOX_SESSION_TTL_SEC`，默认 300s）；后台 reaper 定时清理
  - 进程意外退出时自动登记为"died"，下次访问会被回收

线程安全：用 ``threading.RLock`` 保护内部 map；reaper 是 daemon 线程，进程退出自然死。
"""
from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger("harness.sandbox.session")


def _env_int(name: str, default: int) -> int:
    v = os.environ.get(name)
    if v is None:
        return default
    try:
        return int(v)
    except ValueError:
        return default


_MAX_SESSIONS = _env_int("HARNESS_SANDBOX_MAX_SESSIONS", 4)
_TTL_SEC = _env_int("HARNESS_SANDBOX_SESSION_TTL_SEC", 300)
_REAPER_INTERVAL = 5  # 秒


@dataclass
class SandboxSession:
    """一次活跃的沙箱会话。

    ``proc`` 不会被序列化；外部消费者只看 ``task_id`` / ``port`` / ``preview_url``。
    """

    task_id: str
    port: int
    pid: int
    started_at: float
    last_access_at: float
    runtime_kind: str
    isolation: str
    proc: Optional[subprocess.Popen] = field(default=None, repr=False)
    # 内部清理回调（terminate proc + 关闭日志句柄等）
    _cleanup: Optional[callable] = field(default=None, repr=False)

    @property
    def preview_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def alive(self) -> bool:
        if self.proc is None:
            return False
        return self.proc.poll() is None

    def touch(self) -> None:
        self.last_access_at = time.time()

    def stop(self) -> None:
        """终止本会话；幂等。"""
        cb = self._cleanup
        self._cleanup = None
        if cb is not None:
            try:
                cb()
            except Exception:  # noqa: BLE001
                logger.exception("session cleanup failed: task=%s", self.task_id)


class SessionManager:
    """进程级单例。线程安全。

    - 启动时拉起一个 daemon reaper 线程，每 5s 扫一次过期会话
    - 容量满时拒绝新注册（调用方应该把 OK 降级为 BOOT_FAIL/ENV_FAIL 或排队）
    """

    _instance: "SessionManager | None" = None
    _instance_lock = threading.Lock()

    def __init__(self) -> None:
        self._sessions: dict[str, SandboxSession] = {}
        self._lock = threading.RLock()
        self._reaper_started = False

    @classmethod
    def instance(cls) -> "SessionManager":
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    inst = cls()
                    inst._start_reaper()
                    cls._instance = inst
        return cls._instance

    # ── 公共 API ────────────────────────────────────
    def register(self, session: SandboxSession) -> None:
        """登记一个新会话；同 task_id 已存在则先回收旧的。容量满则抛 RuntimeError。"""
        with self._lock:
            existing = self._sessions.get(session.task_id)
            if existing is not None:
                logger.info("session: replacing existing session for task=%s", session.task_id)
                self._drop_locked(session.task_id)
            if len(self._sessions) >= _MAX_SESSIONS:
                raise RuntimeError(
                    f"sandbox sessions reached limit ({_MAX_SESSIONS}); "
                    "stop another preview first"
                )
            self._sessions[session.task_id] = session
            logger.info(
                "session: registered task=%s port=%s pid=%s active=%d",
                session.task_id, session.port, session.pid, len(self._sessions),
            )

    def get(self, task_id: str, *, touch: bool = True) -> SandboxSession | None:
        with self._lock:
            sess = self._sessions.get(task_id)
            if sess is None:
                return None
            if not sess.alive:
                logger.info("session: %s died, dropping", task_id)
                self._drop_locked(task_id)
                return None
            if touch:
                sess.touch()
            return sess

    def stop(self, task_id: str) -> bool:
        """主动停止一个会话；不存在返回 False。"""
        with self._lock:
            return self._drop_locked(task_id)

    def list_active(self) -> list[SandboxSession]:
        with self._lock:
            return [s for s in self._sessions.values() if s.alive]

    def shutdown(self) -> None:
        """进程退出时调用：把所有会话 kill 掉。"""
        with self._lock:
            for tid in list(self._sessions.keys()):
                self._drop_locked(tid)

    # ── 内部 ────────────────────────────────────────
    def _drop_locked(self, task_id: str) -> bool:
        sess = self._sessions.pop(task_id, None)
        if sess is None:
            return False
        try:
            sess.stop()
        except Exception:  # noqa: BLE001
            logger.exception("drop session: cleanup raised, ignored")
        return True

    def _start_reaper(self) -> None:
        if self._reaper_started:
            return
        self._reaper_started = True
        t = threading.Thread(
            target=self._reaper_loop, name="sandbox-session-reaper", daemon=True
        )
        t.start()

    def _reaper_loop(self) -> None:
        while True:
            try:
                time.sleep(_REAPER_INTERVAL)
                self._reap_once()
            except Exception:  # noqa: BLE001
                logger.exception("reaper iteration failed; continuing")

    def _reap_once(self) -> None:
        now = time.time()
        with self._lock:
            for tid in list(self._sessions.keys()):
                sess = self._sessions.get(tid)
                if sess is None:
                    continue
                if not sess.alive:
                    logger.info("reaper: %s died (pid gone), dropping", tid)
                    self._drop_locked(tid)
                    continue
                idle = now - sess.last_access_at
                if idle > _TTL_SEC:
                    logger.info(
                        "reaper: %s idle %ds > ttl %ds, stopping",
                        tid, int(idle), _TTL_SEC,
                    )
                    self._drop_locked(tid)


def get_session_manager() -> SessionManager:
    """便捷工厂，等价于 ``SessionManager.instance()``。"""
    return SessionManager.instance()


__all__ = [
    "SandboxSession",
    "SessionManager",
    "get_session_manager",
]
