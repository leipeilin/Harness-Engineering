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
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import typer
from rich.console import Console


class RunMode(str, Enum):
    """任务报告运行模式。"""
    stub = "stub"
    real = "real"
from rich.table import Table

from harness.orchestrator import Orchestrator, OrchestratorError
from harness.storage import repo
from harness.storage.db import session_scope
from harness.storage.models import LLMCall
from harness.contracts.states import TaskStatus
from harness.observability import setup_tracing, get_tracer, trace_span
from sqlmodel import select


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
    if task.status == TaskStatus.DONE:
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
    if task.status == TaskStatus.DONE:
        console.print(f"[dim]任务 {task_id} 已 DONE，无需 resume[/dim]")
        return
    if task.status == TaskStatus.FAILED:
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
    if task2.status == TaskStatus.DONE:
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


# ─────────────────────────────────────────────────────────────
# report（观测性升级：Route C）
# ─────────────────────────────────────────────────────────────
@task_app.command("report")
@_guard
def task_report(
    task_id: str = typer.Argument(..., help="任务 ID"),
    output: Path = typer.Option(None, "--output", "-o", help="写入路径；默认打印到 stdout"),
    mode: Optional[RunMode] = typer.Option(None, "--mode", help="在报告中标注运行模式（stub/real）"),
    include_artifacts: bool = typer.Option(False, "--include-artifacts", help="内联展示artifact内容"),
    enable_tracing: bool = typer.Option(True, "--tracing/--no-tracing", help="启用OpenTelemetry追踪"),
) -> None:
    """生成任务观测性报告：概览 + Gate轨迹 + LLM调用 + 预算分析 + Mermaid图 + OpenTelemetry追踪。"""
    task = repo.get_task(task_id)
    if task is None:
        _die("TASK_NOT_FOUND", f"任务 {task_id} 不存在")
    
    # 设置追踪（如果启用）
    if enable_tracing:
        setup_tracing(service_name="harness-cli", enable=True)
    
    # 在追踪span中生成报告
    with trace_span("generate_task_report", attributes={"task_id": task_id}):
        # 生成报告内容
        report_md = _generate_task_report(task_id, mode, include_artifacts)
    
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(report_md, encoding="utf-8")
        console.print(f"✅ 报告已写入 {output}")
    else:
        console.print(report_md)


def _generate_task_report(task_id: str, mode: str | None, include_preview: bool) -> str:
    """生成任务报告的Markdown内容。"""
    from datetime import datetime, timezone
    
    task = repo.get_task(task_id)
    if task is None:
        raise ValueError(f"任务 {task_id} 不存在")
    
    events = repo.list_events(task_id)
    llm_calls = _fetch_llm_calls(task_id)
    
    out: list[str] = []
    out.append(f"<!-- auto-generated by he task report at {datetime.now(timezone.utc).isoformat(timespec='seconds')} -->")
    out.append("")
    out.extend(_render_overview(task, events, llm_calls, mode))
    out.extend(_render_gate_trace(events))
    out.extend(_render_mermaid_gate_diagram(events))
    out.extend(_render_llm_calls(llm_calls))
    out.extend(_render_budget(task, llm_calls, events))
    out.extend(_render_key_events(events))
    out.extend(_render_artifacts(task_id, include_preview))
    out.extend(_render_opentelemetry_trace(events, llm_calls))
    return "\n".join(out)


def _fetch_llm_calls(task_id: str) -> list[LLMCall]:
    """获取任务的LLM调用记录。"""
    with session_scope() as s:
        stmt = select(LLMCall).where(LLMCall.task_id == task_id).order_by(LLMCall.id.asc())
        return list(s.exec(stmt).all())


def _fmt_dt(dt: Any) -> str:
    """格式化日期时间。"""
    if dt is None:
        return "-"
    if isinstance(dt, datetime):
        return dt.isoformat(timespec="seconds")
    return str(dt)


