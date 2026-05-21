"""Phase 2e-2: pytest_runner 单元测试（真跑，不 mock subprocess）。

使用临时 task_dir 结构（src/ + tests/）验证：
  1) happy：真跑成功，passed/line_coverage 正确；pytest.ini/conftest.py 被清理
  2) 用例失败：status=failed，failed 计数 > 0
  3) xfail 路径：xfailed 计数 > 0，不影响 pass/fail 判定
  4) tests/ 为空：status=error
  5) 超时：HARNESS_QA_TIMEOUT_SEC=1 触发 timeout（sleep 3s）
  6) 0 条测试被收集：status=error
  7) 命名不符合 pytest 默认但符合沙箱规则：<uuid>_test_xxx.py 能被 collect
"""
from __future__ import annotations

from pathlib import Path
from textwrap import dedent

import pytest

from harness.runners.pytest_runner import (
    PytestResult,
    _parse_pytest_counts,
    run_pytest_with_coverage,
)


# ── fixture：给每个测试建一个 src + tests 的最小任务目录 ──
@pytest.fixture()
def task_dir(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "impl.py").write_text(
        dedent(
            """
            def add(a, b):
                return a + b

            def hello():
                return {"greeting": "Hello World"}
            """
        ),
        encoding="utf-8",
    )
    return tmp_path


def _write_test(task_dir: Path, name: str, body: str) -> None:
    """写一个测试文件，命名遵循沙箱规则 <any>_test_<any>.py。"""
    (task_dir / "tests" / name).write_text(
        dedent(
            '''
            import importlib.util
            from pathlib import Path
            _SRC = Path(__file__).resolve().parent.parent / "src" / "impl.py"
            _spec = importlib.util.spec_from_file_location("impl", _SRC)
            impl = importlib.util.module_from_spec(_spec)
            _spec.loader.exec_module(impl)
            '''
        )
        + body,
        encoding="utf-8",
    )


# ── 1. happy ────────────────────────────────────────────────
def test_runner_happy_path(task_dir: Path):
    _write_test(
        task_dir,
        "abc_test_hello.py",
        dedent(
            """

            def test_hello():
                assert impl.hello()["greeting"] == "Hello World"

            def test_add():
                assert impl.add(1, 2) == 3
            """
        ),
    )

    result = run_pytest_with_coverage(task_dir=task_dir)

    assert result.status == "ok"
    assert result.return_code == 0
    assert result.passed == 2
    assert result.failed == 0
    assert result.errors == 0
    assert result.total == 2
    assert result.line_coverage is not None
    assert result.line_coverage > 0.5  # impl.py 两个函数都被覆盖，应该很高

    # 沙箱临时文件已被清理
    assert not (task_dir / "pytest.ini").exists()
    assert not (task_dir / "conftest.py").exists()
    # .coverage 保留（审计证据）
    assert (task_dir / ".coverage").exists()


# ── 2. 真实失败 ────────────────────────────────────────────
def test_runner_captures_failure(task_dir: Path):
    _write_test(
        task_dir,
        "abc_test_broken.py",
        dedent(
            """

            def test_pass():
                assert impl.hello()["greeting"] == "Hello World"

            def test_fail_intentional():
                assert impl.add(1, 2) == 999  # 必然失败
            """
        ),
    )

    result = run_pytest_with_coverage(task_dir=task_dir)

    assert result.status == "failed"
    assert result.return_code == 1
    assert result.passed == 1
    assert result.failed == 1
    assert len(result.failed_tests) == 1
    assert "test_fail_intentional" in result.failed_tests[0]


# ── 3. xfail ────────────────────────────────────────────────
def test_runner_counts_xfailed(task_dir: Path):
    _write_test(
        task_dir,
        "abc_test_xfail.py",
        dedent(
            """
            import pytest

            def test_pass():
                assert impl.hello()["greeting"] == "Hello World"

            @pytest.mark.xfail(reason="not implemented yet")
            def test_expected_to_fail():
                raise AssertionError("intentional xfail")
            """
        ),
    )

    result = run_pytest_with_coverage(task_dir=task_dir)

    assert result.status == "ok"
    assert result.passed == 1
    assert result.xfailed == 1
    assert result.failed == 0
    assert result.total == 2


