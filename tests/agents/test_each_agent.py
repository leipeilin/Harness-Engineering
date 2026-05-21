"""8 个 Agent Stub 的契约单元测试。

为避免重复搭建前置 artifact，用一个 fixture 预先落盘各阶段所需的上游文件，
然后逐一调用 Agent 的 ``run(msg, ctx)``，断言 AgentResult 合法 + artifact 落盘。

额外两条反例：
- ``test_precondition_failed_when_upstream_missing``
- ``test_postcondition_failed_on_scope_violation``
"""
from __future__ import annotations

from pathlib import Path

import pytest

from harness.agents import AGENT_REGISTRY, AgentContext
from harness.agents.base import PostconditionFailed, PreconditionFailed
from harness.contracts.hemcp import HEMessage, new_message
from harness.contracts.loader import load_all
from harness.storage import db as db_mod
from harness.storage import repo


@pytest.fixture
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    dbp = tmp_path / "harness.db"
    art_root = tmp_path / "artifacts"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbp}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(art_root))
    db_mod.reset_engine()
    db_mod.init_db()
    task_id = "t-unit-agents"
    repo.create_task(task_id, "req")
    # Orchestrator 预置 requirement.txt
    repo.write_artifact(
        task_id=task_id,
        rel_path="requirement.txt",
        data=b"req",
        owner_agent="Orchestrator",
        root=art_root,
    )
    yield art_root, task_id
    db_mod.reset_engine()


def _build_ctx(art_root: Path, task_id: str, gate: str, contract: dict) -> AgentContext:
    return AgentContext(
        task_id=task_id,
        gate=gate,
        artifacts_root=art_root,
        contract=contract,
    )


def _msg(to: str, gate: str) -> HEMessage:
    return new_message(from_="Orchestrator", to=to, gate=gate, intent="run")


def _contracts():
    return load_all().contracts


# ── 正向：8 个 Agent 各自成功运行 ────────────────────────────
def test_planner_ok(iso_env):
    art_root, task_id = iso_env
    c = _contracts()["planner"]
    agent = AGENT_REGISTRY["Planner"](c)
    ctx = _build_ctx(art_root, task_id, "G1_Plan", c)
    result = agent.run(_msg("Planner", "G1_Plan"), ctx)
    assert result.status == "ok"
    assert any(a.path == "taskcard.json" for a in result.artifacts)
    assert (art_root / task_id / "taskcard.json").exists()


def test_architect_ok(iso_env):
    art_root, task_id = iso_env
    # Planner 前置
    c_pl = _contracts()["planner"]
    AGENT_REGISTRY["Planner"](c_pl).run(_msg("Planner", "G1_Plan"),
                                        _build_ctx(art_root, task_id, "G1_Plan", c_pl))
    c = _contracts()["architect"]
    agent = AGENT_REGISTRY["Architect"](c)
    ctx = _build_ctx(art_root, task_id, "G2_Arch", c)
    result = agent.run(_msg("Architect", "G2_Arch"), ctx)
    assert result.status == "ok"
    assert result.verdict == "PASS"
    paths = {a.path for a in result.artifacts}
    assert {"spec.md", "interfaces.yaml", "feasibility.md"}.issubset(paths)


def test_generator_g3_ok(iso_env):
    art_root, task_id = iso_env
    cs = _contracts()
    AGENT_REGISTRY["Planner"](cs["planner"]).run(
        _msg("Planner", "G1_Plan"), _build_ctx(art_root, task_id, "G1_Plan", cs["planner"])
    )
    AGENT_REGISTRY["Architect"](cs["architect"]).run(
        _msg("Architect", "G2_Arch"), _build_ctx(art_root, task_id, "G2_Arch", cs["architect"])
    )
    c = cs["generator"]
    ctx = _build_ctx(art_root, task_id, "G3_Gen", c)
    result = AGENT_REGISTRY["Generator"](c).run(_msg("Generator", "G3_Gen"), ctx)
    assert result.status == "ok"
    assert any(a.path.startswith("src/") for a in result.artifacts)
    assert any(a.path == "CHANGES.md" for a in result.artifacts)


def test_generator_g4_ok(iso_env):
    art_root, task_id = iso_env
    cs = _contracts()
    for name, gate in [("Planner", "G1_Plan"), ("Architect", "G2_Arch"), ("Generator", "G3_Gen")]:
        file_key = {"Planner": "planner", "Architect": "architect", "Generator": "generator"}[name]
        AGENT_REGISTRY[name](cs[file_key]).run(
            _msg(name, gate), _build_ctx(art_root, task_id, gate, cs[file_key])
        )
    c = cs["generator"]
    result = AGENT_REGISTRY["Generator"](c).run(
        _msg("Generator", "G4_LintBuild"),
        _build_ctx(art_root, task_id, "G4_LintBuild", c),
    )
    assert result.status == "ok"
    assert any(a.path == "build_report.json" for a in result.artifacts)


