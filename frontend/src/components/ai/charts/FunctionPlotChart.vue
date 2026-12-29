<script setup lang="ts">
import { computed, ref, useId, watch } from "vue";

import type { FunctionPlotSpec } from "@/api/charts";

interface PlotBox {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

interface Range {
  min: number;
  max: number;
}

interface Tick {
  value: number;
  label: string;
  pos: number;
}

interface MarkLayout {
  x: number;
  px: number;
  label: string;
  width: number;
  rectX: number;
  row: number;
}

const props = defineProps<{ spec: FunctionPlotSpec; mini?: boolean }>();

const WIDTH = 440;
const HEIGHT = 290;
const PAD_LEFT = 52;
const PAD_RIGHT = 16;
const PAD_BOTTOM = 44;
const MIN_PLOT_TOP = 20;
const MARK_FONT_SIZE = 10.5;
const MARK_FONT_SIZE_MINI = 12.5;
const TICK_FONT_SIZE = 10.5;
const TICK_FONT_SIZE_MINI = 12.5;
const MARK_ROW_HEIGHT = 16;
const MARK_RECT_HEIGHT = 15;

const rawId = useId().replace(/[^a-zA-Z0-9_-]/g, "");
const clipId = `fp-clip-${rawId}`;
const titleId = `fp-title-${rawId}`;
const descId = `fp-desc-${rawId}`;

const chosenIndex = ref<number | null>(null);
/** 0..1 position of the always-available x probe; independent of the parameter slider. */
const probeFraction = ref(0.5);
const draggingProbe = ref(false);
watch(
  () => props.spec,
  () => {
    chosenIndex.value = null;
    probeFraction.value = 0.5;
    draggingProbe.value = false;
  },
);

const frames = computed(() => (Array.isArray(props.spec.frames) ? props.spec.frames : []));
const parameter = computed(() => props.spec.parameter ?? null);

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), Math.max(min, max));
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

/** Keep every coordinate finite and every axis range non-empty, even for a malformed spec. */
function safeRange(minRaw: unknown, maxRaw: unknown): Range {
  const min = Number(minRaw);
  const max = Number(maxRaw);
  if (
    Number.isFinite(min) &&
    Number.isFinite(max) &&
    max > min &&
    Number.isFinite(max - min)
  ) {
    return { min, max };
  }
  if (Number.isFinite(min) && Math.abs(min) < 1e6) {
    return { min, max: min + 1 };
  }
  return { min: -1, max: 1 };
}

const xRange = computed<Range>(() => safeRange(props.spec.x_min, props.spec.x_max));
const yRange = computed<Range>(() => safeRange(props.spec.y_min, props.spec.y_max));

function trimZeros(text: string): string {
  return text.includes(".") ? text.replace(/\.?0+$/, "") : text;
}

function formatNumber(value: number, maxDecimals = 4): string {
  if (!Number.isFinite(value)) return "—";
  if (Math.abs(value) < 1e-12) return "0";
  const abs = Math.abs(value);
  if (abs >= 1e6 || abs < 1e-3) {
    return value
      .toExponential(2)
      .replace(/\.?0+e/, "e")
      .replace("e+", "e");
  }
  return trimZeros(value.toFixed(clamp(Math.round(maxDecimals), 0, 10)));
}

function decimalsFor(step: number): number {
  if (!Number.isFinite(step) || step <= 0) return 0;
  for (let decimals = 0; decimals <= 6; decimals += 1) {
    const scaled = step * 10 ** decimals;
    if (Math.abs(scaled - Math.round(scaled)) < 1e-7) return decimals;
  }
  return 7;
}

function formatTick(value: number, decimals: number): string {
  if (Math.abs(value) < 1e-12) return "0";
  if (decimals > 6) {
    return value
      .toPrecision(6)
      .replace(/\.?0+e/, "e")
      .replace("e+", "e");
  }
  return trimZeros(value.toFixed(clamp(decimals, 0, 6)));
}

function niceStep(span: number, target: number): number {
  if (!Number.isFinite(span) || span <= 0) return 1;
  const raw = span / Math.max(1, target);
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const residual = raw / magnitude;
  const factor =
    residual <= 1 ? 1 : residual <= 2 ? 2 : residual <= 2.5 ? 2.5 : residual <= 5 ? 5 : 10;
  return factor * magnitude;
}

