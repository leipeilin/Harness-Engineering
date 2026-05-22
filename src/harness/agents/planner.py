"""Planner Agent —— 支持 Stub 与 LLM 两条路径。

- ``_act``：Stub 实现（Phase 0 原版，保持不变），用于 LLM 未开启或调用失败时兜底。
- ``_act_llm``：Phase 1 引入的真 LLM 实现，走 DeepSeek V4-Flash + JSON Output。
  落盘的 ``taskcard.json`` 字段兼容 Stub 版（避免下游 Architect 需要适配）。
"""
from __future__ import annotations

import json

from harness.agents.base import AgentContext, BaseAgent
from harness.agents.prompts import render
from harness.contracts.hemcp import AgentResult, HEMessage
from harness.contracts.states import AgentStatus
from harness.llm import PlannerOutput, call_llm

_SYSTEM_PROMPT = (
    "You are Planner, an agent that converts free-form engineering requirements "
    "into a deterministic task card. Output valid JSON only."
)


class Planner(BaseAgent):
    name = "Planner"

    # ── Stub 路径 ────────────────────────────────
    def _act(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        taskcard = {
            "id": ctx.task_id,
            "title": msg.payload.get("title") or "walking-skeleton task",
            "write_scope": [
                f"artifacts/{ctx.task_id}/src/",
                f"artifacts/{ctx.task_id}/tests/",
                f"artifacts/{ctx.task_id}/CHANGES.md",
            ],
            "acceptance_criteria": [
                "hello() 返回 'ok'",
                "至少 1 条 pytest 用例",
                "CHANGES.md 描述变更",
            ],
            "requirement_digest": msg.payload.get("requirement", "")[:200],
            # 方案 A：与 LLM 路径保持字段一致，下游 Architect 能统一读取
            "non_functional_requirements": [],
            "assumptions": [],
            "open_questions": [],
            "context_hints": {},
        }
        art = self.write(ctx, "taskcard.json", json.dumps(taskcard, ensure_ascii=False, indent=2))
        return AgentResult(
            status=AgentStatus.OK,
            verdict=None,  # Planner 非批准类 Agent
            artifacts=[art],
            reason_chain=[
                "Planner(stub): 已从 requirement 中抽取 title + write_scope + acceptance_criteria",
                "Planner(stub): taskcard.json 已落盘",
            ],
            next_hint="Architect 可基于 taskcard 冻结 spec",
        )

    # ── LLM 路径 ────────────────────────────────────────────────
    def _act_llm(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        requirement = (msg.payload.get("requirement") or "").strip()
        title_hint = msg.payload.get("title") or ""
        clarification_answer = (msg.payload.get("clarification_answer") or "").strip()

        if not requirement:
            # 需求为空时不调 LLM，直接按 Stub 兜底（省 token，不触发 schema 错）
            return self._act(msg, ctx)

        user_prompt = render(
            "planner",
            task_id=ctx.task_id,
            requirement=requirement,
            title_hint=title_hint,
            clarification_answer=clarification_answer,
        )

        tier = (self.contract.get("model_tier") or "small").strip() or "small"
        llm_out, cost = call_llm(
            agent=self.name,
            task_id=ctx.task_id,
            gate=ctx.gate,
            tier=tier,
            system=_SYSTEM_PROMPT,
            user=user_prompt,
            response_schema=PlannerOutput,
        )

        # ── 有澄清问题：暂停流水线，等待用户答复 ──────────────────
        if llm_out.questions:
            clarification_payload = {
                "task_id": ctx.task_id,
                "questions": list(llm_out.questions),
                "title_draft": llm_out.title,
                "reasoning": (llm_out.reasoning or "")[:400],
            }
            art = self.write(
                ctx,
                "clarification_request.json",
                json.dumps(clarification_payload, ensure_ascii=False, indent=2),
            )
            return AgentResult(
                status=AgentStatus.NEEDS_CLARIFICATION,
                verdict=None,
                artifacts=[art],
                reason_chain=[
                    f"Planner(llm): 使用 tier={tier} 调用 DeepSeek，"
                    f"tokens_in={cost.tokens_in}, tokens_out={cost.tokens_out}, "
                    f"cache_hit={cost.cache_hit}, usd={cost.usd:.6f}",
                    f"Planner(llm): 需求存在歧义，生成 {len(llm_out.questions)} 条澄清问题",
                    "Planner(llm): clarification_request.json 已落盘，等待用户答复",
                ],
                next_hint="等待用户通过 /api/tasks/{task_id}/clarify 提交答复",
            )

        # ── 无歧义：正常生成 taskcard ──────────────────────────────
        # 兜底/规范化 write_scope：确保仍以 artifacts/<task_id>/ 为前缀
        normalized_scope = self._normalize_scope(llm_out.write_scope, ctx.task_id)

        # requirement_digest 使用 Planner 解析后的语义摘要（title + 验收点概要），
        # 而非原始用户输入截断——原始输入可能是模糊的（如"帮我做个网站"），
        # 经过澄清后 Planner 已提炼出明确的 title 和 acceptance_criteria
        digest_parts = [f"任务：{llm_out.title}"]
        if clarification_answer:
            digest_parts.append(f"用户补充说明：{clarification_answer[:100]}")
        digest_parts.append(f"验收点：{'；'.join(llm_out.acceptance_criteria[:5])}")
        semantic_digest = '\n'.join(digest_parts)[:400]

        taskcard = {
            "id": ctx.task_id,
            "title": llm_out.title,
            "write_scope": normalized_scope,
            "acceptance_criteria": list(llm_out.acceptance_criteria),
            "requirement_digest": semantic_digest,
            # 辅助字段（便于排查，下游 Architect 也会消费）
            "planner_reasoning": (llm_out.reasoning or "")[:400],
            "original_requirement": requirement[:200],
            # 方案 A 新增字段：Planner 对需求的补充性判定
            # （避免 Architect 凭空脑补）
            "non_functional_requirements": list(llm_out.non_functional_requirements or []),
            "assumptions": list(llm_out.assumptions or []),
            "open_questions": list(llm_out.open_questions or []),
            "context_hints": dict(llm_out.context_hints or {}),
        }
        art = self.write(
            ctx,
            "taskcard.json",
            json.dumps(taskcard, ensure_ascii=False, indent=2),
        )

        reason_chain = [
            f"Planner(llm): 使用 tier={tier} 调用 DeepSeek，"
            f"tokens_in={cost.tokens_in}, tokens_out={cost.tokens_out}, "
            f"cache_hit={cost.cache_hit}, usd={cost.usd:.6f}",
            f"Planner(llm): 产出 title='{llm_out.title[:40]}' "
            f"acceptance_criteria×{len(llm_out.acceptance_criteria)} "
            f"NFR×{len(llm_out.non_functional_requirements or [])} "
            f"assumptions×{len(llm_out.assumptions or [])}",
            "Planner(llm): taskcard.json 已落盘",
        ]
        return AgentResult(
            status=AgentStatus.OK,
            verdict=None,
            artifacts=[art],
            reason_chain=reason_chain,
            next_hint="Architect 可基于 taskcard 冻结 spec",
        )

    # ── 内部工具 ────────────────────────────────────────────────
    @staticmethod
    def _normalize_scope(scope: list[str], task_id: str) -> list[str]:
        """保证 scope 项以 ``artifacts/<task_id>/`` 起头；不合法项会被改写而非丢弃，
        防止 LLM 偶发给出相对路径导致 post_run write_scope 校验过严。"""
        prefix = f"artifacts/{task_id}/"
        result: list[str] = []
        seen: set[str] = set()
        for item in scope:
            p = (item or "").strip()
            if not p:
                continue
            if p.startswith(prefix):
                norm = p
            elif p.startswith("artifacts/"):
                # artifacts/<other_task>/xxx → 改写到当前任务
                rest = p.split("/", 2)
                norm = prefix + (rest[2] if len(rest) > 2 else "")
            else:
                norm = prefix + p.lstrip("/")
            if norm not in seen:
                seen.add(norm)
                result.append(norm)
        if not result:
            # LLM 完全没给 → 退化到 Stub 默认
            result = [
                f"{prefix}src/",
                f"{prefix}tests/",
                f"{prefix}CHANGES.md",
            ]
        return result
