<script setup lang="ts">
/**
 * P3：代码版本时间轴卡片（chat timeline 上的"分叉点"小卡）。
 *
 * - 点击展开 → 拉取该版本完整 detail（含 unified diff），用 diff2html 渲染
 * - 折叠态保持小尺寸，不抢占阅读节奏
 */
import { ref } from "vue";
import * as Diff2Html from "diff2html";
import "diff2html/bundles/css/diff2html.min.css";
import { api } from "@/api";
import type { CodeRevisionDetail, CodeRevisionSummary } from "@/types";

const props = defineProps<{ revision: CodeRevisionSummary }>();

const expanded = ref(false);
const detail = ref<CodeRevisionDetail | null>(null);
const loading = ref(false);
const errMsg = ref<string | null>(null);

async function toggle() {
  if (expanded.value) {
    expanded.value = false;
    return;
  }
  expanded.value = true;
  if (detail.value) return;
  loading.value = true;
  errMsg.value = null;
  try {
    detail.value = await api.getCodeRevision(props.revision.task_id, props.revision.version);
  } catch (e: any) {
    errMsg.value = e?.detail || e?.message || String(e);
  } finally {
    loading.value = false;
  }
}

function renderedDiff(diff: string): string {
  if (!diff) return '<div class="text-[11px] text-[var(--text-3)] px-2 py-3">无差异内容（首版或无文件变更）</div>';
  try {
    return Diff2Html.html(diff, {
      drawFileList: true,
      matching: "lines",
      outputFormat: "side-by-side",
      colorScheme: "auto",
    } as any);
  } catch {
    return `<pre class="text-[11px] whitespace-pre-wrap">${escapeHtml(diff)}</pre>`;
  }
}

function escapeHtml(s: string): string {
  return s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function triggerLabel(t: string): string {
  switch (t) {
    case "generator": return "Generator 生成";
    case "manual":    return "手工调整";
    case "debugger":  return "Debugger 修复";
    default:          return t;
  }
}
function triggerColor(t: string): string {
  switch (t) {
    case "generator": return "bg-brand-500/15 text-brand-500";
    case "manual":    return "bg-amber-500/15 text-amber-500";
    case "debugger":  return "bg-emerald-500/15 text-emerald-500";
    default:          return "bg-[var(--surface-2)] text-[var(--text-3)]";
  }
}
</script>

<template>
  <div
    class="card border-[var(--border-1)] hover:border-brand-500/40 transition-colors"
    data-testid="card-code-revision"
  >
    <!-- 头部：分叉点徽标 + 摘要 + 展开按钮 -->
    <button
      class="w-full flex items-center gap-3 px-3 py-2 text-left"
      @click="toggle"
    >
      <!-- 分叉点小圆圈 -->
      <span class="relative w-6 h-6 shrink-0">
        <span class="absolute inset-0 rounded-full border-2 border-brand-500"></span>
        <span class="absolute inset-1.5 rounded-full bg-brand-500"></span>
      </span>
      <div class="flex-1 min-w-0">
        <div class="flex flex-wrap items-center gap-2">
          <span class="text-xs font-semibold text-[var(--text-1)]">
            v{{ revision.version }} · 代码版本
          </span>
          <span
            class="chip text-[10px] px-1.5"
            :class="triggerColor(revision.trigger)"
          >
            {{ triggerLabel(revision.trigger) }}
          </span>
          <span class="text-[11px] text-[var(--text-3)]">
            {{ revision.summary }} · {{ revision.file_count }} files
          </span>
        </div>
      </div>
      <span class="text-[11px] text-[var(--text-3)]">{{ expanded ? "▾" : "▸" }}</span>
    </button>

    <!-- 展开：diff 渲染 -->
    <div
      v-if="expanded"
      class="border-t border-[var(--border-1)] px-3 py-3 bg-[var(--surface-2)]"
    >
      <div v-if="loading" class="text-xs text-[var(--text-3)]">加载 diff 中…</div>
      <div v-else-if="errMsg" class="text-xs text-rose-500">读取失败：{{ errMsg }}</div>
      <div
        v-else-if="detail"
        class="prose prose-invert prose-sm max-w-none [&_.d2h-file-header]:text-[12px] [&_.d2h-code-line]:text-[12px]"
        v-html="renderedDiff(detail.diff_unified)"
      ></div>
    </div>
  </div>
</template>
