<script setup lang="ts">
/**
 * 一步作答的输入区：按题型给出合适的输入方式，判定一律在服务端。
 *
 * `wrong` 是服务端标出来的位置（选项 / 空 / 格 / 点的 id），只说「这里再看看」，
 * 不说该填什么。公式题复用大题陪写的编辑器：中文口述、符号面板、实时预览都在。
 */
import { renderTex } from "@/composables/tex";
import { computed } from "vue";

import type { SimAnswer, StepAnswer, StepFace } from "@/api/pbl";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import PlotBoard from "@/components/pbl/PlotBoard.vue";
import SimLab from "@/components/pbl/sim/SimLab.vue";
import CalcVerifyStep from "@/components/pbl/steps/CalcVerifyStep.vue";
import DiagnoseStep from "@/components/pbl/steps/DiagnoseStep.vue";
import ExplainStep from "@/components/pbl/steps/ExplainStep.vue";
import FitStep from "@/components/pbl/steps/FitStep.vue";
import FormulaSimStep from "@/components/pbl/steps/FormulaSimStep.vue";
import PredictStep from "@/components/pbl/steps/PredictStep.vue";
import type { PredictReveal } from "@/api/pbl";
import LatexStepEditor from "@/components/solve/LatexStepEditor.vue";

const props = defineProps<{
  step: StepFace;
  modelValue: StepAnswer;
  wrong?: string[];
  disabled?: boolean;
  /** v4.0.0：服务器复算结果（先算再验、故障诊断、写公式）与先猜再验的真实结果。 */
  replay?: Record<string, unknown> | null;
  reveal?: PredictReveal | null;
}>();
const emit = defineEmits<{ "update:modelValue": [value: StepAnswer]; submit: [] }>();

