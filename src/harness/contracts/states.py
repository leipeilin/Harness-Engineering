"""集中定义全系统状态枚举与状态机转移规则。

这是整个项目状态值的 **Single Source of Truth**：
- ``AgentStatus``: AgentResult.status 的全部合法取值
- ``Verdict``: AgentResult.verdict 的全部合法取值
- ``TaskStatus``: db.Task.status 的全部合法取值
- ``SpecRevisionStatus``: db.SpecRevision.status 的全部合法取值
- ``LLMCallStatus``: db.LLMCall.status 的全部合法取值

为什么是 StrEnum 而非 Literal？
- 与现有数据库列（``str`` 类型）天然兼容；序列化/比较都按字符串走
- pyright/mypy 可在调用点检查拼写
- pytest 可以反射所有成员，CI 守卫可强制各处不出现"游离"字符串

原则：
1. 新增/删除/修改状态 → **必须** 在本文件改动；
2. 业务代码 **禁止** 使用裸字符串字面量比较状态，统一走枚举成员；
3. ``Task`` 状态变更 **必须** 通过 :func:`assert_task_transition` 校验合法性，
   防止非法状态机转移（如 DONE → RUNNING）。
"""
from __future__ import annotations

from enum import StrEnum


# ─────────────────────────────────────────────────────────────
# AgentResult.status —— Agent 单次执行的总体结果
# ─────────────────────────────────────────────────────────────
class AgentStatus(StrEnum):
    """Agent 返回值的状态。

    - ``OK``: Agent 正常完成本 Gate 的工作；
    - ``FAIL``: Agent 工作失败（不一定致命，可能交给 Debugger 自愈）；
    - ``NEEDS_CLARIFICATION``: Planner 发现需求模糊，暂停流水线等待用户澄清；
    - ``NEEDS_REVIEW``: Architect 生成规格文档后，暂停流水线等待用户审阅。
    """

    OK = "ok"
    FAIL = "fail"
    NEEDS_CLARIFICATION = "needs_clarification"
    NEEDS_REVIEW = "needs_review"


# ─────────────────────────────────────────────────────────────
# AgentResult.verdict —— Gate 准入裁决
# ─────────────────────────────────────────────────────────────
class Verdict(StrEnum):
    """Gate 准入裁决。

    - ``PASS``: 通过本 Gate 的所有验收标准；
    - ``FAIL``: 致命阻断（不可自愈，必须回退或失败）；
    - ``NEEDS_CHANGES``: 需要修订（可触发 Debugger 自愈循环）。
    """

    PASS = "PASS"
    FAIL = "FAIL"
    NEEDS_CHANGES = "NEEDS_CHANGES"


# ─────────────────────────────────────────────────────────────
# Task.status —— 任务级状态机
# ─────────────────────────────────────────────────────────────
class TaskStatus(StrEnum):
    """任务级状态。

    流转规则见 :data:`ALLOWED_TASK_TRANSITIONS`。

    ``RECOVERABLE_FAILED``：可恢复失败态（Phase 2h 引入）。当失败原因被分类为
    TRANSIENT/EXHAUSTED 且配置允许人工干预时，任务会停在该状态，等待用户决策
    （重试 → RUNNING；放弃 → FAILED）。它不是终态，但也不是 PAUSED，区别在于
    PAUSED 是 Agent 主动让出，RECOVERABLE_FAILED 是异常导致的让出。
    """

    RUNNING = "RUNNING"
    CLARIFYING = "CLARIFYING"  # 等待用户澄清答复
    REVIEWING = "REVIEWING"  # 等待用户审阅 spec
    RECOVERABLE_FAILED = "RECOVERABLE_FAILED"  # 失败但可重试，等待用户决策
    DONE = "DONE"
    FAILED = "FAILED"

# 终态：进入后不可再变更
TERMINAL_TASK_STATUSES: frozenset[TaskStatus] = frozenset({
    TaskStatus.DONE,
    TaskStatus.FAILED,
})

# 暂停态：等待用户介入（Agent 主动让出）
PAUSED_TASK_STATUSES: frozenset[TaskStatus] = frozenset({
    TaskStatus.CLARIFYING,
    TaskStatus.REVIEWING,
})

