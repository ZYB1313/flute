<script setup lang="ts">
/**
 * 装甲板测距：模拟相机画面。直接拖动两条横线对准灯条上下边缘；右侧两个放大镜帮你对准像素。
 */
import { computed, ref, useId } from "vue";

import type { SimGoal } from "@/api/pbl";
import type { SimResult, SimValues } from "@/sim";
import type { RangingTrace } from "@/sim/models/aiming";

import { svgPoint } from "./sceneUtil";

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

const W = 640;
const H = 480;
const ZOOM = 6;
const LENS = 120;
const id = useId();

const trace = computed(() => props.result.trace as RangingTrace);
const barH = computed(() => trace.value.barBottom - trace.value.barTop);
/** 装甲板宽约为灯条高的 1.1 倍（示意），两根灯条在板的左右两侧。 */
const plateW = computed(() => Math.max(6, barH.value * 1.1));
const barX = computed(() => [W / 2 - plateW.value / 2, W / 2 + plateW.value / 2]);
const barW = computed(() => Math.max(1.5, barH.value * 0.09));
const top = computed(() => props.values.top_px);
const bottom = computed(() => props.values.bottom_px);
const metrics = computed(() => props.result.metrics);

const svg = ref<SVGSVGElement | null>(null);
const dragging = ref<"top_px" | "bottom_px" | null>(null);

function canMove(key: string): boolean {
  return props.editable && (props.tunable ?? []).includes(key);
}

function onDown(key: "top_px" | "bottom_px", event: PointerEvent): void {
  if (!canMove(key)) return;
  dragging.value = key;
  (event.target as Element).setPointerCapture?.(event.pointerId);
}
function onMove(event: PointerEvent): void {
  if (!dragging.value || !svg.value) return;
  emit("set", dragging.value, svgPoint(svg.value, event).y);
}
function onUp(): void {
  if (!dragging.value) return;
  dragging.value = null;
  emit("commit");
}

/** 放大镜：以左灯条的上沿 / 下沿为中心。 */
function lensBox(y: number): string {
  const size = LENS / ZOOM;
  return `${barX.value[0] - size / 2} ${y - size / 2} ${size} ${size}`;
}
</script>

