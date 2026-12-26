<script setup lang="ts">
/** 摩擦轮：两个轮子夹着弹丸甩出去，下方是转速曲线与每一发的弹速。 */
import { computed } from "vue";

import type { SimGoal } from "@/api/pbl";
import type { SimResult, SimValues } from "@/sim";
import type { FlywheelTrace } from "@/sim/models/control";

import SimChart from "./SimChart.vue";

const props = defineProps<{
  values: SimValues;
  result: SimResult<unknown>;
  playhead: number;
  editable: boolean;
  goals: SimGoal[];
  tunable?: string[];
}>();

const trace = computed(() => props.result.trace as FlywheelTrace);
const now = computed(() => props.playhead * trace.value.end);
const limit = computed(() => props.goals.find((g) => g.metric === "max_speed")?.value ?? null);
const fired = computed(() => trace.value.bullets.filter((b) => b.t <= now.value + 1e-9));
/** 轮子转过的角度（示意，转速越高转得越快）。 */
const spin = computed(() => now.value * trace.value.setpoint * 40);

function over(v: number): boolean {
  return limit.value !== null && v > limit.value + 1e-9;
}
</script>

<template>
  <div class="scene scene--stack">
    <svg class="scene__view" viewBox="0 0 520 120" role="img" aria-label="摩擦轮发射示意">
      <g v-for="cy in [34, 86]" :key="cy" :transform="`rotate(${cy === 34 ? spin : -spin} 90 ${cy})`">
        <circle cx="90" :cy="cy" r="24" class="fw__wheel" />
        <line v-for="k in 4" :key="k" x1="90" :y1="cy" :x2="90 + 22 * Math.cos((k * Math.PI) / 2)" :y2="cy + 22 * Math.sin((k * Math.PI) / 2)" class="fw__spoke" />
      </g>
      <line x1="20" y1="60" x2="500" y2="60" class="fw__lane" />
      <g v-for="(b, i) in fired" :key="i">
        <circle
          :cx="Math.min(500, 118 + (now - b.t) * 1600 * (b.v / 25))"
          cy="60"
          r="5"
          :class="over(b.v) ? 'scene__bad' : 'scene__ok'"
        />
      </g>
      <text x="140" y="114" class="scene__value">
        t = {{ now.toFixed(2) }} s · 已发射 {{ fired.length }} / {{ trace.bullets.length }} 发
      </text>
    </svg>
    <SimChart
      title="摩擦轮转速（折合弹速）"
      x-label="时间 / s"
      y-label="m/s"
      :series="[{ ...trace.speed, tone: 'accent', label: '转速' }]"
      :lines="[
        { y: trace.setpoint, label: `设定 ${trace.setpoint}`, tone: 'muted' },
        ...(limit !== null ? [{ y: limit, label: `上限 ${limit}`, tone: 'danger' as const }] : []),
      ]"
      :marks="trace.bullets.map((b, i) => ({ x: b.t, y: b.v, tone: over(b.v) ? 'danger' : 'success', label: `${i + 1}` }))"
      :cursor="playhead < 1 ? now : null"
    />
    <ul class="scene__chips" aria-label="每一发的弹速">
      <li v-for="(b, i) in trace.bullets" :key="i" :class="{ 'is-bad': over(b.v) }">
        第 {{ i + 1 }} 发 {{ b.v.toFixed(2) }} m/s
      </li>
    </ul>
  </div>
</template>

<style scoped src="./scene.css"></style>
<style scoped>
.fw__wheel {
  fill: var(--c-bg-elev);
  stroke: var(--c-text-muted);
  stroke-width: 2;
}
.fw__spoke {
  stroke: var(--c-text-muted);
  stroke-width: 2;
}
.fw__lane {
  stroke: var(--c-border-strong);
  stroke-dasharray: 4 6;
}
</style>
