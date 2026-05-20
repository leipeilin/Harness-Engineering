"""Phase 2h：失败恢复（双开关 + RECOVERABLE_FAILED）测试。

覆盖
----
1. classify_failure 对各类 reason 字符串的分类正确
2. RecoveryConfig 的 yaml 加载 + env 覆盖
3. Orchestrator._terminate 决策路径：
   - FATAL → 直接 FAILED
   - TRANSIENT + auto on → 自动重试不写 task_final
   - TRANSIENT + auto off + manual on → 转 RECOVERABLE_FAILED
   - 双开关都 off → 直接 FAILED
4. retry_task：状态机校验 + 反馈注入 debug_decision
5. abandon_task：RECOVERABLE_FAILED → FAILED 终态
6. 状态机：assert_task_transition 允许 RUNNING ↔ RECOVERABLE_FAILED ↔ RUNNING
"""
from __future__ import annotations

from pathlib import Path

import pytest

from harness.contracts.states import (
    ALLOWED_TASK_TRANSITIONS,
    IllegalTaskTransition,
    RETRYABLE_TASK_STATUSES,
    TaskStatus,
    assert_task_transition,
)
from harness.llm.config import reset_config
from harness.orchestrator import (
    FailureCategory,
    Orchestrator,
    OrchestratorError,
    classify_failure,
    load_recovery_config,
    reset_recovery_config,
)
from harness.orchestrator.recovery import (
    AutoRetryConfig,
    ManualInterventionConfig,
    RecoveryConfig,
)
from harness.storage import db as db_mod
from harness.storage import repo


# ─────────────────────────────────────────────
# fixture
# ─────────────────────────────────────────────
@pytest.fixture
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    dbp = tmp_path / "harness.db"
    art_root = tmp_path / "artifacts"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbp}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(art_root))
    db_mod.reset_engine()
    db_mod.init_db()
    reset_config()
    reset_recovery_config()
    yield tmp_path
    db_mod.reset_engine()
    reset_config()
    reset_recovery_config()


# ─────────────────────────────────────────────
# 1. 失败分类
# ─────────────────────────────────────────────
class TestClassifyFailure:
    def test_transient_prefixes(self):
        assert classify_failure("BUDGET_EXCEEDED:Planner@G1") == FailureCategory.TRANSIENT
        assert classify_failure("DEBUGGER_UNAVAILABLE:G4_LintBuild") == FailureCategory.TRANSIENT
        assert classify_failure("AGENT_EXCEPTION:Architect: timeout") == FailureCategory.TRANSIENT

    def test_exhausted_prefixes(self):
        assert classify_failure("REWIND_EXHAUSTED:G4 attempts=1") == FailureCategory.EXHAUSTED
        assert classify_failure("VERDICT_FAIL:CodeReviewer") == FailureCategory.EXHAUSTED
        assert classify_failure("AGENT_FAIL:Planner") == FailureCategory.EXHAUSTED

    def test_fatal_prefixes(self):
        assert classify_failure("SCHEMA_INVALID:Foo") == FailureCategory.FATAL
        assert classify_failure("LOOP_DETECTED:Foo@G1") == FailureCategory.FATAL
        assert classify_failure("ILLEGAL_REWIND:G4->G1") == FailureCategory.FATAL
        assert classify_failure("MAX_STEPS_EXCEEDED:80") == FailureCategory.FATAL
        assert classify_failure("UNKNOWN_AGENT:foo") == FailureCategory.FATAL
        assert classify_failure("NO_FORWARD_EDGE_FROM:G3") == FailureCategory.FATAL

    def test_unknown_falls_to_fatal(self):
        # 保守策略：未识别前缀按 FATAL，避免代码 bug 被反复重试
        assert classify_failure("WHATEVER_UNKNOWN:foo") == FailureCategory.FATAL
        assert classify_failure("") == FailureCategory.FATAL


