"""LLM 记账与预算管理。

职责：
- 把一次调用记到 ``llm_calls`` 表
- 累加 ``tasks.cost_used_usd``
- 70% 软警戒线：写 ``budget_warning`` 事件 + stderr 黄色提示
- 100% / 150% 线预留接口（Phase 0 仅告警，不中断）
"""
from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlmodel import select

from harness.llm.config import LLMConfig, load_llm_config
from harness.llm.errors import BudgetExceededError
from harness.storage.db import session_scope
from harness.storage.models import LLMCall, Task

logger = logging.getLogger("harness.llm.cost")

_YELLOW = "\033[33m"
_RESET = "\033[0m"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass
class CostSnapshot:
    tokens_in: int = 0
    tokens_out: int = 0
    usd: float = 0.0
    cache_hit: bool = False

    def __add__(self, other: CostSnapshot) -> CostSnapshot:
        return CostSnapshot(
            tokens_in=self.tokens_in + other.tokens_in,
            tokens_out=self.tokens_out + other.tokens_out,
            usd=self.usd + other.usd,
            cache_hit=self.cache_hit and other.cache_hit,
        )


def compute_usd(
    tokens_in: int,
    tokens_out: int,
    *,
    price_in_per_mtok: float,
    price_out_per_mtok: float,
    tokens_in_cached: int = 0,
    price_in_cached_per_mtok: float = 0.0,
) -> float:
    """按 DeepSeek 官方口径分段记价。

    - ``tokens_in`` 是 **总输入** tokens（含 cached 部分，litellm/DeepSeek 的 prompt_tokens）
    - ``tokens_in_cached`` 是其中命中缓存的部分，按 ``price_in_cached_per_mtok`` 计价
    - 剩余 ``tokens_in - tokens_in_cached`` 按 ``price_in_per_mtok`` 计价
    - 若未提供缓存相关参数（默认 0），等价于全量按 miss 价记（向后兼容）
    """
    cached = max(0, min(int(tokens_in_cached or 0), int(tokens_in or 0)))
    uncached = max(0, int(tokens_in or 0) - cached)
    return (
        uncached * price_in_per_mtok / 1_000_000.0
        + cached * price_in_cached_per_mtok / 1_000_000.0
        + int(tokens_out or 0) * price_out_per_mtok / 1_000_000.0
    )


