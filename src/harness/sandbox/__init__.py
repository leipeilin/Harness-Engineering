"""Sandbox 子系统：在隔离环境中真跑用户生成代码并探活。

模块布局：
- :mod:`harness.sandbox.base`  —— 公共类型（RuntimeReport / FailureClass / Protocol）
- :mod:`harness.sandbox.subprocess_runner` —— 默认 Runner（subprocess + venv）
- :mod:`harness.sandbox.docker_runner` —— Docker Runner（feature flag 默认关闭）
- :mod:`harness.sandbox.facade` —— 高层入口：选择 Runner、本地 env_retry、落盘
"""
from __future__ import annotations

from harness.sandbox.base import (
    FailureClass,
    RuntimeKind,
    RuntimeReport,
    SandboxRunRequest,
    SandboxRunner,
    detect_runtime_kind,
)
from harness.sandbox.facade import run_sandbox_for_task

__all__ = [
    "FailureClass",
    "RuntimeKind",
    "RuntimeReport",
    "SandboxRunRequest",
    "SandboxRunner",
    "detect_runtime_kind",
    "run_sandbox_for_task",
]