def _fmt_usd(v: float) -> str:
    """格式化美元金额。"""
    return f"${float(v or 0):.4f}"


def _fmt_duration(start: datetime | None, end: datetime | None) -> str:
    """格式化持续时间。"""
    if not start or not end:
        return "-"
    try:
        seconds = (end - start).total_seconds()
        if seconds < 60:
            return f"{seconds:.1f}s"
        m, s = divmod(seconds, 60)
        return f"{int(m)}m{int(s)}s"
    except Exception:
        return "-"


def _render_overview(task, events, llm_calls, mode: str | None) -> list[str]:
    """渲染任务概览部分。"""
    total_tokens_in = sum(c.tokens_in for c in llm_calls)
    total_tokens_out = sum(c.tokens_out for c in llm_calls)
    cache_hits = sum(1 for c in llm_calls if c.cache_hit)
    total_usd = sum(c.usd for c in llm_calls)
    first = events[0].created_at if events else None
    last = events[-1].created_at if events else None

    lines: list[str] = []
    lines.append(f"# 任务观测性报告 — `{task.id}`")
    lines.append("")
    lines.append("## 概览")
    lines.append("")
    lines.append("| 字段 | 值 |")
    lines.append("|---|---|")
    if mode:
        lines.append(f"| 运行模式 | `{mode}` |")
    raw_title = (task.title or "-").replace("\n", " ").replace("|", "\\|").strip()
    if len(raw_title) > 80:
        raw_title = raw_title[:80] + "…"
    lines.append(f"| title | {raw_title} |")
    lines.append(f"| status | **{task.status}** |")
    lines.append(f"| current_gate | `{task.current_gate}` |")
    lines.append(f"| 创建时间 | {_fmt_dt(task.created_at)} |")
    lines.append(f"| 更新时间 | {_fmt_dt(task.updated_at)} |")
    lines.append(f"| 总耗时 | {_fmt_duration(first, last)} |")
    lines.append(f"| 事件数 | {len(events)} |")
    lines.append(f"| LLM 调用次数 | {len(llm_calls)}（其中缓存命中 {cache_hits}） |")
    lines.append(f"| tokens_in 合计 | {total_tokens_in} |")
    lines.append(f"| tokens_out 合计 | {total_tokens_out} |")
    lines.append(f"| 总成本 | {_fmt_usd(total_usd)} |")
    lines.append(f"| 任务预算 | {_fmt_usd(task.budget_usd or 0.0)} |")
    lines.append("")
    return lines


def _render_gate_trace(events) -> list[str]:
    """渲染Gate执行轨迹。"""
    lines = ["## 9 Gate 执行轨迹", ""]
    relevant = {
        "task_init", "gate_enter", "gate_exit", "agent_start", 
        "agent_end", "rewind", "debug_decision", "task_final"
    }
    
    lines.append("| seq | kind | gate | agent | at | 备注 |")
    lines.append("|---:|---|---|---|---|---|")
    for e in events:
        if e.kind not in relevant:
            continue
        note = ""
        if isinstance(e.payload, dict):
            if e.kind == "agent_end":
                verdict = e.payload.get("verdict")
                status = e.payload.get("status")
                note_parts = []
                if status:
                    note_parts.append(f"status={status}")
                if verdict:
                    note_parts.append(f"verdict={verdict}")
                note = " / ".join(note_parts)
            elif e.kind == "rewind":
                note = f"from={e.payload.get('from_gate','?')} to={e.payload.get('to_gate','?')}"
            elif e.kind == "debug_decision":
                note = str(e.payload.get("decision", ""))[:60]
            elif e.kind == "task_final":
                note = str(e.payload.get("status", ""))
        lines.append(
            f"| {e.seq} | {e.kind} | {e.gate or '-'} | {e.agent or '-'} | "
            f"{_fmt_dt(e.created_at)} | {note} |"
        )
    lines.append("")
    return lines


