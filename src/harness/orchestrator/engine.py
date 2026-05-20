"""Orchestrator 引擎：9-Gate 主路径推进器 + Debugger 自愈回路（Phase 2g）。

本模块严守 02a 的"纯路由器"原则：不包含任何 LLM 调用，所有业务动作都由
Agent 产生。Orchestrator 的职责：

1. 启动期 ``bootstrap()`` —— 调用 :func:`harness.contracts.lint.run_lint`，
   lint 失败按需求 1.7 映射退出码。
2. ``submit(requirement_text) -> task_id`` —— 写 ``Task`` 行、落盘 ``requirement.txt``、
   写 ``task_init`` 与 ``gate_enter(G0_Intake)`` 事件。
3. ``run_to_end(task_id)`` —— 按 ``workflow.yaml.forward_edges`` 依序跃迁；
   批准类 Agent 判 FAIL 时旁路调用 Debugger，按 ``rewind_edges`` 回退到指定 Gate。
4. ``resume(task_id)`` —— 从断点 ``current_gate`` 续跑；已 DONE/FAILED 任务幂等跳过，
   RUNNING 任务共用 ``_drive_from`` 驱动循环，并落 ``task_resume`` 事件审计。

Phase 2g 自愈回路策略（方案 A+Y+P+N）：
- 触发范围：仅批准类 Agent（CodeReviewer/SecurityReviewer/QA + Generator 的 G4_LintBuild）
  的 ``status='fail'`` 或 verdict=FAIL；其它异常（Agent 抛错、schema_invalid）仍直接终止。
- 重试上限：每个 Gate 最多被 rewind 1 次（即最多跑 2 遍），超限直接 FAILED。
- rewind 目标：来自 Debugger.metrics[rewind_to]，必须命中 ``workflow.rewind_edges``。
- 反馈注入：Debugger.metrics[feedback_for_next_run] 写入 ``debug_decision`` 事件，
  下一次被重跑的 Agent 通过 ``repo.list_events`` 读取最近一条作为 prompt 补充。
"""
from __future__ import annotations

import hashlib
import json
import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness.agents import (
    AGENT_REGISTRY,
    CONTRACT_FILE_TO_AGENT,
    AgentContext,
    BaseAgent,
)
from harness.contracts.hemcp import (
    AgentResult,
    new_message,
)
from harness.contracts.lint import run_lint
from harness.contracts.loader import DEFAULT_REPO_ROOT, load_all
from harness.contracts.states import (
    AgentStatus,
    SpecRevisionStatus,
    TaskStatus,
    Verdict,
)
from harness.llm.errors import BudgetExceededError
from harness.storage import db as db_mod
from harness.storage import repo
from harness.storage.db import session_scope
from harness.storage.models import Task

logger = logging.getLogger("harness.orchestrator")

APPROVAL_AGENTS = {"Architect", "CodeReviewer", "SecurityReviewer", "QA"}

# Architect 在人工磋商模式下不作为批准类 Agent 处理（其 needs_review 走独立分支）
REVIEW_AGENTS = {"Architect"}

# Phase 2g：允许触发 Debugger 旁路的 Gate（仅代码层失败值得 rewind）
DEBUGGER_ELIGIBLE_GATES = {"G4_LintBuild", "G5_Review", "G6_Security", "G7_Test"}

# 每个 Gate 最多被 rewind 回来重跑的次数（方案 P）
MAX_REWIND_PER_GATE = 1

# C 项：同一 (agent, gate) 的 agent_end state_hash 连续相同达该阈值 → 判定死循环
LOOP_THRESHOLD = 3


class _BudgetExceededSignal(Exception):
    """内部信号：Agent/Debugger 调用中命中预算硬熔断。

    只在 engine 内部使用，用来把 LLM 层的 BudgetExceededError 从
    ``_run_agent_for_stage`` / ``_invoke_debugger`` 抛到 ``_drive_from``，
    让主循环以统一的 BUDGET_EXCEEDED 原因终止任务，而不是走 fatal 分支。
    """

    def __init__(self, used_usd: float, budget_usd: float):
        super().__init__(f"budget exceeded: ${used_usd:.4f} / ${budget_usd:.4f}")
        self.used_usd = used_usd
        self.budget_usd = budget_usd


class OrchestratorError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"[{code}] {message}")


