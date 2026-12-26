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
  /** 打开的辅助层（v4.0.0，见 src/sim/layers.ts）。 */
  layers?: string[];
}>();

const has = (id: string): boolean => (props.layers ?? []).includes(id);

const trace = computed(() => props.result.trace as FlywheelTrace);
const now = computed(() => props.playhead * trace.value.end);
const limit = computed(() => props.goals.find((g) => g.metric === "max_speed")?.value ?? null);
const fired = computed(() => trace.value.bullets.filter((b) => b.t <= now.value + 1e-9));
/** 轮子转过的角度（示意，转速越高转得越快）。 */
const spin = computed(() => now.value * trace.value.setpoint * 40);
/** 误差积分（画面用，按抽稀后的曲线做梯形积分；判题不用它）。 */
const integral = computed(() => {
  const { x, y } = trace.value.speed;
  let acc = 0;
  for (let k = 1; k < x.length && x[k] <= now.value; k++) {
    const e0 = trace.value.setpoint - y[k - 1];
    const e1 = trace.value.setpoint - y[k];
    acc += ((e0 + e1) / 2) * (x[k] - x[k - 1]);
  }
  return acc;
});
const dropPerShot = computed(() => props.values.drop ?? 0);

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
      <g v-if="has('integral_bar')" data-test="pbl-layer-integral_bar">
        <rect x="470" y="10" width="24" height="90" class="layer__tank" />
        <rect
          x="470"
          :y="100 - Math.min(90, Math.abs(integral) * 60)"
          width="24"
          :height="Math.min(90, Math.abs(integral) * 60)"
          class="layer__fill"
        />
        <text x="466" y="8" class="layer__tag" text-anchor="end">∫e dt = {{ integral.toFixed(3) }}</text>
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
    <p v-if="has('energy_loss')" class="scene__caption" data-test="pbl-layer-energy_loss">
      每发弹丸从摩擦轮上带走约 {{ dropPerShot }} m/s 的转速；下一发到来前（{{ (1000 / (values.rate_hz || 1)).toFixed(0) }} ms）
      控制器要把它补回来，补不回来就一发比一发慢。
    </p>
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
