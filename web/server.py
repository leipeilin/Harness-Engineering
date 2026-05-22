"""Harness Engineering Web Server — FastAPI 后端服务

提供 REST API + SSE 实时推送，供前端 UI 调用。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncGenerator

# 将 src 目录加入 Python 路径
_repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_repo_root / "src"))

# 加载 .env.local
_env_file = _repo_root / ".env.local"
if _env_file.exists():
    for _raw in _env_file.read_text(encoding="utf-8").splitlines():
        _line = _raw.strip()
        if not _line or _line.startswith("#"):
            continue
        if _line.startswith("export "):
            _line = _line[len("export "):]
        if "=" not in _line:
            continue
        _k, _, _v = _line.partition("=")
        _k = _k.strip()
        _v = _v.strip().strip('"').strip("'")
        if _k and _k not in os.environ:
            os.environ[_k] = _v

from fastapi import FastAPI, HTTPException, BackgroundTasks, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from harness.storage import repo
from harness.storage.db import init_db, session_scope
from harness.storage.models import LLMCall
from harness.contracts.states import TERMINAL_TASK_STATUSES, TaskStatus
from sqlmodel import select

# 初始化数据库
init_db()

app = FastAPI(
    title="Harness Engineering API",
    description="9-Gate 多 Agent 代码工程平台 Web API",
    version="1.0.0",
)

# 从环境变量读取允许的来源，默认仅允许本地开发地址
_cors_origins = os.environ.get(
    "CORS_ALLOW_ORIGINS", "http://localhost:8080,http://127.0.0.1:8080"
).split(",")

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 挂载静态文件
_static_dir = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")

# 任务运行状态追踪（task_id -> status）
_running_tasks: dict[str, str] = {}
# SSE 订阅者（task_id -> list of queues）
_sse_subscribers: dict[str, list[asyncio.Queue]] = {}


# ─────────────────────────────────────────────────────────────
# Pydantic 模型
# ─────────────────────────────────────────────────────────────
class TaskSubmitRequest(BaseModel):
    requirement: str


class ClarifyRequest(BaseModel):
    answer: str


class RetryRequest(BaseModel):
    feedback: str = ""  # 可选：用户补充反馈，注入下次运行


class TaskResponse(BaseModel):
    id: str
    title: str
    status: str
    current_gate: str
    created_at: str
    updated_at: str
    cost_used_usd: float
    budget_usd: float
    requirement: str = ""  # 用户原始需求
    clarification_answer: str | None = None  # 用户提交的澄清答复
    clarification_questions: list[str] | None = None  # CLARIFYING 状态时非空
    # Phase 2h：失败信息（仅在 FAILED / RECOVERABLE_FAILED 状态时填充）
    failure_reason: str | None = None
    failure_category: str | None = None  # TRANSIENT | EXHAUSTED | FATAL
    is_recoverable: bool = False  # status == RECOVERABLE_FAILED 时为 true
    auto_retry_attempts: int = 0  # 已发生的自动重试次数
    # Phase 2i：面向用户的失败摘要（仅 FAILED / RECOVERABLE_FAILED 时非空）
    failure_summary: dict[str, Any] | None = None


class EventResponse(BaseModel):
    id: int | None
    seq: int
    kind: str
    gate: str | None
    agent: str | None
    payload: dict[str, Any]
    created_at: str


class ArtifactResponse(BaseModel):
    path: str
    owner_agent: str
    size_bytes: int
    hash: str
    created_at: str


class LLMCallResponse(BaseModel):
    id: int | None
    agent: str
    gate: str | None
    model: str
    tokens_in: int
    tokens_out: int
    usd: float
    cache_hit: bool
    status: str
    duration_ms: int
    created_at: str


def _fmt_dt(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return dt.isoformat(timespec="seconds")


def _extract_failure_info(task_id: str) -> tuple[str | None, str | None, int, dict[str, Any] | None]:
    """从任务事件中抽取最近一次失败原因、分类、重试次数与失败摘要。

    返回 (failure_reason, failure_category, auto_retry_attempts, failure_summary)。
    failure_summary 是面向用户的聚合字段集，包含 user_message / failed_gate /
    failed_agent / business_stage / agent_verdict / agent_reason / debugger_root_cause /
    debugger_suggestion。使用 task_final.payload 中由 _build_failure_summary 预先计
    算好的字段；若任务是老版本 (在 Phase 2i 之前创建的) 则该字段为 None。
    """
    failure_reason: str | None = None
    failure_category: str | None = None
    failure_summary: dict[str, Any] | None = None
    retry_attempts = 0
    # 该列表与 _build_failure_summary 产出字段保持一致
    _SUMMARY_KEYS = (
        "user_message",
        "failed_gate",
        "failed_agent",
        "business_stage",
        "agent_verdict",
        "agent_reason",
        "debugger_root_cause",
        "debugger_suggestion",
    )
    try:
        events = repo.list_events(task_id)
    except Exception:
        return failure_reason, failure_category, retry_attempts, failure_summary
    # 倒序扫描，取最后一条 task_final
    for ev in reversed(events):
        if ev.kind == "task_final" and isinstance(ev.payload, dict):
            failure_reason = ev.payload.get("reason")
            failure_category = ev.payload.get("category")
            picked = {k: ev.payload.get(k) for k in _SUMMARY_KEYS if k in ev.payload}
            if picked:
                failure_summary = picked
            break
    # Bug2 修复：以最近一次 task_retry（用户手动重试）为切片边界，
    # 只统计**当前这一轮**重试中发生的自动重试次数。否则每次手动重试
    # 都会把历史轮次的 auto_retry_scheduled 事件累加进来，导致前端
    # "已自动重试 N 次"每次手动重试涨 max_attempts（默认 3）。
    last_retry_seq = -1
    for ev in events:
        if ev.kind == "task_retry":
            # 取最大 seq 作为当前一轮的起点
            ev_seq = getattr(ev, "seq", None)
            if isinstance(ev_seq, int) and ev_seq > last_retry_seq:
                last_retry_seq = ev_seq
    # 累加自动重试计数（仅统计 last_retry_seq 之后的）
    for ev in events:
        if ev.kind != "auto_retry_scheduled":
            continue
        ev_seq = getattr(ev, "seq", None)
        if last_retry_seq >= 0 and isinstance(ev_seq, int) and ev_seq <= last_retry_seq:
            continue
        retry_attempts += 1
    return failure_reason, failure_category, retry_attempts, failure_summary


def _task_to_resp(t) -> TaskResponse:
    # 解析 clarification_questions JSON 字段
    questions: list[str] | None = None
    if t.clarification_questions:
        try:
            payload = json.loads(t.clarification_questions)
            questions = payload.get("questions") if isinstance(payload, dict) else None
        except Exception:
            pass
    # 失败信息（仅在需要时抽取，避免热路径浪费）
    failure_reason: str | None = None
    failure_category: str | None = None
    retry_attempts = 0
    failure_summary: dict[str, Any] | None = None
    if t.status in (TaskStatus.FAILED.value, TaskStatus.RECOVERABLE_FAILED.value):
        (
            failure_reason,
            failure_category,
            retry_attempts,
            failure_summary,
        ) = _extract_failure_info(t.id)
    return TaskResponse(
        id=t.id,
        title=t.title or "",
        status=t.status,
        current_gate=t.current_gate,
        created_at=_fmt_dt(t.created_at),
        updated_at=_fmt_dt(t.updated_at),
        cost_used_usd=float(t.cost_used_usd or 0),
        budget_usd=float(t.budget_usd or 0),
        requirement=t.requirement or "",
        clarification_answer=t.clarification_answer,
        clarification_questions=questions,
        failure_reason=failure_reason,
        failure_category=failure_category,
        is_recoverable=(t.status == TaskStatus.RECOVERABLE_FAILED.value),
        auto_retry_attempts=retry_attempts,
        failure_summary=failure_summary,
    )


# ─────────────────────────────────────────────────────────────
# 路由
# ─────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
async def index():
    """返回前端 SPA 页面。"""
    html_file = _static_dir / "index.html"
    if html_file.exists():
        return HTMLResponse(content=html_file.read_text(encoding="utf-8"))
    return HTMLResponse(content="<h1>Harness Engineering</h1><p>Static files not found.</p>")


@app.get("/api/health")
async def health():
    """健康检查。"""
    return {"status": "ok", "service": "harness-engineering-web"}


@app.get("/api/tasks", response_model=list[TaskResponse])
async def list_tasks():
    """列出所有任务。"""
    tasks = repo.list_tasks()
    return [_task_to_resp(t) for t in tasks]


@app.get("/api/tasks/{task_id}", response_model=TaskResponse)
async def get_task(task_id: str):
    """获取单个任务详情。"""
    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    return _task_to_resp(task)


@app.post("/api/tasks", response_model=dict)
async def submit_task(req: TaskSubmitRequest, background_tasks: BackgroundTasks):
    """提交新任务（同步创建任务记录，异步后台执行流水线）。"""
    if not req.requirement.strip():
        raise HTTPException(status_code=400, detail="需求内容不能为空")

    # 同步创建任务记录，立即获得 task_id（前端可立刻订阅 SSE）
    task_id = _create_task_record(req.requirement)

    # 写入临时文件，后台执行流水线
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".txt", delete=False, encoding="utf-8"
    ) as f:
        f.write(req.requirement)
        tmp_path = f.name

    background_tasks.add_task(_run_task_background, tmp_path, task_id)
    return {"message": "任务已提交，正在后台运行", "status": "submitted", "task_id": task_id}


@app.post("/api/tasks/{task_id}/clarify", response_model=dict)
async def clarify_task(task_id: str, req: ClarifyRequest, background_tasks: BackgroundTasks):
    """提交用户澄清答复，恢复 CLARIFYING 状态的任务继续执行。"""
    if not req.answer.strip():
        raise HTTPException(status_code=400, detail="澄清答复不能为空")

    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    if task.status != TaskStatus.CLARIFYING:
        raise HTTPException(
            status_code=400,
            detail=f"任务当前状态为 {task.status}，不是 CLARIFYING，无需澄清",
        )

    background_tasks.add_task(_resume_after_clarification, task_id, req.answer)
    return {"message": "澄清答复已收到，任务正在恢复执行", "status": "resuming"}


def _create_task_record(requirement: str) -> str:
    """同步创建任务记录，返回 task_id（在主线程中执行，不阻塞事件循环）。"""
    from harness.orchestrator import Orchestrator
    orch = Orchestrator()
    orch._ensure_loaded()
    task_id = orch.submit(requirement)
    return task_id


async def _broadcast_terminal_status(task_id: str) -> None:
    """统一推送任务终态或中间暂停态。

    统一处理 4 种状态：
    - CLARIFYING → 推送 status 消息，前端划到澄清面板
    - REVIEWING  → 推送 status 消息，前端划到审阅面板
    - FAILED     → 推送 error 消息并携带原因
    - 其他 (DONE) → 推送 done 消息
    """
    task = repo.get_task(task_id)
    if task is None:
        await _broadcast_sse(task_id, {"type": "error", "message": "任务不存在"})
        return
    if task.status == TaskStatus.CLARIFYING:
        await _broadcast_sse(task_id, {
            "type": "status",
            "status": "CLARIFYING",
            "current_gate": task.current_gate,
        })
    elif task.status == TaskStatus.REVIEWING:
        await _broadcast_sse(task_id, {
            "type": "status",
            "status": "REVIEWING",
            "current_gate": task.current_gate,
        })
    elif task.status == TaskStatus.FAILED:
        await _broadcast_sse(task_id, {
            "type": "error",
            "message": f"任务执行失败（{task.current_gate}）",
        })
    elif task.status == TaskStatus.RECOVERABLE_FAILED:
        # 失败但可重试：向前端推送 status，以便切换到重试面板
        await _broadcast_sse(task_id, {
            "type": "status",
            "status": "RECOVERABLE_FAILED",
            "current_gate": task.current_gate,
        })
    else:
        await _broadcast_sse(task_id, {"type": "done", "task_id": task_id})


async def _run_task_background(tmp_path: str, task_id: str):
    """后台异步运行任务（task_id 已由 submit_task 同步创建）。"""
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(None, _run_orchestrator, tmp_path, task_id)
        # 统一使用 _broadcast_terminal_status 处理所有状态
        await _broadcast_terminal_status(task_id)
    except Exception as e:
        await _broadcast_sse(task_id, {"type": "error", "message": str(e)})
    finally:
        try:
            Path(tmp_path).unlink(missing_ok=True)
        except Exception:
            pass
        _running_tasks.pop(task_id, None)
        if task_id in _sse_subscribers and not _sse_subscribers[task_id]:
            del _sse_subscribers[task_id]


async def _resume_after_clarification(task_id: str, answer: str):
    """后台异步恢复 CLARIFYING 任务。"""
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(None, _do_resume_clarification, task_id, answer)
        # 检查任务最终状态：分别处理 CLARIFYING/REVIEWING/RUNNING/DONE/FAILED
        await _broadcast_terminal_status(task_id)
    except Exception as e:
        await _broadcast_sse(task_id, {"type": "error", "message": str(e)})
    finally:
        _running_tasks.pop(task_id, None)
        if task_id in _sse_subscribers and not _sse_subscribers[task_id]:
            del _sse_subscribers[task_id]


def _do_resume_clarification(task_id: str, answer: str) -> None:
    """同步执行澄清恢复（在线程池中运行）。"""
    from harness.orchestrator import Orchestrator

    orch = Orchestrator()
    # 使用 _ensure_loaded 而非 bootstrap()：
    # bootstrap() 会执行 run_lint，耗时较长，可能导致前端请求超时
    # 澄清恢复场景下契约已在首次提交时校验过，无需重复 lint
    orch._ensure_loaded()
    _running_tasks[task_id] = "running"
    try:
        orch.resume_after_clarification(task_id, answer)
        _running_tasks[task_id] = "done"
    except Exception:
        _running_tasks[task_id] = "failed"
        raise


def _run_orchestrator(tmp_path: str, task_id: str) -> None:
    """同步运行 Orchestrator（在线程池中执行，task_id 已预先创建）。"""
    from harness.orchestrator import Orchestrator

    orch = Orchestrator()
    orch.bootstrap()
    _running_tasks[task_id] = "running"
    try:
        orch.run_to_end(task_id)
        _running_tasks[task_id] = "done"
    except Exception:
        _running_tasks[task_id] = "failed"
        raise
    finally:
        try:
            Path(tmp_path).unlink(missing_ok=True)
        except Exception:
            pass


@app.get("/api/tasks/{task_id}/events", response_model=list[EventResponse])
async def get_task_events(task_id: str, kind: str | None = None, tail: int = 0):
    """获取任务事件列表。"""
    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")

    events = repo.list_events(task_id)
    if kind:
        wanted = {k.strip() for k in kind.split(",") if k.strip()}
        events = [e for e in events if e.kind in wanted]
    if tail > 0:
        events = events[-tail:]

    return [
        EventResponse(
            id=e.id,
            seq=e.seq,
            kind=e.kind,
            gate=e.gate,
            agent=e.agent,
            payload=e.payload or {},
            created_at=_fmt_dt(e.created_at),
        )
        for e in events
    ]


@app.get("/api/tasks/{task_id}/artifacts", response_model=list[ArtifactResponse])
async def get_task_artifacts(task_id: str):
    """获取任务产物列表。"""
    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")

    arts = repo.list_artifacts(task_id)
    return [
        ArtifactResponse(
            path=a.path,
            owner_agent=a.owner_agent,
            size_bytes=a.size_bytes,
            hash=a.hash,
            created_at=_fmt_dt(a.created_at),
        )
        for a in arts
    ]


@app.get("/api/tasks/{task_id}/artifacts/{artifact_path:path}")
async def get_artifact_content(task_id: str, artifact_path: str):
    """获取 artifact 文件内容。"""
    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    try:
        content = repo.read_artifact(task_id, artifact_path)
        return {"content": content.decode("utf-8", errors="replace")}
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"产物 {artifact_path} 不存在")


@app.get("/api/tasks/{task_id}/llm-calls", response_model=list[LLMCallResponse])
async def get_task_llm_calls(task_id: str):
    """获取任务 LLM 调用记录。"""
    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")

    with session_scope() as s:
        stmt = select(LLMCall).where(LLMCall.task_id == task_id).order_by(LLMCall.id.asc())
        calls = list(s.exec(stmt).all())

    return [
        LLMCallResponse(
            id=c.id,
            agent=c.agent,
            gate=c.gate,
            model=c.model,
            tokens_in=c.tokens_in,
            tokens_out=c.tokens_out,
            usd=c.usd,
            cache_hit=c.cache_hit,
            status=c.status,
            duration_ms=c.duration_ms,
            created_at=_fmt_dt(c.created_at),
        )
        for c in calls
    ]


@app.get("/api/tasks/{task_id}/stream")
async def task_stream(task_id: str):
    """SSE 实时推送任务事件流。"""
    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")

    queue: asyncio.Queue = asyncio.Queue()
    if task_id not in _sse_subscribers:
        _sse_subscribers[task_id] = []
    _sse_subscribers[task_id].append(queue)

    async def event_generator() -> AsyncGenerator[str, None]:
        # 先推送当前已有的事件
        events = repo.list_events(task_id)
        last_seq = 0
        for e in events:
            data = json.dumps({
                "type": "event",
                "seq": e.seq,
                "kind": e.kind,
                "gate": e.gate,
                "agent": e.agent,
                "payload": e.payload,
                "created_at": _fmt_dt(e.created_at),
            }, ensure_ascii=False)
            yield f"data: {data}\n\n"
            if e.seq > last_seq:
                last_seq = e.seq

        # 推送当前任务状态
        t = repo.get_task(task_id)
        last_status = None
        last_gate = None
        if t:
            last_status = t.status
            last_gate = t.current_gate
            status_data = json.dumps({
                "type": "status",
                "status": t.status,
                "current_gate": t.current_gate,
            }, ensure_ascii=False)
            yield f"data: {status_data}\n\n"

        # 如果任务已完成，直接结束
        if t and t.status in TERMINAL_TASK_STATUSES:
            _sse_subscribers.get(task_id, []).remove(queue)
            return

        # 主循环：双通道驱动
        # ① 等待 push 队列中的主动消息（_broadcast_sse 推送的状态/done/error）
        # ② 每秒 polling DB，主动捞 last_seq 之后的新事件 + 探测 status 变化
        # 这样即使 orchestrator 在同步线程里写 append_event 没有走 SSE 队列，
        # 前端也能在 ~1s 内收到事件，避免长时间卡死在旧视图。
        POLL_INTERVAL = 1.0
        IDLE_TIMEOUT = 30.0  # 多久没收到任何东西就发一次 ping
        last_activity = asyncio.get_event_loop().time()
        try:
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=POLL_INTERVAL)
                    yield f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
                    last_activity = asyncio.get_event_loop().time()
                    if msg.get("type") in ("done", "error"):
                        break
                    continue
                except asyncio.TimeoutError:
                    pass

                # —— polling 路径 ——
                new_events = repo.list_events(task_id)
                pushed_any = False
                for e in new_events:
                    if e.seq <= last_seq:
                        continue
                    data = json.dumps({
                        "type": "event",
                        "seq": e.seq,
                        "kind": e.kind,
                        "gate": e.gate,
                        "agent": e.agent,
                        "payload": e.payload,
                        "created_at": _fmt_dt(e.created_at),
                    }, ensure_ascii=False)
                    yield f"data: {data}\n\n"
                    last_seq = e.seq
                    pushed_any = True

                # 检查任务状态变化
                cur_t = repo.get_task(task_id)
                if cur_t is not None and (
                    cur_t.status != last_status or cur_t.current_gate != last_gate
                ):
                    last_status = cur_t.status
                    last_gate = cur_t.current_gate
                    status_data = json.dumps({
                        "type": "status",
                        "status": cur_t.status,
                        "current_gate": cur_t.current_gate,
                    }, ensure_ascii=False)
                    yield f"data: {status_data}\n\n"
                    pushed_any = True

                # 终态检测：DONE/FAILED 直接结束流
                if cur_t is not None and cur_t.status in TERMINAL_TASK_STATUSES:
                    yield f"data: {json.dumps({'type': 'done', 'task_id': task_id}, ensure_ascii=False)}\n\n"
                    break

                if pushed_any:
                    last_activity = asyncio.get_event_loop().time()

                # idle 心跳
                if asyncio.get_event_loop().time() - last_activity >= IDLE_TIMEOUT:
                    yield "data: {\"type\": \"ping\"}\n\n"
                    last_activity = asyncio.get_event_loop().time()
        finally:
            subs = _sse_subscribers.get(task_id, [])
            if queue in subs:
                subs.remove(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


async def _broadcast_sse(task_id: str, message: dict):
    """向所有订阅者广播 SSE 消息。"""
    subs = _sse_subscribers.get(task_id, [])
    for q in subs:
        await q.put(message)


@app.get("/api/stats")
async def get_stats():
    """获取全局统计信息。"""
    tasks = repo.list_tasks()
    total = len(tasks)
    done = sum(1 for t in tasks if t.status == TaskStatus.DONE)
    failed = sum(1 for t in tasks if t.status == TaskStatus.FAILED)
    running = sum(1 for t in tasks if t.status == TaskStatus.RUNNING)
    total_cost = sum(float(t.cost_used_usd or 0) for t in tasks)

    return {
        "total_tasks": total,
        "done": done,
        "failed": failed,
        "running": running,
        "total_cost_usd": round(total_cost, 4),
    }


# ─────────────────────────────────────────────────────────────
# Spec 审阅 & 历史版本管理 API
# ─────────────────────────────────────────────────────────────
class SpecFeedbackRequest(BaseModel):
    feedback: str


class SpecRevisionResponse(BaseModel):
    id: int | None
    task_id: str
    version: int
    status: str
    feedback: str | None
    spec_content: str
    interfaces_content: str
    feasibility_content: str
    impl_plan_content: str = ""
    created_at: str


def _rev_to_resp(rev) -> SpecRevisionResponse:
    """把 SpecRevision ORM 转 API 响应。

    **文件系统兜底**：若 DB 中某个 *_content 字段为空但对应的 artifact
    文件存在（例如：模型加新列后、_migrate 真正生效前那一小段时间生成的
    revision，会出现"文件已写、DB 列为空"的边缘态），则透明回读文件。
    同时**异步回填到 DB**——下次访问直接走 DB 路径，避免每次请求都读盘。

    设计取舍：
    - 仅对最新版（latest）做兜底：artifacts 目录会被 rewind / G3 清理覆盖，
      历史版本的 impl_plan.md 一旦被覆盖就无法恢复，强行回填会污染数据
    - 失败时静默降级（返回空字符串）：保证 API 不因文件读异常 500
    """
    impl_plan = getattr(rev, "impl_plan_content", "") or ""

    # 兜底：仅当 impl_plan_content 缺失时尝试从 artifacts 读
    if not impl_plan:
        impl_plan = _try_load_artifact_for_rev(rev, "impl_plan.md")
        if impl_plan:
            _try_backfill_rev_field(rev, "impl_plan_content", impl_plan)

    return SpecRevisionResponse(
        id=rev.id,
        task_id=rev.task_id,
        version=rev.version,
        status=rev.status,
        feedback=rev.feedback,
        spec_content=rev.spec_content,
        interfaces_content=rev.interfaces_content,
        feasibility_content=rev.feasibility_content,
        impl_plan_content=impl_plan,
        created_at=_fmt_dt(rev.created_at),
    )


def _try_load_artifact_for_rev(rev, rel_path: str) -> str:
    """尝试从 artifacts 目录读取该 revision 对应版本的文件内容。

    - 仅对**最新版本**做回读：因为 artifacts 目录只保留当前 in-flight 的产物，
      历史版本（特别是被 rewind 覆盖过的）的文件系统快照已经丢失
    - 任何异常都静默吞掉，返回空字符串，让上层降级展示"暂未生成"占位
    """
    try:
        latest = repo.get_latest_spec_revision(rev.task_id)
        if latest is None or latest.version != rev.version:
            return ""
        data = repo.read_artifact(rev.task_id, rel_path)
        return data.decode("utf-8", errors="replace")
    except FileNotFoundError:
        return ""
    except Exception:
        # 路径错误 / 权限问题 / 编码问题等一律降级
        return ""


def _try_backfill_rev_field(rev, field: str, value: str) -> None:
    """把回读到的内容写回 DB 对应字段，下次请求直接命中 DB。

    幂等且非关键路径：失败不影响本次响应。
    """
    try:
        from harness.storage.db import session_scope
        from harness.storage.models import SpecRevision

        with session_scope() as s:
            row = s.get(SpecRevision, rev.id)
            if row is not None and not getattr(row, field, ""):
                setattr(row, field, value)
                s.add(row)
    except Exception as exc:
        import logging
        logging.getLogger("harness.web").warning(
            "回填 SpecRevision.%s 失败 (rev_id=%s): %s", field, rev.id, exc
        )


@app.get("/api/tasks/{task_id}/spec/current", response_model=SpecRevisionResponse)
async def get_current_spec(task_id: str):
    """获取任务当前最新版本的规格文档。"""
    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    rev = repo.get_latest_spec_revision(task_id)
    if rev is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 尚无规格文档")
    return _rev_to_resp(rev)


@app.get("/api/tasks/{task_id}/spec/revisions", response_model=list[SpecRevisionResponse])
async def list_spec_revisions(task_id: str):
    """获取任务所有历史版本的规格文档列表。"""
    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    revisions = repo.list_spec_revisions(task_id)
    return [_rev_to_resp(r) for r in revisions]


@app.get("/api/tasks/{task_id}/spec/revisions/{version}", response_model=SpecRevisionResponse)
async def get_spec_revision(task_id: str, version: int):
    """获取任务指定版本的规格文档。"""
    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    rev = repo.get_spec_revision(task_id, version)
    if rev is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 的版本 {version} 不存在")
    return _rev_to_resp(rev)


@app.post("/api/tasks/{task_id}/spec/feedback", response_model=dict)
async def submit_spec_feedback(task_id: str, req: SpecFeedbackRequest, background_tasks: BackgroundTasks):
    """用户对规格文档提交修改意见，Architect 将根据反馈重新生成。"""
    if not req.feedback.strip():
        raise HTTPException(status_code=400, detail="反馈内容不能为空")

    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    if task.status != TaskStatus.REVIEWING:
        raise HTTPException(
            status_code=400,
            detail=f"任务当前状态为 {task.status}，不是 REVIEWING，无法提交反馈",
        )

    background_tasks.add_task(_resume_after_spec_review, task_id, False, req.feedback)
    return {"message": "反馈已收到，Architect 正在根据意见修订规格文档", "status": "revising"}


@app.post("/api/tasks/{task_id}/spec/approve", response_model=dict)
async def approve_spec(task_id: str, background_tasks: BackgroundTasks):
    """用户确认规格文档通过审阅，流水线继续推进。"""
    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    if task.status != TaskStatus.REVIEWING:
        raise HTTPException(
            status_code=400,
            detail=f"任务当前状态为 {task.status}，不是 REVIEWING，无法审批",
        )

    background_tasks.add_task(_resume_after_spec_review, task_id, True, "")
    return {"message": "规格文档已通过审阅，流水线继续推进", "status": "approved"}


# ─────────────────────────────────────────────────────────────
# 失败恢复（Phase 2h）：从 RECOVERABLE_FAILED 重试 / 放弃
# ─────────────────────────────────────────────────────────────
@app.post("/api/tasks/{task_id}/retry", response_model=dict)
async def retry_recoverable_task(task_id: str, req: RetryRequest, background_tasks: BackgroundTasks):
    """从 RECOVERABLE_FAILED 状态重新驱动任务执行。

    幂等性：仅当 ``task.status == RECOVERABLE_FAILED`` 时受理；其它状态返回 409。
    """
    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    if task.status != TaskStatus.RECOVERABLE_FAILED:
        raise HTTPException(
            status_code=409,
            detail=f"任务当前状态为 {task.status}，不是 RECOVERABLE_FAILED",
        )

    feedback = (req.feedback or "").strip()
    background_tasks.add_task(_retry_recoverable_task, task_id, feedback)
    return {
        "message": "重试请求已收到，任务正在恢复执行",
        "status": "resuming",
        "from_gate": task.current_gate,
    }


@app.post("/api/tasks/{task_id}/abandon", response_model=dict)
async def abandon_recoverable_task(task_id: str):
    """用户放弃 RECOVERABLE_FAILED 任务，转入 FAILED 终态。"""
    task = repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    if task.status != TaskStatus.RECOVERABLE_FAILED:
        raise HTTPException(
            status_code=409,
            detail=f"任务当前状态为 {task.status}，不是 RECOVERABLE_FAILED",
        )
    from harness.orchestrator import Orchestrator
    orch = Orchestrator()
    orch._ensure_loaded()
    try:
        orch.abandon_task(task_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    # 同步推送终态
    await _broadcast_sse(task_id, {
        "type": "error",
        "message": "任务已被用户放弃",
    })
    return {"message": "任务已放弃", "status": "FAILED"}


async def _retry_recoverable_task(task_id: str, feedback: str):
    """后台异步执行 retry_task。"""
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(None, _do_retry_recoverable, task_id, feedback)
        await _broadcast_terminal_status(task_id)
    except Exception as e:
        await _broadcast_sse(task_id, {"type": "error", "message": str(e)})
    finally:
        _running_tasks.pop(task_id, None)
        if task_id in _sse_subscribers and not _sse_subscribers[task_id]:
            del _sse_subscribers[task_id]


def _do_retry_recoverable(task_id: str, feedback: str) -> None:
    """同步执行 RECOVERABLE_FAILED → RUNNING 重试（在线程池中运行）。"""
    from harness.orchestrator import Orchestrator

    orch = Orchestrator()
    orch._ensure_loaded()
    _running_tasks[task_id] = "running"
    try:
        orch.retry_task(task_id, feedback=feedback)
        _running_tasks[task_id] = "done"
    except Exception:
        _running_tasks[task_id] = "failed"
        raise


async def _resume_after_spec_review(task_id: str, approved: bool, feedback: str):
    """后台异步恢复 REVIEWING 任务。"""
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(
            None, _do_resume_spec_review, task_id, approved, feedback
        )
        # 统一使用 _broadcast_terminal_status 处理所有状态
        await _broadcast_terminal_status(task_id)
    except Exception as e:
        await _broadcast_sse(task_id, {"type": "error", "message": str(e)})
    finally:
        _running_tasks.pop(task_id, None)
        if task_id in _sse_subscribers and not _sse_subscribers[task_id]:
            del _sse_subscribers[task_id]


def _do_resume_spec_review(task_id: str, approved: bool, feedback: str) -> None:
    """同步执行 spec 审阅恢复（在线程池中运行）。"""
    from harness.orchestrator import Orchestrator

    orch = Orchestrator()
    orch._ensure_loaded()
    _running_tasks[task_id] = "running"
    try:
        orch.resume_after_spec_review(task_id, approved=approved, feedback=feedback)
        _running_tasks[task_id] = "done"
    except Exception:
        _running_tasks[task_id] = "failed"
        raise


# ── Phase 3：patch_set 查询接口 ────────────────────────────
# 这些接口暴露 Generator 在每一轮（首次生成 + 历次 rewind 重生成）写入的
# patch_sets/round_NNN.json 与 patch_set_latest.json，供前端 diff2html 渲染。
def _patch_sets_dir(task_id: str) -> Path:
    """返回 ``artifacts/<task_id>/patch_sets/`` 绝对路径（不保证存在）。"""
    root = os.environ.get("HARNESS_ARTIFACTS_ROOT") or "./artifacts"
    return Path(root) / task_id / "patch_sets"


def _read_patch_set_file(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _patch_set_summary(ps: dict) -> dict:
    """从完整 patch_set 中抽出"列表展示用"的精简摘要（不含 diff 文本）。"""
    files = ps.get("files") or []
    return {
        "round": ps.get("round"),
        "is_rewind": ps.get("is_rewind", False),
        "generated_at": ps.get("generated_at", ""),
        "summary": ps.get("summary") or {},
        "response_to_debugger": ps.get("response_to_debugger", ""),
        "file_count": len(files),
        "files": [
            {
                "path": f.get("path", ""),
                "op": f.get("op", "modify"),
                "added": f.get("added", 0),
                "removed": f.get("removed", 0),
            }
            for f in files
        ],
    }


@app.get("/api/tasks/{task_id}/patch-sets", response_model=list[dict])
async def list_patch_sets(task_id: str):
    """返回任务全部 patch 轮次的精简摘要（不含 diff 文本，供列表展示）。"""
    if repo.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    d = _patch_sets_dir(task_id)
    if not d.is_dir():
        return []
    out: list[dict] = []
    for p in sorted(d.glob("round_*.json")):
        ps = _read_patch_set_file(p)
        if ps is None:
            continue
        out.append(_patch_set_summary(ps))
    out.sort(key=lambda x: int(x.get("round") or 0))
    return out


@app.get("/api/tasks/{task_id}/patch-sets/latest", response_model=dict)
async def get_latest_patch_set(task_id: str):
    """返回最新一轮的完整 patch_set（含每文件 unified diff）。"""
    if repo.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    root = os.environ.get("HARNESS_ARTIFACTS_ROOT") or "./artifacts"
    latest = Path(root) / task_id / "patch_set_latest.json"
    ps = _read_patch_set_file(latest)
    if ps is None:
        raise HTTPException(status_code=404, detail="尚无 patch_set（Generator 未跑过）")
    return ps


@app.get("/api/tasks/{task_id}/patch-sets/{round_no}", response_model=dict)
async def get_patch_set_by_round(task_id: str, round_no: int):
    """返回指定轮次的完整 patch_set（含每文件 unified diff）。"""
    if repo.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    if round_no < 1:
        raise HTTPException(status_code=400, detail="round 必须 ≥ 1")
    target = _patch_sets_dir(task_id) / f"round_{round_no:03d}.json"
    ps = _read_patch_set_file(target)
    if ps is None:
        raise HTTPException(status_code=404, detail=f"轮次 {round_no} 不存在")
    return ps


# ── P1：Sandbox runtime 查询接口 ───────────────────────────
# 任务跑完 G7_5_Sandbox 后会落 ``runtime.json`` + ``runtime_log.txt`` 到 task_dir。
# 前端 RuntimeCard 据此展示运行状态、preview_url、日志尾部等信息。
def _task_artifacts_dir(task_id: str) -> Path:
    root = os.environ.get("HARNESS_ARTIFACTS_ROOT") or "./artifacts"
    return Path(root) / task_id


@app.get("/api/tasks/{task_id}/runtime/latest", response_model=dict)
async def get_latest_runtime(task_id: str):
    """返回任务最近一次沙箱运行的结构化结果。

    ``runtime.json`` 不存在（任务尚未跑到 G7_5_Sandbox 或 sandbox.enabled=false 跳过）
    时返回 404，让前端走"尚无 runtime"占位态。
    """
    if repo.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    rt_path = _task_artifacts_dir(task_id) / "runtime.json"
    if not rt_path.is_file():
        raise HTTPException(status_code=404, detail="尚无 runtime（沙箱未运行过）")
    try:
        return json.loads(rt_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=500, detail=f"runtime.json 无法解析：{exc}") from exc


@app.get("/api/tasks/{task_id}/runtime/log", response_model=dict)
async def get_runtime_log(task_id: str, tail: int = 16384):
    """返回 ``runtime_log.txt`` 的尾部（默认 16KB）。

    P1 阶段不做 SSE 流式推送：runtime 启动+探活窗口本身就只有秒级，全文件返回足够；
    后续 P2 加 keep-alive 模式时再升级为 SSE。
    """
    if repo.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    log_path = _task_artifacts_dir(task_id) / "runtime_log.txt"
    if not log_path.is_file():
        raise HTTPException(status_code=404, detail="尚无 runtime_log.txt")
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"runtime_log.txt 读取失败：{exc}") from exc
    tail = max(1024, min(int(tail or 16384), 256 * 1024))
    if len(text) > tail:
        text = "# ...(head truncated)...\n" + text[-tail:]
    return {"task_id": task_id, "size": len(text), "content": text}


# ── P2：实时预览（keep-alive 沙箱 + 反向代理） ───────────────
# 设计要点：
# - 启动：调 facade.run_sandbox_for_task(keep_alive=True)，OK 后会话被 SessionManager 接管
# - 反代：把 /api/tasks/{tid}/preview/proxy/{path} 透传到 127.0.0.1:port
# - TTL+并发由 SessionManager 兜底（详见 src/harness/sandbox/session.py）

import httpx as _httpx
from harness.sandbox.session import get_session_manager as _get_sm
from harness.sandbox.facade import run_sandbox_for_task as _run_sandbox


@app.post("/api/tasks/{task_id}/preview/start", response_model=dict)
async def start_preview(task_id: str):
    """启动 keep-alive 沙箱，返回 ``preview_url`` / ``proxy_path``。

    阻塞调用：HTTP 类冷启动通常 1-30s，前端给出 loading 即可。
    """
    if repo.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    task_dir = _task_artifacts_dir(task_id)
    if not task_dir.is_dir():
        raise HTTPException(status_code=400, detail="任务尚未生成代码，无法预览")

    # 同 task 已有活跃会话则直接返回
    sm = _get_sm()
    existing = sm.get(task_id)
    if existing is not None:
        return {
            "task_id": task_id,
            "status": "already_running",
            "port": existing.port,
            "preview_url": existing.preview_url,
            "proxy_path": f"/api/tasks/{task_id}/preview/proxy/",
            "runtime_kind": existing.runtime_kind,
        }

    # 同步阻塞太重，丢线程池里跑（避免阻塞事件循环）
    report = await asyncio.to_thread(
        _run_sandbox,
        task_id=task_id,
        task_dir=task_dir,
        keep_alive=True,
    )

    if report.failure_class != "ok":
        return {
            "task_id": task_id,
            "status": "failed",
            "failure_class": report.failure_class,
            "error_message": report.error_message,
            "log_tail": report.log_tail,
            "runtime_kind": report.runtime_kind,
        }

    return {
        "task_id": task_id,
        "status": "running",
        "port": report.port,
        "preview_url": report.preview_url,
        "proxy_path": f"/api/tasks/{task_id}/preview/proxy/",
        "runtime_kind": report.runtime_kind,
    }


@app.post("/api/tasks/{task_id}/preview/stop", response_model=dict)
async def stop_preview(task_id: str):
    if repo.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    sm = _get_sm()
    stopped = sm.stop(task_id)
    return {"task_id": task_id, "stopped": stopped}


@app.get("/api/tasks/{task_id}/preview/status", response_model=dict)
async def preview_status(task_id: str):
    if repo.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    sm = _get_sm()
    sess = sm.get(task_id, touch=False)
    if sess is None:
        return {"task_id": task_id, "status": "stopped"}
    return {
        "task_id": task_id,
        "status": "running",
        "port": sess.port,
        "preview_url": sess.preview_url,
        "proxy_path": f"/api/tasks/{task_id}/preview/proxy/",
        "started_at": sess.started_at,
        "last_access_at": sess.last_access_at,
        "runtime_kind": sess.runtime_kind,
    }


# ── 反向代理 ────────────────────────────────────────────
# 把 /api/tasks/{tid}/preview/proxy/{path} → http://127.0.0.1:{port}/{path}
# 不做 WebSocket（P2 范围内静态/HTTP 即可，复杂 SPA 后续可升级）。

# 这些请求头是逐跳头，禁止透传给上游（HTTP/1.1 RFC 7230 §6.1）
_HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
}


async def _proxy_to_upstream(
    *,
    task_id: str,
    sub_path: str,
    request: Request,
) -> Response:
    sm = _get_sm()
    sess = sm.get(task_id)
    if sess is None:
        raise HTTPException(status_code=409, detail="预览会话未启动或已过期，请重新点击预览")

    upstream_url = f"http://127.0.0.1:{sess.port}/{sub_path}"
    if request.url.query:
        upstream_url = f"{upstream_url}?{request.url.query}"

    # 透传请求头（剔除逐跳头 + Host）
    fwd_headers = {
        k: v
        for k, v in request.headers.items()
        if k.lower() not in _HOP_BY_HOP
    }

    body = await request.body()
    method = request.method

    try:
        async with _httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            upstream = await client.request(
                method,
                upstream_url,
                content=body if body else None,
                headers=fwd_headers,
            )
    except _httpx.ConnectError:
        raise HTTPException(
            status_code=502,
            detail="预览会话上游不可达（进程可能已退出）",
        )
    except _httpx.ReadTimeout:
        raise HTTPException(status_code=504, detail="预览会话上游响应超时")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"预览代理失败：{exc}") from exc

    # 透传响应头（剔除逐跳头），保留 content-type / cache-control / location 等
    out_headers = {
        k: v
        for k, v in upstream.headers.items()
        if k.lower() not in _HOP_BY_HOP and k.lower() != "content-encoding"
    }
    # iframe 嵌入：移除阻挡同源嵌入的策略头
    for blocking in ("x-frame-options", "content-security-policy"):
        out_headers.pop(blocking, None)

    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=out_headers,
        media_type=upstream.headers.get("content-type"),
    )


@app.api_route(
    "/api/tasks/{task_id}/preview/proxy/{sub_path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"],
)
async def preview_proxy(task_id: str, sub_path: str, request: Request):
    return await _proxy_to_upstream(task_id=task_id, sub_path=sub_path, request=request)


@app.api_route(
    "/api/tasks/{task_id}/preview/proxy",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"],
)
async def preview_proxy_root(task_id: str, request: Request):
    """处理无尾斜杠的根路径（避免 308 重定向丢失会话头）。"""
    return await _proxy_to_upstream(task_id=task_id, sub_path="", request=request)


# ── P3：CodeRevision 时间轴 ─────────────────────────────
# 在 timeline 上呈现"代码版本快照"：每次 Generator 完成都新增一版。
# 暂不提供回滚 API（Phase 4 才做）。
def _coderev_to_dict(rev) -> dict:
    return {
        "id": rev.id,
        "task_id": rev.task_id,
        "version": rev.version,
        "trigger": rev.trigger,
        "round_no": rev.round_no,
        "file_count": rev.file_count,
        "total_bytes": rev.total_bytes,
        "summary": rev.summary,
        "created_at": rev.created_at.isoformat() if rev.created_at else None,
    }


@app.get("/api/tasks/{task_id}/code-revisions", response_model=list[dict])
async def list_code_revisions(task_id: str):
    if repo.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    revs = repo.list_code_revisions(task_id)
    return [_coderev_to_dict(r) for r in revs]


@app.get("/api/tasks/{task_id}/code-revisions/{version}", response_model=dict)
async def get_code_revision(task_id: str, version: int):
    if repo.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail=f"任务 {task_id} 不存在")
    rev = repo.get_code_revision(task_id, version)
    if rev is None:
        raise HTTPException(status_code=404, detail=f"code revision v{version} 不存在")
    d = _coderev_to_dict(rev)
    d["files_manifest"] = rev.files_manifest
    d["diff_unified"] = rev.diff_unified
    return d


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "web.server:app",
        host="0.0.0.0",
        port=8080,
        reload=True,
        reload_excludes=["artifacts/*", "var/*", "tmp/*", "test_output/*"],
    )
