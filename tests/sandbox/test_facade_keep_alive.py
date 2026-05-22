"""facade keep_alive (P2) 集成测试 —— 不真起 HTTP，用 stub Runner。"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from harness.sandbox import (
    FailureClass,
    RuntimeKind,
    RuntimeReport,
    SandboxRunRequest,
    run_sandbox_for_task,
)
from harness.sandbox.config import SandboxConfig
from harness.sandbox.session import get_session_manager


class _OkKeepAliveRunner:
    """模拟一个 HTTP 类成功启动且 keep_alive 的 Runner：
    通过 _session_handle 交回 dummy proc + cleanup。"""

    name = "subprocess"

    def __init__(self):
        self.calls = 0
        self.cleaned = False
        # 用一个看起来"活着"的伪 proc：poll() 永远返回 None
        class _DummyProc:
            def poll(_):
                return None
        self._proc = _DummyProc()

    def _cleanup(self):
        self.cleaned = True

    def run(self, request: SandboxRunRequest) -> RuntimeReport:
        self.calls += 1
        report = RuntimeReport(
            failure_class=FailureClass.OK.value,
            runtime_kind=request.runtime_kind.value,
            port=39911,
            preview_url="http://127.0.0.1:39911",
            pid=99999,
            isolation="subprocess",
        )
        if request.keep_alive:
            report._session_handle = {
                "proc": self._proc,
                "cleanup": self._cleanup,
            }
        return report


def _mk_python_http(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8"
    )
    return tmp_path


def test_facade_keep_alive_registers_session(tmp_path: Path):
    """keep_alive=True + OK → SessionManager 应能 get 到。"""
    _mk_python_http(tmp_path)
    cfg = SandboxConfig(enabled=True, max_env_retries=0)
    runner = _OkKeepAliveRunner()
    mgr = get_session_manager()
    # 清理可能的同名残留
    mgr.stop("ka-task")

    report = run_sandbox_for_task(
        task_id="ka-task",
        task_dir=tmp_path,
        config=cfg,
        runner=runner,
        keep_alive=True,
    )
    try:
        assert report.failure_class == FailureClass.OK.value
        sess = mgr.get("ka-task")
        assert sess is not None, "session 未被注册到 SessionManager"
        assert sess.port == 39911
        assert sess.preview_url == "http://127.0.0.1:39911"
        # _session_handle 应已被清空，避免 to_dict 误带出来
        assert getattr(report, "_session_handle", None) is None
        # to_dict 不应包含 _ 开头字段
        d = report.to_dict()
        assert all(not k.startswith("_") for k in d.keys())
    finally:
        mgr.stop("ka-task")
    assert runner.cleaned is True


def test_facade_no_keep_alive_does_not_register(tmp_path: Path):
    """默认 keep_alive=False → 不注册（哪怕 _session_handle 没填）。"""
    _mk_python_http(tmp_path)
    cfg = SandboxConfig(enabled=True, max_env_retries=0)
    runner = _OkKeepAliveRunner()
    mgr = get_session_manager()
    mgr.stop("nk-task")

    run_sandbox_for_task(
        task_id="nk-task",
        task_dir=tmp_path,
        config=cfg,
        runner=runner,
        # keep_alive 默认 False
    )
    assert mgr.get("nk-task") is None
    assert runner.cleaned is False  # cleanup 没被调用，因为 runner 也没填 handle


def test_facade_keep_alive_overwrites_old_session(tmp_path: Path):
    """同 task 二次启动 → 老会话被回收，新会话生效。"""
    _mk_python_http(tmp_path)
    cfg = SandboxConfig(enabled=True, max_env_retries=0)
    mgr = get_session_manager()
    mgr.stop("ow-task")

    r1 = _OkKeepAliveRunner()
    run_sandbox_for_task(
        task_id="ow-task",
        task_dir=tmp_path,
        config=cfg,
        runner=r1,
        keep_alive=True,
    )
    sess1 = mgr.get("ow-task")
    assert sess1 is not None

    r2 = _OkKeepAliveRunner()
    run_sandbox_for_task(
        task_id="ow-task",
        task_dir=tmp_path,
        config=cfg,
        runner=r2,
        keep_alive=True,
    )
    try:
        sess2 = mgr.get("ow-task")
        assert sess2 is not None
        # 第一个 runner 的 cleanup 应当被触发（被新会话顶替时）
        assert r1.cleaned is True
        # 第二个还活着
        assert r2.cleaned is False
    finally:
        mgr.stop("ow-task")
