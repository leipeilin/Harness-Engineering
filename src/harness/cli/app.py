"""``he`` 命令入口 —— Harness Engineering Walking-Skeleton CLI。

子命令：
- ``he task submit <file>`` —— 提交需求 + 同步跑完 9 个 Gate
- ``he task list`` —— 列出所有任务（含 cost_used / budget）
- ``he task show <id>`` —— 任务概览（元信息 + 成本 + LLM 调用统计）
- ``he task status <id>`` —— 当前 Gate / artifacts / 最近事件
- ``he task timeline <id>`` —— 按 seq 打印事件
- ``he task events <id>`` —— 筛选事件（支持 --kind / --tail / --payload）
- ``he task artifacts <id>`` —— 列出 artifact 清单
- ``he task resume <id>`` —— 从断点续跑（幂等）
- ``he task reset-local`` —— 清理 ./var 与 ./artifacts（开发用）
"""
from __future__ import annotations

import functools
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.table import Table


def _load_dotenv_local() -> None:
    """启动时尝试加载仓库根的 ``.env.local``（不覆盖已存在的环境变量）。

    手写解析器以避免引入 ``python-dotenv`` 依赖；支持 KEY=VALUE / 跳过注释行。
    """
    try:
        repo_root = Path(__file__).resolve().parents[3]
    except Exception:
        return
    env_file = repo_root / ".env.local"
    if not env_file.exists():
        return
    try:
        for raw in env_file.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):]
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip("\"").strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except Exception:  # pragma: no cover —— 解析失败静默，不阻塞 CLI
        pass


_load_dotenv_local()

from harness.orchestrator import Orchestrator, OrchestratorError
from harness.storage import repo

console = Console()
err_console = Console(stderr=True)

app = typer.Typer(
    name="he",
    help="Harness Engineering CLI —— 9-Gate Orchestrator 控制台",
    no_args_is_help=True,
    add_completion=False,
)
task_app = typer.Typer(
    name="task",
    help="任务相关命令",
    no_args_is_help=True,
    add_completion=False,
)
app.add_typer(task_app, name="task")


_STATE: dict[str, Any] = {"debug": False}


@app.callback()
def _root(
    debug: bool = typer.Option(False, "--debug", help="打印完整异常栈（默认只打印错误码）"),
) -> None:
    """全局开关。"""
    _STATE["debug"] = debug


def _die(code: str, message: str, exit_code: int = 1) -> None:
    err_console.print(f"[bold red]{code}[/bold red]: {message}")
    raise typer.Exit(exit_code)


def _guard(fn):
    """异常钩子：默认只打印单行错误码 + 原因；用 functools.wraps 保留签名。"""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except typer.Exit:
            raise
        except OrchestratorError as exc:
            if _STATE.get("debug"):
                raise
            _die(exc.code, str(exc))
        except FileNotFoundError as exc:
            if _STATE.get("debug"):
                raise
            _die("FILE_NOT_FOUND", str(exc))
        except Exception as exc:  # pragma: no cover —— 兜底
            if _STATE.get("debug"):
                raise
            _die(exc.__class__.__name__, str(exc))

    return wrapper


# ─────────────────────────────────────────────────────────────
# submit
# ─────────────────────────────────────────────────────────────
@task_app.command("submit")
@_guard
def task_submit(
    requirement_file: Path = typer.Argument(..., exists=True, readable=True, help="需求文本文件"),
) -> None:
    """提交一个任务并同步跑完 9 个 Gate。"""
    text = requirement_file.read_text(encoding="utf-8")
    orch = Orchestrator()
    orch.bootstrap()
    task_id = orch.submit(text)
    console.print(f"[cyan]任务已创建:[/cyan] {task_id}")
    orch.run_to_end(task_id)
    task = repo.get_task(task_id)
    if task is None:
        _die("TASK_NOT_FOUND", f"submit 后无法回读任务 {task_id}")
    if task.status == "DONE":
        console.print(f"[bold green]任务 {task_id} 已送达 G8_Deliver[/bold green]")
    else:
        _die("TASK_FAILED", f"任务 {task_id} 终态 = {task.status}（current_gate={task.current_gate}）")


# ─────────────────────────────────────────────────────────────
# list
# ─────────────────────────────────────────────────────────────
@task_app.command("list")
@_guard
def task_list() -> None:
    """列出所有任务（含 cost_used_usd）。"""
    tasks = repo.list_tasks()
    table = Table(title="Tasks")
    table.add_column("id", style="cyan")
    table.add_column("current_gate")
    table.add_column("status")
    table.add_column("cost_usd", justify="right")
    table.add_column("created_at")
    table.add_column("title")
    for t in tasks:
        table.add_row(
            t.id,
            t.current_gate,
            t.status,
            f"{float(t.cost_used_usd or 0):.4f}",
            str(t.created_at),
            t.title[:40],
        )
    console.print(table)


