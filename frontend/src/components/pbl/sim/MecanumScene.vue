<script setup lang="ts">
/**
 * 麦轮底盘：俯视场地。车头朝上（x 向前）、左为 y 正；每个轮子上的箭头是它的转向与转速，
 * 斜纹是辊子方向，中心箭头是四个轮子合成出来的底盘速度。
 */
import { computed } from "vue";

import type { SimGoal } from "@/api/pbl";
import type { SimResult, SimValues } from "@/sim";
import type { MecanumTrace } from "@/sim/models/chassis";

import { at } from "./sceneUtil";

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

const SIZE = 360;
const trace = computed(() => props.result.trace as MecanumTrace);
const tolerance = computed(() => props.goals.find((g) => g.metric === "pos_err_m")?.value ?? 0.05);

/** 场地范围：包住起点、目标和轨迹，再留出车身。 */
const view = computed(() => {
  const xs = [0, trace.value.target[0], ...trace.value.path.map((p) => p[0])];
  const ys = [0, trace.value.target[1], ...trace.value.path.map((p) => p[1])];
  const cx = (Math.min(...xs) + Math.max(...xs)) / 2;
  const cy = (Math.min(...ys) + Math.max(...ys)) / 2;
  const half = Math.max(1, Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys)) / 2 + 0.55;
  return { cx, cy, scale: SIZE / 2 / half };
});

/** 世界坐标 (x 向前, y 向左) → 屏幕：车头朝上，左在左。两个函数签名一致，调用处好读。 */
function sx(_x: number, y: number): number {
  return SIZE / 2 - (y - view.value.cy) * view.value.scale;
}
function sy(x: number, _y: number): number {
  return SIZE / 2 - (x - view.value.cx) * view.value.scale;
}

const pose = computed(() => trace.value.path[at(trace.value.path.length, props.playhead)] ?? [0, 0, 0]);
const pathD = computed(() =>
  trace.value.path.map((p, i) => `${i ? "L" : "M"}${sx(p[0], p[1]).toFixed(1)},${sy(p[0], p[1]).toFixed(1)}`).join(""),
);

const halfL = computed(() => props.values.lx * view.value.scale);
const halfW = computed(() => props.values.ly * view.value.scale);
/** 左前、右前、左后、右后在车身坐标里的屏幕偏移（车头朝上）。 */
const wheels = computed(() => [
  { key: "w1", label: "左前", dx: -halfW.value, dy: -halfL.value, slant: 1 },
  { key: "w2", label: "右前", dx: halfW.value, dy: -halfL.value, slant: -1 },
  { key: "w3", label: "左后", dx: -halfW.value, dy: halfL.value, slant: -1 },
  { key: "w4", label: "右后", dx: halfW.value, dy: halfL.value, slant: 1 },
]);
const maxRpm = 300;
const bodyArrow = computed(() => {
  const { vx, vy } = trace.value.body;
  const k = view.value.scale * 0.5;
  return { x: -vy * k, y: -vx * k };
});
const headingDeg = computed(() => (-pose.value[2] * 180) / Math.PI);
</script>

