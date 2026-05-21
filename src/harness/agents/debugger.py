"""Debugger Agent —— 自愈回路决策者（Phase 2g）。

与其它 Agent 的关键差异：
- **不占 forward_edges 的任何 Gate**（bound_stages=[]）
- 仅在某个 Gate 判 FAIL 时被 Orchestrator 作为旁路调度一次
- 不修代码；只落 ``debug_report.md`` 并把 rewind_to + feedback 写回 ``AgentResult.metrics``
  供 Orchestrator 拿去执行跨 Gate 回退

Orchestrator 调用约定（见 engine._invoke_debugger）：
    msg.payload = {
        "task_id": ...,
        "failed_gate": "G5_Review",
        "failed_agent": "CodeReviewer",
        "failure_reason": "AGENT_FAIL:CodeReviewer / verdict=FAIL",
        "reason_chain": [...],
        "attempts_so_far": 0,
    }

Stub 路径：固定回退到 G3_Gen（覆盖面最广的选择），feedback 占位。
LLM 路径：调用 DeepSeek，严格按 ``DebuggerOutput`` 解析。
"""
from __future__ import annotations

import logging
from pathlib import Path
from textwrap import dedent
from typing import Any

from harness.agents.base import AgentContext, BaseAgent
from harness.agents.prompts import render
from harness.contracts.hemcp import AgentResult, HEMessage
from harness.contracts.loader import DEFAULT_REPO_ROOT, load_all
from harness.contracts.states import AgentStatus
from harness.llm import DebuggerOutput, call_llm

logger = logging.getLogger("harness.agents.debugger")

_SYSTEM_PROMPT = (
    "You are Debugger, a dispatcher-style agent. You never modify code. "
    "You analyze a failed gate and decide which gate to rewind to. "
    "Output valid JSON only."
)

# ── 失败 Gate → 默认回退目标（与 workflow.rewind_edges 对齐）──
_DEFAULT_REWIND = {
    "G4_LintBuild": "G3_Gen",
    "G5_Review": "G3_Gen",
    "G6_Security": "G3_Gen",
    "G7_Test": "G3_Gen",
}


# C5：失败分类启发式规则。Stub 路径用关键词匹配；LLM 路径优先用 LLM 给出的分类。
_FAILURE_CATEGORY_RULES: list[tuple[str, list[str]]] = [
    (
        "PATH_MISMATCH",
        [
            "modulenotfounderror", "no module named", "importerror",
            "cannot import", "找不到模块", "import 路径", "import path",
            "缺少上游 artifact", "preconditionfailed",
            "file not found", "no such file",
            "syntaxerror", "invalid syntax",  # 文件名含 uuid 导致非法 module
        ],
    ),
    (
        "DEPENDENCY_MISSING",
        [
            "modulenotfounderror: no module named '",  # 优先比 PATH_MISMATCH 更具体
            "pip install", "requirements", "未声明的外部依赖",
        ],
    ),
    (
        "CONTRACT_VIOLATION",
        [
            "fr 丢失", "fr 缺失", "字段不符", "contract", "不自洽",
            "spec 和", "interfaces", "endpoint", "postcondition",
            "schema 校验", "contract 校验",
        ],
    ),
    (
        "CONFIG_ERROR",
        [
            "build_failed", "build failed", "lint_failed", "ruff",
            "pytest 配置", "pytest.ini", "pyproject.toml",
        ],
    ),
    (
        "LLM_LOGIC_ERROR",
        [
            "assertionerror", "assert", "expected", "actual", "断言",
            "返回值", "等于", "should be", "should equal",
        ],
    ),
]


def _classify_failure(failure_reason: str, reason_chain: list[str]) -> str:
    """启发式失败分类。返回 ``DebuggerOutput.failure_category`` 中的合法值。

    优先级按 ``_FAILURE_CATEGORY_RULES`` 顺序：第一条命中即返回。
    全都不命中时返回 ``"UNKNOWN"``。
    """
    haystack = (failure_reason + "\n" + "\n".join(reason_chain)).lower()
    for category, keywords in _FAILURE_CATEGORY_RULES:
        for kw in keywords:
            if kw.lower() in haystack:
                return category
    return "UNKNOWN"


