"""Architect Agent —— 支持 Stub 与 LLM 两条路径。

- ``_act``：Stub 实现（Phase 0 原版，保持不变），用于 LLM 未开启或调用失败时兜底。
- ``_act_llm``：Phase 2a 引入的真 LLM 实现，走 DeepSeek V4-Pro（large tier）+ JSON Output。
  产物 spec.md / interfaces.yaml / feasibility.md 结构完全兼容 Stub 版
  （能通过 scripts/validate_spec.py，下游 Generator / QA 零适配）。
- Phase 2c：错误码白名单改为从 SSOT 动态加载（不再写死常量），并把 category/triggers
  一并喂给 LLM，避免 Architect 滥用 E_INTERNAL；prompt 新增 postcondition 硬性要求
  与 output 字段命名约束。
"""
from __future__ import annotations

import json
from pathlib import Path
from textwrap import dedent
from typing import Any

import yaml

from harness.agents.base import AgentContext, BaseAgent
from harness.agents.prompts import render
from harness.contracts.hemcp import AgentResult, HEMessage
from harness.contracts.states import AgentStatus, Verdict
from harness.llm import ArchitectOutput, ArchitectImplPlan, call_llm
from harness.storage import repo as storage_repo

_SYSTEM_PROMPT = (
    "You are Architect, an agent that produces machine-checkable FR contracts "
    "and a 4-dimension feasibility verdict for a given TaskCard. Output valid JSON only."
)

# 错误码 SSOT 路径（相对 repo 根）
_REPO_ROOT = Path(__file__).resolve().parents[3]
_ERROR_CODES_SSOT = _REPO_ROOT / "config" / "error_codes.yaml"

# 运行期缓存：避免每次调用都读盘解析 YAML
_ERROR_REGISTRY_CACHE: list[dict[str, Any]] | None = None


def _load_error_registry() -> list[dict[str, Any]]:
    """从 config/error_codes.yaml 动态加载错误码语义表。

    返回形如 ``[{code, category, http, triggers}, ...]``。解析失败时返回空列表，
    调用方应兜底（不阻断 Architect）。使用进程级缓存，调用 ``_reset_error_registry_cache``
    可在测试或热更新时重置。
    """
    global _ERROR_REGISTRY_CACHE
    if _ERROR_REGISTRY_CACHE is not None:
        return _ERROR_REGISTRY_CACHE
    try:
        raw = yaml.safe_load(_ERROR_CODES_SSOT.read_text(encoding="utf-8")) or {}
        codes = raw.get("codes") or []
        registry: list[dict[str, Any]] = []
        for item in codes:
            if not isinstance(item, dict) or not item.get("code"):
                continue
            registry.append(
                {
                    "code": str(item["code"]),
                    "category": str(item.get("category") or "unknown"),
                    "http": int(item.get("http") or 0),
                    "triggers": list(item.get("triggers") or []),
                }
            )
        _ERROR_REGISTRY_CACHE = registry
        return registry
    except Exception:
        _ERROR_REGISTRY_CACHE = []
        return _ERROR_REGISTRY_CACHE


def _reset_error_registry_cache() -> None:
    """测试钩子：清掉错误码 registry 缓存。"""
    global _ERROR_REGISTRY_CACHE
    _ERROR_REGISTRY_CACHE = None


def _allowed_error_codes() -> list[str]:
    """仅保留向后兼容：从 registry 投影出纯 code 列表。"""
    return [item["code"] for item in _load_error_registry()]


SPEC_TEMPLATE = dedent(
    """\
    # Spec —— Walking Skeleton Hello

    ## §1 概述

    本 spec 对应 taskcard `{task_id}`，描述最小的 hello 端点。

    ## §4 功能需求

    ### FR-99-hello —— Hello 端点

    ```yaml
    contract:
      fr_id: FR-99-hello
      endpoint: POST /api/v1/hello
      summary: 返回固定字符串 ok
      input:
        name: string/required/max=64
      output:
        message: string/required
      preconditions:
        - 调用方已通过认证
      postconditions:
        - 无副作用
      errors:
        - E_VALIDATION_ERROR
      idempotency_key: name
      rate_limit: "60/min per user"
    ```

    ## §6 可行性

    - performance: PASS
    - security: PASS
    - complexity: PASS
    - cost: PASS
    """
)

INTERFACES_YAML = dedent(
    """\
    version: 1
    endpoints:
      - fr_id: FR-99-hello
        method: POST
        path: /api/v1/hello
        request:
          name: string
        response:
          message: string
    """
)

