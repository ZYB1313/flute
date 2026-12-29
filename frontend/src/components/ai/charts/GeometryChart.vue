<script setup lang="ts">
import { computed, ref, useId, watch } from "vue";

import type { GeometryElement, GeometrySpec } from "@/api/charts";

interface Pt {
  x: number;
  y: number;
}

type ElementType = GeometryElement["type"];
type LabelAnchor = "start" | "middle" | "end";

interface LabelModel {
  elementId: string;
  kind: ElementType;
  text: string;
  x: number;
  y: number;
  anchor: LabelAnchor;
}

type ShapeModel =
  | {
      kind: "point";
      element: GeometryElement;
      x: number;
      y: number;
      label: LabelModel | null;
    }
  | {
      kind: "segment";
      element: GeometryElement;
      x1: number;
      y1: number;
      x2: number;
      y2: number;
      dashed: boolean;
      label: LabelModel | null;
    }
  | {
      kind: "circle";
      element: GeometryElement;
      cx: number;
      cy: number;
      r: number;
      label: LabelModel | null;
    }
  | {
      kind: "polygon";
      element: GeometryElement;
      points: string;
      label: LabelModel | null;
    }
  | {
      kind: "angle";
      element: GeometryElement;
      arcPath: string;
      wedgePath: string;
      label: LabelModel | null;
    };

const props = defineProps<{ spec: GeometrySpec; mini?: boolean }>();

const TYPE_LABELS: Record<ElementType, string> = {
  point: "点",
  segment: "线段",
  circle: "圆",
  polygon: "多边形",
  angle: "角",
};

/* Paint fills and large shapes first, lines next, angles last and dots on top. */
const TYPE_ORDER: Record<ElementType, number> = {
  polygon: 0,
  circle: 0,
  segment: 1,
  angle: 2,
  point: 3,
};

const FONT_SIZE = 3.55;
const POINT_FONT_SIZE = 3.95;
const MINI_FONT_SCALE = 1.24;
const LABEL_MIN_X = 1.4;
const LABEL_MAX_X = 98.6;
const LABEL_MIN_Y = 4.6;
const LABEL_MAX_Y = 99;

const rawId = useId().replace(/[^a-zA-Z0-9_-]/g, "");
const titleId = `geo-title-${rawId}`;
const descId = `geo-desc-${rawId}`;
const clipId = `geo-clip-${rawId}`;
const gridId = `geo-grid-${rawId}`;

const stepIndex = ref(0);
const selectedId = ref<string | null>(null);

watch(
  () => props.spec,
  () => {
    stepIndex.value = 0;
    selectedId.value = null;
  },
);

const elements = computed<GeometryElement[]>(() =>
  Array.isArray(props.spec.elements) ? props.spec.elements : [],
);
const steps = computed(() => (Array.isArray(props.spec.steps) ? props.spec.steps : []));
const totalSteps = computed(() => steps.value.length);
const safeStepIndex = computed(() => {
  if (!steps.value.length) return 0;
  return Math.min(Math.max(Math.trunc(stepIndex.value) || 0, 0), steps.value.length - 1);
});
const currentStep = computed(() => steps.value[safeStepIndex.value] ?? null);

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), Math.max(min, max));
}

function finite(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function finiteOrNull(value: unknown): number | null {
  return finite(value) ? value : null;
}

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

/** Keep every caption inside the drawing board, whatever its anchor. */
function makeLabel(
  element: GeometryElement,
  text: string,
  x: number,
  y: number,
  anchor: LabelAnchor,
): LabelModel | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const fontSize =
    (element.type === "point" ? POINT_FONT_SIZE : FONT_SIZE) *
    (props.mini ? MINI_FONT_SCALE : 1);
  const width = estimateTextWidth(trimmed, fontSize);
  let fixedX: number;
  if (anchor === "start") fixedX = clamp(x, LABEL_MIN_X, LABEL_MAX_X - width);
  else if (anchor === "end") fixedX = clamp(x, LABEL_MIN_X + width, LABEL_MAX_X);
  else fixedX = clamp(x, LABEL_MIN_X + width / 2, LABEL_MAX_X - width / 2);
  return {
    elementId: element.id,
    kind: element.type,
    text: trimmed,
    x: fixedX,
    y: clamp(y, LABEL_MIN_Y, LABEL_MAX_Y),
    anchor,
  };
}

