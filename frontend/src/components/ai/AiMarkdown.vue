<script setup lang="ts">
/**
 * AI 回复文本渲染组件（v1.7 需求4）。
 *
 * 复用阅读器 renderMarkdown 管线（KaTeX + DOMPurify），流式 ~100ms 节流。
 * 只做渲染接线：不含业务逻辑、不发请求。父组件把打字光标作为兄弟节点挂入。
 */
import { toRef } from "vue";

import { useAiMarkdown } from "@/composables/useAiMarkdown";

const props = defineProps<{ text: string; inline?: boolean }>();
const html = useAiMarkdown(toRef(props, "text"));
</script>

<template>
  <!-- Sanitised by renderMarkdown() -> DOMPurify before it reaches here. -->
  <div class="ai-md" :class="{ 'ai-md--inline': inline }" v-html="html" />
</template>

<style>
/* 非 scoped：v-html 内容不带 scope 属性，样式必须全局可达。 */
.ai-md {
  white-space: normal;
  word-break: break-word;
  line-height: 1.7;
}
/* 互动模块只在笔记正文里运行，这里显示名称。 */
.ai-md [data-note-module]::before {
  content: "互动模块：" attr(data-title);
  color: var(--c-text-muted);
}
.ai-md > :first-child {
  margin-top: 0;
}
.ai-md > :last-child {
  margin-bottom: 0;
}
.ai-md p {
  margin: 0 0 0.6em;
}
.ai-md--inline p {
  margin: 0;
}
.ai-md ul,
.ai-md ol {
  margin: 0 0 0.6em;
  padding-left: 1.4em;
}
.ai-md code {
  font-size: 0.9em;
  background: var(--c-bg-hover, rgb(127 127 127 / 12%));
  border-radius: 4px;
  padding: 0.1em 0.3em;
}
.ai-md pre {
  overflow-x: auto;
  padding: 0.6em;
  border-radius: 6px;
  background: var(--c-bg-hover, rgb(127 127 127 / 12%));
}
.ai-md .katex-display {
  overflow-x: auto;
  overflow-y: hidden;
  padding: 0.2em 0;
}
.ai-md table {
  border-collapse: collapse;
  margin: 0 0 0.6em;
}
.ai-md th,
.ai-md td {
  border: 1px solid var(--c-border);
  padding: 0.3em 0.6em;
}
</style>
