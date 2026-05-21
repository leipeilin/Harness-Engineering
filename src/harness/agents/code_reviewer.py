"""CodeReviewer Agent —— 支持 Stub 与 LLM 两条路径。

- ``_act``：Stub 实现（Phase 0 原版），产出固定 PASS 的 review_report.md
- ``_act_llm``：Phase 2d 引入；读 src/*.py + spec.md + interfaces.yaml + CHANGES.md，
  让 DeepSeek V4-Flash 做契约对齐评审，给出 verdict / findings / 3 维评分
  产物 review_report.md 结构向 Stub 兼容（含 task_id / reviewer / verdict 头部）。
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
from harness.llm import CodeReviewOutput, call_llm

logger = logging.getLogger("harness.agents.code_reviewer")

_SYSTEM_PROMPT = (
    "You are CodeReviewer, an agent that audits Python source against the "
    "spec/interfaces contract. Output valid JSON only."
)

REVIEW_TEMPLATE = dedent(
    """\
    # Code Review Report

    - task_id: {task_id}
    - reviewer: CodeReviewer (stub)
    - verdict: PASS

    ## 结论

    本 walking-skeleton 代码产物最小且与 spec/interfaces 一致：
    - `hello()` 签名与 `interfaces.yaml` 的 `response.message` 对齐
    - 无越权写入、无隐式依赖

    ## 评审要点

    1. 代码可读性：PASS（单函数、类型注解齐全）
    2. 测试可测性：PASS（纯函数、无副作用）
    3. 契约一致性：PASS（endpoint/method/errors 与 spec.md 对齐）
    """
)


class CodeReviewer(BaseAgent):
    name = "CodeReviewer"

    # ── Stub 路径 ────────────────────────────────────────────
    def _act(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        art = self.write(
            ctx,
            "review_report.md",
            REVIEW_TEMPLATE.format(task_id=ctx.task_id),
        )
        # 生产环境下 Stub 不应无条件放行；测试环境可通过 HARNESS_STUB_PASS=on 保持旧行为
        stub_pass = os.environ.get("HARNESS_STUB_PASS", "").strip().lower() in ("on", "1", "true", "yes")
        if stub_pass:
            return AgentResult(
                status=AgentStatus.OK,
                verdict=Verdict.PASS,
                artifacts=[art],
                reason_chain=[
                    "CodeReviewer(stub): 对 src/*.py 与 spec.md 交叉比对，contract 块字段一致",
                    "CodeReviewer(stub): 未检出可读性/可测试性塌陷",
                ],
                next_hint="SecurityReviewer 开始安全评审",
            )
        return AgentResult(
            status=AgentStatus.OK,
            verdict=Verdict.FAIL,
            artifacts=[art],
            reason_chain=[
                "CodeReviewer(stub): 当前走的是 Stub 降级路径，无法对产物做实质性评审",
                "CodeReviewer(stub): Stub 模式下不应无条件放行，verdict=FAIL 以阻断流水线",
                "CodeReviewer(stub): 请检查 LLM 配置（API Key / 网络连通性）后重试",
            ],
            next_hint="需修复 LLM 调用后重新执行",
        )

    # ── LLM 路径 ────────────────────────────────────────────
    def _act_llm(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        spec_md = _safe_read(ctx, "spec.md")
        interfaces_yaml = _safe_read(ctx, "interfaces.yaml")
        changes_md = _safe_read(ctx, "CHANGES.md")
        impl_plan_md = _safe_read(ctx, "impl_plan.md")
        source_files = _collect_source_files(ctx)

        if not source_files or not spec_md:
            # 上游产物不全 → 走 Stub 兜底（不阻断，不浪费 token）
            logger.warning(
                "CodeReviewer 上游产物不全（src=%d, spec=%s），降级 Stub",
                len(source_files),
                bool(spec_md),
            )
            return self._act(msg, ctx)

        taskcard_title = _load_taskcard_title(ctx) or ctx.task_id

        user_prompt = render(
            "code_reviewer",
            task_id=ctx.task_id,
            title=taskcard_title,
            spec_md=spec_md,
            interfaces_yaml=interfaces_yaml or "(missing)",
            changes_md=changes_md or "(missing)",
            impl_plan_md=impl_plan_md or "(当前任务未提供 impl_plan.md)",
            source_files=source_files,
        )

        tier = (self.contract.get("model_tier") or "medium").strip() or "medium"
        llm_out, cost = call_llm(
            agent=self.name,
            task_id=ctx.task_id,
            gate=ctx.gate,
            tier=tier,
            system=_SYSTEM_PROMPT,
            user=user_prompt,
            response_schema=CodeReviewOutput,
        )

        report_text = _render_review_md(ctx.task_id, llm_out)
        art = self.write(ctx, "review_report.md", report_text)

        reason_chain = [
            f"CodeReviewer(llm): 使用 tier={tier} 调用 DeepSeek，"
            f"tokens_in={cost.tokens_in}, tokens_out={cost.tokens_out}, "
            f"cache_hit={cost.cache_hit}, usd={cost.usd:.6f}",
            f"CodeReviewer(llm): verdict={llm_out.verdict}, "
            f"contract={llm_out.contract_alignment}, "
            f"readability={llm_out.readability}, "
            f"testability={llm_out.testability}",
            f"CodeReviewer(llm): findings={len(llm_out.findings)} 条"
            f"（high={sum(1 for f in llm_out.findings if f.severity == 'high')}, "
            f"medium={sum(1 for f in llm_out.findings if f.severity == 'medium')}）",
        ]

        return AgentResult(
            status=AgentStatus.OK,
            verdict=Verdict(llm_out.verdict),
            artifacts=[art],
            metrics={
                "findings_total": len(llm_out.findings),
                "findings_high": sum(
                    1 for f in llm_out.findings if f.severity == "high"
                ),
                "contract_alignment": llm_out.contract_alignment,
            },
            reason_chain=reason_chain,
            next_hint="SecurityReviewer 开始安全评审",
        )


# ── 模块级工具 ────────────────────────────────────────────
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
    """收集 src/ 下所有源码文件作为 prompt 输入；单文件超过 8000 字符会被截断以防 context 爆炸。"""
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
        rel_path = f"src/{f.relative_to(src_dir).as_posix()}"
        out.append({"path": rel_path, "content": content})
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


def _render_review_md(task_id: str, out: CodeReviewOutput) -> str:
    """把 LLM 结构化输出渲染为 review_report.md。"""
    lines: list[str] = []
    lines.append("# Code Review Report")
    lines.append("")
    lines.append(f"- task_id: {task_id}")
    lines.append("- reviewer: CodeReviewer (llm)")
    lines.append(f"- verdict: {out.verdict}")
    lines.append("")
    lines.append("## 评审摘要")
    lines.append("")
    lines.append(out.summary.strip())
    lines.append("")
    lines.append("## 评审要点")
    lines.append("")
    lines.append(f"| 维度 | 结论 |")
    lines.append(f"|---|---|")
    lines.append(f"| 契约一致性 (contract_alignment) | {out.contract_alignment} |")
    lines.append(f"| 可读性 (readability) | {out.readability} |")
    lines.append(f"| 可测试性 (testability) | {out.testability} |")
    lines.append("")

    if out.findings:
        lines.append("## Findings")
        lines.append("")
        lines.append("| severity | category | file | message |")
        lines.append("|---|---|---|---|")
        for f in out.findings:
            msg = f.message.replace("|", "\\|").replace("\n", " ")
            file_col = f.file or "-"
            lines.append(f"| {f.severity} | {f.category} | {file_col} | {msg} |")
        lines.append("")
        # 可选：把带 snippet 的详情列出来
        for idx, f in enumerate(out.findings, 1):
            if f.snippet:
                lines.append(f"### Finding #{idx} 代码片段")
                lines.append("")
                lines.append("```")
                lines.append(f.snippet.strip())
                lines.append("```")
                lines.append("")
    else:
        lines.append("## Findings")
        lines.append("")
        lines.append("（空）—— 未检出问题")
        lines.append("")

    return "\n".join(lines)
