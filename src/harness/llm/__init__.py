"""``harness.llm`` —— 真实 LLM 调用基础设施（Phase 0）。

设计目标：
- 所有 Agent 通过 :class:`LLMClient` 访问模型，不直接 `import litellm`
- 响应严格经 pydantic schema 校验；DeepSeek JSON 不稳定，内置 1 次带修正的重试
- 每次调用落 `llm_calls` 表；同步更新 `tasks.cost_used_usd`
- 70% 软警戒线 → `task_events(kind=budget_warning)` + stderr 黄色提示
- 缓存走 :class:`PromptCache` 协议；默认 SQLite，未来可替换 Redis / Semantic
- 失败回退策略由 env ``HARNESS_LLM_FALLBACK`` 控制（stub / strict）

Phase 0 只搭基础设施并留开关；不动任何 Agent 的 `_act()`。
"""
from __future__ import annotations

from harness.llm.cache import NullCache, PromptCache, SQLiteCache, build_cache
from harness.llm.client import LLMClient, call_llm, get_default_client
from harness.llm.config import LLMConfig, load_llm_config, resolve_model_for_tier
from harness.llm.cost import CostMeter, CostSnapshot
from harness.llm.errors import (
    BudgetExceededError,
    LLMError,
    LLMFallbackDisabled,
    RateLimitError,
    SchemaViolationError,
)
from harness.llm.errors import (
    TimeoutError as LLMTimeoutError,
)
from harness.llm.schemas import (
    ArchitectFeasibility,
    ArchitectFR,
    ArchitectImplPlan,
    ArchitectModuleSpec,
    ArchitectOutput,
    CachedResponse,
    CodeReviewFinding,
    CodeReviewOutput,
    DebuggerOutput,
    GeneratorFile,
    GeneratorOutput,
    ObserverOutput,
    PlannerOutput,
    QAOutput,
    QATestCase,
    SecurityFinding,
    SecurityReviewOutput,
)

__all__ = [
    "LLMClient",
    "LLMConfig",
    "call_llm",
    "get_default_client",
    "load_llm_config",
    "resolve_model_for_tier",
    "CostMeter",
    "CostSnapshot",
    "PromptCache",
    "SQLiteCache",
    "NullCache",
    "build_cache",
    "CachedResponse",
    "PlannerOutput",
    "ArchitectFR",
    "ArchitectFeasibility",
    "ArchitectImplPlan",
    "ArchitectModuleSpec",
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
    "LLMError",
    "RateLimitError",
    "LLMTimeoutError",
    "SchemaViolationError",
    "BudgetExceededError",
    "LLMFallbackDisabled",
]
