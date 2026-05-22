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
import shutil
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
    IllegalTaskTransition,
)
from harness.llm.errors import BudgetExceededError
from harness.orchestrator.recovery import (
    FailureCategory,
    RecoveryConfig,
    classify_failure,
    load_recovery_config,
)
from harness.sandbox import (
    FailureClass as SandboxFailureClass,
    RuntimeReport,
    run_sandbox_for_task,
)
from harness.storage import db as db_mod
from harness.storage import repo
from harness.storage.db import session_scope
from harness.storage.models import Task

logger = logging.getLogger("harness.orchestrator")

APPROVAL_AGENTS = {"Architect", "CodeReviewer", "SecurityReviewer", "QA"}

# Architect 在人工磋商模式下不作为批准类 Agent 处理（其 needs_review 走独立分支）
REVIEW_AGENTS = {"Architect"}

# Phase 2g：允许触发 Debugger 旁路的 Gate（仅代码层失败值得 rewind）
DEBUGGER_ELIGIBLE_GATES = {"G4_LintBuild", "G5_Review", "G6_Security", "G7_Test", "G7_5_Sandbox"}

# 每个 Gate 最多被 rewind 回来重跑的次数（方案 P）。
# **注意**：这是 fallback 默认值；实际生效的取值优先来自
# ``config/models.yaml`` 的 ``recovery.max_rewind_per_gate``，
# 也可通过 env ``HARNESS_MAX_REWIND_PER_GATE`` 临时覆盖。
MAX_REWIND_PER_GATE = 3

# C 项：同一 (agent, gate) 的 agent_end state_hash 连续相同达该阈值 → 判定死循环
LOOP_THRESHOLD = 3

# B1 修复：rewind 到指定 Gate 时需要清理的工作区"目录"（避免上一轮残留产物影响 Reviewer 复扫）
# Phase 3 改造（diff/patch 模式）：
#   原本 rewind_to=G3_Gen 时会一次性 rmtree src/ + tests/，让 Generator 全量重写。
#   这种做法 token 成本翻倍，且可能把上一轮已经正确的文件改坏。
#   现在 G3_Gen 不再清空源码目录——Generator 通过 op=keep/modify/add/delete 做最小变更。
#   G2_Arch 仍然清空：架构层面 rewind 通常意味着技术栈/目录布局都要重做，沿用旧文件反而危险。
# key = rewind_to 目标 Gate；value = 相对 ``artifacts/<task_id>/`` 的目录列表
# 注意：不要清 spec.md/interfaces.yaml/impl_plan.md 等上游契约（rewind 不会回到那一段）
REWIND_CLEAN_DIRS: dict[str, tuple[str, ...]] = {
    # G3_Gen: ()  —— Phase 3 起不再清空 src/tests，由 Generator 增量改
    "G2_Arch": ("src", "tests"),  # 回到 Arch 时同样清掉所有实现产物
}

