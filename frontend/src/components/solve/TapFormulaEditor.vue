<script setup lang="ts">
/**
 * V3.5.0 点选改公式：公式放大显示，点哪里改哪里（点分子就只改分子）。
 *
 * * 点一下选中整个位置（分子/指数/上限…），在选中范围里再点一次缩小到单个符号；
 * * 修改边打边生效，可以直接写式子，也可以用中文说（走既有口述解析）；
 * * 只替换选中的那段源码，其余一个字符都不动。
 *
 * 源码解析不了时组件不渲染（`editable` 为假），由外层的整行输入兜底。
 */
import { computed, nextTick, ref, watch } from "vue";

import InkPad from "@/components/solve/InkPad.vue";
import FormulaSuggest from "@/components/solve/FormulaSuggest.vue";
import {
  nodeAt,
  nodeLabel,
  parseFormulaTree,
  pickNode,
  renderFormulaTree,
  replaceNode,
  widerNode,
  type FormulaNode,
} from "@/composables/formulaTree";
import { hasTouchInput } from "@/composables/useTouchDevice";
import { parseFormula } from "@/composables/useFormulaParse";

const props = withDefaults(defineProps<{
  modelValue: string;
  disabled?: boolean;
  /** 是否提供「手写替换」。 */
  ink?: boolean;
  /** 没有触屏的电脑也提供。 */
  desktopInk?: boolean;
}>(), {
  disabled: false,
  ink: true,
  desktopInk: false,
});
const emit = defineEmits<{ (e: "update:modelValue", value: string): void }>();

interface Range {
  start: number;
  end: number;
}

const field = ref<HTMLInputElement | null>(null);
/** 当前公式里被选中的范围。 */
const picked = ref<Range | null>(null);
/** 这一次修改开始前的公式与范围：每次按键都从它重新替换，不会越改越乱。 */
const session = ref<{ source: string; range: Range } | null>(null);
const draft = ref("");
const canInk = props.desktopInk || hasTouchInput();
const inking = ref(false);

function onInk(tex: string): void {
  useTex(tex);
  inking.value = false;
}
const history = ref<string[]>([]);
/** 自己发出的值；外部改动（AI 填写、整行输入）进来时才清空选择。 */
let sent: string | null = null;

const tree = computed(() => parseFormulaTree(props.modelValue));
const node = computed<FormulaNode | null>(() =>
  tree.value && picked.value ? nodeAt(tree.value, picked.value.start, picked.value.end) : null,
);
const html = computed(() => {
  if (!tree.value) return null;
  const out = renderFormulaTree(tree.value);
  if (!out || !node.value) return out;
  return out.replace(`data-n="${node.value.id}"`, `data-n="${node.value.id}" data-picked="true"`);
});

/** 含中文或斜杠的写法要转写；普通式子原样使用。 */
const spoken = computed(() => /[㐀-鿿/]/.test(draft.value));
const candidates = computed(() => {
  if (!spoken.value) return [];
  const list = parseFormula(draft.value);
  // 「π/2」这种两项相除就是想要分数线；带加减号的范围有歧义，交给口述解析给多个候选。
  const plain = draft.value.replace(/π/g, "\\pi ").replace(/∞/g, "\\infty ");
  const [, top, bottom] = /^([^/+\-㐀-鿿]+)\/([^/+\-㐀-鿿]+)$/.exec(plain) ?? [];
  if (top && bottom) {
    const frac = `\\frac{${top.trim()}}{${bottom.trim()}}`;
    return [frac, ...list.filter((tex) => tex !== frac)].slice(0, 4);
  }
  return list.slice(0, 4);
});
const incomplete = computed(() => {
  const text = draft.value.trim();
  return text !== "" && (spoken.value ? candidates.value.length === 0 : !parseFormulaTree(text));
});

const choices = computed<string[]>(() => {
  if (node.value?.kind === "operator") return ["+", "-", "\\times ", "\\div ", "\\pm "];
  if (node.value?.kind === "relation") return ["=", "<", ">", "\\leq ", "\\geq ", "\\neq "];
  return [];
});
const CHOICE_LABEL: Record<string, string> = {
  "-": "−", "\\times ": "×", "\\div ": "÷", "\\pm ": "±", "\\leq ": "≤", "\\geq ": "≥", "\\neq ": "≠",
};
const KEYS: { label: string; insert: string; back?: number }[] = [
  { label: "+", insert: "+" },
  { label: "−", insert: "-" },
  { label: "( )", insert: "()", back: 1 },
  { label: "分数", insert: "\\frac{}{}", back: 3 },
  { label: "幂", insert: "^{}", back: 1 },
  { label: "根号", insert: "\\sqrt{}", back: 1 },
  { label: "π", insert: "\\pi " },
  { label: "∞", insert: "\\infty " },
];

watch(
  () => props.modelValue,
  (value) => {
    if (value === sent) return;
    close();
    history.value = [];
  },
);

function push(source: string): void {
  if (source === props.modelValue) return;
  sent = source;
  emit("update:modelValue", source);
}

