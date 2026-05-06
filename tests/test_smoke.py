"""冒烟测试：仅验证包可导入、CLI 入口可被 typer 解析。"""
from __future__ import annotations

from typer.testing import CliRunner


def test_import_harness() -> None:
    import harness

    assert harness.__version__


def test_cli_help() -> None:
    from harness.cli.app import app

    runner = CliRunner()
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0, result.output
    assert "Harness Engineering CLI" in result.output
