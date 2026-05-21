"""Phase 2b: Generator `_act_llm` 单元测试。

覆盖：
  1) happy path (G3_Gen)：LLM 返回合法 JSON → src/*.py + CHANGES.md 字段正确、计费正确
  2) 路径越权：部分越权文件被丢弃，其余文件仍落盘
  3) 全部越权：fallback 到 Stub，保证 pipeline 不断链
  4) G4_LintBuild：即便 LLM 开关为 on，也不调 LLM（节省 token）
  5) fallback=stub：LLM 调用抛错 → 回退 Stub，依旧产出 src/*.py + CHANGES.md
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
    monkeypatch.setenv("HARNESS_LLM_AGENT_GENERATOR", "on")
    db_mod.reset_engine()
    db_mod.init_db()
    reset_config()
    llm_client_mod.reset_default_client()
    yield tmp_path
    db_mod.reset_engine()
    reset_config()
    llm_client_mod.reset_default_client()


@pytest.fixture()
def generator_ctx(temp_env, tmp_path):
    task_id = "019df300-0000-0000-0000-000000000001"
    repo.create_task(task_id, "Add a hello() function that returns ok")
    loaded = load_all()
    contract = loaded.contracts["generator"]
    agent = build_agent("Generator", contract)
    ctx = AgentContext(
        task_id=task_id,
        gate="G3_Gen",
        artifacts_root=tmp_path / "artifacts",
        contract=contract,
    )
    ctx.task_dir.mkdir(parents=True, exist_ok=True)
    # 上游必需的三件套（尽量贴近真实 Architect 产出）
    spec_md = (
        f"# Spec —— {task_id}\n\n"
        "## §4 功能需求\n\n"
        "### FR-01-hello —— 返回 ok\n\n"
        "```yaml\n"
        "contract:\n"
        "  fr_id: FR-01-hello\n"
        "  endpoint: POST /api/v1/hello\n"
        "  input:\n"
        "    name: string/required/max=64\n"
        "  output:\n"
        "    message: string/required\n"
        "  errors:\n"
        "    - E_VALIDATION_ERROR\n"
        "```\n"
    )
    interfaces_yaml = (
        "version: 1\n"
        "endpoints:\n"
        "  - fr_id: FR-01-hello\n"
        "    method: POST\n"
        "    path: /api/v1/hello\n"
        "    request: {name: string}\n"
        "    response: {message: string}\n"
    )
    taskcard = {
        "id": task_id,
        "title": "Hello Endpoint",
        "write_scope": [
            f"artifacts/{task_id}/src/",
            f"artifacts/{task_id}/tests/",
            f"artifacts/{task_id}/CHANGES.md",
        ],
        "acceptance_criteria": [
            "hello() 返回 'ok'",
            "至少 1 条 pytest 覆盖 happy path",
        ],
        "requirement_digest": "写一个 hello 函数",
    }
    (ctx.task_dir / "spec.md").write_text(spec_md, encoding="utf-8")
    (ctx.task_dir / "interfaces.yaml").write_text(interfaces_yaml, encoding="utf-8")
    (ctx.task_dir / "impl_plan.md").write_text(
        "# Implementation Plan\n## 技术栈\n- Python 3.11 stdlib\n", encoding="utf-8"
    )
    (ctx.task_dir / "taskcard.json").write_text(
        json.dumps(taskcard, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    msg = HEMessage(
        **{"from": "Orchestrator"},
        to="Generator",
        gate="G3_Gen",
        intent="generate_code",
        payload={},
    )
    return agent, ctx, msg


# ── Fake completion helpers ─────────────────────────────────
def _fake_fn(payload: dict[str, Any], *, tokens_in: int = 800, tokens_out: int = 320):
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


def _sample_payload(task_id: str, *, extra_files: list[dict] | None = None) -> dict[str, Any]:
    files = [
        {
            "path": f"src/{task_id}_hello.py",
            "kind": "source",
            "content": (
                '"""FR-01-hello impl."""\n\n\n'
                "def hello(name: str) -> dict[str, str]:\n"
                '    """Return a greeting object with message=ok."""\n'
                '    return {"message": "ok"}\n'
            ),
        }
    ]
    if extra_files:
        files.extend(extra_files)
    return {
        "files": files,
        "changes": (
            f"- 新增 `src/{task_id}_hello.py` 导出 `hello(name)`，返回 `{{'message': 'ok'}}`\n"
            "- 满足 FR-01-hello 的 output.message=ok 约束"
        ),
        "reasoning": "纯函数实现，无副作用",
    }


# ── 用例 ────────────────────────────────────────────────────
def test_generator_llm_happy_path(generator_ctx):
    agent, ctx, msg = generator_ctx
    _inject_completion(_fake_fn(_sample_payload(ctx.task_id), tokens_in=900, tokens_out=260))

    result = agent.run(msg, ctx)

    assert result.status == "ok"
    paths = {a.path for a in result.artifacts}
    assert f"src/{ctx.task_id}_hello.py" in paths
    assert "CHANGES.md" in paths

    # 源码正确性：含函数签名 + 类型注解
    src = (ctx.task_dir / f"src/{ctx.task_id}_hello.py").read_text("utf-8")
    assert "def hello(name: str)" in src
    assert '"message": "ok"' in src
    # 尾部 newline
    assert src.endswith("\n")

    # CHANGES 含 LLM 给的正文 + 自动生成的文件清单
    changes = (ctx.task_dir / "CHANGES.md").read_text("utf-8")
    assert "# CHANGES" in changes
    assert f"src/{ctx.task_id}_hello.py" in changes
    assert ctx.task_id in changes

    # 记账
    from sqlmodel import select

    with db_mod.session_scope() as s:
        rows = list(s.exec(select(LLMCall).where(LLMCall.task_id == ctx.task_id)).all())
    assert len(rows) == 1
    row = rows[0]
    assert row.agent == "Generator"
    assert row.gate == "G3_Gen"
    assert row.tokens_in == 900
    assert row.tokens_out == 260
    assert row.status == "ok"
    assert row.usd > 0


def test_generator_llm_drops_out_of_scope_paths(generator_ctx):
    """越权路径（绝对路径、.. 逃逸、非 src/）被丢弃，合法路径继续落盘。"""
    agent, ctx, msg = generator_ctx
    bad_files = [
        {"path": "/etc/passwd", "kind": "source", "content": "rogue"},
        {"path": "../../hack.py", "kind": "source", "content": "rogue"},
        {"path": "tests/sneak.py", "kind": "source", "content": "rogue"},  # tests/ 不是 Generator 地盘
        {"path": "src/ok_extra.py", "kind": "source", "content": '"""ok."""\n'},
    ]
    _inject_completion(_fake_fn(_sample_payload(ctx.task_id, extra_files=bad_files)))

    result = agent.run(msg, ctx)

    paths = {a.path for a in result.artifacts}
    # 合法的 hello.py + 合法的 extra.py + CHANGES.md
    assert f"src/{ctx.task_id}_hello.py" in paths
    assert "src/ok_extra.py" in paths
    assert "CHANGES.md" in paths
    # 越权的都没写盘
    assert not (ctx.task_dir / "tests/sneak.py").exists()
    # reason_chain 里必有 "被丢弃" 字样
    joined = "\n".join(result.reason_chain)
    assert "被丢弃" in joined or "越权" in joined


def test_generator_llm_all_paths_dropped_falls_back_to_stub(generator_ctx):
    """LLM 全部文件都越权 → 降级 Stub 保证 pipeline 不断。"""
    agent, ctx, msg = generator_ctx
    payload = {
        "files": [
            {"path": "/etc/passwd", "kind": "source", "content": "rogue"},
            {"path": "../../hack.py", "kind": "source", "content": "rogue"},
        ],
        "changes": "- 什么都没做",
        "reasoning": "",
    }
    _inject_completion(_fake_fn(payload))

    result = agent.run(msg, ctx)

    # Stub 路径下会产出 src/<task_id>_hello.py 与 CHANGES.md
    assert (ctx.task_dir / f"src/{ctx.task_id}_hello.py").exists()
    assert (ctx.task_dir / "CHANGES.md").exists()
    stub_src = (ctx.task_dir / f"src/{ctx.task_id}_hello.py").read_text("utf-8")
    # Stub 固定返回 "ok"
    assert 'return "ok"' in stub_src


def test_generator_llm_g4_lintbuild_bypasses_llm(generator_ctx):
    """G4_LintBuild 阶段即便开关为 on，也不应调用 LLM —— 仅写 build_report.json。"""
    agent, ctx, msg = generator_ctx
    ctx.gate = "G4_LintBuild"
    msg.gate = "G4_LintBuild"

    called = {"n": 0}

    def _should_not_be_called(**kwargs):
        called["n"] += 1
        return {"choices": [{"message": {"content": "{}"}}], "usage": {}}

    _inject_completion(_should_not_be_called)

    result = agent.run(msg, ctx)

    assert called["n"] == 0
    paths = {a.path for a in result.artifacts}
    assert paths == {"build_report.json"}

    # 没有 llm_calls 入账
    from sqlmodel import select

    with db_mod.session_scope() as s:
        rows = list(s.exec(select(LLMCall).where(LLMCall.task_id == ctx.task_id)).all())
    assert len(rows) == 0


def test_generator_llm_fallback_to_stub_on_error(generator_ctx, monkeypatch):
    """LLM 抛错时按 fallback=stub 回退。"""
    agent, ctx, msg = generator_ctx

    def _boom(**kwargs):
        raise RuntimeError("simulated upstream failure")

    _inject_completion(_boom)
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "stub")
    reset_config()

    result = agent.run(msg, ctx)

    assert result.status == "ok"
    assert (ctx.task_dir / f"src/{ctx.task_id}_hello.py").exists()
    assert (ctx.task_dir / "CHANGES.md").exists()


def test_collect_existing_files_categorizes_correctly(generator_ctx):
    """B2 修复：_collect_existing_files 应正确分类 upstream/src/other。"""
    from harness.agents.generator import Generator

    agent, ctx, _msg = generator_ctx

    # generator_ctx 已经创建了 spec.md / interfaces.yaml
    # 再造点假数据：src/ 下两个文件 + 一个 other 类
    (ctx.task_dir / "src").mkdir(exist_ok=True)
    (ctx.task_dir / "src" / "backend").mkdir(exist_ok=True)
    (ctx.task_dir / "src" / "backend" / "app.py").write_text("# app", "utf-8")
    (ctx.task_dir / "src" / "frontend.ts").write_text("// front", "utf-8")
    (ctx.task_dir / "review_report.md").write_text("# review", "utf-8")

    files = Generator._collect_existing_files(ctx)
    paths_by_cat = {}
    for f in files:
        paths_by_cat.setdefault(f["category"], set()).add(f["path"])

    # upstream 必须包含 spec.md 和 interfaces.yaml
    assert "spec.md" in paths_by_cat.get("upstream", set())
    assert "interfaces.yaml" in paths_by_cat.get("upstream", set())
    # src 必须包含两个子文件
    assert "src/backend/app.py" in paths_by_cat.get("src", set())
    assert "src/frontend.ts" in paths_by_cat.get("src", set())
    # other 包含 review_report.md
    assert "review_report.md" in paths_by_cat.get("other", set())
    # 每个条目都有 size 字段
    assert all("size" in f and isinstance(f["size"], int) for f in files)


# ── Phase 3：op + patch_set 行为 ───────────────────────────
def test_generator_llm_first_round_writes_patch_set(generator_ctx):
    """首次生成（无 rewind）：所有文件都按 add 处理；patch_set_latest.json + round_001.json 落盘。"""
    agent, ctx, msg = generator_ctx
    payload = _sample_payload(ctx.task_id)
    # 首次 LLM 不带 op 字段 → schema 默认 modify；agent 端会自动改判 add
    _inject_completion(_fake_fn(payload))

    result = agent.run(msg, ctx)

    assert result.status == "ok"
    paths = {a.path for a in result.artifacts}
    assert "patch_set_latest.json" in paths
    assert "patch_sets/round_001.json" in paths

    latest = json.loads((ctx.task_dir / "patch_set_latest.json").read_text("utf-8"))
    assert latest["round"] == 1
    assert latest["is_rewind"] is False
    # 首次场景下没有 old 文件 → modify 被改判为 add
    ops = {f["path"]: f["op"] for f in latest["files"]}
    assert ops[f"src/{ctx.task_id}_hello.py"] == "add"
    # 至少 added > 0
    e = next(f for f in latest["files"] if f["path"] == f"src/{ctx.task_id}_hello.py")
    assert e["added"] > 0
    assert e["removed"] == 0


def test_generator_llm_rewind_keeps_unchanged_files(generator_ctx):
    """rewind 场景：op=keep 的文件不被覆盖；op=modify 实际写新内容；patch_set 含 diff。"""
    agent, ctx, msg = generator_ctx
    # 1) 第一轮：先用 happy path 生成基础文件
    _inject_completion(_fake_fn(_sample_payload(ctx.task_id)))
    agent.run(msg, ctx)
    # 标记一个"未改变"的文件以验证 keep 不动它
    keep_path = ctx.task_dir / "src" / "untouched.py"
    keep_path.write_text("# original\n", encoding="utf-8")
    keep_orig = keep_path.read_text("utf-8")

    # 2) 第二轮（rewind）：修改 hello.py、保留 untouched.py
    new_hello_content = (
        '"""FR-01-hello impl v2."""\n\n\n'
        "def hello(name: str) -> dict[str, str]:\n"
        '    """Return greeting v2."""\n'
        '    return {"message": "ok"}\n'
    )
    rewind_payload = {
        "files": [
            {
                "path": f"src/{ctx.task_id}_hello.py",
                "kind": "source",
                "op": "modify",
                "content": new_hello_content,
            },
            {
                "path": "src/untouched.py",
                "kind": "source",
                "op": "keep",
                "content": "",
            },
        ],
        "changes": "- 修复 hello.py 的 docstring",
        "reasoning": "",
        "response_to_debugger": "已按反馈修复 hello.py 的 docstring，untouched.py 与本次问题无关因此保留",
    }
    msg.payload["debug_feedback"] = {
        "failed_gate": "G5_Review",
        "failed_agent": "CodeReviewer",
        "failure_category": "CONTRACT_VIOLATION",
        "root_cause": "docstring 不规范",
        "feedback_for_next_run": "修复 hello.py 的 docstring",
        "attempts_so_far": 0,
    }
    _inject_completion(_fake_fn(rewind_payload))

    result = agent.run(msg, ctx)
    assert result.status == "ok"

    # untouched.py 内容必须保持原样
    assert keep_path.read_text("utf-8") == keep_orig

    # hello.py 必须是新内容
    assert "v2" in (ctx.task_dir / f"src/{ctx.task_id}_hello.py").read_text("utf-8")

    # patch_set_latest.json 反映本轮
    latest = json.loads((ctx.task_dir / "patch_set_latest.json").read_text("utf-8"))
    assert latest["round"] == 2
    assert latest["is_rewind"] is True
    assert "untouched.py" in latest["response_to_debugger"]
    ops = {f["path"]: f["op"] for f in latest["files"]}
    assert ops[f"src/{ctx.task_id}_hello.py"] == "modify"
    assert ops["src/untouched.py"] == "keep"
    # modify 条目应当有 unified diff
    modify_entry = next(f for f in latest["files"] if f["op"] == "modify")
    assert modify_entry["diff"].startswith("--- a/")
    assert modify_entry["added"] > 0


def test_generator_llm_op_delete_removes_file(generator_ctx):
    """op=delete 实际删除文件，并在 patch_set 中记录 removed 行数。"""
    agent, ctx, msg = generator_ctx
    # 先种一个待删文件
    target = ctx.task_dir / "src" / "to_be_removed.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# obsolete\nprint('x')\n", encoding="utf-8")

    payload = _sample_payload(ctx.task_id)
    payload["files"].append(
        {
            "path": "src/to_be_removed.py",
            "kind": "source",
            "op": "delete",
            "content": "",
        }
    )
    _inject_completion(_fake_fn(payload))

    agent.run(msg, ctx)

    assert not target.exists(), "op=delete 应实际删除磁盘文件"
    latest = json.loads((ctx.task_dir / "patch_set_latest.json").read_text("utf-8"))
    delete_entry = next(f for f in latest["files"] if f["op"] == "delete")
    assert delete_entry["removed"] >= 2
    assert delete_entry["new_size"] == 0
