<script setup lang="ts">
import { computed, onMounted } from "vue";
import { storeToRefs } from "pinia";
import { useTaskStore } from "@/stores/taskStore";
import type { Task } from "@/types";

const store = useTaskStore();
const { tasks, currentTask } = storeToRefs(store);

onMounted(() => {
  store.refreshTaskList();
});

function statusBadge(t: Task) {
  switch (t.status) {
    case "DONE": return { cls: "bg-emerald-500/15 text-emerald-500", text: "完成" };
    case "FAILED": return { cls: "bg-rose-500/15 text-rose-500", text: "失败" };
    case "RECOVERABLE_FAILED": return { cls: "bg-orange-500/15 text-orange-500", text: "可重试" };
    case "CLARIFYING": return { cls: "bg-amber-500/15 text-amber-500", text: "澄清" };
    case "REVIEWING": return { cls: "bg-amber-500/15 text-amber-500", text: "审阅" };
    default: return { cls: "bg-blue-500/15 text-blue-500", text: "运行中" };
  }
}

function shortTime(s: string) {
  if (!s) return "";
  const d = new Date(s);
  if (isNaN(d.getTime())) return s;
  const today = new Date();
  if (d.toDateString() === today.toDateString()) {
    return d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
  }
  return d.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" });
}

function shortId(id: string) {
  return id.split("-").pop()?.slice(0, 6) ?? id.slice(0, 8);
}

const sorted = computed(() => tasks.value);
</script>

<template>
  <aside
    class="flex flex-col h-full border-l border-[var(--border-1)] bg-[var(--surface-0)] w-72 shrink-0"
    data-testid="task-sidebar"
  >
    <div class="flex items-center px-4 py-3 border-b border-[var(--border-1)]">
      <span class="text-xs uppercase tracking-wider text-[var(--text-3)] font-semibold flex-1">
        历史任务
      </span>
      <button
        class="btn-ghost h-7 px-2 text-xs"
        @click="store.refreshTaskList()"
        title="刷新"
        data-testid="btn-refresh-tasks"
      >↻</button>
    </div>

    <div
      v-if="sorted.length === 0"
      class="flex-1 grid place-items-center text-sm text-[var(--text-3)] px-6 text-center"
    >
      <div>
        <div class="text-3xl mb-2 opacity-60">📋</div>
        <div>暂无历史任务</div>
        <div class="text-xs mt-1">在下方输入需求开始</div>
      </div>
    </div>

    <ul v-else class="flex-1 overflow-y-auto py-2 px-2 space-y-1" data-testid="task-list">
      <li
        v-for="t in sorted"
        :key="t.id"
        class="rounded-lg px-3 py-2.5 cursor-pointer transition-colors border border-transparent hover:bg-[var(--surface-2)]"
        :class="currentTask?.id === t.id ? 'bg-[var(--surface-2)] border-brand-500/40' : ''"
        @click="store.selectTask(t.id)"
        :data-testid="`task-item-${t.id}`"
      >
        <div class="flex items-center gap-1.5 mb-1">
          <span :class="['chip', statusBadge(t).cls]">{{ statusBadge(t).text }}</span>
          <span class="chip bg-[var(--surface-2)] text-[var(--text-2)]">{{ (t.current_gate || "").split("_")[0] || "G0" }}</span>
          <span class="ml-auto text-[10px] text-[var(--text-3)]">{{ shortTime(t.updated_at) }}</span>
        </div>
        <div
          class="text-sm text-[var(--text-1)] line-clamp-2 leading-snug"
          :title="t.title"
        >{{ t.title || `任务 ${shortId(t.id)}` }}</div>
        <div class="mt-1 flex items-center text-[10px] text-[var(--text-3)] gap-2">
          <span>${{ t.cost_used_usd.toFixed(4) }}</span>
          <span>·</span>
          <span class="font-mono">{{ shortId(t.id) }}</span>
        </div>
      </li>
    </ul>
  </aside>
</template>

<style scoped>
.line-clamp-2 {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
</style>
