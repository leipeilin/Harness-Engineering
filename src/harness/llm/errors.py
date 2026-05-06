"""LLM 子系统异常层。

- :class:`LLMError`：所有 LLM 相关错误的基类
- :class:`RateLimitError` / :class:`TimeoutError`：可重试的瞬态错误
- :class:`SchemaViolationError`：模型返回 JSON 不符 pydantic schema，最终失败
- :class:`BudgetExceededError`：任务预算被击穿（硬线；软线只告警不抛）
- :class:`LLMFallbackDisabled`：strict 模式下明确禁止 Stub 回退
"""
from __future__ import annotations


class LLMError(Exception):
    """LLM 子系统的顶层异常。"""

    code: str = "LLM_ERROR"


class RateLimitError(LLMError):
    code = "LLM_RATE_LIMIT"


class TimeoutError(LLMError):  # noqa: A001  —— 与内置 TimeoutError 同名，模块内通过 LLMTimeoutError 别名导出
    code = "LLM_TIMEOUT"


class SchemaViolationError(LLMError):
    code = "LLM_SCHEMA_INVALID"

    def __init__(self, message: str, *, raw: str | None = None, detail: str | None = None):
        super().__init__(message)
        self.raw = raw
        self.detail = detail


class BudgetExceededError(LLMError):
    code = "LLM_BUDGET_EXCEEDED"

    def __init__(self, message: str, *, used_usd: float, budget_usd: float):
        super().__init__(message)
        self.used_usd = used_usd
        self.budget_usd = budget_usd


class LLMFallbackDisabled(LLMError):
    code = "LLM_FALLBACK_DISABLED"


__all__ = [
    "LLMError",
    "RateLimitError",
    "TimeoutError",
    "SchemaViolationError",
    "BudgetExceededError",
    "LLMFallbackDisabled",
]
