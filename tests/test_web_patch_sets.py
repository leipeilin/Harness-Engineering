"""Phase 3：patch_set 查询接口 smoke test。

避开 TestClient（starlette 0.27 + httpx 0.28 不兼容），直接 await 路由函数。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from harness.storage import db as db_mod
from harness.storage import repo


@pytest.fixture()
def web_env(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "harness.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(tmp_path / "artifacts"))
    db_mod.reset_engine()
    db_mod.init_db()
    import importlib
    import web.server as server_mod  # type: ignore
    importlib.reload(server_mod)
    yield server_mod, tmp_path
    db_mod.reset_engine()


def _seed_patch_sets(task_id: str, artifacts_root: Path) -> None:
    """在 artifacts/<task_id>/ 下铺两轮假 patch_set 数据。"""
    task_dir = artifacts_root / task_id
    (task_dir / "patch_sets").mkdir(parents=True, exist_ok=True)
    round1 = {
        "task_id": task_id,
        "round": 1,
        "is_rewind": False,
        "generated_at": "2025-01-01T00:00:00+00:00",
        "summary": {"keep": 0, "modify": 0, "add": 1, "delete": 0, "skipped": 0},
        "response_to_debugger": "",
        "files": [
            {
                "path": "src/hello.py",
                "op": "add",
                "added": 5,
                "removed": 0,
                "diff": "--- a/src/hello.py\n+++ b/src/hello.py\n@@\n+def hello():\n+    return 'ok'\n",
                "old_size": 0,
                "new_size": 30,
            }
        ],
    }
    round2 = {
        "task_id": task_id,
        "round": 2,
        "is_rewind": True,
        "generated_at": "2025-01-01T00:01:00+00:00",
        "summary": {"keep": 1, "modify": 1, "add": 0, "delete": 0, "skipped": 0},
        "response_to_debugger": "已修复 docstring 问题",
        "files": [
            {
                "path": "src/hello.py",
                "op": "modify",
                "added": 1,
                "removed": 1,
                "diff": "--- a/src/hello.py\n+++ b/src/hello.py\n@@\n-def hello():\n+def hello() -> str:\n",
                "old_size": 30,
                "new_size": 32,
            },
            {
                "path": "src/util.py",
                "op": "keep",
                "added": 0,
                "removed": 0,
                "diff": "",
                "old_size": 12,
                "new_size": 12,
            },
        ],
    }
    (task_dir / "patch_sets" / "round_001.json").write_text(
        json.dumps(round1, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (task_dir / "patch_sets" / "round_002.json").write_text(
        json.dumps(round2, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (task_dir / "patch_set_latest.json").write_text(
        json.dumps(round2, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def test_list_patch_sets_returns_summary_only(web_env):
    server_mod, tmp_path = web_env
    tid = "019df300-aaaa-aaaa-aaaa-000000000001"
    repo.create_task(tid, "demo")
    _seed_patch_sets(tid, tmp_path / "artifacts")

    body = asyncio.run(server_mod.list_patch_sets(tid))
    assert isinstance(body, list) and len(body) == 2
    assert body[0]["round"] == 1 and body[1]["round"] == 2
    # 摘要不应含 diff 文本
    for entry in body:
        for f in entry["files"]:
            assert "diff" not in f
    assert body[0]["is_rewind"] is False
    assert body[1]["is_rewind"] is True


def test_get_latest_patch_set_returns_full(web_env):
    server_mod, tmp_path = web_env
    tid = "019df300-bbbb-bbbb-bbbb-000000000002"
    repo.create_task(tid, "demo")
    _seed_patch_sets(tid, tmp_path / "artifacts")

    body = asyncio.run(server_mod.get_latest_patch_set(tid))
    assert body["round"] == 2
    assert body["response_to_debugger"] == "已修复 docstring 问题"
    modify = next(f for f in body["files"] if f["op"] == "modify")
    assert "--- a/src/hello.py" in modify["diff"]


def test_get_patch_set_by_round(web_env):
    server_mod, tmp_path = web_env
    tid = "019df300-cccc-cccc-cccc-000000000003"
    repo.create_task(tid, "demo")
    _seed_patch_sets(tid, tmp_path / "artifacts")

    body = asyncio.run(server_mod.get_patch_set_by_round(tid, 1))
    assert body["round"] == 1

    with pytest.raises(HTTPException) as ex:
        asyncio.run(server_mod.get_patch_set_by_round(tid, 99))
    assert ex.value.status_code == 404


def test_patch_sets_for_unknown_task_404(web_env):
    server_mod, _ = web_env
    with pytest.raises(HTTPException) as ex1:
        asyncio.run(server_mod.list_patch_sets("non-existent"))
    assert ex1.value.status_code == 404
    with pytest.raises(HTTPException) as ex2:
        asyncio.run(server_mod.get_latest_patch_set("non-existent"))
    assert ex2.value.status_code == 404


def test_list_patch_sets_empty_for_no_files(web_env):
    server_mod, _ = web_env
    tid = "019df300-dddd-dddd-dddd-000000000004"
    repo.create_task(tid, "no patches yet")
    body = asyncio.run(server_mod.list_patch_sets(tid))
    assert body == []
