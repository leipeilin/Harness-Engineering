"""scripts/gen_task_report.py —— 任务报告聚合器

读取 SQLite 的 tasks / task_events / artifacts / llm_calls，产出人类可读的
Markdown 报告（可 diff / 可提交 / 可当 demo 材料）。

典型用法：
    python3 scripts/gen_task_report.py <task_id>
    python3 scripts/gen_task_report.py <task_id> --output docs/demos/real-xxx.md
    python3 scripts/gen_task_report.py <task_id> --mode real --include-artifacts

报告结构：
    # 任务报告 : <task_id>
    ## 概览（title / status / current_gate / 耗时 / 成本）
    ## 9 Gate 执行轨迹（按 seq 聚合 gate_enter/gate_exit + agent_start/agent_end）
    ## LLM 调用明细（每次调用一行：agent / gate / model / tokens / cost / cache_hit）
    ## 预算与成本小结
    ## 产物清单（owner / path / size / hash）
    ## 关键事件（violation / budget_warning / debug_decision / rewind / task_final）
    ## 附录（可选）：各 artifact 内联预览
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# 保证脚本独立运行时能 import harness.*
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "src"))

from sqlmodel import select

from harness.storage import repo
from harness.storage.db import session_scope
from harness.storage.models import LLMCall


# ─────────────────────────────────────────────────────────────
# 数据抓取
# ─────────────────────────────────────────────────────────────
def _fetch_llm_calls(task_id: str) -> list[LLMCall]:
    with session_scope() as s:
        stmt = select(LLMCall).where(LLMCall.task_id == task_id).order_by(LLMCall.id.asc())
        return list(s.exec(stmt).all())


def _fmt_dt(dt: Any) -> str:
    if dt is None:
        return "-"
    if isinstance(dt, datetime):
        return dt.isoformat(timespec="seconds")
    return str(dt)


def _fmt_usd(v: float) -> str:
    return f"${float(v or 0):.4f}"


def _fmt_duration(start: datetime | None, end: datetime | None) -> str:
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


# ─────────────────────────────────────────────────────────────
# 报告片段渲染
# ─────────────────────────────────────────────────────────────
def _render_overview(
    task,
    events,
    llm_calls,
    mode: str | None,
) -> list[str]:
    total_tokens_in = sum(c.tokens_in for c in llm_calls)
    total_tokens_out = sum(c.tokens_out for c in llm_calls)
    cache_hits = sum(1 for c in llm_calls if c.cache_hit)
    total_usd = sum(c.usd for c in llm_calls)
    first = events[0].created_at if events else None
    last = events[-1].created_at if events else None

    lines: list[str] = []
    lines.append(f"# 任务报告 — `{task.id}`")
    lines.append("")
    lines.append("## 概览")
    lines.append("")
    lines.append("| 字段 | 值 |")
    lines.append("|---|---|")
    if mode:
        lines.append(f"| 运行模式 | `{mode}` |")
    # title 可能含换行 / 管道符，压成单行防止表格被撑破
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
    lines = ["## 9 Gate 执行轨迹", ""]
    # 按 seq 扫一遍；把 gate_enter / agent_start / agent_end / gate_exit 线性化
    lines.append("| seq | kind | gate | agent | at | 备注 |")
    lines.append("|---:|---|---|---|---|---|")
    relevant = {
        "task_init",
        "gate_enter",
        "gate_exit",
        "agent_start",
        "agent_end",
        "rewind",
        "debug_decision",
        "task_final",
    }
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


def _render_llm_calls(llm_calls) -> list[str]:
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
    # 分 agent 小计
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
    lines = ["## 预算与成本", ""]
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


def _render_artifacts(task_id: str, include_preview: bool) -> list[str]:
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
            # 仅内联可读文本；二进制跳过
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


def _render_key_events(events) -> list[str]:
    noteworthy = {
        "violation",
        "budget_warning",
        "budget_exceeded",
        "debug_decision",
        "rewind",
        "task_final",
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


# ─────────────────────────────────────────────────────────────
# main
# ─────────────────────────────────────────────────────────────
def generate(task_id: str, mode: str | None, include_preview: bool) -> str:
    task = repo.get_task(task_id)
    if task is None:
        raise SystemExit(f"TASK_NOT_FOUND: {task_id}")
    events = repo.list_events(task_id)
    llm_calls = _fetch_llm_calls(task_id)

    out: list[str] = []
    out.append(f"<!-- auto-generated by scripts/gen_task_report.py at {datetime.now(timezone.utc).isoformat(timespec='seconds')} -->")
    out.append("")
    out.extend(_render_overview(task, events, llm_calls, mode))
    out.extend(_render_gate_trace(events))
    out.extend(_render_llm_calls(llm_calls))
    out.extend(_render_budget(task, llm_calls, events))
    out.extend(_render_key_events(events))
    out.extend(_render_artifacts(task_id, include_preview))
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description="从 DB 聚合生成任务报告（Markdown）")
    ap.add_argument("task_id", help="任务 ID（UUID）")
    ap.add_argument("--output", "-o", help="写入路径；默认打印到 stdout")
    ap.add_argument("--mode", choices=["stub", "real"], default=None, help="在报告中标注运行模式")
    ap.add_argument(
        "--include-artifacts",
        action="store_true",
        help="在报告末尾内联展示每个文本型 artifact 的内容（最多 8KB / 每份）",
    )
    args = ap.parse_args()

    md = generate(
        task_id=args.task_id,
        mode=args.mode,
        include_preview=args.include_artifacts,
    )
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md, encoding="utf-8")
        print(f"✅ 报告已写入 {out}")
    else:
        print(md)


if __name__ == "__main__":
    main()
