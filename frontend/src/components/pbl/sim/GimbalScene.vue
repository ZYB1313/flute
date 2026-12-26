<script setup lang="ts">
/** 云台 PID：俯视的云台随时间转向目标，右侧是阶跃响应曲线。 */
import { computed } from "vue";

import type { SimGoal } from "@/api/pbl";
import type { SimResult, SimValues } from "@/sim";
import type { StepTrace } from "@/sim/models/control";

import { at } from "./sceneUtil";
import SimChart from "./SimChart.vue";

const props = defineProps<{
  values: SimValues;
  result: SimResult<unknown>;
  playhead: number;
  editable: boolean;
  goals: SimGoal[];
  tunable?: string[];
}>();

const trace = computed(() => props.result.trace as StepTrace);
const index = computed(() => at(trace.value.response.y.length, props.playhead));
const angle = computed(() => trace.value.response.y[index.value] ?? 0);
const time = computed(() => trace.value.response.x[index.value] ?? 0);
const target = computed(() => trace.value.target);
const peakAt = computed(() => {
  const ys = trace.value.response.y;
  let best = 0;
  ys.forEach((y, i) => {
    if (y > ys[best]) best = i;
  });
  return best;
});

/** 俯视图：0° 朝上，向右为正；角度放大 2 倍画，晃动更看得清。 */
function ray(deg: number, length: number): { x: number; y: number } {
  const rad = ((deg * 2 - 90) * Math.PI) / 180;
  return { x: 100 + length * Math.cos(rad), y: 110 + length * Math.sin(rad) };
}

const band = computed(() => 0.02 * Math.abs(target.value));
</script>

<template>
  <div class="scene scene--split">
    <svg class="scene__top" viewBox="0 0 200 200" role="img" :aria-label="`云台现在指向 ${angle.toFixed(1)} 度`">
      <circle cx="100" cy="110" r="70" class="scene__ring" />
      <line x1="100" y1="110" :x2="ray(target, 82).x" :y2="ray(target, 82).y" class="scene__target" />
      <text :x="ray(target, 90).x" :y="ray(target, 90).y" class="scene__label" text-anchor="middle">
        目标 {{ target }}°
      </text>
      <rect x="78" y="88" width="44" height="44" rx="8" class="scene__body" />
      <line x1="100" y1="110" :x2="ray(angle, 64).x" :y2="ray(angle, 64).y" class="scene__barrel" />
      <circle cx="100" cy="110" r="9" class="scene__hub" />
      <text x="100" y="196" class="scene__value" text-anchor="middle">
        {{ time.toFixed(2) }} s · 指向 {{ angle.toFixed(1) }}°
      </text>
    </svg>
    <SimChart
      class="scene__chart"
      title="云台角度随时间"
      x-label="时间 / s"
      y-label="角度 / °"
      :series="[{ ...trace.response, tone: 'accent', label: '云台角度' }]"
      :lines="[
        { y: target, label: `目标 ${target}°`, tone: 'project' },
        { y: target + band, label: '', tone: 'muted' },
        { y: target - band, label: '±2%', tone: 'muted' },
      ]"
      :marks="[
        {
          x: trace.response.x[peakAt],
          y: trace.response.y[peakAt],
          tone: 'danger',
          label: `最高 ${trace.response.y[peakAt].toFixed(1)}°`,
        },
      ]"
      :cursor="playhead < 1 ? time : null"
      :y-range="[0, Math.max(target * 1.5, trace.response.y[peakAt] * 1.08)]"
    />
  </div>
</template>

<style scoped src="./scene.css"></style>