function remember(source: string): void {
  if (history.value.at(-1) !== source) history.value = [...history.value.slice(-31), source];
}

function select(target: FormulaNode | null): void {
  if (!target) {
    close();
    return;
  }
  picked.value = { start: target.start, end: target.end };
  session.value = { source: props.modelValue, range: picked.value };
  draft.value = props.modelValue.slice(target.start, target.end).trim();
}

function close(): void {
  picked.value = null;
  session.value = null;
  draft.value = "";
}

/** 手指点偏多少像素以内仍算点中。 */
const TAP_SLOP = 28;

/**
 * 按坐标找最近的符号，而不是用 event.target：KaTeX 的分数、上下限由多层透明
 * 盒子叠成，点在分子上收到事件的常常是盖在上面的那一层（整个分数）。
 */
function hitTest(stage: Element, x: number, y: number): HTMLElement | null {
  let best: HTMLElement | null = null;
  let bestScore = Infinity;
  for (const el of stage.querySelectorAll<HTMLElement>("[data-n]")) {
    if (el.querySelector("[data-n]")) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    const dx = Math.max(r.left - x, 0, x - r.right);
    const dy = Math.max(r.top - y, 0, y - r.bottom);
    const gap = Math.hypot(dx, dy);
    if (gap > TAP_SLOP) continue;
    // 盒子会互相重叠：先比离盒子多远，再比离中心多远。
    const score = gap * 1000 + Math.hypot(x - (r.left + r.right) / 2, y - (r.top + r.bottom) / 2);
    if (score < bestScore) [best, bestScore] = [el, score];
  }
  return best;
}

function onTap(event: MouseEvent): void {
  if (props.disabled || !tree.value) return;
  const hit =
    hitTest(event.currentTarget as Element, event.clientX, event.clientY) ??
    (event.detail === 0 ? (event.target as Element).closest<HTMLElement>("[data-n]") : null);
  if (!hit) {
    close();
    return;
  }
  select(pickNode(tree.value, Number(hit.dataset.n), node.value));
  void nextTick(() => {
    // 运算符用按钮选，不弹键盘。
    if (choices.value.length === 0 && !inking.value) {
      field.value?.focus({ preventScroll: true });
      field.value?.select();
    }
  });
}

/** 从本次修改的起点重新替换；写到一半时先保持原样。 */
function apply(tex: string | null): void {
  const from = session.value;
  const base = from ? parseFormulaTree(from.source) : null;
  const target = base && from ? nodeAt(base, from.range.start, from.range.end) : null;
  if (!from || !base || !target) return;
  const out = tex?.trim() ? replaceNode(base, target, tex) : null;
  if (!out || !parseFormulaTree(out.source)) {
    picked.value = from.range;
    push(from.source);
    return;
  }
  if (out.source !== from.source) remember(from.source);
  picked.value = { start: out.start, end: out.end };
  push(out.source);
}

function onDraft(): void {
  apply(incomplete.value ? null : spoken.value ? (candidates.value[0] ?? null) : draft.value);
}

function useTex(tex: string): void {
  draft.value = tex.trim();
  apply(tex);
}

function insertKey(key: (typeof KEYS)[number]): void {
  const el = field.value;
  const start = el?.selectionStart ?? draft.value.length;
  const end = el?.selectionEnd ?? start;
  draft.value = draft.value.slice(0, start) + key.insert + draft.value.slice(end);
  onDraft();
  const caret = start + key.insert.length - (key.back ?? 0);
  void nextTick(() => {
    el?.focus({ preventScroll: true });
    el?.setSelectionRange(caret, caret);
  });
}

function flipSign(): void {
  const text = draft.value.trim();
  if (text.startsWith("-")) {
    const rest = text.slice(1).trim();
    const inner = /^\\left\((.*)\\right\)$/s.exec(rest)?.[1];
    useTex(inner && parseFormulaTree(inner) ? inner : rest);
    return;
  }
  const parts = parseFormulaTree(text)?.root.children ?? [];
  const sum = parts.some((p, i) => i > 0 && p.kind === "operator");
  useTex(sum ? `-\\left(${text}\\right)` : `-${text}`);
}

function swapFraction(): void {
  const parts = parseFormulaTree(draft.value)?.root.children[0]?.children;
  if (parts?.length !== 2) return;
  const [num, den] = parts.map((p) => draft.value.slice(p.start, p.end));
  useTex(`\\frac{${den}}{${num}}`);
}

const canRemove = computed(() => {
  const n = node.value;
  return !!n && (!n.slot || n.slot === "指数" || n.slot === "下标");
});

