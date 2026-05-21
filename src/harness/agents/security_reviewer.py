"""SecurityReviewer Agent —— 支持 Stub 与 LLM 两条路径。

- ``_act``：Stub 实现（Phase 0 原版），产出固定 PASS + findings=[] 的报告
- ``_act_llm``：Phase 2d 引入；读 src/*.py + review_report.md + 错误码 SSOT，
  让 DeepSeek V4-Flash 按 P0/P1/P2 分级做安全静态评审
  **重要防线**：LLM 给出的 P0 findings 在 agent 侧会**二次兜底**强制 FAIL，
  避免 LLM 明明识别出 P0 问题却给 PASS 的滑坡。
"""
from __future__ import annotations

import logging
import os
from textwrap import dedent
from typing import Any

from harness.agents.base import AgentContext, BaseAgent
from harness.agents.prompts import render
from harness.contracts.hemcp import AgentResult, HEMessage
from harness.contracts.states import AgentStatus, Verdict
from harness.llm import SecurityReviewOutput, call_llm

# 复用 architect 里已经实现的错误码 SSOT 加载器（避免重复实现）
from harness.agents.architect import _load_error_registry

logger = logging.getLogger("harness.agents.security_reviewer")

_SYSTEM_PROMPT = (
    "You are SecurityReviewer, an agent that performs static security review on "
    "Python source code. Output valid JSON only."
)

SECURITY_TEMPLATE = dedent(
    """\
    # Security Review Report

    - task_id: {task_id}
    - reviewer: SecurityReviewer (stub)
    - verdict: PASS

    ## findings

    (空) —— MVP walking-skeleton 范围不引入外部调用，无 P0/P1/P2 问题

    ## 检查项

    | 维度 | 结论 |
    |---|---|
    | 硬编码密钥 | PASS |
    | 注入面（SQLi/RCE） | PASS |
    | 外部网络调用 | PASS（未引入） |
    | 依赖合规 | PASS |
    """
)


