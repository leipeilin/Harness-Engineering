<script setup lang="ts">
import { computed } from "vue";
import { storeToRefs } from "pinia";
import { useTaskStore } from "@/stores/taskStore";
import { GATE_DEFS, gateIndex } from "@/types";

const store = useTaskStore();
const { currentTask } = storeToRefs(store);

interface NodeState {
  code: string;
  name: string;
  fullName: string;
  description: string;
  state: "done" | "active" | "pending" | "failed" | "review" | "clarify" | "recoverable";
}

const nodes = computed<NodeState[]>(() => {
  const t = currentTask.value;
  const cur = gateIndex(t?.current_gate);
  return GATE_DEFS.map((g, i) => {
    let state: NodeState["state"] = "pending";
    if (!t) {
      state = "pending";
    } else if (t.status === "DONE") {
      state = "done";
    } else if (t.status === "FAILED") {
      state = i < cur ? "done" : i === cur ? "failed" : "pending";
    } else if (t.status === "RECOVERABLE_FAILED") {
      state = i < cur ? "done" : i === cur ? "recoverable" : "pending";
    } else if (i < cur) {
      state = "done";
    } else if (i === cur) {
      if (t.status === "CLARIFYING") state = "clarify";
      else if (t.status === "REVIEWING") state = "review";
      else state = "active";
    }
    return { code: g.code, name: g.name, fullName: g.fullName, description: g.description, state };
  });
});

const progress = computed(() => {
  if (!currentTask.value) return 0;
  const idx = gateIndex(currentTask.value.current_gate);
  if (idx < 0) return 0;
  if (currentTask.value.status === "DONE") return 100;
  return Math.min(100, (idx / (GATE_DEFS.length - 1)) * 100);
});
</script>

<template>
  <aside
    class="flex flex-col h-full border-r border-[var(--border-1)] bg-[var(--surface-0)] w-64 shrink-0"
    data-testid="gate-timeline"
  >
    <div class="px-4 py-3 border-b border-[var(--border-1)]">
      <div class="text-xs uppercase tracking-wider text-[var(--text-3)] font-semibold">
        9-Gate Pipeline
      </div>
      <div class="mt-2 h-1 rounded-full bg-[var(--surface-2)] overflow-hidden">
        <div
          class="h-full bg-gradient-to-r from-brand-400 to-brand-600 transition-all duration-500"
          :style="{ width: progress + '%' }"
        />
      </div>
    </div>

    <ol class="flex-1 overflow-y-auto py-2 px-2 space-y-0.5">
      <li
        v-for="n in nodes"
        :key="n.code"
        class="relative flex items-start gap-3 rounded-lg px-2 py-2"
        :class="n.state === 'active' ? 'bg-brand-500/10' : ''"
        :data-testid="`gate-node-${n.code}`"
        :data-state="n.state"
      >
        <!-- Node dot + connector -->
        <div class="relative flex flex-col items-center">
          <span
            class="w-7 h-7 rounded-full grid place-items-center text-[11px] font-bold border-2 transition-colors"
            :class="{
              'bg-emerald-500 border-emerald-500 text-white': n.state === 'done',
              'bg-brand-500 border-brand-500 text-white animate-pulse': n.state === 'active',
              'bg-amber-500 border-amber-500 text-white': n.state === 'review' || n.state === 'clarify',
              'bg-orange-500 border-orange-500 text-white animate-pulse': n.state === 'recoverable',
              'bg-rose-500 border-rose-500 text-white': n.state === 'failed',
              'bg-[var(--surface-1)] border-[var(--border-1)] text-[var(--text-3)]': n.state === 'pending',
            }"
          >
            {{ n.code }}
          </span>
          <span
            class="absolute top-7 left-1/2 -translate-x-1/2 w-0.5 grow h-[calc(100%-1.75rem)]"
            :class="n.state === 'done' ? 'bg-emerald-500/40' : 'bg-[var(--border-1)]'"
            v-if="n.code !== 'G8'"
            :style="{ height: 'calc(100% - 0.5rem)' }"
          />
        </div>

        <div class="flex-1 min-w-0 pb-2">
          <div class="flex items-center gap-1.5">
            <span class="text-sm font-medium text-[var(--text-1)] truncate">{{ n.fullName }}</span>
            <span
              v-if="n.state === 'review'"
              class="chip bg-amber-500/15 text-amber-500"
            >待审阅</span>
            <span
              v-else-if="n.state === 'clarify'"
              class="chip bg-amber-500/15 text-amber-500"
            >待回复</span>
            <span
              v-else-if="n.state === 'active'"
              class="chip bg-brand-500/15 text-brand-500"
            >进行中</span>
            <span
              v-else-if="n.state === 'failed'"
              class="chip bg-rose-500/15 text-rose-500"
            >失败</span>
            <span
              v-else-if="n.state === 'recoverable'"
              class="chip bg-orange-500/15 text-orange-500"
            >可重试</span>
          </div>
          <div class="text-[11px] text-[var(--text-3)] mt-0.5 leading-snug">
            {{ n.description }}
          </div>
        </div>
      </li>
    </ol>
  </aside>
</template>
