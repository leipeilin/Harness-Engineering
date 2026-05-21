<script setup lang="ts">
/**
 * Phase 3：Generator 一轮代码变更补丁卡。
 *
 * - 标题区：显示轮次、是否 rewind、ops 统计、生成时间、Generator 对 Debugger 的回应
 * - 文件清单：每条 op + 增/删行数；点击文件可展开 diff2html 渲染的 unified diff
 * - 懒加载：列表接口本身不带 diff 文本，首次展开时按 round 拉取完整 patch_set
 */
import { computed, ref, watch } from "vue";
import { useTaskStore } from "@/stores/taskStore";
import { html as diff2html } from "diff2html";
import "diff2html/bundles/css/diff2html.min.css";
import type { PatchEntry, PatchOp, PatchSet, PatchSetSummary } from "@/types";

const props = defineProps<{ patchSet: PatchSet | PatchSetSummary }>();

const store = useTaskStore();
const expanded = ref(false);
const loading = ref(false);
const fullSet = ref<PatchSet | null>(null);
const expandedFiles = ref<Set<string>>(new Set());

// 第一次展开卡片时按需懒加载完整 diff（list 接口不带 diff 文本）
async function toggleExpand() {
  expanded.value = !expanded.value;
  if (expanded.value && !fullSet.value) {
    loading.value = true;
    try {
      const ps = await store.loadPatchSetByRound(props.patchSet.round);
      if (ps) fullSet.value = ps;
    } finally {
      loading.value = false;
    }
  }
}

function toggleFile(path: string) {
  if (expandedFiles.value.has(path)) {
    expandedFiles.value.delete(path);
  } else {
    expandedFiles.value.add(path);
  }
  // 强制响应式更新（Set 不深观测）
  expandedFiles.value = new Set(expandedFiles.value);
}

const files = computed<PatchEntry[]>(() => {
  const src = (fullSet.value || props.patchSet) as PatchSet;
  return src.files || [];
});

const summaryChips = computed(() => {
  const s = (props.patchSet.summary || {}) as Record<string, number>;
  const out: { label: string; count: number; cls: string }[] = [];
  if (s.add) out.push({ label: "新增", count: s.add, cls: "bg-emerald-500/15 text-emerald-500" });
  if (s.modify) out.push({ label: "修改", count: s.modify, cls: "bg-amber-500/15 text-amber-500" });
  if (s.delete) out.push({ label: "删除", count: s.delete, cls: "bg-rose-500/15 text-rose-500" });
  if (s.keep) out.push({ label: "保留", count: s.keep, cls: "bg-[var(--surface-2)] text-[var(--text-3)]" });
  return out;
});

const opStyle = (op: PatchOp): string => {
  switch (op) {
    case "add":    return "bg-emerald-500/15 text-emerald-500 border-emerald-500/30";
    case "modify": return "bg-amber-500/15 text-amber-500 border-amber-500/30";
    case "delete": return "bg-rose-500/15 text-rose-500 border-rose-500/30";
    case "keep":   return "bg-[var(--surface-2)] text-[var(--text-3)] border-[var(--border-1)]";
  }
};

const opLabel = (op: PatchOp): string =>
  ({ add: "新增", modify: "修改", delete: "删除", keep: "保留" })[op];

function fmtTime(iso: string) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

// diff2html 输出（按文件懒渲染）
const diffHtmlCache = ref<Record<string, string>>({});
function renderDiff(file: PatchEntry): string {
  if (!file.diff) return "";
  if (diffHtmlCache.value[file.path]) return diffHtmlCache.value[file.path];
  const out = diff2html(file.diff, {
    drawFileList: false,
    matching: "lines",
    outputFormat: "side-by-side",
  });
  diffHtmlCache.value[file.path] = out;
  return out;
}

// 当 fullSet 加载完成 → 清掉旧缓存（防止首次只渲染了占位）
watch(fullSet, () => {
  diffHtmlCache.value = {};
});
</script>

