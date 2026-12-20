<script setup lang="ts">
/**
 * 页面右缘的科学计算器：普通/科学两种模式，可拖动、可折叠、随深浅主题。
 * 求值走 `utils/calculator.ts` 的受限解析器，不调用 eval / Function。
 */
import { computed, ref, watch } from "vue";

import FloatingPanel from "@/components/pbl/FloatingPanel.vue";
import { useUiStore } from "@/stores/ui";
import { calculate, formatCalculatorResult, type AngleMode } from "@/utils/calculator";

interface CalcKey {
  label: string;
  insert?: string;
  action?: "clear" | "back" | "equals" | "sign" | "angle" | "reciprocal";
}

const BASIC_ROWS: CalcKey[][] = [
  [
    { label: "C", action: "clear" },
    { label: "⌫", action: "back" },
    { label: "%", insert: "%" },
    { label: "÷", insert: "÷" },
  ],
  [
    { label: "7", insert: "7" },
    { label: "8", insert: "8" },
    { label: "9", insert: "9" },
    { label: "×", insert: "×" },
  ],
  [
    { label: "4", insert: "4" },
    { label: "5", insert: "5" },
    { label: "6", insert: "6" },
    { label: "−", insert: "−" },
  ],
  [
    { label: "1", insert: "1" },
    { label: "2", insert: "2" },
    { label: "3", insert: "3" },
    { label: "+", insert: "+" },
  ],
  [
    { label: "±", action: "sign" },
    { label: "0", insert: "0" },
    { label: ".", insert: "." },
    { label: "=", action: "equals" },
  ],
];

const SCI_ROWS: CalcKey[][] = [
  [
    { label: "DEG", action: "angle" },
    { label: "(", insert: "(" },
    { label: ")", insert: ")" },
    { label: "π", insert: "π" },
  ],
  [
    { label: "sin", insert: "sin(" },
    { label: "cos", insert: "cos(" },
    { label: "tan", insert: "tan(" },
    { label: "e", insert: "e" },
  ],
  [
    { label: "ln", insert: "ln(" },
    { label: "log", insert: "log(" },
    { label: "√", insert: "√(" },
    { label: "x²", insert: "^2" },
  ],
  [
    { label: "xʸ", insert: "^" },
    { label: "1/x", action: "reciprocal" },
    { label: "n!", insert: "!" },
    { label: "abs", insert: "abs(" },
  ],
];

const open = ref(false);
const ui = useUiStore();
const mode = ref<"basic" | "scientific">("basic");
const angle = ref<AngleMode>("deg");
const expression = ref("");
const resultText = ref("");
const errorText = ref("");
const justEvaluated = ref(false);
const lastValue = ref<number | null>(null);

const sciRows = computed<CalcKey[][]>(() =>
  SCI_ROWS.map((row, rowIndex) =>
    row.map((key) =>
      rowIndex === 0 && key.action === "angle"
        ? { ...key, label: angle.value === "deg" ? "DEG" : "RAD" }
        : key,
    ),
  ),
);

function clearAll(): void {
  expression.value = "";
  resultText.value = "";
  errorText.value = "";
  justEvaluated.value = false;
}

