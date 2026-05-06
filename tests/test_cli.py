"""CLI 单元测试（typer CliRunner）。"""
from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from harness.cli.app import app
from harness.storage import db as db_mod

runner = CliRunner()


@pytest.fixture
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    dbp = tmp_path / "harness.db"
    art_root = tmp_path / "artifacts"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbp}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(art_root))
    db_mod.reset_engine()
    db_mod.init_db()
    yield tmp_path
    db_mod.reset_engine()


def test_help_ok():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "task" in result.stdout


def test_task_status_not_found(iso_env):
    result = runner.invoke(app, ["task", "status", "no-such-id"])
    assert result.exit_code == 1
    assert "TASK_NOT_FOUND" in (result.stdout + (result.output or ""))


def test_task_submit_and_status(iso_env):
    req = iso_env / "req.txt"
    req.write_text("实现一个 hello 函数", encoding="utf-8")
    result = runner.invoke(app, ["task", "submit", str(req)])
    assert result.exit_code == 0, result.output
    assert "G8_Deliver" in result.stdout

    # 找到刚才的 task_id
    from harness.storage import repo

    tasks = repo.list_tasks()
    assert tasks, "至少应有一条任务"
    tid = tasks[0].id

    # status
    r2 = runner.invoke(app, ["task", "status", tid])
    assert r2.exit_code == 0
    assert tid in r2.stdout

    # timeline
    r3 = runner.invoke(app, ["task", "timeline", tid])
    assert r3.exit_code == 0

    # artifacts
    r4 = runner.invoke(app, ["task", "artifacts", tid])
    assert r4.exit_code == 0
    assert "taskcard.json" in r4.stdout


def test_task_list_empty_ok(iso_env):
    r = runner.invoke(app, ["task", "list"])
    assert r.exit_code == 0
    assert "Tasks" in r.stdout


# ─────────────────────────────────────────────────────────────
# 小账 1 / B 项：events / show / resume 三个新命令
# ─────────────────────────────────────────────────────────────
def test_task_events_and_filter(iso_env):
    req = iso_env / "req.txt"
    req.write_text("需求：events 过滤测试", encoding="utf-8")
    r = runner.invoke(app, ["task", "submit", str(req)])
    assert r.exit_code == 0

    from harness.storage import repo

    tid = repo.list_tasks()[0].id

    # 无过滤：应显示所有事件表头
    r1 = runner.invoke(app, ["task", "events", tid])
    assert r1.exit_code == 0
    assert "Events" in r1.stdout

    # --tail 3
    r2 = runner.invoke(app, ["task", "events", tid, "--tail", "3"])
    assert r2.exit_code == 0
    # 末尾 3 条里应含 task_final
    assert "task_final" in r2.stdout

    # --kind 过滤：只看 gate_enter
    r3 = runner.invoke(app, ["task", "events", tid, "--kind", "gate_enter"])
    assert r3.exit_code == 0
    assert "gate_enter" in r3.stdout
    # 不应出现其它 kind（表头除外）
    assert "agent_start" not in r3.stdout

    # --payload 展开
    r4 = runner.invoke(app, ["task", "events", tid, "--kind", "task_final", "--payload"])
    assert r4.exit_code == 0
    assert "DONE" in r4.stdout  # payload 里应有 status=DONE

    # 不存在的任务 → TASK_NOT_FOUND
    r5 = runner.invoke(app, ["task", "events", "no-such"])
    assert r5.exit_code == 1
    assert "TASK_NOT_FOUND" in (r5.stdout + (r5.output or ""))


def test_task_show(iso_env):
    req = iso_env / "req.txt"
    req.write_text("show 命令测试", encoding="utf-8")
    runner.invoke(app, ["task", "submit", str(req)])

    from harness.storage import repo

    tid = repo.list_tasks()[0].id

    r = runner.invoke(app, ["task", "show", tid])
    assert r.exit_code == 0
    assert "Cost & Budget" in r.stdout
    assert "used_usd" in r.stdout
    assert "llm_calls" in r.stdout


def test_task_resume_done_noop(iso_env):
    """对 DONE 任务 resume 应当返回成功且提示 '已 DONE'。"""
    req = iso_env / "req.txt"
    req.write_text("resume 幂等测试", encoding="utf-8")
    runner.invoke(app, ["task", "submit", str(req)])

    from harness.storage import repo

    tid = repo.list_tasks()[0].id
    r = runner.invoke(app, ["task", "resume", tid])
    assert r.exit_code == 0
    assert "已 DONE" in r.stdout or "DONE" in r.stdout


def test_task_resume_failed_fails_fast(iso_env, monkeypatch):
    """FAILED 任务 resume 应报 TASK_TERMINATED。"""
    # 让 Planner 抛异常 → 任务 FAILED
    from harness.agents.planner import Planner

    def boom(self, msg, ctx):
        raise RuntimeError("fail on purpose")

    monkeypatch.setattr(Planner, "_act", boom)

    req = iso_env / "req.txt"
    req.write_text("gonna fail", encoding="utf-8")
    # submit 会 exit=1
    r = runner.invoke(app, ["task", "submit", str(req)])
    assert r.exit_code == 1

    monkeypatch.undo()

    from harness.storage import repo

    tid = repo.list_tasks()[0].id
    r2 = runner.invoke(app, ["task", "resume", tid])
    assert r2.exit_code == 1
    assert "TASK_TERMINATED" in (r2.stdout + (r2.output or ""))