FEASIBILITY_MD = dedent(
    """\
    # Feasibility Report

    | 维度 | 结论 | 备注 |
    |---|---|---|
    | performance | PASS | O(1) 返回 |
    | security | PASS | 无外部依赖 |
    | complexity | PASS | 单函数 |
    | cost | PASS | 无 LLM / DB 调用 |
    """
)

# Stub 路径下的最小 impl_plan，与 SPEC_TEMPLATE 描述的 hello 端点一致
IMPL_PLAN_STUB_MD = dedent(
    """\
    # Implementation Plan

    本文档是下游 Agent 的唯一实现蓝图，所有技术选型/目录布局/命名规范以本文为准。

    ## 技术栈
    - 语言：Python 3.11
    - 框架：stdlib（walking skeleton，不引入 web 框架）

    ## 目录布局
    ```
    src/
      __init__.py
      hello.py
    ```

    ## 关键模块
    - `src/hello.py`：hello 端点处理函数。
      - 关键 API：`def hello(name: str) -> dict[str, str]`

    ## 命名规范
    - 文件名全小写 + 下划线；**不**在文件名里嵌入 task_id。
    - 函数名与类型提示遵循 PEP 8。

    ## 错误码 → HTTP 映射
    - `E_VALIDATION_ERROR` → 422

    ## 依赖清单
    - 无（仅 stdlib）
    """
)