function buildTicks(range: Range, target: number): { value: number; label: string }[] {
  const span = range.max - range.min;
  const step = niceStep(span, target);
  if (!Number.isFinite(step) || step <= 0) return [];
  const decimals = decimalsFor(step);
  const ticks: { value: number; label: string }[] = [];
  const first = Math.ceil(range.min / step - 1e-9) * step;
  for (let index = 0; index < 40; index += 1) {
    const raw = first + step * index;
    if (raw > range.max + step * 1e-8) break;
    const value = Number(raw.toPrecision(12));
    if (value < range.min - step * 1e-8) continue;
    ticks.push({ value, label: formatTick(value, decimals) });
  }
  if (!ticks.length) {
    ticks.push({ value: range.min, label: formatTick(range.min, decimals) });
    if (range.max > range.min) {
      ticks.push({ value: range.max, label: formatTick(range.max, decimals) });
    }
  }
  return ticks;
}

/* ---------------------------------------------------------------- frames */

const defaultIndex = computed(() => {
  const all = frames.value;
  if (!all.length) return 0;
  const target = parameter.value?.default;
  if (!isFiniteNumber(target)) return 0;
  let best = 0;
  let bestDelta = Number.POSITIVE_INFINITY;
  all.forEach((frame, index) => {
    const value = frame?.value;
    if (!isFiniteNumber(value)) return;
    const delta = Math.abs(value - target);
    if (delta < bestDelta - 1e-9) {
      best = index;
      bestDelta = delta;
    }
  });
  return best;
});

/** A thumbnail is fixed to the default frame; the full chart remembers the chosen one. */
const activeIndex = computed(() => {
  const fallback = defaultIndex.value;
  if (props.mini) return fallback;
  const picked = chosenIndex.value;
  if (picked !== null && picked >= 0 && picked < frames.value.length) return picked;
  return fallback;
});

const activeFrame = computed(() => frames.value[activeIndex.value] ?? null);
const rangeMax = computed(() => Math.max(0, frames.value.length - 1));

const paramSymbol = computed(() => {
  const symbol = parameter.value?.symbol;
  return typeof symbol === "string" && symbol.trim() ? symbol.trim() : "参数";
});

const frameValue = computed<number | null>(() => {
  const value = activeFrame.value?.value;
  return isFiniteNumber(value) ? value : null;
});

const parameterValueText = computed(() => {
  if (frameValue.value !== null) return formatNumber(frameValue.value, 4);
  const fallback = parameter.value?.default;
  if (parameter.value !== null && frames.value.length === 0 && isFiniteNumber(fallback)) {
    return formatNumber(fallback, 4);
  }
  return "—";
});

const hasFrameControls = computed(
  () => !props.mini && parameter.value !== null && frames.value.length > 1,
);
const showStaticParameter = computed(
  () => !props.mini && parameter.value !== null && !hasFrameControls.value,
);

function onRangeInput(event: Event): void {
  const target = event.target as HTMLInputElement | null;
  const next = Number(target?.value);
  if (!Number.isFinite(next)) return;
  chosenIndex.value = clamp(Math.round(next), 0, rangeMax.value);
}

function resetFrame(): void {
  chosenIndex.value = null;
}

function setProbeFraction(value: number): void {
  probeFraction.value = clamp(value, 0, 1);
}

function onProbeRange(event: Event): void {
  const target = event.target as HTMLInputElement | null;
  const next = Number(target?.value);
  if (!Number.isFinite(next)) return;
  setProbeFraction(next / 1000);
}

function updateProbeFromPointer(event: PointerEvent): void {
  const svg = event.currentTarget as SVGSVGElement | null;
  if (!svg || props.mini) return;
  const local = clientToViewBox(svg, event.clientX, event.clientY);
  if (!local) return;
  const box = plot.value;
  setProbeFraction((local.x - box.left) / (box.right - box.left));
}

/** Map a client pointer position through the SVG CTM so letterboxed desktop plots stay accurate. */
function clientToViewBox(
  svg: SVGSVGElement,
  clientX: number,
  clientY: number,
): { x: number; y: number } | null {
  const ctm = svg.getScreenCTM?.();
  if (ctm) {
    try {
      const point = svg.createSVGPoint();
      point.x = clientX;
      point.y = clientY;
      const local = point.matrixTransform(ctm.inverse());
      return { x: local.x, y: local.y };
    } catch {
      // Fall through to the aspect-ratio fallback below.
    }
  }
  const rect = svg.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return null;
  const scale = Math.min(rect.width / WIDTH, rect.height / HEIGHT);
  if (scale <= 0) return null;
  const offsetX = (rect.width - WIDTH * scale) / 2;
  const offsetY = (rect.height - HEIGHT * scale) / 2;
  return {
    x: (clientX - rect.left - offsetX) / scale,
    y: (clientY - rect.top - offsetY) / scale,
  };
}