class CostMeter:
    """每任务一个实例即可；多线程同任务时依赖 DB 的最终一致性。"""

    def __init__(self, task_id: str, cfg: LLMConfig | None = None):
        self.task_id = task_id
        self.cfg = cfg or load_llm_config()
        self._warned_soft = False  # 同任务只告警一次
        self._hard_fired = False   # 同任务只落一次 budget_exceeded 事件

    # ── 主接口 ────────────────────────────────────────────
    def record(
        self,
        *,
        call_id: str,
        agent: str,
        gate: str | None,
        model: str,
        tokens_in: int,
        tokens_out: int,
        usd: float,
        cache_hit: bool,
        status: str,
        prompt_hash: str,
        duration_ms: int,
        error: str | None = None,
    ) -> CostSnapshot:
        with session_scope() as s:
            call = LLMCall(
                call_id=call_id,
                task_id=self.task_id,
                agent=agent,
                gate=gate,
                model=model,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                usd=float(usd),
                cache_hit=cache_hit,
                status=status,
                prompt_hash=prompt_hash,
                duration_ms=duration_ms,
                error=error,
            )
            s.add(call)

            task = s.get(Task, self.task_id)
            if task is not None:
                task.cost_used_usd = float(task.cost_used_usd or 0.0) + float(usd)
                task.updated_at = _utcnow()
                s.add(task)

        self._maybe_warn_budget()
        # 硬熔断必须在软警戒之后执行：先让软线事件落库，再抛异常
        self.check_hard_budget()
        return CostSnapshot(
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            usd=usd,
            cache_hit=cache_hit,
        )

    # ── 预算查询 ──────────────────────────────────────────
    def used_usd(self) -> float:
        with session_scope() as s:
            task = s.get(Task, self.task_id)
            return float(task.cost_used_usd or 0.0) if task else 0.0

    def budget_usd(self) -> float:
        """单任务预算：优先读 `tasks.budget_usd`，为 0 则取全局默认。"""
        with session_scope() as s:
            task = s.get(Task, self.task_id)
            if task and task.budget_usd > 0:
                return float(task.budget_usd)
        return self.cfg.task_budget_usd()

    def usage_ratio(self) -> float:
        b = self.budget_usd()
        if b <= 0:
            return 0.0
        return self.used_usd() / b

    def totals(self) -> dict[str, Any]:
        with session_scope() as s:
            rows = list(s.exec(select(LLMCall).where(LLMCall.task_id == self.task_id)).all())
        return {
            "calls": len(rows),
            "tokens_in": sum(r.tokens_in for r in rows),
            "tokens_out": sum(r.tokens_out for r in rows),
            "usd": sum(r.usd for r in rows),
            "cache_hits": sum(1 for r in rows if r.cache_hit),
        }

    # ── 软警戒线 ──────────────────────────────────────────
    def _maybe_warn_budget(self) -> None:
        if self._warned_soft:
            return
        ratio = self.usage_ratio()
        if ratio >= self.cfg.soft_warn_ratio:
            self._warned_soft = True
            used = self.used_usd()
            budget = self.budget_usd()
            msg = (
                f"[HARNESS] ⚠  Budget {ratio*100:.0f}% used "
                f"(${used:.4f} / ${budget:.4f}) on task {self.task_id}"
            )
            # stderr 黄色提示
            sys.stderr.write(f"{_YELLOW}{msg}{_RESET}\n")
            sys.stderr.flush()
            logger.warning(msg)
            # 写事件（避免循环依赖：本地 import）
            try:
                from harness.storage import repo

                repo.append_event(
                    self.task_id,
                    "budget_warning",
                    payload={
                        "ratio": ratio,
                        "used_usd": used,
                        "budget_usd": budget,
                        "threshold": self.cfg.soft_warn_ratio,
                    },
                )
            except Exception as exc:  # pragma: no cover —— 记账失败不阻塞主路径
                logger.warning("append_event(budget_warning) 失败: %s", exc)

    # ── 硬熔断（100% 线） ─────────────────────────────────
    def check_hard_budget(self) -> None:
        """任务累计成本 ≥ hard_suspend_ratio * budget 时抛 BudgetExceededError。

        语义：
        - 达标的第一次调用会落一条 ``budget_exceeded`` 事件，并抛异常；
        - 之后（同 CostMeter 实例内）仍会抛异常，但不再重复落事件；
        - 调用方（上层 orchestrator 或 BaseAgent）必须捕获并终止任务，
          不允许将其作为"瞬态异常"降级为 stub。

        注意：BaseAgent.run 的 fallback=stub 分支会主动放行 BudgetExceededError
        让其继续向上冒泡到 orchestrator，避免超预算后仍无限烧 LLM。
        """
        ratio = self.usage_ratio()
        hard = self.cfg.hard_suspend_ratio
        if hard <= 0 or ratio < hard:
            return
        used = self.used_usd()
        budget = self.budget_usd()
        if not self._hard_fired:
            self._hard_fired = True
            msg = (
                f"[HARNESS] ✖  Budget {ratio*100:.0f}% EXCEEDED "
                f"(${used:.4f} / ${budget:.4f}) on task {self.task_id} — hard cut"
            )
            sys.stderr.write(f"{_YELLOW}{msg}{_RESET}\n")
            sys.stderr.flush()
            logger.error(msg)
            try:
                from harness.storage import repo

                repo.append_event(
                    self.task_id,
                    "budget_exceeded",
                    payload={
                        "ratio": ratio,
                        "used_usd": used,
                        "budget_usd": budget,
                        "threshold": hard,
                    },
                )
            except Exception as exc:  # pragma: no cover
                logger.warning("append_event(budget_exceeded) 失败: %s", exc)
        raise BudgetExceededError(
            f"task {self.task_id} 预算已击穿：${used:.4f} / ${budget:.4f} "
            f"(ratio={ratio:.2f} ≥ {hard:.2f})",
            used_usd=used,
            budget_usd=budget,
        )


__all__ = [
    "CostMeter",
    "CostSnapshot",
    "compute_usd",
]
