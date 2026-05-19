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

  // 乐观插入的用户气泡（在 API 返回前立即在对话流出现）
  // 仅作为过渡：refresh 后后端字段会接手
  const optimisticUserMsgs = ref<{ id: string; text: string; ts: number; taskId: string | null }[]>([]);

  // SSE 订阅句柄
  let activeSub: SSESubscription | null = null;

  // ────────────── derived ──────────────

  /** 把后端 events 转换为对话消息流（系统侧） */
  const messages = computed<ChatMessage[]>(() => {
    const out: ChatMessage[] = [];

    if (!currentTask.value) return out;

    const t = currentTask.value;

    // 1) 首条：用户提交的原始需求（作为“用户气泡”）
    const requirement = (t.requirement || "").trim();
    if (requirement) {
      out.push({
        id: `req-${t.id}`,
        role: "user",
        ts: Date.parse(t.created_at) || Date.now(),
        text: requirement,
      });
    }

    // 2) 代理人起手说一句（系统气泡）
    out.push({
      id: `sys-init-${t.id}`,
      role: "system",
      ts: (Date.parse(t.created_at) || Date.now()) + 1,
      text: t.title ? `已创建任务「${t.title}」，9-Gate 流水线即将启动。` : "任务已创建，即将启动流水线。",
    });

    // 3) 事件流折叠
    let lastUserAnswerInjected = false;
    for (const ev of events.value) {
      const ts = Date.parse(ev.created_at) || Date.now();
      if (ev.kind === "ping") continue;

      // gate 进入 / 退出（后端名称 gate_enter / gate_exit，同时兼容 gate.entered / gate.completed）
      if ((ev.kind === "gate_enter" || ev.kind === "gate.entered") && ev.gate) {
        out.push({
          id: `gate-start-${ev.seq}`,
          role: "card",
          ts,
          card: { type: "gate_progress", gate: ev.gate, status: "started" },
        });
        continue;
      }
      if ((ev.kind === "gate_exit" || ev.kind === "gate.completed") && ev.gate) {
        out.push({
          id: `gate-done-${ev.seq}`,
          role: "card",
          ts,
          card: { type: "gate_progress", gate: ev.gate, status: "completed" },
        });
        continue;
      }

      // clarification_needed 事件：在此之后插入用户的 clarification_answer　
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
      } else if (ev.kind === "agent_start" || ev.kind === "agent.started") {
        out.push({
          id: `ev-${ev.seq}`,
          role: "agent",
          ts,
          text: `启动 ${ev.agent ?? "Agent"}${ev.gate ? "（" + ev.gate + "）" : ""}…`,
          agent: ev.agent,
          gate: ev.gate,
        });
      }

      // 在 clarification_needed / clarification_received 后插入用户澄清答复气泡
      if (
        !lastUserAnswerInjected &&
        (ev.kind === "clarification_received" || ev.kind === "clarification_resumed") &&
        t.clarification_answer
      ) {
        out.push({
          id: `clar-ans-${ev.seq}`,
          role: "user",
          ts: ts + 1,
          text: t.clarification_answer,
        });
        lastUserAnswerInjected = true;
      }
    }

    // 3.5) 兑底：如果 events 里没有 clarification_received，但后端已记录用户答复，则还是要显示
    if (!lastUserAnswerInjected && t.clarification_answer && t.status !== "CLARIFYING") {
      out.push({
        id: `clar-ans-${t.id}`,
        role: "user",
        ts: Date.parse(t.updated_at) || Date.now(),
        text: t.clarification_answer,
      });
    }

    // 4) 状态发生的卡片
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

    // 5) 追加乐观插入的用户气泡（仅当后端还未展现该内容时）
    for (const opt of optimisticUserMsgs.value) {
      if (opt.taskId !== t.id) continue;
      // 如果它已经被持久化版本覆盖（requirement / clarification_answer）则跳过
      if (out.some((m) => m.role === "user" && "text" in m && m.text === opt.text)) continue;
      out.push({
        id: opt.id,
        role: "user",
        ts: opt.ts,
        text: opt.text,
      });
    }

    // 按时间排序（同时间戳保持插入顺序）
    return out.sort((a, b) => a.ts - b.ts);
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
    // 乐观插入用户气泡
    const optId = `opt-req-${Date.now()}`;
    optimisticUserMsgs.value.push({ id: optId, text: requirement, ts: Date.now(), taskId: null });
    try {
      const r = await api.submitTask(requirement);
      // 乐观气泡绑定到新任务
      const opt = optimisticUserMsgs.value.find((o) => o.id === optId);
      if (opt) opt.taskId = r.task_id;
      await refreshTaskList();
      await selectTask(r.task_id);
      return r.task_id;
    } catch (e: any) {
      lastError.value = e?.detail || e?.message || String(e);
      // 提交失败时移除乐观气泡
      optimisticUserMsgs.value = optimisticUserMsgs.value.filter((o) => o.id !== optId);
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
    // 乐观插入
    const optId = `opt-ans-${Date.now()}`;
    optimisticUserMsgs.value.push({ id: optId, text: answer, ts: Date.now(), taskId: t.id });
    try {
      await api.clarify(t.id, answer);
      await refreshCurrentTask();
      return true;
    } catch (e: any) {
      lastError.value = e?.detail || e?.message || String(e);
      optimisticUserMsgs.value = optimisticUserMsgs.value.filter((o) => o.id !== optId);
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
    const optId = `opt-fb-${Date.now()}`;
    optimisticUserMsgs.value.push({ id: optId, text: feedback, ts: Date.now(), taskId: t.id });
    try {
      await api.submitSpecFeedback(t.id, feedback);
      await refreshCurrentTask();
      return true;
    } catch (e: any) {
      lastError.value = e?.detail || e?.message || String(e);
      optimisticUserMsgs.value = optimisticUserMsgs.value.filter((o) => o.id !== optId);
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
    optimisticUserMsgs.value = [];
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
        // 任何 gate / task / clarification 事件都需要同步 task 的 current_gate
        if (
          msg.kind.startsWith("gate") ||
          msg.kind.startsWith("task") ||
          msg.kind.startsWith("clarification") ||
          msg.kind.startsWith("agent")
        ) {
          scheduleRefresh();
        }
      } else if (msg.type === "status") {
        scheduleRefresh();
      } else if (msg.type === "done" || msg.type === "error") {
        scheduleRefresh();
      }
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
  const p = (ev.payload || {}) as Record<string, unknown>;
  // 常见字段优先级
  for (const k of ["message", "text", "summary", "msg", "content", "detail", "reason"]) {
    const v = p[k];
    if (typeof v === "string" && v.trim()) return v;
  }
  // log 类事件
  if (ev.kind === "log" && typeof p.line === "string") return p.line;
  // task_final 携带 status
  if (ev.kind === "task_final" && typeof p.status === "string") {
    return `任务结束：${p.status}`;
  }
  // task_init / task.created
  if (ev.kind === "task_init" || ev.kind === "task.created") {
    return null; // 已由 sys-init 卡片覆盖
  }
  return null;
}
