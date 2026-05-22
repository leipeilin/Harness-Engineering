import { defineStore } from "pinia";
import { computed, reactive, ref } from "vue";
import { api, subscribeTaskStream, type SSESubscription } from "@/api";
import type {
  ChatMessage,
  CodeRevisionSummary,
  ComposerMode,
  FailureCategory,
  GlobalStats,
  PatchSet,
  PatchSetSummary,
  RuntimeReport,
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
 *
 * 性能策略（重要）
 * ----------------
 * a) 幂等更新：所有 refresh 路径在赋值前先做 deepEqual 比较，未变化则不替换引用，
 *    避免触发依赖该引用的 computed/组件重渲染。
 * b) Spec 按需加载：spec 内容（markdown）只在以下时机拉取：
 *      - 进入 REVIEWING 状态
 *      - 收到 G2_Arch 退出事件
 *      - 用户主动切换版本
 *      - 选中任务初始化（首次）
 *    其余刷新路径不再触碰 spec 接口。
 * c) SSE 触发条件收紧：只对 gate 进出 / clarification / task_init|task_final / status 等
 *    会改变 task 状态字段的事件触发 refresh；agent_x、log、ping 等高频事件只追加到 events，
 *    不触发 task 重新 GET。
 * d) Events 增量化：用 Map 维护 seq -> event，UI 通过 events.value 数组消费；新增时仅 push，
 *    避免每次都替换整个数组引用导致整列重渲染。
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

  // Phase 3：Generator 每轮补丁集
  // patchSetSummaries：轻量摘要列表，驱动消息流里的卡片插入
  // patchSetCache：按 round 缓存完整 patch_set（含 diff 文本），供卡片点开后渲染使用
  const patchSetSummaries = ref<PatchSetSummary[]>([]);
  const patchSetCache = reactive<Map<number, PatchSet>>(new Map());

  // P1：Sandbox runtime 报告（G7_5_Sandbox 产出）
  // 在选中任务时拉一次；sandbox agent_end 后重拉。
  // log_tail 已在 RuntimeReport 里顺带，绝大多数场景不需额外拉 /runtime/log。
  const latestRuntime = ref<RuntimeReport | null>(null);

  // P3：代码版本时间轴（每次 G3_Gen 完成增一版）
  const codeRevisionSummaries = ref<CodeRevisionSummary[]>([]);

  // 异步标志
  const submitting = ref(false);
  const respondingClarify = ref(false);
  const respondingReview = ref(false);
  const respondingRetry = ref(false);
  const loadingTask = ref(false);
  const lastError = ref<string | null>(null);

  // 乐观插入的用户气泡（在 API 返回前立即在对话流出现）
  // 仅作为过渡：refresh 后后端字段会接手
  const optimisticUserMsgs = ref<{ id: string; text: string; ts: number; taskId: string | null }[]>([]);

  // SSE 订阅句柄
  let activeSub: SSESubscription | null = null;

  // 上一次成功拉取过的 spec 状态标识（避免重复拉取相同版本）
  let lastSpecKey: string | null = null;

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
      // Bug1 修复：审阅卡片 id 必须**仅基于 task.id 稳定**，不要含
      // revision.id / version。否则用户在卡片内点击历史版本时
      // currentRevision.value 被替换 → 此处 id 变化 → Vue diff 把整张
      // SpecCard 节点销毁重建（甚至上层 v-if 链路里短暂错位），
      // 表现就是"切到历史版本后审阅界面消失"。
      // 卡片本身代表的是"本次审阅会话"，与具体在看哪一版无关。
      out.push({
        id: `spec-review-${t.id}`,
        role: "card",
        ts: Date.parse(t.updated_at) || Date.now(),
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
        card: {
          type: "failed",
          message: t.failure_reason
            ? `任务失败（${t.current_gate}）：${t.failure_reason}`
            : `任务失败（${t.current_gate}）`,
        },
      });
    }
    if (t.status === "RECOVERABLE_FAILED") {
      out.push({
        id: `recoverable-${t.id}-${t.updated_at}`,
        role: "card",
        ts: Date.parse(t.updated_at) || Date.now(),
        card: {
          type: "recoverable",
          reason: t.failure_reason || "任务在当前阶段失败，但可重试",
          category: (t.failure_category as FailureCategory) || "TRANSIENT",
          gate: t.current_gate,
          autoRetryAttempts: t.auto_retry_attempts || 0,
          summary: t.failure_summary || null,
        },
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

    // 6) Phase 3：每轮 patch_set（Generator 增量改）插入到对应时间点
    // patchSetSummaries 不含 diff 文本，由卡片组件按需懒加载。
    for (const ps of patchSetSummaries.value) {
      const tsMs = Date.parse(ps.generated_at) || Date.now();
      out.push({
        id: `patch-${t.id}-${ps.round}`,
        role: "card",
        ts: tsMs,
        // 把 PatchSetSummary 当作 PatchSet 占位（diff 字段为 undefined，组件触发懒加载）
        card: { type: "patch_set", patchSet: ps as unknown as PatchSet },
      });
    }

    // 7）P1：Sandbox runtime 卡片（只插一张，展示最近一次运行结果）
    if (latestRuntime.value) {
      // ts 插在 task.updated_at 上，略加 1ms 避免与其它卡同时间戳冲突
      out.push({
        id: `runtime-${t.id}-${latestRuntime.value.failure_class}`,
        role: "card",
        ts: (Date.parse(t.updated_at) || Date.now()) + 5,
        card: { type: "runtime", runtime: latestRuntime.value },
      });
    }

    // 8）P3：每个 CodeRevision 在 timeline 插一个分叉点卡
    for (const rev of codeRevisionSummaries.value) {
      const tsMs = rev.created_at
        ? Date.parse(rev.created_at)
        : Date.parse(t.updated_at) || Date.now();
      out.push({
        id: `coderev-${t.id}-${rev.version}`,
        role: "card",
        ts: tsMs,
        card: { type: "code_revision", revision: rev },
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
      case "RECOVERABLE_FAILED":
        return {
          kind: "recoverable",
          taskId: t.id,
          reason: t.failure_reason || "任务在当前阶段失败，但可重试",
          category: (t.failure_category as FailureCategory) || "TRANSIENT",
          gate: t.current_gate,
          autoRetryAttempts: t.auto_retry_attempts || 0,
          summary: t.failure_summary || null,
        };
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
      const sorted = list.sort((a, b) =>
        b.updated_at.localeCompare(a.updated_at),
      );
      // 幂等：仅当列表实际变化时才替换引用
      if (!taskListEqual(tasks.value, sorted)) {
        tasks.value = sorted;
      }
      if (!statsEqual(stats.value, s)) {
        stats.value = s;
      }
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
    patchSetSummaries.value = [];
    patchSetCache.clear();
    latestRuntime.value = null;
    codeRevisionSummaries.value = [];
    lastSpecKey = null;
    try {
      const t = await api.getTask(taskId);
      currentTask.value = t;
      // 初始全量 events（首次切换：直接整体赋值即可）
      const evs = await api.listEvents(taskId);
      events.value = evs;
      evs.forEach((e) => eventSeqSet.add(e.seq));
      // 仅当任务可能有 spec 时才拉取（REVIEWING 或已过 G2）
      if (taskMayHaveSpec(t)) {
        await loadSpecForce();
      }
      // Phase 3：加载 patch_set 摘要（任何运行过的任务都可能有）
      await loadPatchSetSummaries();
      // P1：加载最近一次 sandbox runtime（404 是常态，多数任务还没跑到 G7_5）
      await loadLatestRuntime();
      // P3：加载代码版本时间轴
      await loadCodeRevisions();
      // 启动 SSE
      startStream(taskId);
    } catch (e: any) {
      lastError.value = e?.detail || e?.message || String(e);
    } finally {
      loadingTask.value = false;
    }
  }

  /** 强制拉取 spec（用于首次进入 / G2 完成 / 进入 REVIEWING） */
  async function loadSpecForce() {
    const t = currentTask.value;
    if (!t) return;
    try {
      const cur = await api.getCurrentSpec(t.id);
      const newKey = `${cur.version}-${cur.status}`;
      if (newKey !== lastSpecKey) {
        // 仅当 version/status 变化才替换引用
        if (!specRevisionEqual(currentRevision.value, cur)) {
          currentRevision.value = cur;
        }
        viewingRevisionVersion.value = cur.version;
        lastSpecKey = newKey;
        // 拉一次列表
        const list = await api.listSpecRevisions(t.id);
        const sorted = list.sort((a, b) => b.version - a.version);
        if (!specListEqual(revisionList.value, sorted)) {
          revisionList.value = sorted;
        }
      }
    } catch (e: any) {
      if (e?.status !== 404) console.warn("loadSpec failed", e);
      currentRevision.value = null;
      revisionList.value = [];
      lastSpecKey = null;
    }
  }

  /**
   * 按需加载：只在状态/事件预示 spec 可能有变化时才请求接口。
   * 调用方传入 reason 仅用于日志和将来扩展。
   */
  async function maybeLoadSpec(reason: "task-change" | "g2-done" | "manual") {
    const t = currentTask.value;
    if (!t) return;
    if (reason === "g2-done" || t.status === "REVIEWING") {
      await loadSpecForce();
    } else if (reason === "manual") {
      await loadSpecForce();
    }
    // 其它路径（任务非 REVIEWING 且未触发 G2 退出）一律不请求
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

  // ────────────── PatchSet（Phase 3） ──────────────
  /** 拉取所有轮次摘要（list 接口不带 diff，用于消息流时间线展示）。 */
  async function loadPatchSetSummaries() {
    const t = currentTask.value;
    if (!t) return;
    try {
      const list = await api.listPatchSets(t.id);
      // 按 round 升序保留
      list.sort((a, b) => a.round - b.round);
      patchSetSummaries.value = list;
    } catch (e) {
      // 任务还没有 patch_set 是常态，不刷错误
      console.debug("loadPatchSetSummaries:", e);
    }
  }

  /** 拉取并缓存指定轮次的完整 patch_set（含 diff 文本），供卡片展开后使用。 */
  async function loadPatchSetByRound(round: number): Promise<PatchSet | null> {
    const t = currentTask.value;
    if (!t) return null;
    const cached = patchSetCache.get(round);
    if (cached) return cached;
    try {
      const ps = await api.getPatchSetByRound(t.id, round);
      patchSetCache.set(round, ps);
      return ps;
    } catch (e: any) {
      console.warn("loadPatchSetByRound failed", round, e);
      return null;
    }
  }

  // ───────────── Sandbox runtime（P1）─────────────
  /** 拉一下 sandbox 运行报告；接口 404 是常态（未跑到 G7_5_Sandbox）。 */
  async function loadLatestRuntime() {
    const t = currentTask.value;
    if (!t) return;
    try {
      const r = await api.getLatestRuntime(t.id);
      latestRuntime.value = r;
    } catch (e: any) {
      // 404 就清空；其他错误也不阅读错误，sandbox 是辅助能力不该阻断 UI
      if (e?.status === 404) {
        latestRuntime.value = null;
      } else {
        console.debug("loadLatestRuntime:", e);
      }
    }
  }

  // ───────────── CodeRevisions（P3）─────────────
  /** 拉所有代码版本摘要；任务还没生成代码时空数组。 */
  async function loadCodeRevisions() {
    const t = currentTask.value;
    if (!t) return;
    try {
      const list = await api.listCodeRevisions(t.id);
      list.sort((a, b) => a.version - b.version);
      codeRevisionSummaries.value = list;
    } catch (e) {
      console.debug("loadCodeRevisions:", e);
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
      // 用户主动反馈，强制刷新一次 spec
      await refreshCurrentTask({ forceSpec: true });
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

  /**
   * 从 RECOVERABLE_FAILED 重试当前任务。
   *
   * 幂等保护：
   * - 状态预检 + respondingRetry 双重锁，防止连点
   * - 后端返回 409 时如实上报，不为了 UI “企靈”而吃掉错误
   *
   * 反馈参数可选，会作为 debug_decision 事件注入下次运行的 prompt。
   */
  async function retryTask(feedback: string = ""): Promise<boolean> {
    const t = currentTask.value;
    if (!t || t.status !== "RECOVERABLE_FAILED") return false;
    if (respondingRetry.value) return false;
    respondingRetry.value = true;
    lastError.value = null;
    try {
      await api.retryRecoverable(t.id, feedback);
      await refreshCurrentTask();
      return true;
    } catch (e: any) {
      lastError.value = e?.detail || e?.message || String(e);
      return false;
    } finally {
      respondingRetry.value = false;
    }
  }

  async function abandonTask(): Promise<boolean> {
    const t = currentTask.value;
    if (!t || t.status !== "RECOVERABLE_FAILED") return false;
    if (respondingRetry.value) return false;
    respondingRetry.value = true;
    lastError.value = null;
    try {
      await api.abandonRecoverable(t.id);
      await refreshCurrentTask();
      return true;
    } catch (e: any) {
      lastError.value = e?.detail || e?.message || String(e);
      return false;
    } finally {
      respondingRetry.value = false;
    }
  }

  /**
   * 刷新当前任务的核心字段。
   * - 默认不重拉 spec（如果状态/版本未变化，spec 也不会有意义变化）
   * - forceSpec=true 时强制拉取（用户主动操作 / G2 退出 / 进入 REVIEWING）
   * - 通过 taskEqual 实现幂等：未变化则不替换引用，避免下游组件重渲染
   */
  async function refreshCurrentTask(opts?: { forceSpec?: boolean }) {
    const t = currentTask.value;
    if (!t) return;
    try {
      const updated = await api.getTask(t.id);
      const prevStatus = currentTask.value?.status;
      // 幂等替换
      if (!taskEqual(currentTask.value, updated)) {
        currentTask.value = updated;
        // 同步进列表
        const idx = tasks.value.findIndex((x) => x.id === updated.id);
        if (idx >= 0 && !taskEqual(tasks.value[idx], updated)) {
          // 仅替换该项，不重排整个数组（updated_at 一致才不重排）
          const next = tasks.value.slice();
          next[idx] = updated;
          tasks.value = next;
        }
      }
      // 状态变成 REVIEWING：强制刷 spec
      if (opts?.forceSpec || (prevStatus !== "REVIEWING" && updated.status === "REVIEWING")) {
        await loadSpecForce();
      } else if (updated.status === "REVIEWING") {
        // 已经在 REVIEWING：仅在 version 可能变化时才拉
        await maybeLoadSpec("task-change");
      }
      // 其他状态（INTAKE/RUNNING/CLARIFYING/DONE/FAILED）不再无脑拉 spec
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
    patchSetSummaries.value = [];
    patchSetCache.clear();
    latestRuntime.value = null;
    codeRevisionSummaries.value = [];
    optimisticUserMsgs.value = [];
    lastError.value = null;
    lastSpecKey = null;
  }

  // ────────────── SSE ──────────────
  function startStream(taskId: string) {
    closeStream();
    activeSub = subscribeTaskStream(taskId, (msg) => {
      if (msg.type === "event") {
        if (eventSeqSet.has(msg.seq)) return;
        eventSeqSet.add(msg.seq);
        // 增量 push（避免整数组替换引用 → 整列重渲染）
        events.value.push({
          id: null,
          seq: msg.seq,
          kind: msg.kind,
          gate: msg.gate,
          agent: msg.agent,
          payload: msg.payload,
          created_at: msg.created_at,
        });

        // 触发条件收紧：只对会改变 task 字段（current_gate/status）的事件做 refresh
        const k = msg.kind;
        const isStateMutating =
          k === "gate_enter" ||
          k === "gate_exit" ||
          k === "gate.entered" ||
          k === "gate.completed" ||
          k === "task_init" ||
          k === "task_final" ||
          k === "task.created" ||
          k === "clarification_needed" ||
          k === "clarification_received" ||
          k === "clarification_resumed";

        if (isStateMutating) {
          // 检测 G2 退出 → 标记需强制刷 spec
          const isG2Exit =
            (k === "gate_exit" || k === "gate.completed") &&
            (msg.gate === "G2" || msg.gate === "G2_Arch");
          scheduleRefresh(isG2Exit);
        }
        // Phase 3：Generator 跑完一轮 → 拉新一轮 patch_set
        if (
          (k === "agent_end" || k === "agent.completed") &&
          msg.agent === "Generator" &&
          (msg.gate === "G3" || msg.gate === "G3_Gen")
        ) {
          // 防抖：让其它 SSE 也合并到 800ms 内
          window.setTimeout(() => {
            loadPatchSetSummaries();
            loadCodeRevisions();  // P3：同时拉新的代码版本快照
          }, 200);
        }
        // P1：Sandbox 跑完一轮 → 重拉 runtime
        if (
          (k === "agent_end" || k === "agent.completed") &&
          msg.agent === "Sandbox"
        ) {
          window.setTimeout(() => {
            loadLatestRuntime();
          }, 200);
        }
        // agent_* / log / 其它事件：仅追加 event 到流，不触发 task 重新 GET
      } else if (msg.type === "status") {
        scheduleRefresh(false);
      } else if (msg.type === "done" || msg.type === "error") {
        scheduleRefresh(false);
      }
      // ping：完全忽略
    });
  }

  function closeStream() {
    activeSub?.close();
    activeSub = null;
  }

  let refreshTimer: number | null = null;
  let pendingForceSpec = false;
  /**
   * 合并多次 SSE 事件为一次刷新；800ms 窗口对 9-Gate 流水线（gate 间隔分钟级）足够。
   * 若窗口内任何一次需要强制刷 spec，则本次 refresh 一并强刷。
   */
  function scheduleRefresh(forceSpec: boolean) {
    if (forceSpec) pendingForceSpec = true;
    if (refreshTimer) return;
    refreshTimer = window.setTimeout(async () => {
      refreshTimer = null;
      const fs = pendingForceSpec;
      pendingForceSpec = false;
      await refreshCurrentTask(fs ? { forceSpec: true } : undefined);
      await refreshTaskList();
    }, 800);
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
    respondingRetry,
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
    retryTask,
    abandonTask,
    refreshCurrentTask,
    viewRevision,
    newSession,
    // Phase 3: PatchSet
    patchSetSummaries,
    loadPatchSetByRound,
    // P1: Sandbox runtime
    latestRuntime,
    loadLatestRuntime,
    // P3: CodeRevision
    codeRevisionSummaries,
    loadCodeRevisions,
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

// 仅判断"会影响 UI 渲染"的字段；忽略实时变化但不需要重渲染的 cost
function taskEqual(a: Task | null, b: Task | null): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  if (a.id !== b.id) return false;
  if (a.status !== b.status) return false;
  if (a.current_gate !== b.current_gate) return false;
  if (a.title !== b.title) return false;
  if (a.updated_at !== b.updated_at) return false;
  if ((a.requirement ?? "") !== (b.requirement ?? "")) return false;
  if ((a.clarification_answer ?? "") !== (b.clarification_answer ?? "")) return false;
  const aq = a.clarification_questions ?? [];
  const bq = b.clarification_questions ?? [];
  if (aq.length !== bq.length) return false;
  for (let i = 0; i < aq.length; i++) if (aq[i] !== bq[i]) return false;
  if (a.cost_used_usd !== b.cost_used_usd) return false;
  return true;
}

function taskListEqual(a: Task[], b: Task[]): boolean {
  if (a === b) return true;
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (!taskEqual(a[i], b[i])) return false;
  }
  return true;
}

function statsEqual(a: GlobalStats, b: GlobalStats): boolean {
  return (
    a.total_tasks === b.total_tasks &&
    a.done === b.done &&
    a.failed === b.failed &&
    a.running === b.running &&
    a.total_cost_usd === b.total_cost_usd
  );
}

function specRevisionEqual(a: SpecRevision | null, b: SpecRevision | null): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  if (a.task_id !== b.task_id) return false;
  if (a.version !== b.version) return false;
  if (a.status !== b.status) return false;
  if ((a.feedback ?? "") !== (b.feedback ?? "")) return false;
  // markdown 内容只比哈希字符串长度 + 前若干字符（避免 megabyte 级 diff），
  // 实际上同 version+status 的内容服务端不变，已足够安全
  if (a.spec_content?.length !== b.spec_content?.length) return false;
  if (a.interfaces_content?.length !== b.interfaces_content?.length) return false;
  if (a.feasibility_content?.length !== b.feasibility_content?.length) return false;
  if ((a.impl_plan_content?.length ?? 0) !== (b.impl_plan_content?.length ?? 0)) return false;
  return true;
}

function specListEqual(a: SpecRevision[], b: SpecRevision[]): boolean {
  if (a === b) return true;
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (a[i].version !== b[i].version || a[i].status !== b[i].status) return false;
  }
  return true;
}

/** 任务"可能"已经有 spec：进入过 G2 或更靠后的 gate，或正处于 REVIEWING */
function taskMayHaveSpec(t: Task): boolean {
  if (t.status === "REVIEWING") return true;
  const cg = (t.current_gate || "").split("_")[0];
  // G2..G8 都可能有 spec
  return /^G[2-8]$/.test(cg);
}
