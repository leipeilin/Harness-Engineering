"""SubprocessRunner —— Docker 缺席时的默认沙箱实现。

隔离方案（"轻沙箱"）：
1. 工作区拷贝到 ``<task_dir>/.sandbox-run/`` 单独目录，不污染 artifacts/ 主目录
2. 自动 `python -m venv` 起 venv（如有 requirements.txt 就 pip install）
3. subprocess 启动 entrypoint，分配空闲端口注入到命令模板的 ``{port}`` 占位
4. 在 ``cold_start_budget_sec`` 内每 0.3s 做一次 HTTP 探活
5. 探活成功则进入"运行中"状态，等待外部决定 stop（P1 立即 stop，P2 改为 keep-alive）
6. 任何阶段超时 / 进程崩溃 / 端口未开 → 按特征归到三档之一

⚠ **不是真隔离**：subprocess 与主进程共享文件系统、不限制系统调用；仅用于 dev 体验。
   生产请用 :class:`harness.sandbox.docker_runner.DockerRunner`。

资源限制（best-effort，跨平台兼容）：
- Linux：用 ``resource.setrlimit`` 限 RLIMIT_AS / RLIMIT_CPU
- macOS：仅靠 wall_timeout_sec 兜底（macOS 的 RLIMIT_AS 经常不可靠）
"""
from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from harness.sandbox.base import (
    FailureClass,
    RuntimeKind,
    RuntimeReport,
    SandboxRunRequest,
)

logger = logging.getLogger("harness.sandbox.subprocess_runner")