<template>
  <div class="scene scene--split mec">
    <svg class="scene__view" :viewBox="`0 0 ${SIZE} ${SIZE}`" role="img" aria-label="麦轮底盘俯视图">
      <g class="mec__grid">
        <line
          v-for="k in 13"
          :key="`v${k}`"
          :x1="(k - 1) * (SIZE / 12)"
          :x2="(k - 1) * (SIZE / 12)"
          y1="0"
          :y2="SIZE"
        />
        <line
          v-for="k in 13"
          :key="`h${k}`"
          x1="0"
          :x2="SIZE"
          :y1="(k - 1) * (SIZE / 12)"
          :y2="(k - 1) * (SIZE / 12)"
        />
      </g>
      <circle
        :cx="sx(trace.target[0], trace.target[1])"
        :cy="sy(trace.target[0], trace.target[1])"
        :r="Math.max(4, tolerance * view.scale)"
        class="mec__target"
      />
      <text :x="sx(trace.target[0], trace.target[1]) + 10" :y="sy(trace.target[0], trace.target[1]) - 8" class="scene__label">
        目标
      </text>
      <path :d="pathD" class="mec__path" />
      <g :transform="`translate(${sx(pose[0], pose[1])} ${sy(pose[0], pose[1])}) rotate(${headingDeg})`">
        <rect :x="-halfW" :y="-halfL" :width="halfW * 2" :height="halfL * 2" rx="6" class="scene__body" />
        <polygon :points="`0,${-halfL + 4} -6,${-halfL + 14} 6,${-halfL + 14}`" class="mec__nose" />
        <g v-for="w in wheels" :key="w.key" :transform="`translate(${w.dx} ${w.dy})`">
          <rect x="-7" y="-13" width="14" height="26" rx="3" class="mec__wheel" />
          <line v-for="k in 3" :key="k" :x1="-6" :y1="-9 + (k - 1) * 8 - 3 * w.slant" :x2="6" :y2="-9 + (k - 1) * 8 + 3 * w.slant" class="mec__roller" />
          <line
            v-if="has('roller_forces') && Math.abs(values[w.key]) > 0.5"
            x1="0"
            y1="0"
            :x2="(values[w.key] / maxRpm) * 24 * w.slant"
            :y2="(-values[w.key] / maxRpm) * 24"
            class="layer__arrow layer__arrow--alt"
            data-test="pbl-layer-roller_forces"
          />
          <line
            v-if="Math.abs(values[w.key]) > 0.5"
            x1="0"
            y1="0"
            :x2="0"
            :y2="(-values[w.key] / maxRpm) * 34"
            class="mec__arrow"
            :marker-end="`url(#mec-head)`"
          />
        </g>
        <line
          v-if="Math.hypot(bodyArrow.x, bodyArrow.y) > 1"
          x1="0"
          y1="0"
          :x2="bodyArrow.x"
          :y2="bodyArrow.y"
          class="mec__velocity"
          :marker-end="`url(#mec-head-v)`"
        />
      </g>
      <circle
        :cx="sx(trace.target[0], trace.target[1])"
        :cy="sy(trace.target[0], trace.target[1])"
        :r="Math.max(6, tolerance * view.scale)"
        class="mec__ring"
      />
      <defs>
        <marker id="mec-head" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
          <path d="M0,0 L10,5 L0,10 z" class="mec__arrowhead" />
        </marker>
        <marker id="mec-head-v" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
          <path d="M0,0 L10,5 L0,10 z" class="mec__arrowhead-v" />
        </marker>
      </defs>
      <text x="8" :y="SIZE - 8" class="scene__value">
        终点 ({{ result.metrics.end_x.toFixed(2) }}, {{ result.metrics.end_y.toFixed(2) }}) m · 每格 {{ (SIZE / 12 / view.scale).toFixed(2) }} m
      </text>
    </svg>
    <div class="mec__side">
      <p class="scene__caption">车头朝上；向左为 y 正方向。</p>
      <ul class="mec__speeds">
        <li v-for="w in wheels" :key="w.key">
          <span>{{ w.label }}</span>
          <strong :class="{ 'is-zero': Math.abs(values[w.key]) < 0.5 }">
            {{ values[w.key] > 0 ? "↑" : values[w.key] < 0 ? "↓" : "·" }} {{ Math.abs(values[w.key]).toFixed(0) }} rpm
          </strong>
        </li>
      </ul>
      <p class="scene__caption">
        合成速度：向前 {{ trace.body.vx.toFixed(2) }} m/s，向左 {{ trace.body.vy.toFixed(2) }} m/s，
        转动 {{ ((trace.body.wz * 180) / Math.PI).toFixed(1) }}°/s
      </p>
    </div>
  </div>
</template>

<style scoped src="./scene.css"></style>
<style scoped>
.scene--split.mec {
  grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr);
}
.mec__grid line {
  stroke: var(--c-border);
  stroke-width: 1;
}
.mec__target {
  fill: var(--co-answer-bg);
  stroke: var(--c-success);
  stroke-width: 2;
}
.mec__ring {
  fill: none;
  stroke: var(--c-success);
  stroke-width: 2;
  stroke-dasharray: 3 2;
}
.mec__path {
  fill: none;
  stroke: var(--co-summary-edge);
  stroke-width: 2;
  stroke-dasharray: 4 3;
}
.mec__nose {
  fill: var(--c-accent);
}
.mec__wheel {
  fill: var(--c-text-muted);
}
.mec__roller {
  stroke: var(--c-bg-elev);
  stroke-width: 1.4;
}
.mec__arrow {
  stroke: var(--c-warning);
  stroke-width: 3;
}
.mec__arrowhead {
  fill: var(--c-warning);
}
.mec__velocity {
  stroke: var(--c-accent);
  stroke-width: 3;
}
.mec__arrowhead-v {
  fill: var(--c-accent);
}
.mec__side {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
.mec__speeds {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
  font-size: var(--fs-sm);
}
.mec__speeds li {
  display: flex;
  flex-direction: column;
  padding: 6px 8px;
  border-radius: var(--r-sm);
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}
.mec__speeds span {
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
}
.mec__speeds strong {
  font-variant-numeric: tabular-nums;
}
.mec__speeds strong.is-zero {
  color: var(--c-text-faint);
}
</style>
