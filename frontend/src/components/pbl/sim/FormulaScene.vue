<script setup lang="ts">
/** 公式模型（v4.0.0）：没有专门的画面，按时间画出内容里声明的几条输出曲线。 */
import { computed } from "vue";

import type { SimGoal } from "@/api/pbl";
import type { FormulaSpec, FormulaTrace, SimResult, SimValues } from "@/sim";

import { at } from "./sceneUtil";
import SimChart, { type Tone } from "./SimChart.vue";

const props = defineProps<{
  values: SimValues;
  result: SimResult<unknown>;
  playhead: number;
  editable: boolean;
  goals: SimGoal[];
  tunable?: string[];
  layers?: string[];
  spec?: unknown;
}>();

const TONES: Tone[] = ["accent", "project", "success", "danger"];
const trace = computed(() => props.result.trace as FormulaTrace);
const spec = computed(() => props.spec as FormulaSpec | undefined);
const index = computed(() => at(trace.value.t.length, props.playhead));
const series = computed(() =>
  (spec.value?.outputs ?? []).map((o, k) => ({
    x: trace.value.t,
    y: trace.value.outputs[o.id] ?? [],
    tone: TONES[k % TONES.length],
    label: o.unit ? `${o.label}（${o.unit}）` : o.label,
  })),
);
</script>

<template>
  <div class="scene scene--stack" data-test="pbl-formula-scene">
    <SimChart
      title="模型输出随时间"
      x-label="时间 t"
      :series="series"
      :cursor="playhead < 1 ? trace.t[index] : null"
    />
    <p class="scene__caption">
      t = {{ (trace.t[index] ?? 0).toFixed(3) }}：
      <span v-for="o in spec?.outputs ?? []" :key="o.id">
        {{ o.label }} {{ (trace.outputs[o.id]?.[index] ?? 0).toFixed(3) }}{{ o.unit }}　
      </span>
    </p>
  </div>
</template>

<style scoped src="./scene.css"></style>