function onProbePointerDown(event: PointerEvent): void {
  if (props.mini) return;
  draggingProbe.value = true;
  try {
    (event.currentTarget as Element | null)?.setPointerCapture?.(event.pointerId);
  } catch {
    // Pointer capture is an enhancement; plain pointermove still works.
  }
  updateProbeFromPointer(event);
}

function onProbePointerMove(event: PointerEvent): void {
  if (props.mini || !draggingProbe.value) return;
  if (event.buttons === 0) {
    draggingProbe.value = false;
    return;
  }
  updateProbeFromPointer(event);
}

function endProbeDrag(event: PointerEvent): void {
  if (!draggingProbe.value) return;
  draggingProbe.value = false;
  try {
    (event.currentTarget as Element | null)?.releasePointerCapture?.(event.pointerId);
  } catch {
    // Already released by the browser / a cancelled pointer.
  }
}

/* ------------------------------------------------------------- geometry */

function estimateTextWidth(text: string, fontSize: number): number {
  let em = 0;
  for (const ch of text) {
    const code = ch.codePointAt(0) ?? 0;
    if (code > 0x2e7f) em += 1;
    else if ("ilI.,:;'|!` ".includes(ch)) em += 0.34;
    else if ("mwMW@%&".includes(ch)) em += 0.82;
    else if (ch >= "A" && ch <= "Z") em += 0.68;
    else em += 0.58;
  }
  return em * fontSize;
}

/*
 * Y tick captions may be wider than the default gutter (tiny ranges show
 * labels such as "0.00002"). Grow the gutter just enough to keep them clear
 * of the rotated axis name.
 */
const yTickBase = computed(() => buildTicks(yRange.value, 5));
const padLeft = computed(() => {
  const fontSize = props.mini ? TICK_FONT_SIZE_MINI : TICK_FONT_SIZE;
  const widest = yTickBase.value.reduce(
    (max, tick) => Math.max(max, estimateTextWidth(tick.label, fontSize)),
    0,
  );
  return clamp(Math.ceil(24 + widest + 6), PAD_LEFT, 118);
});

/**
 * Fit mark captions above the plot. Up to 3 marks are expected; each caption is
 * measured against the captions already placed in a row, and falls back to a
 * new row when they would overlap.
 */
const markLayout = computed(() => {
  const xr = xRange.value;
  const left = padLeft.value;
  const right = WIDTH - PAD_RIGHT;
  const markFontSize = props.mini ? MARK_FONT_SIZE_MINI : MARK_FONT_SIZE;
  const raws = Array.isArray(props.spec.marks) ? props.spec.marks.slice(0, 6) : [];
  const rows: { left: number; right: number }[][] = [];
  const marks: MarkLayout[] = [];

  for (const mark of raws) {
    const x = Number(mark?.x);
    if (!Number.isFinite(x) || x < xr.min - 1e-9 || x > xr.max + 1e-9) continue;
    const label =
      typeof mark?.label === "string" && mark.label.trim()
        ? mark.label.trim()
        : `x = ${formatNumber(x, 2)}`;
    const width = Math.min(
      WIDTH - 8,
      Math.max(30, estimateTextWidth(label, markFontSize) + 16),
    );
    const fixedX = clamp(x, xr.min, xr.max);
    const px = left + ((fixedX - xr.min) / (xr.max - xr.min)) * (right - left);
    const rectX = clamp(px - width / 2, 4, WIDTH - 4 - width);
    const rectRight = rectX + width;
    let row = rows.findIndex((intervals) =>
      intervals.every((other) => rectRight + 4 <= other.left || rectX >= other.right + 4),
    );
    if (row === -1) {
      rows.push([]);
      row = rows.length - 1;
    }
    rows[row].push({ left: rectX, right: rectRight });
    marks.push({ x: fixedX, px, label, width, rectX, row });
  }

  const plotTop = rows.length
    ? Math.max(MIN_PLOT_TOP, 7 + rows.length * MARK_ROW_HEIGHT)
    : MIN_PLOT_TOP;
  return { marks, plotTop };
});

const plot = computed<PlotBox>(() => ({
  left: padLeft.value,
  right: WIDTH - PAD_RIGHT,
  top: markLayout.value.plotTop,
  bottom: HEIGHT - PAD_BOTTOM,
}));

function toX(value: number, box: PlotBox, range: Range): number {
  return box.left + ((value - range.min) / (range.max - range.min)) * (box.right - box.left);
}

