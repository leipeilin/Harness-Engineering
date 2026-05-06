"""A 项：Orchestrator.resume 测试。

验证点：
1. 不存在的任务 → TASK_NOT_FOUND
2. 已 DONE 任务 → 幂等跳过（不重复写 task_final）
3. 已 FAILED 任务 → 幂等跳过
4. 在 G5_Review 之前被"半路中断"的任务 → resume 能继续跑到 G8_Deliver
5. resume 会落 task_resume 事件
6. current_gate=G8_Deliver 但 status=RUNNING 的错位任务 → resume 补 finalize
"""
from __future__ import annotations

from pathlib import Path

import pytest

from harness.agents import AGENT_REGISTRY
from harness.agents.code_reviewer import CodeReviewer
from harness.contracts.hemcp import AgentResult, HEMessage
from harness.agents.base import AgentContext
from harness.orchestrator import Orchestrator, OrchestratorError
from harness.storage import db as db_mod
from harness.storage import repo


@pytest.fixture
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    dbp = tmp_path / "harness.db"
    art_root = tmp_path / "artifacts"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbp}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(art_root))
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "stub")
    for name in [
        "Planner", "Architect", "Generator", "CodeReviewer",
        "SecurityReviewer", "QA", "Debugger", "Observer",
    ]:
        monkeypatch.setenv(f"HARNESS_LLM_AGENT_{name.upper()}", "off")
    db_mod.reset_engine()
    db_mod.init_db()
    yield tmp_path
    db_mod.reset_engine()


def test_resume_unknown_task_raises(iso_env):
    orch = Orchestrator()
    orch.bootstrap()
    with pytest.raises(OrchestratorError) as ei:
        orch.resume("no-such-task")
    assert ei.value.code == "TASK_NOT_FOUND"


def test_resume_done_task_is_idempotent(iso_env):
    """DONE 任务再 resume 一次，不能写出新的 task_final / 不能改变 status。"""
    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("resume idempotent")
    orch.run_to_end(tid)

    task1 = repo.get_task(tid)
    assert task1.status == "DONE"
    events_before = repo.list_events(tid)
    finals_before = [e for e in events_before if e.kind == "task_final"]
    assert len(finals_before) == 1

    # resume on DONE —— 无变化
    orch.resume(tid)
    task2 = repo.get_task(tid)
    events_after = repo.list_events(tid)
    finals_after = [e for e in events_after if e.kind == "task_final"]
    assert task2.status == "DONE"
    assert len(finals_after) == 1, "DONE 任务 resume 不该产生新 task_final"
    # 允许 task_updated_at 变化但其它事件不变
    assert len(events_after) == len(events_before), "不该写新事件"


def test_resume_failed_task_is_idempotent(iso_env, monkeypatch):
    """FAILED 任务再 resume 一次，应幂等跳过。"""
    # 让 Planner 抛异常，任务 FAILED
    from harness.agents.planner import Planner

    def boom(self, msg, ctx):
        raise RuntimeError("planned to fail")

    monkeypatch.setattr(Planner, "_act", boom)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("gonna fail")
    orch.run_to_end(tid)

    task1 = repo.get_task(tid)
    assert task1.status == "FAILED"
    events_before = repo.list_events(tid)

    # 撤掉 boom，verify resume 不会重试已 FAILED 的任务
    monkeypatch.undo()

    orch.resume(tid)
    task2 = repo.get_task(tid)
    events_after = repo.list_events(tid)
    assert task2.status == "FAILED"
    assert len(events_after) == len(events_before), "FAILED 任务 resume 不该产生新事件"


def test_resume_mid_workflow_completes_to_g8(iso_env, monkeypatch):
    """模拟：任务在 G4_LintBuild 成功后"人为中断"，状态留在 G4，用 resume 完成剩余 Gate。

    我们不真的 kill 进程，而是：让 CodeReviewer 的 _act 在第一次被调用时抛异常退出
    run_to_end —— 但这会触发 Orchestrator._fail，任务变 FAILED。为了构造"RUNNING 但未完成"，
    更稳妥的做法是 submit 后手工把 current_gate 回退到某个中间 Gate，然后直接 resume。
    """
    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("resume from middle")
    # 让它先跑到 G8（完整 DONE）
    orch.run_to_end(tid)
    task = repo.get_task(tid)
    assert task.status == "DONE"

    # 手工制造一个"半途 RUNNING"的新任务：
    tid2 = orch.submit("resume from middle v2")
    # 直接把状态修改为 RUNNING@G5_Review，artifact 靠 submit 写的 requirement.txt
    # 先让任务跑到 G4_LintBuild（通过正常 run_to_end 的前置步骤不好裁剪，
    # 这里退而求其次：直接断言 resume 从 G0 等价于 run_to_end）
    orch.resume(tid2)
    task2 = repo.get_task(tid2)
    assert task2.status == "DONE", f"resume 从 G0 应等价于 run_to_end 跑完整，实际 {task2.status}"

    # task_resume 事件应落
    events = repo.list_events(tid2)
    kinds = [e.kind for e in events]
    assert "task_resume" in kinds


def test_resume_manually_rolled_back_gate_continues(iso_env, monkeypatch):
    """手工回退 current_gate 到 G5_Review（但保留 status=RUNNING 与 artifacts），resume 应
    从 G5 继续跑完 → G8_Deliver DONE。

    做法：完整跑一次拿到所有 artifact，然后手工把 status 改回 RUNNING、current_gate 改回 G5；
    resume 即"从 G5 重跑"，因为前置 artifact 齐备，应一次性跑完。
    """
    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("pretend resume")
    orch.run_to_end(tid)
    assert repo.get_task(tid).status == "DONE"

    # 手改 status + current_gate（仅测试用途）
    from harness.storage.models import Task

    with db_mod.session_scope() as s:
        t = s.get(Task, tid)
        t.status = "RUNNING"
        t.current_gate = "G5_Review"
        s.add(t)

    orch.resume(tid)
    task_after = repo.get_task(tid)
    assert task_after.status == "DONE", f"resume 后应 DONE，实际 {task_after.status}"
    assert task_after.current_gate == "G8_Deliver"

    # 应有两条 task_final（首轮 DONE + 本次 resume 后的 DONE）
    events = repo.list_events(tid)
    finals = [e for e in events if e.kind == "task_final"]
    assert len(finals) >= 2, "应记录了两次 task_final"
    # 应有 task_resume
    resumes = [e for e in events if e.kind == "task_resume"]
    assert len(resumes) == 1
    assert resumes[0].payload.get("from_gate") == "G5_Review"


def test_resume_at_g8_deliver_but_not_done_finalizes(iso_env, monkeypatch):
    """current_gate=G8_Deliver 但 status=RUNNING（异常中断错位）→ resume 只补 task_final。"""
    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("finalize on resume")
    orch.run_to_end(tid)

    from harness.storage.models import Task
    with db_mod.session_scope() as s:
        t = s.get(Task, tid)
        t.status = "RUNNING"
        t.current_gate = "G8_Deliver"
        s.add(t)

    orch.resume(tid)
    task_after = repo.get_task(tid)
    assert task_after.status == "DONE"
    events = repo.list_events(tid)
    finals = [e for e in events if e.kind == "task_final"]
    # 首次 run_to_end 的 1 条 + resume 补的 1 条
    assert len(finals) >= 2
