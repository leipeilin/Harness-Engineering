"""仓储层：append_event / write_artifact / 查询类。

不提供 update/delete API；artifact 路径基于 content-hash 落盘。
"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from harness.contracts.states import (
    SpecRevisionStatus,
    TaskStatus,
    assert_task_transition,
)
from harness.storage.db import session_scope
from harness.storage.models import Artifact, CodeRevision, Message, Task, TaskEvent, SpecRevision

DEFAULT_ARTIFACTS_ROOT = Path("./artifacts")


class OwnershipViolation(Exception):
    """artifact 越权写入：owner_agent 与上一版本不一致。"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _artifacts_root() -> Path:
    env = os.environ.get("HARNESS_ARTIFACTS_ROOT")
    return Path(env) if env else DEFAULT_ARTIFACTS_ROOT


# ─────────────────────────────────────────────────────────────
# Task
# ─────────────────────────────────────────────────────────────
def create_task(task_id: str, requirement: str, title: str = "") -> Task:
    with session_scope() as s:
        task = Task(
            id=task_id,
            title=title or requirement[:60],
            requirement=requirement,
        )
        s.add(task)
        return task


def get_task(task_id: str) -> Task | None:
    with session_scope() as s:
        return s.get(Task, task_id)


def list_tasks() -> list[Task]:
    with session_scope() as s:
        return list(s.exec(select(Task).order_by(Task.created_at.desc())).all())


def update_task_gate(task_id: str, gate: str) -> None:
    with session_scope() as s:
        task = s.get(Task, task_id)
        if task is None:
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        task.current_gate = gate
        task.updated_at = _utcnow()
        s.add(task)


def _transition_task_status(
    session: Session, task: Task, target: TaskStatus
) -> None:
    """中央化的 Task 状态转移：先校验合法性，再写入。

    这是唯一允许修改 ``Task.status`` 的入口。任何走此函数之外的 SET
    都会被 CI 守卫（``scripts/check_status_consistency.py``）拦下。
    """
    assert_task_transition(task.status, target)
    task.status = target.value  # 存入 DB 的是纯字符串，保证跨进程序列化一致
    task.updated_at = _utcnow()
    session.add(task)


def finalize_task(task_id: str, status: str | TaskStatus) -> None:
    target = TaskStatus(status) if not isinstance(status, TaskStatus) else status
    with session_scope() as s:
        task = s.get(Task, task_id)
        if task is None:
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        _transition_task_status(s, task, target)


def set_task_reviewing(task_id: str) -> None:
    """将任务状态切换为 REVIEWING（等待用户审阅 spec）。"""
    with session_scope() as s:
        task = s.get(Task, task_id)
        if task is None:
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        _transition_task_status(s, task, TaskStatus.REVIEWING)


def set_clarification_questions(task_id: str, questions_json: str) -> None:
    """将任务状态切换为 CLARIFYING，并写入问题列表（JSON 字符串）。"""
    with session_scope() as s:
        task = s.get(Task, task_id)
        if task is None:
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        task.clarification_questions = questions_json
        _transition_task_status(s, task, TaskStatus.CLARIFYING)


def set_clarification_answer(task_id: str, answer: str) -> None:
    """写入用户澄清答复，并将任务状态恢复为 RUNNING。"""
    with session_scope() as s:
        task = s.get(Task, task_id)
        if task is None:
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        task.clarification_answer = answer
        _transition_task_status(s, task, TaskStatus.RUNNING)


def set_task_running_for_retry(task_id: str) -> None:
    """将任务从 RECOVERABLE_FAILED 切回 RUNNING（人工重试入口）。

    校验由 :func:`assert_task_transition` 完成；非 RECOVERABLE_FAILED 状态将抛
    :class:`IllegalTaskTransition`，由调用方转 409。
    """
    with session_scope() as s:
        task = s.get(Task, task_id)
        if task is None:
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        _transition_task_status(s, task, TaskStatus.RUNNING)


