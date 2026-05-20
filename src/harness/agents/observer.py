"""Observer Agent —— 支持 Stub 与 LLM 两条路径。

- ``_act``：Stub 实现（Phase 0 原版），产出固定模板 delivery_report.md
- ``_act_llm``：Phase 2f 引入；从 DB 聚合硬数据（cost / duration / gate 矩阵 /
  llm_calls 明细）+ 读上游 artifact 摘要，让 DeepSeek V4-Flash（small tier）
  只负责写 headline/highlights/risks/next_steps/health 叙事，**其他一切由 Agent
  端硬数据拼接**。

设计哲学：**Observer 不做判断**。LLM 只是报告写手；cost / gate verdict / health
决策依据全部来自本地 DB 聚合，不信任 LLM 对数字的"复述"。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from textwrap import dedent
from typing import Any

from harness.agents.base import AgentContext, BaseAgent
from harness.agents.prompts import render
from harness.contracts.hemcp import AgentResult, HEMessage
from harness.contracts.states import AgentStatus
from harness.llm import ObserverOutput, call_llm
from harness.llm.config import load_llm_config, resolve_model_for_tier
from harness.storage import db as db_mod
from harness.storage import repo

logger = logging.getLogger("harness.agents.observer")

_SYSTEM_PROMPT = (
    "You are Observer, an agent that writes the final delivery summary for a "
    "Harness Engineering task. Output valid JSON only."
)

# 与其他 agent 一致的源码截断上限（observer 这里主要是 artifact 摘要）
_MAX_SNIPPET = 2000


def resolve_model_for_tier_safe(tier: str) -> str:
    """给定 tier 返回模型名；未知/无法解析时回退空串，避免 report 渲染失败。"""
    try:
        m = resolve_model_for_tier(tier)
        return m or "unknown"
    except Exception:
        return "unknown"


DELIVERY_TEMPLATE = dedent(
    """\
    # Delivery Report

    - task_id: {task_id}
    - status: DONE
    - gates_passed: G0_Intake → G1_Plan → G2_Arch → G3_Gen → G4_LintBuild →
      G5_Review → G6_Security → G7_Test → G8_Deliver

    ## Artifacts

    - taskcard.json
    - spec.md / interfaces.yaml / feasibility.md
    - src/{task_id}_hello.py / CHANGES.md / build_report.json
    - review_report.md / review_report_security.md
    - tests/{task_id}_test_hello.py / test_report.md / coverage_report.json
    - delivery_report.md (本文件)

    ## 说明

    本次任务由 walking-skeleton stub 产出，所有 Agent 返回固定结构；
    真实 LLM 接入后，本报告字段不变，仅内容更丰富。
    """
)


class Observer(BaseAgent):
    name = "Observer"

    # ── Stub 路径 ────────────────────────────────────────────
    def _act(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        art = self.write(
            ctx,
            "delivery_report.md",
            DELIVERY_TEMPLATE.format(task_id=ctx.task_id),
        )
        return AgentResult(
            status=AgentStatus.OK,
            verdict=None,
            artifacts=[art],
            reason_chain=[
                "Observer: 归集 9 个 Gate 的 artifact 索引",
                "Observer: delivery_report.md 已落盘",
            ],
            next_hint="任务完成，可 he task status 查看",
        )

    # ── LLM 路径 ────────────────────────────────────────────
    def _act_llm(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        # ── 1) 从 DB 聚合硬数据 ──
        facts = _collect_facts(ctx.task_id, ctx.task_dir)
        if not facts["artifacts_index"]:
            logger.warning("Observer 无任何 artifact，降级 Stub")
            return self._act(msg, ctx)

        # ── 2) 构造 prompt 上下文 ──
        prompt_vars = dict(
            task_id=ctx.task_id,
            title=facts["title"],
            requirement=facts["requirement"],
            cost_usd=facts["cost_usd"],
            budget_usd=facts["budget_usd"],
            duration_sec=facts["duration_sec"],
            gate_matrix=facts["gate_matrix"],
            llm_call_rows=facts["llm_call_rows"],
            taskcard_snippet=facts["taskcard_snippet"],
            spec_summary=facts["spec_summary"],
            changes_md=facts["changes_md"],
            review_summary=facts["review_summary"],
            security_summary=facts["security_summary"],
            test_summary=facts["test_summary"],
        )

        user_prompt = render("observer", **prompt_vars)

        # ── 3) 调 LLM（small tier） ──
        tier = (self.contract.get("model_tier") or "small").strip() or "small"
        # contract 原装 model_tier 是 'none'，兜底到 'small'
        if tier == "none":
            tier = "small"
        llm_out, cost = call_llm(
            agent=self.name,
            task_id=ctx.task_id,
            gate=ctx.gate,
            tier=tier,
            system=_SYSTEM_PROMPT,
            user=user_prompt,
            response_schema=ObserverOutput,
        )

        # 把本次 Observer 自己的 cost 加到"全任务合计"里（此时 task.cost_used_usd
        # 还没来得及反映本次调用；且 facts['llm_call_rows'] 已故意排除 Observer
        # 以免在 prompt 里让 LLM 自述。这里只补齐最终 report 的"合计行"。
        total_cost_incl_self = facts["cost_usd"] + float(cost.usd)

        # ── 4) 用硬数据 + LLM 叙事渲染 delivery_report.md ──
        report_text = _render_delivery_md(
            facts=facts,
            llm_out=llm_out,
            task_id=ctx.task_id,
            self_cost=float(cost.usd),
            self_tokens_in=int(cost.tokens_in),
            self_tokens_out=int(cost.tokens_out),
            self_model=resolve_model_for_tier_safe(tier),
            total_cost=total_cost_incl_self,
        )
        art = self.write(ctx, "delivery_report.md", report_text)

        reason_chain = [
            f"Observer(llm): 使用 tier={tier} 调用 DeepSeek，"
            f"tokens_in={cost.tokens_in}, tokens_out={cost.tokens_out}, "
            f"cache_hit={cost.cache_hit}, usd={cost.usd:.6f}",
            f"Observer(llm): health={llm_out.health}, "
            f"highlights={len(llm_out.highlights)}, risks={len(llm_out.risks)}, "
            f"next_steps={len(llm_out.next_steps)}",
            f"Observer(llm): 硬数据聚合 —— cost_total={facts['cost_usd']:.6f} USD, "
            f"duration={facts['duration_sec']}s, gates={len(facts['gate_matrix'])}",
        ]

        return AgentResult(
            status=AgentStatus.OK,
            verdict=None,  # Observer 不做裁决
            artifacts=[art],
            metrics={
                "health": llm_out.health,
                "highlights": len(llm_out.highlights),
                "risks": len(llm_out.risks),
                "next_steps": len(llm_out.next_steps),
                "total_llm_calls": len(facts["llm_call_rows"]),
            },
            reason_chain=reason_chain,
            next_hint="任务完成，可 he task status 查看",
        )


# ── DB 硬数据聚合 ─────────────────────────────────────────
def _collect_facts(task_id: str, task_dir) -> dict[str, Any]:
    """把 Observer 需要的"硬数据"一次性从 DB + 文件系统取齐。

    返回 dict 包含：
    - title / requirement / budget_usd / cost_usd
    - duration_sec（task_init → agent_end(Observer 之前) 的 wallclock）
    - gate_matrix：[{gate, agent, verdict, status}]
    - llm_call_rows：[{agent, model, tokens_in, tokens_out, usd, status}]
    - artifacts_index：完整的 artifact 路径列表
    - taskcard_snippet / spec_summary / changes_md / review_summary /
      security_summary / test_summary（各自控制长度）
    """
    # 1) Task 元信息
    task = repo.get_task(task_id)
    title = (task.title if task else "") or task_id
    requirement = (task.requirement if task else "") or "(missing)"
    budget_usd = float(task.budget_usd) if task and task.budget_usd else 0.0
    # budget 未在 Task 上持久化时（当前 submit 流程不写入），回退到全局默认
    if budget_usd <= 0:
        try:
            budget_usd = float(load_llm_config().task_budget_usd())
        except Exception:
            budget_usd = 0.0
    cost_usd = float(task.cost_used_usd) if task and task.cost_used_usd else 0.0

    # 优先使用 taskcard 中的语义摘要（经 Planner 解析后的结构化描述），
    # 而非 DB 中的原始模糊需求（如"帮我做个网站"）
    taskcard_path = task_dir / "taskcard.json"
    if taskcard_path.exists():
        try:
            tc_data = json.loads(taskcard_path.read_text(encoding="utf-8"))
            requirement = tc_data.get("requirement_digest") or requirement
            title = tc_data.get("title") or title
        except Exception:
            pass

    # 2) 事件流 → gate_matrix / duration
    events = repo.list_events(task_id)
    gate_matrix: list[dict[str, Any]] = []
    duration_sec = 0
    first_ts: datetime | None = None
    last_ts: datetime | None = None
    for ev in events:
        if first_ts is None or ev.created_at < first_ts:
            first_ts = ev.created_at
        if last_ts is None or ev.created_at > last_ts:
            last_ts = ev.created_at
        if ev.kind == "agent_end" and ev.gate and ev.agent:
            payload = ev.payload or {}
            gate_matrix.append(
                {
                    "gate": ev.gate,
                    "agent": ev.agent,
                    "verdict": payload.get("verdict"),
                    "status": payload.get("status") or "ok",
                }
            )
    if first_ts and last_ts:
        duration_sec = int((last_ts - first_ts).total_seconds())

    # 3) LLM 调用明细 —— 直接查 llm_calls 表
    from sqlmodel import select

    from harness.storage.models import LLMCall

    llm_call_rows: list[dict[str, Any]] = []
    with db_mod.session_scope() as s:
        rows = list(
            s.exec(
                select(LLMCall)
                .where(LLMCall.task_id == task_id)
                .order_by(LLMCall.id)
            ).all()
        )
        # 排除 Observer 自己（此时可能还没写入；即便写入也不自述）
        for r in rows:
            if r.agent == "Observer":
                continue
            llm_call_rows.append(
                {
                    "agent": r.agent,
                    "model": r.model,
                    "tokens_in": r.tokens_in,
                    "tokens_out": r.tokens_out,
                    "usd": float(r.usd),
                    "status": r.status,
                }
            )

    # 4) Artifact 索引
    artifacts = repo.list_artifacts(task_id)
    artifacts_index = sorted([a.path for a in artifacts])

    # 5) 上游产物摘要（读取内容 + 长度截断）
    def _read(rel: str) -> str:
        p = task_dir / rel
        if not p.exists():
            return "(missing)"
        try:
            txt = p.read_text(encoding="utf-8")
            return txt if len(txt) <= _MAX_SNIPPET else txt[:_MAX_SNIPPET] + "\n# ... (truncated) ..."
        except Exception:
            return "(unreadable)"

    taskcard_raw = _read("taskcard.json")
    try:
        taskcard_obj = json.loads(taskcard_raw)
        taskcard_snippet = (
            f"title={taskcard_obj.get('title')}, "
            f"write_scope={taskcard_obj.get('write_scope')}, "
            f"acceptance_criteria={taskcard_obj.get('acceptance_criteria')}"
        )
    except Exception:
        taskcard_snippet = taskcard_raw[:500]

    spec_raw = _read("spec.md")
    feasibility_raw = _read("feasibility.md")
    spec_summary = _truncate(
        f"[spec.md §摘要]\n{_first_n_lines(spec_raw, 40)}\n\n"
        f"[feasibility.md]\n{_first_n_lines(feasibility_raw, 20)}",
        1600,
    )

    changes_md = _truncate(_read("CHANGES.md"), 800)
    review_summary = _truncate(_read("review_report.md"), 1200)
    security_summary = _truncate(_read("review_report_security.md"), 1200)
    test_summary = _truncate(_read("test_report.md"), 1000)

    return {
        "title": title,
        "requirement": _truncate(requirement, 400),
        "budget_usd": budget_usd,
        "cost_usd": cost_usd,
        "duration_sec": duration_sec,
        "gate_matrix": gate_matrix,
        "llm_call_rows": llm_call_rows,
        "artifacts_index": artifacts_index,
        "taskcard_snippet": taskcard_snippet,
        "spec_summary": spec_summary,
        "changes_md": changes_md,
        "review_summary": review_summary,
        "security_summary": security_summary,
        "test_summary": test_summary,
    }


def _truncate(text: str, limit: int) -> str:
    if not text:
        return "(empty)"
    if len(text) <= limit:
        return text
    return text[:limit] + "\n# ... (truncated) ..."


def _first_n_lines(text: str, n: int) -> str:
    lines = text.splitlines()
    if len(lines) <= n:
        return text
    return "\n".join(lines[:n]) + "\n# ... (more lines truncated) ..."


# ── Markdown 渲染 ─────────────────────────────────────────
def _render_delivery_md(
    *,
    facts: dict[str, Any],
    llm_out: ObserverOutput,
    task_id: str,
    self_cost: float,
    self_tokens_in: int,
    self_tokens_out: int,
    self_model: str,
    total_cost: float,
) -> str:
    """把 LLM 叙事 + Agent 端硬数据拼成最终的 delivery_report.md。

    Observer 自身的 LLM 调用单独用 ``self_*`` 参数传入（此时 task.cost_used_usd
    还没更新，DB 也可能未落该记录），由 renderer 补充到成本表末行。
    """
    lines: list[str] = []
    lines.append("# Delivery Report")
    lines.append("")
    lines.append(f"- task_id: {task_id}")
    lines.append(f"- title: {facts['title']}")
    lines.append("- status: DONE")
    lines.append(f"- health: **{llm_out.health}**")
    lines.append(
        f"- duration: {facts['duration_sec']} s"
        f" | cost: USD {total_cost:.6f}"
        f" (budget {facts['budget_usd']:.4f})"
    )
    lines.append("")

    # ── 叙事区 ──
    lines.append("## 概述")
    lines.append("")
    lines.append(llm_out.headline.strip())
    lines.append("")

    if llm_out.highlights:
        lines.append("## 亮点")
        lines.append("")
        for h in llm_out.highlights:
            lines.append(f"- {h}")
        lines.append("")

    if llm_out.risks:
        lines.append("## 已知风险 / 遗留")
        lines.append("")
        for r in llm_out.risks:
            lines.append(f"- {r}")
        lines.append("")
    else:
        lines.append("## 已知风险 / 遗留")
        lines.append("")
        lines.append("（空）—— 未识别显著风险")
        lines.append("")

    if llm_out.next_steps:
        lines.append("## 建议下一步")
        lines.append("")
        for n in llm_out.next_steps:
            lines.append(f"- {n}")
        lines.append("")

    # ── 硬数据区 ──
    lines.append("## Gate 结论矩阵")
    lines.append("")
    lines.append("| gate | agent | verdict | status |")
    lines.append("|---|---|---|---|")
    for g in facts["gate_matrix"]:
        lines.append(
            f"| {g['gate']} | {g['agent']} | "
            f"{g['verdict'] if g['verdict'] is not None else '-'} | {g['status']} |"
        )
    lines.append("")

    lines.append("## LLM 成本明细")
    lines.append("")
    lines.append("| agent | model | tokens_in | tokens_out | USD |")
    lines.append("|---|---|---|---|---|")
    for r in facts["llm_call_rows"]:
        lines.append(
            f"| {r['agent']} | {r['model']} | "
            f"{r['tokens_in']} | {r['tokens_out']} | {r['usd']:.6f} |"
        )
    # 把 Observer 自己作为最后一行补进来
    lines.append(
        f"| Observer | {self_model} | "
        f"{self_tokens_in} | {self_tokens_out} | {self_cost:.6f} |"
    )
    lines.append(
        f"| **合计** | — | — | — | **{total_cost:.6f}** |"
    )
    lines.append("")

    lines.append("## Artifacts 索引")
    lines.append("")
    for p in facts["artifacts_index"]:
        lines.append(f"- `{p}`")
    lines.append("")

    return "\n".join(lines)