function labelText(element: GeometryElement): string {
  return typeof element.label === "string" ? element.label : "";
}

function round2(value: number): string {
  return (Math.round(value * 100) / 100).toString();
}

const pointMap = computed(() => {
  const map = new Map<string, Pt>();
  for (const element of elements.value) {
    if (!element || element.type !== "point" || typeof element.id !== "string") continue;
    const x = finiteOrNull(element.x);
    const y = finiteOrNull(element.y);
    if (x === null || y === null) continue;
    map.set(element.id, { x: clamp(x, -2, 102), y: clamp(y, -2, 102) });
  }
  return map;
});

const orderedElements = computed(() => {
  const known = elements.value.filter(
    (element) =>
      element &&
      typeof element.id === "string" &&
      Object.prototype.hasOwnProperty.call(TYPE_ORDER, element.type),
  );
  return [...known].sort(
    (a, b) => (TYPE_ORDER[a.type] ?? 9) - (TYPE_ORDER[b.type] ?? 9),
  );
});

function buildShape(element: GeometryElement, points: Map<string, Pt>): ShapeModel | null {
  switch (element.type) {
    case "point": {
      const x = finiteOrNull(element.x);
      const y = finiteOrNull(element.y);
      if (x === null || y === null) return null;
      const px = clamp(x, -2, 102);
      const py = clamp(y, -2, 102);
      const anchor: LabelAnchor = px > 82 ? "end" : "start";
      const lx = px + (anchor === "end" ? -2.4 : 2.4);
      const ly = py < 10 ? py + 5.4 : py - 2.5;
      return {
        kind: "point",
        element,
        x: px,
        y: py,
        label: makeLabel(element, labelText(element), lx, ly, anchor),
      };
    }
    case "segment": {
      const start = typeof element.from === "string" ? points.get(element.from) : undefined;
      const end = typeof element.to === "string" ? points.get(element.to) : undefined;
      if (!start || !end) return null;
      const dx = end.x - start.x;
      const dy = end.y - start.y;
      const length = Math.hypot(dx, dy);
      if (!(length > 0.05)) return null;
      const nx = dy / length;
      const ny = -dx / length;
      const lx = (start.x + end.x) / 2 + nx * 3;
      const ly = (start.y + end.y) / 2 + ny * 3 + 1.1;
      return {
        kind: "segment",
        element,
        x1: start.x,
        y1: start.y,
        x2: end.x,
        y2: end.y,
        dashed: element.dashed === true,
        label: makeLabel(element, labelText(element), lx, ly, "middle"),
      };
    }
    case "circle": {
      const rawCx = finiteOrNull(element.cx);
      const rawCy = finiteOrNull(element.cy);
      const rawR = finiteOrNull(element.r);
      if (rawCx === null || rawCy === null || rawR === null || rawR <= 0) return null;
      const cx = clamp(rawCx, -2, 102);
      const cy = clamp(rawCy, -2, 102);
      const r = clamp(rawR, 0.4, 92);
      const above = cy - r - 2.2;
      const ly = above >= 5 ? above : Math.min(cy + r + 4.8, LABEL_MAX_Y);
      return {
        kind: "circle",
        element,
        cx,
        cy,
        r,
        label: makeLabel(element, labelText(element), cx, ly, "middle"),
      };
    }
    case "polygon": {
      const ids = Array.isArray(element.points) ? element.points : [];
      if (ids.length < 3) return null;
      const vertices: Pt[] = [];
      for (const id of ids) {
        if (typeof id !== "string") return null;
        const vertex = points.get(id);
        if (!vertex) return null;
        vertices.push(vertex);
      }
      let sumX = 0;
      let sumY = 0;
      for (const vertex of vertices) {
        sumX += vertex.x;
        sumY += vertex.y;
      }
      return {
        kind: "polygon",
        element,
        points: vertices.map((vertex) => `${round2(vertex.x)},${round2(vertex.y)}`).join(" "),
        label: makeLabel(
          element,
          labelText(element),
          sumX / vertices.length,
          sumY / vertices.length + 1.2,
          "middle",
        ),
      };
    }
    case "angle": {
      const vertex = typeof element.vertex === "string" ? points.get(element.vertex) : undefined;
      const from = typeof element.from === "string" ? points.get(element.from) : undefined;
      const to = typeof element.to === "string" ? points.get(element.to) : undefined;
      if (!vertex || !from || !to) return null;
      const ax = from.x - vertex.x;
      const ay = from.y - vertex.y;
      const bx = to.x - vertex.x;
      const by = to.y - vertex.y;
      const lenA = Math.hypot(ax, ay);
      const lenB = Math.hypot(bx, by);
      if (lenA < 0.05 || lenB < 0.05) return null;
      // SVG's y axis points down, so atan2(dy, dx) already gives the visual angle.
      const startAngle = Math.atan2(ay, ax);
      const endAngle = Math.atan2(by, bx);
      let delta = endAngle - startAngle;
      while (delta > Math.PI) delta -= Math.PI * 2;
      while (delta <= -Math.PI) delta += Math.PI * 2;
      if (Math.abs(delta) < 1e-4) return null;
      let radius = Math.min(15, Math.max(2.6, Math.min(lenA, lenB) * 0.32));
      radius = Math.min(radius, lenA * 0.82, lenB * 0.82);
      if (!(radius > 0.2)) return null;
      // delta > 0 is clockwise in screen coordinates, hence sweep-flag 1.
      const sweep = delta > 0 ? 1 : 0;
      const sx = vertex.x + radius * Math.cos(startAngle);
      const sy = vertex.y + radius * Math.sin(startAngle);
      const ex = vertex.x + radius * Math.cos(endAngle);
      const ey = vertex.y + radius * Math.sin(endAngle);
      const arc = `A ${round2(radius)} ${round2(radius)} 0 0 ${sweep} ${round2(ex)} ${round2(ey)}`;
      const arcPath = `M ${round2(sx)} ${round2(sy)} ${arc}`;
      const wedgePath = `M ${round2(vertex.x)} ${round2(vertex.y)} L ${round2(sx)} ${round2(sy)} ${arc} Z`;
      const midAngle = startAngle + delta / 2;
      const lx = vertex.x + (radius + 5.6) * Math.cos(midAngle);
      const ly = vertex.y + (radius + 5.6) * Math.sin(midAngle) + 1.15;
      return {
        kind: "angle",
        element,
        arcPath,
        wedgePath,
        label: makeLabel(element, labelText(element), lx, ly, "middle"),
      };
    }
    default:
      return null;
  }
}