function toY(value: number, box: PlotBox, range: Range): number {
  return box.bottom - ((value - range.min) / (range.max - range.min)) * (box.bottom - box.top);
}

const chart = computed(() => {
  const box = plot.value;
  const xr = xRange.value;
  const yr = yRange.value;
  const xTicks = buildTicks(xr, 6).map((tick) => {
    const pos = clamp(toX(tick.value, box, xr), box.left, box.right);
    const anchor: "start" | "middle" | "end" =
      pos <= box.left + 10 ? "start" : pos >= box.right - 10 ? "end" : "middle";
    return { ...tick, pos, anchor };
  });
  const yTicks: Tick[] = yTickBase.value.map((tick) => ({
    ...tick,
    pos: clamp(toY(tick.value, box, yr), box.top, box.bottom),
  }));
  return {
    xTicks,
    yTicks,
    axisX: clamp(toX(0, box, xr), box.left, box.right),
    axisY: clamp(toY(0, box, yr), box.top, box.bottom),
    width: box.right - box.left,
    height: box.bottom - box.top,
  };
});

function roundCoord(value: number): number {
  const rounded = Math.round(value * 100) / 100;
  return Object.is(rounded, -0) ? 0 : rounded;
}

/** Liang-Barsky: keep the curve inside the plot even when a sample is extreme. */
function clipToBox(
  x1: number,
  y1: number,
  x2: number,
  y2: number,
  box: PlotBox,
): [number, number, number, number] | null {
  let t0 = 0;
  let t1 = 1;
  const dx = x2 - x1;
  const dy = y2 - y1;
  const p = [-dx, dx, -dy, dy];
  const q = [x1 - box.left, box.right - x1, y1 - box.top, box.bottom - y1];
  for (let index = 0; index < 4; index += 1) {
    const pi = p[index];
    const qi = q[index];
    if (pi === 0) {
      if (qi < 0) return null;
      continue;
    }
    const ratio = qi / pi;
    if (pi < 0) {
      if (ratio > t1) return null;
      if (ratio > t0) t0 = ratio;
    } else {
      if (ratio < t0) return null;
      if (ratio < t1) t1 = ratio;
    }
  }
  return [x1 + t0 * dx, y1 + t0 * dy, x1 + t1 * dx, y1 + t1 * dy];
}

function buildCurvePath(
  segments: unknown,
  box: PlotBox,
  xr: Range,
  yr: Range,
): { d: string; pieces: number } {
  if (!Array.isArray(segments)) return { d: "", pieces: 0 };
  let d = "";
  let pieces = 0;
  let lastX: number | null = null;
  let lastY: number | null = null;

  for (const segment of segments) {
    lastX = null;
    lastY = null;
    if (!Array.isArray(segment)) continue;
    let prevX: number | null = null;
    let prevY: number | null = null;
    for (const point of segment) {
      let x: number | null = null;
      let y: number | null = null;
      if (Array.isArray(point) && point.length >= 2) {
        const rawX: unknown = point[0];
        const rawY: unknown = point[1];
        if (isFiniteNumber(rawX) && isFiniteNumber(rawY)) {
          const mappedX = toX(rawX, box, xr);
          const mappedY = toY(rawY, box, yr);
          if (Number.isFinite(mappedX) && Number.isFinite(mappedY)) {
            x = mappedX;
            y = mappedY;
          }
        }
      }
      if (x === null || y === null) {
        prevX = null;
        prevY = null;
        lastX = null;
        lastY = null;
        continue;
      }
      if (prevX !== null && prevY !== null) {
        const dx = x - prevX;
        const dy = y - prevY;
        if (Number.isFinite(dx) && Number.isFinite(dy)) {
          const clipped = clipToBox(prevX, prevY, x, y, box);
          if (clipped) {
            const ax = roundCoord(clipped[0]);
            const ay = roundCoord(clipped[1]);
            const bx = roundCoord(clipped[2]);
            const by = roundCoord(clipped[3]);
            const continues =
              lastX !== null &&
              lastY !== null &&
              Math.abs(lastX - ax) < 0.011 &&
              Math.abs(lastY - ay) < 0.011;
            d += continues ? `L${bx} ${by}` : `M${ax} ${ay}L${bx} ${by}`;
            lastX = bx;
            lastY = by;
            pieces += 1;
          } else {
            lastX = null;
            lastY = null;
          }
        } else {
          lastX = null;
          lastY = null;
        }
      }
      prevX = x;
      prevY = y;
    }
  }
  return { d, pieces };
}

