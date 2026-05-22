"""各 Agent 的 LLM 输出 pydantic schema。

DeepSeek 不支持传入 JSON Schema 强约束，我们在 prompt 里贴示例，
同时用 pydantic 在本地做硬校验。首次解析失败会带报错重问一次。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError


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

    方案 A：扩展 4 个可选字段，把 Planner 替用户做的隐式决策、非功能要求、
    待 Architect 注意的待定项、领域提示显式落到任务卡，避免 Architect 凭空脑补。
    所有新字段默认空 list/dict，旧任务卡完全向后兼容。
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
            "**重要**：用户授权 Planner 自决（如『你来定』『其余功能你适当补充』）"
            "时**不要**写到 questions，而要把你的决定写到 assumptions。"
        ),
    )
    # ── 方案 A 新增字段 ────────────────────────────────────
    non_functional_requirements: list[str] = Field(
        default_factory=list,
        description=(
            "非功能性需求清单（性能/并发/数据规模/鉴权方式/部署形态/可观测性等）。"
            "用户没明说但显然需要的，也应推断写出，每条一句话。"
            "示例：『单用户，QPS<10』『后台需要 Basic Auth 鉴权』『SQLite 单文件，<100MB』。"
        ),
    )
    assumptions: list[str] = Field(
        default_factory=list,
        description=(
            "Planner 替用户做的隐式决策列表。用户在审阅 spec 时可以纠正这些假设。"
            "覆盖场景：用户授权自决时（『你来定』）写在这里，而不是 questions；"
            "需求模糊但 Planner 选了一个合理默认时也写在这里。"
            "每条形如：『前端使用 Vite + Vue Router，pinia 用于状态管理』。"
        ),
    )
    open_questions: list[str] = Field(
        default_factory=list,
        description=(
            "不阻断流水线但 Architect 应注意的待定项（与 questions 区别：questions 会停下问用户）。"
            "适合写『虽然不影响这版实现但下一版要决策』的事项。"
        ),
    )
    context_hints: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "自由格式的领域/上下文提示，帮 Architect 理解需求语境。"
            "示例 key：『domain』(博客/订单/CRM)、『user_role_count』(单用户/多用户)、"
            "『deployment_target』(本地/容器/k8s)、『data_scale』(<1k/1k-100k/>100k)。"
            "value 是简短中文描述。"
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
# fr_id slug 段同时允许 snake_case 与 kebab-case：LLM 在 REST 类需求里默认会
# 给 kebab-case（create-article），早期只允许下划线导致 schema retry 反复失败。
# 约束：slug 首字符必须是字母/数字（不能 `-`/`_` 起头），后续允许 a-z0-9_-。
_FR_ID_PATTERN = r"^FR-[0-9]{2}(-[0-9]{2})?(-[a-z0-9][a-z0-9_-]*)?$"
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


# ── 实现蓝图（impl_plan）──────────────────────────────────
# 设计要点（C2 改造）：
# - Architect 不再只给"接口契约"，而是把"怎么实现"也钉死，作为下游 Agent
#   共同遵循的 Single Source of Truth，避免每个 Agent 凭经验各自臆测。
# - 字段都是字符串/列表，便于 Markdown 渲染 + 下游 LLM 直读 prompt。
class ArchitectModuleSpec(BaseModel):
    """实现蓝图中的单个模块描述。"""

    path: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="相对工作区根的文件路径，如 'src/main.py' 或 'src/api/hello.py'",
    )
    role: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="一句话描述本模块职责，如 '应用入口与路由注册' / 'hello 端点处理函数'",
    )
    key_apis: list[str] = Field(
        default_factory=list,
        description="本模块对外暴露的关键函数/类签名（≤5 条），可空",
    )

    model_config = ConfigDict(extra="forbid")


class ArchitectImplPlan(BaseModel):
    """实现蓝图：技术栈 / 目录布局 / 命名规范 / 错误码映射 / 依赖清单。

    所有下游 Agent（Generator / CodeReviewer / SecurityReviewer / QA / Debugger）
    都会读取本文件，作为统一的实现规范。
    """

    language: str = Field(
        ..., min_length=1, max_length=40,
        description="主语言，如 'Python' / 'TypeScript'",
    )
    language_version: str = Field(
        default="", max_length=40,
        description="语言版本，如 '3.11' / '5.4'",
    )
    framework: str = Field(
        ..., min_length=1, max_length=80,
        description="主框架，如 'FastAPI' / 'Express' / 'Vue 3'。无框架时填 'stdlib'",
    )
    framework_version: str = Field(
        default="", max_length=40,
        description="框架版本，如 '0.115'",
    )
    directory_layout: str = Field(
        ..., min_length=1, max_length=2000,
        description=(
            "目录树（多行字符串），用 ASCII 缩进表示，如：\n"
            "src/\n  __init__.py\n  main.py\n  api/\n    hello.py"
        ),
    )
    modules: list[ArchitectModuleSpec] = Field(
        ..., min_length=1, max_length=20,
        description="关键模块清单，至少 1 个，至多 20 个",
    )
    naming_convention: str = Field(
        ..., min_length=1, max_length=600,
        description=(
            "命名规范：包/模块/函数/类/常量分别用什么风格；文件名是否含 task_id；"
            "测试文件命名等。多行字符串。"
        ),
    )
    error_mapping: list[dict[str, str]] = Field(
        default_factory=list,
        description=(
            "错误码 → HTTP status 的映射，如 [{code: 'E_VALIDATION_ERROR', "
            "http: '422', impl: 'raise HTTPException(status_code=422, ...)'}]"
        ),
    )
    dependencies: list[str] = Field(
        default_factory=list,
        description="第三方依赖清单（带版本号约束），如 'fastapi>=0.115,<1.0'",
    )
    notes: str = Field(
        default="", max_length=1000,
        description="任何额外的实现备注（如部署形态、运行命令等）",
    )

    model_config = ConfigDict(extra="forbid")


class ArchitectOutput(BaseModel):
    """Architect 的 LLM 输出结构。"""

    overview: str = Field(..., min_length=1, max_length=600)
    frs: list[ArchitectFR] = Field(..., min_length=1)
    feasibility: ArchitectFeasibility
    impl_plan: ArchitectImplPlan = Field(
        ...,
        description=(
            "实现蓝图：钉死技术栈/目录布局/命名规范/错误码映射/依赖清单，"
            "供下游 Generator/CodeReviewer/SecurityReviewer/QA 共同遵循，"
            "避免每个 Agent 各自臆测。"
        ),
    )
    design_notes: str = Field(default="")

    model_config = ConfigDict(extra="forbid")

# ── Generator 输出（Phase 2b / Phase 3 diff-mode） ──────────
# 设计要点：
# - 支持多文件产出，每个文件给相对路径 + 完整内容
# - 路径白名单由 Agent 端做硬校验（必须落在 write_scope 内），LLM 只给"意图"
# - CHANGES 独立字段，避免 LLM 把 CHANGES 和源码揉进同一个文件列表
# - 每个 file.kind ∈ {source, other}，source 用于 Python 源码（以后可扩展到 docs）
# - Phase 3：增加 op 字段标记本次对该文件的处置意图，配合"diff/patch"模式：
#     keep   = 不修改（等价于沿用上一轮，content 可空）
#     modify = 覆盖现有文件（必须给 content）
#     add    = 新增文件（必须给 content）
#     delete = 删除文件（content 可空）
#   首次生成（无 rewind）时 LLM 通常直接全部填 add；rewind 后 LLM 应当只对真正
#   需要改的文件写 modify/add/delete，其余保持 keep，让落盘做最小变更。
#   为兼容旧 prompt/旧测试，op 默认 "modify"。
# - response_to_debugger：仅在 rewind 场景下要求 LLM 用一段话说明"针对反馈做了哪些
#   具体修改"。无 debug_feedback 时可留空字符串。
_REL_PATH_PATTERN = r"^[A-Za-z0-9_./\-]+$"
_GENERATOR_OP_PATTERN = r"^(keep|modify|add|delete)$"

class GeneratorFile(BaseModel):
    """Generator 产出的单个文件。"""

    path: str = Field(..., pattern=_REL_PATH_PATTERN, max_length=200)
    kind: str = Field(default="source", pattern=r"^(source|other)$")
    op: str = Field(
        default="modify",
        pattern=_GENERATOR_OP_PATTERN,
        description=(
            "本次对该文件的处置意图：keep=不动 / modify=覆盖现有 / "
            "add=新增 / delete=删除。首次生成可全部填 add；rewind 时未改动的文件应填 keep。"
        ),
    )
    # op=keep / delete 时 content 可空；其它情况 Agent 端会硬校验非空。
    content: str = Field(default="")

    model_config = ConfigDict(extra="forbid")

class GeneratorOutput(BaseModel):
    """Generator 的 LLM 输出结构（G3_Gen 阶段）。"""

    files: list[GeneratorFile] = Field(..., min_length=1)
    changes: str = Field(..., min_length=1, description="CHANGES.md 的正文（不含标题）")
    reasoning: str = Field(default="", description="LLM 的简短实现思路（调试用）")
    response_to_debugger: str = Field(
        default="",
        max_length=800,
        description=(
            "rewind 场景下必填：用一段话说明针对 Debugger 反馈做了哪些具体修复，"
            "≤ 800 字，让用户看得见 Generator 是否真的『读懂了』反馈。无 debug_feedback 时留空。"
        ),
    )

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
        pattern=r"^G[0-8](_[0-9])?_[A-Za-z][A-Za-z0-9]*$",
        description="建议回退到的 Gate id，必须命中 workflow.rewind_edges 白名单",
    )
    failure_category: str = Field(
        default="UNKNOWN",
        pattern=r"^(PATH_MISMATCH|CONTRACT_VIOLATION|LLM_LOGIC_ERROR|DEPENDENCY_MISSING|CONFIG_ERROR|UNKNOWN)$",
        description=(
            "失败的根因分类，便于 Orchestrator 与下游 Agent 针对性处理：\n"
            "- PATH_MISMATCH: 文件路径/import 路径与 impl_plan 不一致\n"
            "- CONTRACT_VIOLATION: 代码与 spec 契约不匹配（FR、字段、错误码等）\n"
            "- LLM_LOGIC_ERROR: 实现逻辑错误（业务断言失败、边界处理错误）\n"
            "- DEPENDENCY_MISSING: 缺少声明依赖或未安装的库\n"
            "- CONFIG_ERROR: 环境配置/构建配置错误\n"
            "- UNKNOWN: 未能明确分类"
        ),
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


# ── 字段级正则 → 合规样例（用于 schema retry 反馈给 LLM） ─────────
# 关键观察：pydantic 报错只给 `pattern '...'`，LLM 不擅长字符级比对正则。
# 给一个具体合规样例 + 自然语言提示，能显著提升一次重试的成功率。
_PATTERN_TO_HINT: dict[str, dict[str, str]] = {
    _FR_ID_PATTERN: {
        "sample": "FR-01-create-article",
        "hint": (
            "fr_id 形如 'FR-XX-<slug>'：XX 必须是两位数字；slug 用小写字母/数字开头，"
            "可含小写字母/数字/下划线/连字符。"
            "合法示例：FR-01、FR-01-hello、FR-02-create-article、FR-03-list_orders；"
            "非法：FR-01-CreateArticle（大写）、FR-01--foo（分隔符开头）。"
        ),
    },
    _ENDPOINT_PATTERN: {
        "sample": "POST /api/v1/articles",
        "hint": (
            "endpoint 必须以 HTTP 方法开头 + 空格 + /api/vN/<path>。"
            "示例：'GET /api/v1/users'、'POST /api/v1/articles/{id}'。"
        ),
    },
    _ERROR_CODE_PATTERN: {
        "sample": "E_VALIDATION_ERROR",
        "hint": (
            "错误码以 'E_' 开头 + 大写字母/数字/下划线，例如 E_VALIDATION_ERROR、E_NOT_FOUND。"
        ),
    },
}


def extract_pattern_violations(exc: ValidationError) -> list[dict[str, Any]]:
    """从 pydantic ValidationError 中筛出 string_pattern_mismatch 类违例。

    返回结构：``[{"loc": "frs.0.fr_id", "pattern": "...", "input": "...",
                  "sample": "...", "hint": "..."}, ...]``

    ``sample`` / ``hint`` 来自 :data:`_PATTERN_TO_HINT`；未注册的 pattern 这两项为空，
    LLM 看到 pattern + input 仍能尝试自纠。
    """
    out: list[dict[str, Any]] = []
    for err in exc.errors():
        if err.get("type") != "string_pattern_mismatch":
            continue
        ctx = err.get("ctx") or {}
        pattern = ctx.get("pattern") or ""
        loc = ".".join(str(x) for x in err.get("loc", ()))
        info = _PATTERN_TO_HINT.get(pattern, {})
        out.append({
            "loc": loc,
            "pattern": pattern,
            "input": err.get("input"),
            "sample": info.get("sample", ""),
            "hint": info.get("hint", ""),
        })
    return out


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
    "extract_pattern_violations",
]