def _render_mermaid_gate_diagram(events) -> list[str]:
    """渲染增强版Mermaid Gate流程图。"""
    lines = ["## Gate 执行流程图 (Mermaid)", ""]
    lines.append("```mermaid")
    lines.append("flowchart TD")
    
    # 提取Gate执行顺序和状态
    gate_events = [e for e in events if e.kind in ["gate_enter", "gate_exit", "agent_start", "agent_end"]]
    gate_sequence = []
    gate_status = {}
    
    # 分析Gate执行状态
    for e in gate_events:
        if e.kind == "gate_enter":
            gate_sequence.append(e.gate)
            gate_status[e.gate] = "entered"
        elif e.kind == "gate_exit":
            gate_status[e.gate] = "completed"
        elif e.kind == "agent_end" and e.gate:
            if isinstance(e.payload, dict):
                verdict = e.payload.get("verdict")
                if verdict == "pass":
                    gate_status[e.gate] = "passed"
                elif verdict == "fail":
                    gate_status[e.gate] = "failed"
    
    if gate_sequence:
        # 构建流程图
        for i, gate in enumerate(gate_sequence):
            if i == 0:
                lines.append(f"    Start --> {gate}")
            else:
                lines.append(f"    {gate_sequence[i-1]} --> {gate}")
        
        # 添加结束节点
        lines.append(f"    {gate_sequence[-1]} --> End")
        
        # 添加Gate节点样式
        for gate in gate_sequence:
            status = gate_status.get(gate, "unknown")
            if status == "passed":
                lines.append(f"    {gate}[{gate}]:::passed")
            elif status == "failed":
                lines.append(f"    {gate}[{gate}]:::failed")
            elif status == "completed":
                lines.append(f"    {gate}[{gate}]:::completed")
            else:
                lines.append(f"    {gate}[{gate}]")
        
        # 添加样式定义
        lines.append("    ")
        lines.append("    classDef passed fill:#4CAF50,color:white,stroke:#388E3C")
        lines.append("    classDef failed fill:#F44336,color:white,stroke:#D32F2F")
        lines.append("    classDef completed fill:#2196F3,color:white,stroke:#1976D2")
        lines.append("    classDef start fill:#FF9800,color:white,stroke:#F57C00")
        lines.append("    classDef end fill:#9C27B0,color:white,stroke:#7B1FA2")
        
        lines.append("    class Start start")
        lines.append("    class End end")
    else:
        lines.append("    Start --> End")
    
    lines.append("```")
    lines.append("")
    lines.append("*图：Gate执行流程可视化（绿色=通过，红色=失败，蓝色=完成，橙色=开始，紫色=结束）*")
    lines.append("")
    return lines


def _render_llm_calls(llm_calls) -> list[str]:
    """渲染LLM调用明细。"""
    lines = ["## LLM 调用明细", ""]
    if not llm_calls:
        lines.append("_（该任务未产生 LLM 调用 —— 可能是 Stub 模式）_")
        lines.append("")
        return lines
    
    lines.append("| # | agent | gate | model | tokens_in | tokens_out | cache | status | usd | dur(ms) |")
    lines.append("|---:|---|---|---|---:|---:|:---:|---|---:|---:|")
    for i, c in enumerate(llm_calls, 1):
        cache_mark = "✅" if c.cache_hit else "—"
        lines.append(
            f"| {i} | {c.agent} | {c.gate or '-'} | {c.model} | "
            f"{c.tokens_in} | {c.tokens_out} | {cache_mark} | "
            f"{c.status} | {_fmt_usd(c.usd)} | {c.duration_ms} |"
        )
    
    # 按Agent汇总
    by_agent: dict[str, dict[str, float]] = {}
    for c in llm_calls:
        s = by_agent.setdefault(c.agent, {"calls": 0, "tokens_in": 0, "tokens_out": 0, "usd": 0.0})
        s["calls"] += 1
        s["tokens_in"] += c.tokens_in
        s["tokens_out"] += c.tokens_out
        s["usd"] += c.usd
    
    lines.append("")
    lines.append("### 按 Agent 汇总")
    lines.append("")
    lines.append("| agent | calls | tokens_in | tokens_out | usd |")
    lines.append("|---|---:|---:|---:|---:|")
    for agent_name in sorted(by_agent):
        s = by_agent[agent_name]
        lines.append(
            f"| {agent_name} | {int(s['calls'])} | {int(s['tokens_in'])} | "
            f"{int(s['tokens_out'])} | {_fmt_usd(s['usd'])} |"
        )
    lines.append("")
    return lines


