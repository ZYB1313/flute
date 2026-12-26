<script setup lang="ts">
/**
 * 先猜再验（v4.0.0）：先交预测（选一个 / 画曲线）→ 服务器返回真实结果并锁定预测 →
 * 写一句解释，像「一句话」题一样判。预测对错只记作学习证据，不卡人。
 */
import { computed } from "vue";

import type { PredictReveal, StepFace } from "@/api/pbl";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import ScenePlayer from "@/components/pbl/sim/ScenePlayer.vue";
import { modelFor } from "@/sim";

import CurveSketch from "./CurveSketch.vue";
import { curveOf, sampleAt } from "./curves";

export interface PredictAnswer {
  prediction: string[] | number[];
  explain?: string;
}

const props = defineProps<{
  step: StepFace & { prediction?: unknown; prediction_ok?: boolean | null };
  modelValue: PredictAnswer | null;
  reveal?: PredictReveal | null;
  wrong?: string[];
  disabled?: boolean;
}>();
const emit = defineEmits<{ "update:modelValue": [value: PredictAnswer] }>();

const isCurve = computed(() => props.step.mode === "curve");
const before = computed(() => ({ ...props.step.fixed }));
const after = computed(() => ({ ...props.step.fixed, ...(props.step.change ?? {}) }));
const locked = computed(() => props.step.prediction != null || !!props.reveal);
const revealed = computed(() => locked.value);
const predictionOk = computed(() => props.reveal?.prediction_ok ?? props.step.prediction_ok ?? null);

const refCurve = computed(() =>
  isCurve.value ? curveOf(props.step.model ?? "", props.step.spec, before.value, props.step.observe ?? "") : null,
);
const actualCurve = computed(() =>
  isCurve.value && revealed.value
    ? curveOf(props.step.model ?? "", props.step.spec, after.value, props.step.observe ?? "")
    : null,
);
const xRange = computed<[number, number]>(() => {
  const xs = refCurve.value?.x ?? [];
  return [0, xs.length ? xs[xs.length - 1] : Math.max(...(props.step.curve_x ?? [1])) * 1.2];
});
const yRange = computed<[number, number]>(() => {
  const ys = refCurve.value?.y ?? [1];
  const top = Math.max(...ys, Number(props.step.fixed?.target_deg ?? 0));
  const low = Math.min(0, ...ys);
  return [low, top * 1.7 || 1];
});

const startCurve = computed(() =>
  (props.step.curve_x ?? []).map((x) => (refCurve.value ? Number(sampleAt(refCurve.value, x).toPrecision(4)) : 0)),
);
const points = computed<number[]>(() => {
  const locked = props.step.prediction;
  if (Array.isArray(locked) && typeof locked[0] === "number") return locked as number[];
  const mine = props.modelValue?.prediction;
  return Array.isArray(mine) && typeof mine[0] === "number" ? (mine as number[]) : startCurve.value;
});
const picked = computed<string[]>(() => {
  const locked = props.step.prediction;
  if (Array.isArray(locked) && typeof locked[0] === "string") return locked as string[];
  const mine = props.modelValue?.prediction;
  return Array.isArray(mine) && typeof mine[0] === "string" ? (mine as string[]) : [];
});
const explain = computed(() => props.modelValue?.explain ?? "");
const observeLabel = computed(() => {
  const sim = modelFor(props.step.model, props.step.spec);
  return props.step.metrics?.find((m) => m.id === props.step.observe)?.label ?? (sim ? props.step.observe : "");
});
const changeText = computed(() =>
  Object.entries(props.step.change ?? {})
    .map(([k, v]) => `${k} → ${v}`)
    .join("，"),
);

function emitPrediction(prediction: string[] | number[]): void {
  emit("update:modelValue", { prediction, ...(explain.value ? { explain: explain.value } : {}) });
}

function choose(id: string): void {
  if (locked.value || props.disabled) return;
  emitPrediction(props.step.multi ? (picked.value.includes(id) ? picked.value.filter((p) => p !== id) : [...picked.value, id]) : [id]);
}

function onExplain(event: Event): void {
  const prediction = isCurve.value ? points.value : picked.value;
  emit("update:modelValue", { prediction, explain: (event.target as HTMLTextAreaElement).value });
}

if (!props.modelValue && isCurve.value && startCurve.value.length) emitPrediction(startCurve.value);

function fmt(v: number | undefined): string {
  return v === undefined ? "—" : String(Number(v.toPrecision(3)));
}
</script>

<template>
  <div class="vstep" data-test="pbl-predict">
    <p class="vstep__note">改动：{{ changeText }}。{{ locked ? "预测已锁定。" : "先预测，提交后看真实结果。" }}</p>
    <template v-if="isCurve">
      <CurveSketch
        :xs="step.curve_x ?? []"
        :model-value="points"
        :x-range="xRange"
        :y-range="yRange"
        :reference="refCurve"
        :actual="actualCurve"
        x-label="时间 / s"
        :locked="locked || disabled"
        @update:model-value="emitPrediction"
      />
      <p class="vstep__note">
        虚线：改动前的曲线；带圆点的折线：你的预测{{ revealed ? "；粗的平滑曲线：真实结果" : "" }}。
      </p>
    </template>
    <fieldset v-else class="vstep__q" :disabled="locked || disabled">
      <legend>你的预测</legend>
      <label
        v-for="o in step.options ?? []"
        :key="o.id"
        class="vstep__opt"
        :class="{ 'vstep__opt--on': picked.includes(o.id) }"
      >
        <input
          :type="step.multi ? 'checkbox' : 'radio'"
          :name="`predict-${step.id}`"
          :checked="picked.includes(o.id)"
          :data-test="`pbl-predict-option-${o.id}`"
          @change="choose(o.id)"
        />
        <span>{{ o.text }}</span>
      </label>
    </fieldset>

    <template v-if="revealed">
      <p class="vstep__caption" data-test="pbl-predict-result">
        {{ predictionOk ? "✓ 和你的预测一致。" : "✗ 和你的预测不太一样。" }}
        <template v-if="reveal && observeLabel && !isCurve">
          {{ observeLabel }}：改动前 {{ fmt(reveal.metrics_before[step.observe ?? ""]) }} → 改动后
          {{ fmt(reveal.metrics_after[step.observe ?? ""]) }}。
        </template>
      </p>
      <ScenePlayer
        :model="step.model ?? ''"
        :spec="step.spec"
        :fixed="after"
        :layers="step.layers ?? []"
        autoplay
        data-test="pbl-predict-replay"
      />
      <label class="vstep__field">
        <span>用一句话解释：为什么会这样？</span>
        <textarea
          rows="3"
          maxlength="500"
          :value="explain"
          :disabled="disabled"
          :placeholder="step.placeholder || '因为……'"
          data-test="pbl-predict-explain"
          @input="onExplain"
        />
      </label>
    </template>
    <AiMarkdown v-else class="vstep__note" text="选好（或画好）以后点「检查这一步」，先看真实结果，再写解释。" />
  </div>
</template>

<style scoped src="./steps.css"></style>