def _run_pipeline_up_to(art_root: Path, task_id: str, last_gate: str) -> None:
    """工具：依次跑 Planner → Architect → Generator(G3) → Generator(G4) → ... 直到 last_gate 之前。"""
    cs = _contracts()
    plan = [
        ("Planner", "planner", "G1_Plan"),
        ("Architect", "architect", "G2_Arch"),
        ("Generator", "generator", "G3_Gen"),
        ("Generator", "generator", "G4_LintBuild"),
        ("CodeReviewer", "code_reviewer", "G5_Review"),
        ("SecurityReviewer", "security_reviewer", "G6_Security"),
        ("QA", "qa", "G7_Test"),
        ("Observer", "observer", "G8_Deliver"),
    ]
    for name, key, gate in plan:
        if gate == last_gate:
            return
        AGENT_REGISTRY[name](cs[key]).run(
            _msg(name, gate), _build_ctx(art_root, task_id, gate, cs[key])
        )


def test_code_reviewer_ok(iso_env):
    art_root, task_id = iso_env
    _run_pipeline_up_to(art_root, task_id, "G5_Review")
    c = _contracts()["code_reviewer"]
    result = AGENT_REGISTRY["CodeReviewer"](c).run(
        _msg("CodeReviewer", "G5_Review"),
        _build_ctx(art_root, task_id, "G5_Review", c),
    )
    # conftest 设置了 HARNESS_STUB_PASS=on，Stub 路径返回 PASS
    assert result.verdict == "PASS"
    assert result.reason_chain
    assert any(a.path == "review_report.md" for a in result.artifacts)


def test_security_reviewer_ok(iso_env):
    art_root, task_id = iso_env
    _run_pipeline_up_to(art_root, task_id, "G6_Security")
    c = _contracts()["security_reviewer"]
    result = AGENT_REGISTRY["SecurityReviewer"](c).run(
        _msg("SecurityReviewer", "G6_Security"),
        _build_ctx(art_root, task_id, "G6_Security", c),
    )
    # conftest 设置了 HARNESS_STUB_PASS=on，Stub 路径返回 PASS
    assert result.verdict == "PASS"
    assert any(a.path == "review_report_security.md" for a in result.artifacts)


def test_qa_ok(iso_env):
    art_root, task_id = iso_env
    _run_pipeline_up_to(art_root, task_id, "G7_Test")
    c = _contracts()["qa"]
    result = AGENT_REGISTRY["QA"](c).run(
        _msg("QA", "G7_Test"),
        _build_ctx(art_root, task_id, "G7_Test", c),
    )
    # conftest 设置了 HARNESS_STUB_PASS=on，Stub 路径返回 PASS
    assert result.verdict == "PASS"
    paths = {a.path for a in result.artifacts}
    assert "test_report.md" in paths
    assert "coverage_report.json" in paths
    assert any(p.startswith("tests/") for p in paths)


def test_observer_ok(iso_env):
    art_root, task_id = iso_env
    _run_pipeline_up_to(art_root, task_id, "G8_Deliver")
    c = _contracts()["observer"]
    result = AGENT_REGISTRY["Observer"](c).run(
        _msg("Observer", "G8_Deliver"),
        _build_ctx(art_root, task_id, "G8_Deliver", c),
    )
    assert result.status == "ok"
    assert any(a.path == "delivery_report.md" for a in result.artifacts)


def test_debugger_stub_returns_rewind_decision(iso_env):
    """Phase 2g：Debugger Stub 路径应产出 debug_report.md 并在 metrics 里返回 rewind_to。"""
    art_root, task_id = iso_env
    c = _contracts()["debugger"]
    # 先建 CHANGES.md + impl_plan.md 以满足 must_read
    repo.write_artifact(
        task_id=task_id,
        rel_path="CHANGES.md",
        data=b"# stub",
        owner_agent="Generator",
        root=art_root,
    )
    repo.write_artifact(
        task_id=task_id,
        rel_path="impl_plan.md",
        data="# Implementation Plan\n## 技术栈\n- Python 3.11 stdlib\n".encode("utf-8"),
        owner_agent="Architect",
        root=art_root,
    )
    # payload 带上失败上下文（模拟 Orchestrator 旁路调用）
    msg = new_message(
        from_="Orchestrator",
        to="Debugger",
        gate="G5_Review",
        intent="debug",
        payload={
            "task_id": task_id,
            "failed_gate": "G5_Review",
            "failed_agent": "CodeReviewer",
            "failure_reason": "VERDICT_FAIL:CodeReviewer",
            "reason_chain": ["review found unused import"],
            "attempts_so_far": 0,
        },
    )
    result = AGENT_REGISTRY["Debugger"](c).run(
        msg,
        _build_ctx(art_root, task_id, "G5_Review", c),
    )
    assert result.status == "ok"
    assert any(a.path == "debug_report.md" for a in result.artifacts)
    assert result.metrics.get("rewind_to") == "G3_Gen"
    assert result.metrics.get("attempts_so_far") == 0
    assert result.metrics.get("feedback_for_next_run")
    # debug_report.md 真的落盘
    assert (art_root / task_id / "debug_report.md").exists()