class Debugger(BaseAgent):
    """自愈回路决策者；bound_stages=[]，仅由 Orchestrator 旁路触发。"""

    name = "Debugger"

    # ── Stub 路径 ───────────────────────────────────
    def _act(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        failed_gate = str(msg.payload.get("failed_gate") or "G5_Review")
        failed_agent = str(msg.payload.get("failed_agent") or "Unknown")
        failure_reason = str(msg.payload.get("failure_reason") or "FAIL")
        attempts_so_far = int(msg.payload.get("attempts_so_far") or 0)
        raw_chain = msg.payload.get("reason_chain") or []
        reason_chain = [str(x) for x in raw_chain if isinstance(x, (str, bytes))]

        rewind_to = _DEFAULT_REWIND.get(failed_gate, "G3_Gen")
        # C5：Stub 路径也给失败分类，仅靠关键词匹配
        category = _classify_failure(failure_reason, reason_chain)
        root_cause = f"{failed_agent} 在 {failed_gate} 判 FAIL；Stub 默认回退到 {rewind_to}。分类：{category}"
        feedback = (
            f"请根据 {failed_agent} 的 reason_chain 修正代码；"
            f"特别是失败原因：{failure_reason}"
        )
        if category == "PATH_MISMATCH":
            feedback += (
                "\n该失败被判定为路径不一致（PATH_MISMATCH）。请检查与 impl_plan.md "
                "的 directory_layout / modules 是否一致，不要在文件名里嵌入 task_id，"
                "不要为同类文件生成多个别名副本。"
            )
        report_md = _render_report(
            failed_gate=failed_gate,
            failed_agent=failed_agent,
            failure_reason=failure_reason,
            root_cause=root_cause,
            rewind_to=rewind_to,
            feedback=feedback,
            attempts_so_far=attempts_so_far,
            confidence=0.4,
            source="stub",
            failure_category=category,
        )
        art = self.write(ctx, "debug_report.md", report_md)
        return AgentResult(
            status=AgentStatus.OK,
            verdict=None,
            artifacts=[art],
            reason_chain=[
                f"Debugger(stub): 失败 Gate={failed_gate}，建议回退到 {rewind_to}",
                f"Debugger(stub): failure_category={category}",
                f"Debugger(stub): attempts_so_far={attempts_so_far}",
            ],
            metrics={
                "rewind_to": rewind_to,
                "feedback_for_next_run": feedback,
                "root_cause": root_cause,
                "failure_category": category,
                "confidence": 0.4,
                "attempts_so_far": attempts_so_far,
            },
            next_hint=f"rewind→{rewind_to}",
        )
    # ── LLM 路径 ───────────────────────────────────────────
    def _act_llm(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        failed_gate = str(msg.payload.get("failed_gate") or "G5_Review")
        failed_agent = str(msg.payload.get("failed_agent") or "Unknown")
        failure_reason = str(msg.payload.get("failure_reason") or "FAIL")
        raw_chain = msg.payload.get("reason_chain") or []
        reason_chain = [str(x) for x in raw_chain if isinstance(x, (str, bytes))]
        attempts_so_far = int(msg.payload.get("attempts_so_far") or 0)

        rewind_whitelist = _load_rewind_whitelist()
        artifacts_digest = _build_artifacts_digest(ctx.task_dir)
        impl_plan_md = _read_impl_plan(ctx.task_dir)

        user_prompt = render(
            "debugger",
            task_id=ctx.task_id,
            failed_gate=failed_gate,
            failed_agent=failed_agent,
            failure_reason=failure_reason,
            reason_chain=reason_chain or ["(上游未提供 reason_chain)"],
            artifacts_digest=artifacts_digest,
            impl_plan_md=impl_plan_md,
            rewind_whitelist=rewind_whitelist,
            attempts_so_far=attempts_so_far,
        )

        tier = (self.contract.get("model_tier") or "medium").strip() or "medium"
        llm_out, cost = call_llm(
            agent=self.name,
            task_id=ctx.task_id,
            gate=ctx.gate,
            tier=tier,
            system=_SYSTEM_PROMPT,
            user=user_prompt,
            response_schema=DebuggerOutput,
        )

        # 二次硬校验：rewind_to 必须在白名单内；否则退化为 _DEFAULT_REWIND
        allowed_targets = {e["to"] for e in rewind_whitelist if e.get("from") == failed_gate}
        rewind_to = llm_out.rewind_to
        override = False
        if rewind_to not in allowed_targets:
            safe = _DEFAULT_REWIND.get(failed_gate)
            if safe and safe in {e["to"] for e in rewind_whitelist}:
                logger.warning(
                    "Debugger LLM 给出的 rewind_to=%s 不在 %s 的白名单 %s 内，强制改为 %s",
                    rewind_to, failed_gate, allowed_targets, safe,
                )
                rewind_to = safe
                override = True
            else:
                # 白名单里连 fallback 都没有，只能让上游继续 FAIL
                rewind_to = ""

        # 落盘 report_markdown；若 LLM 输出里缺 attempts_so_far 行，这里也能兜底
        report_md = llm_out.report_markdown
        if "attempts_so_far" not in report_md:
            report_md = report_md.rstrip() + f"\n\n_attempts_so_far: {attempts_so_far}_\n"
        if override:
            report_md = (
                report_md.rstrip()
                + f"\n\n> ⚠ Orchestrator 覆盖：原始 LLM rewind_to={llm_out.rewind_to}，"
                + f"不在 {failed_gate} 的白名单，强制改为 {rewind_to}\n"
            )

        art = self.write(ctx, "debug_report.md", report_md)

        reason_chain_out = [
            f"Debugger(llm): 使用 tier={tier} 调用 DeepSeek，"
            f"tokens_in={cost.tokens_in}, tokens_out={cost.tokens_out}, "
            f"cache_hit={cost.cache_hit}, usd={cost.usd:.6f}",
            f"Debugger(llm): 失败 Gate={failed_gate}，决策 rewind_to={rewind_to}"
            + ("（白名单覆盖）" if override else ""),
            f"Debugger(llm): failure_category={llm_out.failure_category}",
            f"Debugger(llm): confidence={llm_out.confidence:.2f}",
        ]

        return AgentResult(
            status=AgentStatus.OK,
            verdict=None,
            artifacts=[art],
            reason_chain=reason_chain_out,
            metrics={
                "rewind_to": rewind_to,
                "feedback_for_next_run": llm_out.feedback_for_next_run,
                "root_cause": llm_out.root_cause,
                "failure_category": llm_out.failure_category,
                "confidence": llm_out.confidence,
                "attempts_so_far": attempts_so_far,
                "rewind_override": override,
            },
            next_hint=f"rewind→{rewind_to}" if rewind_to else "no-rewind-possible",
        )


# ── 模块级工具 ──────────────────────────────────────────

def _render_report(
    *,
    failed_gate: str,
    failed_agent: str,
    failure_reason: str,
    root_cause: str,
    rewind_to: str,
    feedback: str,
    attempts_so_far: int,
    confidence: float,
    source: str,
    failure_category: str = "UNKNOWN",
) -> str:
    return dedent(
        f"""\
        # Debug Report

        - **失败 Gate**：{failed_gate}
        - **失败 Agent**：{failed_agent}
        - **失败原因**：{failure_reason}
        - **failure_category**：{failure_category}
        - **source**：{source}

        ## 根因分析
        {root_cause}

        ## 回退决策
        - rewind_to: **{rewind_to}**
        - confidence: {confidence:.2f}
        - attempts_so_far: {attempts_so_far}

        ## 给下一次重跑的反馈
        {feedback}
        """
    )


def _read_impl_plan(task_dir: Path) -> str:
    """读取 impl_plan.md；缺失时给出兜底文本，避免下游模板引用失败。"""
    path = task_dir / "impl_plan.md"
    if not path.exists():
        return "(当前任务未提供 impl_plan.md，请按 reason_chain / artifacts 自行推断技术栈与目录布局。)"
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return "(impl_plan.md 读取失败，请按 reason_chain 自行推断。)"


def _load_rewind_whitelist() -> list[dict[str, str]]:
    """从 workflow.yaml 读 rewind_edges；失败时返回硬编码兜底。"""
    try:
        loaded = load_all(DEFAULT_REPO_ROOT)
        rewinds = loaded.workflow.get("rewind_edges") or []
        out: list[dict[str, str]] = []
        for e in rewinds:
            if not isinstance(e, dict):
                continue
            out.append(
                {
                    "from": str(e.get("from") or ""),
                    "to": str(e.get("to") or ""),
                    "when": str(e.get("when") or ""),
                }
            )
        return out
    except Exception as exc:  # pragma: no cover —— 配置加载失败不该阻塞
        logger.warning("_load_rewind_whitelist 失败，使用硬编码兜底：%s", exc)
        return [
            {"from": k, "to": v, "when": "fallback"}
            for k, v in _DEFAULT_REWIND.items()
        ]


def _build_artifacts_digest(task_dir: Path, *, limit: int = 12) -> str:
    """列出 task_dir 下已有的 artifact 文件相对路径 + 字节数，并内联关键结论类文件内容。

    关键结论类 artifact（失败诊断最需要看原文的几类）：
        review_report.md / review_report_security.md / test_report.md /
        coverage_report.json / build_report.json / CHANGES.md

    对这些文件：
    - 读前 ``_INLINE_SNIPPET_BYTES`` 字节（UTF-8 解码，errors=replace），
      拼接成 Markdown 代码块嵌入 digest；
    - 若文件不存在或读取异常，静默跳过，不阻塞 Debugger 决策。

    其它文件只列名字 + 字节数（原行为），保留 ``limit`` 条上限防止 digest 爆表。
    """
    if not task_dir.exists():
        return "(artifacts 目录不存在)"
    items: list[tuple[str, int]] = []
    for p in sorted(task_dir.rglob("*")):
        if not p.is_file():
            continue
        try:
            rel = p.relative_to(task_dir).as_posix()
            items.append((rel, p.stat().st_size))
        except Exception:
            continue
    if not items:
        return "(artifacts 目录为空)"
    head = items[:limit]
    more = len(items) - len(head)
    lines = [f"- `{rel}` ({size} bytes)" for rel, size in head]
    if more > 0:
        lines.append(f"- … 另有 {more} 个文件省略")

    # 追加关键结论类文件的内联片段
    snippets = _read_key_artifact_snippets(task_dir)
    if snippets:
        lines.append("")
        lines.append("## 关键失败 artifact 原文片段")
        lines.extend(snippets)
    return "\n".join(lines)


# Debugger 读取"结论类" artifact 时的内联预算（单文件字节上限）
_INLINE_SNIPPET_BYTES = 1200

# 这些文件在失败诊断时通常是根因所在，优先读原文
_KEY_ARTIFACT_NAMES: tuple[str, ...] = (
    "taskcard.json",
    "review_report.md",
    "review_report_security.md",
    "test_report.md",
    "coverage_report.json",
    "build_report.json",
    "CHANGES.md",
)


def _read_key_artifact_snippets(task_dir: Path) -> list[str]:
    """对 _KEY_ARTIFACT_NAMES 中存在的文件各读出前 _INLINE_SNIPPET_BYTES 字节，
    返回 Markdown 行（含代码块）。文件不存在/异常时跳过该项。
    """
    snippets: list[str] = []
    for name in _KEY_ARTIFACT_NAMES:
        p = task_dir / name
        if not p.is_file():
            continue
        try:
            raw = p.read_bytes()
        except Exception:  # pragma: no cover
            continue
        total = len(raw)
        chunk = raw[:_INLINE_SNIPPET_BYTES]
        try:
            text = chunk.decode("utf-8", errors="replace")
        except Exception:  # pragma: no cover
            continue
        truncated_mark = (
            f"\n… (文件共 {total} 字节，仅摘录前 {_INLINE_SNIPPET_BYTES} 字节)"
            if total > _INLINE_SNIPPET_BYTES
            else ""
        )
        # 以 json / 其它扩展名选择语言标签，避免 Markdown 渲染混乱
        lang = "json" if name.endswith(".json") else "markdown"
        snippets.append(f"\n### `{name}`\n\n```{lang}\n{text}{truncated_mark}\n```")
    return snippets


__all__ = ["Debugger"]
