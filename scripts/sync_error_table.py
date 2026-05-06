#!/usr/bin/env python3
"""
sync_error_table.py — 错误码文档同步器（SSOT → 只读投影）

用途
----
从 config/error_codes.yaml（SSOT）渲染 Markdown 表格，写入样例文档
docs/samples/spec-sample-taskflow.md 的 §6.3 `AUTOGEN` 锚点区域。

CI 建议用法
-----------
  # 本地：
  python scripts/sync_error_table.py

  # CI：运行 check 模式，生成后若 git 有 diff 则失败（阻断 PR）
  python scripts/sync_error_table.py --check
  git diff --exit-code docs/samples/spec-sample-taskflow.md

锚点约定
--------
文档中必须包含如下一对注释锚点，脚本将**只**替换两锚点之间的内容：

  <!-- BEGIN: ERROR_TABLE_AUTOGEN (source: config/error_codes.yaml) -->
  ...自动生成的表格...
  <!-- END: ERROR_TABLE_AUTOGEN -->

若锚点缺失，脚本退出码 2 并提示如何补齐。

退出码
------
  0 — 成功（文件无变化或已写入）
  1 — `--check` 模式下检测到漂移（文档与 SSOT 不一致）
  2 — 锚点缺失 / 文件不存在 / SSOT 解析失败
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.stderr.write("[sync_error_table] 缺少 PyYAML，请先 `pip install -r scripts/requirements.txt`\n")
    sys.exit(2)


REPO_ROOT = Path(__file__).resolve().parent.parent
SSOT_PATH = REPO_ROOT / "config" / "error_codes.yaml"
DOC_PATH = REPO_ROOT / "docs" / "samples" / "spec-sample-taskflow.md"

BEGIN_MARKER = "<!-- BEGIN: ERROR_TABLE_AUTOGEN (source: config/error_codes.yaml) -->"
END_MARKER = "<!-- END: ERROR_TABLE_AUTOGEN -->"


# ─────────────────────────────────────────────────────────────
# 表格渲染
# ─────────────────────────────────────────────────────────────
# 友好展示：将 retry 策略 id 映射为中文（与 SSOT 的 retry_policies 同步）
_RETRY_FALLBACK = {
    "none": "不重试",
    "exponential_backoff_async": "异步指数退避",
    "retry_after_header": "按 Retry-After 重试",
    "reread_then_retry_once": "重新读 + 重试 1 次",
}


def _triggers_to_str(triggers: Any) -> str:
    if not triggers:
        return "—"
    if isinstance(triggers, list):
        return " / ".join(str(x) for x in triggers)
    return str(triggers)


def render_table(ssot: dict) -> str:
    policies: dict[str, str] = dict(_RETRY_FALLBACK)
    # 用 SSOT 自己的 retry_policies 覆盖默认中文
    for k, v in (ssot.get("retry_policies") or {}).items():
        if isinstance(k, str) and isinstance(v, str):
            policies[k] = v

    codes = ssot.get("codes") or []
    version = ssot.get("version", "?")
    updated_at = ssot.get("updated_at", "?")

    lines: list[str] = []
    lines.append(
        f"<!-- 本区域由 scripts/sync_error_table.py 自动生成，"
        f"源文件: config/error_codes.yaml (version={version}, updated_at={updated_at})；"
        f"请勿手工编辑，修改请改 SSOT。 -->"
    )
    lines.append("")
    lines.append("| code | HTTP | 分类 | 含义（中文） | 触发 | 重试策略 |")
    lines.append("|---|---|---|---|---|---|")
    for entry in codes:
        if not isinstance(entry, dict):
            continue
        code = entry.get("code", "")
        http = entry.get("http", "")
        category = entry.get("category", "")
        msg_zh = entry.get("message_zh", "")
        triggers = _triggers_to_str(entry.get("triggers"))
        retry_key = entry.get("retry", "none")
        retry_disp = policies.get(retry_key, retry_key)
        # 转义表格中的竖线
        msg_zh_safe = str(msg_zh).replace("|", "\\|")
        triggers_safe = triggers.replace("|", "\\|")
        lines.append(
            f"| `{code}` | {http} | {category} | {msg_zh_safe} | {triggers_safe} | {retry_disp} |"
        )
    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────
# 锚点替换
# ─────────────────────────────────────────────────────────────
def replace_between_markers(doc_text: str, new_block: str) -> str:
    start = doc_text.find(BEGIN_MARKER)
    end = doc_text.find(END_MARKER)
    if start == -1 or end == -1 or end <= start:
        raise ValueError(
            "在目标文档中未找到完整的 AUTOGEN 锚点；请在 §6.3 加入如下一对锚点（之间留空）：\n"
            f"{BEGIN_MARKER}\n\n{END_MARKER}"
        )
    # 保留起止标记，只替换中间
    prefix = doc_text[: start + len(BEGIN_MARKER)]
    suffix = doc_text[end:]
    return f"{prefix}\n{new_block}\n\n{suffix}"


# ─────────────────────────────────────────────────────────────
# 主流程
# ─────────────────────────────────────────────────────────────
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="将 config/error_codes.yaml 渲染为 Markdown 表，写回样例文档 §6.3 的 AUTOGEN 锚点区域。"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="CI 模式：不实际改写，仅比对；若有漂移则以退出码 1 失败。",
    )
    parser.add_argument(
        "--doc",
        default=str(DOC_PATH),
        help="目标文档路径（默认 docs/samples/spec-sample-taskflow.md）",
    )
    parser.add_argument(
        "--ssot",
        default=str(SSOT_PATH),
        help="SSOT 路径（默认 config/error_codes.yaml）",
    )
    args = parser.parse_args(argv)

    doc_path = Path(args.doc).resolve()
    ssot_path = Path(args.ssot).resolve()

    if not ssot_path.exists():
        print(f"[sync_error_table] SSOT 不存在: {ssot_path}", file=sys.stderr)
        return 2
    if not doc_path.exists():
        print(f"[sync_error_table] 目标文档不存在: {doc_path}", file=sys.stderr)
        return 2

    try:
        ssot = yaml.safe_load(ssot_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        print(f"[sync_error_table] SSOT 解析失败: {e}", file=sys.stderr)
        return 2

    table_md = render_table(ssot)
    old_text = doc_path.read_text(encoding="utf-8")
    try:
        new_text = replace_between_markers(old_text, table_md)
    except ValueError as e:
        print(f"[sync_error_table] {e}", file=sys.stderr)
        return 2

    if new_text == old_text:
        print(f"[sync_error_table] ✅ 无变化: {doc_path.relative_to(REPO_ROOT) if doc_path.is_relative_to(REPO_ROOT) else doc_path}")
        return 0

    if args.check:
        print(
            "[sync_error_table] ❌ 检测到漂移：错误码 SSOT 与文档 §6.3 表格不一致。\n"
            "   请在本地运行：python scripts/sync_error_table.py 并提交生成结果。",
            file=sys.stderr,
        )
        return 1

    doc_path.write_text(new_text, encoding="utf-8")
    print(
        f"[sync_error_table] ✅ 已更新: "
        f"{doc_path.relative_to(REPO_ROOT) if doc_path.is_relative_to(REPO_ROOT) else doc_path}"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
