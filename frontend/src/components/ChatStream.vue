<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { storeToRefs } from "pinia";
import { useTaskStore } from "@/stores/taskStore";
import { GATE_DEFS } from "@/types";
import MarkdownView from "./MarkdownView.vue";
import SpecCard from "./SpecCard.vue";

const store = useTaskStore();
const { messages, currentTask, loadingTask } = storeToRefs(store);

const scrollEl = ref<HTMLDivElement | null>(null);

watch(messages, async () => {
  await nextTick();
  // 自动滚到底部
  if (scrollEl.value) {
    scrollEl.value.scrollTop = scrollEl.value.scrollHeight;
  }
}, { deep: true });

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

const isEmpty = computed(() => !currentTask.value && messages.value.length === 0);
</script>

<template>
  <div
    class="flex-1 overflow-y-auto px-4 md:px-8 py-6"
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
        </div>
      </template>
    </div>
  </div>
</template>