const model = computed(() => {
  const points = pointMap.value;
  const shapes: ShapeModel[] = [];
  const labels: LabelModel[] = [];
  for (const element of orderedElements.value) {
    const shape = buildShape(element, points);
    if (!shape) continue;
    shapes.push(shape);
    if (shape.label) labels.push(shape.label);
  }
  return { shapes, labels };
});

/* --------------------------------------------------------------- state */

const renderedIds = computed(
  () => new Set(model.value.shapes.map((shape) => shape.element.id)),
);

const currentStepIds = computed(() => {
  const ids =
    currentStep.value && Array.isArray(currentStep.value.element_ids)
      ? currentStep.value.element_ids
      : [];
  return new Set(ids.filter((id) => typeof id === "string" && renderedIds.value.has(id)));
});

function isLit(id: string): boolean {
  if (props.mini) return false;
  if (selectedId.value === id) return true;
  return currentStepIds.value.size === 0 || currentStepIds.value.has(id);
}

function isSelected(id: string): boolean {
  return !props.mini && selectedId.value === id;
}

/** Mini mode shows the whole drawing neutrally: no step dimming, no selection. */
function stateClass(id: string): Record<string, boolean> {
  if (props.mini) return {};
  const lit = isLit(id);
  return { "is-lit": lit, "is-selected": isSelected(id), "is-dim": !lit };
}

