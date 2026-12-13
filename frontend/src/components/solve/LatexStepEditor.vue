<script setup lang="ts">
/**
 * 一步作答的公式编辑器（V2.0.0 大题刷题 / 改错台阶三共用）。
 *
 * 取舍说明（假设清单）：mathlive 暂缓引入 —— 用 LaTeX textarea + 实时 KaTeX
 * 预览 + 符号面板 + 「/」分数快捷达到同等可用性，零新增依赖。KaTeX 走项目
 * 既有本地字体（main.ts 已引 katex.min.css），绝不引 CDN（V-F4）。
 *
 * 渲染安全：预览用 katex.renderToString（throwOnError:false, trust:false），
 * 与 useMarkdown 同口径；写错的公式就地显示红色源码，不抛异常不白屏。
 */
import katex from "katex";
import { computed, ref } from "vue";

const props = withDefaults(
  defineProps<{
    modelValue: string;
    placeholder?: string;
    disabled?: boolean;
    /** 紧凑模式（改错台阶三的行内编辑）。 */
    compact?: boolean;
  }>(),
  { placeholder: "输入这一步的 LaTeX 表达式…", disabled: false, compact: false },
);

const emit = defineEmits<{
  (e: "update:modelValue", value: string): void;
}>();

const textarea = ref<HTMLTextAreaElement | null>(null);

/** 符号面板：常用符号一键插入到光标处。 */
const SYMBOLS: { label: string; insert: string }[] = [
  { label: "分数", insert: "\\frac{}{}" },
  { label: "根号", insert: "\\sqrt{}" },
  { label: "上标", insert: "^{}" },
  { label: "下标", insert: "_{}" },
  { label: "±", insert: "\\pm " },
  { label: "×", insert: "\\times " },
  { label: "÷", insert: "\\div " },
  { label: "≤", insert: "\\leq " },
  { label: "≥", insert: "\\geq " },
  { label: "≠", insert: "\\neq " },
  { label: "≈", insert: "\\approx " },
  { label: "∞", insert: "\\infty " },
  { label: "π", insert: "\\pi " },
  { label: "θ", insert: "\\theta " },
  { label: "α", insert: "\\alpha " },
  { label: "β", insert: "\\beta " },
  { label: "Δ", insert: "\\Delta " },
  { label: "∑", insert: "\\sum_{}^{}" },
  { label: "∫", insert: "\\int_{}^{}" },
  { label: "lim", insert: "\\lim_{ \\to }" },
  { label: "sin", insert: "\\sin " },
  { label: "cos", insert: "\\cos " },
  { label: "tan", insert: "\\tan " },
  { label: "ln", insert: "\\ln " },
  { label: "log", insert: "\\log_{}" },
  { label: "→", insert: "\\to " },
];

const panelOpen = ref(false);

/** 实时预览 HTML（空输入给占位提示）。 */
const previewHtml = computed(() => {
  const tex = props.modelValue.trim();
  if (!tex) return "";
  try {
    return katex.renderToString(tex, {
      displayMode: true,
      throwOnError: false,
      output: "html",
      strict: false,
      trust: false,
    });
  } catch {
    return `<code class="solve-editor__fallback">${tex
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")}</code>`;
  }
});

function onInput(event: Event): void {
  emit("update:modelValue", (event.target as HTMLTextAreaElement).value);
}

/** 在光标处插入文本；无焦点信息时追加到末尾。 */
function insertAtCursor(text: string): void {
  const el = textarea.value;
  const value = props.modelValue;
  if (!el) {
    emit("update:modelValue", value + text);
    return;
  }
  const start = el.selectionStart ?? value.length;
  const end = el.selectionEnd ?? value.length;
  const next = value.slice(0, start) + text + value.slice(end);
  emit("update:modelValue", next);
  // 光标落在插入文本之后（模板里的 {} 占位由学生自己填）。
  requestAnimationFrame(() => {
    el.focus();
    const pos = start + text.length;
    el.setSelectionRange(pos, pos);
  });
}

