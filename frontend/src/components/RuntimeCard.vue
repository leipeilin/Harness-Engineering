<script setup lang="ts">
/**
 * P1：沙箱运行卡 (RuntimeCard)
 *
 * 展示 G7_5_Sandbox 阶段的 RuntimeReport，按 failure_class 显示不同的标题/色板/操作。
 * - ok                   → 绿色，给一个"打开预览"按钮（preview_url 存在时）
 * - boot_fail            → 橙色，提示业务代码启动失败
 * - runtime_business_err → 橙色，提示 HTTP 探活返回业务异常
 * - env_fail             → 红色，提示沙箱环境问题
 * - disabled / unsupported → 灰色，仅说明性
 */
import { computed, ref } from "vue";
import type { RuntimeReport } from "@/types";
import { usePreviewStore } from "@/stores/previewStore";

const props = defineProps<{ runtime: RuntimeReport; taskId?: string | null }>();

const previewStore = usePreviewStore();
const showLog = ref(false);

function openPreview() {
  if (!props.taskId) return;
  previewStore.open(props.taskId);
}

const palette = computed(() => {
  switch (props.runtime.failure_class) {
    case "ok":
      return {
        border: "border-emerald-500/40",
        bgIcon: "bg-emerald-500/15 text-emerald-500",
        title: "text-emerald-500",
        icon: "▶",
      };
    case "env_fail":
      return {
        border: "border-rose-500/40",
        bgIcon: "bg-rose-500/15 text-rose-500",
        title: "text-rose-500",
        icon: "⚠",
      };
    case "boot_fail":
    case "runtime_business_err":
      return {
        border: "border-orange-500/40",
        bgIcon: "bg-orange-500/15 text-orange-500",
        title: "text-orange-500",
        icon: "⚠",
      };
    case "disabled":
    case "unsupported":
    default:
      return {
        border: "border-[var(--border-1)]",
        bgIcon: "bg-[var(--surface-2)] text-[var(--text-3)]",
        title: "text-[var(--text-2)]",
        icon: "ℹ",
      };
  }
});

const titleText = computed(() => {
  switch (props.runtime.failure_class) {
    case "ok":              return "沙箱启动成功，可以预览";
    case "env_fail":        return "沙箱环境异常";
    case "boot_fail":       return "代码启动失败（沙箱无法把进程跑起来）";
    case "runtime_business_err": return "进程已启动，但 HTTP 探活返回了异常状态";
    case "disabled":        return "沙箱已禁用（sandbox.enabled=false）";
    case "unsupported":     return "本任务暂不支持沙箱预览";
    default:                return "沙箱运行结果";
  }
});

const subtitleText = computed(() => {
  const r = props.runtime;
  const parts: string[] = [];
  if (r.runtime_kind && r.runtime_kind !== "unknown") parts.push(`类型 ${r.runtime_kind}`);
  if (r.isolation) parts.push(`隔离 ${r.isolation}`);
  if (r.duration_sec > 0) parts.push(`耗时 ${r.duration_sec.toFixed(1)}s`);
  if (r.env_retry_count > 0) parts.push(`本地重试 ${r.env_retry_count} 次`);
  return parts.join(" · ");
});
</script>

<template>
  <div
    class="card p-4 space-y-3"
    :class="palette.border"
    data-testid="card-runtime"
  >
    <!-- 标题区 -->
    <div class="flex items-start gap-3">
      <div
        class="w-10 h-10 shrink-0 rounded-full grid place-items-center text-xl"
        :class="palette.bgIcon"
      >
        {{ palette.icon }}
      </div>
      <div class="flex-1 min-w-0">
        <div class="flex flex-wrap items-center gap-2">
          <span class="font-semibold text-sm" :class="palette.title">{{ titleText }}</span>
          <span
            v-if="runtime.failure_class !== 'ok'"
            class="chip text-[11px] bg-[var(--surface-2)] text-[var(--text-3)]"
          >
            {{ runtime.failure_class }}
          </span>
        </div>
        <div v-if="subtitleText" class="text-[11px] text-[var(--text-3)] mt-0.5">
          {{ subtitleText }}
        </div>
      </div>
    </div>

    <!-- 错误摘要 / 给用户的提示 -->
    <div v-if="runtime.error_message" class="space-y-1">
      <div class="text-[11px] font-medium text-[var(--text-3)] uppercase tracking-wider">
        错误摘要
      </div>
      <div
        class="text-xs text-[var(--text-2)] bg-[var(--surface-2)] rounded-md px-3 py-2 whitespace-pre-wrap break-words"
        data-testid="runtime-error"
      >
        {{ runtime.error_message }}
      </div>
    </div>

    <!-- 预览入口（仅 ok 且有 preview_url） -->
    <div v-if="runtime.failure_class === 'ok' && runtime.preview_url" class="flex items-center gap-2 flex-wrap">
      <button
        v-if="taskId"
        type="button"
        class="px-3 py-1.5 rounded-md bg-emerald-600 text-white text-xs font-medium hover:bg-emerald-500 transition-colors"
        data-testid="runtime-open-preview"
        @click="openPreview"
      >
        🔗 在面板中预览
      </button>
      <a
        :href="runtime.preview_url"
        target="_blank"
        rel="noopener noreferrer"
        class="text-[11px] text-[var(--text-3)] underline decoration-dotted"
        data-testid="runtime-open-preview-direct"
        title="直接在新标签页打开（仅在沙箱还活着时可用）"
      >
        直接跳转 {{ runtime.preview_url }}
      </a>
      <span
        v-if="runtime.probe_status_code"
        class="text-[11px] text-[var(--text-3)]"
      >
        探活 HTTP {{ runtime.probe_status_code }}
      </span>
    </div>

    <!-- Debugger 提示（仅业务侧失败展示） -->
    <div
      v-if="runtime.debugger_hint && (runtime.failure_class === 'boot_fail' || runtime.failure_class === 'runtime_business_err')"
      class="space-y-1"
    >
      <div class="text-[11px] font-medium text-[var(--text-3)] uppercase tracking-wider">
        💡 Debugger 提示
      </div>
      <div class="text-xs text-[var(--text-2)] bg-emerald-500/5 border border-emerald-500/20 rounded-md px-3 py-2 whitespace-pre-wrap break-words">
        {{ runtime.debugger_hint }}
      </div>
    </div>

    <!-- 折叠日志 -->
    <div v-if="runtime.log_tail" class="text-[11px]">
      <button
        type="button"
        class="text-brand-500 hover:text-brand-400 transition-colors flex items-center gap-1"
        @click="showLog = !showLog"
      >
        {{ showLog ? "▾ 收起" : "▸ 查看运行日志" }}
      </button>
      <pre
        v-if="showLog"
        class="mt-2 p-3 bg-[var(--surface-2)] rounded-md font-mono text-[11px] leading-relaxed whitespace-pre-wrap break-words max-h-80 overflow-y-auto"
        data-testid="runtime-log-tail"
      >{{ runtime.log_tail }}</pre>
    </div>
  </div>
</template>
