<script setup lang="ts">
import { computed, ref, nextTick, watch } from "vue";
import { storeToRefs } from "pinia";
import { useTaskStore } from "@/stores/taskStore";

const store = useTaskStore();
const {
  composerMode,
  submitting,
  respondingClarify,
  respondingReview,
  respondingRetry,
  lastError,
} = storeToRefs(store);

const text = ref("");
const ta = ref<HTMLTextAreaElement | null>(null);
const toast = ref<{ msg: string; kind: "ok" | "err" } | null>(null);

// 输入框语义随 composerMode 切换
const placeholder = computed(() => {
  switch (composerMode.value.kind) {
    case "idle":
      return "例如：实现一个支持用户注册登录的 REST API 服务，使用 FastAPI + PostgreSQL，包含 JWT 鉴权…";
    case "clarifying":
      return "请回答上方 AI 提出的澄清问题（可逐条说明），按 Ctrl/⌘ + Enter 提交…";
    case "reviewing":
      return "请输入对规格文档的修改意见，或直接点击右侧「通过」按钮…";
    case "recoverable":
      return "可选：补充一段反馈或提示（将注入下次运行），然后点「重试」；或点「放弃」终止任务…";
    case "running":
      return "任务正在执行中，请稍候…";
    case "terminal":
      return composerMode.value.status === "DONE"
        ? "任务已完成，点击「新会话」开始新任务"
        : "任务已失败，点击「新会话」重新提交";
  }
  return "";
});

const buttonLabel = computed(() => {
  switch (composerMode.value.kind) {
    case "idle": return "提交需求";
    case "clarifying": return "提交答复";
    case "reviewing": return "提交反馈";
    case "recoverable": return "重试";
    default: return "提交";
  }
});

const isLocked = computed(() => {
  switch (composerMode.value.kind) {
    case "running":
    case "terminal":
      return true;
    case "idle":
      return submitting.value;
    case "clarifying":
      return respondingClarify.value;
    case "reviewing":
      return respondingReview.value;
    case "recoverable":
      return respondingRetry.value;
  }
  return false;
});

const isApprovable = computed(() => composerMode.value.kind === "reviewing");
const isRecoverable = computed(() => composerMode.value.kind === "recoverable");
const categoryLabel = computed(() => {
  if (composerMode.value.kind !== "recoverable") return "";
  switch (composerMode.value.category) {
    case "TRANSIENT": return "临时故障，可立即重试";
    case "EXHAUSTED": return "自动诊断已尽力，需要你介入";
    default: return "可重试失败";
  }
});

watch(composerMode, () => {
  text.value = "";
});

function autoResize() {
  if (!ta.value) return;
  ta.value.style.height = "auto";
  const max = 240;
  ta.value.style.height = Math.min(max, ta.value.scrollHeight) + "px";
}

watch(text, () => nextTick(autoResize));

async function submit() {
  if (isLocked.value) return;
  const value = text.value.trim();

  if (composerMode.value.kind === "idle") {
    if (!value) return showToast("请先输入需求", "err");
    const id = await store.submitNewTask(value);
    if (id) {
      text.value = "";
      showToast("任务已提交", "ok");
    } else if (lastError.value) {
      showToast(lastError.value, "err");
    }
    return;
  }
  if (composerMode.value.kind === "clarifying") {
    if (!value) return showToast("请先输入答复", "err");
    const ok = await store.submitClarification(value);
    if (ok) { text.value = ""; showToast("已提交答复，任务恢复执行", "ok"); }
    else if (lastError.value) showToast(lastError.value, "err");
    return;
  }
  if (composerMode.value.kind === "reviewing") {
    if (!value) return showToast("请先输入反馈意见，或点击「通过」", "err");
    const ok = await store.submitSpecFeedback(value);
    if (ok) { text.value = ""; showToast("已提交反馈，Architect 正在修订", "ok"); }
    else if (lastError.value) showToast(lastError.value, "err");
    return;
  }
  if (composerMode.value.kind === "recoverable") {
    // 重试可以不带反馈
    const ok = await store.retryTask(value);
    if (ok) {
      text.value = "";
      showToast("已请求重试，任务正在恢复执行", "ok");
    } else if (lastError.value) {
      showToast(lastError.value, "err");
    }
  }
}

async function approve() {
  if (composerMode.value.kind !== "reviewing") return;
  const ok = await store.approveSpec();
  if (ok) showToast("规格已通过，流水线继续", "ok");
  else if (lastError.value) showToast(lastError.value, "err");
}

async function abandon() {
  if (composerMode.value.kind !== "recoverable") return;
  if (!confirm("确认放弃任务吗？放弃后任务将转为 FAILED 终态，不可恢复。")) return;
  const ok = await store.abandonTask();
  if (ok) showToast("任务已放弃", "ok");
  else if (lastError.value) showToast(lastError.value, "err");
}

function onKeydown(e: KeyboardEvent) {
  if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
    e.preventDefault();
    submit();
  }
}