def _render_budget(task, llm_calls, events) -> list[str]:
    """渲染预算与成本分析。"""
    lines = ["## 预算与成本分析", ""]
    total_usd = sum(c.usd for c in llm_calls)
    budget = float(task.budget_usd or 0.0)
    ratio = (total_usd / budget * 100.0) if budget > 0 else 0.0
    
    lines.append(f"- 实际花费：{_fmt_usd(total_usd)}")
    lines.append(f"- 任务预算：{_fmt_usd(budget)} {'(未设，使用全局默认)' if budget == 0 else ''}")
    if budget > 0:
        lines.append(f"- 使用比例：{ratio:.1f}%")
    
    warn_events = [e for e in events if e.kind == "budget_warning"]
    exc_events = [e for e in events if e.kind == "budget_exceeded"]
    if warn_events:
        lines.append(f"- ⚠️  软警戒触发：{len(warn_events)} 次")
    if exc_events:
        lines.append(f"- ✖  硬熔断触发：{len(exc_events)} 次（任务应为 FAILED）")
    if not warn_events and not exc_events:
        lines.append("- ✅ 未触达任何预算闸")
    lines.append("")
    return lines


def _render_key_events(events) -> list[str]:
    """渲染关键事件。"""
    noteworthy = {
        "violation", "budget_warning", "budget_exceeded", 
        "debug_decision", "rewind", "task_final"
    }
    hits = [e for e in events if e.kind in noteworthy]
    
    lines = ["## 关键事件", ""]
    if not hits:
        lines.append("_（无需要特别关注的事件 —— 主路径一次通过）_")
        lines.append("")
        return lines
    
    lines.append("| seq | kind | gate | agent | payload |")
    lines.append("|---:|---|---|---|---|")
    for e in hits:
        try:
            payload_str = json.dumps(e.payload, ensure_ascii=False, default=str)
        except Exception:
            payload_str = str(e.payload)
        if len(payload_str) > 160:
            payload_str = payload_str[:160] + "…"
        payload_str = payload_str.replace("|", "\\|")
        lines.append(
            f"| {e.seq} | {e.kind} | {e.gate or '-'} | {e.agent or '-'} | `{payload_str}` |"
        )
    lines.append("")
    return lines


def _render_artifacts(task_id: str, include_preview: bool) -> list[str]:
    """渲染产物清单。"""
    arts = repo.list_artifacts(task_id)
    lines = ["## 产物清单", ""]
    if not arts:
        lines.append("_（无产物）_")
        lines.append("")
        return lines
    
    lines.append("| owner | path | size | hash (前 12 位) |")
    lines.append("|---|---|---:|---|")
    for a in arts:
        lines.append(f"| {a.owner_agent} | `{a.path}` | {a.size_bytes} | `{a.hash[:12]}` |")
    lines.append("")

    if include_preview:
        lines.append("### 产物预览")
        lines.append("")
        artifacts_root = Path("artifacts")
        for a in arts:
            target = artifacts_root / task_id / a.path
            if not target.exists():
                continue
            try:
                text = target.read_text(encoding="utf-8")
            except Exception:
                continue
            if len(text) > 8000:
                text = text[:8000] + "\n\n... (已截断) ..."
            suffix = target.suffix.lstrip(".") or "txt"
            lines.append(f"#### `{a.path}`")
            lines.append("")
            lines.append(f"```{suffix}")
            lines.append(text.rstrip())
            lines.append("```")
            lines.append("")
    return lines