# ─────────────────────────────────────────────────────────────
# Events
# ─────────────────────────────────────────────────────────────
def _next_seq(session: Session, task_id: str) -> int:
    stmt = (
        select(TaskEvent.seq)
        .where(TaskEvent.task_id == task_id)
        .order_by(TaskEvent.seq.desc())
        .limit(1)
    )
    row = session.exec(stmt).first()
    if row is None:
        return 1
    current = row if isinstance(row, int) else row[0]
    return int(current) + 1


def append_event(
    task_id: str,
    kind: str,
    *,
    gate: str | None = None,
    agent: str | None = None,
    msg_id: str | None = None,
    state_hash: str | None = None,
    payload: dict[str, Any] | None = None,
) -> TaskEvent:
    """同事务内：追加事件 + 更新 task.updated_at。"""
    with session_scope() as s:
        task = s.get(Task, task_id)
        if task is None:
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        seq = _next_seq(s, task_id)
        ev = TaskEvent(
            task_id=task_id,
            seq=seq,
            kind=kind,
            gate=gate,
            agent=agent,
            msg_id=msg_id,
            state_hash=state_hash,
            payload=payload or {},
        )
        s.add(ev)
        task.updated_at = _utcnow()
        s.add(task)
        s.flush()
        s.refresh(ev)
        return ev