function backspace(): void {
  errorText.value = "";
  justEvaluated.value = false;
  const trimmed = expression.value.replace(
    /(?:sin|cos|tan|asin|acos|atan|ln|log|sqrt|abs|exp|√)\($/,
    "",
  );
  if (trimmed !== expression.value) {
    expression.value = trimmed;
    return;
  }
  if (expression.value) expression.value = Array.from(expression.value).slice(0, -1).join("");
}

function insert(text: string): void {
  errorText.value = "";
  if (justEvaluated.value) {
    const continues = /^[+\-×÷−^!%]/.test(text);
    const previous =
      lastValue.value !== null ? formatCalculatorResult(lastValue.value) : resultText.value;
    expression.value = continues ? `${previous}${text}` : text;
    resultText.value = "";
    justEvaluated.value = false;
    return;
  }
  expression.value += text;
}

function evaluate(): void {
  errorText.value = "";
  const result = calculate(expression.value, angle.value);
  if (!result.ok) {
    errorText.value = result.error;
    resultText.value = "";
    return;
  }
  lastValue.value = result.value;
  resultText.value = result.display;
  justEvaluated.value = true;
}

function toggleSign(): void {
  errorText.value = "";
  if (justEvaluated.value && lastValue.value !== null) {
    lastValue.value = -lastValue.value;
    resultText.value = formatCalculatorResult(lastValue.value);
    return;
  }
  expression.value = expression.value.startsWith("−")
    ? expression.value.slice(1)
    : expression.value
      ? `−${expression.value}`
      : "−";
}

function reciprocal(): void {
  errorText.value = "";
  if (justEvaluated.value && lastValue.value !== null) {
    if (lastValue.value === 0) {
      errorText.value = "不能除以 0";
      return;
    }
    lastValue.value = 1 / lastValue.value;
    expression.value = formatCalculatorResult(lastValue.value);
    resultText.value = expression.value;
    return;
  }
  if (!expression.value) {
    errorText.value = "先输入一个数";
    return;
  }
  expression.value = `1÷(${expression.value})`;
  resultText.value = "";
}

function press(key: CalcKey): void {
  switch (key.action) {
    case "clear":
      clearAll();
      return;
    case "back":
      backspace();
      return;
    case "equals":
      evaluate();
      return;
    case "sign":
      toggleSign();
      return;
    case "angle":
      angle.value = angle.value === "deg" ? "rad" : "deg";
      resultText.value = "";
      errorText.value = "";
      return;
    case "reciprocal":
      reciprocal();
      return;
    default:
      if (key.insert) insert(key.insert);
  }
}

function displayKey(key: CalcKey): string {
  return key.label;
}

watch(mode, () => {
  errorText.value = "";
});
</script>

<template>
  <button
    type="button"
    class="calc-trigger"
    :class="{ 'calc-trigger--rail-open': ui.aiRailOpen }"
    aria-label="打开科学计算器"
    title="科学计算器"
    data-test="calc-trigger"
    @click="open = true"
  >
    <span class="calc-trigger__icon" aria-hidden="true">∑</span>
    <span>计算器</span>
  </button>

  <FloatingPanel
    v-model:open="open"
    title="科学计算器"
    :width="400"
    test-id="scientific-calculator"
  >
    <div class="calc" data-test="calculator">
      <div class="calc__mode" role="group" aria-label="计算模式">
        <button
          type="button"
          :aria-pressed="mode === 'basic'"
          data-test="calc-mode-basic"
          @click="mode = 'basic'"
        >
          普通模式
        </button>
        <button
          type="button"
          :aria-pressed="mode === 'scientific'"
          data-test="calc-mode-scientific"
          @click="mode = 'scientific'"
        >
          科学模式
        </button>
      </div>

      <div class="calc__screen" aria-live="polite">
        <div class="calc__expression" data-test="calc-expression">
          {{ expression || "0" }}
        </div>
        <div class="calc__result" data-test="calc-result">
          {{ errorText || resultText || " " }}
        </div>
      </div>

      <div
        v-if="mode === 'scientific'"
        class="calc__scientific"
        data-test="calc-scientific-keys"
      >
        <button
          v-for="key in sciRows.flat()"
          :key="`s-${key.label}-${key.action ?? ''}`"
          type="button"
          class="calc__key calc__key--fn"
          :class="{ 'calc__key--angle': key.action === 'angle' }"
          :data-key="key.label"
          :aria-label="key.action === 'angle' ? '切换角度或弧度' : undefined"
          @click="press(key)"
        >
          {{ displayKey(key) }}
        </button>
      </div>

      <div class="calc__pad">
        <button
          v-for="key in BASIC_ROWS.flat()"
          :key="`b-${key.label}`"
          type="button"
          class="calc__key"
          :class="{
            'calc__key--op': ['÷', '×', '−', '+'].includes(key.label),
            'calc__key--equals': key.action === 'equals',
            'calc__key--soft': key.action === 'clear' || key.action === 'back',
          }"
          :data-key="key.label"
          @click="press(key)"
        >
          {{ displayKey(key) }}
        </button>
      </div>
      <p class="calc__hint">
        可直接用 × ÷ √ π e；DEG 表示角度制，RAD 表示弧度制。
      </p>
    </div>
  </FloatingPanel>
