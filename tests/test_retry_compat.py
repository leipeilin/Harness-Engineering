"""Bug1 & Bug2 回归测试：retry_task must_read 兼容性回退 + 重试计数切片。

Bug1：当 contract 在新版本里新增 must_read（如 C2 引入的 impl_plan.md），
      历史 RECOVERABLE_FAILED 任务的 task_dir 里没有该 artifact 时，
      retry_task 应该自动回退到能产出该 artifact 的最早 Gate，
      而不是从 current_gate 直接重跑导致 PreconditionFailed。

Bug2：前端"已自动重试 N 次"应只统计**当前一轮**手动重试以来发生的
      auto_retry_scheduled 事件，不能累加历史轮次。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from harness.contracts.states import TaskStatus
from harness.llm.config import reset_config
from harness.orchestrator import Orchestrator, reset_recovery_config
from harness.storage import db as db_mod
from harness.storage import repo


@pytest.fixture
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    dbp = tmp_path / "harness.db"
    art_root = tmp_path / "artifacts"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbp}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(art_root))
    monkeypatch.setenv("HARNESS_AUTO_RETRY", "on")
    monkeypatch.setenv("HARNESS_MANUAL_RETRY", "on")
    db_mod.reset_engine()
    db_mod.init_db()
    reset_config()
    reset_recovery_config()
    yield art_root
    db_mod.reset_engine()
    reset_config()
    reset_recovery_config()


# ─────────────────────────────────────────────
# Bug1: must_read 兼容性回退
# ─────────────────────────────────────────────
class TestRetryGateRewind:
    def test_resolve_retry_gate_no_missing_keeps_current(self, iso_env):
        """task_dir 上游产物齐全时 retry_task 应保持 current_gate 不变。"""
        art_root: Path = iso_env
        tid = "019df111-retry-ok-0001"
        repo.create_task(tid, "compat test")

        # 手工写齐 G3_Gen Generator must_read 所需的全部 artifact
        task_dir = art_root / tid
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / "spec.md").write_text("# spec", encoding="utf-8")
        (task_dir / "interfaces.yaml").write_text("a: b\n", encoding="utf-8")
        (task_dir / "impl_plan.md").write_text("# plan", encoding="utf-8")

        orch = Orchestrator()
        orch._ensure_loaded()

        target, missing = orch._resolve_retry_gate(tid, "G3_Gen")
        assert target == "G3_Gen"
        assert missing == []

    def test_resolve_retry_gate_missing_impl_plan_rewinds_to_arch(self, iso_env):
        """老任务缺 impl_plan.md 时，retry_task 起点应回退到 G2_Arch。"""
        art_root: Path = iso_env
        tid = "019df111-retry-missing-0001"
        repo.create_task(tid, "compat test")

        # 故意只写 spec/interfaces，不写 impl_plan.md（模拟 C2 之前的旧任务）
        task_dir = art_root / tid
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / "spec.md").write_text("# spec", encoding="utf-8")
        (task_dir / "interfaces.yaml").write_text("a: b\n", encoding="utf-8")

        orch = Orchestrator()
        orch._ensure_loaded()

        target, missing = orch._resolve_retry_gate(tid, "G3_Gen")
        assert target == "G2_Arch", f"应回退到 G2_Arch（产出 impl_plan.md），实际 {target}"
        assert "impl_plan.md" in missing

    def test_resolve_retry_gate_no_must_read_keeps_current(self, iso_env):
        """G0_Intake/G1_Plan 等 must_read 为空的 Gate 不会触发回退。"""
        art_root: Path = iso_env
        tid = "019df111-retry-noread-0001"
        repo.create_task(tid, "compat test")

        orch = Orchestrator()
        orch._ensure_loaded()

        target, missing = orch._resolve_retry_gate(tid, "G0_Intake")
        # G0_Intake 的 Planner contract must_read 仅 requirement.txt
        # 这里没造 requirement.txt → 应回退到能产出它的 Gate
        # 但 G0_Intake 本身就产出 requirement.txt，所以 earliest_idx == current_idx → 不回退
        assert target == "G0_Intake"

    def test_retry_task_records_rewound_in_event(self, iso_env, monkeypatch):
        """retry_task 真正触发回退时，task_retry 事件 payload 应记录回退原因。"""
        art_root: Path = iso_env
        tid = "019df111-retry-event-0001"
        repo.create_task(tid, "compat test")

        # 把任务推进到 G3_Gen 并伪造 RECOVERABLE_FAILED 状态
        task_dir = art_root / tid
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / "spec.md").write_text("# spec", encoding="utf-8")
        (task_dir / "interfaces.yaml").write_text("a: b\n", encoding="utf-8")
        # 故意不写 impl_plan.md
        repo.update_task_gate(tid, "G3_Gen")
        repo.finalize_task(tid, TaskStatus.RECOVERABLE_FAILED)

        orch = Orchestrator()
        orch._ensure_loaded()

        # 替换 _drive 为 noop，避免真正驱动流水线（仅校验状态切换与事件）
        called: dict[str, str] = {}

        def _fake_drive(task_id: str, start_gate: str) -> None:
            called["task_id"] = task_id
            called["start_gate"] = start_gate

        monkeypatch.setattr(orch, "_drive", _fake_drive)

        orch.retry_task(tid)

        # 真正从 G2_Arch 起跑而不是 G3_Gen
        assert called["start_gate"] == "G2_Arch"

        # task 的 current_gate 也已被 update 到 G2_Arch
        task = repo.get_task(tid)
        assert task.current_gate == "G2_Arch"

        # task_retry 事件 payload 含 rewound_from_missing_must_read
        events = repo.list_events(tid)
        retry_evs = [e for e in events if e.kind == "task_retry"]
        assert len(retry_evs) == 1
        payload = retry_evs[0].payload
        assert "impl_plan.md" in (payload.get("rewound_from_missing_must_read") or [])
        # from_gate 是新的（已回退的）gate
        assert payload.get("from_gate") == "G2_Arch"


# ─────────────────────────────────────────────
# Bug2: 自动重试计数切片
# ─────────────────────────────────────────────
class TestAutoRetryCountSliced:
    def test_extract_failure_info_only_counts_after_last_task_retry(
        self, iso_env
    ):
        """模拟两轮重试：第一轮 3 次自动重试 → manual retry → 第二轮 3 次自动重试。
        前端读到的 auto_retry_attempts 应该是 3 而不是 6。
        """
        from web.server import _extract_failure_info

        tid = "019df222-counter-0001"
        repo.create_task(tid, "counter test")

        # 第一轮：3 次 auto_retry_scheduled
        for i in range(3):
            repo.append_event(
                tid,
                "auto_retry_scheduled",
                payload={"attempt": i + 1, "round": 1},
            )

        # 用户手动重试 → 写 task_retry 切片标记
        repo.append_event(
            tid,
            "task_retry",
            payload={"attempt_id": "round2", "from_gate": "G3_Gen", "trigger": "manual"},
        )

        # 第二轮：3 次 auto_retry_scheduled
        for i in range(3):
            repo.append_event(
                tid,
                "auto_retry_scheduled",
                payload={"attempt": i + 1, "round": 2},
            )

        # 写 task_final 让 _extract_failure_info 进入扫描分支
        repo.append_event(
            tid,
            "task_final",
            payload={
                "status": TaskStatus.RECOVERABLE_FAILED.value,
                "reason": "AGENT_EXCEPTION:Generator: simulated",
                "category": "TRANSIENT",
                "recoverable": True,
            },
        )

        _, _, retry_attempts, _ = _extract_failure_info(tid)
        assert retry_attempts == 3, (
            f"应只统计最近一次 task_retry 后的 auto_retry_scheduled，"
            f"实际 {retry_attempts}（说明仍在累加历史轮次）"
        )

    def test_extract_failure_info_no_task_retry_counts_all(self, iso_env):
        """没有 task_retry 事件（首次失败）时应全部计数，与历史行为兼容。"""
        from web.server import _extract_failure_info

        tid = "019df222-counter-fresh-0001"
        repo.create_task(tid, "counter test")

        for i in range(3):
            repo.append_event(
                tid,
                "auto_retry_scheduled",
                payload={"attempt": i + 1},
            )
        repo.append_event(
            tid,
            "task_final",
            payload={
                "status": TaskStatus.RECOVERABLE_FAILED.value,
                "reason": "AGENT_EXCEPTION:Foo",
                "category": "TRANSIENT",
                "recoverable": True,
            },
        )

        _, _, retry_attempts, _ = _extract_failure_info(tid)
        assert retry_attempts == 3
