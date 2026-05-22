"""P3: code-revisions API smoke test。

避开 TestClient（starlette/httpx 版本不兼容），直接 await 路由函数。
"""
from __future__ import annotations

import asyncio
import importlib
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
    import web.server as server_mod  # type: ignore
    importlib.reload(server_mod)
    yield server_mod, tmp_path
    db_mod.reset_engine()


def _seed(server_mod, tmp_path: Path, task_id: str):
    repo.create_task(task_id, "demo")
    src = tmp_path / "artifacts" / task_id / "src"
    src.mkdir(parents=True)
    (src / "a.py").write_text("v1\n", encoding="utf-8")
    repo.create_code_revision(task_id, src_dir=src, trigger="generator")
    (src / "a.py").write_text("v2\n", encoding="utf-8")
    (src / "b.py").write_text("new\n", encoding="utf-8")
    repo.create_code_revision(task_id, src_dir=src, trigger="manual", round_no=2)


def test_list_code_revisions(web_env):
    server_mod, tmp_path = web_env
    tid = "019df600-0001-0001-0001-000000000001"
    _seed(server_mod, tmp_path, tid)
    body = asyncio.run(server_mod.list_code_revisions(tid))
    assert isinstance(body, list)
    assert len(body) == 2
    assert body[0]["version"] == 1
    assert body[0]["trigger"] == "generator"
    assert body[1]["version"] == 2
    assert body[1]["trigger"] == "manual"
    assert body[1]["round_no"] == 2
    assert "summary" in body[1]


def test_get_code_revision_with_diff(web_env):
    server_mod, tmp_path = web_env
    tid = "019df600-0002-0002-0002-000000000002"
    _seed(server_mod, tmp_path, tid)
    body = asyncio.run(server_mod.get_code_revision(tid, 2))
    assert body["version"] == 2
    assert "files_manifest" in body
    assert "a.py" in body["files_manifest"]
    assert "b.py" in body["files_manifest"]
    assert "diff_unified" in body


def test_get_code_revision_404(web_env):
    server_mod, tmp_path = web_env
    tid = "019df600-0003-0003-0003-000000000003"
    repo.create_task(tid, "demo")
    with pytest.raises(HTTPException) as ex:
        asyncio.run(server_mod.get_code_revision(tid, 99))
    assert ex.value.status_code == 404


def test_list_code_revisions_404_for_unknown_task(web_env):
    server_mod, _ = web_env
    with pytest.raises(HTTPException) as ex:
        asyncio.run(server_mod.list_code_revisions("nope"))
    assert ex.value.status_code == 404