# ─────────────────────────────────────────────
# 2. 状态机
# ─────────────────────────────────────────────
class TestTaskStatusTransitions:
    def test_recoverable_in_retryable_set(self):
        assert TaskStatus.RECOVERABLE_FAILED in RETRYABLE_TASK_STATUSES
        assert TaskStatus.DONE not in RETRYABLE_TASK_STATUSES
        assert TaskStatus.FAILED not in RETRYABLE_TASK_STATUSES

    def test_running_to_recoverable_allowed(self):
        assert_task_transition(TaskStatus.RUNNING, TaskStatus.RECOVERABLE_FAILED)

    def test_recoverable_to_running_allowed(self):
        assert_task_transition(TaskStatus.RECOVERABLE_FAILED, TaskStatus.RUNNING)

    def test_recoverable_to_failed_allowed(self):
        assert_task_transition(TaskStatus.RECOVERABLE_FAILED, TaskStatus.FAILED)

    def test_recoverable_to_done_disallowed(self):
        with pytest.raises(IllegalTaskTransition):
            assert_task_transition(TaskStatus.RECOVERABLE_FAILED, TaskStatus.DONE)

    def test_failed_remains_terminal(self):
        # FAILED 不允许再变更
        assert ALLOWED_TASK_TRANSITIONS[TaskStatus.FAILED] == frozenset()


# ─────────────────────────────────────────────
# 3. RecoveryConfig 加载与 env 覆盖
# ─────────────────────────────────────────────
class TestRecoveryConfig:
    def test_default_yaml_loads(self, monkeypatch):
        # 临时清除 conftest 的 off 默认值，验证 yaml 默认开启
        monkeypatch.delenv("HARNESS_AUTO_RETRY", raising=False)
        monkeypatch.delenv("HARNESS_MANUAL_RETRY", raising=False)
        reset_recovery_config()
        cfg = load_recovery_config(force=True)
        assert cfg.auto_retry.enabled is True
        assert cfg.manual_intervention.enabled is True
        assert FailureCategory.TRANSIENT in cfg.auto_retry.eligible
        assert FailureCategory.TRANSIENT in cfg.manual_intervention.eligible
        assert FailureCategory.EXHAUSTED in cfg.manual_intervention.eligible

    def test_env_disables_auto_retry(self, monkeypatch):
        # 明确隐去 auto，但 manual 从 yaml 默认读取为 True
        monkeypatch.setenv("HARNESS_AUTO_RETRY", "off")
        monkeypatch.delenv("HARNESS_MANUAL_RETRY", raising=False)
        reset_recovery_config()
        cfg = load_recovery_config(force=True)
        assert cfg.auto_retry.enabled is False
        # manual 不受影响
        assert cfg.manual_intervention.enabled is True

    def test_env_disables_manual(self, monkeypatch):
        monkeypatch.delenv("HARNESS_AUTO_RETRY", raising=False)
        monkeypatch.setenv("HARNESS_MANUAL_RETRY", "off")
        reset_recovery_config()
        cfg = load_recovery_config(force=True)
        assert cfg.manual_intervention.enabled is False

    def test_should_auto_retry_only_eligible(self):
        cfg = RecoveryConfig(
            auto_retry=AutoRetryConfig(
                enabled=True,
                max_attempts=3,
                eligible=(FailureCategory.TRANSIENT,),
            ),
            manual_intervention=ManualInterventionConfig(),
        )
        assert cfg.should_auto_retry(FailureCategory.TRANSIENT) is True
        assert cfg.should_auto_retry(FailureCategory.EXHAUSTED) is False
        assert cfg.should_auto_retry(FailureCategory.FATAL) is False

    def test_max_rewind_per_gate_default_from_yaml(self, monkeypatch):
        """yaml 中 recovery.max_rewind_per_gate 默认值能被加载。"""
        monkeypatch.delenv("HARNESS_MAX_REWIND_PER_GATE", raising=False)
        reset_recovery_config()
        cfg = load_recovery_config(force=True)
        # yaml 现在默认配置为 3
        assert cfg.max_rewind_per_gate == 3

    def test_max_rewind_per_gate_env_override(self, monkeypatch):
        """env HARNESS_MAX_REWIND_PER_GATE 能覆盖 yaml 值。"""
        monkeypatch.setenv("HARNESS_MAX_REWIND_PER_GATE", "5")
        reset_recovery_config()
        cfg = load_recovery_config(force=True)
        assert cfg.max_rewind_per_gate == 5

    def test_max_rewind_per_gate_env_invalid_falls_back(self, monkeypatch):
        """env 给非数值时回退到 yaml 默认值。"""
        monkeypatch.setenv("HARNESS_MAX_REWIND_PER_GATE", "not-a-number")
        reset_recovery_config()
        cfg = load_recovery_config(force=True)
        assert cfg.max_rewind_per_gate == 3

    def test_should_pause_for_manual(self):
        cfg = RecoveryConfig(
            auto_retry=AutoRetryConfig(),
            manual_intervention=ManualInterventionConfig(
                enabled=True,
                eligible=(FailureCategory.TRANSIENT, FailureCategory.EXHAUSTED),
            ),
        )
        assert cfg.should_pause_for_manual(FailureCategory.TRANSIENT) is True
        assert cfg.should_pause_for_manual(FailureCategory.EXHAUSTED) is True
        assert cfg.should_pause_for_manual(FailureCategory.FATAL) is False

    def test_disabled_short_circuits(self):
        cfg = RecoveryConfig(
            auto_retry=AutoRetryConfig(enabled=False),
            manual_intervention=ManualInterventionConfig(enabled=False),
        )
        for cat in FailureCategory:
            assert cfg.should_auto_retry(cat) is False
            assert cfg.should_pause_for_manual(cat) is False