/** 新题型的作答是对象，统一透传（形状见各组件）。 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const anyAnswer = computed<any>(() =>
  props.modelValue && typeof props.modelValue === "object" && !Array.isArray(props.modelValue)
    ? props.modelValue
    : null,
);

const picked = computed(() => (Array.isArray(props.modelValue) ? props.modelValue : []));
const text = computed(() => (typeof props.modelValue === "string" ? props.modelValue : ""));
const keyed = computed<Record<string, unknown>>(() =>
  props.modelValue && typeof props.modelValue === "object" && !Array.isArray(props.modelValue)
    ? (props.modelValue as Record<string, unknown>)
    : {},
);
const filled = computed(() => keyed.value as Record<string, string>);
const points = computed(() => keyed.value as Record<string, [number, number]>);
const simAnswer = computed<SimAnswer | null>(() => {
  const v = props.modelValue as SimAnswer | null;
  return v && typeof v === "object" && "values" in v ? v : null;
});

function choose(id: string): void {
  if (!props.step.multi) {
    emit("update:modelValue", [id]);
    return;
  }
  emit(
    "update:modelValue",
    picked.value.includes(id) ? picked.value.filter((o) => o !== id) : [...picked.value, id],
  );
}

function fill(key: string, event: Event): void {
  emit("update:modelValue", {
    ...filled.value,
    [key]: (event.target as HTMLInputElement).value,
  });
}

function tex(latex: string): string {
  return renderTex(latex, {
    throwOnError: false,
    output: "html",
    strict: false,
    trust: false,
  });
}

function isWrong(id: string): boolean {
  return props.wrong?.includes(id) ?? false;
}
</script>

<template>
  <div class="step-input">
    <fieldset v-if="step.kind === 'choice'" class="choice" :disabled="disabled">
      <legend>{{ step.multi ? "可以选多项" : "选一项" }}</legend>
      <label
        v-for="o in step.options"
        :key="o.id"
        class="choice__item"
        :class="{
          'choice__item--on': picked.includes(o.id),
          'choice__item--wrong': isWrong(o.id),
        }"
      >
        <input
          :type="step.multi ? 'checkbox' : 'radio'"
          :name="`step-${step.id}`"
          :checked="picked.includes(o.id)"
          :data-test="`pbl-option-${o.id}`"
          @change="choose(o.id)"
        />
        <AiMarkdown inline :text="o.text" />
      </label>
    </fieldset>

    <ExplainStep
      v-else-if="step.kind === 'explain'"
      :step="step"
      :model-value="anyAnswer"
      :wrong="wrong"
      :disabled="disabled"
      @update:model-value="emit('update:modelValue', $event as never)"
    />
    <CalcVerifyStep
      v-else-if="step.kind === 'calc_verify'"
      :step="step"
      :model-value="anyAnswer"
      :replay="replay"
      :wrong="wrong"
      :disabled="disabled"
      @update:model-value="emit('update:modelValue', $event as never)"
    />
    <DiagnoseStep
      v-else-if="step.kind === 'diagnose'"
      :step="step"
      :model-value="anyAnswer"
      :replay="replay"
      :wrong="wrong"
      :disabled="disabled"
      @update:model-value="emit('update:modelValue', $event as never)"
    />
    <PredictStep
      v-else-if="step.kind === 'predict'"
      :step="step"
      :model-value="anyAnswer"
      :reveal="reveal"
      :wrong="wrong"
      :disabled="disabled"
      @update:model-value="emit('update:modelValue', $event as never)"
    />
    <FormulaSimStep
      v-else-if="step.kind === 'formula_sim'"
      :step="step"
      :model-value="anyAnswer"
      :replay="replay"
      :wrong="wrong"
      :disabled="disabled"
      @update:model-value="emit('update:modelValue', $event as never)"
    />
    <FitStep
      v-else-if="step.kind === 'fit'"
      :step="step"
      :model-value="anyAnswer"
      :wrong="wrong"
      :disabled="disabled"
      @update:model-value="emit('update:modelValue', $event as never)"
    />

    <SimLab
      v-else-if="step.kind === 'sim'"
      :step="step"
      :model-value="simAnswer"
      :wrong="wrong"
      :disabled="disabled"
      @update:model-value="emit('update:modelValue', $event)"
    />

    <div v-else-if="step.kind === 'numeric'" class="numeric">
      <label
        v-for="f in step.fields"
        :key="f.id"
        class="numeric__row"
        :class="{ 'numeric__row--wrong': isWrong(f.id) }"
      >
        <AiMarkdown v-if="f.label" inline :text="f.label" />
        <span class="numeric__box">
          <input
            type="text"
            inputmode="decimal"
            autocomplete="off"
            :value="filled[f.id] ?? ''"
            :disabled="disabled"
            :aria-label="f.label || step.title"
            :aria-invalid="isWrong(f.id)"
            :data-test="`pbl-field-${f.id}`"
            @input="fill(f.id, $event)"
            @keydown.enter.prevent="emit('submit')"
          />
          <span v-if="f.unit" class="numeric__unit">{{ f.unit }}</span>
        </span>
      </label>
      <p v-if="!disabled" class="step-input__note">可以写小数、分数（3/4）或百分数。</p>
    </div>

    <div v-else-if="step.kind === 'formula'" class="formula">
      <dl v-if="step.symbols?.length" class="formula__symbols">
        <div v-for="s in step.symbols" :key="s.latex">
          <!-- KaTeX 产物（trust:false + throwOnError:false），与正文渲染同口径。 -->
          <dt v-html="tex(s.latex)" />
          <dd>{{ s.label }}</dd>
        </div>
      </dl>
      <div class="formula__line">
        <span v-if="step.prefix" class="formula__prefix" v-html="tex(step.prefix)" />
        <LatexStepEditor
          class="formula__editor"
          :model-value="text"
          :disabled="disabled"
          compact
          placeholder="写公式，也可以直接说：n 分之 1"
          @update:model-value="emit('update:modelValue', $event)"
        />
      </div>
    </div>

    <div v-else-if="step.kind === 'table'" class="table-wrap">
      <table>
        <thead>
          <tr>
            <th scope="col">{{ step.corner }}</th>
            <th v-for="c in step.columns" :key="c" scope="col"><AiMarkdown inline :text="c" /></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row, r) in step.rows" :key="row.label">
            <th scope="row"><AiMarkdown inline :text="row.label" /></th>
            <td v-for="(cell, c) in row.cells" :key="c">
              <input
                v-if="cell.blank"
                type="text"
                inputmode="decimal"
                autocomplete="off"
                :class="{ 'is-wrong': isWrong(`${r}-${c}`) }"
                :value="filled[`${r}-${c}`] ?? ''"
                :disabled="disabled"
                :aria-label="`${row.label}，${step.columns?.[c] ?? ''}`"
                :aria-invalid="isWrong(`${r}-${c}`)"
                :data-test="`pbl-cell-${r}-${c}`"
                @input="fill(`${r}-${c}`, $event)"
              />
              <span v-else>{{ cell.given }}</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <PlotBoard
      v-else-if="step.kind === 'plot'"
      :step="step"
      :model-value="points"
      :wrong="wrong"
      :disabled="disabled"
      @update:model-value="emit('update:modelValue', $event)"
    />

    <textarea
      v-else
      class="step-input__text"
      rows="4"
      maxlength="1000"
      :value="text"
      :placeholder="step.placeholder || '用自己的话说清楚'"
      :disabled="disabled"
      :aria-label="step.title"
      data-test="pbl-text"
      @input="emit('update:modelValue', ($event.target as HTMLTextAreaElement).value)"
    />
  </div>
</template>

<style scoped>
.step-input__note {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
}
.choice {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
}
.choice legend {
  margin-bottom: var(--sp-2);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.choice__item {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-3);
  min-height: 44px;
  padding: var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  cursor: pointer;
  box-shadow: var(--nm-raised);
}
.choice__item input {
  flex: none;
  width: 18px;
  height: 18px;
  margin: 4px 0 0;
  accent-color: var(--c-project);
}
.choice__item--on {
  border-color: var(--c-project);
  background: var(--c-project-soft);
}
.choice__item--wrong {
  border-color: var(--co-notice-edge);
  background: var(--co-notice-bg);
}
.numeric {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}
.numeric__row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
}
.numeric__box {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
}
.numeric input,
.table-wrap input,
.step-input__text {
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: 16px;
  box-shadow: var(--nm-inset-sm);
}
.numeric input {
  width: 150px;
  font-variant-numeric: tabular-nums;
}
.numeric input:focus-visible,
.table-wrap input:focus-visible,
.step-input__text:focus-visible {
  border-color: var(--c-project);
  outline: 2px solid var(--c-project-soft);
}
.numeric__row--wrong input,
.table-wrap input.is-wrong {
  border-color: var(--co-notice-edge);
  background: var(--co-notice-bg);
}
.numeric__unit {
  color: var(--c-text-muted);
}
.formula__symbols {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-4);
  margin: 0 0 var(--sp-3);
  font-size: var(--fs-sm);
}
.formula__symbols > div {
  display: flex;
  align-items: baseline;
  gap: var(--sp-2);
}
.formula__symbols dd {
  margin: 0;
  color: var(--c-text-muted);
}
.formula__line {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-3);
}
.formula__prefix {
  flex: none;
  padding-top: var(--sp-3);
  font-size: var(--fs-lg);
}
.formula__editor {
  flex: 1;
  min-width: 0;
}
.table-wrap {
  overflow-x: auto;
}
.table-wrap table {
  border-collapse: collapse;
  font-variant-numeric: tabular-nums;
}
.table-wrap th,
.table-wrap td {
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border);
  text-align: center;
}
.table-wrap th {
  background: var(--c-bg-sunken);
  font-weight: 600;
  box-shadow: var(--nm-inset-sm);
}
.table-wrap input {
  width: 96px;
  text-align: center;
}
.step-input__text {
  width: 100%;
  padding: var(--sp-3);
  line-height: 1.7;
  resize: vertical;
}
@media (max-width: 640px) {
  .formula__line {
    flex-direction: column;
  }
  .formula__editor {
    width: 100%;
  }
}
</style>
