"""持久化 SQLModel 模型：tasks / task_events / messages / artifacts。

MVP 使用 SQLite，但列名与类型与未来 PG 版本保持一致：
- 所有主键使用字符串（UUIDv7 友好）
- 所有时间戳使用 UTC naive `datetime`
- JSON payload 列使用 `JSON` 类型，在 SQLite 下自动退化为 TEXT
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, Column, UniqueConstraint
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Task(SQLModel, table=True):
    __tablename__ = "tasks"

    id: str = Field(primary_key=True, index=True)
    title: str = ""
    requirement: str = ""
    status: str = Field(default="RUNNING", index=True)  # RUNNING/DONE/FAILED/CLARIFYING/REVIEWING
    current_gate: str = Field(default="G0_Intake", index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)
    budget_usd: float = 0.0
    cost_used_usd: float = 0.0
    # 澄清交互字段
    clarification_questions: str | None = Field(
        default=None,
        description="JSON 序列化的问题列表，CLARIFYING 状态时非空",
    )
    clarification_answer: str | None = Field(
        default=None,
        description="用户的澄清答复，收到后恢复 RUNNING 并重跑 Planner",
    )


class TaskEvent(SQLModel, table=True):
    """append-only 事件表；应用层不得提供 UPDATE / DELETE。"""

    __tablename__ = "task_events"
    __table_args__ = (UniqueConstraint("task_id", "seq", name="uq_task_events_task_seq"),)

    id: int | None = Field(default=None, primary_key=True)
    task_id: str = Field(index=True)
    seq: int = Field(index=True)
    kind: str  # task_init / gate_enter / gate_exit / agent_start / agent_end / task_final / artifact_written / violation
    gate: str | None = None
    agent: str | None = None
    msg_id: str | None = None
    state_hash: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=_utcnow)


class Message(SQLModel, table=True):
    __tablename__ = "messages"

    msg_id: str = Field(primary_key=True, index=True)
    task_id: str = Field(index=True)
    trace_id: str = Field(index=True)
    parent_msg_id: str | None = None
    from_agent: str
    to_agent: str
    gate: str
    intent: str
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    signature: str | None = None
    created_at: datetime = Field(default_factory=_utcnow)


class Artifact(SQLModel, table=True):
    __tablename__ = "artifacts"
    __table_args__ = (UniqueConstraint("task_id", "path", name="uq_artifacts_task_path"),)

    id: int | None = Field(default=None, primary_key=True)
    task_id: str = Field(index=True)
    path: str = Field(index=True)  # 相对 artifacts/<task_id>/ 的 POSIX 路径
    hash: str
    owner_agent: str
    size_bytes: int = 0
    created_at: datetime = Field(default_factory=_utcnow)


class LLMCall(SQLModel, table=True):
    """一次真实 LLM 调用的记账记录（对齐 02 §6.2）。

    - 缓存命中时也写一条 ``status='cache_hit'`` 的记录，`usd=0`；
      便于通过 SQL 看清 hit ratio。
    - schema 校验失败但已产生计费的，`status='schema_invalid'`，`usd` 仍真实计入。
    """

    __tablename__ = "llm_calls"

    id: int | None = Field(default=None, primary_key=True)
    call_id: str = Field(index=True)
    task_id: str = Field(index=True)
    agent: str = Field(index=True)
    gate: str | None = None
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    usd: float = 0.0
    cache_hit: bool = False
    status: str = "ok"  # ok / cache_hit / schema_invalid / rate_limit / timeout / error
    prompt_hash: str = Field(index=True)
    duration_ms: int = 0
    error: str | None = None
    created_at: datetime = Field(default_factory=_utcnow)


class LLMCache(SQLModel, table=True):
    """Prompt 级缓存。极简 KV + 过期时间，后续可升级为 Redis/Semantic。"""

    __tablename__ = "llm_cache"

    cache_key: str = Field(primary_key=True)   # sha256(model|system|user|temp|schema_name)
    model: str
    response_json: str                          # 序列化后的 pydantic 输出
    tokens_in: int = 0
    tokens_out: int = 0
    created_at: datetime = Field(default_factory=_utcnow)
    expires_at: datetime | None = None


class CodeRevision(SQLModel, table=True):
    """P3：代码仓库一个“状态点”。

    不同于 PatchSet（记录一轮改了哪些文件），CodeRevision 记录的是
    “某个时刻代码仓库的整体面貌”。

    创建时机（P3 范围内）：
    - Generator 写完一轮代码后（trigger="generator"）
    - 用户手动调整代码后（trigger="manual"）
    - Debugger rewind 后（trigger="debugger"）

    存储策略（P3 最小集）：
    - manifest：{path: {hash, size}}。不存文件全文。
    - diff_unified：相对上一个 Revision 的 unified diff（首版为空）。
    - summary：人可读一句话摘要。
    """

    __tablename__ = "code_revisions"
    __table_args__ = (
        UniqueConstraint("task_id", "version", name="uq_code_revisions_task_version"),
    )

    id: int | None = Field(default=None, primary_key=True)
    task_id: str = Field(index=True)
    version: int = Field(default=1, index=True)  # 任务内单调递增
    trigger: str = Field(default="generator", index=True)  # generator / manual / debugger
    round_no: int | None = None  # 关联的 PatchSet 轮次（如有）
    file_count: int = 0
    total_bytes: int = 0
    files_manifest: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    diff_unified: str = ""  # 相对上一版的 unified diff
    summary: str = ""
    created_at: datetime = Field(default_factory=_utcnow)


class SpecRevision(SQLModel, table=True):
    """规格文档历史版本表：记录每次 Architect 生成/修订的 spec 快照。

    用于架构设计阶段的人工磋商机制：
    - 每次 Architect 生成 spec 后，创建一条 revision 记录
    - 用户审阅后可提交反馈意见（feedback），Architect 据此修订并生成新版本
    - 迭代直至用户确认通过（status='approved'）
    """

    __tablename__ = "spec_revisions"

    id: int | None = Field(default=None, primary_key=True)
    task_id: str = Field(index=True)
    version: int = Field(default=1)  # 版本号，从 1 递增
    spec_content: str = ""  # spec.md 的完整文本内容
    interfaces_content: str = ""  # interfaces.yaml 的完整文本内容
    feasibility_content: str = ""  # feasibility.md 的完整文本内容
    impl_plan_content: str = ""  # impl_plan.md 的完整文本内容（C2 起 Architect 必产）
    status: str = Field(default="pending_review")  # pending_review / revision_requested / approved
    feedback: str | None = None  # 用户的修改意见/反馈
    created_at: datetime = Field(default_factory=_utcnow)


__all__ = [
    "Task",
    "TaskEvent",
    "Message",
    "Artifact",
    "LLMCall",
    "LLMCache",
    "SpecRevision",
    "CodeRevision",
]
