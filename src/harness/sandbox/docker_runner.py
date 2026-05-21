"""DockerRunner —— 容器化沙箱（feature flag 控制，默认关闭）。

P1 阶段先把骨架放进来，**默认走 SubprocessRunner**；当用户本机装好 Docker 并把
``HARNESS_SANDBOX_ISOLATION=docker`` 设上后，facade 会切到本 Runner。

依赖：仅 ``docker`` Python SDK 是可选 import；导入失败时 ``available()`` 返回 False，
facade 自动回退到 SubprocessRunner，整个系统不会因为没装 docker 而崩。

资源策略（与 base.SandboxRunRequest 对齐）：
- ``--cpus``、``--memory``、``--pids-limit``
- 默认 ``--network=none``（P1 安全基线）；P2 切到 bridge + 白名单
- ``--rm`` 容器退出即清理；日志通过 ``container.logs(stream=True)`` 流到 runtime_log.txt

模板 Dockerfile 位于 :data:`TEMPLATE_DIR`，按 :class:`RuntimeKind` 选择：
- python_http  → ``python_http.Dockerfile.j2``
- python_cli   → ``python_cli.Dockerfile.j2``
- node_vite    → ``node_vite.Dockerfile.j2``
- static_html  → ``static_html.Dockerfile.j2``

⚠ P1 范围内本 Runner **不**被 facade 选中；测试用例只覆盖 ``available()`` 与构造路径。
真正的端到端 Docker 运行留到用户本机装好 Docker 后再做集成测试。
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

from harness.sandbox.base import (
    FailureClass,
    RuntimeReport,
    SandboxRunRequest,
)

logger = logging.getLogger("harness.sandbox.docker_runner")

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"


class DockerRunner:
    """Docker 沙箱（P1 骨架，默认不启用）。"""

    name = "docker"

    def __init__(self) -> None:
        self._docker_client = None  # 延迟初始化

    @classmethod
    def available(cls) -> bool:
        """检测当前环境是否能用 Docker（CLI + daemon 同时可用）。"""
        if shutil.which("docker") is None:
            return False
        try:
            import docker  # type: ignore[import-not-found]  # noqa: F401
        except ImportError:
            return False
        # 尝试 ping daemon
        try:
            import docker  # type: ignore[import-not-found]
            client = docker.from_env()
            client.ping()
            return True
        except Exception:  # noqa: BLE001
            return False

    def run(self, request: SandboxRunRequest) -> RuntimeReport:
        """P1：尚未实现完整路径，调用即返回 ENV_FAIL，promp 用户检查 Docker。

        实现细节将在 P2/P3 期补齐：
        1. 渲染对应 Dockerfile.j2 模板到 ``<task_dir>/.sandbox-docker/``
        2. ``client.images.build(...)`` 构建镜像（带 layer cache）
        3. ``client.containers.run(...)`` 起容器，注入端口、资源限制
        4. 流式拉取日志到 ``runtime_log.txt``
        5. 探活逻辑与 SubprocessRunner 一致
        """
        report = RuntimeReport(
            isolation=self.name,
            runtime_kind=request.runtime_kind.value,
            cpu_limit=request.cpu_limit,
            mem_limit_mb=request.mem_limit_mb,
            wall_timeout_sec=request.wall_timeout_sec,
        )
        report.failure_class = FailureClass.ENV_FAIL.value
        report.error_message = (
            "DockerRunner 在 P1 阶段尚未实现完整路径；请保持 "
            "HARNESS_SANDBOX_ISOLATION=subprocess 或安装 Docker 后等 P2 升级。"
        )
        report.diagnostics.append("DockerRunner.run() called but not implemented")
        return report


__all__ = ["DockerRunner", "TEMPLATE_DIR"]
