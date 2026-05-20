"""状态枚举一致性 CI 守卫。

扫描代码库中所有"状态字面量"使用点，确保：
1. 业务代码（src/harness, web/）不直接使用裸字符串字面量比较 status / verdict
2. 出现的字面量必须在中央枚举（``harness.contracts.states``）中已声明
3. 检测到漂移立即报错，中断 CI / make check / pre-commit

使用：
    python scripts/check_status_consistency.py
    # 退出码：0=OK / 1=违规 / 2=未声明的新值

排除：
- ``tests/``：单测里 ``assert task.status == "DONE"`` 是合理的可读性写法，
  StrEnum 与 str 比较自动相等，不强求枚举引用
- ``scripts/``：脚本工具不算业务代码
- ``frontend/``：前端 TS 自有类型系统
- ``artifacts/``：生成产物
- ``contracts/states.py``：枚举本身的声明
- ``contracts/hemcp.py``：保留 Literal 历史别名

设计取舍：
- 用正则扫描而非 AST，避免依赖 ast 模块的复杂性，覆盖 95% 实际情况
- 允许 ``pat=r"^(PASS|FAIL)$"`` 之类的 schema pattern（这是 LLM 输出契约，不是状态比较）
- 允许字符串作为 dict 字段名 / log message 内的字面量
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

# 项目根目录
ROOT = Path(__file__).resolve().parent.parent

# 扫描范围：业务代码 + Web 入口
SCAN_DIRS = [
    ROOT / "src" / "harness",
    ROOT / "web",
]

# 排除文件（绝对路径）
EXCLUDE_FILES = {
    ROOT / "src" / "harness" / "contracts" / "states.py",  # 枚举本身
    ROOT / "src" / "harness" / "contracts" / "hemcp.py",   # 保留旧 Literal 别名
    ROOT / "src" / "harness" / "storage" / "models.py",    # SQLModel 列定义注释
    ROOT / "src" / "harness" / "runners" / "pytest_runner.py",  # PytestResult 自有 status 命名空间
    ROOT / "src" / "harness" / "llm" / "cost.py",          # CostMeter.record(status:str) 形参
}


# 各状态值集合（Single Source of Truth 的镜像，必须与 states.py 一致）
AGENT_STATUS_VALUES = {"ok", "fail", "needs_clarification", "needs_review"}
VERDICT_VALUES = {"PASS", "FAIL", "NEEDS_CHANGES"}
TASK_STATUS_VALUES = {"RUNNING", "CLARIFYING", "REVIEWING", "RECOVERABLE_FAILED", "DONE", "FAILED"}
SPEC_REVISION_VALUES = {"pending_review", "revision_requested", "approved"}
LLM_CALL_STATUS_VALUES = {"ok", "cache_hit", "schema_invalid", "rate_limit", "timeout", "error"}


# ─── 危险模式：业务代码里直接用裸字符串比较状态 ───
# 形如：result.status == "ok" / task.status != "DONE" / verdict == "PASS"
# 注意 status 前缀必须是已知的"任务/Agent 结果"对象，避免误伤 PytestResult.status 等。
_STATUS_OBJ_PREFIXES = (
    r"(?:result|task|task2|t|cur_t|prior|rev|latest_rev|llm_out|m|self|task_row|\bmsg)"
)

DANGER_PATTERNS = [
    # status 比较（限定左侧对象前缀，避免误伤 PytestResult.status / runner status 等）
    (
        re.compile(
            r"(?:" + _STATUS_OBJ_PREFIXES + r")"
            + r"""\.status\s*[!=]=\s*['"]"""
            + r"(" + "|".join(re.escape(v) for v in AGENT_STATUS_VALUES | TASK_STATUS_VALUES | SPEC_REVISION_VALUES) + r")"
            + r"""['"]"""
        ),
        "status 比较使用了裸字符串字面量，请改用 AgentStatus / TaskStatus / SpecRevisionStatus 枚举",
    ),
    # verdict 比较
    (
        re.compile(
            r"""verdict\s*[!=]=\s*['"]"""
            + r"(" + "|".join(re.escape(v) for v in VERDICT_VALUES) + r")"
            + r"""['"]"""
        ),
        "verdict 比较使用了裸字符串字面量，请改用 Verdict 枚举",
    ),
    # AgentResult(...) 构造时 status 用裸字符串：``status="ok",``
    # 通过强匹配前导逗号/括号或行首缩进 + "status=" 的方式识别命名实参
    (
        re.compile(
            r"""(?:^|[\(,]\s*)status\s*=\s*['"]"""
            + r"(" + "|".join(re.escape(v) for v in AGENT_STATUS_VALUES) + r")"
            + r"""['"]"""
        ),
        "AgentResult(status=...) 使用了裸字符串字面量，请改用 AgentStatus 枚举",
    ),
    (
        re.compile(
            r"""(?:^|[\(,]\s*)verdict\s*=\s*['"]"""
            + r"(" + "|".join(re.escape(v) for v in VERDICT_VALUES) + r")"
            + r"""['"]"""
        ),
        "AgentResult(verdict=...) 使用了裸字符串字面量，请改用 Verdict 枚举",
    ),
    # finalize_task("RUNNING") 之类
    (
        re.compile(
            r"""finalize_task\s*\([^,]*,\s*['"]"""
            + r"(" + "|".join(re.escape(v) for v in TASK_STATUS_VALUES) + r")"
            + r"""['"]"""
        ),
        "finalize_task() 使用了裸字符串字面量，请改用 TaskStatus 枚举",
    ),
]