function pointRadius(id: string): number {
  if (isSelected(id)) return 1.65;
  if (isLit(id)) return 1.4;
  return 1.15;
}

function typeLabel(type: ElementType): string {
  return TYPE_LABELS[type] ?? "图形元素";
}

function elementName(element: GeometryElement): string {
  const label = typeof element.label === "string" ? element.label.trim() : "";
  return label || typeLabel(element.type);
}

function elementAria(element: GeometryElement): string {
  const name = `${typeLabel(element.type)} ${elementName(element)}`;
  const detail = typeof element.detail === "string" ? element.detail.trim() : "";
  return detail ? `${name}：${detail}` : name;
}

const selectedElement = computed<GeometryElement | null>(() => {
  if (!selectedId.value) return null;
  return elements.value.find((element) => element && element.id === selectedId.value) ?? null;
});

function selectElement(id: string): void {
  if (props.mini) return;
  selectedId.value = selectedId.value === id ? null : id;
}

function clearSelection(): void {
  selectedId.value = null;
}

function goStep(index: number): void {
  if (props.mini || !steps.value.length) return;
  stepIndex.value = clamp(Math.trunc(index), 0, steps.value.length - 1);
  selectedId.value = null;
}

function previousStep(): void {
  goStep(safeStepIndex.value - 1);
}

function nextStep(): void {
  goStep(safeStepIndex.value + 1);
}

/* ----------------------------------------------------------------- copy */

const svgTitle = computed(() => {
  const title = props.spec.title;
  return `${typeof title === "string" && title.trim() ? title.trim() : "几何探索"}：几何探索图`;
});

const svgDesc = computed(() => {
  const parts: string[] = [];
  const summary = typeof props.spec.summary === "string" ? props.spec.summary.trim() : "";
  if (summary) parts.push(summary);
  const names = model.value.shapes.map((shape) => elementName(shape.element));
  parts.push(`图中包含 ${model.value.shapes.length} 个图形元素：${names.join("、") || "暂无"}`);
  if (!props.mini && steps.value.length) {
    parts.push(`共有 ${steps.value.length} 个探索步骤`);
    if (currentStep.value) {
      parts.push(`当前是第 ${safeStepIndex.value + 1} 步：${currentStep.value.title}`);
    }
    parts.push("点击图中的元素可以查看它的说明");
  }
  return `${parts.join("。")}。`;
});
</script>

