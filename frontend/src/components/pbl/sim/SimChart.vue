<script setup lang="ts">
/**
 * 互动实验里的小折线图：几条曲线 + 水平参考线 + 播放游标。纯 SVG，没有依赖。
 */
import { computed } from "vue";

export type Tone = "accent" | "project" | "muted" | "danger" | "summary" | "success";

export interface ChartSeries {
  x: number[];
  y: number[];
  tone: Tone;
  label?: string;
  dashed?: boolean;
  /** 只画点不连线（如带噪声的观测）。 */
  dots?: boolean;
}

export interface ChartLine {
  y: number;
  label: string;
  tone: Tone;
}

export interface ChartMark {
  x: number;
  y: number;
  tone: Tone;
  label?: string;
}

const props = withDefaults(
  defineProps<{
    series: ChartSeries[];
    lines?: ChartLine[];
    marks?: ChartMark[];
    /** 播放游标所在的 x。 */
    cursor?: number | null;
    xLabel?: string;
    yLabel?: string;
    yRange?: [number, number];
    xRange?: [number, number];
    height?: number;
    title?: string;
  }>(),
  {
    lines: () => [],
    marks: () => [],
    cursor: null,
    xLabel: "",
    yLabel: "",
    yRange: undefined,
    xRange: undefined,
    height: 170,
    title: "",
  },
);

const W = 440;
const PAD = { left: 46, right: 12, top: 12, bottom: 30 };

function span(values: number[], fallback: [number, number]): [number, number] {
  const finite = values.filter((v) => Number.isFinite(v));
  if (!finite.length) return fallback;
  let lo = Math.min(...finite);
  let hi = Math.max(...finite);
  if (hi - lo < 1e-9) {
    lo -= 1;
    hi += 1;
  }
  const pad = (hi - lo) * 0.08;
  return [lo - pad, hi + pad];
}

const xr = computed<[number, number]>(
  () => props.xRange ?? span(props.series.flatMap((s) => s.x), [0, 1]),
);
const yr = computed<[number, number]>(
  () =>
    props.yRange ??
    span([...props.series.flatMap((s) => s.y), ...props.lines.map((l) => l.y), ...props.marks.map((m) => m.y)], [0, 1]),
);

function px(v: number): number {
  const [a, b] = xr.value;
  return PAD.left + ((v - a) / (b - a)) * (W - PAD.left - PAD.right);
}
function py(v: number): number {
  const [a, b] = yr.value;
  const h = props.height;
  const clamped = Math.min(Math.max(v, a - (b - a)), b + (b - a));
  return h - PAD.bottom - ((clamped - a) / (b - a)) * (h - PAD.top - PAD.bottom);
}

function path(s: ChartSeries): string {
  return s.x.map((x, i) => `${i ? "L" : "M"}${px(x).toFixed(1)},${py(s.y[i]).toFixed(1)}`).join("");
}

function ticks([a, b]: [number, number]): number[] {
  const raw = (b - a) / 4;
  const unit = 10 ** Math.floor(Math.log10(raw));
  const gap = [1, 2, 5, 10].map((m) => m * unit).find((s) => s >= raw) ?? raw;
  const out: number[] = [];
  for (let v = Math.ceil(a / gap) * gap; v <= b + gap * 1e-6; v += gap) out.push(Number(v.toPrecision(8)));
  return out;
}

function fmt(v: number): string {
  const abs = Math.abs(v);
  if (abs >= 100) return v.toFixed(0);
  if (abs >= 10) return v.toFixed(1).replace(/\.0$/, "");
  return String(Number(v.toFixed(2)));
}
</script>