# ─────────────────────────────────────────────────────────────
# status
# ─────────────────────────────────────────────────────────────
@task_app.command("status")
@_guard
def task_status(task_id: str = typer.Argument(..., help="任务 ID")) -> None:
    """打印任务当前状态、artifacts 与最近 10 条事件。"""
    task = repo.get_task(task_id)
    if task is None:
        _die("TASK_NOT_FOUND", f"任务 {task_id} 不存在")

    meta = Table(title=f"Task {task_id}")
    meta.add_column("field", style="magenta")
    meta.add_column("value")
    meta.add_row("current_gate", task.current_gate)
    meta.add_row("status", task.status)
    meta.add_row("created_at", str(task.created_at))
    meta.add_row("updated_at", str(task.updated_at))
    meta.add_row("title", task.title)
    console.print(meta)

    arts = repo.list_artifacts(task_id)
    art_table = Table(title="Artifacts")
    art_table.add_column("owner", style="yellow")
    art_table.add_column("path")
    art_table.add_column("hash", style="dim")
    for a in arts:
        art_table.add_row(a.owner_agent, a.path, a.hash[:12])
    console.print(art_table)

    events = repo.list_events(task_id)
    recent = events[-10:]
    ev_table = Table(title="Recent 10 events")
    ev_table.add_column("seq", justify="right")
    ev_table.add_column("kind")
    ev_table.add_column("gate")
    ev_table.add_column("agent")
    for e in recent:
        ev_table.add_row(str(e.seq), e.kind, e.gate or "-", e.agent or "-")
    console.print(ev_table)


# ─────────────────────────────────────────────────────────────
# timeline
# ─────────────────────────────────────────────────────────────
@task_app.command("timeline")
@_guard
def task_timeline(task_id: str = typer.Argument(..., help="任务 ID")) -> None:
    """按 seq 升序打印全部事件。"""
    task = repo.get_task(task_id)
    if task is None:
        _die("TASK_NOT_FOUND", f"任务 {task_id} 不存在")
    events = repo.list_events(task_id)
    table = Table(title=f"Timeline of {task_id}")
    table.add_column("seq", justify="right")
    table.add_column("kind")
    table.add_column("gate")
    table.add_column("agent")
    table.add_column("msg_id", style="dim")
    table.add_column("at")
    for e in events:
        table.add_row(
            str(e.seq),
            e.kind,
            e.gate or "-",
            e.agent or "-",
            (e.msg_id or "")[:12],
            str(e.created_at),
        )
    console.print(table)


# ─────────────────────────────────────────────────────────────
# artifacts
# ─────────────────────────────────────────────────────────────
@task_app.command("artifacts")
@_guard
def task_artifacts(task_id: str = typer.Argument(..., help="任务 ID")) -> None:
    """列出任务的所有 artifact。"""
    task = repo.get_task(task_id)
    if task is None:
        _die("TASK_NOT_FOUND", f"任务 {task_id} 不存在")
    arts = repo.list_artifacts(task_id)
    table = Table(title=f"Artifacts of {task_id}")
    table.add_column("owner", style="yellow")
    table.add_column("path")
    table.add_column("size")
    table.add_column("hash", style="dim")
    for a in arts:
        table.add_row(a.owner_agent, a.path, str(a.size_bytes), a.hash[:16])
    console.print(table)


# ─────────────────────────────────────────────────────────────
# events（小账 1：替代 Python one-liner）
# ─────────────────────────────────────────────────────────────
@task_app.command("events")
@_guard
def task_events(
    task_id: str = typer.Argument(..., help="任务 ID"),
    kind: str | None = typer.Option(
        None, "--kind", "-k",
        help="只显示指定 kind 的事件（支持逗号分隔多个，如 'rewind,debug_decision'）",
    ),
    tail: int = typer.Option(
        0, "--tail", "-n",
        help="只显示末尾 N 条（0 = 全部）",
    ),
    show_payload: bool = typer.Option(
        False, "--payload", "-p",
        help="展开显示事件 payload（JSON）",
    ),
) -> None:
    """筛选并打印事件流 —— 取代调试时用的 Python one-liner。"""
    task = repo.get_task(task_id)
    if task is None:
        _die("TASK_NOT_FOUND", f"任务 {task_id} 不存在")

    events = repo.list_events(task_id)
    if kind:
        wanted = {k.strip() for k in kind.split(",") if k.strip()}
        events = [e for e in events if e.kind in wanted]
    if tail and tail > 0:
        events = events[-tail:]

    if not events:
        console.print("[yellow]没有匹配的事件[/yellow]")
        return

    table = Table(title=f"Events of {task_id}")
    table.add_column("seq", justify="right")
    table.add_column("kind")
    table.add_column("gate")
    table.add_column("agent")
    table.add_column("at")
    if show_payload:
        table.add_column("payload")

    import json

    for e in events:
        row = [
            str(e.seq),
            e.kind,
            e.gate or "-",
            e.agent or "-",
            str(e.created_at),
        ]
        if show_payload:
            try:
                row.append(json.dumps(e.payload, ensure_ascii=False, default=str))
            except Exception:
                row.append(str(e.payload))
        table.add_row(*row)
    console.print(table)