class SecurityReviewer(BaseAgent):
    name = "SecurityReviewer"

    # ── Stub 路径 ────────────────────────────────────────────
    def _act(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        art = self.write(
            ctx,
            "review_report_security.md",
            SECURITY_TEMPLATE.format(task_id=ctx.task_id),
        )
        # 生产环境下 Stub 不应无条件放行；测试环境可通过 HARNESS_STUB_PASS=on 保持旧行为
        stub_pass = os.environ.get("HARNESS_STUB_PASS", "").strip().lower() in ("on", "1", "true", "yes")
        if stub_pass:
            return AgentResult(
                status=AgentStatus.OK,
                verdict=Verdict.PASS,
                artifacts=[art],
                metrics={"findings": []},
                reason_chain=[
                    "SecurityReviewer(stub): 静态扫描未命中 P0 规则",
                    "SecurityReviewer(stub): findings 为空，通过",
                ],
                next_hint="QA 进入测试阶段",
            )
        return AgentResult(
            status=AgentStatus.OK,
            verdict=Verdict.FAIL,
            artifacts=[art],
            metrics={"findings": []},
            reason_chain=[
                "SecurityReviewer(stub): 当前走的是 Stub 降级路径，无法对产物做实质性安全评审",
                "SecurityReviewer(stub): Stub 模式下不应无条件放行，verdict=FAIL 以阻断流水线",
                "SecurityReviewer(stub): 请检查 LLM 配置（API Key / 网络连通性）后重试",
            ],
            next_hint="需修复 LLM 调用后重新执行",
        )

    # ── LLM 路径 ────────────────────────────────────────────
    def _act_llm(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        review_md = _safe_read(ctx, "review_report.md")
        changes_md = _safe_read(ctx, "CHANGES.md")
        impl_plan_md = _safe_read(ctx, "impl_plan.md")
        source_files = _collect_source_files(ctx)

        if not source_files:
            logger.warning("SecurityReviewer 无源码可评审，降级 Stub")
            return self._act(msg, ctx)

        taskcard_title = _load_taskcard_title(ctx) or ctx.task_id
        error_codes = [e["code"] for e in _load_error_registry()]

        user_prompt = render(
            "security_reviewer",
            task_id=ctx.task_id,
            title=taskcard_title,
            changes_md=changes_md or "(missing)",
            review_report_md=review_md or "(missing)",
            impl_plan_md=impl_plan_md or "(当前任务未提供 impl_plan.md)",
            source_files=source_files,
            error_codes=error_codes,
        )

        tier = (self.contract.get("model_tier") or "medium").strip() or "medium"
        llm_out, cost = call_llm(
            agent=self.name,
            task_id=ctx.task_id,
            gate=ctx.gate,
            tier=tier,
            system=_SYSTEM_PROMPT,
            user=user_prompt,
            response_schema=SecurityReviewOutput,
        )

        # ── 二次兜底：P0 findings 必须阻断，不相信 LLM 的自我评定 ──
        p0_count = sum(1 for f in llm_out.findings if f.severity == "P0")
        p1_count = sum(1 for f in llm_out.findings if f.severity == "P1")
        # 把 LLM 返回的 str verdict 转为枚举（LLM schema 已保证 PASS/FAIL）
        effective_verdict: Verdict = Verdict(llm_out.verdict)
        override_note = ""
        if p0_count > 0 and effective_verdict != Verdict.FAIL:
            effective_verdict = Verdict.FAIL
            override_note = f"（Agent 兜底：命中 {p0_count} 条 P0，强制 FAIL）"
        elif p1_count >= 2 and effective_verdict != Verdict.FAIL:
            effective_verdict = Verdict.FAIL
            override_note = f"（Agent 兜底：命中 {p1_count} 条 P1，强制 FAIL）"

        report_text = _render_security_md(
            ctx.task_id, llm_out, effective_verdict, override_note
        )
        art = self.write(ctx, "review_report_security.md", report_text)

        reason_chain = [
            f"SecurityReviewer(llm): 使用 tier={tier} 调用 DeepSeek，"
            f"tokens_in={cost.tokens_in}, tokens_out={cost.tokens_out}, "
            f"cache_hit={cost.cache_hit}, usd={cost.usd:.6f}",
            f"SecurityReviewer(llm): LLM verdict={llm_out.verdict}, "
            f"effective={effective_verdict}{override_note}",
            f"SecurityReviewer(llm): findings P0={p0_count} / P1={p1_count} / "
            f"P2={sum(1 for f in llm_out.findings if f.severity == 'P2')}",
        ]

        return AgentResult(
            status=AgentStatus.OK,
            verdict=effective_verdict,
            artifacts=[art],
            metrics={
                "findings_total": len(llm_out.findings),
                "p0": p0_count,
                "p1": p1_count,
            },
            reason_chain=reason_chain,
            next_hint="QA 进入测试阶段",
        )


# ── 模块级工具（与 code_reviewer 相似；此处内联避免跨文件循环依赖） ───
def _safe_read(ctx: AgentContext, rel: str) -> str:
    p = ctx.task_dir / rel
    if not p.exists():
        return ""
    try:
        return p.read_text(encoding="utf-8")
    except Exception:
        return ""


def _load_taskcard_title(ctx: AgentContext) -> str | None:
    import json

    p = ctx.task_dir / "taskcard.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("title")
    except Exception:
        return None


def _collect_source_files(ctx: AgentContext) -> list[dict[str, str]]:
    """收集 src/ 下所有源码文件；单文件超过 8000 字符会被截断。"""
    src_dir = ctx.task_dir / "src"
    if not src_dir.exists():
        return []
    out: list[dict[str, str]] = []
    MAX_CHARS = 8000
    for f in sorted(src_dir.rglob("*")):
        if not f.is_file():
            continue
        if f.suffix not in _SOURCE_EXTENSIONS:
            continue
        try:
            content = f.read_text(encoding="utf-8")
        except Exception:
            continue
        if len(content) > MAX_CHARS:
            content = content[:MAX_CHARS] + "\n# ... (truncated) ..."
        out.append({"path": f"src/{f.relative_to(src_dir).as_posix()}", "content": content})
    return out


# 支持评审的源码文件扩展名
_SOURCE_EXTENSIONS: set[str] = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs",
    ".vue", ".svelte",
    ".html", ".htm", ".css", ".scss", ".sass", ".less",
    ".json", ".yaml", ".yml", ".toml",
    ".go", ".rs", ".java", ".c", ".h", ".cpp", ".hpp",
    ".sh", ".bash", ".rb", ".php",
}


def _render_security_md(
    task_id: str,
    out: SecurityReviewOutput,
    effective_verdict: Verdict,
    override_note: str,
) -> str:
    """渲染 review_report_security.md；effective_verdict 为 agent 兜底后的最终裁决。"""
    lines: list[str] = []
    lines.append("# Security Review Report")
    lines.append("")
    lines.append(f"- task_id: {task_id}")
    lines.append("- reviewer: SecurityReviewer (llm)")
    lines.append(f"- verdict: {effective_verdict.value}{override_note}")
    if out.verdict != effective_verdict.value:
        lines.append(f"- llm_original_verdict: {out.verdict}")
    lines.append("")
    lines.append("## 评审摘要")
    lines.append("")
    lines.append(out.summary.strip())
    lines.append("")

    lines.append("## findings")
    lines.append("")
    if out.findings:
        lines.append("| severity | category | file | message | recommendation |")
        lines.append("|---|---|---|---|---|")
        for f in out.findings:
            msg = f.message.replace("|", "\\|").replace("\n", " ")
            rec = (f.recommendation or "-").replace("|", "\\|").replace("\n", " ")
            file_col = f.file or "-"
            lines.append(
                f"| {f.severity} | {f.category} | {file_col} | {msg} | {rec} |"
            )
        lines.append("")
    else:
        lines.append("（空）—— 未检出问题")
        lines.append("")

    lines.append("## 检查项")
    lines.append("")
    lines.append("| 维度 | 结论 |")
    lines.append("|---|---|")
    # 有序列出 5 维（LLM 可能少给或多给，这里兜底默认 N/A）
    canonical = [
        ("hardcoded_secret", "硬编码密钥"),
        ("injection", "注入面（SQLi/RCE）"),
        ("network_call", "外部网络调用"),
        ("deps_allowlist", "依赖合规"),
        ("log_privacy", "日志隐私"),
    ]
    checks = out.checks or {}
    for key, label in canonical:
        lines.append(f"| {label} | {checks.get(key, 'N/A')} |")
    lines.append("")
    return "\n".join(lines)