<template>
  <figure class="sim-chart">
    <figcaption v-if="title" class="sim-chart__title">{{ title }}</figcaption>
    <svg :viewBox="`0 0 ${W} ${height}`" role="img" :aria-label="title || yLabel">
      <g class="sim-chart__grid">
        <line
          v-for="t in ticks(yr)"
          :key="`y${t}`"
          :x1="PAD.left"
          :x2="W - PAD.right"
          :y1="py(t)"
          :y2="py(t)"
        />
        <text v-for="t in ticks(yr)" :key="`yl${t}`" :x="PAD.left - 6" :y="py(t) + 4" text-anchor="end">
          {{ fmt(t) }}
        </text>
        <text v-for="t in ticks(xr)" :key="`xl${t}`" :x="px(t)" :y="height - PAD.bottom + 16" text-anchor="middle">
          {{ fmt(t) }}
        </text>
      </g>
      <text v-if="xLabel" class="sim-chart__axis" :x="W - PAD.right" :y="height - 2" text-anchor="end">
        {{ xLabel }}
      </text>
      <text v-if="yLabel" class="sim-chart__axis" :x="4" :y="10">{{ yLabel }}</text>
      <g v-for="(l, i) in lines" :key="`l${i}`" :class="`tone-${l.tone}`">
        <line class="sim-chart__ref" :x1="PAD.left" :x2="W - PAD.right" :y1="py(l.y)" :y2="py(l.y)" />
        <text class="sim-chart__reflabel" :x="W - PAD.right - 2" :y="py(l.y) - 4" text-anchor="end">
          {{ l.label }}
        </text>
      </g>
      <g v-for="(s, i) in series" :key="`s${i}`" :class="`tone-${s.tone}`">
        <template v-if="s.dots">
          <circle v-for="(x, j) in s.x" :key="j" class="sim-chart__dot" :cx="px(x)" :cy="py(s.y[j])" r="1.6" />
        </template>
        <path v-else class="sim-chart__line" :class="{ 'sim-chart__line--dashed': s.dashed }" :d="path(s)" />
      </g>
      <g v-for="(m, i) in marks" :key="`m${i}`" :class="`tone-${m.tone}`">
        <circle class="sim-chart__mark" :cx="px(m.x)" :cy="py(m.y)" r="4.5" />
        <text v-if="m.label" class="sim-chart__marklabel" :x="px(m.x)" :y="py(m.y) - 8" text-anchor="middle">
          {{ m.label }}
        </text>
      </g>
      <line
        v-if="cursor !== null"
        class="sim-chart__cursor"
        :x1="px(cursor)"
        :x2="px(cursor)"
        :y1="PAD.top"
        :y2="height - PAD.bottom"
      />
    </svg>
    <ul v-if="series.some((s) => s.label)" class="sim-chart__legend">
      <li v-for="(s, i) in series.filter((s) => s.label)" :key="i" :class="`tone-${s.tone}`">
        <span class="sim-chart__swatch" :class="{ 'sim-chart__swatch--dashed': s.dashed }" />{{ s.label }}
      </li>
    </ul>
  </figure>
</template>

<style scoped>
.sim-chart {
  margin: 0;
}
.sim-chart svg {
  display: block;
  width: 100%;
  height: auto;
}
.sim-chart__title {
  margin-bottom: 2px;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
}
.sim-chart__grid line {
  stroke: var(--c-border);
  stroke-width: 1;
}
.sim-chart__grid text,
.sim-chart__axis {
  fill: var(--c-text-faint);
  font-size: 12px;
}
.sim-chart__line {
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linejoin: round;
}
.sim-chart__line--dashed {
  stroke-dasharray: 5 4;
  stroke-width: 1.5;
}
.sim-chart__dot {
  fill: currentColor;
  opacity: 0.45;
}
.sim-chart__ref {
  stroke: currentColor;
  stroke-dasharray: 6 4;
  stroke-width: 1.2;
}
.sim-chart__reflabel,
.sim-chart__marklabel {
  fill: currentColor;
  font-size: 12px;
}
.sim-chart__mark {
  fill: currentColor;
  stroke: var(--c-bg-elev);
  stroke-width: 1.5;
}
.sim-chart__cursor {
  stroke: var(--c-text-muted);
  stroke-width: 1;
  stroke-dasharray: 2 3;
}
.sim-chart__legend {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 14px;
  margin: 2px 0 0;
  padding: 0;
  list-style: none;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
}
.sim-chart__legend li {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.sim-chart__swatch {
  display: inline-block;
  width: 16px;
  border-top: 2.5px solid currentColor;
}
.sim-chart__swatch--dashed {
  border-top-style: dashed;
}
.tone-accent {
  color: var(--c-accent);
}
.tone-project {
  color: var(--c-project);
}
.tone-muted {
  color: var(--c-text-faint);
}
.tone-danger {
  color: var(--c-danger);
}
.tone-summary {
  color: var(--co-summary-edge);
}
.tone-success {
  color: var(--c-success);
}
.sim-chart__legend li.tone-accent,
.sim-chart__legend li.tone-project,
.sim-chart__legend li.tone-muted,
.sim-chart__legend li.tone-danger,
.sim-chart__legend li.tone-summary,
.sim-chart__legend li.tone-success {
  color: var(--c-text-muted);
}
.sim-chart__legend li .sim-chart__swatch {
  color: inherit;
}
.sim-chart__legend li.tone-accent .sim-chart__swatch {
  border-color: var(--c-accent);
}
.sim-chart__legend li.tone-project .sim-chart__swatch {
  border-color: var(--c-project);
}
.sim-chart__legend li.tone-muted .sim-chart__swatch {
  border-color: var(--c-text-faint);
}
.sim-chart__legend li.tone-danger .sim-chart__swatch {
  border-color: var(--c-danger);
}
.sim-chart__legend li.tone-summary .sim-chart__swatch {
  border-color: var(--co-summary-edge);
}
.sim-chart__legend li.tone-success .sim-chart__swatch {
  border-color: var(--c-success);
}
</style>
