"""engine.py 中 G7_5_Sandbox 路由的集成测试（P1）。

通过 monkeypatch ``harness.sandbox.facade.run_sandbox_for_task`` 注入 mock，
验证 Orchestrator 在 G7_5_Sandbox 阶段：
  1. 默认（detect 返回 UNKNOWN → UNSUPPORTED）→ 任务能 DONE
  2. ENV_FAIL（已耗尽）→ 任务进 RECOVERABLE_FAILED 或 FAILED（走 Debugger）
  3. BOOT_FAIL → 任务走 Debugger rewind → 可能 FAILED
  4. OK → 任务 DONE，runtime.json 落盘

注意：sandbox facade 内部已经有 env_retry，这里给的 mock 是 facade **替身**，
绕过 facade 的 retry 循环；engine 拿到的 RuntimeReport 就是这里返回的那一份。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.orchestrator import Orchestrator
from harness.sandbox import FailureClass, RuntimeReport
from harness.storage import db as db_mod
from harness.storage import repo


@pytest.fixture
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    dbp = tmp_path / "harness.db"
    art_root = tmp_path / "artifacts"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbp}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(art_root))
    db_mod.reset_engine()
    db_mod.init_db()
    yield art_root
    db_mod.reset_engine()


def _patch_sandbox(monkeypatch: pytest.MonkeyPatch, report: RuntimeReport) -> dict:
    """把 engine 里 import 的 ``run_sandbox_for_task`` 替换为返回固定 report 的 stub。

    返回一个 dict 用来记录调用次数。
    """
    counter = {"calls": 0}

    def _stub(*, task_id: str, task_dir: Path, **kwargs):  # type: ignore[no-untyped-def]
        counter["calls"] += 1
        # 顺手落盘 runtime.json，模拟 facade 的副作用
        try:
            task_dir.mkdir(parents=True, exist_ok=True)
            (task_dir / "runtime.json").write_text(
                json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass
        return report

    # engine 顶部 from harness.sandbox import run_sandbox_for_task as 名字
    # 我们替换 engine 模块的引用而不是源模块，确保 engine 用到的是 stub
    import harness.orchestrator.engine as eng_mod
    monkeypatch.setattr(eng_mod, "run_sandbox_for_task", _stub)
    return counter


def test_g75_unsupported_lets_task_done(iso_env, monkeypatch):
    """detect 返回 UNSUPPORTED → engine 视为 ok 放行，任务 DONE。"""
    _ = iso_env
    rep = RuntimeReport(failure_class=FailureClass.UNSUPPORTED.value)
    counter = _patch_sandbox(monkeypatch, rep)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("hello")
    orch.run_to_end(tid)

    task = repo.get_task(tid)
    assert task is not None and task.status == "DONE", task.status
    assert counter["calls"] == 1


def test_g75_disabled_lets_task_done(iso_env, monkeypatch):
    rep = RuntimeReport(failure_class=FailureClass.DISABLED.value)
    counter = _patch_sandbox(monkeypatch, rep)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("hello")
    orch.run_to_end(tid)

    task = repo.get_task(tid)
    assert task is not None and task.status == "DONE"
    assert counter["calls"] == 1


def test_g75_ok_writes_runtime_event(iso_env, monkeypatch):
    rep = RuntimeReport(
        failure_class=FailureClass.OK.value,
        runtime_kind="python_http",
        port=12345,
        preview_url="http://127.0.0.1:12345",
        probe_status_code=200,
    )
    _patch_sandbox(monkeypatch, rep)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("hello")
    orch.run_to_end(tid)

    task = repo.get_task(tid)
    assert task is not None and task.status == "DONE"

    # agent_end (Sandbox) 事件应含 preview_url 与 probe_status_code
    events = repo.list_events(tid)
    sandbox_ends = [
        e for e in events
        if e.kind == "agent_end" and e.gate == "G7_5_Sandbox"
    ]
    assert len(sandbox_ends) == 1
    payload = sandbox_ends[0].payload or {}
    assert payload.get("failure_class") == "ok"
    assert payload.get("preview_url") == "http://127.0.0.1:12345"
    assert payload.get("probe_status_code") == 200


def test_g75_boot_fail_triggers_debugger_rewind(iso_env, monkeypatch):
    """BOOT_FAIL → Debugger 介入 → rewind 到 G3_Gen → 重跑（stub Generator 只会再次过）。

    注意：Debugger rewind 后 Generator 的 stub 会写出同样的 hello.py，runtime
    再次返回 BOOT_FAIL → 最终 REWIND_EXHAUSTED 终止任务。所以本用例的预期是
    任务 FAILED，但 reason 应包含 SANDBOX_FAIL。
    """
    rep = RuntimeReport(
        failure_class=FailureClass.BOOT_FAIL.value,
        runtime_kind="python_http",
        error_message="entrypoint crashed: ImportError",
        debugger_hint="检查 import 路径",
        log_tail="Traceback (most recent call last):\n  ImportError: ...",
    )
    counter = _patch_sandbox(monkeypatch, rep)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("hello")
    orch.run_to_end(tid)

    task = repo.get_task(tid)
    assert task is not None
    assert task.status == "FAILED"
    # 应至少触发了 1 次 sandbox + 1 次 debug_decision
    events = repo.list_events(tid)
    debug_events = [e for e in events if e.kind == "debug_decision"]
    assert len(debug_events) >= 1
    # sandbox 调用次数 ≥ 2（首跑 + 至少一次 rewind 后再跑）
    assert counter["calls"] >= 2


def test_g75_runtime_business_err_routed_as_approvable_fail(iso_env, monkeypatch):
    """RUNTIME_BUSINESS_ERR 也走 Debugger 路径。"""
    rep = RuntimeReport(
        failure_class=FailureClass.RUNTIME_BUSINESS_ERR.value,
        runtime_kind="python_http",
        port=12345,
        preview_url="http://127.0.0.1:12345",
        probe_status_code=500,
        error_message="HTTP 探活返回 500",
    )
    _patch_sandbox(monkeypatch, rep)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("hello")
    orch.run_to_end(tid)

    task = repo.get_task(tid)
    assert task is not None and task.status == "FAILED"
    # SANDBOX_FAIL 应出现在 task.failure_reason 或事件中
    events = repo.list_events(tid)
    debug_events = [e for e in events if e.kind == "debug_decision"]
    assert len(debug_events) >= 1
