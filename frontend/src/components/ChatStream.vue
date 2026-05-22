<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { storeToRefs } from "pinia";
import { useTaskStore } from "@/stores/taskStore";
import { GATE_DEFS } from "@/types";
import MarkdownView from "./MarkdownView.vue";
import SpecCard from "./SpecCard.vue";
import PatchSetCard from "./PatchSetCard.vue";
import RuntimeCard from "./RuntimeCard.vue";
import CodeVersionCard from "./CodeVersionCard.vue";

const store = useTaskStore();
const { messages, currentTask, loadingTask } = storeToRefs(store);

const scrollEl = ref<HTMLDivElement | null>(null);

// ───── 阅读保护：只有当用户已经停留在底部时，新消息到来才自动滚动 ─────
// 与一般聊天软件一致：用户在阅读上方历史时不打断；如需查看新消息可点击底部提示按钮
const BOTTOM_THRESHOLD = 80; // 距底 80px 内仍视为"在底部"
const stickToBottom = ref(true);
const unreadCount = ref(0);

function isAtBottom(): boolean {
  const el = scrollEl.value;
  if (!el) return true;
  return el.scrollHeight - el.scrollTop - el.clientHeight <= BOTTOM_THRESHOLD;
}

function scrollToBottom(behavior: ScrollBehavior = "auto") {
  const el = scrollEl.value;
  if (!el) return;
  el.scrollTo({ top: el.scrollHeight, behavior });
  stickToBottom.value = true;
  unreadCount.value = 0;
}

function onScroll() {
  // 用户主动滚动 → 更新粘底状态
  const at = isAtBottom();
  stickToBottom.value = at;
  if (at) unreadCount.value = 0;
}

// 切换任务时强制重置粘底
watch(currentTask, async () => {
  unreadCount.value = 0;
  stickToBottom.value = true;
  await nextTick();
  scrollToBottom("auto");
});

let prevLen = 0;
watch(
  () => messages.value.length,
  async (len) => {
    const delta = len - prevLen;
    prevLen = len;
    await nextTick();
    if (stickToBottom.value) {
      scrollToBottom("auto");
    } else if (delta > 0) {
      // 用户在往上翻阅 → 累计未读计数，不打断滚动位置
      unreadCount.value += delta;
    }
  },
);

onMounted(() => {
  prevLen = messages.value.length;
  // 初次挂载滚到底部
  nextTick(() => scrollToBottom("auto"));
  scrollEl.value?.addEventListener("scroll", onScroll, { passive: true });
});
onUnmounted(() => {
  scrollEl.value?.removeEventListener("scroll", onScroll);
});

function gateName(code?: string | null) {
  if (!code) return "";
  // 兼容 "G0" 与 "G0_Intake"
  const short = code.split("_")[0];
  return GATE_DEFS.find((g) => g.code === short)?.fullName || code;
}

