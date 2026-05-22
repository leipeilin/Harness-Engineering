<script setup lang="ts">
import { onMounted, onUnmounted } from "vue";
import AppHeader from "@/components/AppHeader.vue";
import GateTimeline from "@/components/GateTimeline.vue";
import TaskSidebar from "@/components/TaskSidebar.vue";
import ChatStream from "@/components/ChatStream.vue";
import ChatComposer from "@/components/ChatComposer.vue";
import PreviewPanel from "@/components/PreviewPanel.vue";
import { useTaskStore } from "@/stores/taskStore";

const store = useTaskStore();

let pollTimer: number | undefined;

onMounted(() => {
  store.refreshTaskList();
  // 兜底轮询：每 30s 同步一次列表/统计（覆盖 SSE 漏推情况）
  pollTimer = window.setInterval(() => {
    store.refreshTaskList();
  }, 30000);
});

onUnmounted(() => {
  if (pollTimer) clearInterval(pollTimer);
});
</script>

<template>
  <div class="h-screen flex flex-col bg-[var(--bg)] text-[var(--text-1)]">
    <AppHeader />
    <main class="flex-1 flex min-h-0">
      <GateTimeline />
      <section class="flex-1 flex flex-col min-w-0 bg-[var(--bg)]">
        <ChatStream />
        <ChatComposer />
      </section>
      <TaskSidebar />
    </main>
    <PreviewPanel />
  </div>
</template>
