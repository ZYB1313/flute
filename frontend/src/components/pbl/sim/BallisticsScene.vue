<script setup lang="ts">
/**
 * 弹道：侧视图。可以直接拖动枪管改抬枪角度；竖直方向放大显示，几厘米的偏差也看得见。
 */
import { computed, ref } from "vue";

import type { SimGoal } from "@/api/pbl";
import type { SimResult, SimValues } from "@/sim";
import type { BallisticsTrace } from "@/sim/models/aiming";

import { at, svgPoint } from "./sceneUtil";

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
const emit = defineEmits<{ set: [id: string, value: number]; commit: [] }>();

const W = 560;
const H = 260;
const PAD = { left: 50, right: 30, top: 24, bottom: 34 };
const GUN = { x: PAD.left, y: 0 };

const trace = computed(() => props.result.trace as BallisticsTrace);
const hitWindow = computed(() => (props.goals.find((g) => g.metric === "abs_miss_cm")?.value ?? 6) / 100);
const distance = computed(() => props.values.distance);
const targetH = computed(() => props.values.target_h);

const yRange = computed<[number, number]>(() => {
  const ys = [...trace.value.path.map((p) => p[1]), targetH.value + 0.15, targetH.value - 0.15, 0];
  const lo = Math.min(...ys);
  const hi = Math.max(...ys);
  const pad = (hi - lo) * 0.12 + 0.02;
  return [lo - pad, hi + pad];
});

function sx(x: number): number {
  return PAD.left + (x / (distance.value + 0.4)) * (W - PAD.left - PAD.right);
}
function sy(y: number): number {
  const [lo, hi] = yRange.value;
  return H - PAD.bottom - ((y - lo) / (hi - lo)) * (H - PAD.top - PAD.bottom);
}

const gunY = computed(() => sy(0));
const pathD = computed(() =>
  trace.value.path.map((p, i) => `${i ? "L" : "M"}${sx(p[0]).toFixed(1)},${sy(p[1]).toFixed(1)}`).join(""),
);
const bullet = computed(() => trace.value.path[at(trace.value.path.length, props.playhead)] ?? [0, 0]);
const miss = computed(() => props.result.metrics.miss_cm);
/** 当前点的速度（由轨迹差分得到，画面用）。 */
const velocity = computed(() => {
  const path = trace.value.path;
  const k = Math.min(path.length - 1, Math.max(1, at(path.length, props.playhead)));
  const [x0, y0] = path[k - 1] ?? [0, 0];
  const [x1, y1] = path[k] ?? [0, 0];
  const dx = x1 - x0;
  const dy = y1 - y0;
  const len = Math.hypot(dx, dy) || 1;
  return { ux: dx / len, uy: dy / len };
});
const vacuumD = computed(() => {
  const a = (props.values.pitch_deg * Math.PI) / 180;
  const v0 = props.values.v0;
  const g = props.values.g ?? 9.8;
  const pts: string[] = [];
  const tEnd = distance.value / Math.max(0.1, v0 * Math.cos(a));
  for (let k = 0; k <= 40; k++) {
    const t = (tEnd * k) / 40;
    const x = v0 * Math.cos(a) * t;
    const y = v0 * Math.sin(a) * t - 0.5 * g * t * t;
    pts.push(`${k ? "L" : "M"}${sx(x).toFixed(1)},${sy(y).toFixed(1)}`);
  }
  return pts.join("");
});
const canDrag = computed(() => props.editable && (props.tunable ?? []).includes("pitch_deg"));

/** 枪管按真实角度画（不随竖直放大变形），拖动时也按真实角度换算。 */
const barrel = computed(() => {
  const rad = (props.values.pitch_deg * Math.PI) / 180;
  return { x: GUN.x + 46 * Math.cos(rad), y: gunY.value - 46 * Math.sin(rad) };
});

const svg = ref<SVGSVGElement | null>(null);
const dragging = ref(false);

function onDown(event: PointerEvent): void {
  if (!canDrag.value) return;
  dragging.value = true;
  (event.target as Element).setPointerCapture?.(event.pointerId);
}
function onMove(event: PointerEvent): void {
  if (!dragging.value || !svg.value) return;
  const p = svgPoint(svg.value, event);
  const deg = (Math.atan2(gunY.value - p.y, Math.max(1, p.x - GUN.x)) * 180) / Math.PI;
  emit("set", "pitch_deg", deg);
}
function onUp(): void {
  if (!dragging.value) return;
  dragging.value = false;
  emit("commit");
}
</script>

