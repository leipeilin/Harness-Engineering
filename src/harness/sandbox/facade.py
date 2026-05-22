"""Sandbox Facade —— 高层入口，engine.py 与外部测试用例都通过本模块调用。

职责：
1. 读 :class:`SandboxConfig` + :func:`detect_runtime_kind` 决定 RuntimeKind
2. 选 Runner（docker / subprocess），依赖 / Daemon 不可用时自动 fallback
3. 装配 :class:`SandboxRunRequest`：注入 entrypoint 模板、资源限额、探活路径
4. 跑一次或多次（``ENV_FAIL`` 触发本地 retry，最多 ``max_env_retries`` 次）
5. 落盘 ``runtime.json`` + 已经由 Runner 写好的 ``runtime_log.txt``
6. 返回最终 :class:`RuntimeReport` 给调用方决定路由

调用方（engine.py）拿到 RuntimeReport 后只需看 ``failure_class``：
- ``OK`` → 进入 G8_Deliver
- ``BOOT_FAIL`` / ``RUNTIME_BUSINESS_ERR`` → 走 Debugger rewind
- ``ENV_FAIL`` （重试耗尽后） → 走 Debugger（用尽后升级）
- ``DISABLED`` / ``UNSUPPORTED`` → 直接放行
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from harness.sandbox.base import (
    FailureClass,
    RuntimeKind,
    RuntimeReport,
    SandboxRunRequest,
    SandboxRunner,
    detect_runtime_kind,
)
from harness.sandbox.config import SandboxConfig, load_sandbox_config

logger = logging.getLogger("harness.sandbox.facade")


def _select_runner(cfg: SandboxConfig) -> SandboxRunner:
    """根据配置选择 Runner，自动 fallback 到 subprocess。"""
    if cfg.isolation == "docker":
        # 延迟 import：避免没装 docker SDK 时的 ImportError
        from harness.sandbox.docker_runner import DockerRunner

        if DockerRunner.available():
            return DockerRunner()
        logger.warning("docker isolation requested but unavailable; fallback to subprocess")

    from harness.sandbox.subprocess_runner import SubprocessRunner

    return SubprocessRunner()


def _entrypoint_for(kind: RuntimeKind, cfg: SandboxConfig) -> list[str]:
    """从配置取启动模板；缺失时给一个保守默认。"""
    raw = cfg.entrypoint_templates.get(kind.value)
    if raw:
        return list(raw)
    # 默认兜底
    if kind == RuntimeKind.PYTHON_HTTP:
        return ["python", "-m", "uvicorn", "src.app:app", "--host", "127.0.0.1", "--port", "{port}"]
    if kind == RuntimeKind.PYTHON_CLI:
        return ["python", "-m", "src"]
    if kind == RuntimeKind.NODE_VITE:
        return ["npx", "vite", "--host", "127.0.0.1", "--port", "{port}"]
    if kind == RuntimeKind.STATIC_HTML:
        return ["python", "-m", "http.server", "{port}", "--directory", "src"]
    return []


def _persist_runtime_json(task_dir: Path, report: RuntimeReport) -> None:
    """把 RuntimeReport 落到 ``<task_dir>/runtime.json``（覆盖式写）。"""
    out = task_dir / "runtime.json"
    try:
        out.write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning("write runtime.json failed: %s", exc)


# ── P4：NODE_VITE 前置准备 ─────────────────────────────────
def _which(prog: str) -> str | None:
    import shutil
    return shutil.which(prog)


def _prepare_node_env(task_dir: Path, cfg: SandboxConfig) -> RuntimeReport | None:
    """对 node_vite 任务做"先于 vite 启动"的环境准备。

    返回 ``None`` 表示"准备就绪，可以让 runner 跑"；返回 ``RuntimeReport`` 则是
    一个已经注定失败的报告（facade 直接落盘并返回，不再调 runner）。

    步骤：
    1. 项目须有 ``src`` 或 ``package.json``——否则视为 detect 误判，回退 UNSUPPORTED
    2. ``node`` / ``npm`` 必须在 PATH；缺一即 ENV_FAIL（提示用户安装 Node）
    3. 若 ``package.json`` 存在但 ``node_modules`` 缺失 → ``npm install --silent``
       超时阈值取 ``cold_start_budget_sec * 3``，最少 90s
    """
    import subprocess as _sp
    src = task_dir / "src"
    pkg = task_dir / "package.json"
    pkg_in_src = src / "package.json"
    if not src.is_dir() and not pkg.is_file():
        rep = RuntimeReport(
            failure_class=FailureClass.UNSUPPORTED.value,
            runtime_kind=RuntimeKind.NODE_VITE.value,
            error_message="node_vite 任务但缺 src/ 与 package.json",
        )
        return rep

    if _which("node") is None or _which("npm") is None:
        rep = RuntimeReport(
            failure_class=FailureClass.ENV_FAIL.value,
            runtime_kind=RuntimeKind.NODE_VITE.value,
            error_message="本机未安装 Node.js（需要 node + npm 才能运行 vite 预览）",
            debugger_hint="请安装 Node 18+；或将任务实现切换为 static_html / python_http",
        )
        return rep

    target_pkg = pkg if pkg.is_file() else (pkg_in_src if pkg_in_src.is_file() else None)
    if target_pkg is None:
        # 没有 package.json，纯 vue/ts 文件不能直接 vite —— 视为 ENV_FAIL
        rep = RuntimeReport(
            failure_class=FailureClass.ENV_FAIL.value,
            runtime_kind=RuntimeKind.NODE_VITE.value,
            error_message="未找到 package.json，无法 npm install + vite",
            debugger_hint="Generator 应在 src/ 或任务根目录生成 package.json（含 dev: vite）",
        )
        return rep

    pkg_dir = target_pkg.parent
    node_modules = pkg_dir / "node_modules"
    if node_modules.is_dir():
        return None  # 已就绪

    timeout = max(90, cfg.cold_start_budget_sec * 3)
    try:
        completed = _sp.run(  # noqa: S603 — 受信任的 npm install
            ["npm", "install", "--silent", "--no-audit", "--no-fund"],
            cwd=str(pkg_dir),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except _sp.TimeoutExpired:
        return RuntimeReport(
            failure_class=FailureClass.ENV_FAIL.value,
            runtime_kind=RuntimeKind.NODE_VITE.value,
            error_message=f"npm install 超时（>{timeout}s）",
            debugger_hint="网络可能受限；可在本机预先 npm install 后重试，或手动设置 npm 镜像",
        )
    except FileNotFoundError as exc:
        return RuntimeReport(
            failure_class=FailureClass.ENV_FAIL.value,
            runtime_kind=RuntimeKind.NODE_VITE.value,
            error_message=f"npm 启动失败：{exc}",
        )

    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout or "")[-2048:]
        return RuntimeReport(
            failure_class=FailureClass.ENV_FAIL.value,
            runtime_kind=RuntimeKind.NODE_VITE.value,
            error_message=f"npm install 失败 exit_code={completed.returncode}",
            log_tail=tail,
            debugger_hint="检查 package.json 依赖列表与 npm 镜像配置",
        )
    return None


def run_sandbox_for_task(
    *,
    task_id: str,
    task_dir: Path,
    config: SandboxConfig | None = None,
    runner: SandboxRunner | None = None,
    keep_alive: bool = False,
) -> RuntimeReport:
    """对单个任务跑一次沙箱（含 env_fail 的本地 retry）。

    ``runner`` 参数主要用于测试注入；正常调用应让 facade 自动选 Runner。

    当 ``keep_alive=True`` 且 HTTP 探活成功时，会把进程交给
    :class:`harness.sandbox.session.SessionManager` 接管，调用方可通过
    ``preview_url`` 反代访问；老会话（同 task_id）会被自动回收。
    """
    cfg = config or load_sandbox_config()

    # 总开关
    if not cfg.enabled:
        report = RuntimeReport(failure_class=FailureClass.DISABLED.value)
        report.error_message = "sandbox.enabled=false，已跳过 G7_5_Sandbox"
        _persist_runtime_json(task_dir, report)
        return report

    # 推导 runtime kind
    kind = detect_runtime_kind(task_dir)
    if kind == RuntimeKind.UNKNOWN:
        report = RuntimeReport(
            failure_class=FailureClass.UNSUPPORTED.value,
            runtime_kind=kind.value,
        )
        report.error_message = "无法识别 runtime_kind（impl_plan 无 framework 提示且 src/ 无明显特征）"
        _persist_runtime_json(task_dir, report)
        return report

    actual_runner = runner or _select_runner(cfg)

    # P4: NODE_VITE 环境准备——缺 node_modules 时先跑 npm install
    # 失败会倒成 ENV_FAIL；npm 未安装会被提示
    if kind == RuntimeKind.NODE_VITE:
        prep = _prepare_node_env(task_dir, cfg)
        if prep is not None:
            _persist_runtime_json(task_dir, prep)
            return prep

    request = SandboxRunRequest(
        task_id=task_id,
        task_dir=task_dir,
        runtime_kind=kind,
        entrypoint_cmd=_entrypoint_for(kind, cfg),
        probe_path=cfg.default_probe_path,
        expected_status=cfg.expected_status,
        cpu_limit=cfg.cpu_limit,
        mem_limit_mb=cfg.mem_limit_mb,
        wall_timeout_sec=cfg.wall_timeout_sec,
        cold_start_budget_sec=(
            max(cfg.cold_start_budget_sec, 90)
            if kind == RuntimeKind.NODE_VITE
            else cfg.cold_start_budget_sec
        ),
        max_env_retries=cfg.max_env_retries,
        keep_alive=keep_alive,
    )

    # ── 本地 env_fail 重试循环 ───────────────────────────
    last_report: RuntimeReport | None = None
    for attempt in range(cfg.max_env_retries + 1):
        try:
            report = actual_runner.run(request)
        except Exception as exc:  # 极端兜底
            report = RuntimeReport(
                failure_class=FailureClass.ENV_FAIL.value,
                isolation=actual_runner.name,
                runtime_kind=kind.value,
                error_message=f"runner.run() 抛异常：{exc}",
            )

        report.env_retry_count = attempt
        last_report = report

        if report.failure_class != FailureClass.ENV_FAIL.value:
            break  # OK / BOOT_FAIL / BUSINESS_ERR / UNSUPPORTED 都不重试
        if attempt >= cfg.max_env_retries:
            break  # 次数耗尽

        logger.info(
            "sandbox env_fail retrying (attempt=%d/%d): %s",
            attempt + 1,
            cfg.max_env_retries,
            report.error_message,
        )

    assert last_report is not None
    # P2: 如果是 keep_alive 的 OK，把进程交给 SessionManager
    if (
        keep_alive
        and last_report.failure_class == FailureClass.OK.value
        and getattr(last_report, "_session_handle", None) is not None
    ):
        try:
            from harness.sandbox.session import SandboxSession, get_session_manager
            import time as _time

            handle = last_report._session_handle  # type: ignore[attr-defined]
            assert isinstance(handle, dict)
            now = _time.time()
            sess = SandboxSession(
                task_id=task_id,
                port=last_report.port or 0,
                pid=last_report.pid or 0,
                started_at=now,
                last_access_at=now,
                runtime_kind=last_report.runtime_kind,
                isolation=last_report.isolation,
                proc=handle.get("proc"),
                _cleanup=handle.get("cleanup"),
            )
            try:
                get_session_manager().register(sess)
                logger.info(
                    "sandbox session registered: task=%s port=%s", task_id, sess.port
                )
            except RuntimeError as exc:
                # 并发上限 → 锁会话席位，立即收拾进程避免泄露
                logger.warning("session register rejected: %s; cleaning up", exc)
                cb = handle.get("cleanup")
                if cb is not None:
                    try:
                        cb()
                    except Exception:  # noqa: BLE001
                        logger.exception("cleanup raised")
                last_report.failure_class = FailureClass.ENV_FAIL.value
                last_report.error_message = str(exc)
        finally:
            # 丢弃 handle 引用，避免后续被重复取用
            try:
                last_report._session_handle = None  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass

    _persist_runtime_json(task_dir, last_report)
    return last_report


__all__ = ["run_sandbox_for_task"]
