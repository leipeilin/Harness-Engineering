"""Phase 2a: Architect `_act_llm` 单元测试。

覆盖：
1) happy path：LLM 返回合法 JSON → spec.md / interfaces.yaml / feasibility.md / impl_plan.md 四件套字段正确
  2) feasibility 含 FAIL → verdict=FAIL，但仍落盘（下游 Gatekeeper 决定是否阻断）
  3) fallback=stub：LLM 调用抛错 → BaseAgent.run 自动回退 Stub，仍产出三件套
  4) spec.md 能通过 scripts/validate_spec.py（作为 LLM 产物合规性的硬回归）
"""
from __future__ import annotations

import importlib.util
import json
import sys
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

REPO_ROOT = Path(__file__).resolve().parents[2]


# ── Fixtures ────────────────────────────────────────────────
@pytest.fixture()
def temp_env(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "harness.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(tmp_path / "artifacts"))
    # 显式打开 Architect 的 LLM 开关（覆盖 conftest 的 off 默认值）
    monkeypatch.setenv("HARNESS_LLM_AGENT_ARCHITECT", "on")
    db_mod.reset_engine()
    db_mod.init_db()
    reset_config()
    llm_client_mod.reset_default_client()
    yield tmp_path
    db_mod.reset_engine()
    reset_config()
    llm_client_mod.reset_default_client()


@pytest.fixture()
def architect_ctx(temp_env, tmp_path):
    task_id = "019df200-0000-0000-0000-000000000001"
    repo.create_task(task_id, "Add a hello() endpoint that returns ok")
    loaded = load_all()
    contract = loaded.contracts["architect"]
    agent = build_agent("Architect", contract)
    ctx = AgentContext(
        task_id=task_id,
        gate="G2_Arch",
        artifacts_root=tmp_path / "artifacts",
        contract=contract,
    )
    ctx.task_dir.mkdir(parents=True, exist_ok=True)
    # Architect 的 must_read 是 taskcard.json —— 写一份模拟 Planner 的产物
    taskcard = {
        "id": task_id,
        "title": "Hello Endpoint",
        "write_scope": [
            f"artifacts/{task_id}/src/",
            f"artifacts/{task_id}/tests/",
            f"artifacts/{task_id}/CHANGES.md",
        ],
        "acceptance_criteria": [
            "POST /api/v1/hello 返回 {'message': 'ok'}",
            "至少 1 条 pytest 用例覆盖 happy path",
        ],
        "requirement_digest": "写一个 Hello 端点，接收 name 返回 message=ok",
    }
    (ctx.task_dir / "taskcard.json").write_text(
        json.dumps(taskcard, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    msg = HEMessage(
        **{"from": "Orchestrator"},
        to="Architect",
        gate="G2_Arch",
        intent="draft_spec",
        payload={"taskcard_path": "taskcard.json"},
    )
    return agent, ctx, msg


# ── Fake completion helpers ─────────────────────────────────
def _fake_fn(payload: dict[str, Any], *, tokens_in: int = 420, tokens_out: int = 260):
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


def _sample_llm_payload(fail_dim: str | None = None) -> dict[str, Any]:
    """构造一个结构合法的 ArchitectOutput JSON。``fail_dim`` 可选把某一维改为 FAIL。"""
    feasibility = {
        "performance": "PASS",
        "security": "PASS",
        "complexity": "PASS",
        "cost": "PASS",
        "performance_note": "",
        "security_note": "",
        "complexity_note": "",
        "cost_note": "",
    }
    if fail_dim:
        feasibility[fail_dim] = "FAIL"
        feasibility[f"{fail_dim}_note"] = f"{fail_dim} 维触发硬阻断（测试用）"
    return {
        "overview": "为 Walking Skeleton 交付一个 Hello 端点，接收 name 字段，返回固定 message=ok。",
        "frs": [
            {
                "fr_id": "FR-01-hello",
                "endpoint": "POST /api/v1/hello",
                "summary": "接收 name 返回 message=ok",
                "input": {"name": "string/required/max=64"},
                "output": {"message": "string/required"},
                "preconditions": ["调用方已通过认证"],
                "postconditions": ["无副作用"],
                "errors": ["E_VALIDATION_ERROR"],
                "idempotency_key": "name",
                "rate_limit": "60/min per user",
            }
        ],
        "feasibility": feasibility,
        "impl_plan": {
            "language": "Python",
            "language_version": "3.11",
            "framework": "stdlib",
            "framework_version": "",
            "directory_layout": "src/\n  __init__.py\n  hello.py",
            "modules": [
                {
                    "path": "src/hello.py",
                    "role": "hello 端点处理函数",
                    "key_apis": ["def hello(name: str) -> dict[str, str]"],
                }
            ],
            "naming_convention": "文件名 snake_case，禁止嵌入 task_id；类 UpperCamel；函数 snake_case。",
            "error_mapping": [
                {
                    "code": "E_VALIDATION_ERROR",
                    "http": "422",
                    "impl": "raise ValueError",
                }
            ],
            "dependencies": [],
            "notes": "",
        },
        "design_notes": "",
    }


# ── 用例 ────────────────────────────────────────────────────
def test_architect_llm_happy_path(architect_ctx):
    agent, ctx, msg = architect_ctx
    _inject_completion(_fake_fn(_sample_llm_payload(), tokens_in=400, tokens_out=240))

    result = agent.run(msg, ctx)

    # 人工磋商机制：Architect LLM 走通后返回 needs_review，等待用户审阅
    assert result.status == "needs_review"
    assert result.verdict == "PASS"
    paths = {a.path for a in result.artifacts}
    assert paths == {"spec.md", "interfaces.yaml", "feasibility.md", "impl_plan.md"}

    # spec.md 内容正确性：标题、contract 块字段、四维摘要都在
    spec_text = (ctx.task_dir / "spec.md").read_text("utf-8")
    assert "FR-01-hello" in spec_text
    assert "POST /api/v1/hello" in spec_text
    assert "E_VALIDATION_ERROR" in spec_text
    assert "performance: PASS" in spec_text
    assert "security: PASS" in spec_text

    # interfaces.yaml 结构正确：endpoints 列表，fr_id/method/path/request/response
    import yaml as _yaml

    iface = _yaml.safe_load((ctx.task_dir / "interfaces.yaml").read_text("utf-8"))
    assert iface["version"] == 1
    assert len(iface["endpoints"]) == 1
    ep = iface["endpoints"][0]
    assert ep["fr_id"] == "FR-01-hello"
    assert ep["method"] == "POST"
    assert ep["path"] == "/api/v1/hello"
    assert ep["request"] == {"name": "string"}
    assert ep["response"] == {"message": "string"}

    # feasibility.md 含四行表格
    fs_text = (ctx.task_dir / "feasibility.md").read_text("utf-8")
    for dim in ("performance", "security", "complexity", "cost"):
        assert f"| {dim} | PASS |" in fs_text

    # 记账写入一行 llm_calls，model/gate 正确，tokens/usd 与假响应一致
    from sqlmodel import select

    with db_mod.session_scope() as s:
        rows = list(s.exec(select(LLMCall).where(LLMCall.task_id == ctx.task_id)).all())
    assert len(rows) == 1
    row = rows[0]
    assert row.agent == "Architect"
    assert row.gate == "G2_Arch"
    assert row.tokens_in == 400
    assert row.tokens_out == 240
    assert row.status == "ok"
    assert row.cache_hit is False
    assert row.usd > 0


def test_architect_llm_fail_dim_sets_fail_verdict(architect_ctx):
    """某一维 FAIL 时，verdict 必须是 FAIL（让下游 Gatekeeper 可以据此阻断）。"""
    agent, ctx, msg = architect_ctx
    _inject_completion(_fake_fn(_sample_llm_payload(fail_dim="security")))

    result = agent.run(msg, ctx)

    # 人工磋商机制：Architect 仍返回 needs_review（等待审阅），verdict 反映 feasibility 结果
    assert result.status == "needs_review"
    assert result.verdict == "FAIL"
    # 产物仍然落盘（给 reviewer 排查）
    assert (ctx.task_dir / "spec.md").exists()
    assert (ctx.task_dir / "feasibility.md").exists()
    fs_text = (ctx.task_dir / "feasibility.md").read_text("utf-8")
    assert "| security | FAIL |" in fs_text


def test_architect_llm_fallback_to_stub_on_error(architect_ctx, monkeypatch):
    """LLM 调用抛错时，默认 fallback=stub 应让 run() 回退到 Stub 实现。"""
    agent, ctx, msg = architect_ctx

    def _boom(**kwargs):
        raise RuntimeError("simulated upstream failure")

    _inject_completion(_boom)
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "stub")
    reset_config()

    result = agent.run(msg, ctx)

    # 仍然产出三件套（Stub 路径）
    assert result.status == "ok"
    assert result.verdict == "PASS"
    paths = {a.path for a in result.artifacts}
    # fallback 走 stub 路径，也会产出 impl_plan.md
    assert paths == {"spec.md", "interfaces.yaml", "feasibility.md", "impl_plan.md"}
    # Stub 版 spec 的 fr_id 写死是 FR-99-hello（可作 Stub 证据）
    spec_text = (ctx.task_dir / "spec.md").read_text("utf-8")
    assert "FR-99-hello" in spec_text


def test_architect_llm_spec_passes_validate_spec_script(architect_ctx):
    """LLM 产物 spec.md 必须能通过 scripts/validate_spec.py（硬回归）。"""
    agent, ctx, msg = architect_ctx
    _inject_completion(_fake_fn(_sample_llm_payload()))

    agent.run(msg, ctx)

    # 动态导入 scripts/validate_spec.py 作为库使用
    script_path = REPO_ROOT / "scripts" / "validate_spec.py"
    assert script_path.exists(), f"未找到 {script_path}"
    spec = importlib.util.spec_from_file_location("validate_spec", script_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["validate_spec"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]

    report = mod.validate_spec_file(ctx.task_dir / "spec.md")
    assert report.ok, f"validate_spec 不通过：\n{report.render()}"


# ── Phase 2c：错误码白名单 SSOT 化 ─────────────────────────
def test_architect_error_registry_loads_from_ssot():
    """error_codes.yaml 里登记的每条 code 都应出现在 registry，且含 category/http/triggers。"""
    from harness.agents.architect import _load_error_registry, _reset_error_registry_cache

    _reset_error_registry_cache()
    registry = _load_error_registry()

    assert len(registry) >= 10, f"registry 过少，疑似 SSOT 解析失败：{registry}"
    codes = {e["code"] for e in registry}
    # 关键码必须都在
    for must_have in (
        "E_VALIDATION_ERROR",
        "E_PROJECT_NOT_FOUND",
        "E_CONFLICT",
        "E_FORBIDDEN",
        "E_RATE_LIMITED",
        "E_INTERNAL",
    ):
        assert must_have in codes, f"{must_have} 未在 SSOT registry 中"

    # 每条必须带 category / http / triggers 三个字段
    for item in registry:
        assert item["category"]
        assert isinstance(item["http"], int)
        assert isinstance(item["triggers"], list)

    # E_INTERNAL 必须是 internal 类（prompt 判定"仅用于兜底"依赖此语义）
    e_internal = next(e for e in registry if e["code"] == "E_INTERNAL")
    assert e_internal["category"] == "internal"


def test_architect_prompt_renders_error_decision_table(architect_ctx):
    """Architect prompt 渲染时必须带上错误码决策树：category 列 + E_INTERNAL 兜底提示。

    这一条保护 Phase 2c 的核心改动：避免 Architect 滥用 E_INTERNAL。
    """
    from harness.agents.architect import Architect, _load_error_registry
    from harness.agents.prompts import render

    agent, ctx, msg = architect_ctx
    assert isinstance(agent, Architect)

    prompt = render(
        "architect",
        task_id=ctx.task_id,
        title="test",
        requirement_digest="test",
        acceptance_criteria=["a"],
        write_scope=[f"artifacts/{ctx.task_id}/src/"],
        planner_reasoning="",
        error_registry=_load_error_registry(),
        spec_feedback="",
        previous_spec="",
    )

    # ① 决策树表头
    assert "| code | HTTP | category" in prompt
    # ② 关键错误码都被列出
    assert "E_VALIDATION_ERROR" in prompt
    assert "E_PROJECT_NOT_FOUND" in prompt
    assert "E_INTERNAL" in prompt
    # ③ "E_INTERNAL 仅用于未分类异常兜底" 警示语存在
    assert "E_INTERNAL" in prompt and "兜底" in prompt
    # ④ postcondition 硬性要求文案存在
    assert "postcondition" in prompt.lower() or "postconditions" in prompt
    assert "output." in prompt  # 说明 postcondition 必须引用 output.<字段>
    # ⑤ output 命名约束：禁止 stdout 等传输词
    assert "stdout" in prompt  # 禁用词列表里会出现
    assert "业务语义词" in prompt


# ── C2：Architect 输出实现蓝图 impl_plan.md ──────────────────
def test_architect_llm_emits_impl_plan_with_required_sections(architect_ctx):
    """LLM 路径产出的 impl_plan.md 必须含技术栈/目录布局/模块/命名规范五大段。"""
    agent, ctx, msg = architect_ctx
    _inject_completion(_fake_fn(_sample_llm_payload(), tokens_in=400, tokens_out=240))

    result = agent.run(msg, ctx)

    paths = {a.path for a in result.artifacts}
    assert "impl_plan.md" in paths, "LLM 路径必须落盘 impl_plan.md"

    plan_text = (ctx.task_dir / "impl_plan.md").read_text("utf-8")
    # 标题
    assert plan_text.startswith("# Implementation Plan"), "应有顶级标题"
    # 五大段都在
    for section in ("## 技术栈", "## 目录布局", "## 关键模块", "## 命名规范"):
        assert section in plan_text, f"impl_plan.md 缺少必需段落 {section}"
    # 技术栈：mock 用 Python + stdlib
    assert "Python" in plan_text
    assert "stdlib" in plan_text
    # 模块清单：mock 给了 src/hello.py
    assert "src/hello.py" in plan_text
    # 命名规范应明确禁止 task_id 嵌入
    assert "task_id" in plan_text


def test_architect_stub_also_emits_impl_plan(architect_ctx):
    """Stub 路径下也必须产出 impl_plan.md（向后兼容下游 must_read）。"""
    agent, ref_ctx, _ = architect_ctx
    from harness.agents.base import AgentContext
    from harness.contracts.hemcp import new_message
    import json as _json

    new_task_id = "stub-task-impl-plan"
    artifacts_root = ref_ctx.artifacts_root
    ctx2 = AgentContext(
        task_id=new_task_id,
        gate="G2_Arch",
        artifacts_root=artifacts_root,
        contract=agent.contract,
    )
    ctx2.task_dir.mkdir(parents=True, exist_ok=True)
    (ctx2.task_dir / "taskcard.json").write_text(
        _json.dumps({"title": "stub", "requirement_digest": "x"}),
        encoding="utf-8",
    )
    msg = new_message(
        from_="Orchestrator",
        to="Architect",
        gate="G2_Arch",
        intent="execute",
    )

    result = agent._act(msg, ctx2)

    paths = {a.path for a in result.artifacts}
    assert "impl_plan.md" in paths
    plan_text = (ctx2.task_dir / "impl_plan.md").read_text("utf-8")
    assert "Implementation Plan" in plan_text