function fmtTime(ts: number) {
  const d = new Date(ts);
  return d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

/** 把内部 FailureCategory 转成面向用户的中文文案。 */
function categoryDisplayName(cat: string): string {
  switch (cat) {
    case "TRANSIENT": return "临时故障，可立即重试";
    case "EXHAUSTED": return "自动诊断已尽力，需要你介入";
    case "FATAL": return "致命错误，无法重试";
    default: return cat || "可重试失败";
  }
}

const isEmpty = computed(() => !currentTask.value && messages.value.length === 0);
</script>

<template>
  <div class="flex-1 relative min-h-0">
  <div
    class="h-full overflow-y-auto px-4 md:px-8 py-6"
    ref="scrollEl"
    data-testid="chat-stream"
  >
    <!-- 空态：未选中任何任务 -->
    <div v-if="isEmpty" class="h-full grid place-items-center">
      <div class="max-w-xl text-center">
        <div class="text-5xl mb-4">⚙</div>
        <h1 class="text-2xl md:text-3xl font-semibold text-[var(--text-1)] mb-2">
          描述你的需求，<span class="text-brand-500">让 AI 帮你实现</span>
        </h1>
        <p class="text-sm text-[var(--text-2)] leading-relaxed">
          9 个专业 Agent 协作，覆盖需求分析、架构设计、代码生成、安全审查、测试交付全流程。<br/>
          在下方输入框描述你的需求即可开始。
        </p>
      </div>
    </div>

    <!-- loading -->
    <div v-else-if="loadingTask" class="h-full grid place-items-center text-[var(--text-3)]">
      <div>加载任务中...</div>
    </div>

    <!-- 消息流 -->
    <div v-else class="max-w-3xl mx-auto space-y-4 pb-2">
      <template v-for="m in messages" :key="m.id">
        <!-- 系统/Agent 文本气泡（左侧） -->
        <div
          v-if="m.role === 'system' || m.role === 'agent'"
          class="flex items-start gap-3"
          :data-testid="`msg-${m.role}`"
        >
          <div
            class="w-8 h-8 rounded-full grid place-items-center text-sm font-semibold shrink-0 mt-0.5"
            :class="m.role === 'agent'
              ? 'bg-brand-500/15 text-brand-500'
              : 'bg-[var(--surface-2)] text-[var(--text-2)]'"
          >{{ m.role === "agent" ? "🤖" : "⚙" }}</div>
          <div class="flex-1 min-w-0">
            <div class="flex items-center gap-1.5 mb-1 text-[11px] text-[var(--text-3)]">
              <span v-if="m.agent" class="font-medium">{{ m.agent }}</span>
              <span v-if="m.gate" class="chip bg-[var(--surface-2)] text-[var(--text-3)]">
                {{ gateName(m.gate) }}
              </span>
              <span class="ml-auto">{{ fmtTime(m.ts) }}</span>
            </div>
            <div class="rounded-2xl rounded-tl-sm card px-4 py-3 text-sm text-[var(--text-1)] whitespace-pre-wrap leading-relaxed">
              {{ m.text }}
            </div>
          </div>
        </div>

        <!-- 用户消息（右侧） -->
        <div
          v-else-if="m.role === 'user'"
          class="flex items-start gap-3 flex-row-reverse"
          data-testid="msg-user"
        >
          <div
            class="w-8 h-8 rounded-full grid place-items-center text-sm shrink-0 mt-0.5 bg-brand-600 text-white font-semibold"
          >你</div>
          <div class="flex-1 min-w-0 flex flex-col items-end">
            <div class="text-[11px] text-[var(--text-3)] mb-1">{{ fmtTime(m.ts) }}</div>
            <div class="rounded-2xl rounded-tr-sm bg-brand-600 text-white px-4 py-3 text-sm whitespace-pre-wrap max-w-[85%] shadow-sm">
              {{ m.text }}
            </div>
          </div>
        </div>

        <!-- 卡片消息 -->
        <div v-else-if="m.role === 'card'">
          <!-- 澄清卡 -->
          <div
            v-if="m.card.type === 'clarification'"
            class="card border-amber-500/40 p-4 space-y-2"
            data-testid="card-clarification"
          >
            <div class="flex items-center gap-2 text-amber-500 font-semibold text-sm">
              <span class="i-carbon-help" /> AI 需要进一步确认
            </div>
            <ol class="list-decimal list-inside space-y-1 text-sm text-[var(--text-1)]">
              <li v-for="(q, i) in m.card.questions" :key="i">{{ q }}</li>
            </ol>
            <div class="text-[11px] text-[var(--text-3)] mt-1">
              请在下方输入框回答上述问题，可逐条说明。
            </div>
          </div>

          <!-- 规格审阅卡 -->
          <SpecCard v-else-if="m.card.type === 'spec_review'" />

          <!-- 代码变更补丁卡（Phase 3） -->
          <PatchSetCard
            v-else-if="m.card.type === 'patch_set'"
            :patch-set="m.card.patchSet"
          />

          <!-- 沙箱运行卡（P1） -->
          <RuntimeCard
            v-else-if="m.card.type === 'runtime'"
            :runtime="m.card.runtime"
            :task-id="currentTask?.id ?? null"
          />

          <!-- 代码版本分叉点卡（P3） -->
          <CodeVersionCard
            v-else-if="m.card.type === 'code_revision'"
            :revision="m.card.revision"
          />

          <!-- Gate 进度卡（仅 started 显示，避免重复） -->
          <div
            v-else-if="m.card.type === 'gate_progress'"
            class="text-[11px] text-[var(--text-3)] flex items-center gap-2 pl-11"
            :data-testid="`gate-${m.card.status}-${m.card.gate}`"
          >
            <span
              class="w-1.5 h-1.5 rounded-full"
              :class="m.card.status === 'completed' ? 'bg-emerald-500' : 'bg-brand-500 animate-pulse'"
            ></span>
            {{ m.card.status === "completed" ? "完成" : "进入" }} {{ m.card.gate }} · {{ gateName(m.card.gate) }}
          </div>

          <!-- 完成卡 -->
          <div
            v-else-if="m.card.type === 'done'"
            class="card border-emerald-500/40 p-4 flex items-center gap-3"
            data-testid="card-done"
          >
            <div class="w-10 h-10 rounded-full bg-emerald-500/15 grid place-items-center text-emerald-500 text-xl">✓</div>
            <div class="flex-1">
              <div class="font-semibold text-sm">任务执行完成</div>
              <div class="text-xs text-[var(--text-3)] mt-0.5">所有 9-Gate 已通过，交付物已归档</div>
            </div>
          </div>

          <!-- 失败卡 -->
          <div
            v-else-if="m.card.type === 'failed'"
            class="card border-rose-500/40 p-4 flex items-center gap-3"
            data-testid="card-failed"
          >
            <div class="w-10 h-10 rounded-full bg-rose-500/15 grid place-items-center text-rose-500 text-xl">✕</div>
            <div class="flex-1">
              <div class="font-semibold text-sm text-rose-500">任务执行失败</div>
              <div class="text-xs text-[var(--text-3)] mt-0.5">{{ m.card.message }}</div>
            </div>
          </div>

          <!-- 可重试失败卡 -->
          <div
            v-else-if="m.card.type === 'recoverable'"
            class="card border-orange-500/40 p-4 space-y-3"
            data-testid="card-recoverable"
          >
            <!-- 标题行 -->
            <div class="flex items-start gap-3">
              <div class="w-10 h-10 shrink-0 rounded-full bg-orange-500/15 grid place-items-center text-orange-500 text-xl">🔄</div>
              <div class="flex-1 min-w-0">
                <div class="font-semibold text-sm text-orange-500">
                  <template v-if="m.card.summary?.business_stage">
                    在「{{ m.card.summary.business_stage }}」阶段失败但可重试
                  </template>
                  <template v-else>
                    任务在 {{ m.card.gate }} 失败但可重试
                  </template>
                </div>
                <div class="text-xs text-[var(--text-3)] mt-0.5">
                  类别：<span class="font-medium">{{ categoryDisplayName(m.card.category) }}</span>
                  <span v-if="m.card.autoRetryAttempts > 0" class="ml-2">
                    · 系统已自动重试 {{ m.card.autoRetryAttempts }} 次后仍失败
                  </span>
                </div>
              </div>
            </div>

            <!-- 摘要存在时显示分块结构；否则降级到旧版单 reason -->
            <template v-if="m.card.summary && (m.card.summary.agent_reason || m.card.summary.debugger_root_cause)">
              <!-- 失败原因 -->
              <div v-if="m.card.summary.agent_reason" class="space-y-1">
                <div class="text-[11px] font-medium text-[var(--text-3)] uppercase tracking-wider">
                  ⚠ 失败原因（{{ m.card.summary.failed_agent || "Reviewer" }} 判定 {{ m.card.summary.agent_verdict || "FAIL" }}）
                </div>
                <div class="text-xs text-[var(--text-2)] bg-[var(--surface-2)] rounded-md px-3 py-2 whitespace-pre-wrap break-words">{{ m.card.summary.agent_reason }}</div>
              </div>

              <!-- 自动诊断结论 -->
              <div v-if="m.card.summary.debugger_root_cause" class="space-y-1">
                <div class="text-[11px] font-medium text-[var(--text-3)] uppercase tracking-wider">
                  🔍 自动诊断结论（Debugger）
                </div>
                <div class="text-xs text-[var(--text-2)] bg-[var(--surface-2)] rounded-md px-3 py-2 whitespace-pre-wrap break-words">{{ m.card.summary.debugger_root_cause }}</div>
              </div>

              <!-- 修复建议 -->
              <div v-if="m.card.summary.debugger_suggestion" class="space-y-1">
                <div class="text-[11px] font-medium text-[var(--text-3)] uppercase tracking-wider">
                  💡 系统建议的修复方向
                </div>
                <div class="text-xs text-[var(--text-2)] bg-emerald-500/5 border border-emerald-500/20 rounded-md px-3 py-2 whitespace-pre-wrap break-words">{{ m.card.summary.debugger_suggestion }}</div>
              </div>

              <!-- 操作引导 -->
              <div class="text-[11px] text-[var(--text-3)] pt-1 border-t border-[var(--border-1)]">
                请在下方输入框补充你的判断或额外提示后点击「重试」，或点「放弃」终止任务。
              </div>

              <!-- 折叠的技术细节 -->
              <details class="text-[11px] text-[var(--text-3)]">
                <summary class="cursor-pointer select-none hover:text-[var(--text-2)] transition-colors">
                  ▸ 查看技术细节（开发者用）
                </summary>
                <div class="mt-2 space-y-1 font-mono bg-[var(--surface-2)] rounded-md px-3 py-2 break-words">
                  <div>reason: <span class="text-[var(--text-2)]">{{ m.card.reason }}</span></div>
                  <div>category: <span class="text-[var(--text-2)]">{{ m.card.category }}</span></div>
                  <div v-if="m.card.summary.failed_gate">failed_gate: <span class="text-[var(--text-2)]">{{ m.card.summary.failed_gate }}</span></div>
                  <div v-if="m.card.summary.failed_agent">failed_agent: <span class="text-[var(--text-2)]">{{ m.card.summary.failed_agent }}</span></div>
                </div>
              </details>
            </template>

            <!-- 降级：旧任务/缺失 summary 时的简化展示 -->
            <template v-else>
              <div class="text-xs text-[var(--text-2)] bg-[var(--surface-2)] rounded-md px-3 py-2 font-mono break-words">{{ m.card.reason }}</div>
              <div class="text-[11px] text-[var(--text-3)]">
                请在下方输入框补充提示后点击「重试」，或点击「放弃」终止任务。
              </div>
            </template>
          </div>
        </div>
      </template>
    </div>
  </div>

  <!-- 新消息提示按钮：仅当用户已离开底部 + 有未读时显示 -->
  <button
    v-if="!stickToBottom && unreadCount > 0"
    type="button"
    class="absolute left-1/2 -translate-x-1/2 bottom-3 flex items-center gap-2 px-3 py-1.5 rounded-full bg-brand-600 text-white text-xs shadow-lg hover:bg-brand-500 transition-colors"
    data-testid="chat-new-msg-btn"
    @click="scrollToBottom('smooth')"
  >
    <span>↓ {{ unreadCount }} 条新消息</span>
  </button>
  </div>
</template>

