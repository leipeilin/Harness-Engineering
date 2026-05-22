"""fr_id 正则放宽（kebab + snake 都接受）+ schema retry 字段级反馈测试。

复用 tests/test_llm_client.py 同款 completion_fn 注入策略，
不依赖真实 LLM。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from harness.llm import LLMClient, NullCache
from harness.llm.config import reset_config
from harness.llm.schemas import (
    ArchitectFR,
    ArchitectOutput,
    extract_pattern_violations,
)
from harness.storage import db as db_mod
from harness.storage import repo


# ── fixtures（与 test_llm_client.py 同款） ──────────────────
@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "harness.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    db_mod.reset_engine()
    db_mod.init_db()
    reset_config()
    yield db_path
    db_mod.reset_engine()
    reset_config()


@pytest.fixture()
def fresh_task(temp_db, monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(tmp_path / "artifacts"))
    task_id = "019df700-0000-0000-0000-000000000001"
    repo.create_task(task_id, "test requirement")
    return task_id


def _fr(**overrides) -> dict:
    """构造一个最小合法 ArchitectFR 字典（用于参数化）。"""
    base = {
        "fr_id": "FR-01-hello",
        "endpoint": "POST /api/v1/hello",
        "summary": "say hi",
        "input": {"name": "string/required"},
        "output": {"greeting": "string/required"},
        "preconditions": [],
        "postconditions": ["响应体 output.greeting 存在"],
        "errors": ["E_VALIDATION_ERROR"],
        "idempotency_key": "",
        "rate_limit": "",
    }
    base.update(overrides)
    return base


def _impl_plan() -> dict:
    return {
        "language": "Python",
        "language_version": "3.12",
        "framework": "FastAPI",
        "framework_version": "0.115",
        "directory_layout": "src/\n  app.py",
        "modules": [
            {"path": "src/app.py", "role": "入口", "key_apis": []},
        ],
        "naming_convention": "snake_case for funcs; PascalCase for classes",
        "error_mapping": [],
        "dependencies": ["fastapi>=0.115,<1.0"],
        "notes": "",
    }


def _feasibility() -> dict:
    return {
        "performance": "PASS",
        "security": "PASS",
        "complexity": "PASS",
        "cost": "PASS",
    }


# ── A 组：fr_id 正则放宽（kebab/snake/纯编号 均接受） ─────────────
@pytest.mark.parametrize(
    "fr_id",
    [
        "FR-01",                  # 仅两位数字
        "FR-01-02",               # 子编号
        "FR-01-hello",            # 单段 slug
        "FR-02-create_article",   # snake
        "FR-02-create-article",   # kebab（之前会拒绝）
        "FR-03-list-orders",      # kebab，多连字符
        "FR-04-a1b2",             # 字母数字混
    ],
)
def test_fr_id_pattern_accepts_kebab_and_snake(fr_id: str):
    fr = ArchitectFR(**_fr(fr_id=fr_id))
    assert fr.fr_id == fr_id


@pytest.mark.parametrize(
    "fr_id",
    [
        "FR-01-CreateArticle",   # 大写
        "FR-01--foo",            # 分隔符开头
        "FR-01-_foo",            # 下划线开头
        "FR-01-",                # slug 段为空
        "FR-1-foo",              # 编号不足两位
        "FR-001-foo",            # 编号超过两位
    ],
)
def test_fr_id_pattern_rejects_invalid(fr_id: str):
    with pytest.raises(ValidationError):
        ArchitectFR(**_fr(fr_id=fr_id))


# ── B 组：extract_pattern_violations 行为 ─────────────────────────
def test_extract_violations_returns_loc_pattern_sample_hint():
    """从 ArchitectOutput 验证错误中能解析出 fr_id 违例 + 命中的 sample/hint。"""
    bad = {
        "overview": "x" * 50,
        "frs": [
            _fr(fr_id="FR-01-CreateArticle"),  # 大写不合规
        ],
        "feasibility": _feasibility(),
        "impl_plan": _impl_plan(),
    }
    try:
        ArchitectOutput.model_validate(bad)
    except ValidationError as exc:
        violations = extract_pattern_violations(exc)
    else:  # pragma: no cover — 不应执行到这
        pytest.fail("expected ValidationError")

    assert len(violations) == 1, violations
    v = violations[0]
    assert "fr_id" in v["loc"]
    assert v["input"] == "FR-01-CreateArticle"
    # _PATTERN_TO_HINT 注册了 fr_id pattern → sample/hint 必须非空
    assert v["sample"], "sample 应该来自 _PATTERN_TO_HINT 注册项"
    assert "FR-" in v["sample"]
    assert v["hint"], "hint 应该来自 _PATTERN_TO_HINT 注册项"
    assert "fr_id" in v["hint"]


def test_extract_violations_ignores_non_pattern_errors():
    """非 pattern 类违例（如 missing field）不应进入返回列表。"""
    try:
        ArchitectFR(fr_id="FR-01-hello")  # 缺 endpoint/summary 等
    except ValidationError as exc:
        violations = extract_pattern_violations(exc)
    else:  # pragma: no cover
        pytest.fail("expected ValidationError")
    assert violations == []


# ── C 组：retry prompt 集成 —— 第一次给 kebab，第二次该把 hint 拼进 prompt ──
def _bad_kebab_then_good_factory():
    """第一次返回 fr_id 用 kebab+大写（不合规），并捕获 retry 时的 user prompt。"""
    captured: dict = {"calls": 0, "users": []}

    bad_payload = {
        "overview": "demo",
        "frs": [
            {
                "fr_id": "FR-01-CreateArticle",  # 大写违规
                "endpoint": "POST /api/v1/articles",
                "summary": "create",
                "input": {"title": "string/required"},
                "output": {"article_id": "string/required"},
                "preconditions": [],
                "postconditions": ["响应含 article_id"],
                "errors": ["E_VALIDATION_ERROR"],
                "idempotency_key": "",
                "rate_limit": "",
            }
        ],
        "feasibility": _feasibility(),
        "impl_plan": _impl_plan(),
    }
    good_payload = json.loads(json.dumps(bad_payload))
    good_payload["frs"][0]["fr_id"] = "FR-01-create-article"  # kebab 现在合规

    def _fn(**kwargs):
        captured["calls"] += 1
        # litellm 标准入参里 user prompt 在 messages 中
        for m in kwargs.get("messages", []):
            if m.get("role") == "user":
                captured["users"].append(m.get("content", ""))
        payload = bad_payload if captured["calls"] == 1 else good_payload
        return {
            "choices": [{"message": {"content": json.dumps(payload)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20},
        }

    return _fn, captured


def test_schema_retry_injects_field_level_hint(fresh_task):
    """retry prompt 必须包含违例字段路径 + 合规样例 + hint。"""
    fn, captured = _bad_kebab_then_good_factory()
    client = LLMClient(cache=NullCache(), completion_fn=fn)

    out, _ = client.call(
        agent="Architect",
        task_id=fresh_task,
        gate="G2_Arch",
        tier="small",
        system="you are Architect",
        user="design the spec",
        response_schema=ArchitectOutput,
    )

    assert out.frs[0].fr_id == "FR-01-create-article"
    assert captured["calls"] == 2  # 一次失败 + 一次成功

    # 第二次 user prompt 必须含字段级线索
    retry_user = captured["users"][1]
    assert "frs.0.fr_id" in retry_user, retry_user
    assert "FR-01-CreateArticle" in retry_user  # 输入值回贴
    # 来自 _PATTERN_TO_HINT 的 sample
    assert "FR-01-create-article" in retry_user
    # 来自 _PATTERN_TO_HINT 的 hint 关键词（其中之一）
    assert "fr_id" in retry_user.lower()