const curve = computed(() =>
  buildCurvePath(activeFrame.value?.segments, plot.value, xRange.value, yRange.value),
);
const hasCurve = computed(() => curve.value.pieces > 0);

const probeCandidates = computed<{ x: number; y: number }[]>(() => {
  const segments = activeFrame.value?.segments;
  if (!Array.isArray(segments)) return [];
  const points: { x: number; y: number }[] = [];
  for (const segment of segments) {
    if (!Array.isArray(segment)) continue;
    for (const point of segment) {
      if (!Array.isArray(point) || point.length < 2) continue;
      const x = Number(point[0]);
      const y = Number(point[1]);
      if (
        !isFiniteNumber(x) ||
        !isFiniteNumber(y) ||
        x < xRange.value.min - 1e-9 ||
        x > xRange.value.max + 1e-9 ||
        y < yRange.value.min - 1e-9 ||
        y > yRange.value.max + 1e-9
      ) {
        continue;
      }
      points.push({ x, y });
    }
  }
  return points;
});

const probeTargetX = computed(
  () => xRange.value.min + (xRange.value.max - xRange.value.min) * probeFraction.value,
);

const probePoint = computed(() => {
  const candidates = probeCandidates.value;
  if (!candidates.length) return null;
  let best = candidates[0]!;
  let bestDelta = Math.abs(best.x - probeTargetX.value);
  for (const point of candidates.slice(1)) {
    const delta = Math.abs(point.x - probeTargetX.value);
    if (delta < bestDelta) {
      best = point;
      bestDelta = delta;
    }
  }
  return {
    x: best.x,
    y: best.y,
    px: toX(best.x, plot.value, xRange.value),
    py: toY(best.y, plot.value, yRange.value),
  };
});

const probePercent = computed(() => Math.round(probeFraction.value * 1000));
const probeXText = computed(() => formatNumber(probePoint.value?.x ?? probeTargetX.value, 4));
const probeYText = computed(() =>
  probePoint.value ? formatNumber(probePoint.value.y, 4) : "—",
);

/* ----------------------------------------------------------------- copy */

const formulaText = computed(() => {
  const formula = typeof props.spec.formula === "string" ? props.spec.formula.trim() : "";
  if (formula) return formula;
  const expression =
    typeof props.spec.expression === "string" ? props.spec.expression.trim() : "";
  return expression ? `y = ${expression}` : "";
});

const xLabel = computed(() => {
  const label = props.spec.x_label;
  return typeof label === "string" && label.trim() ? label.trim() : "x";
});

const yLabel = computed(() => {
  const label = props.spec.y_label;
  return typeof label === "string" && label.trim() ? label.trim() : "y";
});

const svgTitle = computed(() => {
  const title = props.spec.title;
  return `${typeof title === "string" && title.trim() ? title.trim() : "函数"}：函数图像`;
});

const svgDesc = computed(() => {
  const parts: string[] = [];
  const summary = typeof props.spec.summary === "string" ? props.spec.summary.trim() : "";
  if (summary) parts.push(summary);
  if (formulaText.value) parts.push(`函数 ${formulaText.value}`);
  parts.push(
    `横轴 ${xLabel.value} 范围 ${formatNumber(xRange.value.min, 4)} 到 ${formatNumber(
      xRange.value.max,
      4,
    )}`,
  );
  parts.push(
    `纵轴 ${yLabel.value} 范围 ${formatNumber(yRange.value.min, 4)} 到 ${formatNumber(
      yRange.value.max,
      4,
    )}`,
  );
  if (parameter.value !== null) {
    parts.push(`当前参数 ${paramSymbol.value} 等于 ${parameterValueText.value}`);
  }
  if (markLayout.value.marks.length) {
    parts.push(
      `标记：${markLayout.value.marks
        .map((mark) => `${mark.label}，x 等于 ${formatNumber(mark.x, 4)}`)
        .join("；")}`,
    );
  }
  if (!hasCurve.value) parts.push("当前范围内没有可绘制的曲线");
  return `${parts.join("。")}。`;
});
</script>