def list_events(task_id: str, limit: int | None = None) -> list[TaskEvent]:
    with session_scope() as s:
        stmt = (
            select(TaskEvent)
            .where(TaskEvent.task_id == task_id)
            .order_by(TaskEvent.seq.asc())
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        return list(s.exec(stmt).all())


# ─────────────────────────────────────────────────────────────
# Messages
# ─────────────────────────────────────────────────────────────
def append_message(
    *,
    msg_id: str,
    task_id: str,
    trace_id: str,
    parent_msg_id: str | None,
    from_agent: str,
    to_agent: str,
    gate: str,
    intent: str,
    payload: dict[str, Any],
    signature: str | None,
) -> Message:
    with session_scope() as s:
        m = Message(
            msg_id=msg_id,
            task_id=task_id,
            trace_id=trace_id,
            parent_msg_id=parent_msg_id,
            from_agent=from_agent,
            to_agent=to_agent,
            gate=gate,
            intent=intent,
            payload=payload,
            signature=signature,
        )
        s.add(m)
        return m


# ─────────────────────────────────────────────────────────────
# Artifacts
# ─────────────────────────────────────────────────────────────
def _compute_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_path(root: Path, task_id: str, rel: str) -> Path:
    """阻止路径穿越；返回绝对路径。"""
    root_abs = (root / task_id).resolve()
    target = (root_abs / rel).resolve()
    try:
        target.relative_to(root_abs)
    except ValueError as e:  # pragma: no cover —— 路径穿越防御
        raise ValueError(f"ILLEGAL_ARTIFACT_PATH: {rel}") from e
    return target


def write_artifact(
    *,
    task_id: str,
    rel_path: str,
    data: bytes,
    owner_agent: str,
    root: Path | None = None,
) -> Artifact:
    """写入 artifact：文件落盘 + DB 登记；owner 冲突抛 OwnershipViolation。

    - ``rel_path`` 是相对 ``artifacts/<task_id>/`` 的 POSIX 路径
    - 写入前检查 DB：若已存在同 ``(task_id, rel_path)`` 但 ``owner_agent`` 不同 → 拒
    """
    artifacts_root = root or _artifacts_root()
    hash_hex = _compute_hash(data)
    target = _safe_path(artifacts_root, task_id, rel_path)

    with session_scope() as s:
        prior = s.exec(
            select(Artifact).where(
                Artifact.task_id == task_id,
                Artifact.path == rel_path,
            )
        ).first()

        if prior is not None:
            if prior.owner_agent != owner_agent:
                # 记违规事件 —— 即使因异常回滚，也要留证据
                try:
                    append_event(
                        task_id,
                        "violation",
                        agent=owner_agent,
                        payload={
                            "kind": "OwnershipViolation",
                            "path": rel_path,
                            "prior_owner": prior.owner_agent,
                        },
                    )
                except Exception:  # pragma: no cover
                    pass
                raise OwnershipViolation(
                    f"artifact {rel_path} 的 owner 已是 {prior.owner_agent}，"
                    f"拒绝被 {owner_agent} 覆盖"
                )
            if prior.hash == hash_hex:
                # 内容相同复用 DB 记录；但磁盘文件可能因 rewind cleanup 被删了，
                # 此时必须重新落盘，否则下游 must_read 会扫不到 → PreconditionFailed。
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                return prior

        # 落盘
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

        if prior is not None:
            prior.hash = hash_hex
            prior.size_bytes = len(data)
            s.add(prior)
            s.flush()
            s.refresh(prior)
            return prior
        art = Artifact(
            task_id=task_id,
            path=rel_path,
            hash=hash_hex,
            owner_agent=owner_agent,
            size_bytes=len(data),
        )
        s.add(art)
        s.flush()
        s.refresh(art)
        return art


def list_artifacts(task_id: str) -> list[Artifact]:
    with session_scope() as s:
        stmt = (
            select(Artifact)
            .where(Artifact.task_id == task_id)
            .order_by(Artifact.created_at.asc())
        )
        return list(s.exec(stmt).all())


def read_artifact(task_id: str, rel_path: str, root: Path | None = None) -> bytes:
    artifacts_root = root or _artifacts_root()
    target = _safe_path(artifacts_root, task_id, rel_path)
    return target.read_bytes()


def artifact_hashes(task_id: str) -> list[str]:
    return sorted(a.hash for a in list_artifacts(task_id))


# ─────────────────────────────────────────────────────────────
# Spec Revisions（规格文档版本管理）
# ─────────────────────────────────────────────────────────────
def create_spec_revision(
    task_id: str,
    *,
    spec_content: str,
    interfaces_content: str = "",
    feasibility_content: str = "",
    impl_plan_content: str = "",
) -> SpecRevision:
    """创建新的 spec 版本记录。version 自动递增。"""
    with session_scope() as s:
        # 查询当前最大版本号
        stmt = (
            select(SpecRevision.version)
            .where(SpecRevision.task_id == task_id)
            .order_by(SpecRevision.version.desc())
            .limit(1)
        )
        last_ver = s.exec(stmt).first()
        next_ver = (last_ver + 1) if last_ver is not None else 1

        rev = SpecRevision(
            task_id=task_id,
            version=next_ver,
            spec_content=spec_content,
            interfaces_content=interfaces_content,
            feasibility_content=feasibility_content,
            impl_plan_content=impl_plan_content,
            status=SpecRevisionStatus.PENDING_REVIEW.value,
        )
        s.add(rev)
        s.flush()
        s.refresh(rev)
        return rev


def get_latest_spec_revision(task_id: str) -> SpecRevision | None:
    """获取指定任务的最新 spec 版本。"""
    with session_scope() as s:
        stmt = (
            select(SpecRevision)
            .where(SpecRevision.task_id == task_id)
            .order_by(SpecRevision.version.desc())
            .limit(1)
        )
        return s.exec(stmt).first()


def get_spec_revision(task_id: str, version: int) -> SpecRevision | None:
    """获取指定任务的指定版本 spec。"""
    with session_scope() as s:
        stmt = (
            select(SpecRevision)
            .where(SpecRevision.task_id == task_id, SpecRevision.version == version)
        )
        return s.exec(stmt).first()


def list_spec_revisions(task_id: str) -> list[SpecRevision]:
    """列出指定任务的所有 spec 版本（按版本号升序）。"""
    with session_scope() as s:
        stmt = (
            select(SpecRevision)
            .where(SpecRevision.task_id == task_id)
            .order_by(SpecRevision.version.asc())
        )
        return list(s.exec(stmt).all())


def submit_spec_feedback(task_id: str, feedback: str) -> SpecRevision | None:
    """用户对最新版本提交修改意见，将其状态改为 revision_requested。"""
    with session_scope() as s:
        stmt = (
            select(SpecRevision)
            .where(SpecRevision.task_id == task_id)
            .order_by(SpecRevision.version.desc())
            .limit(1)
        )
        rev = s.exec(stmt).first()
        if rev is None:
            return None
        rev.status = SpecRevisionStatus.REVISION_REQUESTED.value
        rev.feedback = feedback
        s.add(rev)
        s.flush()
        s.refresh(rev)
        return rev


def approve_spec_revision(task_id: str) -> SpecRevision | None:
    """用户确认通过最新版本的 spec，将其状态改为 approved。"""
    with session_scope() as s:
        stmt = (
            select(SpecRevision)
            .where(SpecRevision.task_id == task_id)
            .order_by(SpecRevision.version.desc())
            .limit(1)
        )
        rev = s.exec(stmt).first()
        if rev is None:
            return None
        rev.status = SpecRevisionStatus.APPROVED.value
        s.add(rev)
        s.flush()
        s.refresh(rev)
        return rev


# ─────────────────────────────────────────────────────────────
# Code Revisions（P3：代码版本时间轴）
# ─────────────────────────────────────────────────────────────
def build_files_manifest(src_dir: Path) -> dict[str, dict[str, Any]]:
    """递归扫描 ``src_dir`` 下的所有文件，返回 ``{rel_posix: {hash, size}}``。

    - 跳过隐藏目录（以 ``.`` 开头）和 ``__pycache__`` / ``node_modules``
    - 文件路径用 POSIX 风格（前端展示统一）
    - hash 用 sha256 十六进制（前 16 位足够区分小项目，仍存全长便于排错）
    """
    if not src_dir.is_dir():
        return {}
    skip_dirs = {"__pycache__", "node_modules", ".git", ".idea", ".vscode"}
    manifest: dict[str, dict[str, Any]] = {}
    for path in sorted(src_dir.rglob("*")):
        if not path.is_file():
            continue
        # 任何一段以 . 开头或在 skip_dirs 中的，跳过
        rel = path.relative_to(src_dir)
        parts = rel.parts
        if any(p.startswith(".") or p in skip_dirs for p in parts):
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        manifest[rel.as_posix()] = {
            "hash": hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }
    return manifest


def _render_diff(
    prev_manifest: dict[str, dict[str, Any]] | None,
    curr_manifest: dict[str, dict[str, Any]],
    *,
    prev_files: dict[str, str] | None = None,
    curr_files: dict[str, str] | None = None,
) -> tuple[str, str]:
    """把两次 manifest 渲染为 unified diff 与人读 summary。

    若同时给了 ``prev_files`` / ``curr_files``（path → text），则生成真正的逐行 diff；
    否则只生成"加/删/改"概要，不展开内容。
    """
    import difflib

    prev = prev_manifest or {}
    curr = curr_manifest
    added = sorted(set(curr.keys()) - set(prev.keys()))
    removed = sorted(set(prev.keys()) - set(curr.keys()))
    changed = sorted(
        p for p in (set(prev.keys()) & set(curr.keys()))
        if prev[p].get("hash") != curr[p].get("hash")
    )

    summary = (
        f"新增 {len(added)} · 修改 {len(changed)} · 删除 {len(removed)}"
    )

    diffs: list[str] = []
    if prev_files is not None and curr_files is not None:
        for p in added:
            new_lines = curr_files.get(p, "").splitlines(keepends=True)
            diffs.append("".join(difflib.unified_diff(
                [], new_lines, fromfile=f"a/{p}", tofile=f"b/{p}", lineterm=""
            )) or f"--- /dev/null\n+++ b/{p}\n")
        for p in removed:
            old_lines = prev_files.get(p, "").splitlines(keepends=True)
            diffs.append("".join(difflib.unified_diff(
                old_lines, [], fromfile=f"a/{p}", tofile=f"b/{p}", lineterm=""
            )))
        for p in changed:
            old_lines = prev_files.get(p, "").splitlines(keepends=True)
            new_lines = curr_files.get(p, "").splitlines(keepends=True)
            diffs.append("".join(difflib.unified_diff(
                old_lines, new_lines, fromfile=f"a/{p}", tofile=f"b/{p}", lineterm=""
            )))
    else:
        # 退化：只列 path 清单
        if added:
            diffs.append("# 新增\n" + "\n".join(f"+ {p}" for p in added) + "\n")
        if changed:
            diffs.append("# 修改\n" + "\n".join(f"~ {p}" for p in changed) + "\n")
        if removed:
            diffs.append("# 删除\n" + "\n".join(f"- {p}" for p in removed) + "\n")

    return "".join(diffs), summary


def create_code_revision(
    task_id: str,
    *,
    src_dir: Path,
    trigger: str = "generator",
    round_no: int | None = None,
) -> CodeRevision:
    """从 ``src_dir`` 扫描生成 manifest，并相对前一版本生成 diff，落库。

    ``src_dir`` 通常是 ``artifacts/<task>/src``。
    """
    manifest = build_files_manifest(src_dir)
    file_count = len(manifest)
    total_bytes = sum(int(v.get("size", 0)) for v in manifest.values())

    # 先取前一版（如有）的 manifest 用于 diff
    prev = get_latest_code_revision(task_id)
    prev_manifest = prev.files_manifest if prev else None

    # 收集本次所有文件文本（小项目可控；二进制按 utf-8 errors=replace 容错）
    curr_files: dict[str, str] = {}
    for rel in manifest.keys():
        try:
            curr_files[rel] = (src_dir / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            curr_files[rel] = ""
    # 没有 prev_files 时，diff 仅展示新增条目（unified diff 形式）
    diff_unified, summary = _render_diff(
        prev_manifest, manifest, prev_files=None, curr_files=curr_files,
    )

    with session_scope() as s:
        last_ver_stmt = (
            select(CodeRevision.version)
            .where(CodeRevision.task_id == task_id)
            .order_by(CodeRevision.version.desc())
            .limit(1)
        )
        last_ver = s.exec(last_ver_stmt).first()
        next_ver = (last_ver + 1) if last_ver is not None else 1

        rev = CodeRevision(
            task_id=task_id,
            version=next_ver,
            trigger=trigger,
            round_no=round_no,
            file_count=file_count,
            total_bytes=total_bytes,
            files_manifest=manifest,
            diff_unified=diff_unified,
            summary=summary,
        )
        s.add(rev)
        s.flush()
        s.refresh(rev)
        return rev


def list_code_revisions(task_id: str) -> list[CodeRevision]:
    """列出 task 的所有 CodeRevision，按 version 升序。"""
    with session_scope() as s:
        stmt = (
            select(CodeRevision)
            .where(CodeRevision.task_id == task_id)
            .order_by(CodeRevision.version.asc())
        )
        return list(s.exec(stmt).all())


def get_code_revision(task_id: str, version: int) -> CodeRevision | None:
    with session_scope() as s:
        stmt = (
            select(CodeRevision)
            .where(CodeRevision.task_id == task_id, CodeRevision.version == version)
        )
        return s.exec(stmt).first()


def get_latest_code_revision(task_id: str) -> CodeRevision | None:
    with session_scope() as s:
        stmt = (
            select(CodeRevision)
            .where(CodeRevision.task_id == task_id)
            .order_by(CodeRevision.version.desc())
            .limit(1)
        )
        return s.exec(stmt).first()


__all__ = [
    "OwnershipViolation",
    "create_task",
    "get_task",
    "list_tasks",
    "update_task_gate",
    "finalize_task",
    "set_task_reviewing",
    "set_clarification_questions",
    "set_clarification_answer",
    "append_event",
    "list_events",
    "append_message",
    "write_artifact",
    "list_artifacts",
    "read_artifact",
    "artifact_hashes",
    "create_spec_revision",
    "get_latest_spec_revision",
    "get_spec_revision",
    "list_spec_revisions",
    "submit_spec_feedback",
    "approve_spec_revision",
    # P3: 代码版本
    "build_files_manifest",
    "create_code_revision",
    "list_code_revisions",
    "get_code_revision",
    "get_latest_code_revision",
]
