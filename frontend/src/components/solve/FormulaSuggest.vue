<script setup lang="ts">
/**
 * V2.0.1 自然语言公式候选拉出框（前端 D 组）。
 *
 * 输入区上方拉出：实时列出 ≤8 个 LaTeX 候选（KaTeX renderToString，
 * trust:false 与全站同口径），点选填入编辑器；无候选时整框不渲染。
 * 键盘上下+Enter 的选择逻辑在 LatexStepEditor 的 textarea 上（焦点在那里），
 * 本组件只负责展示与点选，暴露 activeIndex 供高亮联动。
 *
 * 零网络：候选来自 useFormulaParse 的纯本地解析，渲染用项目本地 KaTeX。
 */
import { renderTex } from "@/composables/tex";
import { computed } from "vue";

const props = withDefaults(
  defineProps<{
    candidates: string[];
    /** 键盘选中的候选下标（-1 = 无键盘选择）。 */
    activeIndex?: number;
  }>(),
  { activeIndex: -1 },
);

const emit = defineEmits<{
  (e: "pick", latex: string): void;
}>();

/** 候选渲染：失败给可见源码兜底，不抛异常不白屏。 */
const rendered = computed(() =>
  props.candidates.map((tex) => {
    try {
      return renderTex(tex, {
        displayMode: false,
        throwOnError: false,
        output: "html",
        strict: false,
        trust: false,
      });
    } catch {
      return `<code class="formula-suggest__fallback">${tex
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")}</code>`;
    }
  }),
);
</script>

<template>
  <div
    v-if="candidates.length > 0"
    class="formula-suggest"
    role="listbox"
    aria-label="公式候选"
    data-test="formula-suggest"
  >
    <p class="formula-suggest__title">口述公式候选（↑↓ 选择，Enter 填入）</p>
    <button
      v-for="(tex, i) in candidates"
      :key="tex"
      type="button"
      role="option"
      class="formula-suggest__item"
      :class="{ 'formula-suggest__item--active': i === activeIndex }"
      :aria-selected="i === activeIndex"
      :data-test="`formula-suggest-item-${i}`"
      @click="emit('pick', tex)"
    >
      <!-- KaTeX 产物（trust:false + throwOnError:false），与正文渲染同口径。 -->
      <span class="formula-suggest__math" v-html="rendered[i]" />
      <code class="formula-suggest__tex">{{ tex }}</code>
    </button>
  </div>
</template>

<style scoped>
.formula-suggest {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  padding: var(--sp-2);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--c-bg-elev) 88%, transparent);
  backdrop-filter: blur(18px) saturate(1.4);
  -webkit-backdrop-filter: blur(18px) saturate(1.4);
  box-shadow: var(--shadow-2);
}

.formula-suggest__title {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.formula-suggest__item {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-height: 44px;
  padding: var(--sp-1) var(--sp-2);
  border: 1px solid transparent;
  border-radius: var(--r-sm);
  background: none;
  color: var(--c-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.formula-suggest__item:hover,
.formula-suggest__item--active {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.formula-suggest__math {
  flex: none;
  max-width: 60%;
  overflow-x: auto;
}

.formula-suggest__tex {
  flex: 1;
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  overflow-wrap: anywhere;
}

.formula-suggest__fallback {
  color: var(--c-danger);
  font-size: var(--fs-xs);
  word-break: break-all;
}
</style>