<template>
  <div class="fp" :class="{ 'fp--mini': mini }">
    <p v-if="!mini && formulaText" class="fp__formula">{{ formulaText }}</p>

    <div class="fp__stage">
      <svg
        class="fp__svg"
        :viewBox="`0 0 ${WIDTH} ${HEIGHT}`"
        role="img"
        :aria-labelledby="titleId"
        :aria-describedby="descId"
        preserveAspectRatio="xMidYMid meet"
        @pointerdown="onProbePointerDown"
        @pointermove="onProbePointerMove"
        @pointerup="endProbeDrag"
        @pointercancel="endProbeDrag"
      >
        <title :id="titleId">{{ svgTitle }}</title>
        <desc :id="descId">{{ svgDesc }}</desc>
        <defs>
          <clipPath :id="clipId">
            <rect
              :x="plot.left"
              :y="plot.top"
              :width="chart.width"
              :height="chart.height"
              rx="4"
            />
          </clipPath>
        </defs>

        <rect
          class="fp__plot"
          :x="plot.left"
          :y="plot.top"
          :width="chart.width"
          :height="chart.height"
          rx="4"
        />

        <g class="fp__grid" aria-hidden="true">
          <line
            v-for="tick in chart.xTicks"
            :key="`x-${tick.value}`"
            :x1="tick.pos"
            :x2="tick.pos"
            :y1="plot.top"
            :y2="plot.bottom"
          />
          <line
            v-for="tick in chart.yTicks"
            :key="`y-${tick.value}`"
            :x1="plot.left"
            :x2="plot.right"
            :y1="tick.pos"
            :y2="tick.pos"
          />
        </g>

        <g class="fp__axes" aria-hidden="true">
          <line :x1="plot.left" :y1="chart.axisY" :x2="plot.right" :y2="chart.axisY" />
          <line :x1="chart.axisX" :y1="plot.top" :x2="chart.axisX" :y2="plot.bottom" />
        </g>

        <g class="fp__ticks" aria-hidden="true">
          <text
            v-for="tick in chart.xTicks"
            :key="`xt-${tick.value}`"
            :x="tick.pos"
            :y="plot.bottom + 15"
            :text-anchor="tick.anchor"
          >
            {{ tick.label }}
          </text>
          <text
            v-for="tick in chart.yTicks"
            :key="`yt-${tick.value}`"
            :x="plot.left - 7"
            :y="tick.pos + 3.5"
            text-anchor="end"
          >
            {{ tick.label }}
          </text>
          <text
            class="fp__axis-name"
            :x="(plot.left + plot.right) / 2"
            :y="HEIGHT - 7"
            text-anchor="middle"
          >
            {{ xLabel }}
          </text>
          <text
            class="fp__axis-name"
            :transform="`rotate(-90 11 ${(plot.top + plot.bottom) / 2})`"
            x="11"
            :y="(plot.top + plot.bottom) / 2"
            text-anchor="middle"
          >
            {{ yLabel }}
          </text>
        </g>

        <g :clip-path="`url(#${clipId})`" aria-hidden="true">
          <path
            v-if="curve.d"
            class="fp__curve"
            :d="curve.d"
            :clip-path="`url(#${clipId})`"
          />
        </g>

        <g v-if="!mini && probePoint" class="fp__probe-layer" aria-hidden="true">
          <line
            class="fp__probe-guide"
            :x1="probePoint.px"
            :x2="probePoint.px"
            :y1="plot.top"
            :y2="plot.bottom"
          />
          <line
            class="fp__probe-guide"
            :x1="plot.left"
            :x2="probePoint.px"
            :y1="probePoint.py"
            :y2="probePoint.py"
          />
          <circle
            class="fp__probe-dot"
            data-test="fp-probe-dot"
            :cx="probePoint.px"
            :cy="probePoint.py"
            r="4.2"
          />
        </g>

        <g class="fp__marks" aria-hidden="true">
          <template v-for="(mark, index) in markLayout.marks" :key="`mark-${index}-${mark.x}`">
            <line
              class="fp__mark-guide"
              :x1="mark.px"
              :x2="mark.px"
              :y1="plot.top"
              :y2="plot.bottom"
            />
            <line
              class="fp__mark-leader"
              :x1="mark.rectX + mark.width / 2"
              :y1="3 + mark.row * MARK_ROW_HEIGHT + MARK_RECT_HEIGHT"
              :x2="mark.px"
              :y2="plot.top"
            />
            <rect
              class="fp__mark-tag"
              :x="mark.rectX"
              :y="3 + mark.row * MARK_ROW_HEIGHT"
              :width="mark.width"
              :height="MARK_RECT_HEIGHT"
              rx="5"
            />
            <text
              class="fp__mark-label"
              :x="mark.rectX + mark.width / 2"
              :y="3 + mark.row * MARK_ROW_HEIGHT + 11"
              text-anchor="middle"
            >
              {{ mark.label }}
            </text>
            <circle class="fp__mark-dot" :cx="mark.px" :cy="plot.top" r="2.3" />
          </template>
        </g>
      </svg>
    </div>

    <p v-if="!mini && !hasCurve" class="fp__empty" role="status">
      当前范围内没有可绘制的曲线。
    </p>

    <div
      v-if="hasFrameControls"
      class="fp__controls"
      role="group"
      :aria-label="`参数 ${paramSymbol} 的取值控制`"
    >
      <span class="fp__value" aria-live="polite">
        <span class="fp__symbol">{{ paramSymbol }}</span>
        <span class="fp__eq" aria-hidden="true">=</span>
        <strong class="fp__num">{{ parameterValueText }}</strong>
        <span v-if="activeIndex === defaultIndex" class="fp__badge">默认</span>
      </span>
      <input
        class="fp__range"
        type="range"
        min="0"
        :max="rangeMax"
        step="1"
        :value="activeIndex"
        :aria-label="`切换参数 ${paramSymbol} 的取值`"
        :aria-valuetext="`${paramSymbol} = ${parameterValueText}`"
        @input="onRangeInput"
      />
      <button
        type="button"
        class="fp__reset"
        :disabled="activeIndex === defaultIndex"
        @click="resetFrame"
      >
        恢复默认
      </button>
    </div>

    <p v-else-if="showStaticParameter" class="fp__value fp__value--static">
      <span class="fp__symbol">{{ paramSymbol }}</span>
      <span class="fp__eq" aria-hidden="true">=</span>
      <strong class="fp__num">{{ parameterValueText }}</strong>
    </p>

    <div
      v-if="!mini"
      class="fp__probe"
      role="group"
      aria-label="函数值探针"
    >
      <span class="fp__probe-title">x 探针</span>
      <input
        class="fp__probe-range"
        data-test="fp-probe"
        type="range"
        min="0"
        max="1000"
        step="1"
        :value="probePercent"
        aria-label="拖动探针读取函数值"
        :aria-valuetext="`x = ${probeXText}，y = ${probeYText}`"
        @input="onProbeRange"
      />
      <output
        class="fp__probe-readout"
        data-test="fp-probe-readout"
        aria-live="polite"
        aria-atomic="true"
      >
        x = {{ probeXText }} · y = {{ probeYText }}
      </output>
    </div>
  </div>
