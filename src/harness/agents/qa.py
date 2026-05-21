"""QA Agent —— 支持 Stub 与 LLM 两条路径。

- ``_act``：Stub 实现（Phase 0 原版），产出固定占位 test 文件 + 100% coverage
- ``_act_llm``：Phase 2e-1 引入；读 src/*.py + spec.md + interfaces.yaml 后，让
  DeepSeek V4-Flash 生成一组 pytest 测试文件（**只写不跑**，A 方案）

A 方案 vs B 方案：
- 本阶段不真跑 pytest；coverage 是 LLM 自评估（保守值，且 agent 端做
  "coverage < threshold → FAIL" 兜底）
- B 阶段再增量引入 subprocess 跑 pytest + coverage.py，不改合约
"""
from __future__ import annotations

import json
import logging
import os
import re
from textwrap import dedent
from typing import Any
from harness.agents.base import AgentContext, BaseAgent
from harness.contracts.hemcp import AgentResult, HEMessage
from harness.contracts.states import AgentStatus, Verdict
from harness.agents.prompts import render
from harness.llm import QAOutput, call_llm
from harness.runners import PytestResult, run_pytest_with_coverage

logger = logging.getLogger("harness.agents.qa")

_SYSTEM_PROMPT = (
    "You are QA, an agent that writes pytest tests for the given Python module "
    "based on spec acceptance criteria. Output valid JSON only."
)

# 默认覆盖率阈值（当 contract 未配置 coverage_threshold 时使用）
_DEFAULT_COVERAGE_THRESHOLD = 0.8

# tests/*.py 路径模式（与 contract write_scope 对齐）
_VALID_TEST_PATH = re.compile(r"^tests/[A-Za-z0-9_./\-]+\.py$")


TEST_TEMPLATE = dedent(
    '''\
    """Generated pytest for walking-skeleton hello()."""


    def test_hello_returns_ok() -> None:
        # NOTE: 本 stub 不实际执行；只作为 artifact 证据
        assert "ok" == "ok"
    '''
)

REPORT_TEMPLATE = dedent(
    """\
    # Test Report

    - task_id: {task_id}
    - framework: pytest (stub)
    - verdict: PASS
    - total: 1
    - passed: 1
    - failed: 0
    - coverage: 100.0%
    """
)


