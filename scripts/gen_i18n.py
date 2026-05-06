#!/usr/bin/env python3
"""
gen_i18n.py — 前端 i18n 骨架生成器

用途
----
从 config/error_codes.yaml（SSOT）抽取 `i18n_key / message_en / message_zh`，
生成前端文案骨架：

  frontend/src/i18n/errors.en.json
  frontend/src/i18n/errors.zh.json

文件按 `i18n_key`（形如 `error.invalid_transition`）展开为**扁平键**的 JSON
字典。这样做的好处是：react-i18next / vue-i18n 均可直接消费，同时 `git diff`
足够可读，便于 CR。

CI 建议用法
-----------
  # 本地：
  python scripts/gen_i18n.py

  # CI：check 模式，若 git 有 diff 则失败
  python scripts/gen_i18n.py --check
  git diff --exit-code frontend/src/i18n/errors.en.json frontend/src/i18n/errors.zh.json

退出码
------
  0 — 成功（无变化或已写入）
  1 — `--check` 模式下检测到漂移
  2 — SSOT 解析失败 / 字段缺失
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.stderr.write("[gen_i18n] 缺少 PyYAML，请先 `pip install -r scripts/requirements.txt`\n")
    sys.exit(2)


REPO_ROOT = Path(__file__).resolve().parent.parent
SSOT_PATH = REPO_ROOT / "config" / "error_codes.yaml"
OUT_DIR = REPO_ROOT / "frontend" / "src" / "i18n"
OUT_EN = OUT_DIR / "errors.en.json"
OUT_ZH = OUT_DIR / "errors.zh.json"


def build_dicts(ssot: dict) -> tuple[dict[str, str], dict[str, str]]:
    codes = ssot.get("codes") or []
    en: dict[str, str] = {}
    zh: dict[str, str] = {}
    missing: list[str] = []
    for entry in codes:
        if not isinstance(entry, dict):
            continue
        code = entry.get("code", "<unnamed>")
        key = entry.get("i18n_key")
        msg_en = entry.get("message_en")
        msg_zh = entry.get("message_zh")
        if not (isinstance(key, str) and isinstance(msg_en, str) and isinstance(msg_zh, str)):
            missing.append(code)
            continue
        if key in en:
            raise ValueError(f"SSOT 中 i18n_key 冲突: {key}（最近一次来自 {code}）")
        en[key] = msg_en
        zh[key] = msg_zh
    if missing:
        raise ValueError(
            "以下错误码在 SSOT 中缺少 i18n_key / message_en / message_zh 之一: "
            + ", ".join(missing)
        )
    # 保持 key 稳定排序，避免因 YAML 顺序变动造成 git 噪声
    return dict(sorted(en.items())), dict(sorted(zh.items()))


def dump_json(path: Path, data: dict[str, str]) -> str:
    # 与前端常见 eslint/prettier 风格对齐：2 空格、末尾换行、中文不转义
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="从 config/error_codes.yaml 生成前端 i18n 骨架（errors.en.json / errors.zh.json）。"
    )
    parser.add_argument("--check", action="store_true", help="CI 模式：不写入，仅比对；漂移则退出码 1。")
    parser.add_argument("--ssot", default=str(SSOT_PATH), help="SSOT 路径")
    parser.add_argument("--out-dir", default=str(OUT_DIR), help="输出目录")
    args = parser.parse_args(argv)

    ssot_path = Path(args.ssot).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_en = out_dir / "errors.en.json"
    out_zh = out_dir / "errors.zh.json"

    if not ssot_path.exists():
        print(f"[gen_i18n] SSOT 不存在: {ssot_path}", file=sys.stderr)
        return 2

    try:
        ssot = yaml.safe_load(ssot_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        print(f"[gen_i18n] SSOT 解析失败: {e}", file=sys.stderr)
        return 2

    try:
        en_dict, zh_dict = build_dicts(ssot)
    except ValueError as e:
        print(f"[gen_i18n] {e}", file=sys.stderr)
        return 2

    en_text = dump_json(out_en, en_dict)
    zh_text = dump_json(out_zh, zh_dict)

    def read_if_exists(p: Path) -> str | None:
        return p.read_text(encoding="utf-8") if p.exists() else None

    changed = False
    if read_if_exists(out_en) != en_text:
        changed = True
    if read_if_exists(out_zh) != zh_text:
        changed = True

    if not changed:
        print("[gen_i18n] ✅ 无变化")
        return 0

    if args.check:
        print(
            "[gen_i18n] ❌ 检测到漂移：前端 i18n 与 SSOT 不一致。\n"
            "   请在本地运行：python scripts/gen_i18n.py 并提交生成结果。",
            file=sys.stderr,
        )
        return 1

    out_dir.mkdir(parents=True, exist_ok=True)
    out_en.write_text(en_text, encoding="utf-8")
    out_zh.write_text(zh_text, encoding="utf-8")
    print(f"[gen_i18n] ✅ 已写入: {out_en.relative_to(REPO_ROOT) if out_en.is_relative_to(REPO_ROOT) else out_en}")
    print(f"[gen_i18n] ✅ 已写入: {out_zh.relative_to(REPO_ROOT) if out_zh.is_relative_to(REPO_ROOT) else out_zh}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
