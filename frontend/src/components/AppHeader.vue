<script setup lang="ts">
import { computed } from "vue";
import { storeToRefs } from "pinia";
import { useTaskStore } from "@/stores/taskStore";

const store = useTaskStore();
const { stats } = storeToRefs(store);

const cost = computed(() => stats.value.total_cost_usd.toFixed(4));
</script>

<template>
  <header
    class="flex items-center gap-4 px-5 h-14 border-b border-[var(--border-1)] bg-[var(--surface-0)]"
    data-testid="app-header"
  >
    <!-- Logo -->
    <div class="flex items-center gap-2 select-none" @click="store.newSession()" role="button">
      <div
        class="w-8 h-8 rounded-lg bg-gradient-to-br from-brand-500 to-brand-700 grid place-items-center text-white font-bold shadow-sm"
      >
        ⚙
      </div>
      <div class="leading-tight">
        <div class="text-sm font-semibold text-[var(--text-1)]">Harness Engineering</div>
        <div class="text-[11px] text-[var(--text-3)]">9-Gate Multi-Agent Platform</div>
      </div>
    </div>

    <!-- Stats -->
    <div class="ml-auto flex items-center gap-2 text-xs text-[var(--text-2)]">
      <span class="chip bg-emerald-500/10 text-emerald-500" data-testid="stat-done">
        <span class="w-1.5 h-1.5 rounded-full bg-emerald-500"></span>
        Done {{ stats.done }}
      </span>
      <span class="chip bg-blue-500/10 text-blue-500" data-testid="stat-running">
        <span class="w-1.5 h-1.5 rounded-full bg-blue-500"></span>
        Running {{ stats.running }}
      </span>
      <span class="chip bg-rose-500/10 text-rose-500" data-testid="stat-failed">
        <span class="w-1.5 h-1.5 rounded-full bg-rose-500"></span>
        Failed {{ stats.failed }}
      </span>
      <span class="chip bg-amber-500/10 text-amber-500" data-testid="stat-cost">
        <span>$</span>{{ cost }}
      </span>
    </div>

    <button
      class="btn-ghost"
      title="新建任务"
      @click="store.newSession()"
      data-testid="btn-new-session"
    >
      <span class="i-carbon-add" /> 新会话
    </button>
  </header>
</template>