<template>
  <div class="geo" :class="{ 'geo--mini': mini }">
    <div class="geo__layout">
      <div class="geo__stage">
        <svg
          class="geo__svg"
          viewBox="-4 -4 108 108"
          :role="mini ? 'img' : 'group'"
          :aria-labelledby="titleId"
          :aria-describedby="descId"
          preserveAspectRatio="xMidYMid meet"
        >
          <title :id="titleId">{{ svgTitle }}</title>
          <desc :id="descId">{{ svgDesc }}</desc>
          <defs>
            <pattern :id="gridId" width="10" height="10" patternUnits="userSpaceOnUse">
              <circle cx="5" cy="5" r="0.45" fill="var(--c-paper-dot)" />
            </pattern>
            <clipPath :id="clipId">
              <rect x="-2.4" y="-2.4" width="104.8" height="104.8" rx="3" />
            </clipPath>
          </defs>

          <rect class="geo__paper" x="0" y="0" width="100" height="100" rx="2.4" />
          <rect
            class="geo__dots"
            x="0"
            y="0"
            width="100"
            height="100"
            rx="2.4"
            :fill="`url(#${gridId})`"
            aria-hidden="true"
          />

          <g :clip-path="`url(#${clipId})`">
            <g
              v-for="shape in model.shapes"
              :key="shape.element.id"
              class="geo__el"
              data-test="geo-element"
              :class="['geo__el--' + shape.kind, stateClass(shape.element.id)]"
              :role="mini ? undefined : 'button'"
              :tabindex="mini ? undefined : 0"
              :focusable="mini ? undefined : 'true'"
              :aria-label="mini ? undefined : elementAria(shape.element)"
              :aria-pressed="mini ? undefined : isSelected(shape.element.id)"
              @click="selectElement(shape.element.id)"
              @keydown.enter.prevent="selectElement(shape.element.id)"
              @keydown.space.prevent="selectElement(shape.element.id)"
            >
              <template v-if="shape.kind === 'polygon'">
                <polygon class="geo__hit" :points="shape.points" />
                <polygon class="geo__ink" :points="shape.points" />
              </template>
              <template v-else-if="shape.kind === 'circle'">
                <circle class="geo__hit" :cx="shape.cx" :cy="shape.cy" :r="shape.r" />
                <circle class="geo__ink" :cx="shape.cx" :cy="shape.cy" :r="shape.r" />
              </template>
              <template v-else-if="shape.kind === 'segment'">
                <line
                  class="geo__hit"
                  :x1="shape.x1"
                  :y1="shape.y1"
                  :x2="shape.x2"
                  :y2="shape.y2"
                />
                <line
                  class="geo__ink"
                  :class="{ 'is-dashed': shape.dashed }"
                  :stroke-dasharray="shape.dashed ? '2.2 1.8' : undefined"
                  :x1="shape.x1"
                  :y1="shape.y1"
                  :x2="shape.x2"
                  :y2="shape.y2"
                />
              </template>
              <template v-else-if="shape.kind === 'angle'">
                <path class="geo__hit" :d="shape.wedgePath" />
                <path class="geo__ink geo__ink--wedge" :d="shape.wedgePath" />
                <path class="geo__ink geo__ink--arc" :d="shape.arcPath" />
              </template>
              <template v-else>
                <circle class="geo__hit" :cx="shape.x" :cy="shape.y" r="4.2" />
                <circle
                  class="geo__ink geo__ink--point"
                  :cx="shape.x"
                  :cy="shape.y"
                  :r="pointRadius(shape.element.id)"
                />
              </template>
            </g>
          </g>

          <g class="geo__labels" aria-hidden="true">
            <text
              v-for="label in model.labels"
              :key="`label-${label.elementId}`"
              class="geo__label"
              :class="['geo__label--' + label.kind, stateClass(label.elementId)]"
              :x="label.x"
              :y="label.y"
              :text-anchor="label.anchor"
            >
              {{ label.text }}
            </text>
          </g>
        </svg>
      </div>

      <div v-if="!mini" class="geo__side">
        <div v-if="steps.length" class="geo__steps" role="group" aria-label="探索步骤">
          <button
            v-for="(step, index) in steps"
            :key="index"
            type="button"
            class="geo__step"
            data-test="geo-step"
            :class="{ 'is-active': index === safeStepIndex }"
            :aria-current="index === safeStepIndex ? 'step' : undefined"
            :aria-label="`第 ${index + 1} 步：${step.title}`"
            @click="goStep(index)"
          >
            <span class="geo__step-num" aria-hidden="true">{{ index + 1 }}</span>
            <span class="geo__step-title">{{ step.title }}</span>
          </button>
        </div>

        <div class="geo__panel" data-test="geo-panel" aria-live="polite" aria-atomic="true">
          <template v-if="selectedElement">
            <div class="geo__panel-head">
              <span class="geo__panel-kind">{{ typeLabel(selectedElement.type) }}</span>
              <strong class="geo__panel-title">{{ elementName(selectedElement) }}</strong>
              <button
                type="button"
                class="geo__clear"
                data-test="geo-clear"
                @click="clearSelection"
              >
                返回步骤
              </button>
            </div>
            <p class="geo__panel-text">
              {{ selectedElement.detail?.trim() || "这个元素暂无更多说明。" }}
            </p>
          </template>
          <template v-else-if="currentStep">
            <div class="geo__panel-head">
              <span class="geo__panel-kind">第 {{ safeStepIndex + 1 }} 步</span>
              <strong class="geo__panel-title">{{ currentStep.title }}</strong>
            </div>
            <p class="geo__panel-text">{{ currentStep.text }}</p>
          </template>
          <p v-else class="geo__panel-text">
            这张图暂时没有探索步骤，点击任意元素查看说明。
          </p>
        </div>

        <div v-if="steps.length" class="geo__pager" role="group" aria-label="步骤导航">
          <button
            type="button"
            class="geo__nav"
            data-test="geo-prev"
            :disabled="safeStepIndex <= 0"
            @click="previousStep"
          >
            上一步
          </button>
          <span class="geo__progress">第 {{ safeStepIndex + 1 }} / {{ totalSteps }} 步</span>
          <button
            type="button"
            class="geo__nav"
            data-test="geo-next"
            :disabled="safeStepIndex >= totalSteps - 1"
            @click="nextStep"
          >
            下一步
          </button>
        </div>

        <p class="geo__hint">点击图中的元素，查看它的说明。</p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.geo {
  container-type: inline-size;
  width: 100%;
  min-width: 0;
}