# 可重试态：异常导致的让出，仍可继续推进
RETRYABLE_TASK_STATUSES: frozenset[TaskStatus] = frozenset({
    TaskStatus.RECOVERABLE_FAILED,
})

# 任务状态机：from -> {允许进入的 to}
ALLOWED_TASK_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.RUNNING: frozenset({
        TaskStatus.RUNNING,  # 同状态写入幂等（current_gate 推进时会触发）
        TaskStatus.CLARIFYING,
        TaskStatus.REVIEWING,
        TaskStatus.RECOVERABLE_FAILED,
        TaskStatus.DONE,
        TaskStatus.FAILED,
    }),
    TaskStatus.CLARIFYING: frozenset({
        TaskStatus.CLARIFYING,
        TaskStatus.RUNNING,
        TaskStatus.FAILED,
    }),
    TaskStatus.REVIEWING: frozenset({
        TaskStatus.REVIEWING,
        TaskStatus.RUNNING,
        TaskStatus.FAILED,
    }),
    TaskStatus.RECOVERABLE_FAILED: frozenset({
        TaskStatus.RECOVERABLE_FAILED,  # 幂等
        TaskStatus.RUNNING,              # 用户重试
        TaskStatus.FAILED,               # 用户放弃 / 自动重试耗尽
    }),
    TaskStatus.DONE: frozenset(),  # 终态
    TaskStatus.FAILED: frozenset(),  # 终态
}


class IllegalTaskTransition(Exception):
    """非法的 Task 状态转移。"""

    def __init__(self, frm: TaskStatus | str, to: TaskStatus | str):
        self.frm = frm
        self.to = to
        super().__init__(f"非法的 Task 状态转移: {frm} → {to}")


def assert_task_transition(frm: TaskStatus | str, to: TaskStatus | str) -> None:
    """断言一次 Task 状态转移合法；非法时抛 :class:`IllegalTaskTransition`。

    允许从未知状态（如历史脏数据）出发，但目标必须是已声明的 :class:`TaskStatus`。
    """
    # 目标必须合法
    try:
        to_enum = TaskStatus(to) if not isinstance(to, TaskStatus) else to
    except ValueError as e:
        raise IllegalTaskTransition(frm, to) from e

    # 源未知 → 拒绝（防止脏数据漂移）
    try:
        frm_enum = TaskStatus(frm) if not isinstance(frm, TaskStatus) else frm
    except ValueError as e:
        raise IllegalTaskTransition(frm, to_enum) from e

    allowed = ALLOWED_TASK_TRANSITIONS.get(frm_enum, frozenset())
    if to_enum not in allowed:
        raise IllegalTaskTransition(frm_enum, to_enum)


# ─────────────────────────────────────────────────────────────
# SpecRevision.status —— 规格文档审阅状态
# ─────────────────────────────────────────────────────────────
class SpecRevisionStatus(StrEnum):
    """Architect 生成的规格文档的审阅状态。

    - ``PENDING_REVIEW``: 已生成，等待用户审阅（默认）；
    - ``REVISION_REQUESTED``: 用户已提交修订意见，Architect 将重生成；
    - ``APPROVED``: 用户已确认通过，进入下一阶段。
    """

    PENDING_REVIEW = "pending_review"
    REVISION_REQUESTED = "revision_requested"
    APPROVED = "approved"


# ─────────────────────────────────────────────────────────────
# LLMCall.status —— 单次 LLM 调用记账状态
# ─────────────────────────────────────────────────────────────
class LLMCallStatus(StrEnum):
    """单次 LLM 调用的记账状态。"""

    OK = "ok"
    CACHE_HIT = "cache_hit"
    SCHEMA_INVALID = "schema_invalid"
    RATE_LIMIT = "rate_limit"
    TIMEOUT = "timeout"
    ERROR = "error"


__all__ = [
    "AgentStatus",
    "Verdict",
    "TaskStatus",
    "TERMINAL_TASK_STATUSES",
    "PAUSED_TASK_STATUSES",
    "RETRYABLE_TASK_STATUSES",
    "ALLOWED_TASK_TRANSITIONS",
    "IllegalTaskTransition",
    "assert_task_transition",
    "SpecRevisionStatus",
    "LLMCallStatus",
]