function remove(): void {
  const n = node.value;
  if (!n || !canRemove.value) return;
  const src = props.modelValue;
  let { start, end } = n;
  if (n.slot) {
    if (!n.bare) end = src.indexOf("}", end) + 1;
    start = src.slice(0, start).replace(/\{\s*$/, "").search(/[\^_]\s*$/);
  }
  const next = src.slice(0, start) + src.slice(end);
  if (!parseFormulaTree(next)) return;
  remember(src);
  close();
  push(next);
}

function undo(): void {
  const prev = history.value.at(-1);
  if (prev === undefined) return;
  history.value = history.value.slice(0, -1);
  close();
  push(prev);
}

defineExpose({ editable: computed(() => html.value !== null) });
</script>

<template>
  <div v-if="html" class="tap" :class="{ 'tap--disabled': disabled }" data-test="tap-formula">
    <!-- KaTeX 产物；trust 只放行组件自己生成的节点编号（见 formulaTree）。 -->
    <div class="tap__stage" data-test="tap-stage" @click="onTap" v-html="html" />

    <p v-if="!disabled && !node" class="tap__guide">点一下要改的地方，比如分子、指数或正负号。</p>

    <div v-if="!disabled && node" class="tap__panel" data-test="tap-panel">
      <div class="tap__head">
        <span class="tap__label" data-test="tap-label">正在改：{{ nodeLabel(node) }}</span>
        <button
          type="button"
          class="tap__btn"
          :disabled="!widerNode(node)"
          data-test="tap-wider"
          @click="select(widerNode(node))"
        >
          选大一点
        </button>
        <button type="button" class="tap__btn tap__btn--main" data-test="tap-done" @click="close">
          改好了
        </button>
      </div>

      <div v-if="choices.length" class="tap__keys">
        <button
          v-for="tex in choices"
          :key="tex"
          type="button"
          class="tap__btn tap__btn--key"
          :data-test="`tap-choice-${tex.trim()}`"
          @click="useTex(tex)"
        >
          {{ CHOICE_LABEL[tex] ?? tex }}
        </button>
      </div>
      <template v-else>
        <input
          ref="field"
          v-model="draft"
          class="tap__input"
          type="text"
          autocomplete="off"
          autocapitalize="off"
          spellcheck="false"
          :aria-label="`把${nodeLabel(node)}改成`"
          placeholder="改成什么？可以写 x+1，也可以说「x平方加1」"
          data-test="tap-input"
          @input="onDraft"
          @keydown.enter.prevent="close"
          @keydown.esc.prevent="close"
        />
        <div v-if="candidates.length > 1" class="tap__suggest">
          <FormulaSuggest :candidates="candidates" :active-index="-1" @pick="useTex" />
        </div>
        <p v-if="incomplete" class="tap__guide" role="status" data-test="tap-incomplete">
          还没写完整，写完会自动更新上面的公式。
        </p>
        <div class="tap__keys">
          <button
            v-for="key in KEYS"
            :key="key.label"
            type="button"
            class="tap__btn tap__btn--key"
            @mousedown.prevent
            @click="insertKey(key)"
          >
            {{ key.label }}
          </button>
        </div>
      </template>

      <InkPad v-if="inking && !choices.length" @use="onInk" @close="inking = false" />
      <div class="tap__keys">
        <button
          v-if="ink && canInk && !choices.length && !inking"
          type="button"
          class="tap__btn"
          data-test="tap-ink"
          @click="inking = true"
        >
          手写替换
        </button>
        <button v-if="!choices.length" type="button" class="tap__btn" data-test="tap-sign" @click="flipSign">
          变号
        </button>
        <button v-if="node.kind === 'frac'" type="button" class="tap__btn" data-test="tap-swap" @click="swapFraction">
          上下颠倒
        </button>
        <button v-if="canRemove" type="button" class="tap__btn" data-test="tap-remove" @click="remove">
          删掉
        </button>
      </div>
    </div>

    <button
      v-if="!disabled && history.length"
      type="button"
      class="tap__btn tap__undo"
      data-test="tap-undo"
      @click="undo"
    >
      撤销上一次修改
    </button>
  </div>
</template>

<style scoped>
.tap {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.tap__stage {
  overflow-x: auto;
  overflow-y: hidden;
  padding: var(--sp-4) var(--sp-3);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  /* 放大到手指点得准的尺寸；长公式横向滚动，不缩小。 */
  font-size: clamp(1.5rem, 5vw, 2.1rem);
}

.tap__stage :deep(.katex-display) {
  margin: 0;
  padding: 0.25em 0;
}

.tap:not(.tap--disabled) .tap__stage {
  cursor: pointer;
}

.tap__stage :deep([data-picked]) {
  color: var(--c-accent);
  background: var(--c-accent-soft);
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
  border-radius: 4px;
}

.tap__guide {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.tap__panel {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.tap__head,
.tap__keys {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.tap__label {
  flex: 1;
  font-weight: 650;
  color: var(--c-text);
}

.tap__input {
  width: 100%;
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  /* 小于 16px 时 iOS 聚焦会整页放大。 */
  font-size: 1rem;
}

.tap__input:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 1px;
}

.tap__suggest {
  position: relative;
}

.tap__btn {
  min-height: 36px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.tap__btn:hover:not(:disabled) {
  border-color: var(--c-accent);
}

.tap__btn:disabled {
  opacity: 0.5;
  cursor: default;
}

.tap__btn--key {
  min-width: 44px;
}

.tap__btn--main {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.tap__undo {
  align-self: flex-start;
}

@media (pointer: coarse) {
  .tap__btn {
    min-height: 44px;
  }
}
</style>