.geo__layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--sp-3);
  align-items: start;
  min-width: 0;
}

.geo__stage {
  min-width: 0;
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

.geo__svg {
  display: block;
  width: 100%;
  height: auto;
  max-height: 420px;
  overflow: hidden;
}

.geo__paper {
  fill: var(--c-bg-elev);
  stroke: var(--c-border);
  stroke-width: 0.45;
}

.geo__dots {
  pointer-events: none;
  opacity: 0.7;
}

.geo__el {
  outline: none;
  cursor: pointer;
  transition: opacity var(--t-fast);
}

.geo__el.is-dim {
  opacity: 0.4;
}

.geo__el.is-dim:hover,
.geo__el.is-dim:focus-visible {
  opacity: 1;
}

.geo__hit {
  fill: transparent;
  stroke: transparent;
  pointer-events: all;
  transition: opacity var(--t-fast);
}

.geo__el--point .geo__hit {
  stroke-width: 2;
}

.geo__el--segment .geo__hit {
  stroke-width: 3.4;
}

/* A circle is selected by its circumference, not by its interior: shapes
   inside the ring must stay clickable. */
.geo__el--circle .geo__hit {
  fill: none;
  stroke-width: 3.2;
  pointer-events: stroke;
}

.geo__el--polygon .geo__hit {
  stroke-width: 2.2;
}

.geo__el--angle .geo__hit {
  stroke-width: 2.4;
}

.geo__el:hover .geo__hit {
  stroke: var(--c-accent);
  fill: color-mix(in srgb, var(--c-accent) 8%, transparent);
  opacity: 0.24;
}

.geo__el:focus-visible .geo__hit {
  stroke: var(--c-accent);
  fill: color-mix(in srgb, var(--c-accent) 14%, transparent);
  opacity: 0.55;
}

.geo__el--circle:hover .geo__hit,
.geo__el--circle:focus-visible .geo__hit {
  fill: none;
}

/* All pointer and keyboard input goes through the wide `.geo__hit` shapes, so
   painted fills (a translucent circle or polygon) never block the shapes
   underneath it. */
.geo__ink {
  pointer-events: none;
  fill: none;
  stroke: var(--c-text-muted);
  stroke-width: 0.62;
  stroke-linecap: round;
  stroke-linejoin: round;
  transition:
    stroke var(--t-fast),
    stroke-width var(--t-fast),
    fill var(--t-fast);
}

.geo__el--polygon .geo__ink {
  fill: color-mix(in srgb, var(--c-accent) 6%, transparent);
}

.geo__el--circle .geo__ink {
  fill: color-mix(in srgb, var(--c-accent) 3%, transparent);
}

.geo__ink.is-dashed {
  stroke-dasharray: 2.2 1.8;
}

.geo__el--point .geo__ink--point {
  fill: var(--c-text-muted);
  stroke: var(--c-bg-elev);
  stroke-width: 0.48;
}

.geo__el--angle .geo__ink--wedge {
  fill: color-mix(in srgb, var(--c-text-faint) 12%, transparent);
  stroke: none;
}

.geo__el--angle .geo__ink--arc {
  fill: none;
  stroke: var(--c-text-muted);
  stroke-width: 0.62;
}

/* Step highlight: the current step's shapes turn accent and gain weight. */
.geo__el.is-lit .geo__ink {
  stroke: var(--c-accent);
  stroke-width: 1.05;
}

.geo__el--polygon.is-lit .geo__ink {
  fill: color-mix(in srgb, var(--c-accent) 12%, transparent);
}

.geo__el--circle.is-lit .geo__ink {
  fill: color-mix(in srgb, var(--c-accent) 6%, transparent);
}

.geo__el--point.is-lit .geo__ink--point {
  stroke: var(--c-bg-elev);
  stroke-width: 0.5;
  fill: var(--c-accent);
}

.geo__el--angle.is-lit .geo__ink--wedge {
  stroke: none;
  fill: color-mix(in srgb, var(--c-accent) 20%, transparent);
}

.geo__el--angle.is-lit .geo__ink--arc {
  stroke: var(--c-accent);
  stroke-width: 1.05;
}

/* Clicked element: accent-hover plus extra weight, independent of the step. */
.geo__el.is-selected .geo__ink {
  stroke: var(--c-accent-hover);
  stroke-width: 1.3;
}

.geo__el--polygon.is-selected .geo__ink {
  fill: color-mix(in srgb, var(--c-accent) 16%, transparent);
}

.geo__el--circle.is-selected .geo__ink {
  fill: color-mix(in srgb, var(--c-accent) 8%, transparent);
}

.geo__el--point.is-selected .geo__ink--point {
  stroke: var(--c-bg-elev);
  stroke-width: 0.55;
  fill: var(--c-accent-hover);
}

.geo__el--angle.is-selected .geo__ink--wedge {
  stroke: none;
  fill: color-mix(in srgb, var(--c-accent) 26%, transparent);
}

.geo__el--angle.is-selected .geo__ink--arc {
  stroke: var(--c-accent-hover);
  stroke-width: 1.3;
}

.geo__labels {
  pointer-events: none;
}

.geo__label {
  fill: var(--c-text-muted);
  stroke: var(--c-bg-elev);
  stroke-width: 1.1px;
  stroke-linejoin: round;
  paint-order: stroke;
  font-size: 3.55px;
  font-weight: 600;
  letter-spacing: 0.01em;
  transition: fill var(--t-fast);
}

.geo__label--point {
  fill: var(--c-text);
  font-size: 3.95px;
  font-weight: 700;
}

.geo__label.is-lit {
  fill: var(--c-accent);
}

.geo__label--point.is-lit {
  fill: var(--c-accent);
}

.geo__label.is-selected {
  fill: var(--c-accent-hover);
}

.geo__label--point.is-selected {
  fill: var(--c-accent-hover);
}

.geo__label.is-dim {
  opacity: 0.5;
}

/* ----------------------------------------------------------- side panel */

.geo__side {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  min-width: 0;
}

.geo__steps {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.geo__step {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  min-width: 0;
  min-height: 32px;
  padding: 3px 10px 3px 5px;
  border: 1px solid var(--nm-edge);
  border-radius: 999px;
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-xs);
  font-weight: 600;
  line-height: 1.4;
  text-align: left;
  cursor: pointer;
  transition:
    border-color var(--t-fast),
    background-color var(--t-fast),
    color var(--t-fast);
  box-shadow: var(--nm-raised);
}

.geo__step:hover {
  border-color: color-mix(in srgb, var(--c-accent) 36%, var(--c-border));
  background: var(--c-bg-hover);
  color: var(--c-text);
}

.geo__step.is-active {
  border-color: color-mix(in srgb, var(--c-accent) 55%, var(--c-border));
  background: var(--c-accent-soft);
  color: var(--c-accent);
}

.geo__step-num {
  display: inline-grid;
  place-items: center;
  flex: none;
  width: 20px;
  height: 20px;
  border-radius: 999px;
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font-size: 11px;
  font-weight: 700;
  line-height: 1;
  font-variant-numeric: tabular-nums;
  box-shadow: var(--nm-inset-sm);
}

.geo__step.is-active .geo__step-num {
  background: var(--c-accent);
  color: var(--c-text-inverse);
}

.geo__step-title {
  min-width: 0;
  overflow-wrap: anywhere;
}

.geo__panel {
  min-height: 76px;
  padding: var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: 12px;
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}

.geo__panel-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  min-width: 0;
}