</template>

<style scoped>
.fp {
  container-type: inline-size;
  width: 100%;
  min-width: 0;
}

.fp__formula {
  width: fit-content;
  max-width: 100%;
  margin: 0 0 var(--sp-2);
  padding: 3px 9px;
  border-radius: 8px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-family:
    ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace;
  font-size: var(--fs-sm);
  font-weight: 600;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.fp__stage {
  overflow: hidden;
  border-radius: 14px;
  background:
    radial-gradient(
      circle at 16% 14%,
      color-mix(in srgb, var(--c-accent) 10%, transparent),
      transparent 44%
    ),
    var(--c-bg-sunken);
}

.fp__svg {
  display: block;
  width: 100%;
  height: auto;
  max-height: 340px;
  overflow: hidden;
  cursor: crosshair;
  touch-action: pan-y;
}

.fp__plot {
  fill: var(--c-bg-elev);
  stroke: var(--c-border);
  stroke-width: 1;
}

.fp__grid line {
  stroke: var(--c-border);
  stroke-width: 1;
  stroke-dasharray: 2 4;
  opacity: 0.85;
}

.fp__axes line {
  stroke: var(--c-text-faint);
  stroke-width: 1.2;
}

.fp__ticks text {
  fill: var(--c-text-faint);
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.01em;
}

.fp__ticks .fp__axis-name {
  fill: var(--c-text-muted);
  font-size: 11.5px;
  font-weight: 650;
  letter-spacing: 0.02em;
}

.fp__curve {
  fill: none;
  stroke: var(--c-accent);
  stroke-width: 2.7;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.fp__probe-guide {
  stroke: var(--c-accent);
  stroke-width: 1;
  stroke-dasharray: 4 3;
  opacity: 0.62;
  pointer-events: none;
}

.fp__probe-dot {
  fill: var(--c-bg-elev);
  stroke: var(--c-accent);
  stroke-width: 2.4;
  pointer-events: none;
}

.fp__mark-guide {
  stroke: var(--c-accent);
  stroke-width: 1.1;
  stroke-dasharray: 3.5 3.5;
  opacity: 0.62;
}

.fp__mark-dot {
  fill: var(--c-accent);
  stroke: var(--c-bg-elev);
  stroke-width: 1.2;
}

.fp__mark-leader {
  stroke: var(--c-accent);
  stroke-width: 0.9;
  opacity: 0.55;
}

.fp__mark-tag {
  fill: var(--c-bg-elev);
  stroke: color-mix(in srgb, var(--c-accent) 38%, var(--c-border));
  stroke-width: 1;
}

.fp__mark-label {
  fill: var(--c-accent);
  font-size: 10.5px;
  font-weight: 650;
  letter-spacing: 0.01em;
}

.fp__empty {
  margin: var(--sp-2) 0 0;
  padding: 8px 11px;
  border-radius: 10px;
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.6;
  box-shadow: var(--nm-inset-sm);
}

.fp__controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
  margin-top: var(--sp-3);
}

.fp__value {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-height: 30px;
  padding: 2px 10px;
  border: 1px solid color-mix(in srgb, var(--c-accent) 26%, transparent);
  border-radius: 999px;
  background: var(--c-accent-soft);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.4;
  white-space: nowrap;
}

.fp__value--static {
  width: fit-content;
  max-width: 100%;
  margin: var(--sp-3) 0 0;
  white-space: normal;
}

.fp__probe {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px var(--sp-3);
  margin-top: 10px;
  padding: 8px 11px;
  border: 1px solid transparent;
  border-radius: 12px;
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}

.fp__probe-title {
  flex: none;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  font-weight: 650;
  white-space: nowrap;
}

.fp__probe-range {
  flex: 1 1 130px;
  min-width: 84px;
  height: 24px;
  margin: 0;
  accent-color: var(--c-accent);
  cursor: pointer;
}

.fp__probe-range:focus-visible {
  border-radius: 4px;
  outline: 2px solid var(--c-accent);
  outline-offset: 3px;
}

.fp__probe-readout {
  flex: none;
  min-width: 132px;
  color: var(--c-accent);
  font-size: var(--fs-xs);
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.fp__symbol {
  font-weight: 650;
  font-style: italic;
}

.fp__eq {
  color: var(--c-text-faint);
}

.fp__num {
  color: var(--c-accent);
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.fp__badge {
  margin-left: 2px;
  padding: 0 5px;
  border: 1px solid color-mix(in srgb, var(--c-accent) 30%, transparent);
  border-radius: 999px;
  color: var(--c-accent);
  font-size: 10.5px;
  font-weight: 600;
  line-height: 1.55;
}

.fp__range {
  flex: 1 1 130px;
  width: auto;
  min-width: 84px;
  height: 24px;
  margin: 0;
  accent-color: var(--c-accent);
  cursor: pointer;
}

.fp__range:focus-visible {
  border-radius: 4px;
  outline: 2px solid var(--c-accent);
  outline-offset: 3px;
}

.fp__reset {
  flex: 0 0 auto;
  min-height: 32px;
  padding: 4px 11px;
  border: 1px solid var(--nm-edge);
  border-radius: 9px;
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-xs);
  font-weight: 600;
  line-height: 1.5;
  cursor: pointer;
  transition:
    color var(--t-fast),
    background-color var(--t-fast),
    border-color var(--t-fast);
  box-shadow: var(--nm-raised);
}

.fp__reset:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--c-accent) 35%, var(--c-border));
  background: var(--c-bg-hover);
  color: var(--c-accent);
}

.fp__reset:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

.fp__reset:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

@container (max-width: 330px) {
  .fp__range {
    order: 3;
    flex-basis: 100%;
  }
}

@container (min-width: 700px) {
  .fp__svg {
    max-height: 480px;
  }

  .fp__formula,
  .fp__empty,
  .fp__controls {
    max-width: 728px;
    margin-right: auto;
    margin-left: auto;
  }
}

/* Thumbnail: fixed to the default frame, fills the card without controls. */
.fp--mini {
  height: 100%;
}

.fp--mini .fp__stage {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  border-radius: 0;
  background: transparent;
}

.fp--mini .fp__svg {
  height: 100%;
  max-height: 100%;
  cursor: default;
  touch-action: auto;
}

.fp--mini .fp__curve {
  stroke-width: 3.2;
}

.fp--mini .fp__ticks text {
  font-size: 12.5px;
}

.fp--mini .fp__ticks .fp__axis-name {
  font-size: 13px;
}

.fp--mini .fp__mark-label {
  font-size: 12.5px;
}

@media (prefers-reduced-motion: reduce) {
  .fp__reset {
    transition: none;
  }
}
</style>
