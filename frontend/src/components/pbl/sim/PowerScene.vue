<script setup lang="ts">
/** 功率限制：底盘沿 3 米跑道冲出去；下面是功率（对照上限）与缓冲能量随时间的变化。 */
import { computed } from "vue";

import type { SimGoal } from "@/api/pbl";
import type { SimResult, SimValues } from "@/sim";
import type { PowerTrace } from "@/sim/models/chassis";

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
const trace = computed(() => props.result.trace as PowerTrace);
const i = computed(() => at(trace.value.t.length, props.playhead));
const now = computed(() => trace.value.t[i.value] ?? 0);
const x = computed(() => trace.value.x[i.value] ?? 0);
const over = computed(() => (trace.value.power[i.value] ?? 0) > trace.value.limit);
const timeGoal = computed(() => props.goals.find((g) => g.metric === "time_s")?.value ?? null);

function sx(v: number): number {
  return 40 + (v / Math.max(trace.value.distance, 0.1)) * (W - 90);
}
</script>

<template>
  <div class="scene scene--stack">
    <svg class="scene__view" :viewBox="`0 0 ${W} 96`" role="img" aria-label="底盘在跑道上的位置">
      <line :x1="sx(0)" :x2="sx(trace.distance)" y1="58" y2="58" class="pw__track" />
      <line :x1="sx(trace.distance)" :x2="sx(trace.distance)" y1="30" y2="70" class="pw__finish" />
      <text :x="sx(trace.distance)" y="24" class="scene__label" text-anchor="middle">{{ trace.distance }} m</text>
      <rect :x="sx(x) - 18" y="40" width="36" height="24" rx="5" :class="over ? 'pw__robot pw__robot--over' : 'pw__robot'" />
      <text x="10" y="88" class="scene__value">
        t = {{ now.toFixed(2) }} s · 速度 {{ (trace.speed[i] ?? 0).toFixed(2) }} m/s · 功率
        {{ (trace.power[i] ?? 0).toFixed(0) }} W · 缓冲 {{ (trace.buffer[i] ?? 0).toFixed(1) }} J
      </text>
      <g v-if="has('buffer_tank')" data-test="pbl-layer-buffer_tank">
        <rect :x="W - 34" y="24" width="22" height="50" class="layer__tank" />
        <rect
          :x="W - 34"
          :y="74 - 50 * Math.max(0, (trace.buffer[i] ?? 0) / (trace.cap || 1))"
          width="22"
          :height="50 * Math.max(0, (trace.buffer[i] ?? 0) / (trace.cap || 1))"
          class="layer__fill"
        />
        <text :x="W - 38" y="72" class="layer__tag" text-anchor="end">缓冲</text>
      </g>
      <text v-if="over" :x="W - 10" y="18" class="pw__warn" text-anchor="end">超过功率上限，正在消耗缓冲能量</text>
    </svg>
    <SimChart
      title="底盘功率"
      x-label="时间 / s"
      y-label="W"
      :height="140"
      :series="[
        { x: trace.t, y: trace.power, tone: 'accent', label: '功率' },
        ...(has('power_area')
          ? [{ x: trace.t, y: trace.power.map((p) => Math.max(p, trace.limit)), tone: 'danger' as const, label: '超出上限的部分', dashed: true }]
          : []),
      ]"
      :lines="[{ y: trace.limit, label: `上限 ${trace.limit} W`, tone: 'danger' }]"
      :cursor="playhead < 1 ? now : null"
    />
    <SimChart
      title="缓冲能量"
      x-label="时间 / s"
      y-label="J"
      :height="120"
      :series="[{ x: trace.t, y: trace.buffer, tone: 'project', label: '剩余缓冲能量' }]"
      :lines="[{ y: 0, label: '用完会被判罚', tone: 'danger' }]"
      :y-range="[Math.min(-5, ...trace.buffer) * 1.1, trace.cap * 1.1]"
      :cursor="playhead < 1 ? now : null"
    />
    <p v-if="has('power_area')" class="scene__caption" data-test="pbl-layer-power_area">
      功率曲线高出上限的那块面积，就是消耗掉的缓冲能量：这次最多用掉
      {{ Math.max(0, trace.cap - result.metrics.min_buffer_j).toFixed(1) }} J。
    </p>
    <p class="scene__caption">
      到点用时 {{ result.metrics.time_s.toFixed(2) }} s{{ timeGoal !== null ? `（要求 ≤ ${timeGoal} s）` : "" }}，
      峰值功率 {{ result.metrics.peak_power_w.toFixed(0) }} W。
    </p>
  </div>
</template>

<style scoped src="./scene.css"></style>
<style scoped>
.pw__track {
  stroke: var(--c-border-strong);
  stroke-width: 3;
}
.pw__finish {
  stroke: var(--c-project);
  stroke-width: 2;
  stroke-dasharray: 4 3;
}
.pw__robot {
  fill: var(--c-bg-elev);
  stroke: var(--c-text-muted);
  stroke-width: 2;
}
.pw__robot--over {
  fill: var(--co-danger-bg);
  stroke: var(--c-danger);
}
.pw__warn {
  fill: var(--c-danger);
  font-size: 11px;
}
</style>
