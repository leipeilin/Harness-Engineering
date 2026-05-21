"""SubprocessRunner 单元测试（P1）。

覆盖：
- detect_runtime_kind 启发式：FastAPI / CLI 入口 / index.html / vue / 兜底 UNKNOWN
- SubprocessRunner.run 三档分类：
  1) UNSUPPORTED：runtime_kind=UNKNOWN
  2) BOOT_FAIL：HTTP 入口立即崩溃（python 故意 raise）
  3) OK：HTTP 入口起 http.server，探活 200
  4) BOOT_FAIL：HTTP 探活窗口内进程不开端口
- facade env_retry：第一次 ENV_FAIL，第二次 OK
"""
from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import pytest

from harness.sandbox import (
    FailureClass,
    RuntimeKind,
    RuntimeReport,
    SandboxRunRequest,
    detect_runtime_kind,
    run_sandbox_for_task,
)
from harness.sandbox.config import SandboxConfig
from harness.sandbox.subprocess_runner import SubprocessRunner


# ── detect_runtime_kind ────────────────────────────────────
def test_detect_unknown_for_empty_dir(tmp_path: Path):
    assert detect_runtime_kind(tmp_path) == RuntimeKind.UNKNOWN


def test_detect_python_http_via_impl_plan(tmp_path: Path):
    (tmp_path / "impl_plan.md").write_text(
        "# Plan\n\n## 技术栈\n- Python 3.12 + FastAPI\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("# placeholder\n", encoding="utf-8")
    assert detect_runtime_kind(tmp_path) == RuntimeKind.PYTHON_HTTP


def test_detect_python_http_via_imports(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8"
    )
    assert detect_runtime_kind(tmp_path) == RuntimeKind.PYTHON_HTTP


def test_detect_python_cli_via_main_block(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text(
        'if __name__ == "__main__":\n    print("hi")\n', encoding="utf-8"
    )
    assert detect_runtime_kind(tmp_path) == RuntimeKind.PYTHON_CLI


def test_detect_node_vite_via_vue(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "App.vue").write_text("<template></template>", encoding="utf-8")
    assert detect_runtime_kind(tmp_path) == RuntimeKind.NODE_VITE


def test_detect_static_html(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "index.html").write_text("<html/>", encoding="utf-8")
    assert detect_runtime_kind(tmp_path) == RuntimeKind.STATIC_HTML


def test_detect_walking_skeleton_stub_returns_unknown(tmp_path: Path):
    """walking-skeleton stub：一个孤零零的 hello() → 不应误识别为 CLI/HTTP。"""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "hello.py").write_text(
        'def hello() -> str:\n    return "ok"\n', encoding="utf-8"
    )
    assert detect_runtime_kind(tmp_path) == RuntimeKind.UNKNOWN


# ── SubprocessRunner.run ────────────────────────────────────
def _mk_request(
    tmp_path: Path,
    runtime_kind: RuntimeKind,
    cmd: list[str],
    *,
    cold_start: int = 5,
    wall_timeout: int = 10,
) -> SandboxRunRequest:
    return SandboxRunRequest(
        task_id="test-task",
        task_dir=tmp_path,
        runtime_kind=runtime_kind,
        entrypoint_cmd=cmd,
        cold_start_budget_sec=cold_start,
        wall_timeout_sec=wall_timeout,
        max_env_retries=0,
    )


def test_runner_unsupported_for_unknown_kind(tmp_path: Path):
    req = _mk_request(tmp_path, RuntimeKind.UNKNOWN, ["echo", "x"])
    report = SubprocessRunner().run(req)
    assert report.failure_class == FailureClass.UNSUPPORTED.value


def test_runner_boot_fail_when_entrypoint_crashes(tmp_path: Path):
    """python 入口立即 raise → boot_fail。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "boom.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    req = _mk_request(
        tmp_path,
        RuntimeKind.PYTHON_HTTP,
        [sys.executable, "src/boom.py"],
        cold_start=4,
    )
    report = SubprocessRunner().run(req)
    assert report.failure_class == FailureClass.BOOT_FAIL.value
    assert report.exit_code is not None and report.exit_code != 0


def test_runner_ok_for_http_server(tmp_path: Path):
    """启动 stdlib http.server，预期探活 200。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "index.html").write_text("<html><body>hello</body></html>", encoding="utf-8")
    req = _mk_request(
        tmp_path,
        RuntimeKind.PYTHON_HTTP,
        [sys.executable, "-m", "http.server", "{port}", "--directory", "src"],
        cold_start=8,
    )
    report = SubprocessRunner().run(req)
    assert report.failure_class == FailureClass.OK.value, report.error_message
    assert report.port and report.port > 0
    assert report.preview_url and "127.0.0.1" in report.preview_url
    assert report.probe_status_code in (200, 301, 302)


