"""``BaseAgent`` —— 提供 pre_run / post_run / run 统一模板。

合同字段语义（MVP 约定，与 config/contracts/*.yaml 对齐）：
- ``must_read``：相对 ``artifacts/<task_id>/`` 的 glob 清单；pre_run 检查每个 glob 至少匹配 1 个已落盘文件
- ``must_write``：形如 ``spec.md`` / ``src/*.py`` 的 glob，声明 Agent 应该产生的产物；post_run 要求其实际产出至少与之部分对齐（非严格相等）
- ``write_scope``：允许写入的路径 glob 白名单（相对 ``artifacts/<task_id>/``）；未声明时默认等于 ``must_write``；post_run 会拦截越权写入

异常：
- ``PreconditionFailed``：pre_run 检查失败
- ``PostconditionFailed``：post_run 检查失败（写入越权 / 未写必写）
"""
from __future__ import annotations

import fnmatch
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.contracts.hemcp import (
    AgentName,
    AgentResult,
    ArtifactRef,
    HEMessage,
    compute_artifact_hash,
)
from harness.contracts.states import AgentStatus
from harness.storage import repo

logger = logging.getLogger("harness.agents")


class PreconditionFailed(Exception):
    code = "PRECONDITION_FAILED"


class PostconditionFailed(Exception):
    code = "POSTCONDITION_FAILED"


@dataclass
class AgentContext:
    task_id: str
    gate: str
    artifacts_root: Path
    contract: dict[str, Any]

    @property
    def task_dir(self) -> Path:
        return self.artifacts_root / self.task_id


def _match_any(rel_path: str, patterns: list[str]) -> bool:
    """rel_path 是否匹配 patterns 中任一 glob。"""
    for p in patterns:
        # 对以 / 结尾的 pattern 视为目录前缀
        if p.endswith("/"):
            if rel_path.startswith(p):
                return True
            continue
        if fnmatch.fnmatch(rel_path, p):
            return True
    return False


