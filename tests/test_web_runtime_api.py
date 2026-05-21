"""P1：/api/tasks/{tid}/runtime/* 接口 smoke test。

避开 TestClient（starlette/httpx 版本不兼容），直接 await 路由函数。
"""
from __future__ import annotations

import asyncio
import importlib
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
    import web.server as server_mod  # type: ignore
    importlib.reload(server_mod)
    yield server_mod, tmp_path
    db_mod.reset_engine()


def _seed_runtime(task_id: str, artifacts_root: Path, *, ok: bool = True) -> None:
    task_dir = artifacts_root / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    if ok:
        report = {
            "failure_class": "ok",
            "runtime_kind": "python_http",
            "isolation": "subprocess",
            "port": 51234,
            "preview_url": "http://127.0.0.1:51234",
            "probe_path": "/",
            "probe_status_code": 200,
            "pid": 99999,
            "container_id": None,
            "exit_code": None,
            "duration_sec": 0.6,
            "env_retry_count": 0,
            "cpu_limit": 1.0,
            "mem_limit_mb": 512,
            "wall_timeout_sec": 60,
            "log_tail": "----- BEGIN -----\nINFO: server started\n",
            "error_message": "",
            "diagnostics": ["probe ok"],
            "debugger_hint": "",
        }
    else:
        report = {
            "failure_class": "boot_fail",
            "runtime_kind": "python_http",
            "isolation": "subprocess",
            "port": None,
            "preview_url": None,
            "probe_path": "/",
            "probe_status_code": None,
            "pid": None,
            "container_id": None,
            "exit_code": 1,
            "duration_sec": 0.3,
            "env_retry_count": 0,
            "cpu_limit": 1.0,
            "mem_limit_mb": 512,
            "wall_timeout_sec": 60,
            "log_tail": "Traceback...\n",
            "error_message": "ImportError: foo",
            "diagnostics": [],
            "debugger_hint": "检查 import 路径",
        }
    (task_dir / "runtime.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (task_dir / "runtime_log.txt").write_text(
        "----- BEGIN PROCESS OUTPUT -----\n"
        "INFO:     Started server\n"
        "INFO:     Uvicorn running\n"
        "----- END PROCESS OUTPUT -----\n",
        encoding="utf-8",
    )


def test_get_latest_runtime_ok(web_env):
    server_mod, tmp_path = web_env
    tid = "019df400-aaaa-aaaa-aaaa-000000000001"
    repo.create_task(tid, "demo")
    _seed_runtime(tid, tmp_path / "artifacts", ok=True)

    body = asyncio.run(server_mod.get_latest_runtime(tid))
    assert body["failure_class"] == "ok"
    assert body["preview_url"] == "http://127.0.0.1:51234"
    assert body["probe_status_code"] == 200


def test_get_latest_runtime_404_when_missing(web_env):
    server_mod, _ = web_env
    tid = "019df400-bbbb-bbbb-bbbb-000000000002"
    repo.create_task(tid, "demo")
    with pytest.raises(HTTPException) as ex:
        asyncio.run(server_mod.get_latest_runtime(tid))
    assert ex.value.status_code == 404


def test_get_latest_runtime_404_for_unknown_task(web_env):
    server_mod, _ = web_env
    with pytest.raises(HTTPException) as ex:
        asyncio.run(server_mod.get_latest_runtime("non-existent-task"))
    assert ex.value.status_code == 404


def test_get_runtime_log_returns_tail(web_env):
    server_mod, tmp_path = web_env
    tid = "019df400-cccc-cccc-cccc-000000000003"
    repo.create_task(tid, "demo")
    _seed_runtime(tid, tmp_path / "artifacts", ok=True)

    body = asyncio.run(server_mod.get_runtime_log(tid, tail=16384))
    assert "Uvicorn running" in body["content"]
    assert body["task_id"] == tid


def test_get_runtime_log_404_when_missing(web_env):
    server_mod, _ = web_env
    tid = "019df400-dddd-dddd-dddd-000000000004"
    repo.create_task(tid, "demo")
    with pytest.raises(HTTPException) as ex:
        asyncio.run(server_mod.get_runtime_log(tid))
    assert ex.value.status_code == 404