# Bug ③ 修复（审计断层）：rewind 到指定 Gate 时还要清掉"上一轮的下游报告文件"。
# 例如 rewind_to=G3_Gen 时，G4/G5/G6/G7/G8 阶段产出的报告就成了陈年判定，
# 必须删掉，否则 src/ 已清但 review_report.md 还在 → 形成"审计断层"。
# 与 REWIND_CLEAN_DIRS 区分：那是 rmtree 整目录；这里是 unlink 单个文件。
REWIND_CLEAN_FILES: dict[str, tuple[str, ...]] = {
    "G3_Gen": (
        "build_report.json",         # G4_LintBuild
        "review_report.md",          # G5_Review
        "review_report_security.md", # G6_Security
        "test_report.md",            # G7_Test
        "coverage_report.json",      # G7_Test
        "runtime.json",              # G7_5_Sandbox
        "runtime_log.txt",           # G7_5_Sandbox
        "delivery_report.md",        # G8_Deliver（一般不会出现，但保险）
        # 注意：debug_report.md **不**放进来——它是当前 rewind 的决策依据，
        # 必须保留到任务终结，下一次 Debugger 决策会自动覆写它。
    ),
    "G2_Arch": (
        "build_report.json",
        "review_report.md",
        "review_report_security.md",
        "test_report.md",
        "coverage_report.json",
        "runtime.json",
        "runtime_log.txt",
        "delivery_report.md",
        # Arch 自身的产物允许保留，由下一轮 Architect 决定是否覆写
    ),
}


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

    # ── 自动重试状态（per-task） ───────────────────────────────
    # 仅在单次 _drive_with_auto_retry 生命周期内有效；任务退出主循环后会被清理。
    _auto_retry_attempts: dict[str, int] = field(default_factory=dict)
    _pending_auto_retry: dict[str, dict[str, Any]] = field(default_factory=dict)

    # ── recovery 配置缓存（每个 Orchestrator 实例缓存一次） ────
    _recovery_cache: RecoveryConfig | None = None

    def _recovery_config(self) -> RecoveryConfig:
        """获取最新生效的 recovery 配置（含 env 覆盖）。"""
        if self._recovery_cache is None:
            self._recovery_cache = load_recovery_config(self.repo_root)
        return self._recovery_cache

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

    def _cleanup_workspace_for_rewind(
        self, task_id: str, rewind_to: str
    ) -> tuple[list[str], list[str]]:
        """B1/Bug③ 修复：rewind 前清空目标 Gate 关心的工作区目录与陈旧报告文件。

        例如 ``rewind_to == "G3_Gen"`` 时：
        - 清空 ``artifacts/<task_id>/src/`` 与 ``tests/`` 目录（防止旧产物残留）
        - 删除 ``review_report.md`` / ``test_report.md`` 等上一轮下游报告
          （否则 src 已清但报告还在 → "审计断层"）

        Returns:
            ``(cleaned_dirs, cleaned_files)`` —— 实际被清理的相对目录与文件列表，
            两份均用于 ``rewind_cleanup`` 事件的审计载荷。
        """
        task_dir = self._art_root() / task_id
        cleaned_dirs: list[str] = []
        cleaned_files: list[str] = []

        # 1) 整目录 rmtree
        for rel in REWIND_CLEAN_DIRS.get(rewind_to, ()):
            target = task_dir / rel
            if not target.exists():
                continue
            try:
                shutil.rmtree(target)
                cleaned_dirs.append(rel)
            except OSError as exc:  # pragma: no cover - 文件系统异常仅审计不阻断
                logger.warning(
                    "rewind cleanup dir failed: task=%s dir=%s err=%s",
                    task_id, rel, exc,
                )

        # 2) 陈旧报告文件 unlink
        for rel in REWIND_CLEAN_FILES.get(rewind_to, ()):
            target = task_dir / rel
            if not target.exists() or not target.is_file():
                continue
            try:
                target.unlink()
                cleaned_files.append(rel)
            except OSError as exc:  # pragma: no cover
                logger.warning(
                    "rewind cleanup file failed: task=%s file=%s err=%s",
                    task_id, rel, exc,
                )

        return cleaned_dirs, cleaned_files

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
        if task.status in ("DONE", "FAILED", "CLARIFYING", "REVIEWING", "RECOVERABLE_FAILED"):
            logger.info("run_to_end: task %s 已是终态/暂停态 %s，跳过", task_id, task.status)
            return
        self._drive(task_id, task.current_gate or "G0_Intake")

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
        self._drive(task_id, "G0_Intake")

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
            self._drive(task_id, "G2_Arch")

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
        self._drive(task_id, next_gate)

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
        if task.status in ("DONE", "FAILED", "CLARIFYING", "REVIEWING", "RECOVERABLE_FAILED"):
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
        self._drive(task_id, current_gate)

    # ── 人工干预：从 RECOVERABLE_FAILED 重试 ────────────────────
    def retry_task(self, task_id: str, *, feedback: str = "") -> None:
        """从 RECOVERABLE_FAILED 状态重新驱动任务。

        幂等保护：状态非 RECOVERABLE_FAILED 时抛 INVALID_STATE，由 web 层转 409。

        副作用
        ------
        - 重置该任务的"自动重试计数"，给用户一次完整新机会
        - 落 ``task_retry`` 审计事件，含 attempt_id / feedback 长度
        - 若提供反馈文本，落 ``user_retry_feedback`` 事件供下次 Agent 读取
        - 状态切回 RUNNING，从 ``current_gate`` 重新驱动
        """
        self._ensure_loaded()
        cfg = self._recovery_config()
        if not cfg.manual_intervention.enabled:
            raise OrchestratorError(
                "MANUAL_RETRY_DISABLED",
                "人工干预开关未启用，无法手动重试",
            )

        task = repo.get_task(task_id)
        if task is None:
            raise OrchestratorError("TASK_NOT_FOUND", f"task {task_id} 不存在")
        if task.status != TaskStatus.RECOVERABLE_FAILED:
            raise OrchestratorError(
                "INVALID_STATE",
                f"task {task_id} 当前状态为 {task.status}，不是 RECOVERABLE_FAILED",
            )

        # 反馈长度校验（安全性）
        feedback = (feedback or "").strip()
        if len(feedback) > cfg.manual_intervention.feedback_max_chars:
            raise OrchestratorError(
                "FEEDBACK_TOO_LONG",
                f"反馈文本超过上限 {cfg.manual_intervention.feedback_max_chars} 字符",
            )

        current_gate = task.current_gate or "G0_Intake"

        # Bug1 修复：兼容老任务的 must_read 缺失场景。
        # 当 contract 在新版本里新增了 must_read 项（例如 C2 引入 impl_plan.md），
        # 历史 RECOVERABLE_FAILED 任务的 task_dir 里可能没有该 artifact；
        # 直接从 current_gate 重跑会立刻 PreconditionFailed → 反复 AGENT_EXCEPTION
        # → 自动重试 N 次仍失败 → 又转 RECOVERABLE_FAILED → 死循环。
        # 这里在重跑前回退到能产出缺失 artifact 的最早 Gate，让该上游
        # Agent 重新生成所需契约后再向下游推进。
        rewound_gate, missing_arts = self._resolve_retry_gate(task_id, current_gate)
        if rewound_gate != current_gate:
            logger.warning(
                "task %s manual retry：检测到下游 must_read 缺失 %s，"
                "回退 retry 起点 %s → %s",
                task_id, missing_arts, current_gate, rewound_gate,
            )
            repo.update_task_gate(task_id, rewound_gate)
            current_gate = rewound_gate

        attempt_id = hashlib.sha256(
            f"{task_id}|{current_gate}|{task.updated_at}".encode("utf-8")
        ).hexdigest()[:16]

        # 幂等：清空自动重试残留（理论上 RECOVERABLE_FAILED 时已经清空过）
        self._auto_retry_attempts.pop(task_id, None)
        self._pending_auto_retry.pop(task_id, None)

        # 落审计事件
        repo.append_event(
            task_id,
            "task_retry",
            gate=current_gate,
            payload={
                "attempt_id": attempt_id,
                "from_gate": current_gate,
                "feedback_length": len(feedback),
                "trigger": "manual",
                "rewound_from_missing_must_read": missing_arts or None,
            },
        )
        if feedback:
            # 落入 debug_decision 风格事件，便于下次重跑的 Agent 通过
            # repo.list_events 读取最近一条作为 prompt 补充
            repo.append_event(
                task_id,
                "debug_decision",
                gate=current_gate,
                agent="User",
                payload={
                    "failed_gate": current_gate,
                    "failed_agent": "User",
                    "rewind_to": current_gate,
                    "feedback_for_next_run": feedback,
                    "root_cause": "user_retry_feedback",
                    "confidence": 1.0,
                    "attempts_so_far": 0,
                    "trigger": "manual_retry",
                },
            )

        # 状态切回 RUNNING（走专用入口，校验 RECOVERABLE_FAILED → RUNNING 转移）
        repo.set_task_running_for_retry(task_id)
        # 从 current_gate 重跑
        self._drive(task_id, current_gate)

    # ── 人工干预：放弃 RECOVERABLE_FAILED 任务 ──────────────────
    def abandon_task(self, task_id: str, *, reason: str = "user_abandoned") -> None:
        """用户放弃 RECOVERABLE_FAILED 任务，将其转入 FAILED 终态。"""
        self._ensure_loaded()
        task = repo.get_task(task_id)
        if task is None:
            raise OrchestratorError("TASK_NOT_FOUND", f"task {task_id} 不存在")
        if task.status != TaskStatus.RECOVERABLE_FAILED:
            raise OrchestratorError(
                "INVALID_STATE",
                f"task {task_id} 当前状态为 {task.status}，不是 RECOVERABLE_FAILED",
            )
        repo.append_event(
            task_id,
            "task_final",
            payload={
                "status": TaskStatus.FAILED.value,
                "reason": f"USER_ABANDONED:{reason}",
                "category": FailureCategory.FATAL.value,
                "recoverable": False,
                "trigger": "manual_abandon",
            },
        )
        repo.finalize_task(task_id, TaskStatus.FAILED)
        logger.info("task %s 被用户放弃 (reason=%s)", task_id, reason)

    # ── 主驱动循环（run_to_end / resume 共用） ────────────────
    def _drive(self, task_id: str, start_gate: str) -> None:
        """带自动重试包装的主驱动器。

        所有"启动主路径"的入口都应调用本方法，而不是直接调 ``_drive_from``。
        本方法在 ``_drive_from`` 退出后检查 ``_pending_auto_retry`` 标志位：
        - 若有挂起的自动重试 → 同步立即重新调用 ``_drive_from``（方案 a）
        - 若无 → 清理临时状态返回

        ``_pending_auto_retry`` 由 :meth:`_terminate` 在判定符合自动重试条件
        时设置。该机制天然解决幂等问题：每次 ``_drive_from`` 退栈后都到
        最外层重新决策，不会在内部递归。

        埋点：保留 ``backoff_sec`` 已读但同步不真正等待。未来切换到方案 b
        （后台延迟调度）时，把 ``time.sleep(delay)`` 替换为
        ``BackgroundTasks.add_task(self._drive, ...)`` 即可，调用方无感知。
        """
        try:
            while True:
                self._drive_from(task_id, start_gate)
                pending = self._pending_auto_retry.pop(task_id, None)
                if pending is None:
                    return  # 正常结束（DONE / FAILED / RECOVERABLE_FAILED / 暂停态）
                # 准备下一轮自动重试
                delay = int(pending.get("delay_sec") or 0)
                if delay > 0:
                    # TODO[future]: 方案 b 接入点 —— 此处替换为后台调度
                    import time as _time
                    _time.sleep(delay)
                # 重试时从 task 当前 current_gate 出发（_terminate 未改 gate）
                task = repo.get_task(task_id)
                if task is None:
                    return
                start_gate = task.current_gate or "G0_Intake"
                # 任务可能已被 _terminate 写为 RECOVERABLE_FAILED（不该发生：
                # 因为 cfg.should_auto_retry 命中时 _terminate 直接 return）。
                # 双保险：仅在 RUNNING 时才重启。
                if task.status != TaskStatus.RUNNING:
                    logger.warning(
                        "task %s 自动重试跳过：当前状态 %s 非 RUNNING",
                        task_id, task.status,
                    )
                    return
                repo.append_event(
                    task_id,
                    "auto_retry_started",
                    gate=start_gate,
                    payload=pending,
                )
                logger.info(
                    "task %s 自动重试 #%s/%s 启动 (gate=%s)",
                    task_id, pending.get("attempt"), pending.get("max"), start_gate,
                )
        finally:
            # 主循环退出（终止 / 暂停态 / 自动重试耗尽）后清理 per-task 状态
            self._auto_retry_attempts.pop(task_id, None)
            self._pending_auto_retry.pop(task_id, None)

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
            # P1：G7_5_Sandbox 走专用分支（不调 LLM Agent，直接调 sandbox 子系统）
            # default_owner=Observer 仅为 schema 合规；实际不会调 Observer 的 LLM。
            if next_gate == "G7_5_Sandbox":
                outcome = self._run_sandbox_for_stage(task_id, next_gate)
            else:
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
                # P3：Generator 完成一轮代码生成后，创建一个 CodeRevision 快照
                if next_gate == "G3_Gen":
                    self._snapshot_code_revision(task_id, trigger="generator")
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
            # 优先读取 recovery 配置中的 max_rewind_per_gate；没配则回退到模块默认常量
            try:
                rewind_limit = load_recovery_config().max_rewind_per_gate
            except Exception:  # pragma: no cover - 防御：配置异常时仍能终止
                rewind_limit = MAX_REWIND_PER_GATE
            if attempts >= rewind_limit:
                self._fail(
                    task_id,
                    f"REWIND_EXHAUSTED:{next_gate} attempts={attempts} limit={rewind_limit}",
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
                    "failure_category": decision.get("failure_category", "UNKNOWN"),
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
            # B1 修复：清理 rewind 目标 Gate 重跑前可能残留的工作区目录
            # Bug③ 修复：同步清理上一轮的下游报告文件，防止"审计断层"
            cleaned_dirs, cleaned_files = self._cleanup_workspace_for_rewind(
                task_id, rewind_to
            )
            if cleaned_dirs or cleaned_files:
                repo.append_event(
                    task_id,
                    "rewind_cleanup",
                    gate=next_gate,
                    payload={
                        "rewind_to": rewind_to,
                        "cleaned_dirs": cleaned_dirs,
                        "cleaned_files": cleaned_files,
                    },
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

    # ── P3：CodeRevision 快照 ─────────────────────
    def _snapshot_code_revision(
        self, task_id: str, *, trigger: str, round_no: int | None = None
    ) -> None:
        """G3_Gen 完成后在 ``artifacts/<task>/src`` 上扫描出一份 CodeRevision。

        失败不影响主流程——版本时间轴只是可观测性增强。
        """
        try:
            src_dir = self._art_root() / task_id / "src"
            rev = repo.create_code_revision(
                task_id, src_dir=src_dir, trigger=trigger, round_no=round_no,
            )
            repo.append_event(
                task_id,
                "code_revision_created",
                gate="G3_Gen",
                payload={
                    "version": rev.version,
                    "trigger": trigger,
                    "round_no": round_no,
                    "file_count": rev.file_count,
                    "summary": rev.summary,
                },
            )
        except Exception:  # noqa: BLE001
            logger.exception("snapshot code revision failed: task=%s", task_id)

    # ── 内部：调度单个 Agent ─────────────────────────
    def _run_sandbox_for_stage(self, task_id: str, gate: str) -> RunOutcome:
        """P1：G7_5_Sandbox 专用调度分支（不调 LLM Agent）。

        调用 :func:`harness.sandbox.run_sandbox_for_task` 跑一轮沙箱，根据
        :class:`RuntimeReport.failure_class` 决定返回什么 :class:`RunOutcome`：

        - ``OK`` / ``DISABLED`` / ``UNSUPPORTED``  → ``ok``、进入下一 Gate
        - ``ENV_FAIL``（facade 已本地 retry 耗尽） → ``approvable_fail`` 走 Debugger
        - ``BOOT_FAIL`` / ``RUNTIME_BUSINESS_ERR`` → ``approvable_fail`` 走 Debugger

        同时落 agent_start / agent_end 事件以保证事件流贴近其他 Gate 的形式
        （但 agent_name 固定为 ``Sandbox`` 以表明这是工具型 Gate）。
        """
        owner = "Sandbox"
        repo.append_event(task_id, "agent_start", gate=gate, agent=owner)

        task_dir = self._art_root() / task_id
        try:
            report: RuntimeReport = run_sandbox_for_task(
                task_id=task_id, task_dir=task_dir,
            )
        except Exception as exc:  # 极端兑底：facade 本身抛出
            logger.exception("sandbox facade crashed: task=%s gate=%s", task_id, gate)
            repo.append_event(
                task_id,
                "agent_end",
                gate=gate,
                agent=owner,
                payload={
                    "status": "fail",
                    "reason_chain": [f"sandbox crashed: {exc}"],
                },
            )
            return RunOutcome(
                kind="approvable_fail",
                reason=f"SANDBOX_CRASH:{exc}",
                reason_chain=[f"sandbox facade crashed: {exc}"],
            )

        # agent_end 事件：把 runtime 结论以结构化形式写入供审计
        ok_status = "ok" if (report.ok or report.failure_class in (
            SandboxFailureClass.DISABLED.value,
            SandboxFailureClass.UNSUPPORTED.value,
        )) else "fail"
        repo.append_event(
            task_id,
            "agent_end",
            gate=gate,
            agent=owner,
            payload={
                "status": ok_status,
                "failure_class": report.failure_class,
                "runtime_kind": report.runtime_kind,
                "isolation": report.isolation,
                "port": report.port,
                "preview_url": report.preview_url,
                "probe_status_code": report.probe_status_code,
                "env_retry_count": report.env_retry_count,
                "duration_sec": report.duration_sec,
                "error_message": report.error_message,
            },
        )

        # 路由判定
        if report.failure_class in (
            SandboxFailureClass.OK.value,
            SandboxFailureClass.DISABLED.value,
            SandboxFailureClass.UNSUPPORTED.value,
        ):
            return RunOutcome(kind="ok")

        # 以上以外都是需要 Debugger 介入的失败（env_fail 已被 facade 本地 retry 耗尽）
        # 将 runtime_log 尾部与 debugger_hint 注入 reason_chain，供 Debugger prompt 取用
        chain: list[str] = [
            f"Sandbox failure_class={report.failure_class}",
            f"Sandbox error_message={report.error_message}",
        ]
        if report.debugger_hint:
            chain.append(f"Sandbox hint={report.debugger_hint}")
        if report.log_tail:
            # 限长一点避免 Debugger prompt 过长
            chain.append("Sandbox log_tail (last 2KB):\n" + report.log_tail[-2048:])

        return RunOutcome(
            kind="approvable_fail",
            reason=f"SANDBOX_FAIL:{report.failure_class}",
            reason_chain=chain,
        )

    # ── 内部：调度单个 Agent ─────────────────────────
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
                    "failure_category": p.get("failure_category", "UNKNOWN"),
                    "attempts_so_far": p.get("attempts_so_far", 0),
                }
        return None

    def _contract_key_of(self, agent_name: str) -> str | None:
        for file_key, name in CONTRACT_FILE_TO_AGENT.items():
            if name == agent_name:
                return file_key
        return None

    def _resolve_retry_gate(
        self, task_id: str, current_gate: str
    ) -> tuple[str, list[str]]:
        """Bug1 修复：retry_task 重启前的 must_read 兼容性回退。

        扫描 ``current_gate`` 对应 Agent 的 ``must_read`` 与 task_dir 实际产物，
        若有缺失项 → 在 workflow stages 里倒推哪个 Gate 的 ``produced_artifacts``
        声明了它，回退到该 Gate 让上游 Agent 重新生成。

        返回 ``(rewound_gate, missing_artifacts)``；无缺失时 ``rewound_gate ==
        current_gate``、``missing_artifacts == []``。

        鲁棒性：
        - 任何环节出错（contract 找不到、stage 找不到等）都视为"不回退"，
          保持原 current_gate（让原本的 must_read 校验决定下一步行为）。
        - 多个 must_read 缺失时取**最早**的产出 Gate（按 forward_edges 顺序）。
        - **不会**把 current_gate 往后跨。
        """
        try:
            assert self._workflow is not None and self._contracts is not None
            stages = self._workflow.get("stages") or []
            stage = next((s for s in stages if s.get("id") == current_gate), None)
            if not stage:
                return current_gate, []
            agent_name = stage.get("default_owner")
            if not agent_name:
                return current_gate, []
            contract_key = self._contract_key_of(agent_name)
            if not contract_key:
                return current_gate, []
            contract = self._contracts.get(contract_key) or {}
            must_read = contract.get("must_read") or []
            if not must_read:
                return current_gate, []

            import fnmatch as _fnmatch

            task_dir = self._art_root() / task_id
            missing: list[str] = []
            for pattern in must_read:
                # 复用 base.pre_run 的语义：glob 匹配，无任何匹配项视为缺失
                if not list(task_dir.glob(pattern)):
                    missing.append(pattern)
            if not missing:
                return current_gate, []

            # 按 forward 顺序构建 stage 序号；找出能产出每个缺失 artifact 的最早 stage
            stage_index = {s.get("id"): i for i, s in enumerate(stages)}
            current_idx = stage_index.get(current_gate)
            if current_idx is None:
                return current_gate, []

            earliest_idx = current_idx
            for need in missing:
                producer_idx: int | None = None
                for s in stages:
                    produced = s.get("produced_artifacts") or []
                    for art in produced:
                        # produced_artifacts 用 glob（如 src/*.py），
                        # must_read 也是 glob；这里做一次基于 glob 的相互匹配兜底
                        if art == need or _fnmatch.fnmatch(art, need) or _fnmatch.fnmatch(need, art):
                            sid = s.get("id")
                            if sid in stage_index:
                                producer_idx = stage_index[sid]
                                break
                    if producer_idx is not None:
                        break
                if producer_idx is not None and producer_idx < earliest_idx:
                    earliest_idx = producer_idx

            if earliest_idx == current_idx:
                # 找不到能产出的 Gate（罕见，比如 contract 写错了）→ 不回退
                return current_gate, missing

            target_stage = stages[earliest_idx]
            return str(target_stage.get("id") or current_gate), missing
        except Exception:
            logger.exception("task %s _resolve_retry_gate 异常，跳过回退兜底", task_id)
            return current_gate, []

    def _compute_state_hash(self, task_id: str) -> str:
        task = repo.get_task(task_id)
        hashes = repo.artifact_hashes(task_id)
        payload = f"{task_id}|{task.current_gate if task else ''}|" + "|".join(hashes)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _fail(self, task_id: str, reason: str) -> None:
        """终止任务的统一入口（向后兼容名称）。

        实际工作委托给 :meth:`_terminate`，由它根据 :class:`FailureCategory`
        与 :class:`RecoveryConfig` 决定走 FAILED / RECOVERABLE_FAILED / 自动重试。

        历史行为变更说明
        ----------------
        在 Phase 2h 之前，本方法直接把任务写为 FAILED。现在改为决策入口：
        - FATAL 类失败 → 仍直接 FAILED
        - TRANSIENT/EXHAUSTED 类失败 → 视配置决定 FAILED / RECOVERABLE_FAILED
        - 自动重试由 ``_drive_with_auto_retry`` 顶层循环实现，本方法仅设置标志位
        """
        self._terminate(task_id, reason)

    def _terminate(self, task_id: str, reason: str) -> None:
        """决策型终止：根据失败分类与配置选择目标状态。

        副作用
        ------
        - 写 ``task_final`` 事件，payload 含 ``category`` 与 ``reason``
        - 调用 ``repo.finalize_task`` 切到 FAILED / RECOVERABLE_FAILED
        - 若被自动重试覆盖，则 **不写 task_final 也不 finalize**，仅设置
          ``_pending_auto_retry`` 标志位由顶层循环处理
        """
        category = classify_failure(reason)
        cfg = self._recovery_config()

        # 1) 自动重试：标志位由顶层循环消费
        if cfg.should_auto_retry(category):
            attempts_used = self._auto_retry_attempts.get(task_id, 0)
            if attempts_used < cfg.auto_retry.max_attempts:
                attempt_idx = attempts_used  # 0-based
                delay = cfg.auto_retry.delay_for_attempt(attempt_idx)
                self._auto_retry_attempts[task_id] = attempts_used + 1
                self._pending_auto_retry[task_id] = {
                    "reason": reason,
                    "category": category.value,
                    "attempt": attempts_used + 1,
                    "max": cfg.auto_retry.max_attempts,
                    "delay_sec": delay,
                }
                repo.append_event(
                    task_id,
                    "auto_retry_scheduled",
                    payload={
                        "reason": reason,
                        "category": category.value,
                        "attempt": attempts_used + 1,
                        "max_attempts": cfg.auto_retry.max_attempts,
                        "delay_sec": delay,
                    },
                )
                logger.warning(
                    "task %s 失败但符合自动重试条件 [%s] (尝试 %d/%d)，原因：%s",
                    task_id, category.value, attempts_used + 1,
                    cfg.auto_retry.max_attempts, reason,
                )
                return

        # 2) 人工干预：转入 RECOVERABLE_FAILED
        if cfg.should_pause_for_manual(category):
            self._auto_retry_attempts.pop(task_id, None)
            summary = _build_failure_summary(task_id, reason, category)
            payload = {
                "status": TaskStatus.RECOVERABLE_FAILED.value,
                "reason": reason,
                "category": category.value,
                "recoverable": True,
            }
            payload.update(summary)
            repo.append_event(
                task_id,
                "task_final",
                payload=payload,
            )
            try:
                repo.finalize_task(task_id, TaskStatus.RECOVERABLE_FAILED)
            except IllegalTaskTransition:
                # 兜底：若状态机不允许转入（理论上 RUNNING/CLARIFYING/REVIEWING 都允许），
                # 退化为 FAILED 以保证终止性
                logger.exception("task %s 转入 RECOVERABLE_FAILED 失败，降级为 FAILED", task_id)
                repo.finalize_task(task_id, TaskStatus.FAILED)
            logger.warning(
                "任务 %s 进入 RECOVERABLE_FAILED [%s]: %s", task_id, category.value, reason,
            )
            return

        # 3) 真正失败
        self._auto_retry_attempts.pop(task_id, None)
        summary = _build_failure_summary(task_id, reason, category)
        payload = {
            "status": TaskStatus.FAILED.value,
            "reason": reason,
            "category": category.value,
            "recoverable": False,
        }
        payload.update(summary)
        repo.append_event(
            task_id,
            "task_final",
            payload=payload,
        )
        repo.finalize_task(task_id, TaskStatus.FAILED)
        logger.error("任务 %s 终止 [%s]: %s", task_id, category.value, reason)


# ─────────────────────────────────────────────────────────────
# 失败信息聚合（Phase 2i 引入）
# ─────────────────────────────────────────────────────────────
# Gate 名 → 面向用户的业务阶段名映射（前端显示用）
STAGE_BUSINESS_NAMES: dict[str, str] = {
    "G0_Intake": "需求接收",
    "G1_Plan": "方案规划",
    "G2_Arch": "架构设计",
    "G3_Gen": "代码生成",
    "G4_LintBuild": "构建检查",
    "G5_Review": "代码评审",
    "G6_Security": "安全审查",
    "G7_Test": "测试验证",
    "G8_Deliver": "交付封装",
}


def _build_failure_summary(
    task_id: str,
    reason: str,
    category: FailureCategory,
) -> dict[str, Any]:
    """回溯任务事件链，聚合面向用户的失败信息摘要。

    返回字段（写入 ``task_final.payload``）：
      - ``failed_gate``        触发失败的 Gate（来自最近 agent_end 或 reason 解析）
      - ``failed_agent``       触发失败的 Agent 名
      - ``business_stage``     业务阶段中文名（基于 STAGE_BUSINESS_NAMES 映射）
      - ``agent_verdict``      Agent 给出的最终 verdict（FAIL / 空）
      - ``agent_reason``       Agent reason_chain 拼接后的可读文本
      - ``debugger_root_cause`` Debugger 给出的根因（最近一条 debug_decision）
      - ``debugger_suggestion`` Debugger 的修复建议（feedback_for_next_run）
      - ``user_message``       一句话总结（"在「业务阶段」失败：<reason>"）

    设计要点：
      - 仅读事件，不调 LLM；任何字段缺失时给出空字符串而非 None，方便前端渲染。
      - 倒序扫描事件，第一条匹配即取，避免被后续事件覆盖。
    """
    summary: dict[str, Any] = {
        "failed_gate": "",
        "failed_agent": "",
        "business_stage": "",
        "agent_verdict": "",
        "agent_reason": "",
        "debugger_root_cause": "",
        "debugger_suggestion": "",
        "user_message": "",
    }

    try:
        events = repo.list_events(task_id)
    except Exception:  # pragma: no cover - 防御：DB 异常时仅返回基本信息
        events = []

    # 倒序扫描，分别取"最近一条"
    for ev in reversed(events):
        payload = ev.payload or {}
        # agent_end 的 verdict=FAIL 或 status=fail
        if (
            not summary["failed_agent"]
            and ev.kind == "agent_end"
            and (payload.get("verdict") == "FAIL" or payload.get("status") == "fail")
        ):
            summary["failed_gate"] = ev.gate or ""
            summary["failed_agent"] = ev.agent or ""
            summary["agent_verdict"] = str(payload.get("verdict") or "")
            chain = payload.get("reason_chain")
            if isinstance(chain, list) and chain:
                summary["agent_reason"] = "\n".join(str(x) for x in chain)
        # debug_decision 一定带 root_cause / feedback_for_next_run
        if not summary["debugger_root_cause"] and ev.kind == "debug_decision":
            summary["debugger_root_cause"] = str(payload.get("root_cause") or "")
            summary["debugger_suggestion"] = str(payload.get("feedback_for_next_run") or "")
            # 若 agent_end 没扫到 failed_gate，用 debug_decision 兜底
            if not summary["failed_gate"]:
                summary["failed_gate"] = str(payload.get("failed_gate") or "")
            if not summary["failed_agent"]:
                summary["failed_agent"] = str(payload.get("failed_agent") or "")
        # 两类信息都集齐则提早结束
        if summary["failed_agent"] and summary["debugger_root_cause"]:
            break

    # 若仍没拿到 failed_gate，试图从 reason 字符串里提取（如 "REWIND_EXHAUSTED:G6_Security ..."）
    if not summary["failed_gate"] and ":" in reason:
        try:
            tail = reason.split(":", 1)[1].strip()
            first_token = tail.split()[0] if tail else ""
            if first_token in STAGE_BUSINESS_NAMES:
                summary["failed_gate"] = first_token
        except Exception:  # pragma: no cover
            pass

    # 业务阶段中文名
    summary["business_stage"] = STAGE_BUSINESS_NAMES.get(
        summary["failed_gate"], summary["failed_gate"]
    )

    # 一句话总结：优先用业务阶段 + category，让用户一眼知道"哪个阶段什么类型的失败"
    cat_phrase = {
        FailureCategory.TRANSIENT: "遇到临时故障",
        FailureCategory.EXHAUSTED: "自动诊断已尽力",
        FailureCategory.FATAL: "出现致命错误",
    }.get(category, "失败")
    if summary["business_stage"]:
        summary["user_message"] = f"在「{summary['business_stage']}」阶段{cat_phrase}"
    else:
        summary["user_message"] = f"任务{cat_phrase}"

    return summary


__all__ = [
    "Orchestrator",
    "OrchestratorError",
    "RunOutcome",
    "APPROVAL_AGENTS",
    "DEBUGGER_ELIGIBLE_GATES",
    "MAX_REWIND_PER_GATE",
    "LOOP_THRESHOLD",
    "STAGE_BUSINESS_NAMES",
]
