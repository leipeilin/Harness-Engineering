"""P3: CodeRevision repo 单测。"""
from __future__ import annotations

from pathlib import Path

import pytest

from harness.storage import db as db_mod
from harness.storage import repo


@pytest.fixture()
def db_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/h.db")
    db_mod.reset_engine()
    db_mod.init_db()
    yield tmp_path
    db_mod.reset_engine()


def _seed_src(root: Path, files: dict[str, str]) -> Path:
    src = root / "src"
    src.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return src


def test_build_manifest_skip_hidden_and_caches(db_env):
    root = db_env
    src = _seed_src(root, {
        "a.py": "print('a')\n",
        "pkg/b.py": "x=1\n",
        "__pycache__/junk.pyc": "should-skip",
        ".hidden/log.txt": "should-skip",
        "node_modules/foo/index.js": "should-skip",
    })
    manifest = repo.build_files_manifest(src)
    assert set(manifest.keys()) == {"a.py", "pkg/b.py"}
    assert manifest["a.py"]["size"] == len("print('a')\n".encode())
    assert manifest["a.py"]["hash"]


def test_create_code_revision_first(db_env):
    src = _seed_src(db_env, {"a.py": "print('a')\n"})
    repo.create_task("t-x", "demo")
    rev = repo.create_code_revision("t-x", src_dir=src, trigger="generator")
    assert rev.version == 1
    assert rev.file_count == 1
    assert "a.py" in rev.files_manifest
    assert rev.summary.startswith("新增 1")
    assert "+++ b/a.py" in rev.diff_unified or "新增" in rev.diff_unified


def test_create_code_revision_subsequent_diff(db_env):
    repo.create_task("t-y", "demo")
    src = _seed_src(db_env, {"a.py": "v1\n"})
    repo.create_code_revision("t-y", src_dir=src, trigger="generator")

    # 改 a.py + 加 b.py + 删（先不删）
    (src / "a.py").write_text("v2\n", encoding="utf-8")
    (src / "b.py").write_text("new\n", encoding="utf-8")
    rev2 = repo.create_code_revision("t-y", src_dir=src, trigger="manual", round_no=2)
    assert rev2.version == 2
    assert rev2.trigger == "manual"
    assert rev2.round_no == 2
    assert "新增 1" in rev2.summary  # b.py
    assert "修改 1" in rev2.summary  # a.py


def test_list_and_get_code_revisions(db_env):
    repo.create_task("t-z", "demo")
    src = _seed_src(db_env, {"a.py": "1\n"})
    r1 = repo.create_code_revision("t-z", src_dir=src)
    (src / "a.py").write_text("2\n", encoding="utf-8")
    r2 = repo.create_code_revision("t-z", src_dir=src)

    revs = repo.list_code_revisions("t-z")
    assert [r.version for r in revs] == [1, 2]
    assert repo.get_code_revision("t-z", 1).id == r1.id
    assert repo.get_latest_code_revision("t-z").id == r2.id


def test_create_code_revision_empty_src(db_env):
    """空目录应得 version=1 + file_count=0。"""
    repo.create_task("t-empty", "demo")
    src = db_env / "empty_src"
    src.mkdir()
    rev = repo.create_code_revision("t-empty", src_dir=src)
    assert rev.version == 1
    assert rev.file_count == 0
    assert rev.files_manifest == {}
    assert rev.summary == "新增 0 · 修改 0 · 删除 0"
