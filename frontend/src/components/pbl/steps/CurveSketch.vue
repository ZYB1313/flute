<script setup lang="ts">
/** 在图上拖几个点画出预测曲线（v4.0.0 先猜再验 · 画曲线）。 */
import { computed, ref } from "vue";

import type { Curve } from "./curves";

const props = defineProps<{
  xs: number[];
  modelValue: number[];
  xRange: [number, number];
  yRange: [number, number];
  reference?: Curve | null;
  actual?: Curve | null;
  xLabel?: string;
  yLabel?: string;
  locked?: boolean;
}>();
const emit = defineEmits<{ "update:modelValue": [value: number[]] }>();

const W = 440;
const H = 220;
const PAD = { left: 44, right: 12, top: 12, bottom: 30 };
const svg = ref<SVGSVGElement | null>(null);
const dragging = ref(-1);

const sx = (x: number): number =>
  PAD.left + ((x - props.xRange[0]) / (props.xRange[1] - props.xRange[0] || 1)) * (W - PAD.left - PAD.right);
const sy = (y: number): number =>
  H - PAD.bottom - ((y - props.yRange[0]) / (props.yRange[1] - props.yRange[0] || 1)) * (H - PAD.top - PAD.bottom);
const unY = (py: number): number =>
  props.yRange[0] + ((H - PAD.bottom - py) / (H - PAD.top - PAD.bottom)) * (props.yRange[1] - props.yRange[0]);

function path(curve: Curve | null | undefined): string {
  if (!curve) return "";
  return curve.x
    .map((x, i) => `${i ? "L" : "M"}${sx(x).toFixed(1)},${sy(curve.y[i]).toFixed(1)}`)
    .join("");
}

const guess = computed(() =>
  props.xs.map((x, i) => `${i ? "L" : "M"}${sx(x).toFixed(1)},${sy(props.modelValue[i] ?? 0).toFixed(1)}`).join(""),
);
const ticksY = computed(() => {
  const [a, b] = props.yRange;
  return [0, 0.25, 0.5, 0.75, 1].map((k) => a + (b - a) * k);
});

function onDown(i: number, event: PointerEvent): void {
  if (props.locked) return;
  dragging.value = i;
  (event.target as Element).setPointerCapture?.(event.pointerId);
}

function onMove(event: PointerEvent): void {
  if (dragging.value < 0 || !svg.value) return;
  const matrix = svg.value.getScreenCTM();
  if (!matrix) return;
  const p = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
  const y = Math.min(props.yRange[1], Math.max(props.yRange[0], unY(p.y)));
  const next = [...props.modelValue];
  next[dragging.value] = Number(y.toPrecision(4));
  emit("update:modelValue", next);
}

function onKey(i: number, event: KeyboardEvent): void {
  if (props.locked) return;
  const stepY = (props.yRange[1] - props.yRange[0]) / 50;
  const delta = event.key === "ArrowUp" ? stepY : event.key === "ArrowDown" ? -stepY : 0;
  if (!delta) return;
  event.preventDefault();
  const next = [...props.modelValue];
  next[i] = Number(Math.min(props.yRange[1], Math.max(props.yRange[0], (next[i] ?? 0) + delta)).toPrecision(4));
  emit("update:modelValue", next);
}
</script>

<template>
  <svg
    ref="svg"
    class="sketch"
    :viewBox="`0 0 ${W} ${H}`"
    role="img"
    aria-label="拖动圆点画出你预测的曲线"
    @pointermove="onMove"
    @pointerup="dragging = -1"
    @pointercancel="dragging = -1"
  >
    <line :x1="PAD.left" :x2="W - PAD.right" :y1="H - PAD.bottom" :y2="H - PAD.bottom" class="sketch__axis" />
    <line :x1="PAD.left" :x2="PAD.left" :y1="PAD.top" :y2="H - PAD.bottom" class="sketch__axis" />
    <g v-for="t in ticksY" :key="t">
      <line :x1="PAD.left" :x2="W - PAD.right" :y1="sy(t)" :y2="sy(t)" class="sketch__grid" />
      <text :x="PAD.left - 4" :y="sy(t) + 3" class="sketch__tick" text-anchor="end">{{ Number(t.toPrecision(3)) }}</text>
    </g>
    <text :x="W - PAD.right" :y="H - 6" class="sketch__tick" text-anchor="end">{{ xLabel }}</text>
    <text :x="PAD.left + 4" :y="PAD.top + 10" class="sketch__tick">{{ yLabel }}</text>
    <path v-if="reference" :d="path(reference)" class="sketch__ref" />
    <path v-if="actual" :d="path(actual)" class="sketch__actual" data-test="pbl-sketch-actual" />
    <path :d="guess" class="sketch__guess" />
    <g v-for="(x, i) in xs" :key="x">
      <line :x1="sx(x)" :x2="sx(x)" :y1="PAD.top" :y2="H - PAD.bottom" class="sketch__grid" />
      <text :x="sx(x)" :y="H - PAD.bottom + 14" class="sketch__tick" text-anchor="middle">{{ x }}</text>
      <circle
        :cx="sx(x)"
        :cy="sy(modelValue[i] ?? 0)"
        r="8"
        class="sketch__handle"
        :class="{ 'sketch__handle--locked': locked }"
        tabindex="0"
        role="slider"
        :aria-label="`时刻 ${x} 的预测值`"
        :aria-valuenow="modelValue[i]"
        :data-test="`pbl-sketch-handle-${i}`"
        @pointerdown="onDown(i, $event)"
        @keydown="onKey(i, $event)"
      />
    </g>
  </svg>
</template>

<style scoped>
.sketch {
  width: 100%;
  max-width: 560px;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  touch-action: none;
  box-shadow: var(--nm-inset-sm);
}
.sketch__axis {
  stroke: var(--c-border-strong);
}
.sketch__grid {
  stroke: var(--c-border);
  stroke-dasharray: 2 3;
}
.sketch__tick {
  fill: var(--c-text-muted);
  font-size: 10px;
}
.sketch__ref {
  fill: none;
  stroke: var(--c-text-muted);
  stroke-width: 1.5;
  stroke-dasharray: 5 4;
}
.sketch__actual {
  fill: none;
  stroke: var(--c-project);
  stroke-width: 2.5;
}
.sketch__guess {
  fill: none;
  stroke: var(--c-accent);
  stroke-width: 2;
}
.sketch__handle {
  fill: var(--c-accent);
  stroke: var(--c-bg-elev);
  stroke-width: 2;
  cursor: ns-resize;
}
.sketch__handle--locked {
  cursor: default;
  opacity: 0.8;
}
</style>
