"""LLMClient —— 统一封装 litellm 调用：缓存 + 记账 + schema 校验 + 重试。

典型用法（Phase 1 Planner 会这样用）：

    from harness.llm import call_llm, PlannerOutput

    out, cost = call_llm(
        agent="Planner",
        task_id=ctx.task_id,
        gate=ctx.gate,
        tier="small",
        system=SYSTEM_PROMPT,
        user=user_prompt,
        response_schema=PlannerOutput,
    )

关键设计：
1. DeepSeek JSON 结构化输出不稳定 → pydantic 校验失败时会 **带错重问 1 次**
2. 瞬态错误（rate limit / timeout）用 tenacity 做指数退避，最多 3 次
3. 每次调用（包括 cache_hit 与失败）都记一行 ``llm_calls``
4. 预算 70% 软线在 CostMeter 里自动触发 stderr 黄色告警
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from harness.contracts.states import LLMCallStatus
from harness.llm.cache import NullCache, PromptCache, build_cache, make_cache_key
from harness.llm.config import LLMConfig, load_llm_config, resolve_model_for_tier
from harness.llm.cost import CostMeter, CostSnapshot, compute_usd
from harness.llm.errors import (
    LLMError,
    RateLimitError,
    SchemaViolationError,
)
from harness.llm.errors import TimeoutError as LLMTimeoutError
from harness.llm.schemas import (
    CachedResponse,
    extract_pattern_violations,
    schema_example,
)

logger = logging.getLogger("harness.llm.client")

T = TypeVar("T", bound=BaseModel)


# ──────────────────────────────────────────────────────────────
# litellm 适配：延迟 import，避免测试环境无依赖时炸
# ──────────────────────────────────────────────────────────────
def _litellm_completion(**kwargs: Any) -> Any:  # pragma: no cover —— 真 LLM 调用由集成测试覆盖
    import litellm  # 延迟 import

    return litellm.completion(**kwargs)


def _classify_litellm_error(exc: BaseException) -> LLMError:
    """把 litellm/provider 的异常归类为我们自己的异常类型。"""
    name = type(exc).__name__.lower()
    if "ratelimit" in name or "429" in str(exc):
        return RateLimitError(str(exc))
    if "timeout" in name:
        return LLMTimeoutError(str(exc))
    return LLMError(str(exc))


# ──────────────────────────────────────────────────────────────
# LLMClient
# ──────────────────────────────────────────────────────────────
class LLMClient:
    """一次创建，跨任务复用；线程安全（SQLite 层负责串行化）。"""

    def __init__(
        self,
        *,
        config: LLMConfig | None = None,
        cache: PromptCache | None = None,
        completion_fn=None,
    ):
        self.config = config or load_llm_config()
        if cache is not None:
            self.cache = cache
        elif self.config.cache_runtime_enabled:
            self.cache = build_cache(
                backend=self.config.cache_backend,
                ttl_sec=self.config.cache_ttl_sec,
            )
        else:
            self.cache = NullCache()
        # 允许测试注入假的 completion 函数
        self._completion_fn = completion_fn or _litellm_completion

    # ── 对外主入口 ────────────────────────────────────────
    def call(
        self,
        *,
        agent: str,
        task_id: str,
        gate: str | None,
        tier: str,
        system: str,
        user: str,
        response_schema: type[T],
        temperature: float | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
    ) -> tuple[T, CostSnapshot]:
        tier_cfg = self.config.tiers.get(tier)
        if tier_cfg is None:
            raise LLMError(f"UNKNOWN_TIER:{tier}")
        resolved_model = model or tier_cfg.primary or resolve_model_for_tier(tier, self.config)
        if not resolved_model:
            raise LLMError(f"NO_MODEL_FOR_TIER:{tier}")

        temp = temperature if temperature is not None else tier_cfg.temperature
        mtok = max_tokens if max_tokens is not None else tier_cfg.max_tokens

        schema_name = response_schema.__name__
        cache_key = make_cache_key(
            model=resolved_model,
            system=system,
            user=user,
            temperature=temp,
            schema_name=schema_name,
        )

        meter = CostMeter(task_id=task_id, cfg=self.config)
        call_id = str(uuid.uuid4())

        # 1) 缓存命中 -------------------------------------------------
        cached = self.cache.get(cache_key)
        if cached is not None:
            try:
                parsed = response_schema.model_validate_json(cached.response_json)
            except ValidationError:
                # 缓存内容已经和 schema 不匹配（代码升级）→ 丢弃缓存，继续走真实调用
                cached = None
            else:
                meter.record(
                    call_id=call_id,
                    agent=agent,
                    gate=gate,
                    model=resolved_model,
                    tokens_in=cached.tokens_in,
                    tokens_out=cached.tokens_out,
                    usd=0.0,
                    cache_hit=True,
            status=LLMCallStatus.CACHE_HIT,
                    prompt_hash=cache_key,
                    duration_ms=0,
                )
                return parsed, CostSnapshot(
                    tokens_in=cached.tokens_in,
                    tokens_out=cached.tokens_out,
                    usd=0.0,
                    cache_hit=True,
                )

        # 2) 真实调用（带 schema retry）-------------------------------
        start = time.time()
        try:
            (
                parsed,
                raw_json,
                tokens_in,
                tokens_out,
                tokens_in_cached,
            ) = self._completion_with_schema_retry(
                model=resolved_model,
                system=system,
                user=user,
                temperature=temp,
                max_tokens=mtok,
                response_schema=response_schema,
            )
        except SchemaViolationError as exc:
            duration_ms = int((time.time() - start) * 1000)
            meter.record(
                call_id=call_id,
                agent=agent,
                gate=gate,
                model=resolved_model,
                tokens_in=0,
                tokens_out=0,
                usd=0.0,
                cache_hit=False,
            status=LLMCallStatus.SCHEMA_INVALID,
                prompt_hash=cache_key,
                duration_ms=duration_ms,
                error=str(exc)[:500],
            )
            raise
        except LLMError as exc:
            duration_ms = int((time.time() - start) * 1000)
            meter.record(
                call_id=call_id,
                agent=agent,
                gate=gate,
                model=resolved_model,
                tokens_in=0,
                tokens_out=0,
                usd=0.0,
                cache_hit=False,
                status=getattr(exc, "code", "error").lower(),
                prompt_hash=cache_key,
                duration_ms=duration_ms,
                error=str(exc)[:500],
            )
            raise

        duration_ms = int((time.time() - start) * 1000)
        usd = compute_usd(
            tokens_in,
            tokens_out,
            price_in_per_mtok=tier_cfg.price_in_per_mtok,
            price_out_per_mtok=tier_cfg.price_out_per_mtok,
            tokens_in_cached=tokens_in_cached,
            price_in_cached_per_mtok=tier_cfg.price_in_cached_per_mtok,
        )

        # 3) 写入缓存（不含 error 分支）---------------------------------
        try:
            self.cache.put(
                cache_key,
                CachedResponse(
                    model=resolved_model,
                    response_json=raw_json,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                ),
            )
        except Exception as exc:  # pragma: no cover
            logger.warning("cache.put 失败: %s", exc)

        # 4) 记账（会自动触发 70% 告警）--------------------------------
        snapshot = meter.record(
            call_id=call_id,
            agent=agent,
            gate=gate,
            model=resolved_model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            usd=usd,
            cache_hit=False,
            status=LLMCallStatus.OK,
            prompt_hash=cache_key,
            duration_ms=duration_ms,
        )
        return parsed, snapshot

    # ── 内部：最多 1 次带反馈的 schema 重试 ───────────────
    def _completion_with_schema_retry(
        self,
        *,
        model: str,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        response_schema: type[T],
    ) -> tuple[T, str, int, int, int]:
        """返回 (parsed, raw_json, tokens_in, tokens_out, tokens_in_cached)。"""
        attempts = 0
        last_error_detail: str | None = None
        tokens_in_total = 0
        tokens_out_total = 0
        tokens_in_cached_total = 0
        current_user = user

        while attempts < 2:
            attempts += 1
            raw_json, tokens_in, tokens_out, tokens_in_cached = self._one_shot(
                model=model,
                system=system,
                user=current_user,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            tokens_in_total += tokens_in
            tokens_out_total += tokens_out
            tokens_in_cached_total += tokens_in_cached
            try:
                parsed = response_schema.model_validate_json(raw_json)
                return (
                    parsed,
                    raw_json,
                    tokens_in_total,
                    tokens_out_total,
                    tokens_in_cached_total,
                )
            except ValidationError as exc:
                last_error_detail = str(exc)
                if attempts >= 2:
                    raise SchemaViolationError(
                        f"LLM 输出无法通过 {response_schema.__name__} 校验（重试 1 次后仍失败）",
                        raw=raw_json,
                        detail=last_error_detail,
                    ) from exc
                # 构造 "带错重问" 的 user 消息：
                # 1. 字段级违例（pattern 不匹配）逐条说明 loc + 输入 + 合规样例 + hint
                # 2. 附 schema example 兜底
                example = schema_example(response_schema)
                violations = extract_pattern_violations(exc)
                if violations:
                    lines = ["[重试修正] 上一次输出有以下字段未通过 schema 校验，请按提示修复："]
                    for v in violations:
                        lines.append(
                            f"- 字段路径 `{v['loc']}`：当前值 `{v.get('input')!r}`，"
                            f"必须匹配正则 `{v['pattern']}`。"
                        )
                        if v.get("sample"):
                            lines.append(f"  · 合规样例：`{v['sample']}`")
                        if v.get("hint"):
                            lines.append(f"  · 说明：{v['hint']}")
                    lines.append(
                        "其它字段保持原意不变，**只**修复上述违规字段后重新输出完整 JSON"
                        "（不要包裹 ```json``` 代码块）。"
                    )
                    current_user = f"{user}\n\n" + "\n".join(lines)
                else:
                    # 非 pattern 类违例：退回原版"贴错误详情 + schema 形状例子"
                    current_user = (
                        f"{user}\n\n"
                        f"[重试修正] 上一次输出不满足 JSON schema。\n"
                        f"错误详情: {last_error_detail[:500]}\n"
                        f"请严格输出与下列示例同形状的 JSON，不要包裹 ```json``` 代码块：\n"
                        f"{json.dumps(example, ensure_ascii=False)}"
                    )
        # 不会到这
        raise SchemaViolationError("schema retry loop exited unexpectedly")

    # ── 真正的单次 litellm.completion 调用 ────────────────
    def _one_shot(
        self,
        *,
        model: str,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
    ) -> tuple[str, int, int, int]:
        """返回 (raw_json_text, tokens_in, tokens_out, tokens_in_cached)。

        对于 DeepSeek 思考模式：只取 ``message.content``，忽略 ``reasoning_content``
        （思维链不可回喂给模型）。

        ``tokens_in_cached`` 取自 DeepSeek usage 的 ``prompt_cache_hit_tokens``，
        用于以官方缓存命中价档计费；其它 provider 没返回则为 0，等价于全量按 miss 价。
        """
        endpoint = self.config.endpoint
        # tenacity 重试只覆盖瞬态错误
        from tenacity import (
            retry,
            retry_if_exception_type,
            stop_after_attempt,
            wait_exponential,
        )

        completion_kwargs: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},  # DeepSeek 仅支持此形式
        }
        # 注入 endpoint（DeepSeek 走 OpenAI 兼容：api_base + api_key + custom_llm_provider=openai）
        if endpoint.base_url:
            completion_kwargs["api_base"] = endpoint.base_url
        api_key = endpoint.resolve_api_key()
        if api_key:
            completion_kwargs["api_key"] = api_key
        if endpoint.custom_llm_provider:
            completion_kwargs["custom_llm_provider"] = endpoint.custom_llm_provider

        @retry(
            stop=stop_after_attempt(3),
            wait=wait_exponential(multiplier=1, min=1, max=8),
            retry=retry_if_exception_type((RateLimitError, LLMTimeoutError)),
            reraise=True,
        )
        def _do_call() -> Any:
            try:
                return self._completion_fn(**completion_kwargs)
            except Exception as exc:
                raise _classify_litellm_error(exc) from exc

        resp = _do_call()
        return self._extract_payload(resp)

    @staticmethod
    def _extract_payload(resp: Any) -> tuple[str, int, int, int]:
        """兼容 litellm ModelResponse / dict。返回 (content, tokens_in, tokens_out, tokens_in_cached)。"""
        # litellm 的 ModelResponse 既支持属性访问也支持 dict 访问
        try:
            choice = resp.choices[0]
            message = getattr(choice, "message", None) or choice["message"]
            content = getattr(message, "content", None) or message.get("content") or ""
        except Exception:  # pragma: no cover
            if isinstance(resp, dict):
                choice = resp["choices"][0]
                content = choice["message"]["content"]
            else:
                raise

        # tokens
        tokens_in = 0
        tokens_out = 0
        tokens_in_cached = 0
        usage = getattr(resp, "usage", None) or (resp.get("usage") if isinstance(resp, dict) else None)
        if usage is not None:
            tokens_in = int(
                getattr(usage, "prompt_tokens", None)
                or (usage.get("prompt_tokens") if isinstance(usage, dict) else 0)
                or 0
            )
            tokens_out = int(
                getattr(usage, "completion_tokens", None)
                or (usage.get("completion_tokens") if isinstance(usage, dict) else 0)
                or 0
            )
            # DeepSeek 专属字段：prompt_cache_hit_tokens（其它 provider 没有则为 0）
            tokens_in_cached = int(
                getattr(usage, "prompt_cache_hit_tokens", None)
                or (usage.get("prompt_cache_hit_tokens") if isinstance(usage, dict) else 0)
                or 0
            )
        return (
            _strip_code_fence(content or "").strip(),
            tokens_in,
            tokens_out,
            tokens_in_cached,
        )


def _strip_code_fence(text: str) -> str:
    """容错：去除 ```json ... ``` 包裹（尽管我们要求不要包裹，LLM 仍可能加）。"""
    s = text.strip()
    if s.startswith("```"):
        # 去掉第一行 ```xxx 和最后一行 ```
        first_nl = s.find("\n")
        if first_nl != -1:
            s = s[first_nl + 1 :]
        if s.endswith("```"):
            s = s[: -3]
    return s.strip()


# ──────────────────────────────────────────────────────────────
# 默认客户端单例
# ──────────────────────────────────────────────────────────────
_default_client: LLMClient | None = None


def get_default_client() -> LLMClient:
    global _default_client
    if _default_client is None:
        _default_client = LLMClient()
    return _default_client


def reset_default_client() -> None:
    """测试用：下一次 get_default_client 重新构造。"""
    global _default_client
    _default_client = None


def call_llm(
    *,
    agent: str,
    task_id: str,
    gate: str | None,
    tier: str,
    system: str,
    user: str,
    response_schema: type[T],
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> tuple[T, CostSnapshot]:
    """顶层便捷函数。"""
    return get_default_client().call(
        agent=agent,
        task_id=task_id,
        gate=gate,
        tier=tier,
        system=system,
        user=user,
        response_schema=response_schema,
        temperature=temperature,
        max_tokens=max_tokens,
    )


__all__ = [
    "LLMClient",
    "call_llm",
    "get_default_client",
    "reset_default_client",
]
