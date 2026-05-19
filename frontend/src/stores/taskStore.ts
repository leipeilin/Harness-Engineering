import { defineStore } from "pinia";
import { computed, reactive, ref } from "vue";
import { api, subscribeTaskStream, type SSESubscription } from "@/api";
import type {
  ChatMessage,
  ComposerMode,
  GlobalStats,
  SpecRevision,
  Task,
  TaskEvent,
} from "@/types";

/**
 * 全局任务 Store
 *
 * 设计原则
 * --------
 * 1. 状态机的"事实来源"（source of truth）始终是后端：
 *    - REST 拉取 task / events / spec → 计算 derived state
 *    - SSE 推送的 status / event 触发增量更新
 * 2. UI 只读消费派生 state（messages / composerMode），杜绝旧版"前端 FSM 与后端不一致"的 bug
 * 3. 切换任务时**严格清理**上一个任务的 SSE 订阅，避免事件错位
 */
export const useTaskStore = defineStore("task", () => {
  // ─── 任务列表 ───
  const tasks = ref<Task[]>([]);
  const stats = ref<GlobalStats>({
    total_tasks: 0,
    done: 0,
    failed: 0,
    running: 0,
    total_cost_usd: 0,
  });

  // ─── 当前选中任务 ───
  const currentTask = ref<Task | null>(null);
  const events = ref<TaskEvent[]>([]);
  const eventSeqSet = reactive<Set<number>>(new Set());

  // 规格文档（REVIEWING 时使用）
  const currentRevision = ref<SpecRevision | null>(null);
  const revisionList = ref<SpecRevision[]>([]);
  const viewingRevisionVersion = ref<number | null>(null); // 用户正在查看的历史版本

  // 异步标志
  const submitting = ref(false);
  const respondingClarify = ref(false);
  const respondingReview = ref(false);
  const loadingTask = ref(false);
  const lastError = ref<string | null>(null);

  // SSE 订阅句柄
  let activeSub: SSESubscription | null = null;

  // ────────────── derived ──────────────

  /** 把后端 events 转换为对话消息流（系统侧） */
  const messages = computed<ChatMessage[]>(() => {
    const out: ChatMessage[] = [];

    if (!currentTask.value) return out;

    // 起手系统欢迎条
    const t = currentTask.value;
    out.push({
      id: `sys-init-${t.id}`,
      role: "system",
      ts: Date.parse(t.created_at) || Date.now(),
      text: t.title || "新任务已创建",
    });

    // 把 events 折叠成消息流
    for (const ev of events.value) {
      const ts = Date.parse(ev.created_at) || Date.now();
      // 忽略过细的纯调试 kind
      if (ev.kind === "ping") continue;

      // gate.entered / gate.completed → 进度卡片
      if (ev.kind === "gate.entered" && ev.gate) {
        out.push({
          id: `gate-start-${ev.seq}`,
          role: "card",
          ts,
          card: { type: "gate_progress", gate: ev.gate, status: "started" },
        });
        continue;
      }
      if (ev.kind === "gate.completed" && ev.gate) {
        out.push({
          id: `gate-done-${ev.seq}`,
          role: "card",
          ts,
          card: { type: "gate_progress", gate: ev.gate, status: "completed" },
        });
        continue;
      }

      // agent 输出 / log
      const text = extractText(ev);
      if (text) {
        out.push({
          id: `ev-${ev.seq}`,
          role: "agent",
          ts,
          text,
          agent: ev.agent,
          gate: ev.gate,
        });
      }
    }

    // 终态条件
    if (t.status === "CLARIFYING" && t.clarification_questions?.length) {
      out.push({
        id: `clarify-${t.id}-${t.updated_at}`,
        role: "card",
        ts: Date.parse(t.updated_at) || Date.now(),
        card: { type: "clarification", questions: t.clarification_questions },
      });
    }
    if (t.status === "REVIEWING" && currentRevision.value) {
      out.push({
        id: `spec-${currentRevision.value.id}-${currentRevision.value.version}`,
        role: "card",
        ts: Date.parse(currentRevision.value.created_at) || Date.now(),
        card: { type: "spec_review", revision: currentRevision.value },
      });
    }
    if (t.status === "DONE") {
      out.push({
        id: `done-${t.id}`,
        role: "card",
        ts: Date.parse(t.updated_at) || Date.now(),
        card: { type: "done", taskId: t.id },
      });
    }
    if (t.status === "FAILED") {
      out.push({
        id: `failed-${t.id}`,
        role: "card",
        ts: Date.parse(t.updated_at) || Date.now(),
        card: { type: "failed", message: `任务失败（${t.current_gate}）` },
      });
    }
    return out;
  });

  /** 派生的 Composer 输入态（驱动输入框语义） */
  const composerMode = computed<ComposerMode>(() => {
    const t = currentTask.value;
    if (!t) return { kind: "idle" };
    switch (t.status) {
      case "CLARIFYING":
        return { kind: "clarifying", taskId: t.id };
      case "REVIEWING":
        return currentRevision.value
          ? { kind: "reviewing", taskId: t.id, revision: currentRevision.value }
          : { kind: "running", taskId: t.id }; // spec 还没回来，先禁用
      case "DONE":
      case "FAILED":
        return { kind: "terminal", taskId: t.id, status: t.status as "DONE" | "FAILED" };
      default:
        return { kind: "running", taskId: t.id };
    }
  });

  // ────────────── actions ──────────────

  async function refreshTaskList() {
    try {
      const [list, s] = await Promise.all([api.listTasks(), api.stats()]);
      tasks.value = list.sort((a, b) =>
        b.updated_at.localeCompare(a.updated_at),
      );
      stats.value = s;
    } catch (e) {
      console.warn("refreshTaskList failed", e);
    }
  }

  async function selectTask(taskId: string) {
    if (currentTask.value?.id === taskId) return;
    closeStream();
    loadingTask.value = true;
    events.value = [];
    eventSeqSet.clear();
    currentRevision.value = null;
    revisionList.value = [];
    viewingRevisionVersion.value = null;
    try {
      const t = await api.getTask(taskId);
      currentTask.value = t;
      // 初始全量 events
      const evs = await api.listEvents(taskId);
      events.value = evs;
      evs.forEach((e) => eventSeqSet.add(e.seq));
      // 拉取 spec（如果有）
      await loadSpecIfNeeded();
      // 启动 SSE
      startStream(taskId);
    } catch (e: any) {
      lastError.value = e?.detail || e?.message || String(e);
    } finally {
      loadingTask.value = false;
    }
  }

  async function loadSpecIfNeeded() {
    const t = currentTask.value;
    if (!t) return;
    // 任何曾经走过 G2 的任务都可能有 spec；REVIEWING 必有
    try {
      const cur = await api.getCurrentSpec(t.id);
      currentRevision.value = cur;
      viewingRevisionVersion.value = cur.version;
      const list = await api.listSpecRevisions(t.id);
      revisionList.value = list.sort((a, b) => b.version - a.version);
    } catch (e: any) {
      // 404 表示还没生成 spec，正常情况
      if (e?.status !== 404) console.warn("loadSpec failed", e);
      currentRevision.value = null;
      revisionList.value = [];
    }
  }

  async function viewRevision(version: number) {
    const t = currentTask.value;
    if (!t) return;
    if (currentRevision.value?.version === version) {
      viewingRevisionVersion.value = version;
      return;
    }
    try {
      const rev = await api.getSpecRevision(t.id, version);
      currentRevision.value = rev;
      viewingRevisionVersion.value = version;
    } catch (e: any) {
      lastError.value = e?.message || String(e);
    }
  }

  async function submitNewTask(requirement: string): Promise<string | null> {
    if (submitting.value) return null;
    submitting.value = true;
    lastError.value = null;
    try {
      const r = await api.submitTask(requirement);
      await refreshTaskList();
      await selectTask(r.task_id);
      return r.task_id;
    } catch (e: any) {
      lastError.value = e?.detail || e?.message || String(e);
      return null;
    } finally {
      submitting.value = false;
    }
  }

  async function submitClarification(answer: string): Promise<boolean> {
    const t = currentTask.value;
    if (!t || t.status !== "CLARIFYING") return false;
    if (respondingClarify.value) return false;
    respondingClarify.value = true;
    lastError.value = null;
    try {
      await api.clarify(t.id, answer);
      // 立即刷新任务，使 status 不再 CLARIFYING（会变 RUNNING/REVIEWING）
      await refreshCurrentTask();
      return true;
    } catch (e: any) {
      lastError.value = e?.detail || e?.message || String(e);
      return false;
    } finally {
      respondingClarify.value = false;
    }
  }

  async function submitSpecFeedback(feedback: string): Promise<boolean> {
    const t = currentTask.value;
    if (!t || t.status !== "REVIEWING") return false;
    if (respondingReview.value) return false;
    respondingReview.value = true;
    lastError.value = null;
    try {
      await api.submitSpecFeedback(t.id, feedback);
      await refreshCurrentTask();
      return true;
    } catch (e: any) {
      lastError.value = e?.detail || e?.message || String(e);
      return false;
    } finally {
      respondingReview.value = false;
    }
  }

  async function approveSpec(): Promise<boolean> {
    const t = currentTask.value;
    if (!t || t.status !== "REVIEWING") return false;
    if (respondingReview.value) return false;
    respondingReview.value = true;
    lastError.value = null;
    try {
      await api.approveSpec(t.id);
      await refreshCurrentTask();
      return true;
    } catch (e: any) {
      lastError.value = e?.detail || e?.message || String(e);
      return false;
    } finally {
      respondingReview.value = false;
    }
  }

  async function refreshCurrentTask() {
    const t = currentTask.value;
    if (!t) return;
    try {
      const updated = await api.getTask(t.id);
      currentTask.value = updated;
      // 也回灌进 list
      tasks.value = tasks.value.map((x) => (x.id === updated.id ? updated : x));
      await loadSpecIfNeeded();
    } catch (e) {
      console.warn("refreshCurrentTask failed", e);
    }
  }

  function newSession() {
    closeStream();
    currentTask.value = null;
    events.value = [];
    eventSeqSet.clear();
    currentRevision.value = null;
    revisionList.value = [];
    viewingRevisionVersion.value = null;
    lastError.value = null;
  }

  // ────────────── SSE ──────────────
  function startStream(taskId: string) {
    closeStream();
    activeSub = subscribeTaskStream(taskId, (msg) => {
      // 任意 SSE 都可能预示状态切换 → 触发刷新（debounced）
      if (msg.type === "event") {
        if (eventSeqSet.has(msg.seq)) return;
        eventSeqSet.add(msg.seq);
        events.value = [
          ...events.value,
          {
            id: null,
            seq: msg.seq,
            kind: msg.kind,
            gate: msg.gate,
            agent: msg.agent,
            payload: msg.payload,
            created_at: msg.created_at,
          },
        ];
        // gate 切换需刷新任务的 current_gate
        if (msg.kind.startsWith("gate.") || msg.kind === "task.updated") {
          scheduleRefresh();
        }
      } else if (msg.type === "status") {
        // 状态切换 → 必须 refresh 拿全量字段（特别是 clarification_questions）
        scheduleRefresh();
      } else if (msg.type === "done" || msg.type === "error") {
        scheduleRefresh();
      }
      // ping 忽略
    });
  }

  function closeStream() {
    activeSub?.close();
    activeSub = null;
  }

  let refreshTimer: number | null = null;
  function scheduleRefresh() {
    if (refreshTimer) return;
    refreshTimer = window.setTimeout(async () => {
      refreshTimer = null;
      await refreshCurrentTask();
      await refreshTaskList();
    }, 200);
  }

  return {
    // state
    tasks,
    stats,
    currentTask,
    events,
    currentRevision,
    revisionList,
    viewingRevisionVersion,
    submitting,
    respondingClarify,
    respondingReview,
    loadingTask,
    lastError,
    // derived
    messages,
    composerMode,
    // actions
    refreshTaskList,
    selectTask,
    submitNewTask,
    submitClarification,
    submitSpecFeedback,
    approveSpec,
    refreshCurrentTask,
    viewRevision,
    newSession,
  };
});

// ────────────── helpers ──────────────
function extractText(ev: TaskEvent): string | null {
  const p = ev.payload || {};
  // 常见字段优先级
  for (const k of ["message", "text", "summary", "msg", "content"]) {
    const v = (p as any)[k];
    if (typeof v === "string" && v.trim()) return v;
  }
  // log 类事件
  if (ev.kind === "log" && typeof (p as any).line === "string") return (p as any).line;
  return null;
}
