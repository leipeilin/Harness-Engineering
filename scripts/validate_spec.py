#!/usr/bin/env python3
"""
validate_spec.py — SPEC 准入守门员（G1_Plan 出口阻断器）

用途
----
对 Architect 产出的 `spec.md` 执行三层校验：
  1) 结构校验：从 Markdown 中抽取所有 `contract:` 顶级键的 YAML 块，
     用 schemas/spec-contract.schema.json（Draft 2020-12, oneOf 三种形态）校验。
  2) 交叉校验：`contract.errors[]` 中引用的每个错误码必须登记在
     config/error_codes.yaml。
  3) 附加规则（轻量、可扩展）：
     - algorithmContract 必须带 `golden_samples`（已在 Schema 中要求，
       这里再做可读性更好的错误汇总）；
     - transitionContract 的 errors 必须包含 E_INVALID_TRANSITION。

退出码
------
  0  — 全部通过
  1  — 存在违规（CI / G1_Plan 出口应据此阻断）
  2  — 参数或环境错误（找不到 schema / ssot / spec）

典型用法
--------
  # G1_Plan 出口（CI）：
  python scripts/validate_spec.py artifacts/<task_id>/spec.md

  # 校验样例文档本身（配 Makefile `make check-spec`）：
  python scripts/validate_spec.py docs/samples/spec-sample-taskflow.md

依赖
----
  PyYAML, jsonschema >= 4.18（支持 Draft 2020-12）
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.stderr.write("[validate_spec] 缺少 PyYAML，请先 `pip install -r scripts/requirements.txt`\n")
    sys.exit(2)

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    sys.stderr.write("[validate_spec] 缺少 jsonschema>=4.18，请先 `pip install -r scripts/requirements.txt`\n")
    sys.exit(2)


# ─────────────────────────────────────────────────────────────
# 常量：仓库内相对路径（相对于仓库根）
# ─────────────────────────────────────────────────────────────
REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "schemas" / "spec-contract.schema.json"
SSOT_PATH = REPO_ROOT / "config" / "error_codes.yaml"

# 匹配以 ```yaml 开头的 fenced code block，非贪婪，跨行
# 容忍 ``` 或 ``` yaml、```YAML 等变体
CODE_FENCE_RE = re.compile(
    r"```(?P<lang>[A-Za-z0-9_+-]*)\s*\n(?P<body>.*?)```",
    re.DOTALL,
)


# ─────────────────────────────────────────────────────────────
# 数据结构
# ─────────────────────────────────────────────────────────────
@dataclass
class Violation:
    """单条违规记录。"""
    fr_id: str                  # FR 编号，未能解析时为 "<unknown>"
    kind: str                   # schema / errors_not_registered / rule_*
    message: str
    location: str = ""          # 源文件锚点信息，如 "block#3"

    def format(self) -> str:
        loc = f" @ {self.location}" if self.location else ""
        return f"  ✗ [{self.kind}] FR={self.fr_id}{loc}\n     {self.message}"


@dataclass
class ValidationReport:
    spec_path: Path
    block_count: int = 0
    violations: list[Violation] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.violations

    def render(self) -> str:
        lines = []
        header = f"== validate_spec: {self.spec_path}"
        lines.append(header)
        lines.append(f"   contract 块数: {self.block_count}")
        if self.ok:
            lines.append("   结果: ✅ PASS")
            return "\n".join(lines)
        lines.append(f"   结果: ❌ FAIL ({len(self.violations)} 条违规)")
        # 按 fr_id 分组，便于阅读
        grouped: dict[str, list[Violation]] = {}
        for v in self.violations:
            grouped.setdefault(v.fr_id, []).append(v)
        for fr_id, items in grouped.items():
            lines.append(f"  — FR={fr_id}")
            for v in items:
                lines.append(v.format())
        return "\n".join(lines)


# ─────────────────────────────────────────────────────────────
# 加载资源
# ─────────────────────────────────────────────────────────────
def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_yaml(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_registered_error_codes(ssot_path: Path) -> set[str]:
    data = load_yaml(ssot_path) or {}
    codes = data.get("codes") or []
    registered: set[str] = set()
    for entry in codes:
        if isinstance(entry, dict) and isinstance(entry.get("code"), str):
            registered.add(entry["code"])
    if not registered:
        raise RuntimeError(f"SSOT 文件未解析到任何错误码: {ssot_path}")
    return registered


# ─────────────────────────────────────────────────────────────
# YAML 块抽取
# ─────────────────────────────────────────────────────────────
def extract_contract_blocks(md_text: str) -> list[tuple[dict, int]]:
    """
    从 Markdown 正文里抽取所有包含 `contract:` 顶级键的 YAML 代码块。

    返回列表元素：(contract_dict, block_index)；block_index 从 1 开始。
    仅要求代码围栏语言标记为 yaml/yml（大小写不敏感），其他 fence 忽略。
    """
    blocks: list[tuple[dict, int]] = []
    for idx, m in enumerate(CODE_FENCE_RE.finditer(md_text), start=1):
        lang = (m.group("lang") or "").strip().lower()
        if lang not in ("yaml", "yml"):
            continue
        body = m.group("body")
        try:
            data = yaml.safe_load(body)
        except yaml.YAMLError:
            # 解析失败的 yaml 块不一定是 contract，静默跳过
            continue
        if not isinstance(data, dict):
            continue
        contract = data.get("contract")
        if isinstance(contract, dict):
            blocks.append((contract, idx))
    return blocks


# ─────────────────────────────────────────────────────────────
# 校验逻辑
# ─────────────────────────────────────────────────────────────
def _classify_contract(contract: dict) -> str:
    """根据关键字段粗分类，仅用于错误消息的可读性。"""
    if "algorithm" in contract:
        return "algorithmContract"
    if "transitions" in contract:
        return "transitionContract"
    if "input" in contract or "output" in contract:
        return "endpointContract"
    # 状态机 FR 若只写了 errors/idempotency_key，也按 transition 处理
    if "idempotency_key" in contract and "endpoint" in contract and "errors" in contract:
        return "transitionContract"
    return "unknown"


def validate_contract_block(
    contract: dict,
    block_index: int,
    validator: Draft202012Validator,
    registered_codes: set[str],
) -> list[Violation]:
    fr_id = str(contract.get("fr_id") or "<unknown>")
    location = f"block#{block_index}"
    kind_guess = _classify_contract(contract)

    violations: list[Violation] = []

    # 1) JSON Schema 结构校验（可读性优化：展开 oneOf 的 context，避免只看到 “is not valid under any of”）
    schema_errors = sorted(validator.iter_errors(contract), key=lambda e: list(e.absolute_path))
    for err in schema_errors:
        path = ".".join(str(p) for p in err.absolute_path) or "(root)"
        if err.validator == "oneOf" and err.context:
            # 按子 schema 分组，取每个分支里 schema_path 最浅的一条错误
            by_branch: dict[int, Any] = {}
            for sub in err.context:
                if not sub.schema_path:
                    continue
                branch = sub.schema_path[0]
                if not isinstance(branch, int):
                    continue
                prev = by_branch.get(branch)
                if prev is None or len(sub.schema_path) < len(prev.schema_path):
                    by_branch[branch] = sub
            branch_labels = ["endpointContract", "algorithmContract", "transitionContract"]
            detail_lines = []
            for idx in sorted(by_branch):
                label = branch_labels[idx] if idx < len(branch_labels) else f"branch#{idx}"
                sub = by_branch[idx]
                sub_path = ".".join(str(p) for p in sub.absolute_path) or "(root)"
                detail_lines.append(f"{label} @ {sub_path}: {sub.message}")
            message = (
                f"[{kind_guess}] {path}: 不匹配任何契约形态，各分支原因如下：\n     "
                + "\n     ".join(detail_lines)
            )
        else:
            message = f"[{kind_guess}] {path}: {err.message}"
        violations.append(
            Violation(
                fr_id=fr_id,
                kind="schema",
                message=message,
                location=location,
            )
        )

    # 2) errors[] 登记校验（即使 Schema 通过也要跨文件对齐）
    errs = contract.get("errors")
    if isinstance(errs, list):
        unknown = [e for e in errs if isinstance(e, str) and e not in registered_codes]
        if unknown:
            violations.append(
                Violation(
                    fr_id=fr_id,
                    kind="errors_not_registered",
                    message=(
                        f"以下错误码未登记于 config/error_codes.yaml: {', '.join(unknown)}；"
                        f"请先在 SSOT 登记后再引用。"
                    ),
                    location=location,
                )
            )

    # 3) 业务附加规则（与 Schema 互补，给出更友好的信息）
    if kind_guess == "transitionContract" and isinstance(errs, list):
        if "E_INVALID_TRANSITION" not in errs:
            violations.append(
                Violation(
                    fr_id=fr_id,
                    kind="rule_transition_missing_invalid",
                    message="transitionContract 必须在 errors 中声明 E_INVALID_TRANSITION（越弧默认错误）。",
                    location=location,
                )
            )

    if kind_guess == "algorithmContract":
        if not contract.get("golden_samples"):
            # 若 Schema 已经 required，这里不会触发；保留为兜底
            violations.append(
                Violation(
                    fr_id=fr_id,
                    kind="rule_algorithm_missing_golden",
                    message="algorithmContract 必须提供 golden_samples 以支撑 QA 单测。",
                    location=location,
                )
            )

    return violations


def validate_spec_file(spec_path: Path) -> ValidationReport:
    if not spec_path.exists():
        raise FileNotFoundError(f"SPEC 文件不存在: {spec_path}")
    if not SCHEMA_PATH.exists():
        raise FileNotFoundError(f"Schema 不存在: {SCHEMA_PATH}")
    if not SSOT_PATH.exists():
        raise FileNotFoundError(f"错误码 SSOT 不存在: {SSOT_PATH}")

    schema = load_json(SCHEMA_PATH)
    validator = Draft202012Validator(schema)
    registered = load_registered_error_codes(SSOT_PATH)

    md_text = spec_path.read_text(encoding="utf-8")
    blocks = extract_contract_blocks(md_text)

    report = ValidationReport(spec_path=spec_path, block_count=len(blocks))

    if not blocks:
        report.violations.append(
            Violation(
                fr_id="<none>",
                kind="no_contract_block",
                message="未在文档中发现任何 `contract:` YAML 块；SPEC §4 至少应有一个 FR 契约。",
            )
        )
        return report

    for contract, idx in blocks:
        report.violations.extend(
            validate_contract_block(contract, idx, validator, registered)
        )
    return report


# ─────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="校验 SPEC 文档中的 contract: 块 —— 结构 + 错误码登记。",
    )
    parser.add_argument(
        "spec_paths",
        nargs="+",
        help="一个或多个 spec.md 路径（通常为 artifacts/<task_id>/spec.md）",
    )
    parser.add_argument(
        "--quiet", "-q", action="store_true",
        help="仅在失败时输出（适合 CI 管道）",
    )
    args = parser.parse_args(argv)

    overall_ok = True
    for sp in args.spec_paths:
        path = Path(sp).resolve()
        try:
            report = validate_spec_file(path)
        except FileNotFoundError as e:
            print(f"[validate_spec] {e}", file=sys.stderr)
            return 2
        except Exception as e:  # pragma: no cover
            print(f"[validate_spec] 内部错误: {e}", file=sys.stderr)
            return 2

        if not report.ok:
            overall_ok = False
            print(report.render())
        elif not args.quiet:
            print(report.render())

    return 0 if overall_ok else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
