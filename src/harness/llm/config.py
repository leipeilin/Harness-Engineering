"""LLM 配置加载：读取 ``config/models.yaml`` + ``config/agents.yaml``。

单例风格：第一次访问时惰性载入，测试中可用 :func:`reset_config` 重载。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from harness.contracts.loader import DEFAULT_REPO_ROOT


@dataclass
class TierConfig:
    primary: str | None
    fallback: str | None
    price_in_per_mtok: float = 0.0
    price_in_cached_per_mtok: float = 0.0   # DeepSeek 输入缓存命中价档
    price_out_per_mtok: float = 0.0
    max_tokens: int = 4096
    temperature: float = 0.2


@dataclass
class EndpointConfig:
    """Provider 端点与鉴权配置。"""

    base_url: str | None = None
    api_key_env: str = "DEEPSEEK_API_KEY"
    api_key: str | None = None            # 若直接配置在 yaml 中
    custom_llm_provider: str = "openai"   # litellm 走 openai 兼容适配器

    def resolve_api_key(self) -> str | None:
        """优先级：env[api_key_env] > yaml.api_key（支持 ${VAR} 展开）。"""
        env_val = os.environ.get(self.api_key_env) if self.api_key_env else None
        if env_val:
            return env_val
        if self.api_key:
            return _expand_env_vars(self.api_key)
        return None


@dataclass
class LLMConfig:
    provider: str = "deepseek"
    endpoint: EndpointConfig = field(default_factory=EndpointConfig)
    tiers: dict[str, TierConfig] = field(default_factory=dict)
    task_budget_default_usd: float = 0.50
    soft_warn_ratio: float = 0.70
    hard_suspend_ratio: float = 1.00
    kill_ratio: float = 1.50
    cache_enabled: bool = True
    cache_backend: str = "sqlite"
    cache_ttl_sec: int = 7 * 86400
    fallback_default: str = "stub"   # stub | strict
    # Agent 开关
    llm_enabled: dict[str, bool] = field(default_factory=dict)

    # 便捷属性 -----------------------------------------------------------------
    @property
    def fallback_mode(self) -> str:
        """优先读 env ``HARNESS_LLM_FALLBACK``。"""
        env = os.environ.get("HARNESS_LLM_FALLBACK")
        if env in ("stub", "strict"):
            return env
        return self.fallback_default

    @property
    def cache_runtime_enabled(self) -> bool:
        """env ``HARNESS_LLM_CACHE=off`` 可一键禁用。"""
        env = os.environ.get("HARNESS_LLM_CACHE", "").strip().lower()
        if env in ("off", "0", "false", "no"):
            return False
        return self.cache_enabled

    def task_budget_usd(self) -> float:
        env = os.environ.get("HARNESS_TASK_BUDGET_USD")
        if env:
            try:
                return float(env)
            except ValueError:
                pass
        return self.task_budget_default_usd

    def agent_llm_enabled(self, agent_name: str) -> bool:
        env_key = f"HARNESS_LLM_AGENT_{agent_name.upper()}"
        env = os.environ.get(env_key, "").strip().lower()
        if env in ("on", "1", "true", "yes"):
            return True
        if env in ("off", "0", "false", "no"):
            return False
        return bool(self.llm_enabled.get(agent_name, False))


_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env_vars(val: str) -> str:
    """``${VAR}`` → os.environ[VAR]；未定义则留空。"""
    def _sub(m: re.Match[str]) -> str:
        return os.environ.get(m.group(1), "")
    return _ENV_PATTERN.sub(_sub, val)


_cached: LLMConfig | None = None


def _parse_models_yaml(data: dict[str, Any]) -> dict[str, Any]:
    tiers_raw = data.get("tiers") or {}
    tiers = {}
    for name, spec in tiers_raw.items():
        tiers[name] = TierConfig(
            primary=spec.get("primary"),
            fallback=spec.get("fallback"),
            price_in_per_mtok=float(spec.get("price_in_per_mtok") or 0.0),
            price_in_cached_per_mtok=float(
                spec.get("price_in_cached_per_mtok") or 0.0
            ),
            price_out_per_mtok=float(spec.get("price_out_per_mtok") or 0.0),
            max_tokens=int(spec.get("max_tokens") or 4096),
            temperature=float(spec.get("temperature", 0.2)),
        )
    tb = data.get("task_budget") or {}
    cache = data.get("cache") or {}
    fb = data.get("fallback_mode") or {}
    ep = data.get("endpoint") or {}
    endpoint = EndpointConfig(
        base_url=ep.get("base_url") or None,
        api_key_env=str(ep.get("api_key_env") or "DEEPSEEK_API_KEY"),
        api_key=ep.get("api_key"),
        custom_llm_provider=str(ep.get("custom_llm_provider") or "openai"),
    )
    return {
        "provider": data.get("provider") or "deepseek",
        "endpoint": endpoint,
        "tiers": tiers,
        "task_budget_default_usd": float(tb.get("default_usd") or 0.50),
        "soft_warn_ratio": float(tb.get("soft_warn_ratio") or 0.70),
        "hard_suspend_ratio": float(tb.get("hard_suspend_ratio") or 1.00),
        "kill_ratio": float(tb.get("kill_ratio") or 1.50),
        "cache_enabled": bool(cache.get("enabled", True)),
        "cache_backend": str(cache.get("backend") or "sqlite"),
        "cache_ttl_sec": int(cache.get("ttl_sec") or 7 * 86400),
        "fallback_default": str(fb.get("default") or "stub"),
    }


def load_llm_config(repo_root: Path | None = None, *, force: bool = False) -> LLMConfig:
    global _cached
    if _cached is not None and not force:
        return _cached
    root = repo_root or DEFAULT_REPO_ROOT
    models_path = root / "config" / "models.yaml"
    agents_path = root / "config" / "agents.yaml"

    if models_path.exists():
        with models_path.open("r", encoding="utf-8") as f:
            models_data = yaml.safe_load(f) or {}
    else:
        models_data = {}

    llm_enabled: dict[str, bool] = {}
    if agents_path.exists():
        with agents_path.open("r", encoding="utf-8") as f:
            agents_data = yaml.safe_load(f) or {}
        llm_enabled = dict(agents_data.get("llm_enabled") or {})

    parsed = _parse_models_yaml(models_data)
    cfg = LLMConfig(**parsed, llm_enabled=llm_enabled)
    _cached = cfg
    return cfg


def reset_config() -> None:
    """测试钩子：清空缓存，下一次 load_llm_config 重新读取。"""
    global _cached
    _cached = None


def resolve_model_for_tier(tier: str, cfg: LLMConfig | None = None) -> str | None:
    """给定 model_tier（small/medium/large/none），返回具体模型字符串。"""
    c = cfg or load_llm_config()
    t = c.tiers.get(tier)
    if t is None:
        return None
    return t.primary


__all__ = [
    "LLMConfig",
    "TierConfig",
    "EndpointConfig",
    "load_llm_config",
    "reset_config",
    "resolve_model_for_tier",
]