# ─────────────────────────────────────────────
# 4. _terminate 决策路径
# ─────────────────────────────────────────────
def _make_running_task(task_id: str = "019df000-rec-0001") -> str:
    repo.create_task(task_id, "recoverable failure test")
    repo.update_task_gate(task_id, "G2_Arch")
    return task_id


class TestTerminateDecision:
    def test_fatal_goes_to_failed(self, iso_env, monkeypatch):
        # 即便开启所有开关，FATAL 也直接 FAILED
        monkeypatch.setenv("HARNESS_AUTO_RETRY", "on")
        monkeypatch.setenv("HARNESS_MANUAL_RETRY", "on")
        reset_recovery_config()

        tid = _make_running_task("019df000-fatal-0001")
        orch = Orchestrator()
        orch._ensure_loaded()
        orch._terminate(tid, "SCHEMA_INVALID:Foo")

        task = repo.get_task(tid)
        assert task.status == TaskStatus.FAILED.value

    def test_transient_with_auto_off_manual_on_goes_to_recoverable(
        self, iso_env, monkeypatch
    ):
        monkeypatch.setenv("HARNESS_AUTO_RETRY", "off")
        monkeypatch.setenv("HARNESS_MANUAL_RETRY", "on")
        reset_recovery_config()

        tid = _make_running_task("019df000-rec-trans-0001")
        orch = Orchestrator()
        orch._ensure_loaded()
        orch._terminate(tid, "BUDGET_EXCEEDED:Planner@G1 used=$0.5/budget=$0.4")

        task = repo.get_task(tid)
        assert task.status == "RECOVERABLE_FAILED"

        # 校验 task_final 事件含 category
        events = repo.list_events(tid)
        finals = [e for e in events if e.kind == "task_final"]
        assert finals
        last = finals[-1]
        assert last.payload.get("status") == "RECOVERABLE_FAILED"
        assert last.payload.get("category") == "TRANSIENT"
        assert last.payload.get("recoverable") is True

    def test_both_off_goes_to_failed(self, iso_env, monkeypatch):
        monkeypatch.setenv("HARNESS_AUTO_RETRY", "off")
        monkeypatch.setenv("HARNESS_MANUAL_RETRY", "off")
        reset_recovery_config()

        tid = _make_running_task("019df000-rec-bothoff-0001")
        orch = Orchestrator()
        orch._ensure_loaded()
        orch._terminate(tid, "BUDGET_EXCEEDED:Foo")

        task = repo.get_task(tid)
        assert task.status == TaskStatus.FAILED.value

    def test_transient_with_auto_on_schedules_retry(self, iso_env, monkeypatch):
        # auto on 时 _terminate 不写 task_final（事件应是 auto_retry_scheduled）
        monkeypatch.setenv("HARNESS_AUTO_RETRY", "on")
        monkeypatch.setenv("HARNESS_MANUAL_RETRY", "on")
        reset_recovery_config()

        tid = _make_running_task("019df000-rec-auto-0001")
        orch = Orchestrator()
        orch._ensure_loaded()
        orch._terminate(tid, "BUDGET_EXCEEDED:Foo")

        task = repo.get_task(tid)
        # 仍处于 RUNNING（_terminate 决定自动重试时不动 status）
        assert task.status == TaskStatus.RUNNING.value

        events = repo.list_events(tid)
        kinds = [e.kind for e in events]
        assert "auto_retry_scheduled" in kinds
        assert "task_final" not in kinds  # 没写终态

        # 标志位已设置
        assert tid in orch._pending_auto_retry
        assert orch._pending_auto_retry[tid]["category"] == "TRANSIENT"
        assert orch._auto_retry_attempts[tid] == 1

    def test_auto_retry_max_attempts_exhausted_falls_to_manual(
        self, iso_env, monkeypatch
    ):
        monkeypatch.setenv("HARNESS_AUTO_RETRY", "on")
        monkeypatch.setenv("HARNESS_MANUAL_RETRY", "on")
        reset_recovery_config()

        cfg = load_recovery_config(force=True)
        max_attempts = cfg.auto_retry.max_attempts

        tid = _make_running_task("019df000-rec-exhaust-0001")
        orch = Orchestrator()
        orch._ensure_loaded()
        # 模拟自动重试已达上限
        orch._auto_retry_attempts[tid] = max_attempts
        orch._terminate(tid, "BUDGET_EXCEEDED:Foo")

        task = repo.get_task(tid)
        # 已耗尽 → 走人工干预分支 → RECOVERABLE_FAILED
        assert task.status == "RECOVERABLE_FAILED"