<template>
  <div
    class="card border-blue-500/40 p-4 space-y-3"
    data-testid="card-patch-set"
  >
    <!-- 标题区 -->
    <div class="flex items-start gap-3">
      <div class="w-10 h-10 shrink-0 rounded-full bg-blue-500/15 grid place-items-center text-blue-500 text-xl">
        🔧
      </div>
      <div class="flex-1 min-w-0">
        <div class="flex flex-wrap items-center gap-2">
          <span class="font-semibold text-sm text-[var(--text-1)]">
            代码变更 #{{ patchSet.round }}
          </span>
          <span
            v-if="patchSet.is_rewind"
            class="chip bg-orange-500/15 text-orange-500 text-[11px]"
          >
            Rewind 修复
          </span>
          <span
            v-else
            class="chip bg-emerald-500/15 text-emerald-500 text-[11px]"
          >
            首次生成
          </span>
          <span class="text-[11px] text-[var(--text-3)] ml-auto">
            {{ fmtTime(patchSet.generated_at) }}
          </span>
        </div>
        <!-- ops 统计 -->
        <div class="flex flex-wrap items-center gap-1.5 mt-1.5">
          <span
            v-for="chip in summaryChips"
            :key="chip.label"
            class="chip text-[11px]"
            :class="chip.cls"
          >
            {{ chip.label }} {{ chip.count }}
          </span>
          <span class="text-[11px] text-[var(--text-3)]">
            · 共 {{ patchSet.file_count }} 个文件
          </span>
        </div>
      </div>
    </div>

    <!-- response_to_debugger（仅 rewind 轮显示） -->
    <div
      v-if="patchSet.is_rewind && patchSet.response_to_debugger"
      class="space-y-1"
    >
      <div class="text-[11px] font-medium text-[var(--text-3)] uppercase tracking-wider">
        💬 Generator 对反馈的回应
      </div>
      <div
        class="text-xs text-[var(--text-2)] bg-emerald-500/5 border border-emerald-500/20 rounded-md px-3 py-2 whitespace-pre-wrap break-words"
        data-testid="patch-response"
      >
        {{ patchSet.response_to_debugger }}
      </div>
    </div>

    <!-- 展开按钮 -->
    <button
      type="button"
      class="text-[11px] text-brand-500 hover:text-brand-400 transition-colors flex items-center gap-1"
      data-testid="patch-toggle-expand"
      @click="toggleExpand"
    >
      <span>{{ expanded ? "▾ 收起" : "▸ 查看变更详情" }}</span>
      <span v-if="loading" class="text-[var(--text-3)]">加载中…</span>
    </button>

    <!-- 文件清单 -->
    <div v-if="expanded" class="space-y-2">
      <div
        v-for="file in files"
        :key="file.path"
        class="rounded-md border border-[var(--border-1)] bg-[var(--surface-1)] overflow-hidden"
      >
        <button
          type="button"
          class="w-full flex items-center gap-2 px-3 py-2 hover:bg-[var(--surface-2)] transition-colors text-left"
          @click="toggleFile(file.path)"
        >
          <span
            class="chip text-[10px] border"
            :class="opStyle(file.op)"
          >
            {{ opLabel(file.op) }}
          </span>
          <span class="text-xs font-mono text-[var(--text-1)] truncate flex-1">
            {{ file.path }}
          </span>
          <span
            v-if="file.added > 0 || file.removed > 0"
            class="text-[11px] font-mono whitespace-nowrap"
          >
            <span class="text-emerald-500">+{{ file.added }}</span>
            <span class="text-[var(--text-3)] mx-1">/</span>
            <span class="text-rose-500">-{{ file.removed }}</span>
          </span>
          <span class="text-[11px] text-[var(--text-3)] w-4 text-center">
            {{ expandedFiles.has(file.path) ? "▾" : "▸" }}
          </span>
        </button>

        <!-- diff 内容 -->
        <div
          v-if="expandedFiles.has(file.path)"
          class="border-t border-[var(--border-1)]"
        >
          <div
            v-if="file.op === 'keep'"
            class="px-3 py-2 text-[11px] text-[var(--text-3)] italic"
          >
            （此文件本轮未发生改动）
          </div>
          <div
            v-else-if="file.diff"
            class="diff2html-host text-[12px] overflow-x-auto"
            v-html="renderDiff(file)"
          />
          <div
            v-else
            class="px-3 py-2 text-[11px] text-[var(--text-3)] italic"
          >
            正在加载 diff…
          </div>
        </div>
      </div>

      <div
        v-if="files.length === 0"
        class="text-[11px] text-[var(--text-3)] italic px-3 py-2"
      >
        本轮无文件变更
      </div>
    </div>
  </div>
</template>

<style scoped>
/* diff2html 内置样式与项目主题色尽量协调 */
:deep(.d2h-file-header) {
  display: none !important; /* 我们自己画文件头 */
}
:deep(.d2h-wrapper) {
  background: var(--surface-1, #fff);
}
:deep(.d2h-code-line) {
  font-size: 11px;
  line-height: 1.4;
}
:deep(.d2h-code-side-line),
:deep(.d2h-code-line) {
  white-space: pre;
}
</style>