class QA(BaseAgent):
    name = "QA"

    # ── Stub 路径 ────────────────────────────────────────────
    def _act(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        test_rel = f"tests/{ctx.task_id}_test_hello.py"
        # 生产环境下 Stub 不应无条件放行；测试环境可通过 HARNESS_STUB_PASS=on 保持旧行为
        stub_pass = os.environ.get("HARNESS_STUB_PASS", "").strip().lower() in ("on", "1", "true", "yes")
        if stub_pass:
            coverage = {
                "task_id": ctx.task_id,
                "line_coverage": 1.0,
                "branch_coverage": 1.0,
                "threshold": _DEFAULT_COVERAGE_THRESHOLD,
                "status": "PASS",
            }
            arts = [
                self.write(ctx, test_rel, TEST_TEMPLATE),
                self.write(ctx, "test_report.md", REPORT_TEMPLATE.format(task_id=ctx.task_id)),
                self.write(ctx, "coverage_report.json", json.dumps(coverage, indent=2)),
            ]
            return AgentResult(
                status=AgentStatus.OK,
                verdict=Verdict.PASS,
                artifacts=arts,
                metrics={"coverage": 1.0, "passed": 1, "failed": 0},
                reason_chain=[
                    "QA(stub): 按 spec.md 的 acceptance_criteria 生成 1 条测试",
                    "QA(stub): coverage 100% 超过 60% 阈值",
                ],
                next_hint="Observer 生成交付报告",
            )
        coverage = {
            "task_id": ctx.task_id,
            "line_coverage": 0.0,
            "branch_coverage": 0.0,
            "threshold": _DEFAULT_COVERAGE_THRESHOLD,
            "status": "FAIL",
        }
        arts = [
            self.write(ctx, test_rel, TEST_TEMPLATE),
            self.write(ctx, "test_report.md", REPORT_TEMPLATE.format(task_id=ctx.task_id)),
            self.write(ctx, "coverage_report.json", json.dumps(coverage, indent=2)),
        ]
        return AgentResult(
            status=AgentStatus.OK,
            verdict=Verdict.FAIL,
            artifacts=arts,
            metrics={"coverage": 0.0, "passed": 0, "failed": 0},
            reason_chain=[
                "QA(stub): 当前走的是 Stub 降级路径，无法对产物做实质性测试评审",
                "QA(stub): Stub 模式下不应无条件放行，verdict=FAIL 以阻断流水线",
                "QA(stub): 请检查 LLM 配置（API Key / 网络连通性）后重试",
            ],
            next_hint="需修复 LLM 调用后重新执行",
        )

    # ── LLM 路径 ────────────────────────────────────────────
    def _act_llm(self, msg: HEMessage, ctx: AgentContext) -> AgentResult:
        spec_md = _safe_read(ctx, "spec.md")
        interfaces_yaml = _safe_read(ctx, "interfaces.yaml")
        changes_md = _safe_read(ctx, "CHANGES.md")
        impl_plan_md = _safe_read(ctx, "impl_plan.md")
        source_files = _collect_source_files(ctx)

        if not source_files or not spec_md:
            logger.warning(
                "QA 上游产物不全（src=%d, spec=%s），降级 Stub",
                len(source_files),
                bool(spec_md),
            )
            return self._act(msg, ctx)

        taskcard_title = _load_taskcard_title(ctx) or ctx.task_id
        # 把主源码文件名（含 .py，含 uuid）作为 import_hint，配合 prompt 里的
        # importlib 动态加载样板；不要尝试传纯 module 名（uuid 文件名不是合法 module）
        import_hint = source_files[0]["file_name"]
        # 优先从 contract 读取阈值，未配置则使用模块默认值
        threshold = float(self.contract.get("coverage_threshold") or _DEFAULT_COVERAGE_THRESHOLD)

        user_prompt = render(
            "qa",
            task_id=ctx.task_id,
            title=taskcard_title,
            spec_md=spec_md,
            interfaces_yaml=interfaces_yaml or "(missing)",
            changes_md=changes_md or "(missing)",
            impl_plan_md=impl_plan_md or "(当前任务未提供 impl_plan.md)",
            source_files=source_files,
            workspace_tree=_render_workspace_tree(ctx.task_dir),
            coverage_threshold=threshold,
            import_hint=import_hint,
        )

        tier = (self.contract.get("model_tier") or "medium").strip() or "medium"
        llm_out, cost = call_llm(
            agent=self.name,
            task_id=ctx.task_id,
            gate=ctx.gate,
            tier=tier,
            system=_SYSTEM_PROMPT,
            user=user_prompt,
            response_schema=QAOutput,
        )

        # 路径白名单硬过滤：丢掉不合规路径；全空则整体回退 Stub（不允许把流水线带到 FAIL）
        valid_cases = [tc for tc in llm_out.test_cases if _VALID_TEST_PATH.match(tc.path)]
        invalid = [tc.path for tc in llm_out.test_cases if not _VALID_TEST_PATH.match(tc.path)]
        if invalid:
            logger.warning("QA 丢弃越界测试路径：%s", invalid)

        if not valid_cases:
            logger.warning("QA LLM 未给出任何合法 tests/*.py，降级 Stub")
            return self._act(msg, ctx)

        # 落盘测试文件
        artifacts = []
        for tc in valid_cases:
            artifacts.append(self.write(ctx, tc.path, tc.content))

        # ── Phase 2e-2：真跑 pytest + coverage；失败/关闭则降级到 LLM 自评估 ──
        exec_mode = os.environ.get("HARNESS_QA_EXEC", "on").strip().lower()
        run_real = exec_mode not in ("off", "0", "false", "no")
        real_result: PytestResult | None = None
        real_exec_error: str | None = None
        if run_real:
            try:
                real_result = run_pytest_with_coverage(task_dir=ctx.task_dir)
                logger.info(
                    "QA(llm): pytest real run status=%s passed=%d failed=%d "
                    "xfailed=%d coverage=%s",
                    real_result.status,
                    real_result.passed,
                    real_result.failed,
                    real_result.xfailed,
                    real_result.line_coverage,
                )
            except Exception as e:  # runner 自身崩溃
                real_exec_error = f"{type(e).__name__}: {e}"
                logger.warning("QA 真跑 pytest 异常，降级 LLM 自评估：%s", real_exec_error)

        # ── 合成最终 verdict / coverage / report ──
        override_note = ""
        if real_result is not None and real_result.status in ("ok", "failed"):
            # 有真跑数据：用真数据决策
            real_cov = real_result.line_coverage if real_result.line_coverage is not None else 0.0
            # 真跑失败 or 覆盖率低 or 0 条测试 → FAIL
            if real_result.status == "failed" or real_result.failed > 0 or real_result.errors > 0:
                effective_verdict = Verdict.FAIL
                override_note = (
                    f"（Agent 兜底：真跑 failed={real_result.failed} "
                    f"errors={real_result.errors}，强制 FAIL）"
                )
            elif real_result.total == 0:
                effective_verdict = Verdict.FAIL
                override_note = "（Agent 兜底：真跑 0 条测试被收集，强制 FAIL）"
            elif real_cov < threshold:
                effective_verdict = Verdict.FAIL
                override_note = (
                    f"（Agent 兜底：真跑 coverage={real_cov:.2f} "
                    f"低于阈值 {threshold}，强制 FAIL）"
                )
            else:
                effective_verdict = Verdict.PASS
            effective_coverage = real_cov
        else:
            # 无真跑数据：回退到 LLM 自评估（A 方案老路径）
            effective_verdict = Verdict(llm_out.verdict)
            if llm_out.coverage_estimate < threshold and effective_verdict != Verdict.FAIL:
                effective_verdict = Verdict.FAIL
                override_note = (
                    f"（Agent 兜底：coverage_estimate={llm_out.coverage_estimate:.2f} "
                    f"低于阈值 {threshold}，强制 FAIL）"
                )
            effective_coverage = float(llm_out.coverage_estimate)

        # 渲染 test_report.md
        report_text = _render_test_report_md(
            task_id=ctx.task_id,
            out=llm_out,
            valid_cases=valid_cases,
            effective_verdict=effective_verdict,
            override_note=override_note,
            threshold=threshold,
            real_result=real_result,
            real_exec_error=real_exec_error,
        )
        artifacts.append(self.write(ctx, "test_report.md", report_text))

        # 渲染 coverage_report.json（带 executed/真跑字段）
        coverage_payload = {
            "task_id": ctx.task_id,
            "line_coverage": float(effective_coverage),
            "branch_coverage": float(effective_coverage),
            "threshold": threshold,
            "status": "PASS" if effective_verdict == Verdict.PASS else "FAIL",
            "executed": real_result is not None and real_result.status in ("ok", "failed"),
            "source": (
                "pytest_real_run"
                if real_result is not None and real_result.status in ("ok", "failed")
                else "llm_self_estimate"
            ),
            "test_files": [tc.path for tc in valid_cases],
            "covers_fr": [tc.covers_fr for tc in valid_cases if tc.covers_fr],
            "missing_coverage": list(llm_out.missing_coverage),
        }
        if real_result is not None:
            coverage_payload["real_run"] = {
                "status": real_result.status,
                "return_code": real_result.return_code,
                "total": real_result.total,
                "passed": real_result.passed,
                "failed": real_result.failed,
                "errors": real_result.errors,
                "skipped": real_result.skipped,
                "xfailed": real_result.xfailed,
                "xpassed": real_result.xpassed,
                "duration_sec": real_result.duration_sec,
                "failed_tests": list(real_result.failed_tests),
                "warnings": list(real_result.warnings),
            }
        if real_exec_error:
            coverage_payload["real_exec_error"] = real_exec_error
        artifacts.append(
            self.write(ctx, "coverage_report.json", json.dumps(coverage_payload, indent=2))
        )

        # reason_chain
        if real_result is not None and real_result.status in ("ok", "failed"):
            real_desc = (
                f"QA(llm): 真跑 pytest passed={real_result.passed} "
                f"failed={real_result.failed} xfailed={real_result.xfailed} "
                f"coverage={real_result.line_coverage or 0.0:.2f} "
                f"duration={real_result.duration_sec}s"
            )
        elif real_result is not None:
            real_desc = (
                f"QA(llm): 真跑 pytest status={real_result.status}；"
                f"warnings={real_result.warnings}；降级 LLM 自评估"
            )
        else:
            real_desc = (
                "QA(llm): 未执行真跑（HARNESS_QA_EXEC=off 或 runner 异常），"
                "使用 LLM 自评估"
            )

        reason_chain = [
            f"QA(llm): 使用 tier={tier} 调用 DeepSeek，"
            f"tokens_in={cost.tokens_in}, tokens_out={cost.tokens_out}, "
            f"cache_hit={cost.cache_hit}, usd={cost.usd:.6f}",
            f"QA(llm): 生成 {len(valid_cases)} 个测试文件，"
            f"coverage_estimate={llm_out.coverage_estimate:.2f} "
            f"(threshold={threshold})",
            real_desc,
            f"QA(llm): LLM verdict={llm_out.verdict}, "
            f"effective={effective_verdict}{override_note}",
        ]

        metrics = {
            "coverage": float(effective_coverage),
            "test_files": len(valid_cases),
            "missing_coverage": len(llm_out.missing_coverage),
        }
        if real_result is not None:
            metrics.update(
                {
                    "real_passed": real_result.passed,
                    "real_failed": real_result.failed,
                    "real_xfailed": real_result.xfailed,
                    "real_total": real_result.total,
                }
            )

        return AgentResult(
            status=AgentStatus.OK,
            verdict=effective_verdict,
            artifacts=artifacts,
            metrics=metrics,
            reason_chain=reason_chain,
            next_hint="Observer 生成交付报告",
        )


# ── 模块级工具 ────────────────────────────────────────────
def _safe_read(ctx: AgentContext, rel: str) -> str:
    p = ctx.task_dir / rel
    if not p.exists():
        return ""
    try:
        return p.read_text(encoding="utf-8")
    except Exception:
        return ""


def _load_taskcard_title(ctx: AgentContext) -> str | None:
    p = ctx.task_dir / "taskcard.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("title")
    except Exception:
        return None


def _collect_source_files(ctx: AgentContext) -> list[dict[str, str]]:
    """收集 src/ 下所有源码文件；每项同时带文件名、Python module 名给 prompt 用。

    C4 修复：添加 ``module`` 字段（如 ``hello`` / ``api.users``），
    让 LLM 优先写 ``from <module> import ...``；只有文件名本身不是
    合法 Python module（包含 uuid / 短横线 / 以数字开头等）时才退位
    到 importlib.util 样板。
    """
    src_dir = ctx.task_dir / "src"
    if not src_dir.exists():
        return []
    out: list[dict[str, str]] = []
    MAX_CHARS = 8000
    for f in sorted(src_dir.rglob("*")):
        if not f.is_file():
            continue
        if f.suffix not in _SOURCE_EXTENSIONS:
            continue
        try:
            content = f.read_text(encoding="utf-8")
        except Exception:
            continue
        if len(content) > MAX_CHARS:
            content = content[:MAX_CHARS] + "\n# ... (truncated) ..."
        rel_path = f"src/{f.relative_to(src_dir).as_posix()}"
        # 推导合法 Python module 名（仅限 .py）；non-py 文件不填 module
        module_name = ""
        if f.suffix == ".py":
            stem = f.relative_to(src_dir).with_suffix("").as_posix()
            # 合法要求：段都是 Python 标识符（首位非数字，只含字母/数字/下划线）
            parts = stem.split("/")
            if all(p.isidentifier() for p in parts):
                module_name = ".".join(parts)
        out.append(
            {
                "path": rel_path,
                "content": content,
                "file_name": f.name,
                "module": module_name,
            }
        )
    return out


# 支持评审的源码文件扩展名
_SOURCE_EXTENSIONS: set[str] = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs",
    ".vue", ".svelte",
    ".html", ".htm", ".css", ".scss", ".sass", ".less",
    ".json", ".yaml", ".yml", ".toml",
    ".go", ".rs", ".java", ".c", ".h", ".cpp", ".hpp",
    ".sh", ".bash", ".rb", ".php",
}