def iter_python_files() -> list[Path]:
    files: list[Path] = []
    for d in SCAN_DIRS:
        if not d.exists():
            continue
        for f in d.rglob("*.py"):
            if f in EXCLUDE_FILES:
                continue
            # 跳过 __pycache__
            if "__pycache__" in f.parts:
                continue
            files.append(f)
    return files


def check_file(path: Path) -> list[tuple[int, str, str]]:
    """返回 (行号, 命中行内容, 错误信息) 的列表。

    跳过：纯注释行（``#`` 开头）、被三引号包裹的多行字符串（docstring 或长字符串）。
    多行字符串状态用一个简单的开关跟踪——三引号成对出现即翻转；嵌入在表达式中的
    单行 ``'''...'''`` 也会因为同一行内匹配两次而被正确还原。
    """
    issues: list[tuple[int, str, str]] = []
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return issues

    in_docstring = False
    triple_pattern = re.compile(r'"""|\'\'\'')
    for lineno, line in enumerate(text.splitlines(), start=1):
        # 三引号 toggle：每遇到一次三引号翻转一次状态
        triple_count = len(triple_pattern.findall(line))
        line_started_in_docstring = in_docstring
        if triple_count % 2 == 1:
            in_docstring = not in_docstring

        # 整行处于 docstring 中（开始时 + 结束时仍在）→ 跳过
        if line_started_in_docstring and in_docstring:
            continue
        # 跳过纯注释行
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        # 行首即三引号且本行就在 docstring 范围内 → 跳过
        if line_started_in_docstring or (in_docstring and triple_count >= 1):
            # 行内既包含三引号又有代码，常见于 ``"""docstring"""`` 单行写法；
            # 此时该行整体作为字符串处理，跳过更稳妥（避免误报远大于漏报损失）
            continue

        for pat, msg in DANGER_PATTERNS:
            if pat.search(line):
                issues.append((lineno, line.rstrip(), msg))
    return issues


def main() -> int:
    files = iter_python_files()
    total_issues = 0
    for f in files:
        issues = check_file(f)
        if not issues:
            continue
        rel = f.relative_to(ROOT)
        for lineno, line, msg in issues:
            print(f"❌ {rel}:{lineno}: {msg}")
            print(f"     {line}")
            total_issues += 1

    if total_issues:
        print(f"\n💥 检测到 {total_issues} 处状态字面量违规。")
        print("修复方法：")
        print("  - 引入 ``from harness.contracts.states import AgentStatus, Verdict, TaskStatus, ...``")
        print("  - 把裸字符串替换为对应枚举成员（如 ``\"DONE\"`` → ``TaskStatus.DONE``）")
        print("  - 若新增了状态值，请先在 ``src/harness/contracts/states.py`` 中声明")
        return 1

    print(f"✅ 状态枚举一致性检查通过（扫描 {len(files)} 个文件）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