<template>
  <div class="scene scene--stack">
    <svg
      ref="svg"
      class="scene__view"
      :viewBox="`0 0 ${W} ${H}`"
      role="img"
      :aria-label="`抬枪 ${values.pitch_deg.toFixed(2)} 度，落点偏差 ${miss.toFixed(1)} 厘米`"
      @pointermove="onMove"
      @pointerup="onUp"
      @pointercancel="onUp"
    >
      <line :x1="PAD.left" :x2="W - PAD.right" :y1="gunY" :y2="gunY" class="bal__level" />
      <text :x="GUN.x + 64" :y="gunY + 14" class="scene__hint">枪口水平线</text>
      <rect
        v-if="targetH > 0.01"
        :x="sx(distance) - 18"
        :y="sy(targetH - 0.07)"
        width="36"
        :height="Math.max(0, H - PAD.bottom - sy(targetH - 0.07))"
        class="bal__step"
      />
      <rect :x="sx(distance) - 5" :y="sy(targetH + 0.0625)" width="10" :height="sy(targetH - 0.0625) - sy(targetH + 0.0625)" class="bal__plate" />
      <rect
        :x="sx(distance) - 9"
        :y="sy(targetH + hitWindow)"
        width="18"
        :height="sy(targetH - hitWindow) - sy(targetH + hitWindow)"
        class="bal__window"
      />
      <text :x="sx(distance)" :y="sy(targetH + hitWindow) - 6" class="scene__label" text-anchor="middle">
        装甲板 ±{{ Math.round(hitWindow * 100) }} cm
      </text>
      <path :d="pathD" class="bal__path" />
      <path v-if="has('vacuum_path')" :d="vacuumD" class="layer__ghost" data-test="pbl-layer-vacuum_path" />
      <text v-if="has('vacuum_path')" :x="sx(distance) - 20" :y="sy(targetH) - 30" class="layer__tag" text-anchor="end">
        虚线：没有空气阻力时
      </text>
      <circle :cx="sx(bullet[0])" :cy="sy(bullet[1])" r="4" class="bal__bullet" />
      <g v-if="has('velocity_triangle')" data-test="pbl-layer-velocity_triangle">
        <line :x1="sx(bullet[0])" :y1="sy(bullet[1])" :x2="sx(bullet[0]) + 40 * velocity.ux" :y2="sy(bullet[1])" class="layer__arrow" />
        <line
          :x1="sx(bullet[0]) + 40 * velocity.ux"
          :y1="sy(bullet[1])"
          :x2="sx(bullet[0]) + 40 * velocity.ux"
          :y2="sy(bullet[1]) - 40 * velocity.uy * 6"
          class="layer__arrow layer__arrow--alt"
        />
        <text :x="sx(bullet[0]) + 20" :y="sy(bullet[1]) + 14" class="layer__tag" text-anchor="middle">vx</text>
        <text :x="sx(bullet[0]) + 46 * velocity.ux" :y="sy(bullet[1]) - 20 * velocity.uy * 6" class="layer__tag">vy</text>
      </g>
      <g v-if="has('drag_vector') && values.k_drag > 0" data-test="pbl-layer-drag_vector">
        <line
          :x1="sx(bullet[0])"
          :y1="sy(bullet[1])"
          :x2="sx(bullet[0]) - 34 * velocity.ux"
          :y2="sy(bullet[1]) + 34 * velocity.uy * 6"
          class="layer__arrow layer__arrow--bad"
        />
        <text :x="sx(bullet[0]) - 38 * velocity.ux" :y="sy(bullet[1]) - 8" class="layer__tag" text-anchor="end">
          阻力 ∝ k·v²
        </text>
      </g>
      <rect :x="GUN.x - 30" :y="gunY - 12" width="34" height="24" rx="5" class="scene__body" />
      <line :x1="GUN.x" :y1="gunY" :x2="barrel.x" :y2="barrel.y" class="scene__barrel" />
      <circle
        v-if="canDrag"
        :cx="barrel.x"
        :cy="barrel.y"
        r="11"
        class="scene__handle bal__grip"
        data-test="pbl-sim-drag-barrel"
        @pointerdown="onDown"
      />
      <text :x="PAD.left" :y="H - 10" class="scene__value">
        抬枪 {{ values.pitch_deg.toFixed(2) }}° · 距离 {{ distance }} m
        · 落点{{ miss >= 0 ? "偏高" : "偏低" }} {{ Math.abs(miss).toFixed(1) }} cm
      </text>
      <text :x="W - PAD.right" :y="H - 10" class="scene__hint" text-anchor="end">竖直方向放大显示</text>
      <text v-if="canDrag" :x="GUN.x - 30" :y="PAD.top - 6" class="scene__hint">拖动枪口圆点可以直接改角度</text>
    </svg>
  </div>
</template>

<style scoped src="./scene.css"></style>
<style scoped>
.bal__level {
  stroke: var(--c-border-strong);
  stroke-dasharray: 4 5;
}
.bal__path {
  fill: none;
  stroke: var(--co-summary-edge);
  stroke-width: 2;
  stroke-dasharray: 2 3;
}
.bal__bullet {
  fill: var(--co-summary-edge);
}
.bal__plate {
  fill: var(--c-text-muted);
}
.bal__window {
  fill: var(--co-answer-bg);
  stroke: var(--c-success);
  stroke-width: 1.5;
  opacity: 0.85;
}
.bal__step {
  fill: var(--c-bg-hover);
  stroke: var(--c-border-strong);
}
.bal__grip {
  fill: var(--c-accent);
  fill-opacity: 0.18;
  stroke: var(--c-accent);
  stroke-width: 2;
}
</style>
