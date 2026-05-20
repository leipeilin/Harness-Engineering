"""失败恢复策略：失败分类 + 自动/人工双开关配置。

设计原则
--------
1. **唯一真相源**：失败分类规则集中在本模块的 :func:`classify_failure`，
   所有 ``Orchestrator._fail`` 调用必须经过它，避免遍布 engine.py 的字符串比较。
2. **可配置**：`config/models.yaml` 的 `recovery` 段控制是否启用自动重试 /
   人工干预，以及哪些分类会被它们处理。
3. **环境变量短路**：`HARNESS_AUTO_RETRY=off` 与 `HARNESS_MANUAL_RETRY=off`
   可在不改文件的情况下临时关闭，便于调试。
4. **兼容预留**：`backoff_sec` 当前实现为同步立即重试（方案 a），保留参数
   位以便未来切换到后台延迟调度（方案 b）。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

from harness.contracts.loader import DEFAULT_REPO_ROOT


class FailureCategory(StrEnum):
    """失败分类。决定该失败是否值得重试。"""

    TRANSIENT = "TRANSIENT"  # 瞬时外因：LLM 限流/超时/网络/预算击穿/Debugger 不可用
    EXHAUSTED = "EXHAUSTED"  # 配额耗尽：rewind 用完 / 非自愈 Gate 的 verdict=FAIL
    FATAL = "FATAL"          # 不可重试：schema 错、未知 Agent、死循环、非法 rewind


# ─────────────────────────────────────────────────────────────
# 失败原因 → 分类映射（基于 _fail 调用点的 reason 前缀）
# ─────────────────────────────────────────────────────────────
# 规则：reason 字符串以下列前缀开头则归入对应分类。
# 维护建议：在 engine.py 新增 _fail 调用时，必须同步更新本表。
_TRANSIENT_PREFIXES: tuple[str, ...] = (
    "BUDGET_EXCEEDED:",         # LLM 预算击穿（可能是临时拥塞导致超用）
    "DEBUGGER_UNAVAILABLE:",    # Debugger 调用失败
    "AGENT_EXCEPTION:",         # Agent 抛错（多数是 LLM 网络/超时；少数为代码 bug）
)
_EXHAUSTED_PREFIXES: tuple[str, ...] = (
    "REWIND_EXHAUSTED:",        # rewind 上限触达
    "VERDICT_FAIL:",            # 批准类 Agent 给了 FAIL（不在自愈白名单时）
    "AGENT_FAIL:",              # status=fail 但 Gate 不在自愈白名单
)
_FATAL_PREFIXES: tuple[str, ...] = (
    "SCHEMA_INVALID:",
    "UNKNOWN_AGENT:",
    "NO_CONTRACT_FOR_AGENT:",
    "MAX_STEPS_EXCEEDED",
    "LOOP_DETECTED:",
    "ILLEGAL_REWIND:",
    "NO_REWIND_EDGE_FOR:",
    "NO_FORWARD_EDGE_FROM:",
    "UNKNOWN_STAGE:",
    "MISSING_ASSET",
    "SCHEMA_OR_CROSSREF_FAIL",
)


def classify_failure(reason: str) -> FailureCategory:
    """根据 ``_fail`` 的 reason 字符串分类失败。

    未识别的前缀按 FATAL 处理（保守策略，避免不该重试的代码 bug 被反复重试）。
    """
    if not reason:
        return FailureCategory.FATAL
    for p in _TRANSIENT_PREFIXES:
        if reason.startswith(p):
            return FailureCategory.TRANSIENT
    for p in _EXHAUSTED_PREFIXES:
        if reason.startswith(p):
            return FailureCategory.EXHAUSTED
    for p in _FATAL_PREFIXES:
        if reason.startswith(p):
            return FailureCategory.FATAL
    return FailureCategory.FATAL


# ─────────────────────────────────────────────────────────────
# 配置数据类
# ─────────────────────────────────────────────────────────────
@dataclass
class AutoRetryConfig:
    enabled: bool = True
    max_attempts: int = 3
    backoff_sec: list[int] = field(default_factory=lambda: [0, 0, 0])
    eligible: tuple[FailureCategory, ...] = (FailureCategory.TRANSIENT,)

    def covers(self, cat: FailureCategory) -> bool:
        return self.enabled and cat in self.eligible

    def delay_for_attempt(self, attempt_idx: int) -> int:
        """获取第 ``attempt_idx``（从 0 起）次重试前的等待秒数。"""
        if not self.backoff_sec:
            return 0
        if attempt_idx < len(self.backoff_sec):
            return max(0, int(self.backoff_sec[attempt_idx]))
        return max(0, int(self.backoff_sec[-1]))


@dataclass
class ManualInterventionConfig:
    enabled: bool = True
    eligible: tuple[FailureCategory, ...] = (
        FailureCategory.TRANSIENT,
        FailureCategory.EXHAUSTED,
    )
    feedback_max_chars: int = 8000

    def covers(self, cat: FailureCategory) -> bool:
        return self.enabled and cat in self.eligible


@dataclass
class RecoveryConfig:
    auto_retry: AutoRetryConfig = field(default_factory=AutoRetryConfig)
    manual_intervention: ManualInterventionConfig = field(
        default_factory=ManualInterventionConfig
    )
    # 每个 Gate 最多允许 Debugger 自愈回退重跑的次数（包含按业务需要从 1 调高到 3）
    max_rewind_per_gate: int = 3

    def should_auto_retry(self, cat: FailureCategory) -> bool:
        return self.auto_retry.covers(cat)

    def should_pause_for_manual(self, cat: FailureCategory) -> bool:
        return self.manual_intervention.covers(cat)


# ─────────────────────────────────────────────────────────────
# 加载与缓存
# ─────────────────────────────────────────────────────────────
_cached: RecoveryConfig | None = None


def _parse_categories(raw: Any, default: tuple[FailureCategory, ...]) -> tuple[FailureCategory, ...]:
    if not isinstance(raw, list):
        return default
    out: list[FailureCategory] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        try:
            out.append(FailureCategory(item.strip().upper()))
        except ValueError:
            continue
    return tuple(out) if out else default


def _bool_env_override(key: str) -> bool | None:
    val = os.environ.get(key, "").strip().lower()
    if val in ("on", "1", "true", "yes"):
        return True
    if val in ("off", "0", "false", "no"):
        return False
    return None


def load_recovery_config(
    repo_root: Path | None = None,
    *,
    force: bool = False,
) -> RecoveryConfig:
    """读取 ``config/models.yaml`` 的 ``recovery`` 段；带 env 覆盖与缓存。"""
    global _cached
    if _cached is not None and not force:
        return _refresh_env_overrides(_cached)
    root = repo_root or DEFAULT_REPO_ROOT
    models_path = root / "config" / "models.yaml"
    raw: dict[str, Any] = {}
    if models_path.exists():
        with models_path.open("r", encoding="utf-8") as f:
            doc = yaml.safe_load(f) or {}
        raw = doc.get("recovery") or {}

    auto_raw = raw.get("auto_retry") or {}
    manual_raw = raw.get("manual_intervention") or {}

    backoff = auto_raw.get("backoff_sec") or [0, 0, 0]
    if not isinstance(backoff, list):
        backoff = [0, 0, 0]

    auto = AutoRetryConfig(
        enabled=bool(auto_raw.get("enabled", True)),
        max_attempts=int(auto_raw.get("max_attempts", 3)),
        backoff_sec=[max(0, int(x)) for x in backoff],
        eligible=_parse_categories(
            auto_raw.get("eligible"), (FailureCategory.TRANSIENT,)
        ),
    )
    manual = ManualInterventionConfig(
        enabled=bool(manual_raw.get("enabled", True)),
        eligible=_parse_categories(
            manual_raw.get("eligible"),
            (FailureCategory.TRANSIENT, FailureCategory.EXHAUSTED),
        ),
        feedback_max_chars=int(manual_raw.get("feedback_max_chars", 8000)),
    )
    # max_rewind_per_gate：优先取 yaml 中的 recovery.max_rewind_per_gate，默认 3
    try:
        max_rewind = int(raw.get("max_rewind_per_gate", 3))
    except (TypeError, ValueError):
        max_rewind = 3
    if max_rewind < 0:
        max_rewind = 0
    cfg = RecoveryConfig(
        auto_retry=auto,
        manual_intervention=manual,
        max_rewind_per_gate=max_rewind,
    )
    _cached = cfg
    return _refresh_env_overrides(cfg)


def _refresh_env_overrides(cfg: RecoveryConfig) -> RecoveryConfig:
    """每次取用时套用 env 覆盖，便于运行期临时关停。"""
    auto_env = _bool_env_override("HARNESS_AUTO_RETRY")
    manual_env = _bool_env_override("HARNESS_MANUAL_RETRY")
    # max_rewind_per_gate 可被 env 覆盖，便于调试
    rewind_override = os.environ.get("HARNESS_MAX_REWIND_PER_GATE", "").strip()
    rewind_value: int | None = None
    if rewind_override:
        try:
            v = int(rewind_override)
            if v >= 0:
                rewind_value = v
        except ValueError:
            rewind_value = None
    if auto_env is None and manual_env is None and rewind_value is None:
        return cfg
    return RecoveryConfig(
        auto_retry=AutoRetryConfig(
            enabled=auto_env if auto_env is not None else cfg.auto_retry.enabled,
            max_attempts=cfg.auto_retry.max_attempts,
            backoff_sec=list(cfg.auto_retry.backoff_sec),
            eligible=cfg.auto_retry.eligible,
        ),
        manual_intervention=ManualInterventionConfig(
            enabled=manual_env if manual_env is not None else cfg.manual_intervention.enabled,
            eligible=cfg.manual_intervention.eligible,
            feedback_max_chars=cfg.manual_intervention.feedback_max_chars,
        ),
        max_rewind_per_gate=(
            rewind_value if rewind_value is not None else cfg.max_rewind_per_gate
        ),
    )


def reset_recovery_config() -> None:
    """测试钩子：清空缓存。"""
    global _cached
    _cached = None


__all__ = [
    "FailureCategory",
    "classify_failure",
    "AutoRetryConfig",
    "ManualInterventionConfig",
    "RecoveryConfig",
    "load_recovery_config",
    "reset_recovery_config",
]