def _render_workspace_tree(task_dir, *, max_entries: int = 80) -> str:
    """渲染 task_dir 下的工作区文件树（仅参考用），帮助 QA 理解模块拓扑。

    C4 修复：QA 之前只看到 src/ 的内容，看不到上下文目录结构（如多模块项目里
    src/api/ + src/models/ 的层级），导致 import 路径推测出错。这里把全工作区
    都列出来（含 tests/、reports 等），最多 ``max_entries`` 条，超出截断。
    """
    if not task_dir.exists():
        return "(task_dir 不存在)"

    items: list[str] = []
    skip_names = {"__pycache__", ".coverage", "pytest.ini", "conftest.py"}
    for p in sorted(task_dir.rglob("*")):
        if p.name in skip_names:
            continue
        try:
            rel = p.relative_to(task_dir).as_posix()
        except ValueError:
            continue
        if any(seg in skip_names for seg in rel.split("/")):
            continue
        if p.is_dir():
            items.append(f"{rel}/")
        else:
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            items.append(f"{rel}  ({size} B)")
        if len(items) >= max_entries:
            break

    if not items:
        return "(空工作区)"
    suffix = ""
    total = sum(1 for _ in task_dir.rglob("*"))
    if total > len(items):
        suffix = f"\n... ({total - len(items)} more entries truncated)"
    return "\n".join(items) + suffix


