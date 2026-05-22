"""方案 A 专项测试：Planner 任务卡扩展 4 字段 + Architect 注入。

覆盖：
1. PlannerOutput schema：4 个新字段默认空，向后兼容
2. Planner Stub 路径：taskcard 含 4 字段（空默认）
3. Planner LLM 路径：4 字段被 LLM 填的内容能落到 taskcard
4. Planner LLM 路径：旧 LLM 输出（不带 4 字段）仍能解析（向后兼容）
5. Architect prompt 渲染：4 字段非空时能在 prompt 中出现
6. Architect prompt 渲染：4 字段为空时优雅退化（不出现空标题）
7. "你来决定"型授权：Planner Stub 行为不破坏（这一条为 LLM prompt 的契约性提示，
   实际 LLM 行为由 prompt 文案保证，本测试只验证 prompt 文案中包含正确的引导）
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from harness.agents import build_agent
from harness.agents.base import AgentContext
from harness.agents.prompts import render
from harness.contracts.hemcp import HEMessage
from harness.contracts.loader import load_all
from harness.llm import PlannerOutput
from harness.llm import client as llm_client_mod
from harness.llm.config import reset_config
from harness.storage import db as db_mod
from harness.storage import repo


# ─── 1. schema 默认值 ───────────────────────────────────────
def test_planner_output_extension_fields_default_empty():
    """旧 LLM 输出不带 4 个新字段，应当解析成功且默认为空。"""
    payload = {
        "title": "demo",
        "write_scope": ["artifacts/x/src/"],
        "acceptance_criteria": ["a", "b"],
        "reasoning": "",
        "questions": [],
    }
    out = PlannerOutput.model_validate(payload)
    assert out.non_functional_requirements == []
    assert out.assumptions == []
    assert out.open_questions == []
    assert out.context_hints == {}


def test_planner_output_extension_fields_filled():
    """新 LLM 输出带 4 字段时，结构化字段应被正确捕获。"""
    payload = {
        "title": "blog",
        "write_scope": ["artifacts/x/src/"],
        "acceptance_criteria": ["c1", "c2"],
        "reasoning": "",
        "questions": [],
        "non_functional_requirements": ["单用户", "Basic Auth"],
        "assumptions": ["前端 Vue 3 + Vite"],
        "open_questions": ["是否需要多用户"],
        "context_hints": {"domain": "博客"},
    }
    out = PlannerOutput.model_validate(payload)
    assert out.non_functional_requirements == ["单用户", "Basic Auth"]
    assert out.assumptions == ["前端 Vue 3 + Vite"]
    assert out.open_questions == ["是否需要多用户"]
    assert out.context_hints == {"domain": "博客"}


# ─── 2 + 3. Planner Agent 落盘 ──────────────────────────────
@pytest.fixture()
def temp_env(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "harness.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(tmp_path / "artifacts"))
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
    task_id = "019df800-0000-0000-0000-000000000001"
    repo.create_task(task_id, "Build a personal blog with Vue3 + Python")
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
    (ctx.task_dir / "requirement.txt").write_text(
        "Build a personal blog with Vue3 + Python", encoding="utf-8"
    )
    msg = HEMessage(
        **{"from": "Orchestrator"},
        to="Planner",
        gate="G1_Plan",
        intent="plan_task",
        payload={
            "requirement": "Build a personal blog with Vue3 + Python",
            "title": "personal-blog",
        },
    )
    return agent, ctx, msg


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
    client = llm_client_mod.get_default_client()
    client._completion_fn = fn


def test_planner_stub_taskcard_has_extension_fields(temp_env, tmp_path):
    """Stub 路径 taskcard 也带 4 个新字段（空默认），便于下游统一读取。"""
    task_id = "019df800-1111-1111-1111-000000000002"
    repo.create_task(task_id, "x")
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
    (ctx.task_dir / "requirement.txt").write_text("x", encoding="utf-8")
    # 调 _act（Stub 路径）
    msg = HEMessage(
        **{"from": "Orchestrator"},
        to="Planner",
        gate="G1_Plan",
        intent="plan_task",
        payload={"requirement": "x", "title": "stub-task"},
    )
    result = agent._act(msg, ctx)
    assert result.status == "ok"
    taskcard = json.loads((ctx.task_dir / "taskcard.json").read_text("utf-8"))
    # 4 个新字段必须存在且为空默认
    assert "non_functional_requirements" in taskcard
    assert taskcard["non_functional_requirements"] == []
    assert taskcard["assumptions"] == []
    assert taskcard["open_questions"] == []
    assert taskcard["context_hints"] == {}


def test_planner_llm_taskcard_carries_extension_fields(planner_ctx):
    """LLM 输出带 4 字段时，taskcard.json 应原样保留。"""
    agent, ctx, msg = planner_ctx
    payload = {
        "title": "Personal Blog (Vue3 + Python + SQLite)",
        "write_scope": [
            f"artifacts/{ctx.task_id}/src/",
            f"artifacts/{ctx.task_id}/tests/",
        ],
        "acceptance_criteria": [
            "通过 Vite 启动前端 SPA",
            "POST /api/v1/articles 创建文章",
            "GET /api/v1/articles 查询文章列表",
        ],
        "reasoning": "用户授权前端布局自决；后台需 Basic Auth",
        "questions": [],
        "non_functional_requirements": [
            "单用户，QPS<10",
            "管理后台采用 Basic Auth",
            "SQLite 单文件，<100MB",
        ],
        "assumptions": [
            "前端使用 Vue 3 + Vite + Vue Router",
            "后端使用 FastAPI + SQLModel",
            "阅览次数为 articles 表 view_count 字段，每次 GET 自增",
        ],
        "open_questions": ["是否需要多用户/OAuth（不阻断本版）"],
        "context_hints": {
            "domain": "个人博客",
            "user_role_count": "1 admin + 匿名访问",
            "deployment_target": "本地运行",
        },
    }
    _inject_completion(_fake_fn(payload, tokens_in=200, tokens_out=160))
    result = agent.run(msg, ctx)
    assert result.status == "ok"
    taskcard = json.loads((ctx.task_dir / "taskcard.json").read_text("utf-8"))
    assert taskcard["non_functional_requirements"] == payload["non_functional_requirements"]
    assert taskcard["assumptions"] == payload["assumptions"]
    assert taskcard["open_questions"] == payload["open_questions"]
    assert taskcard["context_hints"] == payload["context_hints"]


def test_planner_llm_taskcard_backward_compat_when_llm_omits_extensions(planner_ctx):
    """旧版 LLM 没给 4 字段时，仍应解析成功，taskcard 里这 4 字段为空默认。"""
    agent, ctx, msg = planner_ctx
    payload = {
        "title": "Legacy task",
        "write_scope": [f"artifacts/{ctx.task_id}/src/"],
        "acceptance_criteria": ["a", "b"],
        "reasoning": "",
        "questions": [],
        # 故意不给 4 字段
    }
    _inject_completion(_fake_fn(payload, tokens_in=100, tokens_out=50))
    result = agent.run(msg, ctx)
    assert result.status == "ok"
    taskcard = json.loads((ctx.task_dir / "taskcard.json").read_text("utf-8"))
    assert taskcard["non_functional_requirements"] == []
    assert taskcard["assumptions"] == []
    assert taskcard["open_questions"] == []
    assert taskcard["context_hints"] == {}


# ─── 4. Architect prompt 渲染 ───────────────────────────────
def _render_arch(**kwargs) -> str:
    base = dict(
        task_id="t-x",
        title="title",
        requirement_digest="d",
        acceptance_criteria=["a"],
        write_scope=["artifacts/t-x/src/"],
        planner_reasoning="",
        non_functional_requirements=[],
        assumptions=[],
        open_questions=[],
        context_hints={},
        error_registry=[],
        spec_feedback="",
        previous_spec="",
    )
    base.update(kwargs)
    return render("architect", **base)


def test_architect_prompt_renders_extension_fields_when_present():
    prompt = _render_arch(
        non_functional_requirements=[
            "单用户，QPS<10",
            "管理后台 Basic Auth",
        ],
        assumptions=["前端使用 Vue 3 + Vite"],
        open_questions=["是否需要 OAuth"],
        context_hints={"domain": "博客"},
    )
    # 4 段标题与内容都应出现
    assert "non_functional_requirements" in prompt
    assert "单用户，QPS<10" in prompt
    assert "管理后台 Basic Auth" in prompt
    assert "assumptions" in prompt
    assert "前端使用 Vue 3 + Vite" in prompt
    assert "open_questions" in prompt
    assert "OAuth" in prompt
    assert "context_hints" in prompt
    assert "domain" in prompt
    assert "博客" in prompt
    # 必须告诉 Architect"必须遵守"assumptions
    assert "必须遵守" in prompt or "必须" in prompt


def test_architect_prompt_skips_extension_blocks_when_empty():
    """空时不应出现"non_functional_requirements:"裸标题（避免 prompt 噪音）。"""
    prompt = _render_arch()
    # 这些块应该被 {% if %} 整段跳过
    assert "非功能性需求" not in prompt
    assert "Planner 已替用户做出的假设" not in prompt
    assert "Planner 留下的待定项" not in prompt
    # context_hints 也不应有"领域 / 上下文提示"块
    assert "领域 / 上下文提示" not in prompt


# ─── 5. planner.j2 prompt 文案契约 ──────────────────────────
def test_planner_prompt_teaches_assumption_path():
    """planner.j2 必须明示"用户授权自决要写 assumptions 而非 questions"。"""
    prompt = render(
        "planner",
        task_id="t-x",
        requirement="任意",
        title_hint="",
        clarification_answer="",
    )
    # 关键引导词
    assert "assumptions" in prompt
    # 必须出现一种"用户授权 → assumptions"的引导
    assert ("你来决定" in prompt) or ("你来定" in prompt) or ("自决" in prompt)
    # 4 个新字段在 JSON 模板中可见
    assert "non_functional_requirements" in prompt
    assert "open_questions" in prompt
    assert "context_hints" in prompt
