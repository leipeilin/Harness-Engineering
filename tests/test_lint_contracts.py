"""lint-contracts 测试：覆盖成功 + 三类失败场景。"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from harness.contracts.lint import run_lint

REPO_ROOT = Path(__file__).resolve().parent.parent


def _copy_repo_fixture(dst: Path) -> Path:
    """把仓库里真实的 config/ + schemas/ 复制到临时目录，让用例改哪份改哪份。"""
    for rel in ("config", "schemas"):
        shutil.copytree(REPO_ROOT / rel, dst / rel)
    # scripts 不必要，lint 不读 scripts/
    return dst


def test_lint_contracts_pass_on_repo(tmp_path: Path) -> None:
    root = _copy_repo_fixture(tmp_path)
    report = run_lint(root)
    assert report.ok, report.render()


def test_lint_contracts_missing_workflow(tmp_path: Path) -> None:
    root = _copy_repo_fixture(tmp_path)
    (root / "config" / "workflow.yaml").unlink()
    report = run_lint(root)
    codes = {i.code for i in report.issues}
    assert "MISSING_WORKFLOW" in codes


def test_lint_contracts_missing_contract(tmp_path: Path) -> None:
    root = _copy_repo_fixture(tmp_path)
    (root / "config" / "contracts" / "generator.yaml").unlink()
    report = run_lint(root)
    codes = {i.code for i in report.issues}
    assert "MISSING_CONTRACT" in codes
    assert any("generator" in i.message for i in report.issues)


def test_lint_contracts_schema_invalid(tmp_path: Path) -> None:
    root = _copy_repo_fixture(tmp_path)
    bad_path = root / "config" / "contracts" / "planner.yaml"
    data = yaml.safe_load(bad_path.read_text(encoding="utf-8"))
    data.pop("forbidden")  # 去掉必填字段
    bad_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    report = run_lint(root)
    codes = {i.code for i in report.issues}
    assert "SCHEMA_INVALID" in codes


def test_lint_contracts_cross_ref_broken(tmp_path: Path) -> None:
    root = _copy_repo_fixture(tmp_path)
    bad_path = root / "config" / "contracts" / "generator.yaml"
    data = yaml.safe_load(bad_path.read_text(encoding="utf-8"))
    # 用一个 workflow.stages 里不存在的 gate id 注入
    data["bound_stages"] = ["G4_Code"]
    bad_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    report = run_lint(root)
    codes = {i.code for i in report.issues}
    assert "CROSS_REF_BROKEN" in codes
    assert any("G4_Code" in i.message for i in report.issues)


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-v"])