<template>
  <div class="scene scene--stack">
    <svg
      ref="svg"
      class="rng__frame"
      :viewBox="`0 0 ${W} ${H}`"
      role="img"
      :aria-label="`量出灯条高 ${metrics.pixel_h.toFixed(1)} 像素，测得距离 ${metrics.est_dist_m.toFixed(2)} 米`"
      @pointermove="onMove"
      @pointerup="onUp"
      @pointercancel="onUp"
    >
      <defs>
        <g :id="`${id}-scene`">
          <rect x="0" y="0" :width="W" :height="H" class="rng__bg" />
          <line v-for="k in 7" :key="`g${k}`" :x1="k * 80" :x2="k * 80" y1="0" :y2="H" class="rng__grid" />
          <line v-for="k in 5" :key="`h${k}`" x1="0" :x2="W" :y1="k * 80" :y2="k * 80" class="rng__grid" />
          <rect
            :x="barX[0]"
            :y="trace.barTop + barH * 0.08"
            :width="plateW"
            :height="barH * 0.84"
            class="rng__plate"
          />
          <rect
            v-for="x in barX"
            :key="x"
            :x="x - barW / 2"
            :y="trace.barTop"
            :width="barW"
            :height="barH"
            class="rng__bar"
          />
          <line x1="0" :x2="W" :y1="top" :y2="top" class="rng__line" />
          <line x1="0" :x2="W" :y1="bottom" :y2="bottom" class="rng__line" />
        </g>
      </defs>
      <use :href="`#${id}-scene`" />
      <g v-for="(key, k) in (['top_px', 'bottom_px'] as const)" :key="key">
        <rect
          v-if="canMove(key)"
          x="0"
          :y="values[key] - 9"
          :width="W - 150"
          height="18"
          class="scene__handle rng__hit"
          :data-test="`pbl-sim-drag-${key}`"
          @pointerdown="onDown(key, $event)"
        />
        <text x="10" :y="values[key] + (k ? 16 : -6)" class="rng__tag">
          {{ k ? "下边缘" : "上边缘" }} {{ values[key].toFixed(1) }} px
        </text>
      </g>
      <g v-for="(y, k) in [trace.barTop, trace.barBottom]" :key="`lens${k}`">
        <svg :x="W - LENS - 14" :y="14 + k * (LENS + 14)" :width="LENS" :height="LENS" :viewBox="lensBox(y)">
          <use :href="`#${id}-scene`" />
        </svg>
        <rect :x="W - LENS - 14" :y="14 + k * (LENS + 14)" :width="LENS" :height="LENS" class="rng__lens" />
        <text :x="W - LENS - 8" :y="28 + k * (LENS + 14)" class="rng__tag">
          ×{{ ZOOM }} {{ k ? "下沿" : "上沿" }}
        </text>
      </g>
      <text x="10" :y="H - 14" class="rng__readout">
        量出 {{ metrics.pixel_h.toFixed(1) }} px → 距离 = {{ values.focal_px }} × {{ values.plate_h }} ÷
        {{ metrics.pixel_h.toFixed(1) }} = {{ metrics.est_dist_m.toFixed(2) }} m
      </text>
    </svg>
    <svg
      v-if="has('light_path') || has('similar_triangles')"
      class="scene__view"
      viewBox="0 0 560 150"
      role="img"
      aria-label="小孔成像示意：物高、距离、焦距与像高"
      data-test="pbl-layer-light_path"
    >
      <line x1="20" y1="75" x2="540" y2="75" class="scene__ring" />
      <line x1="420" y1="20" x2="420" y2="130" class="scene__target" />
      <text x="424" y="16" class="layer__tag">镜头（小孔）</text>
      <line x1="40" y1="35" x2="40" y2="115" class="layer__arrow" />
      <text x="44" y="30" class="layer__tag">灯条实际高 H = {{ values.plate_h }} m</text>
      <line x1="520" :y1="75 - 40 * 0.35" x2="520" :y2="75 + 40 * 0.35" class="layer__arrow layer__arrow--alt" />
      <text x="516" y="140" class="layer__tag" text-anchor="end">像高 h = {{ metrics.pixel_h.toFixed(1) }} px</text>
      <template v-if="has('light_path')">
        <line x1="40" y1="35" :x2="520" :y2="75 + 40 * 0.35" class="layer__ray" />
        <line x1="40" y1="115" :x2="520" :y2="75 - 40 * 0.35" class="layer__ray" />
      </template>
      <template v-if="has('similar_triangles')">
        <polygon points="40,35 40,115 420,75" class="layer__tri" data-test="pbl-layer-similar_triangles" />
        <polygon :points="`420,75 520,${75 + 14} 520,${75 - 14}`" class="layer__tri layer__tri--alt" />
        <text x="230" y="140" class="layer__tag" text-anchor="middle">
          距离 D ＝ {{ metrics.est_dist_m.toFixed(2) }} m　　　H ／ D ＝ h ／ f　⇒　D ＝ f·H ／ h
        </text>
        <text x="470" y="68" class="layer__tag" text-anchor="middle">f = {{ values.focal_px }} px</text>
      </template>
    </svg>
    <p class="scene__caption">
      焦距 {{ values.focal_px }} px。拖动画面上的两条橙色线，或用下方滑块微调；右上角的放大镜里可以看清像素边缘。
    </p>
  </div>
</template>

<style scoped src="./scene.css"></style>
<style scoped>
.rng__frame {
  border-radius: var(--r-md);
  touch-action: none;
}
.rng__bg {
  fill: #15191e;
}
.rng__grid {
  stroke: #232a31;
  stroke-width: 1;
}
.rng__plate {
  fill: #2a3139;
  stroke: #3a434d;
}
.rng__bar {
  fill: #5ec8ff;
}
.rng__line {
  stroke: #ff9f43;
  stroke-width: 0.6;
}
.rng__hit {
  fill: transparent;
}
.rng__hit:hover {
  fill: rgb(255 159 67 / 12%);
}
.rng__lens {
  fill: none;
  stroke: #ff9f43;
  stroke-width: 1.5;
}
.rng__tag {
  fill: #ffcf9e;
  font-size: 12px;
}
.rng__readout {
  fill: #d7dde3;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
</style>