function insertSymbol(insert: string): void {
  insertAtCursor(insert);
  panelOpen.value = false;
}

/**
 * 「/」快捷分数：在光标处把前一个「项」包进 \frac{}{}。
 * 项的取法：光标前连续的字母数字/括号块；取不到就放空的分子位。
 */
function onKeydown(event: KeyboardEvent): void {
  if (event.key !== "/" || props.disabled) return;
  const el = textarea.value;
  if (!el) return;
  event.preventDefault();
  const value = props.modelValue;
  const pos = el.selectionStart ?? value.length;
  const before = value.slice(0, pos);
  const match = /[A-Za-z0-9\\]+(?:\{[^{}]*\})?$/.exec(before);
  const numerator = match ? match[0] : "";
  const head = before.slice(0, before.length - numerator.length);
  const tail = value.slice(el.selectionEnd ?? pos);
  const next = `${head}\\frac{${numerator}}{${tail}`;
  emit("update:modelValue", next);
  requestAnimationFrame(() => {
    el.focus();
    // 光标落在分母位，学生接着写分母。
    const cursor = head.length + `\\frac{${numerator}}{`.length;
    el.setSelectionRange(cursor, cursor + tail.length);
  });
}
</script>

<template>
  <div class="solve-editor" :class="{ 'solve-editor--compact': compact }">
    <textarea
      ref="textarea"
      class="solve-editor__input"
      :value="modelValue"
      :placeholder="placeholder"
      :disabled="disabled"
      rows="2"
      spellcheck="false"
      data-test="solve-latex-input"
      @input="onInput"
      @keydown="onKeydown"
    />
    <div class="solve-editor__toolbar">
      <button
        type="button"
        class="solve-editor__panel-toggle"
        :disabled="disabled"
        data-test="solve-symbol-toggle"
        @click="panelOpen = !panelOpen"
      >
        符号面板
      </button>
      <span class="solve-editor__hint">「/」快捷输入分数</span>
    </div>
    <div v-if="panelOpen" class="solve-editor__panel" data-test="solve-symbol-panel">
      <button
        v-for="sym in SYMBOLS"
        :key="sym.label"
        type="button"
        class="solve-editor__symbol"
        :disabled="disabled"
        @click="insertSymbol(sym.insert)"
      >
        {{ sym.label }}
      </button>
    </div>
    <div
      class="solve-editor__preview"
      :class="{ 'solve-editor__preview--empty': !previewHtml }"
      data-test="solve-latex-preview"
      aria-live="polite"
    >
      <!-- KaTeX 产物（trust:false + throwOnError:false），与正文渲染同口径。 -->
      <span v-if="previewHtml" v-html="previewHtml" />
      <span v-else class="solve-editor__preview-placeholder">预览区</span>
    </div>
  </div>
</template>

<style scoped>
.solve-editor {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.solve-editor__input {
  width: 100%;
  min-height: 44px;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: var(--fs-sm);
  line-height: var(--lh-tight);
  resize: vertical;
}

.solve-editor__input:focus {
  outline: none;
  border-color: var(--c-accent);
}

.solve-editor__toolbar {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.solve-editor__panel-toggle {
  min-height: 32px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
}

.solve-editor__panel-toggle:hover:not(:disabled) {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.solve-editor__hint {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.solve-editor__panel {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1);
  padding: var(--sp-2);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
}

.solve-editor__symbol {
  min-width: 44px;
  min-height: 36px;
  padding: 0 var(--sp-2);
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
}

.solve-editor__symbol:hover:not(:disabled) {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.solve-editor__preview {
  min-height: 44px;
  padding: var(--sp-2) var(--sp-3);
  border: 1px dashed var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  overflow-x: auto;
}

.solve-editor__preview-placeholder {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.solve-editor__fallback {
  color: var(--c-danger);
  font-size: var(--fs-xs);
  word-break: break-all;
}

.solve-editor--compact .solve-editor__input {
  min-height: 40px;
}

@media (max-width: 640px) {
  .solve-editor__symbol {
    min-height: 44px;
  }
}
</style>