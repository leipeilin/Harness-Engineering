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


def run_sandbox_for_task(
    *,
    task_id: str,
    task_dir: Path,
    config: SandboxConfig | None = None,
    runner: SandboxRunner | None = None,
) -> RuntimeReport:
    """对单个任务跑一次沙箱（含 env_fail 的本地 retry）。

    ``runner`` 参数主要用于测试注入；正常调用应让 facade 自动选 Runner。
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
        cold_start_budget_sec=cfg.cold_start_budget_sec,
        max_env_retries=cfg.max_env_retries,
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
    _persist_runtime_json(task_dir, last_report)
    return last_report


__all__ = ["run_sandbox_for_task"]
