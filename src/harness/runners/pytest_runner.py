"""pytest + coverage 真跑执行器（Phase 2e-2）。

设计目标：在任务 artifacts 目录里安全执行 LLM 生成的 pytest，生成真实的
passed/failed/xfailed 计数与行覆盖率，**不污染项目根 pyproject.toml 的 pytest
配置**（项目根 `testpaths=["tests"]` 会让子目录的 tests 被"看到"但 collect 规则
不一致）。

隔离方案：
1. 在 ``<task_dir>/.pytest-sandbox/`` 下临时写一份 pytest 配置
   （``conftest.py`` + ``pytest.ini``）
2. subprocess 调用 ``python -m coverage run ... -m pytest`` 时强制 ``--rootdir``
   指向 ``<task_dir>``，并把 ``conftest.py`` / ``pytest.ini`` 写到 task_dir 根下
3. 用 ``--override-ini`` 把 ``testpaths`` 明确锁定为 ``tests``、``python_files``
   锁定为 ``*_test_*.py``（兼容 ``<uuid>_test_xxx.py`` 命名）
4. subprocess 总超时 60s；超时即 SIGKILL，并返回 ``status='timeout'``

**本模块只产"事实数据"**，不做 verdict 决策（verdict 由调用方（QA Agent）结合
阈值兜底）。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

logger = logging.getLogger("harness.runners.pytest_runner")

# 默认超时：60s 足够覆盖 MVP walking-skeleton；可通过 env 覆盖
_DEFAULT_TIMEOUT_SEC = 60


@dataclass
class PytestResult:
    """pytest + coverage 真跑的结构化结果。"""

    # 执行状态
    status: str  # 'ok' | 'failed' | 'timeout' | 'error'
    # pytest 原始退出码（0 全过；1 失败；2 中断；5 no tests collected）
    return_code: int = -1

    # 测试计数（从 pytest stdout 解析）
    total: int = 0
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    xfailed: int = 0
    xpassed: int = 0

    # 覆盖率（0.0 ~ 1.0；无法采集时为 None）
    line_coverage: float | None = None

    # 耗时（秒，墙钟）
    duration_sec: float = 0.0

    # 文本数据（截断保存，供 test_report 使用）
    stdout_tail: str = ""
    stderr_tail: str = ""

    # 错误/失败测试名清单（用于 test_report 的"失败详情"段）
    failed_tests: list[str] = field(default_factory=list)

    # 非致命告警（如 coverage 采不到、超时降级等）
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# ── 入口 ──────────────────────────────────────────────────
def run_pytest_with_coverage(
    *,
    task_dir: Path,
    timeout_sec: int | None = None,
) -> PytestResult:
    """在 ``task_dir`` 下真跑 ``tests/`` 并采集 coverage，返回结构化结果。

    前提（由调用方保证）：
    - ``task_dir/src/<task_id>_*.py`` 存在（被测源码）
    - ``task_dir/tests/<task_id>_test_*.py`` 存在（LLM 生成的测试）
    """
    timeout_sec = int(os.environ.get("HARNESS_QA_TIMEOUT_SEC") or (timeout_sec or _DEFAULT_TIMEOUT_SEC))

    # 一律转绝对路径，避免 subprocess cwd + 相对路径 的双重拼接问题
    task_dir = task_dir.resolve()
    tests_dir = task_dir / "tests"
    src_dir = task_dir / "src"

    if not tests_dir.exists() or not any(tests_dir.glob("*.py")):
        return PytestResult(
            status="error",
            warnings=["tests 目录不存在或为空；未执行 pytest"],
        )

    # 写入临时 pytest 配置到 task_dir（与源码/测试平行）
    _write_sandbox_config(task_dir)

    cov_data_file = task_dir / ".coverage"
    # 避免上一次残留
    if cov_data_file.exists():
        try:
            cov_data_file.unlink()
        except OSError:
            pass

    # ── 组装命令 ──
    # 用 coverage 外层包 pytest；pytest 跑当前目录下的 tests/
    # --rootdir 强制设为 task_dir，避免向上搜到项目根 pyproject.toml
    # -c <sandbox ini> 强制用沙箱配置（必要，因为即便 rootdir 对了，
    #    pytest 仍会向上扫 pyproject.toml 直到碰到 [tool.pytest.ini_options]）
    sandbox_ini = task_dir / "pytest.ini"
    cmd = [
        sys.executable,
        "-m",
        "coverage",
        "run",
        f"--data-file={cov_data_file}",
        f"--source={src_dir}",
        "-m",
        "pytest",
        str(tests_dir),
        "-c",
        str(sandbox_ini),
        "--rootdir",
        str(task_dir),
        "--no-header",
        "--tb=short",
        "-p",
        "no:cacheprovider",
    ]

    env = os.environ.copy()
    # 清除可能干扰 pytest 收集的 env
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_DISABLE_PLUGIN_AUTOLOAD", None)
    # 让被测源码里的 relative import 不至于跑出 task_dir（兜底）
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    import time

    started = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(task_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired as te:
        duration = time.monotonic() - started
        _cleanup_sandbox(task_dir)
        return PytestResult(
            status="timeout",
            return_code=-9,
            duration_sec=round(duration, 2),
            stdout_tail=_tail(te.stdout or ""),
            stderr_tail=_tail(te.stderr or ""),
            warnings=[f"pytest 执行超时 (>{timeout_sec}s)，已强制终止"],
        )
    except FileNotFoundError as e:
        _cleanup_sandbox(task_dir)
        return PytestResult(
            status="error",
            return_code=-2,
            warnings=[f"执行器未就绪：{e}（是否未安装 coverage？）"],
        )

    duration = time.monotonic() - started

    stdout = proc.stdout or ""
    stderr = proc.stderr or ""
    counts = _parse_pytest_counts(stdout)

    # ── 采集 coverage（只看本任务 src/ 下）──
    cov_pct: float | None = None
    cov_warning: str | None = None
    if cov_data_file.exists():
        try:
            cov_cmd = [
                sys.executable,
                "-m",
                "coverage",
                "report",
                f"--data-file={cov_data_file}",
                "--format=total",  # 只输出一个百分比数字
            ]
            cov_proc = subprocess.run(
                cov_cmd,
                cwd=str(task_dir),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            m = re.search(r"(\d+(?:\.\d+)?)", cov_proc.stdout or "")
            if m:
                cov_pct = float(m.group(1)) / 100.0
            else:
                cov_warning = f"coverage 解析失败：stdout={cov_proc.stdout!r}"
        except Exception as e:
            cov_warning = f"coverage report 异常：{e}"
    else:
        cov_warning = "未生成 .coverage 数据文件（可能 0 条测试被收集）"

    # ── 清理沙箱临时文件，让 artifacts/ 保持整洁 ──
    _cleanup_sandbox(task_dir)

    # ── 判定 status ──
    # pytest 退出码：0=全过；1=有 fail；2=中断；5=no tests collected
    if proc.returncode == 0:
        status = "ok"
    elif proc.returncode == 5:
        status = "error"
    elif proc.returncode in (1, 2):
        status = "failed"
    else:
        status = "error"

    failed_tests = _extract_failed_test_names(stdout)

    warnings: list[str] = []
    if cov_warning:
        warnings.append(cov_warning)

    return PytestResult(
        status=status,
        return_code=proc.returncode,
        total=counts["total"],
        passed=counts["passed"],
        failed=counts["failed"],
        errors=counts["errors"],
        skipped=counts["skipped"],
        xfailed=counts["xfailed"],
        xpassed=counts["xpassed"],
        line_coverage=cov_pct,
        duration_sec=round(duration, 2),
        stdout_tail=_tail(stdout),
        stderr_tail=_tail(stderr),
        failed_tests=failed_tests,
        warnings=warnings,
    )


# ── 辅助 ──────────────────────────────────────────────────
# C4 修复：放宽 python_files 以兼容 impl_plan.md 推荐的命名规范（test_*.py / *_test.py），
# 同时保留旧的 *_test_*.py 兼容 walking-skeleton 历史任务。
_SANDBOX_INI_CONTENT = """[pytest]
testpaths = tests
python_files = test_*.py *_test.py *_test_*.py
python_classes = Test*
python_functions = test_*
"""

# C4 修复：sandbox conftest 自动把 task_dir/src 插入 sys.path，
# 让 LLM 生成的 `from <module> import ...` 写法可直接生效，
# 不再依赖 importlib.util 黑魔法（虽然历史样板仍然兼容）。
_SANDBOX_CONFTEST = '''"""Auto-generated conftest for task sandbox (C4)。

