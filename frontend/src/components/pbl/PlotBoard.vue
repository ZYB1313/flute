<script setup lang="ts">
/**
 * 可拖动的图表题：把点拖到该在的位置。
 *
 * 点可以用鼠标或手指拖，也可以聚焦后用方向键一格一格挪；下方的坐标框同时可读可写，
 * 精确输入和看不见图的人都能用。值始终吸附到坐标轴的步长上。
 */
import { computed, ref } from "vue";

import type { PlotAxis, PlotHandle, StepFace } from "@/api/pbl";

type Points = Record<string, [number, number]>;

const props = defineProps<{
  step: StepFace;
  modelValue: Points;
  wrong?: string[];
  disabled?: boolean;
}>();
const emit = defineEmits<{ "update:modelValue": [value: Points] }>();

const W = 640;
const H = 380;
const PAD = { left: 58, right: 18, top: 18, bottom: 48 };
const FALLBACK: PlotAxis = { min: 0, max: 1, step: 0.1, label: "" };

const svg = ref<SVGSVGElement | null>(null);
const dragging = ref<string | null>(null);

const x = computed(() => props.step.x ?? FALLBACK);
const y = computed(() => props.step.y ?? FALLBACK);
const handles = computed(() => props.step.handles ?? []);

function px(v: number): number {
  return PAD.left + ((v - x.value.min) / (x.value.max - x.value.min)) * (W - PAD.left - PAD.right);
}
function py(v: number): number {
  return H - PAD.bottom - ((v - y.value.min) / (y.value.max - y.value.min)) * (H - PAD.top - PAD.bottom);
}
function polyline(points: [number, number][]): string {
  return points.map(([a, b]) => `${px(a)},${py(b)}`).join(" ");
}

function ticks(axis: PlotAxis): number[] {
  const raw = (axis.max - axis.min) / 6;
  const unit = 10 ** Math.floor(Math.log10(raw));
  const gap = [1, 2, 5, 10].map((m) => m * unit).find((s) => s >= raw) ?? raw;
  const out: number[] = [];
  for (let v = Math.ceil(axis.min / gap) * gap; v <= axis.max + gap * 1e-6; v += gap) {
    out.push(Number(v.toPrecision(10)));
  }
  return out;
}
const xTicks = computed(() => ticks(x.value));
const yTicks = computed(() => ticks(y.value));

function at(h: PlotHandle): [number, number] {
  return props.modelValue[h.id] ?? h.start;
}
const path = computed(() => polyline(handles.value.map(at).sort((a, b) => a[0] - b[0])));

function snap(v: number, axis: PlotAxis): number {
  const snapped = axis.min + Math.round((v - axis.min) / axis.step) * axis.step;
  return Number(Math.min(axis.max, Math.max(axis.min, snapped)).toPrecision(10));
}

function set(h: PlotHandle, nx: number, ny: number): void {
  if (props.disabled || Number.isNaN(nx) || Number.isNaN(ny)) return;
  const [cx, cy] = at(h);
  const next: Points = {};
  for (const one of handles.value) next[one.id] = at(one);
  next[h.id] = [h.lock === "x" ? cx : snap(nx, x.value), h.lock === "y" ? cy : snap(ny, y.value)];
  emit("update:modelValue", next);
}