.geo__panel-kind {
  flex: none;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: 11px;
  font-weight: 650;
  line-height: 1.6;
}

.geo__panel-title {
  min-width: 0;
  color: var(--c-text);
  font-size: var(--fs-sm);
  font-weight: 650;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.geo__panel-text {
  margin: 7px 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.geo__clear {
  flex: none;
  margin-left: auto;
  padding: 2px 9px;
  border: 0;
  border-radius: 999px;
  background: var(--c-bg-hover);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-xs);
  line-height: 1.55;
  cursor: pointer;
  transition:
    background-color var(--t-fast),
    color var(--t-fast);
}

.geo__clear:hover {
  background: var(--c-accent-soft);
  color: var(--c-accent);
}

.geo__pager {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
}

.geo__nav {
  flex: 1 1 0;
  min-width: 0;
  min-height: 36px;
  padding: 5px 10px;
  border: 1px solid var(--nm-edge);
  border-radius: 10px;
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  font-weight: 600;
  line-height: 1.4;
  white-space: nowrap;
  cursor: pointer;
  transition:
    border-color var(--t-fast),
    background-color var(--t-fast),
    color var(--t-fast);
  box-shadow: var(--nm-raised);
}

.geo__nav:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--c-accent) 36%, var(--c-border));
  background: var(--c-bg-hover);
  color: var(--c-accent);
}

