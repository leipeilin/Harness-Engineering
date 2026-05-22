import type {
  Artifact,
  CodeRevisionDetail,
  CodeRevisionSummary,
  GlobalStats,
  LLMCall,
  PatchSet,
  PatchSetSummary,
  RuntimeReport,
  SSEMessage,
  SpecRevision,
  Task,
  TaskEvent,
} from "./types";

// 同源部署：dev 走 vite proxy，prod 走 FastAPI 自身
const API_BASE = "";

class HttpError extends Error {
  constructor(public status: number, public detail: string) {
    super(`HTTP ${status}: ${detail}`);
  }
}

async function http<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(API_BASE + path, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = await res.json();
      detail = data?.detail ?? detail;
    } catch {
      /* ignore */
    }
    throw new HttpError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

// ─────────────── REST API ───────────────
export const api = {
  health: () => http<{ status: string; service: string }>("/api/health"),

  listTasks: () => http<Task[]>("/api/tasks"),
  getTask: (id: string) => http<Task>(`/api/tasks/${id}`),
  submitTask: (requirement: string) =>
    http<{ message: string; status: string; task_id: string }>("/api/tasks", {
      method: "POST",
      body: JSON.stringify({ requirement }),
    }),
  clarify: (taskId: string, answer: string) =>
    http<{ message: string; status: string }>(`/api/tasks/${taskId}/clarify`, {
      method: "POST",
      body: JSON.stringify({ answer }),
    }),

  listEvents: (taskId: string, opts?: { kind?: string; tail?: number }) => {
    const q = new URLSearchParams();
    if (opts?.kind) q.set("kind", opts.kind);
    if (opts?.tail) q.set("tail", String(opts.tail));
    const qs = q.toString();
    return http<TaskEvent[]>(`/api/tasks/${taskId}/events${qs ? "?" + qs : ""}`);
  },

  listArtifacts: (taskId: string) =>
    http<Artifact[]>(`/api/tasks/${taskId}/artifacts`),

  getArtifactContent: (taskId: string, path: string) =>
    http<{ content: string }>(
      `/api/tasks/${taskId}/artifacts/${encodeURIComponent(path)
        .replace(/%2F/g, "/")}`,
    ),

  listLLMCalls: (taskId: string) =>
    http<LLMCall[]>(`/api/tasks/${taskId}/llm-calls`),

  stats: () => http<GlobalStats>("/api/stats"),

  // Spec 审阅 / 历史版本
  getCurrentSpec: (taskId: string) =>
    http<SpecRevision>(`/api/tasks/${taskId}/spec/current`),
  listSpecRevisions: (taskId: string) =>
    http<SpecRevision[]>(`/api/tasks/${taskId}/spec/revisions`),
  getSpecRevision: (taskId: string, version: number) =>
    http<SpecRevision>(`/api/tasks/${taskId}/spec/revisions/${version}`),
  submitSpecFeedback: (taskId: string, feedback: string) =>
    http<{ message: string; status: string }>(`/api/tasks/${taskId}/spec/feedback`, {
      method: "POST",
      body: JSON.stringify({ feedback }),
    }),
  approveSpec: (taskId: string) =>
    http<{ message: string; status: string }>(`/api/tasks/${taskId}/spec/approve`, {
      method: "POST",
    }),

  // Phase 2h：失败恢复
  retryRecoverable: (taskId: string, feedback: string = "") =>
    http<{ message: string; status: string; from_gate?: string }>(
      `/api/tasks/${taskId}/retry`,
      {
        method: "POST",
        body: JSON.stringify({ feedback }),
      },
    ),
  abandonRecoverable: (taskId: string) =>
    http<{ message: string; status: string }>(`/api/tasks/${taskId}/abandon`, {
      method: "POST",
    }),

  // Phase 3：代码变更补丁集
  listPatchSets: (taskId: string) =>
    http<PatchSetSummary[]>(`/api/tasks/${taskId}/patch-sets`),
  getLatestPatchSet: (taskId: string) =>
    http<PatchSet>(`/api/tasks/${taskId}/patch-sets/latest`),
  getPatchSetByRound: (taskId: string, round: number) =>
    http<PatchSet>(`/api/tasks/${taskId}/patch-sets/${round}`),

  // P1：Sandbox runtime
  getLatestRuntime: (taskId: string) =>
    http<RuntimeReport>(`/api/tasks/${taskId}/runtime/latest`),
  getRuntimeLog: (taskId: string, tail: number = 16384) =>
    http<{ task_id: string; size: number; content: string }>(
      `/api/tasks/${taskId}/runtime/log?tail=${tail}`,
    ),

  // P2：实时预览（keep-alive 沙箱 + 反向代理）
  startPreview: (taskId: string) =>
    http<{
      task_id: string;
      status: "running" | "already_running" | "failed";
      port?: number;
      preview_url?: string;
      proxy_path?: string;
      runtime_kind?: string;
      failure_class?: string;
      error_message?: string;
      log_tail?: string;
    }>(`/api/tasks/${taskId}/preview/start`, { method: "POST" }),
  stopPreview: (taskId: string) =>
    http<{ task_id: string; stopped: boolean }>(
      `/api/tasks/${taskId}/preview/stop`,
      { method: "POST" },
    ),
  previewStatus: (taskId: string) =>
    http<{
      task_id: string;
      status: "running" | "stopped";
      port?: number;
      preview_url?: string;
      proxy_path?: string;
      runtime_kind?: string;
      started_at?: number;
      last_access_at?: number;
    }>(`/api/tasks/${taskId}/preview/status`),

  // P3：代码版本时间轴
  listCodeRevisions: (taskId: string) =>
    http<CodeRevisionSummary[]>(`/api/tasks/${taskId}/code-revisions`),
  getCodeRevision: (taskId: string, version: number) =>
    http<CodeRevisionDetail>(`/api/tasks/${taskId}/code-revisions/${version}`),
};

// ─────────────── SSE 客户端（带自动重连 + 取消） ───────────────
export type SSEHandler = (msg: SSEMessage) => void;

export interface SSESubscription {
  close: () => void;
  isClosed: () => boolean;
}

/**
 * 订阅任务事件流。
 * 注意：EventSource 不能携带自定义 headers，但 server.py 也不要求；同源部署下足够。
 * 后端在终态后会主动 close (type=done|error)，本封装据此做"显式关闭"以避免无意义重连。
 */
export function subscribeTaskStream(
  taskId: string,
  onMessage: SSEHandler,
  onClose?: () => void,
): SSESubscription {
  let closed = false;
  let es: EventSource | null = null;
  let retry = 0;

  const open = () => {
    if (closed) return;
    es = new EventSource(`${API_BASE}/api/tasks/${taskId}/stream`);
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data) as SSEMessage;
        onMessage(msg);
        if (msg.type === "done" || msg.type === "error") {
          // 后端关流后立即停止重连
          internalClose();
        }
      } catch (e) {
        console.error("SSE parse failed:", e, ev.data);
      }
    };
    es.onerror = () => {
      if (closed) return;
      es?.close();
      es = null;
      // 指数退避重连，最多 30s
      const delay = Math.min(30000, 1000 * 2 ** Math.min(retry, 5));
      retry += 1;
      setTimeout(open, delay);
    };
    es.onopen = () => {
      retry = 0;
    };
  };

  const internalClose = () => {
    if (closed) return;
    closed = true;
    es?.close();
    es = null;
    onClose?.();
  };

  open();

  return {
    close: internalClose,
    isClosed: () => closed,
  };
}

export { HttpError };
