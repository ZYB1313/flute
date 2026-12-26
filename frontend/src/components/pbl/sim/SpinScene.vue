<script setup lang="ts">
/** 小陀螺：俯视底盘在自旋，枪口应该一直指向上方的目标；右侧是指向误差随时间的变化。 */
import { computed } from "vue";

import type { SimGoal } from "@/api/pbl";
import type { SimResult, SimValues } from "@/sim";
import type { SpinTrace } from "@/sim/models/control";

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

const trace = computed(() => props.result.trace as SpinTrace);
const i = computed(() => at(trace.value.t.length, props.playhead));
const chassis = computed(() => trace.value.chassis[i.value] ?? 0);
const aim = computed(() => trace.value.aim[i.value] ?? 0);
const limit = computed(() => props.goals.find((g) => g.metric === "max_err_deg")?.value ?? null);
const errors = computed(() => trace.value.aim.map((a) => a));
</script>

<template>
  <div class="scene scene--split">
    <svg class="scene__top" viewBox="0 0 200 200" role="img" :aria-label="`枪口偏离目标 ${aim.toFixed(1)} 度`">
      <line x1="100" y1="100" x2="100" y2="12" class="scene__target" />
      <text x="106" y="18" class="scene__label">目标</text>
      <g :transform="`rotate(${-chassis} 100 100)`">
        <rect x="62" y="62" width="76" height="76" rx="8" class="scene__body" />
        <rect v-for="(p, k) in [[56, 56], [132, 56], [56, 132], [132, 132]]" :key="k" :x="p[0] - 4" :y="p[1] - 8" width="8" height="16" rx="2" class="spin__wheel" />
      </g>
      <g :transform="`rotate(${-aim} 100 100)`">
        <circle cx="100" cy="100" r="16" class="spin__turret" />
        <line x1="100" y1="100" x2="100" y2="40" class="scene__barrel" />
      </g>
      <g v-if="has('angle_sum')" data-test="pbl-layer-angle_sum">
        <text x="6" y="14" class="layer__tag">底盘转过 ψ = {{ chassis.toFixed(0) }}°</text>
        <text x="6" y="28" class="layer__tag">云台相对底盘 φ = {{ (aim - chassis).toFixed(0) }}°</text>
        <text x="6" y="42" class="layer__tag">ψ + φ = {{ aim.toFixed(1) }}°（要保持 0）</text>
      </g>
      <text x="100" y="194" class="scene__value" text-anchor="middle">
        枪口偏差 {{ aim >= 0 ? "+" : "" }}{{ aim.toFixed(1) }}°
      </text>
    </svg>
    <SimChart
      title="枪口指向误差"
      x-label="时间 / s"
      y-label="°"
      :series="[{ x: trace.t, y: errors, tone: 'accent', label: '指向误差' }]"
      :lines="
        limit !== null
          ? [
              { y: limit, label: `+${limit}°`, tone: 'danger' },
              { y: -limit, label: `−${limit}°`, tone: 'danger' },
            ]
          : []
      "
      :marks="[{ x: trace.settle, y: 0, tone: 'muted', label: '开始统计' }]"
      :cursor="playhead < 1 ? trace.t[i] : null"
    />
  </div>
</template>

<style scoped src="./scene.css"></style>
<style scoped>
.spin__wheel {
  fill: var(--c-text-muted);
}
.spin__turret {
  fill: var(--c-accent-soft);
  stroke: var(--c-accent);
  stroke-width: 2;
}
</style>
