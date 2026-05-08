"""澄清交互（Clarification）流程测试。

验证点：
1. AgentResult 支持 needs_clarification 状态
2. Planner 返回 needs_clarification 时任务进入 CLARIFYING 状态
3. CLARIFYING 任务再次 run_to_end 幂等跳过
4. resume_after_clarification 未知任务 → TASK_NOT_FOUND
5. resume_after_clarification 非 CLARIFYING 任务 → INVALID_STATE
6. resume_after_clarification 写入答复并恢复 RUNNING，继续跑到 DONE
7. repo.set_clarification_questions 正确切换状态并写入问题
8. repo.set_clarification_answer 正确写入答复并恢复 RUNNING
9. clarification_needed 事件被正确落盘
10. clarification_received 事件在恢复后被落盘
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from harness.agents.base import AgentContext
from harness.contracts.hemcp import AgentResult, HEMessage
from harness.orchestrator import Orchestrator, OrchestratorError
from harness.storage import db as db_mod
from harness.storage import repo


# ─────────────────────────────────────────────────────────────
# Fixture
# ─────────────────────────────────────────────────────────────

@pytest.fixture
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """隔离的数据库 + artifact 目录 + 强制 stub 模式。"""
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


# ─────────────────────────────────────────────────────────────
# 1. AgentResult 支持 needs_clarification
# ─────────────────────────────────────────────────────────────

def test_agent_result_needs_clarification_status():
    """AgentResult 应接受 needs_clarification 作为合法 status。"""
    result = AgentResult(status="needs_clarification", verdict=None)
    assert result.status == "needs_clarification"


def test_agent_result_all_statuses_valid():
    """ok / fail / needs_clarification 三种 status 均合法。"""
    for s in ("ok", "fail", "needs_clarification"):
        r = AgentResult(status=s, verdict=None)
        assert r.status == s


# ─────────────────────────────────────────────────────────────
# 2. Planner 返回 needs_clarification → 任务进入 CLARIFYING
# ─────────────────────────────────────────────────────────────

def _make_clarifying_planner():
    """返回一个 monkeypatch 用的 Planner._act 替换函数，模拟 LLM 提出澄清问题。"""
    def _act_clarify(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        questions_payload = {
            "task_id": ctx.task_id,
            "questions": ["请描述目标用户是谁？", "预期的技术栈是什么？"],
            "title_draft": "待澄清任务",
        }
        art = self.write(
            ctx,
            "clarification_request.json",
            json.dumps(questions_payload, ensure_ascii=False, indent=2).encode(),
        )
        return AgentResult(
            status="needs_clarification",
            verdict=None,
            artifacts=[art],
            reason_chain=["Planner: 需求存在歧义，需要澄清"],
        )
    return _act_clarify


def test_planner_needs_clarification_sets_clarifying_status(iso_env, monkeypatch):
    """Planner 返回 needs_clarification 时，任务状态应变为 CLARIFYING。"""
    from harness.agents.planner import Planner

    monkeypatch.setattr(Planner, "_act", _make_clarifying_planner())

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("帮我做一个网站")
    orch.run_to_end(tid)

    task = repo.get_task(tid)
    assert task.status == "CLARIFYING", f"期望 CLARIFYING，实际 {task.status}"
    assert task.current_gate == "G1_Plan"


def test_clarifying_task_has_questions(iso_env, monkeypatch):
    """CLARIFYING 任务应有 clarification_questions 字段。"""
    from harness.agents.planner import Planner

    monkeypatch.setattr(Planner, "_act", _make_clarifying_planner())

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("模糊需求")
    orch.run_to_end(tid)

    task = repo.get_task(tid)
    assert task.clarification_questions is not None
    payload = json.loads(task.clarification_questions)
    assert "questions" in payload
    assert len(payload["questions"]) == 2


def test_clarifying_task_has_clarification_needed_event(iso_env, monkeypatch):
    """CLARIFYING 任务应落 clarification_needed 事件。"""
    from harness.agents.planner import Planner

    monkeypatch.setattr(Planner, "_act", _make_clarifying_planner())

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("模糊需求")
    orch.run_to_end(tid)

    events = repo.list_events(tid)
    kinds = [e.kind for e in events]
    assert "clarification_needed" in kinds


# ─────────────────────────────────────────────────────────────
# 3. CLARIFYING 任务再次 run_to_end 幂等跳过
# ─────────────────────────────────────────────────────────────

def test_run_to_end_on_clarifying_task_is_idempotent(iso_env, monkeypatch):
    """CLARIFYING 状态的任务再次调用 run_to_end 应幂等跳过，不产生新事件。"""
    from harness.agents.planner import Planner

    monkeypatch.setattr(Planner, "_act", _make_clarifying_planner())

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("模糊需求")
    orch.run_to_end(tid)

    events_before = repo.list_events(tid)
    orch.run_to_end(tid)  # 再次调用
    events_after = repo.list_events(tid)

    assert len(events_after) == len(events_before), "CLARIFYING 任务 run_to_end 不该产生新事件"
    assert repo.get_task(tid).status == "CLARIFYING"


# ─────────────────────────────────────────────────────────────
# 4 & 5. resume_after_clarification 错误场景
# ─────────────────────────────────────────────────────────────

def test_resume_after_clarification_unknown_task(iso_env):
    """未知任务 → TASK_NOT_FOUND。"""
    orch = Orchestrator()
    orch.bootstrap()
    with pytest.raises(OrchestratorError) as ei:
        orch.resume_after_clarification("no-such-task", "答复内容")
    assert ei.value.code == "TASK_NOT_FOUND"


def test_resume_after_clarification_non_clarifying_task(iso_env):
    """非 CLARIFYING 状态的任务 → INVALID_STATE。"""
    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("正常任务")
    orch.run_to_end(tid)

    assert repo.get_task(tid).status == "DONE"
    with pytest.raises(OrchestratorError) as ei:
        orch.resume_after_clarification(tid, "答复内容")
    assert ei.value.code == "INVALID_STATE"


# ─────────────────────────────────────────────────────────────
# 6. resume_after_clarification 完整流程
# ─────────────────────────────────────────────────────────────

def test_resume_after_clarification_completes_task(iso_env, monkeypatch):
    """完整澄清流程：Planner 提问 → 用户答复 → 任务跑完 DONE。"""
    from harness.agents.planner import Planner

    call_count = {"n": 0}

    def _act_first_clarify_then_ok(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        call_count["n"] += 1
        if call_count["n"] == 1:
            # 第一次：提出澄清问题
            questions_payload = {
                "task_id": ctx.task_id,
                "questions": ["目标用户是谁？"],
                "title_draft": "待澄清",
            }
            art = self.write(
                ctx,
                "clarification_request.json",
                json.dumps(questions_payload, ensure_ascii=False, indent=2).encode(),
            )
            return AgentResult(
                status="needs_clarification",
                verdict=None,
                artifacts=[art],
            )
        else:
            # 第二次（收到答复后）：正常生成 taskcard
            taskcard = {
                "id": ctx.task_id,
                "title": "已澄清的任务",
                "write_scope": [f"artifacts/{ctx.task_id}/src/"],
                "acceptance_criteria": ["功能正常", "有测试"],
                "requirement_digest": "已澄清",
            }
            art = self.write(
                ctx,
                "taskcard.json",
                json.dumps(taskcard, ensure_ascii=False, indent=2).encode(),
            )
            return AgentResult(status="ok", verdict=None, artifacts=[art])

    monkeypatch.setattr(Planner, "_act", _act_first_clarify_then_ok)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("模糊需求，需要澄清")
    orch.run_to_end(tid)

    # 第一阶段：CLARIFYING
    assert repo.get_task(tid).status == "CLARIFYING"

    # 用户提交答复
    orch.resume_after_clarification(tid, "目标用户是企业内部开发者，技术栈用 Python + FastAPI")

    # 第二阶段：应跑完 DONE
    task = repo.get_task(tid)
    assert task.status == "DONE", f"期望 DONE，实际 {task.status}"
    assert task.clarification_answer == "目标用户是企业内部开发者，技术栈用 Python + FastAPI"


def test_resume_after_clarification_records_events(iso_env, monkeypatch):
    """resume_after_clarification 应落 clarification_received 事件。"""
    from harness.agents.planner import Planner

    call_count = {"n": 0}

    def _act(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        call_count["n"] += 1
        if call_count["n"] == 1:
            questions_payload = {"task_id": ctx.task_id, "questions": ["Q1"], "title_draft": "t"}
            art = self.write(ctx, "clarification_request.json",
                             json.dumps(questions_payload).encode())
            return AgentResult(status="needs_clarification", verdict=None, artifacts=[art])
        taskcard = {"id": ctx.task_id, "title": "t", "write_scope": [f"artifacts/{ctx.task_id}/src/"],
                    "acceptance_criteria": ["c1", "c2"], "requirement_digest": "r"}
        art = self.write(ctx, "taskcard.json", json.dumps(taskcard).encode())
        return AgentResult(status="ok", verdict=None, artifacts=[art])

    monkeypatch.setattr(Planner, "_act", _act)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("需要澄清的需求")
    orch.run_to_end(tid)
    orch.resume_after_clarification(tid, "我的答复")

    events = repo.list_events(tid)
    kinds = [e.kind for e in events]
    assert "clarification_received" in kinds, f"缺少 clarification_received 事件，实际: {kinds}"


# ─────────────────────────────────────────────────────────────
# 7 & 8. repo 层方法
# ─────────────────────────────────────────────────────────────

def test_repo_set_clarification_questions(iso_env):
    """set_clarification_questions 应将任务状态切换为 CLARIFYING 并写入问题。"""
    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("测试任务")

    questions_json = json.dumps({"questions": ["Q1", "Q2"]})
    repo.set_clarification_questions(tid, questions_json)

    task = repo.get_task(tid)
    assert task.status == "CLARIFYING"
    assert task.clarification_questions == questions_json


def test_repo_set_clarification_answer(iso_env):
    """set_clarification_answer 应写入答复并将状态恢复为 RUNNING。"""
    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("测试任务")

    repo.set_clarification_questions(tid, json.dumps({"questions": ["Q1"]}))
    assert repo.get_task(tid).status == "CLARIFYING"

    repo.set_clarification_answer(tid, "用户的答复内容")
    task = repo.get_task(tid)
    assert task.status == "RUNNING"
    assert task.clarification_answer == "用户的答复内容"
