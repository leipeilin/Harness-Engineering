"""HE-MCP v1 消息与 Agent 返回值模型。

对齐 docs/02a §5.1 / §5.2。MVP 范围：
- pydantic v2 的 `HEMessage` 与 `AgentResult`
- HMAC-SHA256 签名 / 验证
- UUID v7 风格的 msg_id / trace_id（基于时间戳 + 随机，无依赖实现）
- artifact sha256 计算与校验
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from harness.contracts.states import AgentStatus, Verdict

logger = logging.getLogger("harness.hemcp")

_HMAC_ENV_KEY = "HARNESS_HMAC_KEY"
_HMAC_DEV_FALLBACK = "dev-insecure-key"
_HMAC_WARNED = False

SCHEMA_VERSION = "1.0.0"

AgentName = Literal[
    "Planner",
    "Architect",
    "Generator",
    "CodeReviewer",
    "SecurityReviewer",
    "QA",
    "Debugger",
    "Observer",
    "Orchestrator",
]

# 历史保留：以下 Literal 类型别名仅用于向后兼容旧代码。
# 新代码请直接使用 ``harness.contracts.states.AgentStatus`` / ``Verdict`` 枚举。
Status = Literal["ok", "fail", "needs_clarification", "needs_review"]
VerdictLiteral = Literal["PASS", "FAIL", "NEEDS_CHANGES"]


# ─────────────────────────────────────────────────────────────
# UUID v7 简化实现（时间戳 ms + 74 位随机，无外部依赖）
# 目的：msg_id 单调递增、可排序、全局唯一；不追求 RFC9562 100% 对齐
# ─────────────────────────────────────────────────────────────
def _uuid7() -> str:
    ts_ms = int(time.time() * 1000)
    # 48 bit 时间戳
    ts_bytes = ts_ms.to_bytes(6, "big")
    rand_bytes = secrets.token_bytes(10)
    # 版本 & variant 位
    b = bytearray(ts_bytes + rand_bytes)
    b[6] = (b[6] & 0x0F) | 0x70  # version 7
    b[8] = (b[8] & 0x3F) | 0x80  # variant 10
    raw = bytes(b).hex()
    return f"{raw[0:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:32]}"


def make_msg_id() -> str:
    return _uuid7()


def make_trace_id() -> str:
    return _uuid7()


# ─────────────────────────────────────────────────────────────
# 签名 / 校验
# ─────────────────────────────────────────────────────────────
def _hmac_key() -> bytes:
    global _HMAC_WARNED
    value = os.environ.get(_HMAC_ENV_KEY)
    if value is None:
        if not _HMAC_WARNED:
            logger.warning(
                "HARNESS_HMAC_KEY 未设置，使用开发期默认值 '%s'，非生产密钥",
                _HMAC_DEV_FALLBACK,
            )
            _HMAC_WARNED = True
        value = _HMAC_DEV_FALLBACK
    return value.encode("utf-8")


def _canonical_bytes(msg: HEMessage) -> bytes:
    """对消息做稳定序列化（不含 signature 字段）。"""
    data = msg.model_dump(mode="json", by_alias=True, exclude={"signature"})
    import json

    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_message(msg: HEMessage) -> str:
    digest = hmac.new(_hmac_key(), _canonical_bytes(msg), hashlib.sha256).hexdigest()
    return f"hmac-sha256:{digest}"


def verify_message(msg: HEMessage) -> bool:
    if not msg.signature or not msg.signature.startswith("hmac-sha256:"):
        return False
    expected = sign_message(msg)
    return hmac.compare_digest(expected, msg.signature)


# ─────────────────────────────────────────────────────────────
# artifact hash
# ─────────────────────────────────────────────────────────────
def compute_artifact_hash(path: Path | str) -> str:
    """读取文件内容做 sha256，返回 hex。"""
    p = Path(path)
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_bytes_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ─────────────────────────────────────────────────────────────
# 模型
# ─────────────────────────────────────────────────────────────
class ArtifactRef(BaseModel):
    """HE-MCP payload 中对 artifact 的引用。"""

    type: str = Field(..., description="file / file_diff / report / json 等")
    path: str = Field(..., description="相对 artifacts/<task_id>/ 的路径")
    hash: str = Field(..., description="sha256 hex")

    model_config = ConfigDict(extra="forbid")


class CostInfo(BaseModel):
    tokens_in: int = 0
    tokens_out: int = 0
    usd: float = 0.0

    model_config = ConfigDict(extra="forbid")


class Blocker(BaseModel):
    """跨阶段回退所需的 blocker。MVP 结构占位。"""

    kind: str
    detail: str
    target_gate: str | None = None
    upstream_owner: str | None = None
    severity: Literal["P0", "P1", "P2", "P3"] = "P2"

    model_config = ConfigDict(extra="forbid")


class HEMessage(BaseModel):
    """HE-MCP v1 消息。字段对齐 02a §5.1。"""

    msg_id: str = Field(default_factory=make_msg_id)
    trace_id: str = Field(default_factory=make_trace_id)
    parent_msg_id: str | None = None
    schema_version: str = SCHEMA_VERSION
    from_: AgentName = Field(..., alias="from")
    to: AgentName
    gate: str
    intent: str
    payload: dict[str, Any] = Field(default_factory=dict)
    cost: CostInfo = Field(default_factory=CostInfo)
    ttl_sec: int = 300
    signature: str | None = None

    model_config = ConfigDict(
        populate_by_name=True,
        extra="forbid",
    )

    @field_validator("gate")
    @classmethod
    def _validate_gate(cls, v: str) -> str:
        if not v or not v.startswith("G"):
            raise ValueError(f"gate 字段必须形如 G?_Xxx，实际 {v!r}")
        return v


class AgentResult(BaseModel):
    """Agent 返回。对齐 02a §5.2。

    约束：若 ``blockers`` 非空，则 ``verdict`` 必须在 {FAIL, NEEDS_CHANGES} 中。

    类型升级说明：``status`` / ``verdict`` 已从 ``Literal`` 升级为 ``StrEnum``。
    pydantic 在反序列化时会自动把字符串校验为枚举成员，对历史 JSON 数据完全兼容；
    但在代码里写 ``status="new_value"`` 会被立刻拒绝，从源头杜绝了
    "声明值与使用值脱节" 的隐患。
    """

    status: AgentStatus
    verdict: Verdict | None = None
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    blockers: list[Blocker] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    reason_chain: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    next_hint: str | None = None

    model_config = ConfigDict(extra="forbid", use_enum_values=False)

    @model_validator(mode="after")
    def _check_blockers_verdict(self) -> AgentResult:
        if self.blockers and self.verdict not in (Verdict.FAIL, Verdict.NEEDS_CHANGES):
            raise ValueError(
                "blockers 非空时 verdict 必须是 FAIL 或 NEEDS_CHANGES，"
                f"实际 verdict={self.verdict!r}"
            )
        return self


# ─────────────────────────────────────────────────────────────
# 便捷工厂
# ─────────────────────────────────────────────────────────────
def new_message(
    *,
    from_: AgentName,
    to: AgentName,
    gate: str,
    intent: str,
    payload: dict[str, Any] | None = None,
    parent_msg_id: str | None = None,
    trace_id: str | None = None,
) -> HEMessage:
    """构造一条已签名的新消息。"""
    msg = HEMessage(
        **{"from": from_},
        to=to,
        gate=gate,
        intent=intent,
        payload=payload or {},
        parent_msg_id=parent_msg_id,
        trace_id=trace_id or make_trace_id(),
    )
    msg.signature = sign_message(msg)
    return msg
