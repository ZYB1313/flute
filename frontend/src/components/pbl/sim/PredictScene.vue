<script setup lang="ts">
/**
 * 预测射击：上方俯视横移的目标、你的估计与每一发的落点；下方是位置与速度估计曲线。
 */
import { computed } from "vue";

import type { SimGoal } from "@/api/pbl";
import type { SimResult, SimValues } from "@/sim";
import type { PredictTrace } from "@/sim/models/aiming";

import { at } from "./sceneUtil";
import SimChart from "./SimChart.vue";

const props = defineProps<{
  values: SimValues;
  result: SimResult<unknown>;
  playhead: number;
  editable: boolean;
  goals: SimGoal[];
  tunable?: string[];
  /** 打开的辅助层（v4.0.0，见 src/sim/layers.ts）。 */
  layers?: string[];
}>();

const has = (id: string): boolean => (props.layers ?? []).includes(id);

const W = 560;
const trace = computed(() => props.result.trace as PredictTrace);
const i = computed(() => at(trace.value.t.length, props.playhead));
const now = computed(() => trace.value.t[i.value] ?? 0);
/** 回放中只显示弹丸已经飞到的那几发；静止画面显示全部 10 发。 */
const shown = computed(() =>
  props.playhead >= 1
    ? trace.value.shots
    : trace.value.shots.filter((s) => s.t + trace.value.delay <= now.value + 1e-9),
);
const span = computed(() => trace.value.amp * 1.35);

function sx(x: number): number {
  return W / 2 + (x / span.value) * (W / 2 - 20);
}

/** 真实速度：三角波的斜率（±速度）。 */
const trueVelocity = computed(() =>
  trace.value.t.map((_, k) => {
    const a = trace.value.truth[Math.max(0, k - 1)];
    const b = trace.value.truth[Math.min(trace.value.truth.length - 1, k + 1)];
    const dt = (trace.value.t[Math.min(trace.value.t.length - 1, k + 1)] - trace.value.t[Math.max(0, k - 1)]) || 1;
    return (b - a) / dt;
  }),
);
</script>

<template>
  <div class="scene scene--stack">
    <svg class="scene__view" :viewBox="`0 0 ${W} 120`" role="img" aria-label="横移目标与落点俯视图">
      <line :x1="sx(-trace.amp)" :x2="sx(trace.amp)" y1="40" y2="40" class="pr__track" />
      <rect
        :x="sx(trace.truth[i] ?? 0) - (trace.halfW / span) * (W / 2 - 20)"
        y="30"
        :width="(trace.halfW * 2 / span) * (W / 2 - 20)"
        height="20"
        rx="3"
        class="pr__target"
      />
      <line
        :x1="sx(trace.estimate[i] ?? 0)"
        :x2="sx(trace.estimate[i] ?? 0)"
        y1="22"
        y2="58"
        class="pr__estimate"
      />
      <g v-if="has('lead')" data-test="pbl-layer-lead">
        <line
          :x1="sx(trace.estimate[i] ?? 0)"
          :x2="sx((trace.estimate[i] ?? 0) + (trace.velocity[i] ?? 0) * (values.lead_ms / 1000))"
          y1="64"
          y2="64"
          class="layer__arrow"
        />
        <text :x="sx(trace.estimate[i] ?? 0)" y="74" class="layer__tag" text-anchor="middle">
          提前量 = 速度 × {{ values.lead_ms }} ms
        </text>
      </g>
      <g v-for="(s, k) in shown" :key="k">
        <circle :cx="sx(s.aim)" :cy="80 + (k % 3) * 9" r="4" :class="s.hit ? 'scene__ok' : 'scene__bad'" />
      </g>
      <text x="10" y="16" class="scene__value">t = {{ now.toFixed(2) }} s</text>
      <text :x="W - 10" y="16" class="scene__value" text-anchor="end">
        <tspan class="pr__legend-target">■</tspan> 目标（13.5 cm 宽）
        <tspan class="pr__legend-est">|</tspan> 你的位置估计 ● 落点
      </text>
      <g transform="translate(10 104)">
        <circle
          v-for="k in 10"
          :key="k"
          :cx="(k - 1) * 16"
          cy="0"
          r="5"
          :class="
            k <= shown.length
              ? shown[k - 1].hit
                ? 'scene__ok'
                : 'scene__bad'
              : 'pr__pending'
          "
        />
        <text x="170" y="4" class="scene__value">命中 {{ shown.filter((s) => s.hit).length }} / {{ shown.length }}</text>
      </g>
    </svg>
    <SimChart
      title="目标位置：真实、观测与你的估计"
      x-label="时间 / s"
      y-label="位置 / m"
      :height="150"
      :series="[
        { x: trace.t, y: trace.measured, tone: 'muted', dots: true, label: '相机读数（带噪声）' },
        { x: trace.t, y: trace.truth, tone: 'project', label: '真实位置' },
        { x: trace.t, y: trace.estimate, tone: 'accent', label: '你的估计' },
        ...(has('filter_compare')
          ? [{ x: trace.t, y: trace.measured, tone: 'danger' as const, dashed: true, label: '不滤波：直接用读数' }]
          : []),
      ]"
      :marks="trace.shots.map((s) => ({ x: s.t + trace.delay, y: s.aim, tone: s.hit ? 'success' : 'danger' }))"
      :cursor="playhead < 1 ? now : null"
    />
    <SimChart
      title="速度：你估出来的 vs 真实的"
      x-label="时间 / s"
      y-label="速度 / (m/s)"
      :height="120"
      :series="[
        { x: trace.t, y: trueVelocity, tone: 'project', dashed: true, label: '真实速度' },
        { x: trace.t, y: trace.velocity, tone: 'accent', label: '速度估计' },
      ]"
      :y-range="[-trace.speed * 2.2, trace.speed * 2.2]"
      :cursor="playhead < 1 ? now : null"
    />
  </div>
</template>

<style scoped src="./scene.css"></style>
<style scoped>
.pr__track {
  stroke: var(--c-border-strong);
  stroke-width: 2;
  stroke-dasharray: 3 4;
}
.pr__target {
  fill: var(--c-project-soft);
  stroke: var(--c-project);
  stroke-width: 2;
}
.pr__estimate {
  stroke: var(--c-accent);
  stroke-width: 2.5;
}
.pr__pending {
  fill: var(--c-bg-hover);
  stroke: var(--c-border-strong);
}
.pr__legend-target {
  fill: var(--c-project);
}
.pr__legend-est {
  fill: var(--c-accent);
  font-weight: 700;
}
</style>
