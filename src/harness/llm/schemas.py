"""各 Agent 的 LLM 输出 pydantic schema。

DeepSeek 不支持传入 JSON Schema 强约束，我们在 prompt 里贴示例，
同时用 pydantic 在本地做硬校验。首次解析失败会带报错重问一次。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CachedResponse(BaseModel):
    """PromptCache 读写的统一载体（schema-agnostic）。"""

    model: str
    response_json: str            # 原始 JSON 字符串
    tokens_in: int = 0
    tokens_out: int = 0

    model_config = ConfigDict(extra="forbid")


class PlannerOutput(BaseModel):
    """Planner 的 LLM 输出结构。Phase 1 会真正消费。

    当需求存在歧义或缺失关键信息时，LLM 应填写 questions 字段并将
    title/write_scope/acceptance_criteria 留为最小占位值；
    Planner Agent 检测到 questions 非空时会暂停流水线等待用户澄清。
    """

    title: str = Field(..., min_length=1, max_length=120)
    write_scope: list[str] = Field(..., min_length=1)
    acceptance_criteria: list[str] = Field(..., min_length=2)
    reasoning: str = Field(default="", description="LLM 给出的简短推理（调试用）")
    questions: list[str] = Field(
        default_factory=list,
        description=(
            "需求存在歧义或缺失关键信息时，向用户提出的澄清问题列表（中文）。"
            "每条问题应具体、可回答。无歧义时留空列表。"
        ),
    )

    model_config = ConfigDict(extra="forbid")


# ── Architect 输出（Phase 2a） ──────────────────────────────
# 设计要点：
# - LLM 只出结构化 FR 列表 + 四维可行性裁决，Markdown/YAML 渲染由代码完成
# - endpoint 用正则硬校验，与 schemas/spec-contract.schema.json 对齐
# - errors 是 LLM 给出的错误码名单；跨文件登记校验仍由下游 validate_spec 完成
# - 四维可行性用枚举 ("PASS" / "WARN" / "FAIL")，避免 LLM 胡写
_ENDPOINT_PATTERN = r"^(GET|POST|PUT|PATCH|DELETE) /api/v[0-9]+/[A-Za-z0-9/_\-{}]+$"
_FR_ID_PATTERN = r"^FR-[0-9]{2}(-[0-9]{2})?(-[a-z0-9_]+)?$"
_ERROR_CODE_PATTERN = r"^E_[A-Z][A-Z0-9_]+$"


class ArchitectFR(BaseModel):
    """单个 FR（endpointContract 形态）。

    Phase 2a 只支持 endpointContract；algorithm/transition 两形态留到后续。
    """

    fr_id: str = Field(..., pattern=_FR_ID_PATTERN)
    endpoint: str = Field(..., pattern=_ENDPOINT_PATTERN)
    summary: str = Field(..., min_length=1, max_length=200)
    input: dict[str, str] = Field(
        default_factory=dict,
        description="字段名 → 紧凑字段规格，如 'string/required/max=64'",
    )
    output: dict[str, str] = Field(
        default_factory=dict,
        description="同 input，至少 1 条",
    )
    preconditions: list[str] = Field(default_factory=list)
    postconditions: list[str] = Field(default_factory=list)
    errors: list[str] = Field(..., min_length=1)
    idempotency_key: str = Field(default="")
    rate_limit: str = Field(default="")

    model_config = ConfigDict(extra="forbid")


class ArchitectFeasibility(BaseModel):
    """可行性四维裁决。每个维度只允许 PASS / WARN / FAIL。"""

    performance: str = Field(..., pattern=r"^(PASS|WARN|FAIL)$")
    security: str = Field(..., pattern=r"^(PASS|WARN|FAIL)$")
    complexity: str = Field(..., pattern=r"^(PASS|WARN|FAIL)$")
    cost: str = Field(..., pattern=r"^(PASS|WARN|FAIL)$")
    performance_note: str = Field(default="")
    security_note: str = Field(default="")
    complexity_note: str = Field(default="")
    cost_note: str = Field(default="")

    model_config = ConfigDict(extra="forbid")


class ArchitectOutput(BaseModel):
    """Architect 的 LLM 输出结构。"""

    overview: str = Field(..., min_length=1, max_length=600)
    frs: list[ArchitectFR] = Field(..., min_length=1)
    feasibility: ArchitectFeasibility
    design_notes: str = Field(default="")

    model_config = ConfigDict(extra="forbid")

# ── Generator 输出（Phase 2b） ──────────────────────────────
# 设计要点：
# - 支持多文件产出，每个文件给相对路径 + 完整内容
# - 路径白名单由 Agent 端做硬校验（必须落在 write_scope 内），LLM 只给"意图"
# - CHANGES 独立字段，避免 LLM 把 CHANGES 和源码揉进同一个文件列表
# - 每个 file.kind ∈ {source, other}，source 用于 Python 源码（以后可扩展到 docs）
_REL_PATH_PATTERN = r"^[A-Za-z0-9_./\-]+$"

class GeneratorFile(BaseModel):
    """Generator 产出的单个文件。"""

    path: str = Field(..., pattern=_REL_PATH_PATTERN, max_length=200)
    kind: str = Field(default="source", pattern=r"^(source|other)$")
    content: str = Field(..., min_length=1)

    model_config = ConfigDict(extra="forbid")

class GeneratorOutput(BaseModel):
    """Generator 的 LLM 输出结构（G3_Gen 阶段）。"""

    files: list[GeneratorFile] = Field(..., min_length=1)
    changes: str = Field(..., min_length=1, description="CHANGES.md 的正文（不含标题）")
    reasoning: str = Field(default="", description="LLM 的简短实现思路（调试用）")

    model_config = ConfigDict(extra="forbid")


# ── CodeReviewer 输出（Phase 2d） ──────────────────────────
# 设计要点：
# - verdict 只允许 PASS / FAIL（与 engine 的 APPROVAL_AGENTS 约束对齐；WARN 归为 PASS）
# - findings 每条必须自带 severity，便于统计与后续告警
# - 每条 finding 可选绑定源码路径（file）与摘要（snippet），方便排查但非强制
# - 整体 summary 供人工快速阅读；LLM 不允许编造通过率/复杂度分数等量化指标
_SEVERITY_CODE_REVIEW = r"^(info|low|medium|high)$"


class CodeReviewFinding(BaseModel):
    """代码评审的一条发现。"""

    severity: str = Field(..., pattern=_SEVERITY_CODE_REVIEW)
    category: str = Field(..., min_length=1, max_length=40)
    message: str = Field(..., min_length=1, max_length=400)
    file: str = Field(default="", max_length=200)
    snippet: str = Field(default="", max_length=400)

    model_config = ConfigDict(extra="forbid")


class CodeReviewOutput(BaseModel):
    """CodeReviewer 的 LLM 输出结构（G5_Review）。"""

    verdict: str = Field(..., pattern=r"^(PASS|FAIL)$")
    summary: str = Field(..., min_length=1, max_length=600)
    findings: list[CodeReviewFinding] = Field(default_factory=list)
    contract_alignment: str = Field(
        ...,
        pattern=r"^(PASS|FAIL)$",
        description="代码与 spec 的 contract 块是否自洽（FR/字段/错误码/endpoint）",
    )
    readability: str = Field(
        ..., pattern=r"^(PASS|WARN|FAIL)$", description="可读性与命名质量"
    )
    testability: str = Field(
        ..., pattern=r"^(PASS|WARN|FAIL)$", description="纯函数性 / 依赖可替换度 / 可测性"
    )

    model_config = ConfigDict(extra="forbid")


# ── SecurityReviewer 输出（Phase 2d） ──────────────────────
# 设计要点：
# - severity ∈ {info, P2, P1, P0}；P0 命中必须 FAIL（agent 端做二次兜底）
# - findings 为空 + P0=0 才允许 PASS
# - category 使用一组固定语义枚举，帮 LLM 聚焦
_SEVERITY_SECURITY = r"^(info|P2|P1|P0)$"
_SECURITY_CATEGORY = (
    r"^(secret|injection|auth|network|deps|privacy|logic|crypto|other)$"
)


class SecurityFinding(BaseModel):
    """安全评审的一条发现。"""

    severity: str = Field(..., pattern=_SEVERITY_SECURITY)
    category: str = Field(..., pattern=_SECURITY_CATEGORY)
    message: str = Field(..., min_length=1, max_length=400)
    file: str = Field(default="", max_length=200)
    snippet: str = Field(default="", max_length=400)
    recommendation: str = Field(default="", max_length=300)

    model_config = ConfigDict(extra="forbid")


class SecurityReviewOutput(BaseModel):
    """SecurityReviewer 的 LLM 输出结构（G6_Security）。"""

    verdict: str = Field(..., pattern=r"^(PASS|FAIL)$")
    summary: str = Field(..., min_length=1, max_length=600)
    findings: list[SecurityFinding] = Field(default_factory=list)
    checks: dict[str, str] = Field(
        default_factory=dict,
        description="维度→结论；例如 {'hardcoded_secret':'PASS'}；key 可扩展",
    )

    model_config = ConfigDict(extra="forbid")


# ── QA 输出（Phase 2e-1） ─────────────────────────────────
# 设计要点：
# - A 方案：LLM 只负责"写"测试代码，不真跑 pytest；coverage 是 LLM 自评估
# - test_cases 中每条带独立文件名 + 完整 pytest 代码；以后升级 B 方案时直接 subprocess 跑
# - 测试代码必须能 import 被测模块（Agent 端会把文件名 <task_id>_hello.py → module <task_id>_hello）
# - coverage_estimate ∈ [0, 1]；< 0.6 的必须 FAIL（由 agent 端兜底）
_TEST_PATH_PATTERN = r"^[A-Za-z0-9_./\-]+\.py$"


class QATestCase(BaseModel):
    """单个 pytest 测试文件。"""

    path: str = Field(..., pattern=_TEST_PATH_PATTERN, max_length=200)
    description: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1)
    covers_fr: str = Field(
        default="",
        description="该测试覆盖的 FR id（如 FR-01-hello）；可留空",
    )

    model_config = ConfigDict(extra="forbid")


class QAOutput(BaseModel):
    """QA 的 LLM 输出结构（G7_Test）。"""

    verdict: str = Field(..., pattern=r"^(PASS|FAIL)$")
    summary: str = Field(..., min_length=1, max_length=600)
    test_cases: list[QATestCase] = Field(..., min_length=1)
    coverage_estimate: float = Field(..., ge=0.0, le=1.0)
    coverage_threshold: float = Field(default=0.8, ge=0.0, le=1.0)
    missing_coverage: list[str] = Field(
        default_factory=list,
        description="已知未覆盖的 FR/分支说明（可留空）",
    )

    model_config = ConfigDict(extra="forbid")


# ── Observer 输出（Phase 2f） ──────────────────────────────
# 设计要点：
# - Observer 是"交付报告写手"，**不做判断**：verdict / cost / gate 矩阵由 Agent 端
#   从 DB 硬数据汇总后注入 prompt，LLM 只负责写叙事部分
# - 叙事模块控制在 5 个：headline / highlights / risks / next_steps / health
# - health: GREEN / YELLOW / RED（LLM 基于硬数据给出的主观判定；仅供参考）
# - 所有 list 字段用 default_factory=list，避免 LLM 遗漏字段时解析失败


class ObserverOutput(BaseModel):
    """Observer 的 LLM 输出结构（G8_Deliver）。

    不含 verdict 字段（合约里 Observer 不做批准类裁决）。
    """

    headline: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="一句话总结本次任务的交付状态（中文）",
    )
    highlights: list[str] = Field(
        default_factory=list,
        description="关键亮点 / 本次交付的主要能力（3~5 条）",
    )
    risks: list[str] = Field(
        default_factory=list,
        description="已知风险 / 遗留问题 / 调试/安全评审提到的 finding 摘要",
    )
    next_steps: list[str] = Field(
        default_factory=list,
        description="给下游接手人的建议下一步（2~4 条）",
    )
    health: str = Field(
        default="GREEN",
        pattern=r"^(GREEN|YELLOW|RED)$",
        description="整体健康度：GREEN 可直接交付 / YELLOW 可交付但需关注 / RED 建议回归",
    )

    model_config = ConfigDict(extra="forbid")

# ── Debugger 输出（Phase 2g：自愈回路决策者） ──────────────
# 设计要点：
# - Debugger 不自己改代码，只输出"应当回退到哪个 Gate + 下次重跑需要什么反馈"
# - rewind_to 必须在 workflow.rewind_edges 白名单内（由 Orchestrator 二次硬校验）
# - feedback_for_next_run 会被注入到下次被调 Agent（通常是 Generator）的 prompt
# - confidence: LLM 自己对该判断的信心（供审计 / 未来做自动化决策）

class DebuggerOutput(BaseModel):
    """Debugger 的 LLM 输出结构（旁路触发，不占独立 Gate）。"""

    rewind_to: str = Field(
        ...,
        pattern=r"^G[0-8]_[A-Za-z][A-Za-z0-9]*$",
        description="建议回退到的 Gate id，必须命中 workflow.rewind_edges 白名单",
    )
    root_cause: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="一段话说明本次失败的根因（中文）",
    )
    feedback_for_next_run: str = Field(
        ...,
        min_length=1,
        max_length=1200,
        description="给下一次被重跑 Agent 的结构化反馈：具体要修正什么（中文，会注入对方 prompt）",
    )
    confidence: float = Field(
        default=0.7,
        ge=0.0,
        le=1.0,
        description="Debugger 对本次判断的信心（0~1）",
    )
    report_markdown: str = Field(
        ...,
        min_length=1,
        description="完整的 debug_report.md 正文（Markdown，将直接落盘）",
    )

    model_config = ConfigDict(extra="forbid")

def schema_example(model_cls: type[BaseModel]) -> dict[str, Any]:
    """根据 pydantic 模型字段给出一个"形状示例"，用于在 prompt 里提示 LLM。

    DeepSeek 看到明确的 JSON 例子比看到 JSON Schema 表现好。
    """
    example: dict[str, Any] = {}
    for name, field in model_cls.model_fields.items():
        ann = field.annotation
        if ann is str:
            example[name] = "..."
        elif ann is int:
            example[name] = 0
        elif ann is float:
            example[name] = 0.0
        elif ann is bool:
            example[name] = False
        elif ann is list or getattr(ann, "__origin__", None) is list:
            example[name] = ["..."]
        else:
            example[name] = None
    return example


__all__ = [
    "CachedResponse",
    "PlannerOutput",
    "ArchitectFR",
    "ArchitectFeasibility",
    "ArchitectOutput",
    "GeneratorFile",
    "GeneratorOutput",
    "CodeReviewFinding",
    "CodeReviewOutput",
    "SecurityFinding",
    "SecurityReviewOutput",
    "QATestCase",
    "QAOutput",
    "ObserverOutput",
    "DebuggerOutput",
    "schema_example",
]
