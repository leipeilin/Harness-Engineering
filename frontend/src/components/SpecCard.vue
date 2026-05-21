<script setup lang="ts">
import { computed, ref } from "vue";
import { storeToRefs } from "pinia";
import { useTaskStore } from "@/stores/taskStore";
import MarkdownView from "./MarkdownView.vue";

type Tab = "spec" | "interfaces" | "feasibility" | "impl_plan";

const store = useTaskStore();
const { currentRevision, revisionList, viewingRevisionVersion } = storeToRefs(store);

const tab = ref<Tab>("spec");
const showHistory = ref(false);

const tabDefs: { k: Tab; label: string }[] = [
  { k: "spec", label: "规格" },
  { k: "interfaces", label: "接口" },
  { k: "feasibility", label: "可行性" },
  { k: "impl_plan", label: "实现方案" },
];

const isViewingHistorical = computed(() => {
  if (!revisionList.value.length) return false;
  const latest = revisionList.value[0];
  return viewingRevisionVersion.value !== latest.version;
});

const content = computed(() => {
  const r = currentRevision.value;
  if (!r) return "";
  switch (tab.value) {
    case "spec": return r.spec_content;
    case "interfaces": return r.interfaces_content;
    case "feasibility": return r.feasibility_content;
    case "impl_plan": return r.impl_plan_content || "";
  }
});

// 当前 tab 对应的内容是否完全为空（用于"实现方案"在老任务上的占位提示）
const isEmptyContent = computed(() => !content.value || !content.value.trim());

function statusText(s: string) {
  switch (s) {
    case "PENDING_REVIEW": return "待审阅";
    case "APPROVED": return "已通过";
    case "REJECTED": return "已驳回";
    case "REVISED": return "已修订";
    default: return s;
  }
}

function backToLatest() {
  if (!revisionList.value.length) return;
  store.viewRevision(revisionList.value[0].version);
}
</script>

<template>
  <div class="card overflow-hidden" data-testid="spec-card">
    <!-- header -->
    <div class="px-4 py-3 border-b border-[var(--border-1)] flex items-center gap-2 flex-wrap">
      <div class="flex items-center gap-2">
        <span class="i-carbon-document text-brand-500 text-base" />
        <span class="font-semibold text-sm">规格文档</span>
        <span
          v-if="currentRevision"
          class="chip bg-brand-500/15 text-brand-500"
        >v{{ currentRevision.version }}</span>
        <span
          v-if="currentRevision"
          class="chip bg-[var(--surface-2)] text-[var(--text-2)]"
        >{{ statusText(currentRevision.status) }}</span>
      </div>

      <!-- 历史版本切换 -->
      <div class="ml-auto relative" v-if="revisionList.length > 1">
        <button
          class="btn-soft h-7 px-2 text-xs"
          @click="showHistory = !showHistory"
          data-testid="btn-show-revisions"
        >
          <span class="i-carbon-version" /> 历史版本 ({{ revisionList.length }})
        </button>
        <div
          v-if="showHistory"
          class="absolute right-0 top-9 z-10 w-72 max-h-72 overflow-y-auto card p-1"
        >
          <button
            v-for="r in revisionList"
            :key="r.version"
            class="w-full text-left rounded-md px-3 py-2 hover:bg-[var(--surface-2)] flex flex-col gap-0.5"
            :class="viewingRevisionVersion === r.version ? 'bg-[var(--surface-2)]' : ''"
            @click="() => { store.viewRevision(r.version); showHistory = false; }"
            :data-testid="`revision-item-${r.version}`"
          >
            <div class="flex items-center gap-1.5">
              <span class="font-semibold text-sm">v{{ r.version }}</span>
              <span class="chip bg-[var(--surface-2)] text-[var(--text-2)]">{{ statusText(r.status) }}</span>
              <span class="ml-auto text-[10px] text-[var(--text-3)]">{{ r.created_at.replace("T", " ").slice(0, 16) }}</span>
            </div>
            <div
              v-if="r.feedback"
              class="text-[11px] text-[var(--text-3)] line-clamp-1"
              :title="r.feedback"
            >反馈：{{ r.feedback }}</div>
          </button>
        </div>
      </div>
    </div>

    <!-- 历史版本预览提醒 -->
    <div
      v-if="isViewingHistorical"
      class="px-4 py-2 bg-amber-500/10 text-amber-600 text-xs flex items-center gap-2 border-b border-[var(--border-1)]"
    >
      <span class="i-carbon-warning" />
      你正在查看历史版本 v{{ viewingRevisionVersion }}（最新版本为 v{{ revisionList[0]?.version }}）
      <button class="ml-auto underline" @click="backToLatest">返回最新</button>
    </div>

    <!-- tabs -->
    <div class="flex items-center gap-1 px-3 pt-2 border-b border-[var(--border-1)]">
      <button
        v-for="t in tabDefs"
        :key="t.k"
        class="px-3 h-8 text-sm rounded-t-md border-b-2 transition-colors"
        :class="tab === t.k
          ? 'text-brand-500 border-brand-500'
          : 'text-[var(--text-2)] border-transparent hover:text-[var(--text-1)]'"
        @click="tab = t.k"
        :data-testid="`spec-tab-${t.k}`"
      >{{ t.label }}</button>
    </div>

    <!-- body -->
    <div class="p-4 max-h-[60vh] overflow-y-auto" data-testid="spec-content">
      <MarkdownView :source="content" v-if="!isEmptyContent" />
      <div v-else-if="tab === 'impl_plan'" class="text-sm text-[var(--text-3)] space-y-2">
        <div class="flex items-center gap-2">
          <span class="i-carbon-information text-[var(--text-2)]" />
          <span>本任务暂未生成实现方案文档</span>
        </div>
        <div class="text-xs leading-relaxed">
          实现方案（impl_plan.md）由 Architect 输出，描述技术栈、目录布局、模块拆分、命名规范、依赖等
          实现层细节，用于约束 Generator/CodeReviewer/QA 等下游 Agent 的产出口径。
          老任务（架构阶段早于本功能上线）可能未保存该字段。
        </div>
      </div>
      <div v-else class="text-sm text-[var(--text-3)]">该字段为空</div>
    </div>
  </div>
</template>

<style scoped>
.line-clamp-1 {
  display: -webkit-box;
  -webkit-line-clamp: 1;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
</style>