# ── 4. tests/ 为空 ─────────────────────────────────────────
def test_runner_empty_tests_dir(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()

    result = run_pytest_with_coverage(task_dir=tmp_path)

    assert result.status == "error"
    assert "tests 目录不存在或为空" in (result.warnings[0] if result.warnings else "")


# ── 5. 超时 ─────────────────────────────────────────────────
def test_runner_timeout(task_dir: Path):
    _write_test(
        task_dir,
        "abc_test_slow.py",
        dedent(
            """
            import time

            def test_slow():
                time.sleep(5)  # 故意比 timeout 长
            """
        ),
    )

    result = run_pytest_with_coverage(task_dir=task_dir, timeout_sec=1)

    assert result.status == "timeout"
    assert result.return_code == -9
    assert any("超时" in w for w in result.warnings)


# ── 6. 0 tests collected ───────────────────────────────────
def test_runner_zero_collected(task_dir: Path):
    # 写一个不含 test_ 前缀函数的文件；沙箱规则 python_functions=test_ 会匹配不到
    (task_dir / "tests" / "abc_test_nothing.py").write_text(
        dedent(
            """
            def just_a_helper():
                assert True
            """
        ),
        encoding="utf-8",
    )

    result = run_pytest_with_coverage(task_dir=task_dir)

    # pytest exit_code=5 (no tests) → runner 映射为 error
    assert result.status == "error"
    assert result.total == 0


# ── 7. 沙箱命名规则 ────────────────────────────────────────
def test_runner_collects_uuid_prefixed_files(task_dir: Path):
    """pytest 默认不收 `<anything>_test_X.py`；我们的 sandbox ini 覆盖 python_files。"""
    uuid_name = "019df2be-9b4e-79e3-8794-00a4aeed6f0d_test_hello.py"
    _write_test(
        task_dir,
        uuid_name,
        dedent(
            """

            def test_hello():
                assert impl.hello()["greeting"] == "Hello World"
            """
        ),
    )

    result = run_pytest_with_coverage(task_dir=task_dir)

    assert result.status == "ok"
    assert result.passed == 1


# ── 辅助单测：_parse_pytest_counts ────────────────────────
@pytest.mark.parametrize(
    "summary, expected",
    [
        ("========= 3 passed, 2 xfailed in 0.03s ==========", {"passed": 3, "xfailed": 2}),
        ("========= 5 passed in 0.01s ==========", {"passed": 5}),
        ("========= 1 failed, 2 passed in 0.02s ==========", {"failed": 1, "passed": 2}),
        ("========= 1 error in 0.02s ==========", {"errors": 1}),
        (
            "========= 1 failed, 2 passed, 1 xfailed, 1 xpassed, 1 skipped in 0.02s ==========",
            {"failed": 1, "passed": 2, "xfailed": 1, "xpassed": 1, "skipped": 1},
        ),
    ],
)
def test_parse_counts_variants(summary: str, expected: dict):
    counts = _parse_pytest_counts(summary)
    for k, v in expected.items():
        assert counts.get(k) == v, f"{k} 应={v}，实际 {counts.get(k)}"


# ── 8. C4：常规 from import 通过沙箱 conftest 工作 ──────────
def test_runner_supports_plain_from_import(task_dir: Path):
    """C4 修复：sandbox conftest 把 src/ 加进 sys.path，
    LLM 写 `from <module> import ...` 不再需要 importlib.util 黑魔法。
    """
    # 写一个被测源码（合法 module 名，无 uuid）
    (task_dir / "src" / "hello.py").write_text(
        dedent(
            """
            def greet(name: str) -> dict:
                return {"greeting": f"Hello {name}"}
            """
        ),
        encoding="utf-8",
    )
    # 用普通 from import 写测试（不再 importlib.util）
    (task_dir / "tests" / "test_hello.py").write_text(
        dedent(
            """
            from hello import greet

            def test_greet_returns_greeting():
                result = greet("World")
                assert result["greeting"] == "Hello World"
            """
        ),
        encoding="utf-8",
    )

    result = run_pytest_with_coverage(task_dir=task_dir)

    assert result.status == "ok", f"应为 ok，实际 {result.status}（{result.warnings}）"
    assert result.passed == 1
    assert result.failed == 0


def test_runner_collects_test_prefix_files(task_dir: Path):
    """C4 修复：放宽 python_files 让 test_*.py 也能被收集（pytest 默认行为）。"""
    (task_dir / "src" / "calc.py").write_text(
        "def add(a, b): return a + b\n", encoding="utf-8"
    )
    (task_dir / "tests" / "test_calc.py").write_text(
        dedent(
            """
            from calc import add

            def test_add():
                assert add(1, 2) == 3
            """
        ),
        encoding="utf-8",
    )

    result = run_pytest_with_coverage(task_dir=task_dir)
    assert result.status == "ok"
    assert result.passed == 1


def test_runner_collects_suffix_test_files(task_dir: Path):
    """C4 修复：放宽 python_files 让 *_test.py 也能被收集。"""
    (task_dir / "src" / "util.py").write_text(
        "def double(x): return x * 2\n", encoding="utf-8"
    )
    (task_dir / "tests" / "util_test.py").write_text(
        dedent(
            """
            from util import double

            def test_double():
                assert double(3) == 6
            """
        ),
        encoding="utf-8",
    )

    result = run_pytest_with_coverage(task_dir=task_dir)
    assert result.status == "ok"
    assert result.passed == 1