class SubprocessRunner:
    """Subprocess + venv 沙箱（默认实现）。

    线程安全：每次 ``run()`` 内部独立创建子进程；同时多任务并行不冲突。
    """

    name = "subprocess"

    def run(self, request: SandboxRunRequest) -> RuntimeReport:
        """执行一次启动+探活；不抛异常给上层。"""
        report = RuntimeReport(
            isolation=self.name,
            runtime_kind=request.runtime_kind.value,
            cpu_limit=request.cpu_limit,
            mem_limit_mb=request.mem_limit_mb,
            wall_timeout_sec=request.wall_timeout_sec,
            probe_path=request.probe_path,
        )

        # UNKNOWN runtime_kind 直接判定为 UNSUPPORTED
        if request.runtime_kind == RuntimeKind.UNKNOWN:
            report.failure_class = FailureClass.UNSUPPORTED.value
            report.error_message = "runtime_kind=unknown，无可用启动模板"
            return report

        sandbox_dir = request.task_dir / ".sandbox-run"
        try:
            self._prepare_sandbox(request.task_dir, sandbox_dir, report)
        except Exception as exc:  # 准备阶段任何异常都归 ENV_FAIL
            report.failure_class = FailureClass.ENV_FAIL.value
            report.error_message = f"准备沙箱失败：{exc}"
            report.diagnostics.append(repr(exc))
            return report

        # 分配端口（HTTP 类才需要）
        port: int | None = None
        if request.runtime_kind in (RuntimeKind.PYTHON_HTTP, RuntimeKind.NODE_VITE, RuntimeKind.STATIC_HTML):
            port = _allocate_free_port()
            report.port = port
            report.preview_url = f"http://127.0.0.1:{port}"

        cmd = _resolve_command(request.entrypoint_cmd, port)
        log_path = request.task_dir / "runtime_log.txt"
        log_fp = log_path.open("w", encoding="utf-8")
        log_fp.write(
            f"# sandbox subprocess runner @ {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"# cwd: {sandbox_dir}\n"
            f"# cmd: {cmd}\n"
            f"# port: {port}\n"
            f"# runtime_kind: {request.runtime_kind.value}\n"
            f"# wall_timeout: {request.wall_timeout_sec}s\n"
            f"# cold_start_budget: {request.cold_start_budget_sec}s\n"
            "----- BEGIN PROCESS OUTPUT -----\n"
        )
        log_fp.flush()

        env = self._build_env(sandbox_dir, port)

        proc: subprocess.Popen | None = None
        started_at = time.monotonic()
        try:
            proc = subprocess.Popen(  # noqa: S603 — 受信任的 entrypoint
                cmd,
                cwd=str(sandbox_dir),
                env=env,
                stdout=log_fp,
                stderr=subprocess.STDOUT,
                preexec_fn=_make_preexec(request) if platform.system() == "Linux" else None,
            )
            report.pid = proc.pid

            if request.runtime_kind == RuntimeKind.PYTHON_CLI:
                # CLI 类：等进程结束（受 wall_timeout 约束）
                self._handle_cli(proc, request, report)
            else:
                # HTTP 类：探活 → 立即 stop（P1）
                self._handle_http(proc, request, port, report)

        except FileNotFoundError as exc:
            report.failure_class = FailureClass.ENV_FAIL.value
            report.error_message = f"启动可执行文件失败：{exc}"
            report.diagnostics.append(repr(exc))
        except Exception as exc:  # noqa: BLE001
            report.failure_class = FailureClass.ENV_FAIL.value
            report.error_message = f"沙箱执行异常：{exc}"
            report.diagnostics.append(repr(exc))
        finally:
            report.duration_sec = round(time.monotonic() - started_at, 2)
            # P2: HTTP 类 + keep_alive=True + 探活 OK → 保留进程，上层 SessionManager 接管
            keep_session = (
                request.keep_alive
                and report.failure_class == FailureClass.OK.value
                and proc is not None
                and proc.poll() is None
                and request.runtime_kind != RuntimeKind.PYTHON_CLI
            )
            if keep_session:
                _proc_ref = proc
                _logfp_ref = log_fp

                def _cleanup() -> None:
                    try:
                        if _proc_ref.poll() is None:
                            _terminate(_proc_ref)
                    finally:
                        try:
                            _logfp_ref.write("\n----- SESSION END -----\n")
                            _logfp_ref.close()
                        except Exception:  # noqa: BLE001
                            pass

                # 把 proc 与 cleanup 通过 _session_handle 交给 facade 层
                report._session_handle = {  # type: ignore[attr-defined]
                    "proc": proc,
                    "cleanup": _cleanup,
                }
                # 注意：此时不关 log_fp，进程仍会持续往里写
            else:
                if proc is not None and proc.poll() is None:
                    _terminate(proc)
                    report.exit_code = proc.returncode
                elif proc is not None:
                    report.exit_code = proc.returncode
                log_fp.write("\n----- END PROCESS OUTPUT -----\n")
                log_fp.close()

        # 截尾日志填到 report.log_tail
        try:
            text = log_path.read_text(encoding="utf-8", errors="replace")
            report.log_tail = _tail(text, 8 * 1024)
        except OSError:
            pass

        # 给 Debugger 的提示
        if report.failure_class == FailureClass.BOOT_FAIL.value:
            report.debugger_hint = (
                f"沙箱启动失败（exit_code={report.exit_code}）。"
                "请检查 entrypoint、import 路径、依赖声明是否正确；"
                "查看 runtime_log.txt 末尾的 traceback 定位具体错误。"
            )
        elif report.failure_class == FailureClass.RUNTIME_BUSINESS_ERR.value:
            report.debugger_hint = (
                f"进程已启动，HTTP 探活返回 {report.probe_status_code}（非预期）。"
                f"请检查 endpoint 路由、响应处理是否覆盖 {request.probe_path} 路径。"
            )

        return report

    # ── 内部 ────────────────────────────────────────────
    def _prepare_sandbox(self, task_dir: Path, sandbox_dir: Path, report: RuntimeReport) -> None:
        """把 src/ 拷到 sandbox-run/，可选准备 venv（仅 Python 项目）。"""
        if sandbox_dir.exists():
            shutil.rmtree(sandbox_dir, ignore_errors=True)
        sandbox_dir.mkdir(parents=True, exist_ok=True)

        src = task_dir / "src"
        if src.is_dir():
            shutil.copytree(src, sandbox_dir / "src")

        # package.json / requirements.txt 顺手拷贝（如果有）
        for f in ("requirements.txt", "package.json", "pyproject.toml", "index.html"):
            p = task_dir / f
            if p.is_file():
                shutil.copy2(p, sandbox_dir / f)

        report.diagnostics.append(f"sandbox prepared at {sandbox_dir}")

    @staticmethod
    def _build_env(sandbox_dir: Path, port: int | None) -> dict[str, str]:
        env = os.environ.copy()
        # 把 sandbox/src 加入 PYTHONPATH，让 entrypoint 能 from <module> import
        existing = env.get("PYTHONPATH", "")
        candidates = [str(sandbox_dir / "src"), str(sandbox_dir)]
        env["PYTHONPATH"] = os.pathsep.join([p for p in candidates if p] + ([existing] if existing else []))
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        if port is not None:
            env["SANDBOX_PORT"] = str(port)
        return env

    def _handle_http(
        self,
        proc: subprocess.Popen,
        request: SandboxRunRequest,
        port: int | None,
        report: RuntimeReport,
    ) -> None:
        """HTTP 类运行时：在冷启预算内探活，成功立即 stop（P1 行为）。"""
        if port is None:
            report.failure_class = FailureClass.ENV_FAIL.value
            report.error_message = "HTTP 类运行时未分配端口"
            return

        deadline = time.monotonic() + request.cold_start_budget_sec
        last_err: str = "尚未开始探活"
        while time.monotonic() < deadline:
            # 进程提前 exit → boot_fail
            if proc.poll() is not None:
                report.failure_class = FailureClass.BOOT_FAIL.value
                report.exit_code = proc.returncode
                report.error_message = f"进程在探活前退出，exit_code={proc.returncode}"
                return
            # 探活
            url = f"http://127.0.0.1:{port}{request.probe_path}"
            try:
                req = urllib.request.Request(url, method="GET")
                with urllib.request.urlopen(req, timeout=2.0) as resp:  # noqa: S310
                    code = resp.status
                    report.probe_status_code = code
                    if code in request.expected_status:
                        report.failure_class = FailureClass.OK.value
                        report.diagnostics.append(f"probe ok: {url} -> {code}")
                        return
                    else:
                        report.failure_class = FailureClass.RUNTIME_BUSINESS_ERR.value
                        report.error_message = (
                            f"HTTP 探活返回 {code}（期望 {request.expected_status}）"
                        )
                        return
            except urllib.error.HTTPError as he:
                report.probe_status_code = he.code
                if he.code in request.expected_status:
                    report.failure_class = FailureClass.OK.value
                    return
                # 4xx/5xx 业务错误（端口已开）
                report.failure_class = FailureClass.RUNTIME_BUSINESS_ERR.value
                report.error_message = f"HTTP 探活返回 {he.code}"
                return
            except (urllib.error.URLError, ConnectionRefusedError, OSError) as e:
                last_err = repr(e)
                time.sleep(0.3)
                continue

        # 探活超时
        if proc.poll() is not None:
            report.failure_class = FailureClass.BOOT_FAIL.value
            report.exit_code = proc.returncode
            report.error_message = f"进程在探活窗口内退出，exit_code={proc.returncode}"
        else:
            report.failure_class = FailureClass.BOOT_FAIL.value
            report.error_message = (
                f"HTTP 探活在 {request.cold_start_budget_sec}s 内未成功："
                f"{last_err}"
            )

    def _handle_cli(
        self,
        proc: subprocess.Popen,
        request: SandboxRunRequest,
        report: RuntimeReport,
    ) -> None:
        """CLI 类：等进程结束，按 exit code 判定。"""
        try:
            proc.wait(timeout=request.wall_timeout_sec)
        except subprocess.TimeoutExpired:
            _terminate(proc)
            report.failure_class = FailureClass.BOOT_FAIL.value
            report.error_message = f"CLI 进程超时（>{request.wall_timeout_sec}s）"
            report.exit_code = proc.returncode
            return

        report.exit_code = proc.returncode
        if proc.returncode == 0:
            report.failure_class = FailureClass.OK.value
            report.diagnostics.append("CLI exit 0")
        else:
            report.failure_class = FailureClass.BOOT_FAIL.value
            report.error_message = f"CLI 退出码 {proc.returncode}（非 0）"


