"""Sandbox 子系统：基础类型与协议。

设计要点：
- 这是**工具型子系统**（与 ``runners/pytest_runner.py`` 同级），不是 LLM Agent。
- 所有 Runner（``SubprocessRunner`` / ``DockerRunner``）都实现 :class:`SandboxRunner`
  协议；调用方拿到统一的 :class:`RuntimeReport`，无需关心隔离方案差异。
- 错误分**三档** :class:`FailureClass`，由 Runner 给出建议，由 Orchestrator 决定
  路由（env_fail 本地 retry / boot_fail / runtime_business_err 走 Debugger）。
- 输出契约严格：``runtime.json`` + ``runtime_log.txt`` 落 ``artifacts/<task_id>/``。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol


class FailureClass(StrEnum):
    """沙箱执行失败的分类（决定 Orchestrator 的处置策略）。

    - ``OK``：runtime 正常运行（HTTP 探活成功 / CLI exit 0 / 静态站点 served）。
    - ``ENV_FAIL``：容器/进程启动失败 / 端口冲突 / 资源不足 / wall timeout。
      没有任何业务代码执行，应**本地重试**（换端口/扩资源/重启），不进 LLM。
    - ``BOOT_FAIL``：进程启动了，但 entrypoint 立刻 exit ≠ 0 / ImportError /
      SyntaxError / 端口未开放。业务代码尝试启动但失败，应送 Debugger 走 rewind。
    - ``RUNTIME_BUSINESS_ERR``：进程跑起来了，HTTP 探活返回 5xx / 业务断言失败。
      逻辑 bug，应送 Debugger 并把 runtime_log 注入 prompt。
    - ``DISABLED``：sandbox.enabled=false 或当前任务被显式跳过；engine 应直接放行。
    - ``UNSUPPORTED``：impl_plan.framework 暂不支持（如桌面 GUI 应用），engine 放行。
    """

    OK = "ok"
    ENV_FAIL = "env_fail"
    BOOT_FAIL = "boot_fail"
    RUNTIME_BUSINESS_ERR = "runtime_business_err"
    DISABLED = "disabled"
    UNSUPPORTED = "unsupported"


class RuntimeKind(StrEnum):
    """运行时类型（由 impl_plan.framework 推导，决定启动模板）。"""

    PYTHON_HTTP = "python_http"     # FastAPI / Flask / Starlette
    PYTHON_CLI = "python_cli"       # 命令行入口（python -m）
    NODE_VITE = "node_vite"         # Vue/React + vite 开发服务器
    STATIC_HTML = "static_html"     # 纯静态站点（http.server 起）
    UNKNOWN = "unknown"


@dataclass
class RuntimeReport:
    """单次沙箱执行的结构化结果（落盘为 ``runtime.json``）。

    设计原则：**不假设具体隔离方案**。SubprocessRunner / DockerRunner 都填同一份。
    """

    # 整体结论
    failure_class: str = FailureClass.OK.value
    runtime_kind: str = RuntimeKind.UNKNOWN.value
    isolation: str = "subprocess"  # 'subprocess' | 'docker'

    # 端口与预览（仅 HTTP 类有意义）
    port: int | None = None
    preview_url: str | None = None
    probe_path: str = "/"
    probe_status_code: int | None = None

    # 进程/容器
    pid: int | None = None
    container_id: str | None = None
    exit_code: int | None = None        # 仅当进程已 exit 时填
    duration_sec: float = 0.0

    # 重试统计
    env_retry_count: int = 0

    # 资源限额（实际生效值，便于审计）
    cpu_limit: float = 0.0
    mem_limit_mb: int = 0
    wall_timeout_sec: int = 0

    # 文本数据（便于前端展示，做了截断）
    log_tail: str = ""                   # runtime_log.txt 的尾部 8KB
    error_message: str = ""              # 单行错误摘要
    diagnostics: list[str] = field(default_factory=list)  # 多行诊断（按时间）

    # 给 Debugger 的提示（boot_fail / runtime_business_err 时填）
    debugger_hint: str = ""

    # P2：keep-alive 运行时句柄（仅当 keep_alive=True 且探活 OK 时填；不序列化）
    # 存放为 private 属性，``to_dict()`` 会过滤掉。
    # 结构：{'proc': subprocess.Popen, 'cleanup': callable | None}
    _session_handle: dict | None = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict:
        d = asdict(self)
        # 过滤 “_” 开头的 private 字段 + 不可序列化的 callable
        return {k: v for k, v in d.items() if not k.startswith("_")}

    @property
    def ok(self) -> bool:
        return self.failure_class == FailureClass.OK.value

    @property
    def needs_debugger(self) -> bool:
        """是否应当送 Debugger（rewind 到 G3_Gen）。"""
        return self.failure_class in (
            FailureClass.BOOT_FAIL.value,
            FailureClass.RUNTIME_BUSINESS_ERR.value,
        )

    @property
    def can_retry_locally(self) -> bool:
        """是否可以本地重试（不进 LLM）。"""
        return self.failure_class == FailureClass.ENV_FAIL.value


@dataclass
class SandboxRunRequest:
    """SandboxRunner.run() 的入参，所有 Runner 共用一份。"""

    task_id: str
    task_dir: Path
    runtime_kind: RuntimeKind
    # 启动命令模板：占位符 ``{port}`` 会在 Runner 内部替换
    entrypoint_cmd: list[str]
    # 健康探活路径（仅 HTTP 类生效）；CLI/static 留空
    probe_path: str = "/"
    # 期望 HTTP 状态码集合（默认 200/301/302）
    expected_status: tuple[int, ...] = (200, 301, 302)
    # 资源限制
    cpu_limit: float = 1.0
    mem_limit_mb: int = 512
    wall_timeout_sec: int = 60
    cold_start_budget_sec: int = 30
    # env_fail 本地重试上限
    max_env_retries: int = 2
    # P2：HTTP 类探活成功后是否保活进程（让 SessionManager 接管）
    # subprocess_runner 为 True 时不 kill，并在 RuntimeReport._session_handle 中交出 proc
    keep_alive: bool = False


class SandboxRunner(Protocol):
    """所有沙箱 Runner 的抽象协议。

    实现类只需实现 ``run()``；公共逻辑（落盘 runtime.json / runtime_log.txt /
    填 RuntimeReport.log_tail / 触发本地 env retry）都由 ``runtime_facade.run()``
    封装，避免每个 Runner 重复一遍。
    """

    name: str

    def run(self, request: SandboxRunRequest) -> RuntimeReport:
        """执行一次启动+探活，返回结构化结果。绝不抛异常给上层（异常→ENV_FAIL）。"""
        ...


# ── 工具函数：从 impl_plan.md / 源码目录推导 RuntimeKind ──────────
def detect_runtime_kind(task_dir: Path) -> RuntimeKind:
    """根据 ``artifacts/<task_id>/`` 下的产物推导运行时类型。

    优先级：
    1. 显式：``runtime_kind.txt``（手动覆盖，便于测试）
    2. 解析 ``impl_plan.md`` 的 ``framework`` 字段
    3. 启发式：扫描 ``src/`` 文件后缀与 import 关键字
    4. 兜底返回 :data:`RuntimeKind.UNKNOWN`（engine 会判定为 UNSUPPORTED 跳过）
    """
    override = task_dir / "runtime_kind.txt"
    if override.is_file():
        try:
            v = override.read_text(encoding="utf-8").strip()
            return RuntimeKind(v)
        except (ValueError, OSError):
            pass

    impl_plan = task_dir / "impl_plan.md"
    if impl_plan.is_file():
        try:
            text = impl_plan.read_text(encoding="utf-8").lower()
            # FastAPI / Flask / Starlette
            if any(k in text for k in ("fastapi", "flask", "starlette", "uvicorn")):
                return RuntimeKind.PYTHON_HTTP
            # vite / vue / react
            if any(k in text for k in ("vite", "vue 3", "vue3", "react ")):
                return RuntimeKind.NODE_VITE
            # 静态站点
            if "static" in text and ("html" in text or "site" in text):
                return RuntimeKind.STATIC_HTML
        except OSError:
            pass

    # 启发式：看 src/ 下文件后缀
    src = task_dir / "src"
    if src.is_dir():
        # 任何 .vue / .ts / package.json → node_vite
        if any(src.rglob("*.vue")) or (task_dir / "package.json").is_file():
            return RuntimeKind.NODE_VITE
        # 任何 index.html 在 src 顶层 → static_html
        if (src / "index.html").is_file():
            return RuntimeKind.STATIC_HTML
        # Python：必须有明确的入口标记才推断；否则 UNKNOWN（让 sandbox 放行）
        # 这样 walking-skeleton stub（一个孤零零的 hello() 函数）不会误触 sandbox 启动
        for py in src.rglob("*.py"):
            try:
                head = py.read_text(encoding="utf-8", errors="replace")[:8000].lower()
            except OSError:
                continue
            if any(k in head for k in ("from fastapi", "import fastapi", "from flask", "import flask", "from starlette", "import starlette")):
                return RuntimeKind.PYTHON_HTTP
            if "if __name__" in head and "__main__" in head:
                return RuntimeKind.PYTHON_CLI
        # 兜底：没识别出标记 → UNKNOWN，sandbox 放行不打扰
    return RuntimeKind.UNKNOWN


__all__ = [
    "FailureClass",
    "RuntimeKind",
    "RuntimeReport",
    "SandboxRunRequest",
    "SandboxRunner",
    "detect_runtime_kind",
]