function showToast(msg: string, kind: "ok" | "err") {
  toast.value = { msg, kind };
  setTimeout(() => { toast.value = null; }, 2400);
}
</script>

<template>
  <div class="border-t border-[var(--border-1)] bg-[var(--surface-0)] px-4 md:px-8 py-3">
    <div class="max-w-3xl mx-auto">
      <!-- mode hint -->
      <div
        v-if="composerMode.kind !== 'idle'"
        class="flex items-center gap-2 text-[11px] mb-1.5"
        data-testid="composer-mode-hint"
      >
        <span
          class="chip"
          :class="{
            'bg-amber-500/15 text-amber-500': composerMode.kind === 'clarifying' || composerMode.kind === 'reviewing',
            'bg-blue-500/15 text-blue-500': composerMode.kind === 'running',
            'bg-orange-500/15 text-orange-500': composerMode.kind === 'recoverable',
            'bg-emerald-500/15 text-emerald-500': composerMode.kind === 'terminal' && composerMode.status === 'DONE',
            'bg-rose-500/15 text-rose-500': composerMode.kind === 'terminal' && composerMode.status === 'FAILED',
          }"
        >
          <template v-if="composerMode.kind === 'clarifying'">⌛ 待你回答澄清问题</template>
          <template v-else-if="composerMode.kind === 'reviewing'">📋 待你审阅规格文档</template>
          <template v-else-if="composerMode.kind === 'running'">⚙ 任务执行中</template>
          <template v-else-if="composerMode.kind === 'recoverable'">
            🔄 {{ categoryLabel }}
            <span v-if="composerMode.autoRetryAttempts > 0" class="ml-1 opacity-70">
              · 已自动重试 {{ composerMode.autoRetryAttempts }} 次
            </span>
          </template>
          <template v-else-if="composerMode.kind === 'terminal'">
            {{ composerMode.status === "DONE" ? "✓ 任务已完成" : "✕ 任务已失败" }}
          </template>
        </span>
      </div>

      <!-- composer -->
      <div
        class="card flex items-end gap-2 p-2 transition-shadow"
        :class="isLocked ? 'opacity-60' : 'focus-within:shadow-md focus-within:border-brand-500/50'"
      >
        <textarea
          ref="ta"
          v-model="text"
          :placeholder="placeholder"
          :disabled="isLocked"
          rows="1"
          class="flex-1 resize-none bg-transparent outline-none text-sm leading-relaxed text-[var(--text-1)] placeholder:text-[var(--text-3)] py-2 px-2 min-h-[40px] max-h-60"
          @keydown="onKeydown"
          @input="autoResize"
          data-testid="composer-input"
        />
        <div class="flex items-center gap-1.5 pb-1 pr-1">
          <button
            v-if="isApprovable"
            class="btn-soft h-9"
            :disabled="respondingReview"
            @click="approve"
            data-testid="btn-approve"
            title="确认规格通过"
          ><span class="i-carbon-checkmark" /> 通过</button>

          <button
            v-if="isRecoverable"
            class="btn-soft h-9 hover:bg-rose-500/10 hover:text-rose-500"
            :disabled="respondingRetry"
            @click="abandon"
            data-testid="btn-abandon"
            title="放弃任务 → FAILED终态"
          ><span class="i-carbon-close" /> 放弃</button>

          <button
            class="btn-primary h-9"
            :disabled="isLocked || (composerMode.kind !== 'recoverable' && !text.trim())"
            @click="submit"
            data-testid="composer-submit"
          >
            <span v-if="submitting || respondingClarify || respondingReview || respondingRetry"
              class="w-3.5 h-3.5 border-2 border-white/40 border-t-white rounded-full animate-spin"></span>
            <span v-else>▶</span>
            {{ buttonLabel }}
          </button>
        </div>
      </div>
      <div class="text-[11px] text-[var(--text-3)] mt-1.5 px-1 flex items-center gap-2">
        <span>Ctrl / ⌘ + Enter 快速提交</span>
        <span v-if="composerMode.kind === 'reviewing'" class="ml-auto">
          留空可直接点击「通过」批准最新规格
        </span>
        <span v-else-if="composerMode.kind === 'recoverable'" class="ml-auto">
          留空也可直接重试；补充反馈会作为 Hint 注入下次运行
        </span>
      </div>
    </div>

    <!-- toast -->
    <Transition name="toast">
      <div
        v-if="toast"
        class="fixed bottom-24 left-1/2 -translate-x-1/2 px-4 py-2 rounded-lg shadow-lg text-sm font-medium z-50"
        :class="toast.kind === 'ok' ? 'bg-emerald-500 text-white' : 'bg-rose-500 text-white'"
        data-testid="toast"
      >{{ toast.msg }}</div>
    </Transition>
  </div>
</template>

<style scoped>
.toast-enter-active, .toast-leave-active { transition: all 0.25s ease; }
.toast-enter-from, .toast-leave-to { opacity: 0; transform: translate(-50%, 8px); }
</style>
