<script setup lang="ts">
import { computed } from "vue";
import { renderMarkdown } from "@/utils/markdown";

const props = defineProps<{ source: string }>();
const html = computed(() => renderMarkdown(props.source));
</script>

<template>
  <div class="markdown-body" v-html="html" />
</template>

<style>
.markdown-body {
  font-size: 14px;
  line-height: 1.65;
  color: var(--text-1);
  word-wrap: break-word;
}
.markdown-body h1, .markdown-body h2, .markdown-body h3,
.markdown-body h4, .markdown-body h5, .markdown-body h6 {
  font-weight: 600;
  margin: 1.2em 0 0.6em;
  line-height: 1.3;
  color: var(--text-1);
}
.markdown-body h1 { font-size: 1.5em; border-bottom: 1px solid var(--border-1); padding-bottom: 0.3em; }
.markdown-body h2 { font-size: 1.3em; border-bottom: 1px solid var(--border-1); padding-bottom: 0.2em; }
.markdown-body h3 { font-size: 1.15em; }
.markdown-body p { margin: 0.6em 0; }
.markdown-body ul, .markdown-body ol { padding-left: 1.5em; margin: 0.6em 0; }
.markdown-body li { margin: 0.2em 0; }
.markdown-body code {
  background: var(--surface-2);
  border-radius: 4px;
  padding: 0.1em 0.4em;
  font-size: 0.92em;
  font-family: var(--font-mono, ui-monospace, Menlo, monospace);
}
.markdown-body pre {
  background: var(--surface-2);
  border: 1px solid var(--border-1);
  border-radius: 8px;
  padding: 12px 14px;
  overflow-x: auto;
  margin: 0.8em 0;
}
.markdown-body pre code {
  background: transparent;
  padding: 0;
  font-size: 13px;
  line-height: 1.55;
}
.markdown-body blockquote {
  border-left: 3px solid var(--brand-500, #6366f1);
  padding: 0.2em 0.9em;
  color: var(--text-2);
  background: var(--surface-2);
  margin: 0.7em 0;
  border-radius: 0 6px 6px 0;
}
.markdown-body table {
  border-collapse: collapse;
  width: 100%;
  margin: 0.8em 0;
  font-size: 13px;
}
.markdown-body th, .markdown-body td {
  border: 1px solid var(--border-1);
  padding: 6px 10px;
  text-align: left;
}
.markdown-body th {
  background: var(--surface-2);
  font-weight: 600;
}
.markdown-body a { color: var(--brand-500, #6366f1); text-decoration: none; }
.markdown-body a:hover { text-decoration: underline; }
.markdown-body hr { border: none; border-top: 1px solid var(--border-1); margin: 1em 0; }

/* highlight.js 适配深浅色 */
@media (prefers-color-scheme: light) {
  .hljs { color: #24292f; }
  .hljs-keyword, .hljs-selector-tag, .hljs-built_in { color: #cf222e; }
  .hljs-string, .hljs-attr { color: #0a3069; }
  .hljs-number, .hljs-literal { color: #0550ae; }
  .hljs-comment, .hljs-quote { color: #6e7781; font-style: italic; }
  .hljs-function, .hljs-title { color: #8250df; }
}
@media (prefers-color-scheme: dark) {
  .hljs { color: #c9d1d9; }
  .hljs-keyword, .hljs-selector-tag, .hljs-built_in { color: #ff7b72; }
  .hljs-string, .hljs-attr { color: #a5d6ff; }
  .hljs-number, .hljs-literal { color: #79c0ff; }
  .hljs-comment, .hljs-quote { color: #8b949e; font-style: italic; }
  .hljs-function, .hljs-title { color: #d2a8ff; }
}
</style>