# ─────────────────────────────────────────────
# 5. retry_task / abandon_task
# ─────────────────────────────────────────────
class TestRetryAndAbandon:
    def test_retry_requires_recoverable_state(self, iso_env, monkeypatch):
        monkeypatch.setenv("HARNESS_AUTO_RETRY", "off")
        monkeypatch.setenv("HARNESS_MANUAL_RETRY", "on")
        reset_recovery_config()

        tid = _make_running_task("019df000-rec-retry-0001")
        orch = Orchestrator()
        orch._ensure_loaded()
        # 当前是 RUNNING，retry 应拒绝
        with pytest.raises(OrchestratorError) as ei:
            orch.retry_task(tid)
        assert ei.value.code == "INVALID_STATE"

    def test_retry_when_manual_disabled_raises(self, iso_env, monkeypatch):
        monkeypatch.setenv("HARNESS_AUTO_RETRY", "off")
        monkeypatch.setenv("HARNESS_MANUAL_RETRY", "off")
        reset_recovery_config()

        # 手动构造 RECOVERABLE_FAILED 任务（绕过 _terminate）
        tid = _make_running_task("019df000-rec-manual-off-0001")
        repo.finalize_task(tid, TaskStatus.RECOVERABLE_FAILED)

        orch = Orchestrator()
        orch._ensure_loaded()
        with pytest.raises(OrchestratorError) as ei:
            orch.retry_task(tid)
        assert ei.value.code == "MANUAL_RETRY_DISABLED"

    def test_retry_feedback_too_long(self, iso_env, monkeypatch):
        monkeypatch.setenv("HARNESS_AUTO_RETRY", "off")
        monkeypatch.setenv("HARNESS_MANUAL_RETRY", "on")
        reset_recovery_config()
        cfg = load_recovery_config(force=True)
        max_chars = cfg.manual_intervention.feedback_max_chars

        tid = _make_running_task("019df000-rec-long-0001")
        repo.finalize_task(tid, TaskStatus.RECOVERABLE_FAILED)

        orch = Orchestrator()
        orch._ensure_loaded()
        with pytest.raises(OrchestratorError) as ei:
            orch.retry_task(tid, feedback="x" * (max_chars + 10))
        assert ei.value.code == "FEEDBACK_TOO_LONG"

    def test_abandon_recoverable(self, iso_env, monkeypatch):
        monkeypatch.setenv("HARNESS_AUTO_RETRY", "off")
        monkeypatch.setenv("HARNESS_MANUAL_RETRY", "on")
        reset_recovery_config()

        tid = _make_running_task("019df000-rec-abandon-0001")
        repo.finalize_task(tid, TaskStatus.RECOVERABLE_FAILED)

        orch = Orchestrator()
        orch._ensure_loaded()
        orch.abandon_task(tid, reason="not_worth_it")

        task = repo.get_task(tid)
        assert task.status == TaskStatus.FAILED.value

        events = repo.list_events(tid)
        finals = [e for e in events if e.kind == "task_final"]
        last = finals[-1]
        assert last.payload.get("status") == "FAILED"
        assert "USER_ABANDONED" in last.payload.get("reason", "")
        assert last.payload.get("trigger") == "manual_abandon"

    def test_abandon_requires_recoverable_state(self, iso_env, monkeypatch):
        tid = _make_running_task("019df000-rec-abandon-2")
        orch = Orchestrator()
        orch._ensure_loaded()
        with pytest.raises(OrchestratorError) as ei:
            orch.abandon_task(tid)
        assert ei.value.code == "INVALID_STATE"