.geo__nav:disabled {
  opacity: 0.42;
  cursor: not-allowed;
}

.geo__progress {
  flex: none;
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.geo__hint {
  margin: 0;
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
  line-height: 1.65;
}

.geo__step:focus-visible,
.geo__nav:focus-visible,
.geo__clear:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

/* Wide detail pages get a two-column layout: drawing left, exploration right. */
@container (min-width: 700px) {
  .geo__layout {
    grid-template-columns: minmax(0, 1.15fr) minmax(250px, 0.85fr);
    gap: var(--sp-4);
  }

  .geo__svg {
    max-height: 460px;
  }
}

/* Thumbnail: the whole drawing, neutral and inert. */
.geo--mini {
  height: 100%;
}

.geo--mini .geo__layout {
  display: block;
  height: 100%;
}

.geo--mini .geo__stage {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  border-radius: 0;
  background: transparent;
}

.geo--mini .geo__svg {
  height: 100%;
  max-height: 100%;
}

.geo--mini .geo__el {
  pointer-events: none;
  cursor: default;
}

/* Thumbnail palette: a single accent-tinted diagram, bigger captions. */
.geo--mini .geo__ink {
  stroke: color-mix(in srgb, var(--c-accent) 62%, var(--c-text-muted));
  stroke-width: 0.78;
}

.geo--mini .geo__el--polygon .geo__ink,
.geo--mini .geo__el--circle .geo__ink {
  fill: color-mix(in srgb, var(--c-accent) 8%, transparent);
}

.geo--mini .geo__el--point .geo__ink--point {
  fill: color-mix(in srgb, var(--c-accent) 75%, var(--c-text-muted));
  stroke: var(--c-bg-elev);
  stroke-width: 0.48;
}

.geo--mini .geo__el--angle .geo__ink--wedge {
  stroke: none;
  fill: color-mix(in srgb, var(--c-accent) 20%, transparent);
}

.geo--mini .geo__el--angle .geo__ink--arc {
  stroke: color-mix(in srgb, var(--c-accent) 62%, var(--c-text-muted));
  stroke-width: 0.8;
}

.geo--mini .geo__label {
  fill: var(--c-text);
  font-size: 4.4px;
}

.geo--mini .geo__label--point {
  fill: var(--c-accent);
  font-size: 4.9px;
}

@media (prefers-reduced-motion: reduce) {
  .geo__el,
  .geo__ink,
  .geo__hit,
  .geo__label,
  .geo__step,
  .geo__nav,
  .geo__clear {
    transition: none;
  }
}
</style>