function onDown(event: PointerEvent, h: PlotHandle): void {
  if (props.disabled) return;
  dragging.value = h.id;
  (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
}

function onMove(event: PointerEvent): void {
  const h = handles.value.find((one) => one.id === dragging.value);
  const box = svg.value?.getBoundingClientRect();
  if (!h || !box?.width) return;
  const sx = ((event.clientX - box.left) / box.width) * W;
  const sy = ((event.clientY - box.top) / box.height) * H;
  set(
    h,
    x.value.min + ((sx - PAD.left) / (W - PAD.left - PAD.right)) * (x.value.max - x.value.min),
    y.value.min +
      ((H - PAD.bottom - sy) / (H - PAD.top - PAD.bottom)) * (y.value.max - y.value.min),
  );
}

function onKey(event: KeyboardEvent, h: PlotHandle): void {
  const many = event.shiftKey ? 10 : 1;
  const delta: Record<string, [number, number]> = {
    ArrowLeft: [-x.value.step * many, 0],
    ArrowRight: [x.value.step * many, 0],
    ArrowUp: [0, y.value.step * many],
    ArrowDown: [0, -y.value.step * many],
  };
  const d = delta[event.key];
  if (!d) return;
  event.preventDefault();
  const [cx, cy] = at(h);
  set(h, cx + d[0], cy + d[1]);
}

function typed(event: Event): number {
  return Number((event.target as HTMLInputElement).value);
}
</script>

<template>
  <div class="plot">
    <svg
      ref="svg"
      class="plot__svg"
      :viewBox="`0 0 ${W} ${H}`"
      role="group"
      :aria-label="`${step.title}：横轴 ${x.label}，纵轴 ${y.label}`"
      @pointermove="onMove"
      @pointerup="dragging = null"
      @pointercancel="dragging = null"
    >
      <g class="plot__grid" aria-hidden="true">
        <g v-for="t in xTicks" :key="`x${t}`">
          <line :x1="px(t)" :x2="px(t)" :y1="PAD.top" :y2="H - PAD.bottom" />
          <text :x="px(t)" :y="H - PAD.bottom + 18" text-anchor="middle">{{ t }}</text>
        </g>
        <g v-for="t in yTicks" :key="`y${t}`">
          <line :x1="PAD.left" :x2="W - PAD.right" :y1="py(t)" :y2="py(t)" />
          <text :x="PAD.left - 8" :y="py(t) + 4" text-anchor="end">{{ t }}</text>
        </g>
        <text :x="(PAD.left + W - PAD.right) / 2" :y="H - 6" text-anchor="middle">{{ x.label }}</text>
        <text
          :transform="`translate(13 ${(PAD.top + H - PAD.bottom) / 2}) rotate(-90)`"
          text-anchor="middle"
        >
          {{ y.label }}
        </text>
      </g>
      <g v-for="(s, i) in step.series ?? []" :key="s.label" :class="`plot__series plot__series--${i % 3}`">
        <polyline v-if="s.style === 'line'" :points="polyline(s.points)" />
        <template v-else>
          <circle v-for="(p, j) in s.points" :key="j" :cx="px(p[0])" :cy="py(p[1])" r="4" />
        </template>
      </g>
      <polyline v-if="step.connect && handles.length > 1" class="plot__path" :points="path" />
      <g
        v-for="h in handles"
        :key="h.id"
        class="plot__handle"
        :class="{
          'plot__handle--wrong': wrong?.includes(h.id),
          'plot__handle--on': dragging === h.id,
        }"
        :transform="`translate(${px(at(h)[0])} ${py(at(h)[1])})`"
        :tabindex="disabled ? -1 : 0"
        role="button"
        :aria-label="`${h.label}，${x.label} ${at(h)[0]}，${y.label} ${at(h)[1]}，按方向键移动`"
        :data-test="`pbl-handle-${h.id}`"
        @pointerdown="onDown($event, h)"
        @keydown="onKey($event, h)"
      >
        <circle r="22" class="plot__hit" />
        <circle r="9" class="plot__dot" />
        <text y="-16" text-anchor="middle">{{ h.label }}</text>
      </g>
    </svg>
    <ul v-if="step.series?.length" class="plot__legend">
      <li v-for="(s, i) in step.series" :key="s.label" :class="`plot__key--${i % 3}`">{{ s.label }}</li>
    </ul>
    <div class="plot__values">
      <fieldset v-for="h in handles" :key="h.id" :disabled="disabled">
        <legend>{{ h.label }}</legend>
        <label v-if="h.lock !== 'x'">
          {{ x.label }}
          <input
            type="number"
            :min="x.min"
            :max="x.max"
            :step="x.step"
            :value="at(h)[0]"
            :data-test="`pbl-plot-x-${h.id}`"
            @change="set(h, typed($event), at(h)[1])"
          />
        </label>
        <label v-if="h.lock !== 'y'">
          {{ y.label }}
          <input
            type="number"
            :min="y.min"
            :max="y.max"
            :step="y.step"
            :value="at(h)[1]"
            :data-test="`pbl-plot-y-${h.id}`"
            @change="set(h, at(h)[0], typed($event))"
          />
        </label>
      </fieldset>
    </div>
  </div>
</template>

<style scoped>
.plot__svg {
  display: block;
  width: 100%;
  height: auto;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  user-select: none;
  box-shadow: var(--nm-raised);
}
.plot__grid line {
  stroke: var(--c-border);
}
.plot__grid text {
  fill: var(--c-text-muted);
  font-size: 13px;
}
.plot__series polyline {
  fill: none;
  stroke-width: 2.5;
}
.plot__series--0 polyline {
  stroke: var(--c-accent);
}
.plot__series--0 circle {
  fill: var(--c-accent);
}
.plot__series--1 polyline {
  stroke: var(--co-summary-edge);
  stroke-dasharray: 7 4;
}
.plot__series--1 circle {
  fill: var(--co-summary-edge);
}
.plot__series--2 polyline {
  stroke: var(--c-text-faint);
  stroke-dasharray: 2 4;
}
.plot__series--2 circle {
  fill: var(--c-text-faint);
}
.plot__path {
  fill: none;
  stroke: var(--c-project);
  stroke-width: 2.5;
}
.plot__handle {
  cursor: grab;
  outline: none;
  /* 只有按在点上才拦滚动，图的其余部分照常带着页面滚。 */
  touch-action: none;
}
.plot__handle text {
  fill: var(--c-text);
  font-size: 13px;
  font-weight: 600;
}
.plot__hit {
  fill: transparent;
}
.plot__dot {
  fill: var(--c-project);
  stroke: var(--c-bg-elev);
  stroke-width: 3;
}
.plot__handle:focus-visible .plot__hit,
.plot__handle--on .plot__hit {
  fill: var(--c-project);
  fill-opacity: 0.18;
}
.plot__handle--wrong .plot__dot {
  fill: var(--co-notice-edge);
}
.plot__legend {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-4);
  margin: var(--sp-2) 0 0;
  padding: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  list-style: none;
}
.plot__legend li::before {
  content: "";
  display: inline-block;
  width: 18px;
  margin-right: var(--sp-2);
  border-top: 3px solid var(--c-accent);
  vertical-align: middle;
}
.plot__legend .plot__key--1::before {
  border-top: 3px dashed var(--co-summary-edge);
}
.plot__legend .plot__key--2::before {
  border-top: 3px dotted var(--c-text-faint);
}
.plot__values {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-3);
  margin-top: var(--sp-3);
}
.plot__values fieldset {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2) var(--sp-3);
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
}
.plot__values legend {
  padding: 0 var(--sp-1);
  font-size: var(--fs-sm);
  font-weight: 600;
}
.plot__values label {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.plot__values input {
  width: 96px;
  min-height: 44px;
  padding: 0 var(--sp-2);
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-sm);
  background: var(--c-bg);
  color: var(--c-text);
  font: inherit;
  font-size: 16px;
}
</style>