# ─────────────────────────────────────────────────────────────
# show（B 项：单任务详细概览，含 cost/LLM 统计）
# ─────────────────────────────────────────────────────────────
@task_app.command("show")
@_guard
def task_show(task_id: str = typer.Argument(..., help="任务 ID")) -> None:
    """打印任务概览：元信息 + 预算使用 + LLM 调用统计。"""
    task = repo.get_task(task_id)
    if task is None:
        _die("TASK_NOT_FOUND", f"任务 {task_id} 不存在")

    # 元信息
    meta = Table(title=f"Task {task_id}")
    meta.add_column("field", style="magenta")
    meta.add_column("value")
    meta.add_row("title", task.title)
    meta.add_row("status", task.status)
    meta.add_row("current_gate", task.current_gate)
    meta.add_row("created_at", str(task.created_at))
    meta.add_row("updated_at", str(task.updated_at))
    console.print(meta)

    # 预算 / 成本
    from harness.llm.cost import CostMeter

    try:
        meter = CostMeter(task_id)
        used = meter.used_usd()
        budget = meter.budget_usd()
        ratio = (used / budget * 100.0) if budget > 0 else 0.0
        totals = meter.totals()
    except Exception as exc:  # pragma: no cover —— 读不到预算不阻塞
        used = float(task.cost_used_usd or 0)
        budget = 0.0
        ratio = 0.0
        totals = {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cache_hits": 0, "usd": used}
        console.print(f"[yellow]读取预算信息失败：{exc}[/yellow]")

    cost = Table(title="Cost & Budget")
    cost.add_column("field", style="magenta")
    cost.add_column("value", justify="right")
    cost.add_row("used_usd", f"${used:.4f}")
    cost.add_row("budget_usd", f"${budget:.4f}")
    cost.add_row("usage_ratio", f"{ratio:.1f}%")
    cost.add_row("llm_calls", str(totals.get("calls", 0)))
    cost.add_row("tokens_in", str(totals.get("tokens_in", 0)))
    cost.add_row("tokens_out", str(totals.get("tokens_out", 0)))
    cost.add_row("cache_hits", str(totals.get("cache_hits", 0)))
    console.print(cost)

    # 终末事件（task_final）
    events = repo.list_events(task_id)
    finals = [e for e in events if e.kind == "task_final"]
    if finals:
        last = finals[-1]
        console.print(f"[bold]task_final payload:[/bold] {last.payload}")


# ─────────────────────────────────────────────────────────────
# resume（A 项：从断点续跑）
# ─────────────────────────────────────────────────────────────
@task_app.command("resume")
@_guard
def task_resume(task_id: str = typer.Argument(..., help="任务 ID")) -> None:
    """从断点 ``current_gate`` 续跑任务；DONE/FAILED 任务幂等跳过。"""
    task = repo.get_task(task_id)
    if task is None:
        _die("TASK_NOT_FOUND", f"任务 {task_id} 不存在")
    if task.status == "DONE":
        console.print(f"[dim]任务 {task_id} 已 DONE，无需 resume[/dim]")
        return
    if task.status == "FAILED":
        _die(
            "TASK_TERMINATED",
            f"任务 {task_id} 已终止为 FAILED，无法 resume；请提交新任务",
        )

    orch = Orchestrator()
    orch.bootstrap()
    console.print(
        f"[cyan]resume 任务 {task_id} 从 {task.current_gate}[/cyan]"
    )
    orch.resume(task_id)

    # 跑完后回读状态
    task2 = repo.get_task(task_id)
    if task2 is None:
        _die("TASK_NOT_FOUND", f"resume 后无法回读任务 {task_id}")
    if task2.status == "DONE":
        console.print(
            f"[bold green]任务 {task_id} 已送达 G8_Deliver[/bold green]"
        )
    else:
        _die(
            "TASK_FAILED",
            f"任务 {task_id} 终态 = {task2.status}（current_gate={task2.current_gate}）",
        )


# ─────────────────────────────────────────────────────────────
# reset-local
# ─────────────────────────────────────────────────────────────
@task_app.command("reset-local")
@_guard
def task_reset_local() -> None:
    """调用 scripts/reset_local_state.py 清理 var/ 与 artifacts/。"""
    repo_root = Path(__file__).resolve().parents[3]
    script = repo_root / "scripts" / "reset_local_state.py"
    result = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
    )
    console.print(result.stdout.strip() or "已清理 var/ 与 artifacts/")
    if result.returncode != 0:
        _die("RESET_FAILED", result.stderr.strip() or f"returncode={result.returncode}")


if __name__ == "__main__":  # pragma: no cover
    app()
