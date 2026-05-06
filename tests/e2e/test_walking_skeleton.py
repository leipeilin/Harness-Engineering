"""E2E walking-skeleton 冒烟：提交需求 → 9 Gate 通关 → 产物齐全。

不依赖外部网络 / LLM / Redis / Docker，仅使用 SQLite 与文件系统。
覆盖需求 8.1 的 7 个断言。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from harness.contracts.hemcp import compute_artifact_hash
from harness.orchestrator import Orchestrator
from harness.storage import db as db_mod
from harness.storage import repo

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """每条 e2e 用例独立 DB + artifacts 根。"""
    dbp = tmp_path / "harness.db"
    art_root = tmp_path / "artifacts"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbp}")
    monkeypatch.setenv("HARNESS_ARTIFACTS_ROOT", str(art_root))
    db_mod.reset_engine()
    db_mod.init_db()
    yield tmp_path, art_root
    db_mod.reset_engine()


EXPECTED_AGENT_ARTIFACTS = {
    "Planner": ["taskcard.json"],
    "Architect": ["spec.md", "interfaces.yaml", "feasibility.md"],
    "Generator": ["CHANGES.md", "build_report.json"],  # src/*.py 另检
    "CodeReviewer": ["review_report.md"],
    "SecurityReviewer": ["review_report_security.md"],
    "QA": ["test_report.md", "coverage_report.json"],  # tests/*.py 另检
    "Observer": ["delivery_report.md"],
}


def test_walking_skeleton_end_to_end(iso_env):
    tmp_path, art_root = iso_env

    # ① ② 写需求
    req = tmp_path / "req.txt"
    req.write_text("实现一个 hello 函数，返回 'ok'", encoding="utf-8")

    # ③ API 调用（非 subprocess）
    orch = Orchestrator()
    orch.bootstrap()
    task_id = orch.submit(req.read_text(encoding="utf-8"))
    orch.run_to_end(task_id)

    # ④ 终态断言
    task = repo.get_task(task_id)
    assert task is not None
    assert task.status == "DONE"
    assert task.current_gate == "G8_Deliver"

    # ⑤ 事件 ≥ 18 条
    events = repo.list_events(task_id)
    assert len(events) >= 18

    # ⑥ 8 Agent 的必写 artifact 均落盘且 hash 与 DB 一致
    arts = repo.list_artifacts(task_id)
    by_owner: dict[str, list] = {}
    for a in arts:
        by_owner.setdefault(a.owner_agent, []).append(a)

    for owner, names in EXPECTED_AGENT_ARTIFACTS.items():
        owner_paths = {a.path for a in by_owner.get(owner, [])}
        for name in names:
            assert name in owner_paths, f"{owner} 未产出 {name}, 实际={owner_paths}"

    # Generator 的 src/*.py 与 QA 的 tests/*.py
    gen_paths = [a.path for a in by_owner.get("Generator", [])]
    assert any(p.startswith("src/") and p.endswith(".py") for p in gen_paths)
    qa_paths = [a.path for a in by_owner.get("QA", [])]
    assert any(p.startswith("tests/") and p.endswith(".py") for p in qa_paths)

    # 文件系统 hash 与 DB hash 完全一致
    for a in arts:
        fs_hash = compute_artifact_hash(art_root / task_id / a.path)
        assert fs_hash == a.hash, f"hash mismatch on {a.path}"

    # ⑦ Architect 写的 spec.md 能通过 scripts/validate_spec.py
    spec_path = art_root / task_id / "spec.md"
    assert spec_path.exists()
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "validate_spec.py"), str(spec_path)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, (
        f"validate_spec 失败:\nstdout={result.stdout}\nstderr={result.stderr}"
    )
