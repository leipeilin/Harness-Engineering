"""契约 lint 器（三步）：齐备性 → JSON Schema → 交叉引用。

CLI: ``python -m harness.contracts.lint``

退出码：
  0 通过
  1 校验失败（已打印 LintReport）
  2 参数或环境错误（schema 丢失等）

错误码（对齐需求 1.7）：
  MISSING_WORKFLOW / MISSING_CONTRACT:<agent> / SCHEMA_INVALID / CROSS_REF_BROKEN
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from harness.contracts.loader import (
    DEFAULT_REPO_ROOT,
    ContractAssetMissing,
    LoadedContracts,
    check_presence,
    load_all,
)

WORKFLOW_SCHEMA_REL = Path("schemas/workflow.schema.json")
CONTRACT_SCHEMA_REL = Path("schemas/contract.schema.json")


@dataclass
class LintIssue:
    code: str
    message: str
    location: str = ""

    def format(self) -> str:
        loc = f" @ {self.location}" if self.location else ""
        return f"  ✗ [{self.code}]{loc} {self.message}"


@dataclass
class LintReport:
    issues: list[LintIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues

    def render(self) -> str:
        if self.ok:
            return "== lint-contracts: ✅ PASS"
        lines = [f"== lint-contracts: ❌ FAIL ({len(self.issues)} 条)"]
        for issue in self.issues:
            lines.append(issue.format())
        return "\n".join(lines)


def _load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _validate_schema(
    data: Any,
    schema: Any,
    subject: str,
    report: LintReport,
) -> None:
    validator = Draft202012Validator(schema)
    for err in sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path)):
        path = ".".join(str(p) for p in err.absolute_path) or "(root)"
        report.issues.append(
            LintIssue(
                code="SCHEMA_INVALID",
                message=f"{subject}: {err.message}",
                location=path,
            )
        )


def _validate_cross_refs(loaded: LoadedContracts, report: LintReport) -> None:
    stages = loaded.workflow.get("stages") or []
    stage_ids = {
        s["id"] for s in stages if isinstance(s, dict) and isinstance(s.get("id"), str)
    }
    for agent_name, contract in loaded.contracts.items():
        bound = contract.get("bound_stages") or []
        for idx, stage_id in enumerate(bound):
            if stage_id not in stage_ids:
                report.issues.append(
                    LintIssue(
                        code="CROSS_REF_BROKEN",
                        message=(
                            f"contracts.{agent_name}.bound_stages[{idx}]='{stage_id}' "
                            "不在 workflow.stages"
                        ),
                        location=f"config/contracts/{agent_name}.yaml",
                    )
                )
    # forward_edges 的端点必须是合法 stage id
    edges = loaded.workflow.get("forward_edges") or []
    for idx, edge in enumerate(edges):
        if not isinstance(edge, dict):
            continue
        for field_name in ("from", "to"):
            value = edge.get(field_name)
            if isinstance(value, str) and value not in stage_ids:
                report.issues.append(
                    LintIssue(
                        code="CROSS_REF_BROKEN",
                        message=(
                            f"workflow.forward_edges[{idx}].{field_name}='{value}' "
                            "不在 workflow.stages"
                        ),
                        location="config/workflow.yaml",
                    )
                )
    # rewind_edges 的端点同样校验 stage id；并额外要求 from != to
    rewinds = loaded.workflow.get("rewind_edges") or []
    for idx, edge in enumerate(rewinds):
        if not isinstance(edge, dict):
            continue
        from_v = edge.get("from")
        to_v = edge.get("to")
        for field_name, value in (("from", from_v), ("to", to_v)):
            if isinstance(value, str) and value not in stage_ids:
                report.issues.append(
                    LintIssue(
                        code="CROSS_REF_BROKEN",
                        message=(
                            f"workflow.rewind_edges[{idx}].{field_name}='{value}' "
                            "不在 workflow.stages"
                        ),
                        location="config/workflow.yaml",
                    )
                )
        if isinstance(from_v, str) and isinstance(to_v, str) and from_v == to_v:
            report.issues.append(
                LintIssue(
                    code="CROSS_REF_BROKEN",
                    message=(
                        f"workflow.rewind_edges[{idx}] from==to='{from_v}'，"
                        "回退必须跨 Gate"
                    ),
                    location="config/workflow.yaml",
                )
            )


def run_lint(repo_root: Path | None = None) -> LintReport:
    """执行三步 lint，返回 LintReport。"""
    report = LintReport()
    root = repo_root or DEFAULT_REPO_ROOT

    # ── step 1: 齐备性 ───────────────────────────────────────
    missing = check_presence(root)
    if missing:
        for code in missing:
            head, _, detail = code.partition(":")
            report.issues.append(
                LintIssue(
                    code=head,
                    message=f"缺少文件：{detail}" if detail else "缺少 config/workflow.yaml",
                    location=detail or "config/workflow.yaml",
                )
            )
        return report

    # ── step 2: JSON Schema ─────────────────────────────────
    workflow_schema_path = root / WORKFLOW_SCHEMA_REL
    contract_schema_path = root / CONTRACT_SCHEMA_REL
    if not workflow_schema_path.exists():
        report.issues.append(
            LintIssue(
                code="SCHEMA_INVALID",
                message=f"workflow.schema.json 不存在: {workflow_schema_path}",
            )
        )
        return report
    if not contract_schema_path.exists():
        report.issues.append(
            LintIssue(
                code="SCHEMA_INVALID",
                message=f"contract.schema.json 不存在: {contract_schema_path}",
            )
        )
        return report

    workflow_schema = _load_json(workflow_schema_path)
    contract_schema = _load_json(contract_schema_path)

    loaded = load_all(root)
    _validate_schema(loaded.workflow, workflow_schema, "workflow.yaml", report)
    for agent_name, contract in loaded.contracts.items():
        _validate_schema(
            contract,
            contract_schema,
            f"contracts/{agent_name}.yaml",
            report,
        )

    # 若 schema 有错，交叉引用依然继续检查，但不阻止返回（用户可一次性看到所有问题）
    _validate_cross_refs(loaded, report)
    return report


def _exit_code_for(report: LintReport) -> int:
    if report.ok:
        return 0
    # 缺文件按需求 1.1/1.2 是退出码 2；其它（schema / cross_ref）是 1
    severe = {"MISSING_WORKFLOW", "MISSING_CONTRACT"}
    if any(issue.code in severe for issue in report.issues):
        return 2
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Harness 契约 lint —— 三步校验器")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="仓库根目录（默认由包路径推断）",
    )
    parser.add_argument(
        "--quiet", "-q", action="store_true", help="仅在失败时输出"
    )
    args = parser.parse_args(argv)

    try:
        report = run_lint(args.repo_root)
    except ContractAssetMissing as exc:  # pragma: no cover —— 由 run_lint 内部转为 issues
        print(f"[lint-contracts] {exc}", file=sys.stderr)
        return 2

    if not report.ok:
        print(report.render(), file=sys.stderr)
    elif not args.quiet:
        print(report.render())
    return _exit_code_for(report)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