职责：
1. 阻断向上搜寻项目根 pyproject.toml 的 pytest 配置；
2. 把 ``<task_dir>/src/`` 与 ``<task_dir>`` 加入 ``sys.path``，
   让测试代码能以 ``from <module> import ...`` 风格 import 被测源码，
   无需写 importlib.util 样板。
"""
from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _candidate in (_HERE / "src", _HERE):
    p = str(_candidate)
    if _candidate.is_dir() and p not in sys.path:
        sys.path.insert(0, p)
'''


def _write_sandbox_config(task_dir: Path) -> None:
    """把 pytest.ini + 空 conftest.py 写到 task_dir 根，阻断配置向上搜。"""
    ini = task_dir / "pytest.ini"
    conftest = task_dir / "conftest.py"
    # 每次 runner 执行都重写（确保内容是当前版本）
    ini.write_text(_SANDBOX_INI_CONTENT, encoding="utf-8")
    conftest.write_text(_SANDBOX_CONFTEST, encoding="utf-8")


def _cleanup_sandbox(task_dir: Path) -> None:
    """清理本 runner 自己创建的临时文件，保持 artifacts 目录整洁。

    `tests/__pycache__` 等 Python 运行产生的中间文件也顺手清理。
    .coverage 文件 **不清理**：保留作为审计证据。
    """
    for rel in ("pytest.ini", "conftest.py"):
        p = task_dir / rel
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
    # 清理 __pycache__
    for d in task_dir.rglob("__pycache__"):
        try:
            shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


_PYTEST_SUMMARY_RE = re.compile(
    r"=+\s*(?:"
    r"(?P<body>[^=\n]+?)"
    r")\s+in\s+[\d.]+s",
)

# pytest 汇总行形如：
#   "3 passed, 2 xfailed in 0.03s"
#   "1 failed, 2 passed, 1 xfailed in 0.04s"
#   "5 passed in 0.03s"
#   "1 error in 0.02s"
_COUNT_TOKEN_RE = re.compile(r"(\d+)\s+(passed|failed|error|errors|skipped|xfailed|xpassed)")


def _parse_pytest_counts(stdout: str) -> dict:
    """从 pytest 终态行提取各类 count。"""
    result = {
        "total": 0,
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
        "xfailed": 0,
        "xpassed": 0,
    }

    # 从末尾倒着找第一条 summary 行（= 最终汇总）
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    summary_body = ""
    for ln in reversed(lines):
        m = _PYTEST_SUMMARY_RE.search(ln)
        if m and ("passed" in ln or "failed" in ln or "error" in ln or "xfailed" in ln or "skipped" in ln):
            summary_body = m.group("body") or ""
            break

    if not summary_body:
        return result

    for num, kind in _COUNT_TOKEN_RE.findall(summary_body):
        n = int(num)
        if kind == "passed":
            result["passed"] = n
        elif kind == "failed":
            result["failed"] = n
        elif kind in ("error", "errors"):
            result["errors"] = n
        elif kind == "skipped":
            result["skipped"] = n
        elif kind == "xfailed":
            result["xfailed"] = n
        elif kind == "xpassed":
            result["xpassed"] = n

    result["total"] = sum(
        result[k] for k in ("passed", "failed", "errors", "skipped", "xfailed", "xpassed")
    )
    return result


_FAILED_LINE_RE = re.compile(r"^FAILED\s+(\S+)")


def _extract_failed_test_names(stdout: str) -> list[str]:
    """提取 pytest ``FAILED tests/xxx.py::test_yy`` 行。"""
    out: list[str] = []
    for ln in stdout.splitlines():
        m = _FAILED_LINE_RE.match(ln.strip())
        if m:
            out.append(m.group(1))
    return out


def _tail(text: str, max_chars: int = 4000) -> str:
    if not text:
        return ""
    if len(text) <= max_chars:
        return text
    return "# ...(head truncated)...\n" + text[-max_chars:]


__all__ = [
    "PytestResult",
    "run_pytest_with_coverage",
]