class BaseAgent(ABC):
    """所有 Agent 的共同基类。"""

    name: AgentName

    def __init__(self, contract: dict[str, Any]):
        self.contract = contract

    # ── 钩子 ────────────────────────────────────────────────
    def pre_run(self, ctx: AgentContext) -> None:
        must_read = self.contract.get("must_read") or []
        missing: list[str] = []
        for pattern in must_read:
            matches = list(ctx.task_dir.glob(pattern))
            if not matches:
                missing.append(pattern)
        if missing:
            raise PreconditionFailed(
                f"{self.name} 前置条件不满足：缺少上游 artifact {missing}（"
                f"task_dir={ctx.task_dir}）"
            )

    def post_run(self, ctx: AgentContext, written: list[ArtifactRef], status: AgentStatus | str = AgentStatus.OK) -> None:
        scope = self.contract.get("write_scope") or self.contract.get("must_write") or []
        # 把 write_scope 里的 '<task_id>' 占位具象化；顺便去掉可能的 artifacts/<task_id>/ 前缀
        concrete_scope: list[str] = []
        prefix = f"artifacts/{ctx.task_id}/"
        for p in scope:
            q = p.replace("<task_id>", ctx.task_id)
            if q.startswith(prefix):
                q = q[len(prefix):]
            if q.startswith("artifacts/"):
                # 被声明为 artifacts/... 但不含 <task_id>/ 时按相对路径处理
                q = q[len("artifacts/"):]
            concrete_scope.append(q)

        violators = [a.path for a in written if not _match_any(a.path, concrete_scope)]
        if violators:
            raise PostconditionFailed(
                f"{self.name} 越权写入：{violators} 不在 write_scope {concrete_scope}"
            )

        # 对 must_write 做弱断言：实际产出至少匹配任一 must_write glob
        # needs_clarification 状态下跳过此校验（Planner 写的是 clarification_request.json）
        must_write = self.contract.get("must_write") or []
        if must_write and written and status != AgentStatus.NEEDS_CLARIFICATION:
            concrete_must: list[str] = []
            for pat in must_write:
                pat_rel = pat.replace("<task_id>", ctx.task_id)
                if pat_rel.startswith(prefix):
                    pat_rel = pat_rel[len(prefix):]
                concrete_must.append(pat_rel)
            ok = False
            for a in written:
                for pat_rel in concrete_must:
                    if fnmatch.fnmatch(a.path, pat_rel) or a.path.startswith(
                        pat_rel.rstrip("*")
                    ):
                        ok = True
                        break
                if ok:
                    break
            if not ok:
                raise PostconditionFailed(
                    f"{self.name} 实际产出 {[a.path for a in written]} 未匹配任何 must_write "
                    f"glob {concrete_must}"
                )

    # ── 子类实现 ────────────────────────────────────────────
    @abstractmethod
    def _act(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        """Stub 的实际逻辑；必须返回合法 AgentResult（含 artifacts）。"""

    # ── LLM 切换（Phase 0 引入） ────────────────────────────
    def _llm_enabled(self) -> bool:
        """基于 config/agents.yaml + 环境变量的 LLM 开关。

        子类可重写，但通常无需。Phase 0 默认 False，即使子类实现了 ``_act_llm``
        也走 ``_act``。
        """
        try:
            from harness.llm.config import load_llm_config

            return load_llm_config().agent_llm_enabled(str(self.name))
        except Exception as exc:  # pragma: no cover —— 配置错误不应阻塞 Stub 链路
            logger.warning("%s 读取 LLM 开关失败，降级 Stub：%s", self.name, exc)
            return False

    def _act_llm(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        """真实 LLM 版本的行为；默认未实现。

        Phase 1 起，各 Agent 子类按需覆写此方法。未覆写时 ``run()`` 自动回退到 ``_act``。
        """
        raise NotImplementedError

    # ── 统一入口 ────────────────────────────────────────────
    def run(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        self.pre_run(ctx)
        fallback_reason: str | None = None  # 记录降级原因（None 表示未降级）
        retry_attempts = 0

        if self._llm_enabled():
            # C6：LLM 调用重试（指数退避）。max_retries 来源优先级：
            # 1) Agent contract 字段 ``llm_max_retries``
            # 2) env ``HARNESS_LLM_MAX_RETRIES_<AGENT_NAME>`` （针对单 Agent 覆盖）
            # 3) env ``HARNESS_LLM_MAX_RETRIES`` （全局默认）
            # 4) 0（保持旧行为）
            max_retries = self._resolve_llm_max_retries()

            try:
                result, retry_attempts = self._invoke_llm_with_retry(msg, ctx, max_retries)
            except NotImplementedError:
                # 合约开了 LLM 但子类未实现 —— 记录告警后降级 Stub
                fallback_reason = f"{self.name} 合约启用 LLM 但未实现 _act_llm"
                logger.warning("%s，降级到 Stub", fallback_reason)
                result = self._act(msg, ctx)
            except Exception as exc:
                # 由 fallback 策略决定是否降级 Stub
                from harness.llm.config import load_llm_config
                from harness.llm.errors import (
                    BudgetExceededError,
                    LLMFallbackDisabled,
                )

                # 把 _invoke_llm_with_retry 抛出前暂存的次数捞出来
                retry_attempts = getattr(self, "_last_retry_attempts", 0)
                # 用过即清，避免污染下次调用
                if hasattr(self, "_last_retry_attempts"):
                    delattr(self, "_last_retry_attempts")

                # 预算硬熔断：无条件向上抛，fallback=stub 也不能吞，
                # 否则超预算后仍会以 stub 继续跑花掉更多钱（金钱级风险）
                if isinstance(exc, BudgetExceededError):
                    raise
                mode = load_llm_config().fallback_mode
                if mode == "strict":
                    raise LLMFallbackDisabled(
                        f"{self.name} LLM 调用失败且 fallback=strict（已重试 {retry_attempts} 次）：{exc}"
                    ) from exc
                fallback_reason = (
                    f"{self.name} LLM 调用失败"
                    f"（{type(exc).__name__}: {str(exc)[:200]}，已重试 {retry_attempts} 次），"
                    f"按 fallback={mode} 降级 Stub"
                )
                logger.warning("%s", fallback_reason)
                result = self._act(msg, ctx)
        else:
            fallback_reason = f"{self.name} LLM 未启用（llm_enabled=false），走 Stub 路径"
            result = self._act(msg, ctx)

        # 若发生了降级，在 result 中注入降级标记，确保前端/审计可追踪
        if fallback_reason is not None:
            result.reason_chain = [
                f"⚠️ STUB_FALLBACK: {fallback_reason}",
                *list(result.reason_chain or []),
            ]
            metrics = dict(result.metrics or {})
            metrics["llm_fallback"] = True
            metrics["fallback_reason"] = fallback_reason
            if retry_attempts > 0:
                metrics["llm_retry_attempts"] = retry_attempts
            result.metrics = metrics
        elif retry_attempts > 0:
            # 没降级但有重试 → 记录重试次数到 metrics
            metrics = dict(result.metrics or {})
            metrics["llm_retry_attempts"] = retry_attempts
            result.metrics = metrics

        self.post_run(ctx, result.artifacts, result.status)
        return result

    # ── 工具方法（供子类使用） ──────────────────────────────
    def _resolve_llm_max_retries(self) -> int:
        """C6：解析 LLM 调用失败后允许重试多少次。

        优先级：
        1. ``contract.llm_max_retries``
        2. env ``HARNESS_LLM_MAX_RETRIES_<AGENT_NAME>``
        3. env ``HARNESS_LLM_MAX_RETRIES``
        4. 0（保持原行为：失败立即按 fallback 处理）
        """
        import os

        # 1) contract
        v = self.contract.get("llm_max_retries")
        if v is not None:
            try:
                n = int(v)
                if n >= 0:
                    return n
            except (TypeError, ValueError):
                pass
        # 2) per-agent env
        env_key = f"HARNESS_LLM_MAX_RETRIES_{self.name.upper()}"
        v = os.environ.get(env_key)
        if v:
            try:
                n = int(v.strip())
                if n >= 0:
                    return n
            except ValueError:
                pass
        # 3) global env
        v = os.environ.get("HARNESS_LLM_MAX_RETRIES")
        if v:
            try:
                n = int(v.strip())
                if n >= 0:
                    return n
            except ValueError:
                pass
        return 0

    def _invoke_llm_with_retry(
        self,
        msg: HEMessage,
        ctx: AgentContext,
        max_retries: int,
    ) -> tuple[Any, int]:
        """C6：以指数退避方式调用 ``_act_llm``，遇到可重试错误时重试。

        - ``max_retries == 0`` → 行为等同直接 ``_act_llm()``，不引入任何 sleep
        - 重试只对**网络/限流/schema 校验**类错误生效；
          其它异常（如 ``BudgetExceededError``、``NotImplementedError``）原样上抛
        - 退避序列：1s, 2s, 4s, ... 上限 30s
        - 返回 ``(result, retry_attempts)``，其中 retry_attempts 表示真正重试的次数（不含首次）

        测试钩子：``HARNESS_LLM_RETRY_BACKOFF_DISABLE=on`` 时跳过 sleep。
        """
        import os
        import time

        from harness.llm.errors import (
            BudgetExceededError,
            LLMError,
        )

        retryable: tuple[type[BaseException], ...] = (LLMError,)
        backoff_disabled = os.environ.get(
            "HARNESS_LLM_RETRY_BACKOFF_DISABLE", ""
        ).strip().lower() in ("on", "1", "true", "yes")

        last_exc: BaseException | None = None
        for attempt in range(max_retries + 1):  # 首次 + max_retries 次重试
            try:
                return self._act_llm(msg, ctx), attempt
            except BudgetExceededError:
                raise  # 预算硬熔断不重试
            except NotImplementedError:
                raise  # 子类未实现不重试
            except retryable as exc:
                last_exc = exc
                if attempt >= max_retries:
                    break
                wait = min(30.0, 2.0 ** attempt)
                logger.warning(
                    "%s LLM 第 %d 次调用失败（%s）：%s，%s秒后重试",
                    self.name, attempt + 1,
                    type(exc).__name__,
                    str(exc)[:200],
                    "0" if backoff_disabled else f"{wait:.0f}",
                )
                if not backoff_disabled:
                    time.sleep(wait)
                continue
            except Exception:
                # 非可重试错误：保持原行为，向外抛
                raise
        # 所有重试都失败 → 把最后的异常抛出去给 fallback 逻辑处理
        assert last_exc is not None
        # 记录已尝试重试次数，便于 except 分支获取
        self._last_retry_attempts = max_retries
        raise last_exc

    def write(
        self,
        ctx: AgentContext,
        rel_path: str,
        data: bytes | str,
    ) -> ArtifactRef:
        """落盘 + 登记 artifact，返回 ArtifactRef。"""
        if isinstance(data, str):
            raw = data.encode("utf-8")
        else:
            raw = data
        art = repo.write_artifact(
            task_id=ctx.task_id,
            rel_path=rel_path,
            data=raw,
            owner_agent=self.name,
            root=ctx.artifacts_root,
        )
        # 实际 hash 以落盘后文件为准
        target = ctx.task_dir / rel_path
        h = compute_artifact_hash(target) if target.exists() else art.hash
        return ArtifactRef(type="file", path=rel_path, hash=h)


__all__ = [
    "BaseAgent",
    "AgentContext",
    "PreconditionFailed",
    "PostconditionFailed",
]