# ── 反例：前置缺失 + 越权写入 ───────────────────────────────
def test_precondition_failed_when_upstream_missing(iso_env):
    art_root, task_id = iso_env
    # 跳过 Planner，直接跑 Architect —— taskcard.json 不存在
    c = _contracts()["architect"]
    with pytest.raises(PreconditionFailed):
        AGENT_REGISTRY["Architect"](c).run(
            _msg("Architect", "G2_Arch"),
            _build_ctx(art_root, task_id, "G2_Arch", c),
        )


def test_postcondition_failed_on_scope_violation(iso_env):
    """构造一个人为越权 Agent：writes 写到 write_scope 之外。"""
    art_root, task_id = iso_env
    from harness.agents.base import BaseAgent
    from harness.contracts.hemcp import AgentResult

    class RogueGenerator(BaseAgent):
        name = "Generator"

        def _act(self, msg, ctx):
            # 写到 spec.md —— 不在 generator 的 write_scope 里
            art = self.write(ctx, "spec.md", "overwrite by rogue")
            return AgentResult(status="ok", artifacts=[art])

    # 先跑 Planner + Architect 让 must_read 满足
    cs = _contracts()
    AGENT_REGISTRY["Planner"](cs["planner"]).run(
        _msg("Planner", "G1_Plan"), _build_ctx(art_root, task_id, "G1_Plan", cs["planner"])
    )
    AGENT_REGISTRY["Architect"](cs["architect"]).run(
        _msg("Architect", "G2_Arch"), _build_ctx(art_root, task_id, "G2_Arch", cs["architect"])
    )
    gen_c = cs["generator"]
    ctx = _build_ctx(art_root, task_id, "G3_Gen", gen_c)
    with pytest.raises((PostconditionFailed, repo.OwnershipViolation)):
        RogueGenerator(gen_c).run(_msg("Generator", "G3_Gen"), ctx)


# ── 生产模式：HARNESS_STUB_PASS 未设置时，批准类 Stub 应返回 FAIL ──
def test_stub_approval_agents_fail_in_production_mode(iso_env, monkeypatch):
    """当 HARNESS_STUB_PASS 未设置（生产环境）时，批准类 Agent 的 Stub 应返回 FAIL，
    防止低质量产物无条件通过流水线。"""
    art_root, task_id = iso_env
    # 显式关闭 HARNESS_STUB_PASS，模拟生产环境
    monkeypatch.delenv("HARNESS_STUB_PASS", raising=False)

    _run_pipeline_up_to(art_root, task_id, "G5_Review")
    cs = _contracts()

    # CodeReviewer Stub 应返回 FAIL
    cr_c = cs["code_reviewer"]
    cr_result = AGENT_REGISTRY["CodeReviewer"](cr_c).run(
        _msg("CodeReviewer", "G5_Review"),
        _build_ctx(art_root, task_id, "G5_Review", cr_c),
    )
    assert cr_result.verdict == "FAIL"
    assert any("Stub" in r or "stub" in r.lower() for r in cr_result.reason_chain)

    # SecurityReviewer Stub 应返回 FAIL
    sr_c = cs["security_reviewer"]
    sr_result = AGENT_REGISTRY["SecurityReviewer"](sr_c).run(
        _msg("SecurityReviewer", "G6_Security"),
        _build_ctx(art_root, task_id, "G6_Security", sr_c),
    )
    assert sr_result.verdict == "FAIL"
    assert any("Stub" in r or "stub" in r.lower() for r in sr_result.reason_chain)

    # QA Stub 应返回 FAIL
    qa_c = cs["qa"]
    qa_result = AGENT_REGISTRY["QA"](qa_c).run(
        _msg("QA", "G7_Test"),
        _build_ctx(art_root, task_id, "G7_Test", qa_c),
    )
    assert qa_result.verdict == "FAIL"
    assert any("Stub" in r or "stub" in r.lower() for r in qa_result.reason_chain)
