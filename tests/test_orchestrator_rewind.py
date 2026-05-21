"""Phase 2g：Debugger 自愈回路端到端集成测试。

验证点：
1. APPROVAL_AGENTS 的 verdict=FAIL 会触发 Debugger 旁路，主任务不立即 FAIL
2. Debugger 给出 rewind_to=G3_Gen，Orchestrator 跳回 G3 重跑
3. 第二次评审 PASS 后，任务能继续推进到 G8_Deliver 完成
4. 事件序列里存在 debug_decision + rewind 两类新事件
5. 超过 MAX_REWIND_PER_GATE 时，任务以 REWIND_EXHAUSTED 终止

为避免真调 LLM，所有测试都走 Stub 路径（Debugger stub 固定回退到 G3_Gen）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from harness.agents import AGENT_REGISTRY, AgentContext
from harness.agents.code_reviewer import CodeReviewer
from harness.contracts.hemcp import AgentResult, HEMessage
from harness.orchestrator import Orchestrator
from harness.orchestrator.engine import MAX_REWIND_PER_GATE
from harness.storage import db as db_mod
from harness.storage import repo


@pytest.fixture
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    dbp = tmp_path / "harness.db"
    art_root = tmp_path / "artifacts"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbp}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(art_root))
    # 强制所有 Agent 走 stub，避免任何真调 LLM
    monkeypatch.setenv("HARNESS_LLM_FALLBACK", "stub")
    for name in [
        "Planner", "Architect", "Generator", "CodeReviewer",
        "SecurityReviewer", "QA", "Debugger", "Observer",
    ]:
        monkeypatch.setenv(f"HARNESS_LLM_AGENT_{name.upper()}", "off")
    db_mod.reset_engine()
    db_mod.init_db()
    yield art_root
    db_mod.reset_engine()


def _patch_code_reviewer_fail_times(monkeypatch: pytest.MonkeyPatch, times: int) -> list[int]:
    """让 CodeReviewer 前 ``times`` 次判 FAIL，之后恢复 PASS。返回调用计数列表（长度 1）。"""
    original = CodeReviewer._act
    counter = [0]

    def flaky_act(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        counter[0] += 1
        if counter[0] <= times:
            # 人工构造一个 FAIL artifact（走 self.write 以走正常通道）
            art = self.write(
                ctx,
                "review_report.md",
                f"# Review FAIL (synthetic attempt {counter[0]})\n\n- 故意失败以测试回退",
            )
            return AgentResult(
                status="ok",
                verdict="FAIL",
                artifacts=[art],
                reason_chain=[
                    f"CodeReviewer(test-flaky): 人为 FAIL 第 {counter[0]} 次",
                    "CodeReviewer(test-flaky): 检测到 'hello' 函数未返回预期值",
                ],
                metrics={"findings": 1},
            )
        return original(self, msg, ctx)

    monkeypatch.setattr(CodeReviewer, "_act", flaky_act)
    return counter


def test_rewind_recovers_after_single_failure(iso_env, monkeypatch):
    """CodeReviewer 第一次 FAIL → Debugger 决策 rewind 到 G3_Gen → 第二次 PASS → 任务 DONE。"""
    _ = iso_env
    counter = _patch_code_reviewer_fail_times(monkeypatch, times=1)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("rewind 集成测试任务")
    orch.run_to_end(tid)

    task = repo.get_task(tid)
    assert task is not None, "task 不应消失"
    assert task.status == "DONE", f"应该最终 DONE，实际 {task.status}"
    assert task.current_gate == "G8_Deliver"
    assert counter[0] == 2, f"CodeReviewer 应被调两次（含 rewind），实际 {counter[0]}"

    events = repo.list_events(tid)
    kinds = [e.kind for e in events]
    assert "debug_decision" in kinds, "必须记录 Debugger 的决策事件"
    assert "rewind" in kinds, "必须记录 rewind 事件"

    # Debugger 的 agent_start/agent_end 也应该有
    debugger_starts = [e for e in events if e.kind == "agent_start" and e.agent == "Debugger"]
    assert len(debugger_starts) == 1, "Debugger 应被旁路调度 1 次"

    # rewind 目标必须是 G3_Gen
    rewind_events = [e for e in events if e.kind == "rewind"]
    assert len(rewind_events) == 1
    assert rewind_events[0].payload.get("to") == "G3_Gen"
    assert rewind_events[0].payload.get("attempts") == 1

    # G3_Gen 应该被进入两次（初次 + rewind 后）
    g3_enters = [e for e in events if e.kind == "gate_enter" and e.gate == "G3_Gen"]
    assert len(g3_enters) == 2, f"G3_Gen gate_enter 应 2 次，实际 {len(g3_enters)}"

    # Debugger 的 debug_report.md 应该落盘
    assert (iso_env / tid / "debug_report.md").exists()


def test_rewind_exhausted_fails_task(iso_env, monkeypatch):
    """CodeReviewer 连续 FAIL 超过 MAX_REWIND_PER_GATE 次 → 任务以 REWIND_EXHAUSTED 终止。"""
    _ = iso_env
    # 让 CodeReviewer 比上限多 FAIL 1 次
    _patch_code_reviewer_fail_times(monkeypatch, times=MAX_REWIND_PER_GATE + 1)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("rewind 上限测试任务")
    orch.run_to_end(tid)

    task = repo.get_task(tid)
    assert task is not None
    assert task.status == "FAILED", f"超限应 FAILED，实际 {task.status}"

    events = repo.list_events(tid)
    finals = [e for e in events if e.kind == "task_final"]
    assert finals, "必须写 task_final"
    reason = finals[-1].payload.get("reason", "")
    assert "REWIND_EXHAUSTED" in reason, f"reason 应含 REWIND_EXHAUSTED，实际 {reason}"


def test_debug_feedback_injected_into_next_run_payload(iso_env, monkeypatch):
    """确认 rewind 之后 Generator 被重跑时，payload 里带上了 debug_feedback 字段。"""
    from harness.agents.generator import Generator

    _ = iso_env
    _patch_code_reviewer_fail_times(monkeypatch, times=1)

    captured: list[dict] = []
    original_gen_act = Generator._act

    def capturing_act(self, msg, ctx):
        captured.append(dict(msg.payload or {}))
        return original_gen_act(self, msg, ctx)

    monkeypatch.setattr(Generator, "_act", capturing_act)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("verify feedback injection")
    orch.run_to_end(tid)

    task = repo.get_task(tid)
    assert task is not None and task.status == "DONE"

    # Generator 应被调用 4 次（G3+G4 初次 + G3+G4 rewind 后）
    assert len(captured) == 4, f"Generator 应被调 4 次，实际 {len(captured)}"

    # 前两次不应有 debug_feedback；后两次应有
    assert "debug_feedback" not in captured[0]
    assert "debug_feedback" not in captured[1]
    assert "debug_feedback" in captured[2], "rewind 后的 G3_Gen 重跑应注入 debug_feedback"
    fb = captured[2]["debug_feedback"]
    assert fb.get("failed_gate") == "G5_Review"
    assert fb.get("failed_agent") == "CodeReviewer"
    assert fb.get("feedback_for_next_run")
    assert fb.get("attempts_so_far") == 1


def test_rewind_preserves_src_workspace(iso_env, monkeypatch):
    """Phase 3 改造：rewind 到 G3_Gen 时**不再**清空 src/，由 Generator 通过 op 做最小变更。

    本用例验证：rewind 后第二次 Generator 运行时，上一轮写入 src/ 的文件依然存在。
    （Generator 真实输出仍由 Stub 全量重写，但 stale 文件未被 Orchestrator 主动清理是关键。）
    """
    _ = iso_env
    counter = _patch_code_reviewer_fail_times(monkeypatch, times=1)

    from harness.agents.generator import Generator

    original_gen_act = Generator._act
    stale_path_seen: list[bool] = []

    def gen_act_with_stale(self, msg, ctx):
        # 第二次 Generator 跑前（rewind 后），断言 stale 文件仍在
        if counter[0] != 0:
            stale_path_seen.append((ctx.task_dir / "src" / "stale_legacy.py").exists())
        result = original_gen_act(self, msg, ctx)
        # 第一次（rewind 前）写一个旧文件；Phase 3 起 rewind 后它应当继续存在
        if counter[0] == 0:
            stale = ctx.task_dir / "src" / "stale_legacy.py"
            stale.write_text("# legacy file kept across rewind\n", encoding="utf-8")
        return result

    monkeypatch.setattr(Generator, "_act", gen_act_with_stale)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("rewind preserve test")
    orch.run_to_end(tid)

    task = repo.get_task(tid)
    assert task is not None and task.status == "DONE"

    # 关键断言：rewind 后 Generator 再次进入时，stale 文件仍然存在（未被 cleanup）
    assert stale_path_seen, "rewind 后 Generator 应被再次调用"
    assert all(seen is True for seen in stale_path_seen), (
        f"Phase 3 改造后 src/stale_legacy.py 应在 rewind 后保留，但已被清理：{stale_path_seen}"
    )

    # rewind_cleanup 事件应仍被写入审计（清理下游报告，但不清 src）
    events = repo.list_events(tid)
    cleanups = [e for e in events if e.kind == "rewind_cleanup"]
    assert len(cleanups) == 1, "应有 1 条 rewind_cleanup 事件"
    payload = cleanups[0].payload or {}
    assert payload.get("rewind_to") == "G3_Gen"
    # Phase 3：cleaned_dirs 不再含 src
    assert "src" not in (payload.get("cleaned_dirs") or [])


def test_task_final_includes_failure_summary(iso_env, monkeypatch):
    """C4 修复：任务失败时 task_final.payload 应包含面向用户的聚合摘要。"""
    _ = iso_env
    # 让 CodeReviewer 永远失败 → 必然 REWIND_EXHAUSTED
    _patch_code_reviewer_fail_times(monkeypatch, times=999)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("failure summary test")
    orch.run_to_end(tid)

    events = repo.list_events(tid)
    finals = [e for e in events if e.kind == "task_final"]
    assert finals, "必须写 task_final"
    payload = finals[-1].payload or {}

    # 基本字段（旧）
    assert payload.get("category") in ("EXHAUSTED", "FATAL", "TRANSIENT")
    assert "REWIND_EXHAUSTED" in payload.get("reason", "")

    # 新增聚合字段
    assert payload.get("failed_gate") == "G5_Review"
    assert payload.get("failed_agent") == "CodeReviewer"
    assert payload.get("agent_verdict") == "FAIL"
    # business_stage 应映射为中文
    assert payload.get("business_stage") == "代码评审"
    # user_message 是一句话总结
    user_msg = payload.get("user_message", "")
    assert "代码评审" in user_msg
    # agent_reason 应包含 reason_chain 内容
    assert "CodeReviewer" in (payload.get("agent_reason") or "")
    # debugger 字段（Stub Debugger 也会给 root_cause/feedback）
    assert payload.get("debugger_root_cause"), "应有 Debugger root_cause"
    assert payload.get("debugger_suggestion"), "应有 Debugger suggestion"


def test_build_failure_summary_unit():
    """C4 修复：_build_failure_summary 在无事件时返回空摘要而非崩溃。"""
    from harness.orchestrator.engine import _build_failure_summary
    from harness.orchestrator.recovery import FailureCategory

    # 不存在的 task_id：DB 内无事件
    summary = _build_failure_summary(
        "non-existent-task-id-xxx",
        "BUDGET_EXCEEDED:cost=$0.51 budget=$0.50",
        FailureCategory.TRANSIENT,
    )
    # 必须返回 dict 且所有字段为字符串
    assert isinstance(summary, dict)
    for key in (
        "failed_gate", "failed_agent", "business_stage",
        "agent_verdict", "agent_reason",
        "debugger_root_cause", "debugger_suggestion", "user_message",
    ):
        assert key in summary
        assert isinstance(summary[key], str)
    # user_message 必须有内容（即便没有 gate 也要能生成）
    assert summary["user_message"]


def test_rewind_cleans_stale_downstream_reports(iso_env, monkeypatch):
    """Bug③ 修复：rewind 时还要清掉上一轮的下游报告文件，防止审计断层。

    场景：CodeReviewer 第一次 PASS（生成 review_report.md），但下游 SecurityReviewer FAIL
    触发 rewind 到 G3_Gen。此时虽然 src/ 被清，但 review_report.md 是上一轮的"陈年判定"，
    必须删掉，否则会形成"src 已清/报告还在"的审计断层。

    同时验证 storage 层修复：write_artifact 在 hash 命中但磁盘文件已被
    rewind cleanup 删除时，必须重新落盘（防止"伪去重"导致下游 must_read 失败）。
    """
    from harness.agents.security_reviewer import SecurityReviewer

    _ = iso_env
    counter = [0]
    original_sec_act = SecurityReviewer._act

    def flaky_sec_act(self, msg, ctx):
        counter[0] += 1
        if counter[0] == 1:
            art = self.write(
                ctx,
                "review_report_security.md",
                "# Security FAIL synthetic\n",
            )
            return AgentResult(
                status="ok",
                verdict="FAIL",
                artifacts=[art],
                reason_chain=["SecurityReviewer(test): forced FAIL"],
                metrics={"findings": 1},
            )
        return original_sec_act(self, msg, ctx)

    monkeypatch.setattr(SecurityReviewer, "_act", flaky_sec_act)

    orch = Orchestrator()
    orch.bootstrap()
    tid = orch.submit("stale reports cleanup test")
    orch.run_to_end(tid)

    task = repo.get_task(tid)
    assert task is not None
    assert task.status == "DONE", f"应最终 DONE，实际 {task.status}（current_gate={task.current_gate}）"

    events = repo.list_events(tid)
    cleanups = [e for e in events if e.kind == "rewind_cleanup"]
    assert len(cleanups) == 1, "应有 1 条 rewind_cleanup 事件"
    payload = cleanups[0].payload or {}

    # 关键断言 1：cleaned_files 字段存在
    assert "cleaned_files" in payload, "rewind_cleanup 必须含 cleaned_files 字段"

    # 关键断言 2：上一轮的下游报告必须被列入清理清单
    files_cleaned = payload.get("cleaned_files") or []
    # 至少 review_report.md（上一轮 G5 通过）和 review_report_security.md（本轮 G6 失败）应被清
    assert any(
        "review_report" in f for f in files_cleaned
    ), f"应清理 review_report*.md，实际清理列表 {files_cleaned}"

    # 关键断言 3（Phase 3 改造）：cleaned_dirs 不再包含 src —— Generator 走增量改
    assert "src" not in (payload.get("cleaned_dirs") or [])
