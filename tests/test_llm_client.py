"""Phase 0：LLMClient + PromptCache + CostMeter 单元测试。

不依赖真实 litellm —— 通过注入 ``completion_fn`` 模拟响应。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.llm import (
    LLMClient,
    NullCache,
    PlannerOutput,
    SQLiteCache,
)
from harness.llm.cache import make_cache_key
from harness.llm.config import load_llm_config, reset_config
from harness.llm.cost import compute_usd
from harness.llm.errors import SchemaViolationError
from harness.storage import db as db_mod
from harness.storage import repo
from harness.storage.models import LLMCache, LLMCall


# ── fixtures ──────────────────────────────────────────────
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
    task_id = "019df000-0000-0000-0000-000000000001"
    repo.create_task(task_id, "test requirement")
    return task_id


# ── fake completion ───────────────────────────────────────
def _fake_completion_factory(payload: dict, tokens_in: int = 100, tokens_out: int = 50):
    """制造一个伪 litellm 响应对象（类 dict 结构也可）。"""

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


def _bad_then_good_factory(good_payload: dict):
    """第一次返回缺字段的 JSON，第二次返回合法 JSON。"""
    calls = {"n": 0}

    def _fn(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            content = json.dumps({"title": "only-title"})  # 缺 write_scope / acceptance_criteria
        else:
            content = json.dumps(good_payload)
        return {
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20},
        }

    return _fn, calls


# ── 测试：基础调用 + 记账 ─────────────────────────────────
def test_llm_client_basic_call_records_cost(fresh_task):
    task_id = fresh_task
    payload = {
        "title": "hello task",
        "write_scope": ["artifacts/<task_id>/src/"],
        "acceptance_criteria": ["crit1", "crit2"],
        "reasoning": "because",
    }
    client = LLMClient(
        cache=NullCache(),
        completion_fn=_fake_completion_factory(payload, tokens_in=120, tokens_out=60),
    )
    out, cost = client.call(
        agent="Planner",
        task_id=task_id,
        gate="G1_Plan",
        tier="small",
        system="you are Planner",
        user="do it",
        response_schema=PlannerOutput,
    )
    assert isinstance(out, PlannerOutput)
    assert out.title == "hello task"
    assert cost.tokens_in == 120
    assert cost.tokens_out == 60
    assert cost.usd > 0

    # DB 侧：应有 1 条 llm_calls，Task.cost_used_usd 被累加
    from sqlmodel import select

    with db_mod.session_scope() as s:
        rows = list(s.exec(select(LLMCall).where(LLMCall.task_id == task_id)).all())
        assert len(rows) == 1
        assert rows[0].status == "ok"
        assert rows[0].cache_hit is False
        assert rows[0].tokens_in == 120

    task = repo.get_task(task_id)
    assert task is not None
    assert task.cost_used_usd > 0


# ── 测试：schema 校验失败会带错重问一次 ───────────────────
def test_llm_client_schema_retry(fresh_task):
    task_id = fresh_task
    good = {
        "title": "after retry",
        "write_scope": ["artifacts/<task_id>/src/"],
        "acceptance_criteria": ["a", "b"],
        "reasoning": "ok",
    }
    fn, calls = _bad_then_good_factory(good)
    client = LLMClient(cache=NullCache(), completion_fn=fn)
    out, _ = client.call(
        agent="Planner",
        task_id=task_id,
        gate="G1_Plan",
        tier="small",
        system="sys",
        user="user",
        response_schema=PlannerOutput,
    )
    assert out.title == "after retry"
    assert calls["n"] == 2  # 证明走了一次重试


# ── 测试：schema 两次都失败应抛 SchemaViolationError ──────
def test_llm_client_schema_retry_exhausted(fresh_task):
    task_id = fresh_task

    def fn(**kwargs):
        return {
            "choices": [{"message": {"content": "{\"title\":\"x\"}"}}],  # 一直缺字段
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }

    client = LLMClient(cache=NullCache(), completion_fn=fn)
    with pytest.raises(SchemaViolationError):
        client.call(
            agent="Planner",
            task_id=task_id,
            gate="G1_Plan",
            tier="small",
            system="s",
            user="u",
            response_schema=PlannerOutput,
        )

    # 失败也要记账（status=schema_invalid，usd=0）
    from sqlmodel import select

    with db_mod.session_scope() as s:
        rows = list(s.exec(select(LLMCall).where(LLMCall.task_id == task_id)).all())
        assert len(rows) == 1
        assert rows[0].status == "schema_invalid"


# ── 测试：缓存命中 ────────────────────────────────────────
def test_llm_client_cache_hit(fresh_task):
    task_id = fresh_task
    payload = {
        "title": "cached",
        "write_scope": ["artifacts/<task_id>/src/"],
        "acceptance_criteria": ["a", "b"],
        "reasoning": "r",
    }
    cache = SQLiteCache(default_ttl_sec=60)

    call_n = {"n": 0}

    def fn(**kwargs):
        call_n["n"] += 1
        return {
            "choices": [{"message": {"content": json.dumps(payload)}}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 15},
        }

    client = LLMClient(cache=cache, completion_fn=fn)

    # 1st: miss
    out1, cost1 = client.call(
        agent="Planner", task_id=task_id, gate="G1_Plan", tier="small",
        system="s", user="u", response_schema=PlannerOutput,
    )
    assert cost1.cache_hit is False
    assert call_n["n"] == 1

    # 2nd: hit
    out2, cost2 = client.call(
        agent="Planner", task_id=task_id, gate="G1_Plan", tier="small",
        system="s", user="u", response_schema=PlannerOutput,
    )
    assert cost2.cache_hit is True
    assert cost2.usd == 0
    assert call_n["n"] == 1  # 没有再打真后端
    assert out1.title == out2.title

    # DB：应该 1 条 ok + 1 条 cache_hit
    from sqlmodel import select

    with db_mod.session_scope() as s:
        rows = list(s.exec(select(LLMCall).where(LLMCall.task_id == task_id)).all())
        assert len(rows) == 2
        statuses = sorted(r.status for r in rows)
        assert statuses == ["cache_hit", "ok"]


# ── 测试：缓存 key 稳定性 ─────────────────────────────────
def test_cache_key_stable():
    k1 = make_cache_key(model="m", system="s", user="u", temperature=0.2, schema_name="X")
    k2 = make_cache_key(model="m", system="s", user="u", temperature=0.2, schema_name="X")
    k3 = make_cache_key(model="m", system="s", user="u", temperature=0.3, schema_name="X")
    assert k1 == k2
    assert k1 != k3


# ── 测试：70% 软警戒线告警 ────────────────────────────────
def test_budget_soft_warning(fresh_task, monkeypatch, capsys):
    task_id = fresh_task
    # 让预算足够小以越过 70%，但又必须大于一次调用成本的 100%，否则会同时命中硬熔断
    # small tier: price_in=0.139 / price_out=0.278 per Mtok
    # 50 in + 30 out → 约 1.53e-5 USD；设预算 2e-5 → ratio ≈ 0.76（>=0.7, <1.0）
    monkeypatch.setenv("HARNESS_TASK_BUDGET_USD", "0.00002")
    reset_config()

    payload = {
        "title": "t",
        "write_scope": ["artifacts/<task_id>/src/"],
        "acceptance_criteria": ["a", "b"],
        "reasoning": "r",
    }
    client = LLMClient(
        cache=NullCache(),
        completion_fn=_fake_completion_factory(payload, tokens_in=50, tokens_out=30),
    )
    client.call(
        agent="Planner", task_id=task_id, gate="G1_Plan", tier="small",
        system="s", user="u", response_schema=PlannerOutput,
    )
    err = capsys.readouterr().err
    assert "Budget" in err

    # 应有 budget_warning 事件，且不应触发 budget_exceeded
    events = repo.list_events(task_id)
    kinds = [e.kind for e in events]
    assert "budget_warning" in kinds
    assert "budget_exceeded" not in kinds, f"不该触发硬熔断；events={kinds}"


# ── 测试：compute_usd 正确性 ──────────────────────────────
def test_compute_usd():
    # 100 in * 0.27/M = 2.7e-5；50 out * 1.10/M = 5.5e-5 → 合计 8.2e-5
    usd = compute_usd(100, 50, price_in_per_mtok=0.27, price_out_per_mtok=1.10)
    assert abs(usd - 8.2e-5) < 1e-9


# ── 测试：SQLiteCache 过期 ────────────────────────────────
def test_sqlite_cache_expiry(temp_db):
    from harness.llm.schemas import CachedResponse

    cache = SQLiteCache(default_ttl_sec=1)
    cache.put("k1", CachedResponse(model="m", response_json="{}", tokens_in=1, tokens_out=1))
    assert cache.get("k1") is not None

    # 手动过期
    from datetime import datetime, timedelta, timezone

    with db_mod.session_scope() as s:
        row = s.get(LLMCache, "k1")
        assert row is not None
        row.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=10)
        s.add(row)

    assert cache.get("k1") is None


# ── 测试：agent LLM 开关 ──────────────────────────────────
def test_agent_llm_toggle(temp_db, monkeypatch):
    cfg = load_llm_config(force=True)
    # config/agents.yaml 默认全部 false
    assert cfg.agent_llm_enabled("Planner") is False

    # env 可覆盖
    monkeypatch.setenv("HARNESS_LLM_AGENT_PLANNER", "on")
    assert cfg.agent_llm_enabled("Planner") is True

    monkeypatch.setenv("HARNESS_LLM_AGENT_PLANNER", "off")
    assert cfg.agent_llm_enabled("Planner") is False


# ── 测试：fallback 模式读取 ───────────────────────────────
def test_fallback_mode(temp_db, monkeypatch):
    cfg = load_llm_config(force=True)
    assert cfg.fallback_mode == "strict"
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "stub")
    assert cfg.fallback_mode == "stub"
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "strict")
    assert cfg.fallback_mode == "strict"


# ── 测试：cache 可一键禁用 ────────────────────────────────
def test_cache_env_disable(temp_db, monkeypatch):
    cfg = load_llm_config(force=True)
    assert cfg.cache_runtime_enabled is True
    monkeypatch.setenv("HARNESS_LLM_CACHE", "off")
    assert cfg.cache_runtime_enabled is False