@dataclass
class RunOutcome:
    """``_run_agent_for_stage`` 的结果类型。

    - ``ok``：正常返回，继续下一个 Gate
    - ``fatal``：无法自愈的错误（Agent 抛异常、schema_invalid、未知 Agent 等），
      已在实现内部调过 ``_fail``。调用方应直接 return。
    - ``approvable_fail``：批准类 Agent 给了 verdict=FAIL，或 status='fail'，
      值得路由到 Debugger 试一次。调用方负责把 reason / reason_chain 交给 Debugger。
    - ``clarifying``：Planner 需要用户澄清，流水线暂停等待用户通过
      ``/api/tasks/{task_id}/clarify`` 提交答复。调用方应直接 return，
      任务状态已由 repo 设置为 CLARIFYING。
    - ``reviewing``：Architect 生成 spec 等待用户审阅，流水线暂停等待用户通过
      ``/api/tasks/{task_id}/spec/approve`` 或 ``/api/tasks/{task_id}/spec/feedback``
      提交审阅结果。调用方应直接 return，任务状态已由 repo 设置为 REVIEWING。
    """

    kind: str  # "ok" | "fatal" | "approvable_fail"
    reason: str = ""
    reason_chain: list[str] = field(default_factory=list)


@dataclass
class Orchestrator:
    """9-Gate 主路径编排器。"""

    repo_root: Path = DEFAULT_REPO_ROOT
    artifacts_root: Path | None = None
    _workflow: dict[str, Any] | None = None
    _contracts: dict[str, dict[str, Any]] | None = None

    # ── bootstrap ────────────────────────────────────────────
    def bootstrap(self) -> None:
        """加载契约 + 三步 lint + 初始化 DB。lint 失败按错误码退出。"""
        report = run_lint(self.repo_root)
        if not report.ok:
            sys.stderr.write(report.render() + "\n")
            codes = {issue.code for issue in report.issues}
            if {"MISSING_WORKFLOW", "MISSING_CONTRACT"} & codes:
                raise OrchestratorError(
                    "MISSING_ASSET",
                    "契约资产缺失；执行 make lint-contracts 查看细节",
                )
            raise OrchestratorError(
                "SCHEMA_OR_CROSSREF_FAIL",
                "契约 schema 或交叉引用校验失败",
            )
        loaded = load_all(self.repo_root)
        self._workflow = loaded.workflow
        self._contracts = loaded.contracts
        db_mod.init_db()

    def _ensure_loaded(self) -> None:
        if self._workflow is None or self._contracts is None:
            # 允许在测试或已准备好的 DB 上轻量加载：load_all 不做 lint
            loaded = load_all(self.repo_root)
            self._workflow = loaded.workflow
            self._contracts = loaded.contracts
            db_mod.init_db()

    def _art_root(self) -> Path:
        if self.artifacts_root is not None:
            return Path(self.artifacts_root)
        import os

        env = os.environ.get("HARNESS_ARTIFACTS_ROOT")
        return Path(env) if env else Path("./artifacts")

    # ── submit ───────────────────────────────────────────────
    def submit(self, requirement_text: str, *, title: str = "") -> str:
        """创建 Task 行、写 requirement.txt、写 task_init + gate_enter(G0)。

        返回新建的 ``task_id``（UUIDv7 风格）。
        """
        self._ensure_loaded()
        from harness.contracts.hemcp import make_msg_id

        task_id = make_msg_id()
        repo.create_task(task_id, requirement_text, title=title)

        # G0 阶段的 `requirement.txt` 由 Orchestrator 自己写（不属于 8 Agent）
        repo.write_artifact(
            task_id=task_id,
            rel_path="requirement.txt",
            data=requirement_text.encode("utf-8"),
            owner_agent="Orchestrator",
            root=self._art_root(),
        )
        repo.append_event(task_id, "task_init", gate="G0_Intake")
        repo.append_event(task_id, "gate_enter", gate="G0_Intake")
        repo.update_task_gate(task_id, "G0_Intake")
        return task_id

    # ── run_to_end ───────────────────────────────────────────
    def run_to_end(self, task_id: str) -> None:
        """按 forward_edges 推进任务，支持 Debugger 旁路回退。

        幂等：若任务已处于终态（DONE/FAILED/CLARIFYING），直接返回不做任何事；
        若处于 RUNNING，等价于从 ``current_gate`` 续跑（与 ``resume`` 共用驱动循环）。
        """
        self._ensure_loaded()
        task = repo.get_task(task_id)
        if task is None:
            raise OrchestratorError("TASK_NOT_FOUND", f"task {task_id} 不存在")
        if task.status in ("DONE", "FAILED", "CLARIFYING", "REVIEWING"):
            logger.info("run_to_end: task %s 已是终态/暂停态 %s，跳过", task_id, task.status)
            return
        self._drive_from(task_id, task.current_gate or "G0_Intake")

    # ── resume_after_clarification ───────────────────────────
    def resume_after_clarification(self, task_id: str, answer: str) -> None:
        """用户提交澄清答复后，恢复 CLARIFYING 任务的流水线执行。

        - 将答复写入 Task.clarification_answer
        - 状态从 CLARIFYING 改回 RUNNING
        - 从 G0_Intake 重新驱动（Planner 会读取 clarification_answer 重新生成 taskcard）
        """
        self._ensure_loaded()
        task = repo.get_task(task_id)
        if task is None:
            raise OrchestratorError("TASK_NOT_FOUND", f"task {task_id} 不存在")
        if task.status != TaskStatus.CLARIFYING:
            raise OrchestratorError(
                "INVALID_STATE",
                f"task {task_id} 当前状态为 {task.status}，不是 CLARIFYING",
            )
        # 写入答复并恢复 RUNNING
        repo.set_clarification_answer(task_id, answer)
        repo.append_event(
            task_id,
            "clarification_received",
            gate="G0_Intake",
            payload={"answer_length": len(answer)},
        )
        repo.update_task_gate(task_id, "G0_Intake")
        self._drive_from(task_id, "G0_Intake")

    # ── resume_after_spec_review ─────────────────────────────
    def resume_after_spec_review(self, task_id: str, *, approved: bool, feedback: str = "") -> None:
        """用户完成 spec 审阅后，恢复 REVIEWING 任务的流水线执行。

        - approved=True：用户确认通过，流水线继续推进到下一个 Gate
        - approved=False：用户提交修改意见，Architect 需要根据反馈重新生成 spec
        """
        self._ensure_loaded()
        task = repo.get_task(task_id)
        if task is None:
            raise OrchestratorError("TASK_NOT_FOUND", f"task {task_id} 不存在")
        if task.status != TaskStatus.REVIEWING:
            raise OrchestratorError(
                "INVALID_STATE",
                f"task {task_id} 当前状态为 {task.status}，不是 REVIEWING",
            )

        if approved:
            # 用户确认通过：标记 spec revision 为 approved，流水线继续推进
            repo.approve_spec_revision(task_id)
            repo.append_event(
                task_id,
                "spec_approved",
                gate="G2_Arch",
                payload={"action": "approved"},
            )
            # 恢复为 RUNNING 并从 G2_Arch 的下游继续推进（即 G3_Gen）
            repo.finalize_task(task_id, TaskStatus.RUNNING)
            repo.update_task_gate(task_id, "G2_Arch")
            self._drive_from_next(task_id, "G2_Arch")
        else:
            # 用户提交修改意见：记录反馈，重新调度 Architect
            repo.submit_spec_feedback(task_id, feedback)
            repo.append_event(
                task_id,
                "spec_feedback_received",
                gate="G2_Arch",
                payload={"feedback_length": len(feedback)},
            )
            # 恢复为 RUNNING 并重跑 G2_Arch（Architect 会读取 spec_feedback）
            repo.finalize_task(task_id, TaskStatus.RUNNING)
            repo.update_task_gate(task_id, "G2_Arch")
            self._drive_from(task_id, "G2_Arch")

    def _drive_from_next(self, task_id: str, current_gate: str) -> None:
        """从 current_gate 的下一个 forward edge 开始推进（跳过 current_gate 本身）。"""
        assert self._workflow is not None
        edges = self._workflow.get("forward_edges") or []
        forward_map: dict[str, str] = {}
        for e in edges:
            if isinstance(e, dict):
                forward_map[e["from"]] = e["to"]
        next_gate = forward_map.get(current_gate)
        if next_gate is None:
            self._fail(task_id, f"NO_FORWARD_EDGE_FROM:{current_gate}")
            return
        repo.append_event(task_id, "gate_exit", gate=current_gate)
        self._drive_from(task_id, next_gate)

    # ── resume ───────────────────────────────────────────────
    def resume(self, task_id: str) -> None:
        """从断点 ``current_gate`` 续跑。

        - 任务必须存在，否则 TASK_NOT_FOUND
        - 已是 DONE/FAILED/CLARIFYING 的任务直接返回（幂等；避免误触重跑）
        - 若当前 Gate 已经是 G8_Deliver 但 status 还不是 DONE（极少见的错位），
          直接补 task_final + finalize 为 DONE
        - 落一条 ``task_resume`` 事件便于审计
        """
        self._ensure_loaded()
        task = repo.get_task(task_id)
        if task is None:
            raise OrchestratorError("TASK_NOT_FOUND", f"task {task_id} 不存在")
        if task.status in ("DONE", "FAILED", "CLARIFYING", "REVIEWING"):
            logger.info("resume: task %s 已是终态/暂停态 %s，跳过", task_id, task.status)
            return
        current_gate = task.current_gate or "G0_Intake"
        repo.append_event(
            task_id,
            "task_resume",
            gate=current_gate,
            payload={"from_gate": current_gate, "status": task.status},
        )
        if current_gate == "G8_Deliver":
            # G8 已到但未 finalize（异常中断场景）——补一条 task_final 收尾
            repo.append_event(task_id, "gate_exit", gate="G8_Deliver")
            repo.append_event(
                task_id, "task_final", gate="G8_Deliver", payload={"status": TaskStatus.DONE.value}
            )
            repo.finalize_task(task_id, TaskStatus.DONE)
            return
        self._drive_from(task_id, current_gate)

    # ── 主驱动循环（run_to_end / resume 共用） ────────────────
    def _drive_from(self, task_id: str, start_gate: str) -> None:
        """从 ``start_gate`` 开始推进，直到达成 G8_Deliver 或任务被 _fail。

        容错：
        - Agent 抛 BudgetExceededError → 终止为 BUDGET_EXCEEDED
        - 同一 (agent,gate) 的 agent_end state_hash 连续 ``LOOP_THRESHOLD`` 次相同
          → 疑似死循环，终止为 LOOP_DETECTED
        """
        assert self._workflow is not None and self._contracts is not None

        stages = {s["id"]: s for s in self._workflow.get("stages") or []}
        edges = self._workflow.get("forward_edges") or []
        rewind_edges = self._workflow.get("rewind_edges") or []
        rewind_whitelist: dict[str, set[str]] = {}
        for e in rewind_edges:
            if isinstance(e, dict):
                rewind_whitelist.setdefault(e.get("from", ""), set()).add(e.get("to", ""))

        forward_map: dict[str, str] = {}
        for e in edges:
            if isinstance(e, dict):
                forward_map[e["from"]] = e["to"]

        rewind_counts: dict[str, int] = {}
        current = start_gate
        # start_gate != G0_Intake 时视为"续跑"：第一步直接重跑 start_gate 本身，
        # 而不是它的 forward 下游，以承接 rewind/resume 语义
        pending_gate: str | None = start_gate if start_gate != "G0_Intake" else None
        MAX_STEPS = 80
        steps = 0

        while current != "G8_Deliver":
            steps += 1
            if steps > MAX_STEPS:
                self._fail(task_id, f"MAX_STEPS_EXCEEDED:{steps}")
                return

            if pending_gate is not None:
                next_gate = pending_gate
                pending_gate = None
                # pending 场景下 current 可能还是失败 gate 本身，不重复写 gate_exit
                same_gate_restart = next_gate == current
            else:
                next_gate = forward_map.get(current)
                if next_gate is None:
                    self._fail(task_id, f"NO_FORWARD_EDGE_FROM:{current}")
                    return
                same_gate_restart = False

            # 1. 退出当前 gate（续跑/重跑同 gate 时跳过，避免重复事件）
            if not same_gate_restart:
                repo.append_event(task_id, "gate_exit", gate=current)
            # 2. 进入下个 gate
            repo.append_event(task_id, "gate_enter", gate=next_gate)
            repo.update_task_gate(task_id, next_gate)
            # 3. 调度 agent
            stage = stages.get(next_gate)
            if stage is None:
                self._fail(task_id, f"UNKNOWN_STAGE:{next_gate}")
                return
            agent_name = stage.get("default_owner")
            try:
                outcome = self._run_agent_for_stage(task_id, agent_name, next_gate)
            except _BudgetExceededSignal as sig:
                # BudgetExceededError 已在 _run_agent_for_stage 包装成信号抛出
                self._fail(
                    task_id,
                    f"BUDGET_EXCEEDED:{agent_name}@{next_gate} "
                    f"used=${sig.used_usd:.4f}/budget=${sig.budget_usd:.4f}",
                )
                return

            # state_hash 连续相同检测：Agent 什么都没做就返回 ok，疑似死循环
            if outcome.kind == "ok" and self._detect_stuck_state(task_id, agent_name, next_gate):
                self._fail(
                    task_id,
                    f"LOOP_DETECTED:{agent_name}@{next_gate} "
                    f"state_hash repeated ≥{LOOP_THRESHOLD} times",
                )
                return

            if outcome.kind == "ok":
                current = next_gate
                continue

            if outcome.kind == "fatal":
                return

            # outcome.kind == "clarifying" —— Planner 需要用户澄清，暂停流水线
            if outcome.kind == "clarifying":
                return

            # outcome.kind == "reviewing" —— Architect 生成 spec 等待用户审阅
            if outcome.kind == "reviewing":
                return

            # outcome.kind == "approvable_fail" —— 尝试触发 Debugger 自愈
            if next_gate not in DEBUGGER_ELIGIBLE_GATES:
                self._fail(task_id, f"AGENT_FAIL:{agent_name} @ {next_gate}（不在可自愈 Gate 白名单）")
                return

            allowed = rewind_whitelist.get(next_gate) or set()
            if not allowed:
                self._fail(task_id, f"NO_REWIND_EDGE_FOR:{next_gate}")
                return

            try:
                decision = self._invoke_debugger(
                    task_id=task_id,
                    failed_gate=next_gate,
                    failed_agent=agent_name,
                    failure_reason=outcome.reason or "FAIL",
                    reason_chain=outcome.reason_chain,
                    attempts_so_far=rewind_counts.get(next_gate, 0),
                )
            except _BudgetExceededSignal as sig:
                self._fail(
                    task_id,
                    f"BUDGET_EXCEEDED:Debugger@{next_gate} "
                    f"used=${sig.used_usd:.4f}/budget=${sig.budget_usd:.4f}",
                )
                return

            if decision is None:
                self._fail(task_id, f"DEBUGGER_UNAVAILABLE:{next_gate}")
                return

            rewind_to = decision.get("rewind_to", "")
            if rewind_to not in allowed:
                self._fail(
                    task_id,
                    f"ILLEGAL_REWIND:{next_gate}->{rewind_to} not in {sorted(allowed)}",
                )
                return

            attempts = rewind_counts.get(next_gate, 0)
            if attempts >= MAX_REWIND_PER_GATE:
                self._fail(
                    task_id,
                    f"REWIND_EXHAUSTED:{next_gate} attempts={attempts} limit={MAX_REWIND_PER_GATE}",
                )
                return
            rewind_counts[next_gate] = attempts + 1

            repo.append_event(
                task_id,
                "debug_decision",
                gate=next_gate,
                agent="Debugger",
                payload={
                    "failed_gate": next_gate,
                    "failed_agent": agent_name,
                    "rewind_to": rewind_to,
                    "feedback_for_next_run": decision.get("feedback_for_next_run", ""),
                    "root_cause": decision.get("root_cause", ""),
                    "confidence": decision.get("confidence", 0.0),
                    "attempts_so_far": attempts + 1,
                },
            )
            repo.append_event(
                task_id,
                "rewind",
                gate=next_gate,
                payload={"to": rewind_to, "attempts": attempts + 1},
            )
            repo.append_event(task_id, "gate_exit", gate=next_gate)
            repo.update_task_gate(task_id, rewind_to)
            current = rewind_to
            pending_gate = rewind_to

        # 流转到 G8_Deliver，标记完成
        repo.append_event(task_id, "gate_exit", gate="G8_Deliver")
        repo.append_event(task_id, "task_final", gate="G8_Deliver", payload={"status": TaskStatus.DONE.value})
        repo.finalize_task(task_id, TaskStatus.DONE)

    # ── state_hash 连续相同检测（C 项）──────────────────────
    def _detect_stuck_state(self, task_id: str, agent_name: str, gate: str) -> bool:
        """若同 (agent, gate) 的最近 ``LOOP_THRESHOLD`` 次 agent_end 的 state_hash
        完全相同 → 返回 True（疑似死循环）。不足次数时返回 False。
        """
        events = repo.list_events(task_id)
        hashes: list[str] = []
        for ev in reversed(events):
            if ev.kind != "agent_end" or ev.agent != agent_name or ev.gate != gate:
                continue
            if ev.state_hash is None:
                continue
            hashes.append(ev.state_hash)
            if len(hashes) >= LOOP_THRESHOLD:
                break
        if len(hashes) < LOOP_THRESHOLD:
            return False
        return len(set(hashes)) == 1

    # ── Debugger 旁路（Phase 2g） ────────────────────────
    def _invoke_debugger(
        self,
        *,
        task_id: str,
        failed_gate: str,
        failed_agent: str,
        failure_reason: str,
        reason_chain: list[str],
        attempts_so_far: int,
    ) -> dict[str, Any] | None:
        """旁路调用 Debugger 一次，返回其 metrics（含 rewind_to / feedback）。

        失败时返回 None，上层按 DEBUGGER_UNAVAILABLE 终止。
        """
        assert self._contracts is not None
        debug_contract_key = self._contract_key_of("Debugger")
        if debug_contract_key is None:
            logger.error("Debugger 合约缺失，无法触发自愈")
            return None
        contract = self._contracts[debug_contract_key]
        agent_cls = AGENT_REGISTRY.get("Debugger")
        if agent_cls is None:
            logger.error("Debugger Agent 未注册，无法触发自愈")
            return None
        agent: BaseAgent = agent_cls(contract)

        # Debugger 的 ctx.gate 就是失败 Gate（方便审计）
        ctx = AgentContext(
            task_id=task_id,
            gate=failed_gate,
            artifacts_root=self._art_root(),
            contract=contract,
        )
        payload: dict[str, Any] = {
            "task_id": task_id,
            "failed_gate": failed_gate,
            "failed_agent": failed_agent,
            "failure_reason": failure_reason,
            "reason_chain": list(reason_chain or []),
            "attempts_so_far": attempts_so_far,
        }
        msg = new_message(
            from_="Orchestrator",
            to="Debugger",
            gate=failed_gate,
            intent="debug",
            payload=payload,
        )
        try:
            repo.append_message(
                msg_id=msg.msg_id,
                task_id=task_id,
                trace_id=msg.trace_id,
                parent_msg_id=msg.parent_msg_id,
                from_agent="Orchestrator",
                to_agent="Debugger",
                gate=failed_gate,
                intent=msg.intent,
                payload=msg.payload,
                signature=msg.signature,
            )
        except Exception as exc:  # pragma: no cover
            logger.warning("debugger append_message 失败：%s", exc)

        state_hash_pre = self._compute_state_hash(task_id)
        repo.append_event(
            task_id,
            "agent_start",
            gate=failed_gate,
            agent="Debugger",
            msg_id=msg.msg_id,
            state_hash=state_hash_pre,
        )
        try:
            result: AgentResult = agent.run(msg, ctx)
        except BudgetExceededError as be:
            logger.error("Debugger 因预算击穿而中断")
            repo.append_event(
                task_id,
                "agent_end",
                gate=failed_gate,
                agent="Debugger",
                msg_id=msg.msg_id,
                payload={
                    "status": "budget_exceeded",
                    "used_usd": be.used_usd,
                    "budget_usd": be.budget_usd,
                },
            )
            raise _BudgetExceededSignal(be.used_usd, be.budget_usd) from be
        except Exception as exc:
            logger.exception("Debugger 抛出异常")
            repo.append_event(
                task_id,
                "agent_end",
                gate=failed_gate,
                agent="Debugger",
                msg_id=msg.msg_id,
                payload={"status": "error", "error": str(exc)},
            )
            return None

        state_hash_post = self._compute_state_hash(task_id)
        repo.append_event(
            task_id,
            "agent_end",
            gate=failed_gate,
            agent="Debugger",
            msg_id=msg.msg_id,
            state_hash=state_hash_post,
            payload={
                "status": result.status,
                "artifacts": [a.model_dump() for a in result.artifacts],
                "reason_chain": result.reason_chain,
                "metrics": result.metrics,
            },
        )
        if result.status != AgentStatus.OK:
            return None
        return dict(result.metrics or {})

    # ── 内部：调度单个 Agent ─────────────────────────────────
    def _run_agent_for_stage(
        self, task_id: str, agent_name: str, gate: str
    ) -> RunOutcome:
        """调度指定 Gate 的默认 Agent；返回 RunOutcome 供主循环决定走/停/回退。"""
        assert self._contracts is not None

        contract_key = self._contract_key_of(agent_name)
        if contract_key is None:
            self._fail(task_id, f"NO_CONTRACT_FOR_AGENT:{agent_name}")
            return RunOutcome(kind="fatal", reason=f"NO_CONTRACT_FOR_AGENT:{agent_name}")
        contract = self._contracts[contract_key]
        agent_cls = AGENT_REGISTRY.get(agent_name)
        if agent_cls is None:
            self._fail(task_id, f"UNKNOWN_AGENT:{agent_name}")
            return RunOutcome(kind="fatal", reason=f"UNKNOWN_AGENT:{agent_name}")
        agent: BaseAgent = agent_cls(contract)

        ctx = AgentContext(
            task_id=task_id,
            gate=gate,
            artifacts_root=self._art_root(),
            contract=contract,
        )

        # 注入 requirement / title / clarification_answer 到 payload，供 Agent 的 _act_llm 使用
        payload: dict[str, Any] = {"task_id": task_id}
        try:
            with session_scope() as s:
                task_row = s.get(Task, task_id)
                if task_row is not None:
                    payload["requirement"] = task_row.requirement or ""
                    payload["title"] = task_row.title or ""
                    # 有澄清答复时注入，供 Planner 重跑时使用
                    if task_row.clarification_answer:
                        payload["clarification_answer"] = task_row.clarification_answer
        except Exception as exc:  # pragma: no cover —— 读 Task 失败不阻塞
            logger.warning("读取 Task 以补充 payload 失败：%s", exc)

        # Phase 2g：若本任务刚经历过 Debugger 决策，把最近一次 debug_feedback 注入 payload
        try:
            debug_feedback = self._latest_debug_feedback(task_id)
            if debug_feedback:
                payload["debug_feedback"] = debug_feedback
        except Exception as exc:  # pragma: no cover
            logger.warning("注入 debug_feedback 失败：%s", exc)

        # 人工磋商：若 Architect 需要重跑，注入最新的用户反馈到 payload
        if agent_name == "Architect":
            try:
                latest_rev = repo.get_latest_spec_revision(task_id)
                if latest_rev and latest_rev.status == SpecRevisionStatus.REVISION_REQUESTED and latest_rev.feedback:
                    payload["spec_feedback"] = latest_rev.feedback
            except Exception as exc:  # pragma: no cover
                logger.warning("注入 spec_feedback 失败：%s", exc)

        msg = new_message(
            from_="Orchestrator",
            to=agent_name,  # type: ignore[arg-type]
            gate=gate,
            intent="run",
            payload=payload,
        )
        # 入库消息（便于审计）
        try:
            repo.append_message(
                msg_id=msg.msg_id,
                task_id=task_id,
                trace_id=msg.trace_id,
                parent_msg_id=msg.parent_msg_id,
                from_agent="Orchestrator",
                to_agent=agent_name,
                gate=gate,
                intent=msg.intent,
                payload=msg.payload,
                signature=msg.signature,
            )
        except Exception as exc:  # pragma: no cover —— 审计失败不阻塞主路径
            logger.warning("append_message 失败：%s", exc)

        state_hash_pre = self._compute_state_hash(task_id)
        repo.append_event(
            task_id,
            "agent_start",
            gate=gate,
            agent=agent_name,
            msg_id=msg.msg_id,
            state_hash=state_hash_pre,
        )

        try:
            result: AgentResult = agent.run(msg, ctx)
        except BudgetExceededError as be:
            logger.error("Agent %s 因预算击穿而中断", agent_name)
            repo.append_event(
                task_id,
                "agent_end",
                gate=gate,
                agent=agent_name,
                msg_id=msg.msg_id,
                payload={
                    "status": "budget_exceeded",
                    "used_usd": be.used_usd,
                    "budget_usd": be.budget_usd,
                },
            )
            # 不走 _fail：交给 _drive_from 统一处理成 BUDGET_EXCEEDED
            raise _BudgetExceededSignal(be.used_usd, be.budget_usd) from be
        except Exception as exc:
            logger.exception("Agent %s 抛出异常", agent_name)
            repo.append_event(
                task_id,
                "agent_end",
                gate=gate,
                agent=agent_name,
                msg_id=msg.msg_id,
                payload={"status": "error", "error": str(exc)},
            )
            self._fail(task_id, f"AGENT_EXCEPTION:{agent_name}: {exc}")
            return RunOutcome(kind="fatal", reason=f"AGENT_EXCEPTION:{agent_name}")

        # 批准类 Agent 必须给 verdict
        if agent_name in APPROVAL_AGENTS and result.verdict is None:
            repo.append_event(
                task_id,
                "agent_end",
                gate=gate,
                agent=agent_name,
                msg_id=msg.msg_id,
                payload={"status": "schema_invalid"},
            )
            self._fail(task_id, f"SCHEMA_INVALID:{agent_name} 缺 verdict")
            return RunOutcome(kind="fatal", reason=f"SCHEMA_INVALID:{agent_name}")

        state_hash_post = self._compute_state_hash(task_id)
        repo.append_event(
            task_id,
            "agent_end",
            gate=gate,
            agent=agent_name,
            msg_id=msg.msg_id,
            state_hash=state_hash_post,
            payload={
                "status": result.status,
                "verdict": result.verdict,
                "artifacts": [a.model_dump() for a in result.artifacts],
                "reason_chain": result.reason_chain,
                "metrics": result.metrics,
            },
        )

        # —— needs_clarification：Planner 需要用户澄清，暂停流水线 ——
        if result.status == AgentStatus.NEEDS_CLARIFICATION:
            questions_raw = ""
            # 从落盘的 clarification_request.json 读取问题列表
            try:
                art_path = self._art_root() / task_id / "clarification_request.json"
                if art_path.exists():
                    questions_raw = art_path.read_text(encoding="utf-8")
            except Exception:
                pass
            repo.set_clarification_questions(task_id, questions_raw)
            repo.append_event(
                task_id,
                "clarification_needed",
                gate=gate,
                agent=agent_name,
                payload={"questions_json": questions_raw},
            )
            logger.info("task %s 进入 CLARIFYING 状态，等待用户澄清", task_id)
            return RunOutcome(kind="clarifying", reason="NEEDS_CLARIFICATION")

        # —— needs_review：Architect 生成 spec 等待用户审阅，暂停流水线 ——
        if result.status == AgentStatus.NEEDS_REVIEW:
            repo.set_task_reviewing(task_id)
            repo.append_event(
                task_id,
                "spec_review_needed",
                gate=gate,
                agent=agent_name,
                payload={"message": "规格文档已生成，等待用户审阅确认"},
            )
            logger.info("task %s 进入 REVIEWING 状态，等待用户审阅 spec", task_id)
            return RunOutcome(kind="reviewing", reason="NEEDS_REVIEW")

        # —— Phase 2g：区分 fatal vs approvable_fail ——
        # 批准类 Agent 的 verdict=FAIL → approvable_fail（可触发 Debugger）
        if agent_name in APPROVAL_AGENTS and result.verdict == Verdict.FAIL:
            return RunOutcome(
                kind="approvable_fail",
                reason=f"VERDICT_FAIL:{agent_name}",
                reason_chain=list(result.reason_chain or []),
            )
        # status='fail' → 视为 approvable_fail，仅当该 Gate 在可自愈白名单里
        if result.status != AgentStatus.OK:
            if gate in DEBUGGER_ELIGIBLE_GATES:
                return RunOutcome(
                    kind="approvable_fail",
                    reason=f"AGENT_FAIL:{agent_name}",
                    reason_chain=list(result.reason_chain or []),
                )
            # 其它 Gate（G1/G2/G3）status='fail' 视为 fatal
            self._fail(task_id, f"AGENT_FAIL:{agent_name}")
            return RunOutcome(kind="fatal", reason=f"AGENT_FAIL:{agent_name}")

        return RunOutcome(kind="ok")

    # ── Phase 2g：读最近一次 debug_decision 事件中的 feedback ──
    def _latest_debug_feedback(self, task_id: str) -> dict[str, Any] | None:
        """返回最近一次 ``debug_decision`` 事件 payload 的副本；无则返回 None。"""
        events = repo.list_events(task_id)
        for ev in reversed(events):
            if ev.kind == "debug_decision":
                p = dict(ev.payload or {})
                # 只保留下游 Agent 会用到的字段
                return {
                    "failed_gate": p.get("failed_gate", ""),
                    "failed_agent": p.get("failed_agent", ""),
                    "root_cause": p.get("root_cause", ""),
                    "feedback_for_next_run": p.get("feedback_for_next_run", ""),
                    "attempts_so_far": p.get("attempts_so_far", 0),
                }
        return None

    def _contract_key_of(self, agent_name: str) -> str | None:
        for file_key, name in CONTRACT_FILE_TO_AGENT.items():
            if name == agent_name:
                return file_key
        return None

    def _compute_state_hash(self, task_id: str) -> str:
        task = repo.get_task(task_id)
        hashes = repo.artifact_hashes(task_id)
        payload = f"{task_id}|{task.current_gate if task else ''}|" + "|".join(hashes)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _fail(self, task_id: str, reason: str) -> None:
        repo.append_event(
            task_id,
            "task_final",
            payload={"status": TaskStatus.FAILED.value, "reason": reason},
        )
        repo.finalize_task(task_id, TaskStatus.FAILED)
        logger.error("任务 %s 终止: %s", task_id, reason)


__all__ = [
    "Orchestrator",
    "OrchestratorError",
    "RunOutcome",
    "APPROVAL_AGENTS",
    "DEBUGGER_ELIGIBLE_GATES",
    "MAX_REWIND_PER_GATE",
    "LOOP_THRESHOLD",
]