def test_runner_boot_fail_when_port_never_opens(tmp_path: Path):
    """启动一个只 sleep 的进程，永远不开端口 → cold_start 超时 → boot_fail。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "sleep.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    req = _mk_request(
        tmp_path,
        RuntimeKind.PYTHON_HTTP,
        [sys.executable, "src/sleep.py"],
        cold_start=2,
    )
    report = SubprocessRunner().run(req)
    assert report.failure_class == FailureClass.BOOT_FAIL.value
    assert "未成功" in report.error_message or "退出" in report.error_message


def test_runner_cli_ok_for_zero_exit(tmp_path: Path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "ok.py").write_text("print('done')\n", encoding="utf-8")
    req = _mk_request(
        tmp_path,
        RuntimeKind.PYTHON_CLI,
        [sys.executable, "src/ok.py"],
        wall_timeout=5,
    )
    report = SubprocessRunner().run(req)
    assert report.failure_class == FailureClass.OK.value
    assert report.exit_code == 0


def test_runner_cli_boot_fail_for_nonzero_exit(tmp_path: Path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "bad.py").write_text("import sys; sys.exit(7)\n", encoding="utf-8")
    req = _mk_request(
        tmp_path,
        RuntimeKind.PYTHON_CLI,
        [sys.executable, "src/bad.py"],
        wall_timeout=5,
    )
    report = SubprocessRunner().run(req)
    assert report.failure_class == FailureClass.BOOT_FAIL.value
    assert report.exit_code == 7


# ── facade：env_retry 与 disabled / unsupported ───────────────
class _FlakyRunner:
    """前 N 次 ENV_FAIL，之后 OK。用于 facade 重试覆盖。"""

    name = "subprocess"

    def __init__(self, fail_n: int = 1):
        self.fail_n = fail_n
        self.calls = 0

    def run(self, request: SandboxRunRequest) -> RuntimeReport:
        self.calls += 1
        if self.calls <= self.fail_n:
            return RuntimeReport(
                failure_class=FailureClass.ENV_FAIL.value,
                runtime_kind=request.runtime_kind.value,
                error_message=f"flaky env (attempt {self.calls})",
            )
        return RuntimeReport(
            failure_class=FailureClass.OK.value,
            runtime_kind=request.runtime_kind.value,
            port=12345,
            preview_url="http://127.0.0.1:12345",
        )


def test_facade_disabled_short_circuit(tmp_path: Path):
    cfg = SandboxConfig(enabled=False)
    report = run_sandbox_for_task(
        task_id="x", task_dir=tmp_path, config=cfg,
    )
    assert report.failure_class == FailureClass.DISABLED.value
    # 写盘
    assert (tmp_path / "runtime.json").is_file()


def test_facade_unsupported_when_no_runtime_kind(tmp_path: Path):
    cfg = SandboxConfig(enabled=True, max_env_retries=0)
    report = run_sandbox_for_task(
        task_id="x", task_dir=tmp_path, config=cfg,
    )
    assert report.failure_class == FailureClass.UNSUPPORTED.value


def test_facade_env_retry_then_ok(tmp_path: Path):
    """env_fail 触发本地 retry，第二次成功。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    cfg = SandboxConfig(enabled=True, max_env_retries=2)
    runner = _FlakyRunner(fail_n=1)
    report = run_sandbox_for_task(
        task_id="x", task_dir=tmp_path, config=cfg, runner=runner,
    )
    assert report.failure_class == FailureClass.OK.value
    assert runner.calls == 2  # 一次失败 + 一次成功
    assert report.env_retry_count == 1


def test_facade_env_retry_exhausted(tmp_path: Path):
    """env_fail 持续失败到上限 → 最后一份报告里 failure_class 仍是 env_fail。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    cfg = SandboxConfig(enabled=True, max_env_retries=1)
    runner = _FlakyRunner(fail_n=99)  # 永不成功
    report = run_sandbox_for_task(
        task_id="x", task_dir=tmp_path, config=cfg, runner=runner,
    )
    assert report.failure_class == FailureClass.ENV_FAIL.value
    assert runner.calls == 2  # 初次 + 1 次重试
