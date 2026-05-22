"""P2: 预览代理 API 集成测试。

避开 TestClient（starlette 0.27 + httpx 0.28 不兼容），直接 await 路由函数。
上游用 stdlib http.server 起一个真实端口；通过手工构造 starlette.Request 注入。
"""
from __future__ import annotations

import asyncio
import http.server
import importlib
import socket
import socketserver
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.requests import Request as StarletteRequest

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


@contextmanager
def _real_http_server():
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/":
                body = b"<html>preview-ok</html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Frame-Options", "DENY")
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/notfound":
                self.send_response(404)
                body = b"missing"
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/echo":
                body = b'{"echo":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(200)
                self.end_headers()

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length) if length else b""
            self.send_response(201)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a, **k):
            pass

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()

    httpd = socketserver.TCPServer(("127.0.0.1", port), _Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        yield port
    finally:
        httpd.shutdown()
        httpd.server_close()


def _inject_session(task_id: str, port: int):
    from harness.sandbox.session import SandboxSession, get_session_manager

    class _AlwaysAlive:
        def poll(self):
            return None

    sm = get_session_manager()
    sm.stop(task_id)
    now = time.time()
    sess = SandboxSession(
        task_id=task_id,
        port=port,
        pid=0,
        started_at=now,
        last_access_at=now,
        runtime_kind="static_html",
        isolation="subprocess",
        proc=_AlwaysAlive(),
        _cleanup=lambda: None,
    )
    sm.register(sess)


def _make_request(method: str, path: str, *, query: str = "", body: bytes = b"", headers=None) -> StarletteRequest:
    """构造一个最小可用的 starlette.Request。"""
    raw_headers = []
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode(), v.encode()))
    if body:
        raw_headers.append((b"content-length", str(len(body)).encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "headers": raw_headers,
        "scheme": "http",
        "server": ("127.0.0.1", 8080),
        "client": ("127.0.0.1", 12345),
        "root_path": "",
        "http_version": "1.1",
    }
    sent = {"done": False}

    async def receive():
        if sent["done"]:
            return {"type": "http.disconnect"}
        sent["done"] = True
        return {"type": "http.request", "body": body, "more_body": False}

    return StarletteRequest(scope, receive=receive)


# ── 用例 ──────────────────────────────────────────
def test_preview_status_when_stopped(web_env):
    server_mod, _ = web_env
    tid = "019df500-aaaa-aaaa-aaaa-000000000001"
    repo.create_task(tid, "demo")
    server_mod._get_sm().stop(tid)
    body = asyncio.run(server_mod.preview_status(tid))
    assert body["status"] == "stopped"


def test_preview_status_when_running(web_env):
    server_mod, _ = web_env
    tid = "019df500-bbbb-bbbb-bbbb-000000000002"
    repo.create_task(tid, "demo")
    with _real_http_server() as port:
        _inject_session(tid, port)
        try:
            body = asyncio.run(server_mod.preview_status(tid))
            assert body["status"] == "running"
            assert body["port"] == port
            assert body["proxy_path"].endswith(f"/{tid}/preview/proxy/")
        finally:
            server_mod._get_sm().stop(tid)


def test_preview_proxy_get_strips_xframe(web_env):
    server_mod, _ = web_env
    tid = "019df500-cccc-cccc-cccc-000000000003"
    repo.create_task(tid, "demo")
    with _real_http_server() as port:
        _inject_session(tid, port)
        try:
            req = _make_request("GET", f"/api/tasks/{tid}/preview/proxy/")
            resp = asyncio.run(server_mod.preview_proxy_root(tid, req))
            assert resp.status_code == 200
            assert b"preview-ok" in resp.body
            assert "x-frame-options" not in {k.lower() for k in resp.headers.keys()}
        finally:
            server_mod._get_sm().stop(tid)


def test_preview_proxy_status_passthrough(web_env):
    server_mod, _ = web_env
    tid = "019df500-dddd-dddd-dddd-000000000004"
    repo.create_task(tid, "demo")
    with _real_http_server() as port:
        _inject_session(tid, port)
        try:
            req = _make_request("GET", f"/api/tasks/{tid}/preview/proxy/notfound")
            resp = asyncio.run(server_mod.preview_proxy(tid, "notfound", req))
            assert resp.status_code == 404
            assert b"missing" in resp.body
        finally:
            server_mod._get_sm().stop(tid)


def test_preview_proxy_post_body(web_env):
    server_mod, _ = web_env
    tid = "019df500-eeee-eeee-eeee-000000000005"
    repo.create_task(tid, "demo")
    with _real_http_server() as port:
        _inject_session(tid, port)
        try:
            req = _make_request(
                "POST",
                f"/api/tasks/{tid}/preview/proxy/api/echo",
                body=b"hello-body",
                headers={"content-type": "application/octet-stream"},
            )
            resp = asyncio.run(server_mod.preview_proxy(tid, "api/echo", req))
            assert resp.status_code == 201
            assert resp.body == b"hello-body"
        finally:
            server_mod._get_sm().stop(tid)


def test_preview_proxy_409_when_no_session(web_env):
    server_mod, _ = web_env
    tid = "019df500-ffff-ffff-ffff-000000000006"
    repo.create_task(tid, "demo")
    server_mod._get_sm().stop(tid)
    req = _make_request("GET", f"/api/tasks/{tid}/preview/proxy/")
    with pytest.raises(HTTPException) as ex:
        asyncio.run(server_mod.preview_proxy_root(tid, req))
    assert ex.value.status_code == 409


def test_preview_stop(web_env):
    server_mod, _ = web_env
    tid = "019df500-1111-1111-1111-000000000007"
    repo.create_task(tid, "demo")
    with _real_http_server() as port:
        _inject_session(tid, port)
        body = asyncio.run(server_mod.stop_preview(tid))
        assert body["stopped"] is True
        body2 = asyncio.run(server_mod.stop_preview(tid))
        assert body2["stopped"] is False
