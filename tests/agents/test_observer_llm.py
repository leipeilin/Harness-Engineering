"""Phase 2f: Observer `_act_llm` 单元测试。

覆盖：
  1) happy path：LLM 给合法叙事 → delivery_report.md 含硬数据表格 + 叙事段
  2) 硬数据注入正确：DB 里的 llm_calls / task cost / gate 矩阵被读到 prompt 或 report
  3) risks 非空：report 的"已知风险"段用 LLM 给的 bullet；health=YELLOW 被渲染
  4) LLM 抛错 → fallback=stub 降级；delivery_report.md 仍产出（Stub 模板）
  5) 无任何 artifact → 降级 Stub（不调 LLM，不浪费 token）
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from harness.agents import build_agent
from harness.agents.base import AgentContext
from harness.contracts.hemcp import HEMessage
from harness.contracts.loader import load_all
from harness.llm import client as llm_client_mod
from harness.llm.config import reset_config
from harness.storage import db as db_mod
from harness.storage import repo
from harness.storage.models import LLMCall


# ── Fixtures ────────────────────────────────────────────────
@pytest.fixture()
def temp_env(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "harness.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(tmp_path / "artifacts"))
    monkeypatch.setenv("HARNESS_LLM_AGENT_OBSERVER", "on")
    db_mod.reset_engine()
    db_mod.init_db()
    reset_config()
    llm_client_mod.reset_default_client()
    yield tmp_path
    db_mod.reset_engine()
    reset_config()
    llm_client_mod.reset_default_client()


@pytest.fixture()
def observer_ctx(temp_env, tmp_path):
    task_id = "019df600-0000-0000-0000-000000000001"
    # 建 task 并人为注入一条真实的"成本数据"供 Observer 聚合
    repo.create_task(task_id, "Hello World 最小任务")
    # 把 budget / cost 写进 tasks 表
    from harness.storage.models import Task as TaskModel
    from sqlmodel import select

    with db_mod.session_scope() as s:
        task = s.exec(select(TaskModel).where(TaskModel.id == task_id)).one()
        task.requirement = "实现一个 hello 函数，返回 'Hello World'"
        task.budget_usd = 0.5
        task.cost_used_usd = 0.004650
        s.add(task)

    # 注入前置 agent_end 事件（让 gate_matrix 非空）
    for gate, agent, verdict in [
        ("G1_Plan", "Planner", None),
        ("G2_Arch", "Architect", "PASS"),
        ("G3_Gen", "Generator", None),
        ("G4_LintBuild", "Generator", None),
        ("G5_Review", "CodeReviewer", "PASS"),
        ("G6_Security", "SecurityReviewer", "PASS"),
        ("G7_Test", "QA", "PASS"),
    ]:
        repo.append_event(
            task_id,
            "agent_end",
            gate=gate,
            agent=agent,
            payload={"status": "ok", "verdict": verdict},
        )

    # 注入 llm_calls（Observer 会从这里聚合 cost 明细）
    with db_mod.session_scope() as s:
        for i, (agent, model, tin, tout, usd) in enumerate(
            [
                ("Planner", "deepseek-v4-flash", 600, 300, 0.000200),
                ("Architect", "deepseek-v4-pro", 2300, 2700, 0.003200),
                ("Generator", "deepseek-v4-flash", 1300, 700, 0.000400),
                ("CodeReviewer", "deepseek-v4-flash", 1700, 600, 0.000400),
                ("SecurityReviewer", "deepseek-v4-flash", 1800, 200, 0.000300),
                ("QA", "deepseek-v4-flash", 2200, 1100, 0.000150),
            ]
        ):
            s.add(
                LLMCall(
                    call_id=f"call-{i}",
                    task_id=task_id,
                    agent=agent,
                    gate="G_test",
                    model=model,
                    tokens_in=tin,
                    tokens_out=tout,
                    usd=usd,
                    cache_hit=False,
                    status="ok",
                    prompt_hash=f"hash-{i}",
                    duration_ms=1000,
                )
            )

    loaded = load_all()
    contract = loaded.contracts["observer"]
    agent = build_agent("Observer", contract)
    ctx = AgentContext(
        task_id=task_id,
        gate="G8_Deliver",
        artifacts_root=tmp_path / "artifacts",
        contract=contract,
    )
    ctx.task_dir.mkdir(parents=True, exist_ok=True)

    # Observer must_read: test_report.md / review_report.md
    (ctx.task_dir / "taskcard.json").write_text(
        json.dumps(
            {
                "title": "Hello World 最小任务",
                "write_scope": ["artifacts/<task_id>/src/*.py"],
                "acceptance_criteria": ["返回 greeting=Hello World"],
            }
        ),
        encoding="utf-8",
    )
    (ctx.task_dir / "spec.md").write_text(
        "# Spec\n## §4\n### FR-01-hello\n- 返回 greeting=Hello World",
        encoding="utf-8",
    )
    (ctx.task_dir / "feasibility.md").write_text(
        "# Feasibility\nAll PASS.", encoding="utf-8"
    )
    (ctx.task_dir / "CHANGES.md").write_text(
        "# CHANGES\n- 新增 hello() 返回 {'greeting': 'Hello World'}",
        encoding="utf-8",
    )
    (ctx.task_dir / "review_report.md").write_text(
        "# Code Review\n- verdict: PASS\n- contract_alignment: PASS\n"
        "- readability: PASS\n- testability: PASS",
        encoding="utf-8",
    )
    (ctx.task_dir / "review_report_security.md").write_text(
        "# Security Review\n- verdict: PASS\n- 5 维 PASS",
        encoding="utf-8",
    )
    (ctx.task_dir / "test_report.md").write_text(
        "# Test Report\n- verdict: PASS\n- coverage_estimate: 90%",
        encoding="utf-8",
    )
    # 再落盘几个真实 artifact 让 artifacts_index 有东西
    for rel in ("spec.md", "CHANGES.md", "review_report.md", "test_report.md"):
        repo.write_artifact(
            task_id=task_id,
            rel_path=rel,
            data=(ctx.task_dir / rel).read_bytes(),
            owner_agent="__fixture__",
            root=tmp_path / "artifacts",
        )

    msg = HEMessage(
        **{"from": "Orchestrator"},
        to="Observer",
        gate="G8_Deliver",
        intent="deliver",
        payload={},
    )
    return agent, ctx, msg


# ── helpers ─────────────────────────────────────────────────
def _fake_fn(payload: dict[str, Any], *, tokens_in: int = 800, tokens_out: int = 300):
    def _fn(**kwargs):
        return {
            "choices": [{"message": {"content": json.dumps(payload)}}],
            "usage": {
                "prompt_tokens": tokens_in,
                "completion_tokens": tokens_out,
                "total_tokens": tokens_in + tokens_out,
            },
        }

    return _fn


def _inject_completion(fn):
    llm_client_mod.get_default_client()._completion_fn = fn


def _green_payload(**overrides) -> dict[str, Any]:
    base = {
        "headline": "已交付 hello() 最小 walking-skeleton，覆盖 FR-01，测试用例 7 条。",
        "highlights": [
            "实现 FR-01-hello 的 POST /api/v1/hello 端点",
            "代码三维评审全 PASS，安全五维全 PASS",
            "QA 覆盖率 90%（阈值 60%）",
        ],
        "risks": [],
        "next_steps": [
            "在 staging 部署并跑一次 smoke",
            "补充 E_VALIDATION_ERROR 真实错误分支",
        ],
        "health": "GREEN",
    }
    base.update(overrides)
    return base


# ── 用例 ────────────────────────────────────────────────────
def test_observer_llm_happy_path(observer_ctx):
    agent, ctx, msg = observer_ctx
    _inject_completion(_fake_fn(_green_payload()))

    result = agent.run(msg, ctx)

    assert result.status == "ok"
    assert result.verdict is None  # Observer 不做裁决
    paths = {a.path for a in result.artifacts}
    assert paths == {"delivery_report.md"}

    report = (ctx.task_dir / "delivery_report.md").read_text("utf-8")
    # 叙事区
    assert "health: **GREEN**" in report
    assert "已交付 hello() 最小 walking-skeleton" in report
    assert "## 亮点" in report
    assert "POST /api/v1/hello" in report
    assert "## 建议下一步" in report
    # risks 为空时渲染占位
    assert "未识别显著风险" in report

    # 指标
    assert result.metrics["health"] == "GREEN"
    assert result.metrics["highlights"] == 3
    assert result.metrics["risks"] == 0
    assert result.metrics["next_steps"] == 2


def test_observer_llm_injects_hard_data_from_db(observer_ctx):
    """硬数据（成本 / gate 矩阵）从 DB 聚合并渲染到 report。"""
    agent, ctx, msg = observer_ctx
    captured_user_prompt = {"text": ""}

    def _capture_fn(**kwargs):
        captured_user_prompt["text"] = kwargs.get("messages", [{}, {}])[-1].get(
            "content", ""
        )
        return {
            "choices": [{"message": {"content": json.dumps(_green_payload())}}],
            "usage": {"prompt_tokens": 800, "completion_tokens": 300, "total_tokens": 1100},
        }

    _inject_completion(_capture_fn)

    result = agent.run(msg, ctx)

    # prompt 里出现了硬数据
    up = captured_user_prompt["text"]
    assert "Planner" in up and "deepseek-v4-flash" in up
    assert "Architect" in up and "deepseek-v4-pro" in up
    assert "G2_Arch" in up and "CodeReviewer" in up

    # report 里渲染出硬数据表格
    report = (ctx.task_dir / "delivery_report.md").read_text("utf-8")
    assert "| Planner | deepseek-v4-flash |" in report
    assert "| Architect | deepseek-v4-pro |" in report
    # 合计行
    assert "| **合计** |" in report
    # Gate 矩阵
    assert "| G2_Arch | Architect |" in report
    assert "| G7_Test | QA |" in report
    # Observer 自己作为最后一行也被渲染到成本明细表
    # （fixture 里注入了 6 个 llm_calls，Observer 加入后表里应该出现 "Observer" 行）
    assert "| Observer | " in report
    # artifacts index
    assert "`spec.md`" in report
    # total_llm_calls 统计排除 Observer 自己，仍为 6
    assert result.metrics["total_llm_calls"] == 6


def test_observer_llm_yellow_health_with_risks(observer_ctx):
    agent, ctx, msg = observer_ctx
    payload = _green_payload(
        health="YELLOW",
        risks=[
            "E_VALIDATION_ERROR 未实现，QA 用 xfail 标注",
            "输入 name 未做长度校验",
        ],
    )
    _inject_completion(_fake_fn(payload))

    result = agent.run(msg, ctx)

    report = (ctx.task_dir / "delivery_report.md").read_text("utf-8")
    assert "health: **YELLOW**" in report
    assert "E_VALIDATION_ERROR 未实现" in report
    assert "长度校验" in report
    # 有 risks 时不应出现"未识别显著风险"占位
    assert "未识别显著风险" not in report
    assert result.metrics["health"] == "YELLOW"
    assert result.metrics["risks"] == 2


def test_observer_llm_fallback_to_stub_on_error(observer_ctx, monkeypatch):
    agent, ctx, msg = observer_ctx

    def _boom(**kwargs):
        raise RuntimeError("simulated upstream failure")

    _inject_completion(_boom)
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "stub")
    reset_config()

    result = agent.run(msg, ctx)

    assert result.status == "ok"
    assert result.verdict is None
    report = (ctx.task_dir / "delivery_report.md").read_text("utf-8")
    # Stub 模板的特征串
    assert "walking-skeleton stub 产出" in report


def test_observer_llm_no_artifacts_falls_back_to_stub(temp_env, tmp_path):
    """完全没有 artifact 时，Observer 不调 LLM 直接回 Stub。"""
    task_id = "019df601-0000-0000-0000-000000000001"
    repo.create_task(task_id, "empty task")

    loaded = load_all()
    contract = loaded.contracts["observer"]
    agent = build_agent("Observer", contract)
    ctx = AgentContext(
        task_id=task_id,
        gate="G8_Deliver",
        artifacts_root=tmp_path / "artifacts",
        contract=contract,
    )
    ctx.task_dir.mkdir(parents=True, exist_ok=True)
    # pre_run 要求 test_report.md + review_report.md 存在（must_read）
    # 但不写到 artifacts 表；_collect_facts 依赖 artifacts 表是否为空
    (ctx.task_dir / "test_report.md").write_text("# t\n", encoding="utf-8")
    (ctx.task_dir / "review_report.md").write_text("# r\n", encoding="utf-8")

    called = {"n": 0}

    def _should_not_be_called(**kwargs):
        called["n"] += 1
        return {
            "choices": [{"message": {"content": json.dumps(_green_payload())}}],
            "usage": {},
        }

    _inject_completion(_should_not_be_called)

    msg = HEMessage(
        **{"from": "Orchestrator"},
        to="Observer",
        gate="G8_Deliver",
        intent="deliver",
        payload={},
    )

    result = agent.run(msg, ctx)

    assert called["n"] == 0
    report = (ctx.task_dir / "delivery_report.md").read_text("utf-8")
    assert "walking-skeleton stub 产出" in report