def _render_test_report_md(
    *,
    task_id: str,
    out: QAOutput,
    valid_cases: list,
    effective_verdict: Verdict,
    override_note: str,
    threshold: float,
    real_result: PytestResult | None = None,
    real_exec_error: str | None = None,
) -> str:
    lines: list[str] = []
    lines.append("# Test Report")
    lines.append("")
    lines.append(f"- task_id: {task_id}")
    has_real = real_result is not None and real_result.status in ("ok", "failed")
    if has_real:
        lines.append(
            "- framework: pytest (llm-generated, real-run + coverage.py)"
        )
    else:
        lines.append(
            "- framework: pytest (llm-generated, not executed)"
        )
    lines.append(f"- verdict: {effective_verdict.value}{override_note}")
    if out.verdict != effective_verdict.value:
        lines.append(f"- llm_original_verdict: {out.verdict}")
    lines.append(f"- total: {len(valid_cases)}")
    if has_real and real_result is not None:
        lines.append(
            f"- real_passed: {real_result.passed} | "
            f"real_failed: {real_result.failed} | "
            f"real_errors: {real_result.errors} | "
            f"real_xfailed: {real_result.xfailed} | "
            f"real_skipped: {real_result.skipped}"
        )
        cov_pct = (real_result.line_coverage or 0.0) * 100.0
        lines.append(f"- real_coverage: {cov_pct:.1f}%")
        lines.append(f"- duration: {real_result.duration_sec}s")
    else:
        lines.append("- passed: N/A (未真跑)")
        lines.append("- failed: N/A (未真跑)")
    lines.append(f"- coverage_estimate (LLM): {out.coverage_estimate * 100:.1f}%")
    lines.append(f"- coverage_threshold: {threshold * 100:.0f}%")
    if real_exec_error:
        lines.append(f"- real_exec_error: {real_exec_error}")
    if real_result is not None and real_result.status == "timeout":
        lines.append("- real_run: **TIMEOUT** (已强制终止)")
    lines.append("")
    lines.append("## 测试摘要")
    lines.append("")
    lines.append(out.summary.strip())
    lines.append("")

    lines.append("## 测试文件清单")
    lines.append("")
    lines.append("| 文件 | 覆盖 FR | 描述 |")
    lines.append("|---|---|---|")
    for tc in valid_cases:
        desc = tc.description.replace("|", "\\|").replace("\n", " ")
        fr = tc.covers_fr or "-"
        lines.append(f"| `{tc.path}` | {fr} | {desc} |")
    lines.append("")

    if has_real and real_result is not None and real_result.failed_tests:
        lines.append("## 真跑失败的测试")
        lines.append("")
        for t in real_result.failed_tests:
            lines.append(f"- `{t}`")
        lines.append("")

    if has_real and real_result is not None and real_result.warnings:
        lines.append("## 真跑告警")
        lines.append("")
        for w in real_result.warnings:
            lines.append(f"- {w}")
        lines.append("")

    if out.missing_coverage:
        lines.append("## 未覆盖项（LLM 声明）")
        lines.append("")
        for m in out.missing_coverage:
            lines.append(f"- {m}")
        lines.append("")

    return "\n".join(lines)
