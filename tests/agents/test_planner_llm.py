"""Phase 1: Planner `_act_llm` 单元测试。

- 默认走 Stub（HARNESS_LLM_AGENT_PLANNER=off by conftest）
- 本文件内的用例显式打开开关 + 注入 fake completion_fn
- 覆盖：
    1) happy path：LLM 返回合法 JSON → taskcard.json 字段正确
    2) fallback=stub：LLM 调用抛错 → BaseAgent.run 自动回退 Stub 并仍产出 taskcard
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
    # 显式打开 Planner 的 LLM 开关（覆盖 conftest 的 off 默认值）
    monkeypatch.setenv("HARNESS_LLM_AGENT_PLANNER", "on")
    db_mod.reset_engine()
    db_mod.init_db()
    reset_config()
    llm_client_mod.reset_default_client()
    yield tmp_path
    db_mod.reset_engine()
    reset_config()
    llm_client_mod.reset_default_client()


@pytest.fixture()
def planner_ctx(temp_env, tmp_path):
    task_id = "019df100-0000-0000-0000-000000000001"
    repo.create_task(task_id, "Add a hello() function that returns 'ok' plus tests")
    loaded = load_all()
    contract = loaded.contracts["planner"]
    agent = build_agent("Planner", contract)
    ctx = AgentContext(
        task_id=task_id,
        gate="G1_Plan",
        artifacts_root=tmp_path / "artifacts",
        contract=contract,
    )
    ctx.task_dir.mkdir(parents=True, exist_ok=True)
    # Planner 的 must_read 是 requirement.txt —— 写一份
    (ctx.task_dir / "requirement.txt").write_text(
        "Add a hello() function that returns 'ok' plus tests", encoding="utf-8"
    )
    msg = HEMessage(
        **{"from": "Orchestrator"},
        to="Planner",
        gate="G1_Plan",
        intent="plan_task",
        payload={
            "requirement": "Add a hello() function that returns 'ok' plus tests",
            "title": "hello-ok",
        },
    )
    return agent, ctx, msg


# ── Fake completion helpers ─────────────────────────────────
def _fake_fn(payload: dict[str, Any], *, tokens_in: int = 120, tokens_out: int = 80):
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
    """把 fake fn 塞给默认 LLMClient 单例。"""
    client = llm_client_mod.get_default_client()
    client._completion_fn = fn


# ── 用例 ────────────────────────────────────────────────────
def test_planner_llm_happy_path(planner_ctx):
    agent, ctx, msg = planner_ctx
    llm_payload = {
        "title": "Add hello() returning ok with tests",
        "write_scope": [
            f"artifacts/{ctx.task_id}/src/",
            f"artifacts/{ctx.task_id}/tests/",
            f"artifacts/{ctx.task_id}/CHANGES.md",
        ],
        "acceptance_criteria": [
            "pytest 用例覆盖 hello() 返回 'ok'",
            "CHANGES.md 记录新增 hello() 函数",
        ],
        "reasoning": "需求只有 1 个可测行为，按 walking-skeleton 拟 3 条 scope",
    }
    _inject_completion(_fake_fn(llm_payload, tokens_in=150, tokens_out=60))

    result = agent.run(msg, ctx)

    assert result.status == "ok"
    assert len(result.artifacts) == 1
    assert result.artifacts[0].path == "taskcard.json"
    taskcard = json.loads((ctx.task_dir / "taskcard.json").read_text("utf-8"))
    assert taskcard["id"] == ctx.task_id
    assert taskcard["title"] == llm_payload["title"]
    assert taskcard["acceptance_criteria"] == llm_payload["acceptance_criteria"]
    assert taskcard["planner_reasoning"].startswith("需求只有")

    # 记账写入了一行 llm_calls
    from sqlmodel import select

    with db_mod.session_scope() as s:
        rows = list(s.exec(select(LLMCall).where(LLMCall.task_id == ctx.task_id)).all())
    assert len(rows) == 1
    row = rows[0]
    assert row.agent == "Planner"
    assert row.gate == "G1_Plan"
    assert row.model == "deepseek-v4-flash"
    assert row.tokens_in == 150
    assert row.tokens_out == 60
    assert row.status == "ok"
    assert row.cache_hit is False
    assert row.usd > 0  # 有真实价档


def test_planner_llm_fallback_to_stub_on_error(planner_ctx, monkeypatch):
    """LLM 调用抛错时，默认 fallback=stub 应让 run() 回退到 Stub 实现。"""
    agent, ctx, msg = planner_ctx

    def _boom(**kwargs):
        raise RuntimeError("simulated upstream failure")

    _inject_completion(_boom)
    # 显式保证 fallback=stub
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "stub")
    reset_config()

    result = agent.run(msg, ctx)

    # 仍然产出 taskcard.json（Stub 路径）
    assert result.status == "ok"
    assert result.artifacts[0].path == "taskcard.json"
    taskcard = json.loads((ctx.task_dir / "taskcard.json").read_text("utf-8"))
    # Stub 版标题来自 msg.payload["title"]
    assert taskcard["title"] == "hello-ok"
    # Stub 路径不写 planner_reasoning
    assert "planner_reasoning" not in taskcard
