<script setup lang="ts">
/**
 * P2：实时预览侧拉抽屉。
 *
 * 通过 previewStore 控制，由全局 RuntimeCard "打开预览"按钮触发。
 * - iframe src 指向后端反代路径 /api/tasks/{tid}/preview/proxy/
 * - 提供刷新 / 在新标签打开 / 停止三个动作
 */
import { computed } from "vue";
import { usePreviewStore } from "@/stores/previewStore";

const previewStore = usePreviewStore();

const iframeSrc = computed(() => {
  const s = previewStore.state;
  if (s.kind !== "running" || !previewStore.openTaskId) return "";
  // 加上 reloadNonce 让刷新强制重载
  return `${s.proxyPath}?_=${previewStore.reloadNonce}`;
});

function handleRefresh() {
  previewStore.bumpReload();
}

async function handleStop() {
  await previewStore.stop();
}

function handleClose() {
  previewStore.close();
}

async function handleRetry() {
  await previewStore.start();
}

const newTabHref = computed(() => {
  const s = previewStore.state;
  if (s.kind !== "running") return "";
  return s.proxyPath;  // 直接用反代路径，浏览器会同源打开
});
</script>

<template>
  <Transition name="slide">
    <div
      v-if="previewStore.isOpen"
      class="fixed top-0 right-0 h-full w-[640px] max-w-[90vw] bg-[var(--surface-1)] border-l border-[var(--border-1)] shadow-2xl z-50 flex flex-col"
      data-testid="preview-panel"
    >
      <!-- 顶部工具栏 -->
      <div class="flex items-center gap-2 px-4 py-3 border-b border-[var(--border-1)] bg-[var(--surface-2)]">
        <span class="text-sm font-semibold text-[var(--text-1)] flex-1 truncate">
          🪟 实时预览
          <span
            v-if="previewStore.state.kind === 'running'"
            class="ml-2 text-[11px] text-[var(--text-3)] font-normal"
          >
            127.0.0.1:{{ previewStore.state.port }}
          </span>
        </span>

        <!-- 状态徽标 -->
        <span
          v-if="previewStore.state.kind === 'starting'"
          class="text-[11px] px-2 py-0.5 rounded bg-amber-500/15 text-amber-500"
        >
          启动中...
        </span>
        <span
          v-else-if="previewStore.state.kind === 'running'"
          class="text-[11px] px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-500"
        >
          运行中
        </span>
        <span
          v-else-if="previewStore.state.kind === 'failed'"
          class="text-[11px] px-2 py-0.5 rounded bg-rose-500/15 text-rose-500"
        >
          失败
        </span>

        <button
          v-if="previewStore.state.kind === 'running'"
          class="text-[11px] px-2 py-1 rounded hover:bg-[var(--surface-3)] text-[var(--text-2)]"
          title="刷新"
          @click="handleRefresh"
        >
          🔄
        </button>
        <a
          v-if="previewStore.state.kind === 'running'"
          :href="newTabHref"
          target="_blank"
          rel="noopener"
          class="text-[11px] px-2 py-1 rounded hover:bg-[var(--surface-3)] text-[var(--text-2)]"
          title="新标签页打开"
        >
          ⧉
        </a>
        <button
          v-if="previewStore.state.kind === 'running' || previewStore.state.kind === 'starting'"
          class="text-[11px] px-2 py-1 rounded hover:bg-rose-500/15 text-rose-500"
          title="停止预览"
          @click="handleStop"
        >
          ⏹
        </button>
        <button
          class="text-[11px] px-2 py-1 rounded hover:bg-[var(--surface-3)] text-[var(--text-3)]"
          title="关闭抽屉"
          @click="handleClose"
        >
          ✕
        </button>
      </div>

      <!-- 内容区 -->
      <div class="flex-1 min-h-0 bg-[var(--surface-2)]">
        <!-- 启动中 -->
        <div
          v-if="previewStore.state.kind === 'starting'"
          class="h-full grid place-items-center text-sm text-[var(--text-3)]"
        >
          <div class="text-center space-y-2">
            <div class="text-3xl animate-pulse">🪐</div>
            <div>正在启动沙箱...</div>
            <div class="text-[11px] text-[var(--text-3)]">
              冷启动可能需要 10-90s（依赖安装 / 服务监听）
            </div>
          </div>
        </div>

        <!-- 失败 -->
        <div
          v-else-if="previewStore.state.kind === 'failed'"
          class="h-full overflow-y-auto p-4 space-y-3"
        >
          <div class="card border-rose-500/40 p-3">
            <div class="text-sm font-semibold text-rose-500 mb-2">
              ⚠ 预览启动失败
              <span
                v-if="previewStore.state.failureClass"
                class="ml-2 chip text-[11px] bg-[var(--surface-2)] text-[var(--text-3)]"
              >
                {{ previewStore.state.failureClass }}
              </span>
            </div>
            <div class="text-xs text-[var(--text-2)] whitespace-pre-wrap break-words">
              {{ previewStore.state.errorMessage }}
            </div>
          </div>
          <pre
            v-if="previewStore.state.logTail"
            class="text-[11px] font-mono p-3 bg-[var(--surface-1)] rounded-md border border-[var(--border-1)] whitespace-pre-wrap break-words max-h-80 overflow-y-auto"
          >{{ previewStore.state.logTail }}</pre>
          <button
            class="px-3 py-1.5 rounded-md bg-brand-600 text-white text-xs font-medium hover:bg-brand-500"
            @click="handleRetry"
          >
            重试启动
          </button>
        </div>

        <!-- 运行中 -->
        <iframe
          v-else-if="previewStore.state.kind === 'running'"
          :src="iframeSrc"
          class="w-full h-full border-0 bg-white"
          sandbox="allow-scripts allow-same-origin allow-forms allow-popups"
          referrerpolicy="no-referrer"
          data-testid="preview-iframe"
        ></iframe>

        <!-- idle (理论上不会持久看到这个状态) -->
        <div
          v-else
          class="h-full grid place-items-center text-sm text-[var(--text-3)]"
        >
          预览未启动
        </div>
      </div>
    </div>
  </Transition>
</template>

<style scoped>
.slide-enter-active,
.slide-leave-active {
  transition: transform 200ms ease;
}
.slide-enter-from,
.slide-leave-to {
  transform: translateX(100%);
}
</style>