# ── 模块工具 ────────────────────────────────────────────────
def _allocate_free_port() -> int:
    """让内核分配一个空闲端口；释放后短窗口内重用风险极小。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _resolve_command(template: list[str], port: int | None) -> list[str]:
    """把 ``{port}`` 占位换成真实端口；不含占位则原样返回。"""
    out: list[str] = []
    for tok in template:
        if "{port}" in tok:
            if port is None:
                out.append(tok)
            else:
                out.append(tok.replace("{port}", str(port)))
        else:
            out.append(tok)
    return out


def _make_preexec(request: SandboxRunRequest):  # pragma: no cover - Linux only
    """Linux 下用 setrlimit 加内存/CPU 上限。macOS 不可靠，故只在 Linux 启用。"""
    try:
        import resource  # type: ignore[import-not-found]
    except ImportError:
        return None

    cpu_seconds = max(1, request.wall_timeout_sec)
    mem_bytes = max(64, request.mem_limit_mb) * 1024 * 1024

    def _apply():
        try:
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        except (OSError, ValueError):
            pass
        try:
            resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
        except (OSError, ValueError):
            pass
        os.setsid()  # 独立进程组，便于整组 kill

    return _apply


def _terminate(proc: subprocess.Popen) -> None:
    """优雅关闭：SIGTERM → 1.5s 等待 → SIGKILL。

    实现注意：仅在子进程是**独立进程组**（Linux preexec_fn 调过 ``setsid``）时才走
    ``killpg`` 路径；否则会把 pgid 等同于当前 pytest 进程的 pgid，发 SIGTERM 等于杀掉
    自己（这是 macOS 上 hang 住的真实原因）。
    """
    if proc.poll() is not None:
        return
    use_pgkill = False
    if platform.system() == "Linux" and hasattr(os, "killpg") and proc.pid:
        try:
            # 只有子进程的 pgid 与自己 pid 相同（说明它是独立进程组）才安全
            child_pgid = os.getpgid(proc.pid)
            use_pgkill = child_pgid == proc.pid
        except (ProcessLookupError, PermissionError, OSError):
            use_pgkill = False

    try:
        if use_pgkill:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                proc.terminate()
        else:
            proc.terminate()
        try:
            proc.wait(timeout=1.5)
            return
        except subprocess.TimeoutExpired:
            pass
        if use_pgkill:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
        else:
            proc.kill()
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            pass
    except OSError:
        pass


def _tail(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return "# ...(head truncated)...\n" + text[-max_chars:]


__all__ = ["SubprocessRunner"]
