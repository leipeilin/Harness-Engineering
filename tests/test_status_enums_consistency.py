"""状态枚举一致性测试。

确保 ``harness.contracts.states`` 中声明的状态值与实际业务约束一致：
1. ``AgentStatus`` 与 ``hemcp.Status`` Literal 别名值集合相同
2. ``Verdict`` 与 ``hemcp.VerdictLiteral`` 值集合相同
3. ``TaskStatus`` 状态机的转移图自闭（任意状态可从 RUNNING 出发到达；DONE/FAILED 是终态）
4. ``CI 守卫脚本`` 内的 *_VALUES 镜像与枚举实际值一致
5. AgentResult 构造时若用枚举之外的字符串会被 pydantic 拒绝

这些断言能在未来"漂移"瞬间立刻爆红——譬如有人新增一个 ``status="needs_xxx"``
但忘了同步声明，单测会立刻失败。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from harness.contracts.hemcp import AgentResult, Status, VerdictLiteral
from harness.contracts.states import (
    ALLOWED_TASK_TRANSITIONS,
    PAUSED_TASK_STATUSES,
    TERMINAL_TASK_STATUSES,
    AgentStatus,
    IllegalTaskTransition,
    LLMCallStatus,
    SpecRevisionStatus,
    TaskStatus,
    Verdict,
    assert_task_transition,
)


# ─────────────────────────────────────────────────────────────
# 1. 枚举与 Literal 值集合一致
# ─────────────────────────────────────────────────────────────
def test_agent_status_matches_legacy_literal() -> None:
    enum_values = {m.value for m in AgentStatus}
    literal_values = set(get_args(Status))
    assert enum_values == literal_values, (
        f"AgentStatus 与 hemcp.Status Literal 不一致：\n"
        f"  enum 多: {enum_values - literal_values}\n"
        f"  literal 多: {literal_values - enum_values}\n"
        "新增/删除状态时必须同步两处声明。"
    )


def test_verdict_matches_legacy_literal() -> None:
    enum_values = {m.value for m in Verdict}
    literal_values = set(get_args(VerdictLiteral))
    assert enum_values == literal_values, (
        f"Verdict 与 hemcp.VerdictLiteral 不一致：\n"
        f"  enum 多: {enum_values - literal_values}\n"
        f"  literal 多: {literal_values - enum_values}"
    )


# ─────────────────────────────────────────────────────────────
# 2. AgentResult 接受枚举与对应字符串，拒绝非法值
# ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("status_value", list(AgentStatus))
def test_agent_result_accepts_all_status_enum(status_value: AgentStatus) -> None:
    r = AgentResult(status=status_value, artifacts=[], reason_chain=[])
    assert r.status == status_value


@pytest.mark.parametrize("status_value", [m.value for m in AgentStatus])
def test_agent_result_accepts_status_string(status_value: str) -> None:
    """pydantic 应自动把字符串 coerce 为 enum，向后兼容历史代码与 JSON 反序列化。"""
    r = AgentResult(status=status_value, artifacts=[], reason_chain=[])
    assert r.status == AgentStatus(status_value)


def test_agent_result_rejects_unknown_status() -> None:
    """这是本次重构防止"声明值与使用值脱节" bug 的核心断言：
    任何未声明的 status 都必须在 AgentResult 构造期立即被 pydantic 拒绝，
    而不是在 orchestrator 处理分支时悄悄 mismatch。
    """
    with pytest.raises(ValidationError):
        AgentResult(status="bogus_new_state", artifacts=[], reason_chain=[])


@pytest.mark.parametrize("verdict_value", list(Verdict))
def test_agent_result_accepts_all_verdict_enum(verdict_value: Verdict) -> None:
    r = AgentResult(status=AgentStatus.OK, verdict=verdict_value, artifacts=[], reason_chain=[])
    assert r.verdict == verdict_value


def test_agent_result_rejects_unknown_verdict() -> None:
    with pytest.raises(ValidationError):
        AgentResult(status=AgentStatus.OK, verdict="MAYBE", artifacts=[], reason_chain=[])


# ─────────────────────────────────────────────────────────────
# 3. TaskStatus 状态机自洽
# ─────────────────────────────────────────────────────────────
def test_task_status_transitions_keys_cover_all() -> None:
    assert set(ALLOWED_TASK_TRANSITIONS.keys()) == set(TaskStatus), (
        "ALLOWED_TASK_TRANSITIONS 必须为每个 TaskStatus 显式声明出边集合"
    )


def test_task_status_terminal_statuses_have_no_outgoing() -> None:
    for terminal in TERMINAL_TASK_STATUSES:
        assert ALLOWED_TASK_TRANSITIONS[terminal] == frozenset(), (
            f"终态 {terminal} 不能有任何出边"
        )


def test_task_status_paused_can_resume_to_running() -> None:
    for paused in PAUSED_TASK_STATUSES:
        assert TaskStatus.RUNNING in ALLOWED_TASK_TRANSITIONS[paused], (
            f"暂停态 {paused} 必须能恢复到 RUNNING"
        )


def test_task_status_all_states_reachable_from_running() -> None:
    """从 RUNNING 出发应能 BFS 到达每一个 TaskStatus（图连通性）。"""
    visited: set[TaskStatus] = {TaskStatus.RUNNING}
    queue = [TaskStatus.RUNNING]
    while queue:
        cur = queue.pop(0)
        for nxt in ALLOWED_TASK_TRANSITIONS[cur]:
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    assert visited == set(TaskStatus), (
        f"以下 TaskStatus 从 RUNNING 不可达：{set(TaskStatus) - visited}"
    )


def test_task_status_illegal_transition_rejected() -> None:
    with pytest.raises(IllegalTaskTransition):
        assert_task_transition(TaskStatus.DONE, TaskStatus.RUNNING)
    with pytest.raises(IllegalTaskTransition):
        assert_task_transition(TaskStatus.FAILED, TaskStatus.DONE)


def test_task_status_unknown_source_rejected() -> None:
    """脏数据保护：源状态不在枚举中也必须拒绝。"""
    with pytest.raises(IllegalTaskTransition):
        assert_task_transition("ARBITRARY_BAD", TaskStatus.RUNNING)


def test_task_status_string_arguments_supported() -> None:
    """便于 DB 取出的 raw 字符串直接调用，无需手动 enum 转换。"""
    assert_task_transition("RUNNING", "DONE")
    assert_task_transition("CLARIFYING", TaskStatus.RUNNING)


# ─────────────────────────────────────────────────────────────
# 4. CI 守卫脚本中的镜像值集合与枚举实际值一致
# ─────────────────────────────────────────────────────────────
def _load_guard_constants() -> dict[str, set[str]]:
    """从守卫脚本源码中提取 *_VALUES 集合，与 enum 比对。

    用正则解析比 import 整个脚本更轻量，也避免脚本里有 sys.exit 之类的副作用。
    """
    script = Path(__file__).resolve().parent.parent / "scripts" / "check_status_consistency.py"
    text = script.read_text(encoding="utf-8")
    out: dict[str, set[str]] = {}
    for name in (
        "AGENT_STATUS_VALUES",
        "VERDICT_VALUES",
        "TASK_STATUS_VALUES",
        "SPEC_REVISION_VALUES",
        "LLM_CALL_STATUS_VALUES",
    ):
        m = re.search(rf"{name}\s*=\s*\{{(.*?)\}}", text, re.DOTALL)
        assert m, f"守卫脚本中未找到 {name}"
        items = re.findall(r'"([^"]+)"', m.group(1))
        out[name] = set(items)
    return out


def test_guard_script_values_match_enums() -> None:
    """如果有人改了 enum 但忘了改守卫脚本（或反之），单测立刻爆红。"""
    consts = _load_guard_constants()
    assert consts["AGENT_STATUS_VALUES"] == {m.value for m in AgentStatus}
    assert consts["VERDICT_VALUES"] == {m.value for m in Verdict}
    assert consts["TASK_STATUS_VALUES"] == {m.value for m in TaskStatus}
    assert consts["SPEC_REVISION_VALUES"] == {m.value for m in SpecRevisionStatus}
    assert consts["LLM_CALL_STATUS_VALUES"] == {m.value for m in LLMCallStatus}