def _render_opentelemetry_trace(events, llm_calls) -> list[str]:
    """渲染OpenTelemetry追踪信息。"""
    lines = ["## OpenTelemetry 追踪信息", ""]
    
    # 分析事件时间线
    if not events:
        lines.append("_（无事件数据）_")
        lines.append("")
        return lines
    
    # 计算关键指标
    total_duration = 0
    if events:
        first_event = events[0].created_at
        last_event = events[-1].created_at
        total_duration = (last_event - first_event).total_seconds()
    
    # LLM调用分析
    llm_duration = sum(c.duration_ms for c in llm_calls) / 1000
    llm_percentage = (llm_duration / total_duration * 100) if total_duration > 0 else 0
    
    lines.append("### 追踪概览")
    lines.append("")
    lines.append(f"- 总执行时间：{total_duration:.2f}秒")
    lines.append(f"- LLM调用时间：{llm_duration:.2f}秒 ({llm_percentage:.1f}%)")
    lines.append(f"- 事件数量：{len(events)}个")
    lines.append(f"- LLM调用次数：{len(llm_calls)}次")
    lines.append("")
    
    # 事件时间线分析
    lines.append("### 事件时间线分析")
    lines.append("")
    lines.append("| 事件类型 | 数量 | 平均间隔(秒) |")
    lines.append("|---|---|---:|")
    
    event_counts = {}
    event_times = {}
    
    for e in events:
        event_counts[e.kind] = event_counts.get(e.kind, 0) + 1
        if e.kind not in event_times:
            event_times[e.kind] = []
        event_times[e.kind].append(e.created_at)
    
    for kind, count in sorted(event_counts.items()):
        times = event_times.get(kind, [])
        avg_interval = 0
        if len(times) > 1:
            intervals = [(times[i+1] - times[i]).total_seconds() for i in range(len(times)-1)]
            avg_interval = sum(intervals) / len(intervals)
        
        lines.append(f"| `{kind}` | {count} | {avg_interval:.2f} |")
    
    lines.append("")
    
    # 性能瓶颈分析
    lines.append("### 性能瓶颈分析")
    lines.append("")
    
    # 识别最耗时的Gate
    gate_durations = {}
    gate_start_times = {}
    
    for e in events:
        if e.kind == "gate_enter" and e.gate:
            gate_start_times[e.gate] = e.created_at
        elif e.kind == "gate_exit" and e.gate and e.gate in gate_start_times:
            duration = (e.created_at - gate_start_times[e.gate]).total_seconds()
            gate_durations[e.gate] = duration
    
    if gate_durations:
        lines.append("| Gate | 耗时(秒) | 占比 |")
        lines.append("|---|---|---:|")
        
        total_gate_time = sum(gate_durations.values())
        for gate, duration in sorted(gate_durations.items(), key=lambda x: x[1], reverse=True):
            percentage = (duration / total_gate_time * 100) if total_gate_time > 0 else 0
            lines.append(f"| `{gate}` | {duration:.2f} | {percentage:.1f}% |")
    else:
        lines.append("_（无法计算Gate耗时）_")
    
    lines.append("")
    
    # 追踪上下文信息
    lines.append("### 追踪上下文")
    lines.append("")
    lines.append("```json")
    trace_context = {
        "total_events": len(events),
        "total_llm_calls": len(llm_calls),
        "total_duration_seconds": total_duration,
        "llm_duration_seconds": llm_duration,
        "llm_percentage": llm_percentage,
        "gate_durations": gate_durations,
        "event_types": list(event_counts.keys()),
    }
    lines.append(json.dumps(trace_context, indent=2, ensure_ascii=False, default=str))
    lines.append("```")
    lines.append("")
    
    return lines


if __name__ == "__main__":  # pragma: no cover
    app()