</template>

<style scoped>
.calc-trigger {
  position: fixed;
  right: 0;
  /* 避开 DocView 在 50% 高度处的目录拉手；放在右下侧空白边缘槽。 */
  top: 68%;
  z-index: 77;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  width: 44px;
  min-height: 92px;
  padding: 6px 0;
  border: 1px solid var(--c-border-strong);
  border-right: 0;
  border-radius: 14px 0 0 14px;
  background: var(--c-bg-elev);
  color: var(--c-text);
  box-shadow: var(--shadow-2);
  font: inherit;
  font-size: var(--fs-xs);
  font-weight: 600;
  writing-mode: vertical-rl;
  letter-spacing: 0.08em;
  cursor: pointer;
}
.calc-trigger:hover {
  background: var(--c-project-soft);
  border-color: var(--c-project);
  color: var(--c-project);
}
.calc-trigger--rail-open {
  right: var(--w-ai-rail);
}
.calc-trigger__icon {
  font-size: 17px;
  line-height: 1;
  writing-mode: horizontal-tb;
}
.calc {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}
.calc__mode {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 4px;
  padding: 4px;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
}
.calc__mode button {
  min-height: 40px;
  border: 1px solid transparent;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
  font-weight: 600;
  cursor: pointer;
}
.calc__mode button[aria-pressed="true"] {
  border-color: var(--c-border);
  background: var(--c-bg-elev);
  color: var(--c-project);
  box-shadow: var(--shadow-1);
}
.calc__screen {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  justify-content: center;
  gap: 4px;
  min-height: 86px;
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  overflow: hidden;
}
.calc__expression {
  width: 100%;
  overflow-x: auto;
  color: var(--c-text-muted);
  font: 13px/1.4 ui-monospace, SFMono-Regular, Consolas, monospace;
  text-align: right;
  white-space: nowrap;
}
.calc__result {
  width: 100%;
  overflow-x: auto;
  color: var(--c-text);
  font: 700 24px/1.25 ui-monospace, SFMono-Regular, Consolas, monospace;
  text-align: right;
  white-space: nowrap;
}
.calc__scientific,
.calc__pad {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 6px;
}
.calc__scientific {
  padding-bottom: var(--sp-3);
  border-bottom: 1px solid var(--c-border);
}
.calc__key {
  min-width: 0;
  min-height: 44px;
  padding: 0 4px;
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-base);
  cursor: pointer;
}
.calc__key:hover {
  border-color: var(--c-project);
  background: var(--c-bg-hover);
}
.calc__key:active {
  transform: scale(0.96);
}
.calc__key--fn {
  min-height: 40px;
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.calc__key--angle {
  color: var(--c-project);
  font-weight: 700;
}
.calc__key--op {
  color: var(--c-project);
  font-size: var(--fs-lg);
  font-weight: 650;
}
.calc__key--soft {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.calc__key--equals {
  border-color: var(--c-project);
  background: var(--c-project);
  color: var(--c-text-inverse);
  font-size: var(--fs-lg);
  font-weight: 700;
}
.calc__hint {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.6;
}
@media (max-width: 520px) {
  .calc-trigger {
    top: 62%;
    width: 40px;
    min-height: 84px;
  }
}
@media (prefers-reduced-motion: reduce) {
  .calc__key:active {
    transform: none;
  }
}
</style>
