#!/usr/bin/env python3
"""清空 ./var 与 ./artifacts —— 开发用。

使用：
    python scripts/reset_local_state.py

安全约束：
- 仅允许清理脚本所在仓库根下的 ``var/`` 与 ``artifacts/``
- 不会删除仓库中的其他目录
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TARGETS = ("var", "artifacts")


def main() -> int:
    cleaned: list[str] = []
    for name in TARGETS:
        target = REPO_ROOT / name
        if target.exists():
            shutil.rmtree(target)
            cleaned.append(str(target.relative_to(REPO_ROOT)))
        target.mkdir(parents=True, exist_ok=True)
    if cleaned:
        print("已清理: " + ", ".join(cleaned))
    else:
        print("var/ 与 artifacts/ 均不存在，已创建空目录")
    return 0


if __name__ == "__main__":
    sys.exit(main())