class Architect(BaseAgent):
    name = "Architect"

    # ── Stub 路径 ─────────────────────────────────
    def _act(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        spec_text = SPEC_TEMPLATE.format(task_id=ctx.task_id)
        arts = [
            self.write(ctx, "spec.md", spec_text),
            self.write(ctx, "interfaces.yaml", INTERFACES_YAML),
            self.write(ctx, "feasibility.md", FEASIBILITY_MD),
            self.write(ctx, "impl_plan.md", IMPL_PLAN_STUB_MD),
        ]
        return AgentResult(
            status=AgentStatus.OK,
            verdict=Verdict.PASS,
            artifacts=arts,
            reason_chain=[
                "Architect(stub): 已基于 taskcard 产出 spec.md / interfaces.yaml / feasibility.md / impl_plan.md",
                "Architect(stub): feasibility 四维全 PASS",
            ],
            next_hint="Generator 按 interfaces 生成代码",
        )
    # ── LLM 路径 ────────────────────────────────────────────────
    def _act_llm(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        taskcard = self._load_taskcard(ctx)
        if taskcard is None:
            # taskcard 缺失，走 Stub 兜底（不调 LLM 省 token）
            return self._act(msg, ctx)

        # 检查是否有用户反馈需要纳入（人工磋商机制）
        spec_feedback = msg.payload.get("spec_feedback") or ""
        previous_spec = ""
        if spec_feedback:
            # 读取上一版本的 spec 内容，供 LLM 参考修订
            latest_rev = storage_repo.get_latest_spec_revision(ctx.task_id)
            if latest_rev:
                previous_spec = latest_rev.spec_content

        user_prompt = render(
            "architect",
            task_id=ctx.task_id,
            title=taskcard.get("title") or ctx.task_id,
            requirement_digest=taskcard.get("requirement_digest") or "",
            acceptance_criteria=taskcard.get("acceptance_criteria") or [],
            write_scope=taskcard.get("write_scope") or [],
            planner_reasoning=taskcard.get("planner_reasoning") or "",
            # 方案 A：Planner 提供的扩展上下文（旧任务卡里这些字段可能不存在，
            # taskcard.get(...) or [] 已做向后兼容）
            non_functional_requirements=taskcard.get("non_functional_requirements") or [],
            assumptions=taskcard.get("assumptions") or [],
            open_questions=taskcard.get("open_questions") or [],
            context_hints=taskcard.get("context_hints") or {},
            error_registry=_load_error_registry(),
            spec_feedback=spec_feedback,
            previous_spec=previous_spec,
        )

        tier = (self.contract.get("model_tier") or "large").strip() or "large"
        llm_out, cost = call_llm(
            agent=self.name,
            task_id=ctx.task_id,
            gate=ctx.gate,
            tier=tier,
            system=_SYSTEM_PROMPT,
            user=user_prompt,
            response_schema=ArchitectOutput,
        )

        spec_text = self._render_spec_md(ctx.task_id, llm_out)
        interfaces_text = self._render_interfaces_yaml(llm_out)
        feasibility_text = self._render_feasibility_md(llm_out)
        impl_plan_text = self._render_impl_plan_md(ctx.task_id, llm_out.impl_plan)

        arts = [
            self.write(ctx, "spec.md", spec_text),
            self.write(ctx, "interfaces.yaml", interfaces_text),
            self.write(ctx, "feasibility.md", feasibility_text),
            self.write(ctx, "impl_plan.md", impl_plan_text),
        ]

        # 创建 spec 版本记录（用于历史版本管理和人工审阅）
        storage_repo.create_spec_revision(
            task_id=ctx.task_id,
            spec_content=spec_text,
            interfaces_content=interfaces_text,
            feasibility_content=feasibility_text,
            impl_plan_content=impl_plan_text,
        )

        verdict = self._verdict_from_feasibility(llm_out)
        reason_chain = [
            f"Architect(llm): 使用 tier={tier} 调用 DeepSeek，"
            f"tokens_in={cost.tokens_in}, tokens_out={cost.tokens_out}, "
            f"cache_hit={cost.cache_hit}, usd={cost.usd:.6f}",
            f"Architect(llm): 产出 {len(llm_out.frs)} 个 FR，"
            f"feasibility={verdict}（perf={llm_out.feasibility.performance}/"
            f"sec={llm_out.feasibility.security}/"
            f"cx={llm_out.feasibility.complexity}/"
            f"cost={llm_out.feasibility.cost}）",
            "Architect(llm): spec.md / interfaces.yaml / feasibility.md 已落盘",
            "Architect(llm): 规格文档已提交人工审阅，等待用户确认",
        ]
        return AgentResult(
            status=AgentStatus.NEEDS_REVIEW,
            verdict=verdict,
            artifacts=arts,
            reason_chain=reason_chain,
            next_hint="等待用户通过 /api/tasks/{task_id}/spec/approve 确认规格文档",
        )

    # ── 内部：taskcard 解析 ────────────────────────────────────
    @staticmethod
    def _load_taskcard(ctx: AgentContext) -> dict[str, Any] | None:
        """读取上游 Planner 产物 taskcard.json；缺失/损坏都返回 None。"""
        path = ctx.task_dir / "taskcard.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None

    # ── 内部：Markdown / YAML 渲染 ────────────────────────────
    @staticmethod
    def _render_spec_md(task_id: str, out: ArchitectOutput) -> str:
        """把 LLM 结构化结果渲染为 spec.md。

        - §1 概述：来自 ``overview``
        - §4 功能需求：每个 FR 一个小节，内含合法的 ``contract:`` YAML 块
        - §6 可行性：四维摘要 + 备注
        """
        lines: list[str] = []
        lines.append(f"# Spec —— {task_id}")
        lines.append("")
        lines.append("## §1 概述")
        lines.append("")
        lines.append(out.overview.strip())
        lines.append("")
        lines.append("## §4 功能需求")
        lines.append("")
        for fr in out.frs:
            lines.append(f"### {fr.fr_id} —— {fr.summary}")
            lines.append("")
            lines.append("```yaml")
            contract_dict: dict[str, Any] = {
                "contract": {
                    "fr_id": fr.fr_id,
                    "endpoint": fr.endpoint,
                    "summary": fr.summary,
                    "input": dict(fr.input) if fr.input else {},
                    "output": dict(fr.output) if fr.output else {},
                    "errors": list(fr.errors),
                }
            }
            contract_block = contract_dict["contract"]
            if fr.preconditions:
                contract_block["preconditions"] = list(fr.preconditions)
            if fr.postconditions:
                contract_block["postconditions"] = list(fr.postconditions)
            if fr.idempotency_key:
                contract_block["idempotency_key"] = fr.idempotency_key
            if fr.rate_limit:
                contract_block["rate_limit"] = fr.rate_limit
            lines.append(
                yaml.safe_dump(
                    contract_dict,
                    sort_keys=False,
                    allow_unicode=True,
                    default_flow_style=False,
                ).rstrip()
            )
            lines.append("```")
            lines.append("")
        lines.append("## §6 可行性")
        lines.append("")
        f = out.feasibility
        lines.append(f"- performance: {f.performance}" + (f" —— {f.performance_note}" if f.performance_note else ""))
        lines.append(f"- security: {f.security}" + (f" —— {f.security_note}" if f.security_note else ""))
        lines.append(f"- complexity: {f.complexity}" + (f" —— {f.complexity_note}" if f.complexity_note else ""))
        lines.append(f"- cost: {f.cost}" + (f" —— {f.cost_note}" if f.cost_note else ""))
        lines.append("")
        if out.design_notes:
            lines.append("## §附 设计备注")
            lines.append("")
            lines.append(out.design_notes.strip())
            lines.append("")
        return "\n".join(lines)

    @staticmethod
    def _render_interfaces_yaml(out: ArchitectOutput) -> str:
        """把 FR 列表压成简单的 endpoints YAML，供 Generator 消费。

        保持字段与 Stub 版一致：fr_id / method / path / request / response。
        """
        endpoints: list[dict[str, Any]] = []
        for fr in out.frs:
            # endpoint 形如 "POST /api/v1/hello"，由 pydantic 正则保证合法
            method, path = fr.endpoint.split(" ", 1)
            endpoints.append(
                {
                    "fr_id": fr.fr_id,
                    "method": method,
                    "path": path,
                    "request": {k: _field_primitive(v) for k, v in fr.input.items()},
                    "response": {k: _field_primitive(v) for k, v in fr.output.items()},
                }
            )
        doc = {"version": 1, "endpoints": endpoints}
        return yaml.safe_dump(
            doc,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        )

    @staticmethod
    def _render_feasibility_md(out: ArchitectOutput) -> str:
        f = out.feasibility
        rows = [
            ("performance", f.performance, f.performance_note),
            ("security", f.security, f.security_note),
            ("complexity", f.complexity, f.complexity_note),
            ("cost", f.cost, f.cost_note),
        ]
        lines: list[str] = [
            "# Feasibility Report",
            "",
            "| 维度 | 结论 | 备注 |",
            "|---|---|---|",
        ]
        for dim, verdict, note in rows:
            lines.append(f"| {dim} | {verdict} | {note or '-'} |")
        lines.append("")
        return "\n".join(lines)

    @staticmethod
    def _render_impl_plan_md(task_id: str, plan: ArchitectImplPlan) -> str:
        """将 impl_plan 渲染为 impl_plan.md。

        下游 Agent 会以原文形式读取本文件，请保证可读性与结构一致。
        """
        lines: list[str] = []
        lines.append(f"# Implementation Plan —— {task_id}")
        lines.append("")
        lines.append("本文档是下游 Agent（Generator / CodeReviewer / SecurityReviewer / QA / Debugger）")
        lines.append("的实现蓝图与唯一可信源。所有技术选型、目录布局、命名规范、错误码映射")
        lines.append("均以本文为准，禁止各自臆测。")
        lines.append("")

        lines.append("## 技术栈")
        lang_line = f"- 语言：{plan.language}"
        if plan.language_version:
            lang_line += f" {plan.language_version}"
        lines.append(lang_line)
        fw_line = f"- 框架：{plan.framework}"
        if plan.framework_version:
            fw_line += f" {plan.framework_version}"
        lines.append(fw_line)
        lines.append("")

        lines.append("## 目录布局")
        lines.append("```")
        lines.append(plan.directory_layout.rstrip())
        lines.append("```")
        lines.append("")

        lines.append("## 关键模块")
        for m in plan.modules:
            lines.append(f"### `{m.path}`")
            lines.append(f"- 职责：{m.role}")
            if m.key_apis:
                lines.append("- 关键 API：")
                for api in m.key_apis:
                    lines.append(f"  - `{api}`")
            lines.append("")

        lines.append("## 命名规范")
        lines.append(plan.naming_convention.strip())
        lines.append("")

        if plan.error_mapping:
            lines.append("## 错误码 → HTTP 映射")
            lines.append("")
            lines.append("| code | http | 实现提示 |")
            lines.append("|---|---|---|")
            for em in plan.error_mapping:
                code = (em.get("code") or "").strip() or "-"
                http = (em.get("http") or "").strip() or "-"
                impl = (em.get("impl") or "").strip() or "-"
                lines.append(f"| {code} | {http} | {impl} |")
            lines.append("")

        if plan.dependencies:
            lines.append("## 依赖清单")
            for dep in plan.dependencies:
                lines.append(f"- {dep}")
            lines.append("")

        if plan.notes.strip():
            lines.append("## 备注")
            lines.append(plan.notes.strip())
            lines.append("")

        return "\n".join(lines)

    @staticmethod
    def _verdict_from_feasibility(out: ArchitectOutput) -> Verdict:
        """把四维结论聚合为 Agent 的 PASS / FAIL。

        - 任一 FAIL → FAIL（阻断下游）
        - 全 PASS → PASS
        - 有 WARN 但无 FAIL → PASS（Phase 2a 放宽，用 note 告警即可；后续可收紧）
        """
        f = out.feasibility
        dims = (f.performance, f.security, f.complexity, f.cost)
        if "FAIL" in dims:
            return Verdict.FAIL
        return Verdict.PASS


def _field_primitive(spec: str) -> str:
    """从紧凑字段规格里抽类型名。'string/required/max=64' → 'string'。"""
    if not spec:
        return "string"
    head = spec.split("/", 1)[0].strip()
    return head or "string"
