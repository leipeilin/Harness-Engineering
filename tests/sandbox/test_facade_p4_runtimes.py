"""P4: facade 对 NODE_VITE / STATIC_HTML 全路径行为的测试。"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from harness.sandbox import (
    FailureClass,
    RuntimeKind,
    SandboxRunRequest,
    detect_runtime_kind,
    run_sandbox_for_task,
)
from harness.sandbox.config import SandboxConfig


# ── static_html 全路径贯通 ──────────────────────────
def test_static_html_e2e(tmp_path: Path):
    """detect=static_html → facade → subprocess(http.server) → OK + preview_url。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "index.html").write_text("<html>hi</html>", encoding="utf-8")

    # 显式指定模板（不依赖默认 yaml 加载）
    cfg = SandboxConfig(
        enabled=True,
        max_env_retries=0,
        cold_start_budget_sec=8,
        wall_timeout_sec=10,
        entrypoint_templates={
            "static_html": [
                sys.executable, "-m", "http.server", "{port}", "--directory", "src",
            ],
        },
    )
    assert detect_runtime_kind(tmp_path) == RuntimeKind.STATIC_HTML
    report = run_sandbox_for_task(task_id="t-s", task_dir=tmp_path, config=cfg)
    assert report.failure_class == FailureClass.OK.value, report.error_message
    assert report.runtime_kind == "static_html"
    assert report.preview_url and "127.0.0.1" in report.preview_url
    assert (tmp_path / "runtime.json").is_file()


# ── NODE_VITE 环境缺失分支 ──────────────────────────
def test_node_vite_unsupported_when_no_pkg(tmp_path: Path):
    """没有 package.json 也没有 src 目录 → UNSUPPORTED。"""
    # 强制 detect 出 NODE_VITE：用 runtime_kind.txt 显式覆盖
    (tmp_path / "runtime_kind.txt").write_text("node_vite", encoding="utf-8")
    cfg = SandboxConfig(enabled=True, max_env_retries=0)
    report = run_sandbox_for_task(task_id="t-v1", task_dir=tmp_path, config=cfg)
    assert report.failure_class == FailureClass.UNSUPPORTED.value
    assert "package.json" in report.error_message


def test_node_vite_env_fail_when_no_pkg_but_src(tmp_path: Path):
    """有 src 但缺 package.json → ENV_FAIL，提示 Generator 该补 package.json。"""
    (tmp_path / "runtime_kind.txt").write_text("node_vite", encoding="utf-8")
    src = tmp_path / "src"
    src.mkdir()
    (src / "App.vue").write_text("<template></template>", encoding="utf-8")
    cfg = SandboxConfig(enabled=True, max_env_retries=0)
    report = run_sandbox_for_task(task_id="t-v2", task_dir=tmp_path, config=cfg)
    assert report.failure_class == FailureClass.ENV_FAIL.value
    assert "package.json" in report.error_message


def test_node_vite_env_fail_when_no_node(tmp_path: Path, monkeypatch):
    """node/npm 不在 PATH → ENV_FAIL，给出明确提示。"""
    (tmp_path / "runtime_kind.txt").write_text("node_vite", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        '{"name":"x","scripts":{"dev":"vite"}}', encoding="utf-8"
    )
    # 让 shutil.which 始终返回 None
    monkeypatch.setattr("shutil.which", lambda *a, **k: None)
    cfg = SandboxConfig(enabled=True, max_env_retries=0)
    report = run_sandbox_for_task(task_id="t-v3", task_dir=tmp_path, config=cfg)
    assert report.failure_class == FailureClass.ENV_FAIL.value
    assert "Node" in report.error_message or "node" in report.error_message


def test_node_vite_skips_install_when_node_modules_exists(tmp_path: Path, monkeypatch):
    """node_modules 已存在则不调 npm install，直接进 runner（这里 runner 会因为没真 vite 失败，但分支已被覆盖）。"""
    (tmp_path / "runtime_kind.txt").write_text("node_vite", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"name":"x"}', encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    # mock node/npm 存在
    monkeypatch.setattr("shutil.which", lambda *a, **k: "/usr/bin/node")
    # 用 stub Runner 验证 facade 已经把请求传到 runner
    from harness.sandbox.base import RuntimeReport, SandboxRunRequest

    received: dict = {}

    class _SpyRunner:
        name = "subprocess"
        def run(self, request: SandboxRunRequest) -> RuntimeReport:
            received["called"] = True
            received["kind"] = request.runtime_kind
            received["cold"] = request.cold_start_budget_sec
            return RuntimeReport(
                failure_class=FailureClass.OK.value,
                runtime_kind=request.runtime_kind.value,
            )

    cfg = SandboxConfig(enabled=True, max_env_retries=0, cold_start_budget_sec=30)
    report = run_sandbox_for_task(
        task_id="t-v4", task_dir=tmp_path, config=cfg, runner=_SpyRunner(),
    )
    assert report.failure_class == FailureClass.OK.value
    assert received["called"] is True
    assert received["kind"] == RuntimeKind.NODE_VITE
    # P4 facade 把 cold_start 抬到至少 90s
    assert received["cold"] >= 90
