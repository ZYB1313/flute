<script setup lang="ts">
/** 云台 PID：俯视的云台随时间转向目标，右侧是阶跃响应曲线。 */
import { computed } from "vue";

import type { SimGoal } from "@/api/pbl";
import type { SimResult, SimValues } from "@/sim";
import type { StepTrace } from "@/sim/models/control";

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

const trace = computed(() => props.result.trace as StepTrace);
const index = computed(() => at(trace.value.response.y.length, props.playhead));
const angle = computed(() => trace.value.response.y[index.value] ?? 0);
const time = computed(() => trace.value.response.x[index.value] ?? 0);
const target = computed(() => trace.value.target);
const peakAt = computed(() => {
  const ys = trace.value.response.y;
  let best = 0;
  ys.forEach((y, i) => {
    if (y > ys[best]) best = i;
  });
  return best;
});

/** 俯视图：0° 朝上，向右为正；角度放大 2 倍画，晃动更看得清。 */
function ray(deg: number, length: number): { x: number; y: number } {
  const rad = ((deg * 2 - 90) * Math.PI) / 180;
  return { x: 100 + length * Math.cos(rad), y: 110 + length * Math.sin(rad) };
}

const band = computed(() => 0.02 * Math.abs(target.value));
const terms = computed(() => trace.value.terms);
const termIndex = computed(() => at(terms.value?.p.length ?? 0, props.playhead));
const saturated = computed(() => {
  const t = terms.value;
  return t ? t.u.some((u) => Math.abs(u) >= t.uMax - 1e-9) : false;
});
const termSeries = computed(() => {
  const t = terms.value;
  if (!t) return [];
  const x = trace.value.response.x;
  const out: { x: number[]; y: number[]; tone: "accent" | "project" | "success" | "danger" | "muted"; label: string; dashed?: boolean }[] = [];
  if (has("pid_terms")) {
    out.push({ x, y: t.p, tone: "accent", label: "P 项 = Kp·e" });
    out.push({ x, y: t.i, tone: "success", label: "I 项 = Ki·∫e" });
    out.push({ x, y: t.d, tone: "danger", label: "D 项 = −Kd·ω" });
  }
  out.push({ x, y: t.u, tone: "project", label: "实际输出 u", dashed: has("pid_terms") });
  return out;
});
</script>

<template>
  <div class="scene scene--split">
    <svg class="scene__top" viewBox="0 0 200 200" role="img" :aria-label="`云台现在指向 ${angle.toFixed(1)} 度`">
      <circle cx="100" cy="110" r="70" class="scene__ring" />
      <line x1="100" y1="110" :x2="ray(target, 82).x" :y2="ray(target, 82).y" class="scene__target" />
      <text :x="ray(target, 90).x" :y="ray(target, 90).y" class="scene__label" text-anchor="middle">
        目标 {{ target }}°
      </text>
      <rect x="78" y="88" width="44" height="44" rx="8" class="scene__body" />
      <line x1="100" y1="110" :x2="ray(angle, 64).x" :y2="ray(angle, 64).y" class="scene__barrel" />
      <circle cx="100" cy="110" r="9" class="scene__hub" />
      <g v-if="has('error_arrow')" data-test="pbl-layer-error_arrow">
        <line
          :x1="ray(angle, 74).x"
          :y1="ray(angle, 74).y"
          :x2="ray(target, 74).x"
          :y2="ray(target, 74).y"
          class="layer__arrow"
        />
        <text :x="ray((angle + target) / 2, 50).x" :y="ray((angle + target) / 2, 50).y" class="layer__tag" text-anchor="middle">
          e = {{ (target - angle).toFixed(1) }}°
        </text>
      </g>
      <text x="100" y="196" class="scene__value" text-anchor="middle">
        {{ time.toFixed(2) }} s · 指向 {{ angle.toFixed(1) }}°
      </text>
    </svg>
    <SimChart
      class="scene__chart"
      title="云台角度随时间"
      x-label="时间 / s"
      y-label="角度 / °"
      :series="[{ ...trace.response, tone: 'accent', label: '云台角度' }]"
      :lines="[
        { y: target, label: `目标 ${target}°`, tone: 'project' },
        { y: target + band, label: '', tone: 'muted' },
        { y: target - band, label: '±2%', tone: 'muted' },
      ]"
      :marks="[
        {
          x: trace.response.x[peakAt],
          y: trace.response.y[peakAt],
          tone: 'danger',
          label: `最高 ${trace.response.y[peakAt].toFixed(1)}°`,
        },
      ]"
      :cursor="playhead < 1 ? time : null"
      :y-range="[0, Math.max(target * 1.5, trace.response.y[peakAt] * 1.08)]"
    />
    <SimChart
      v-if="terms && (has('pid_terms') || has('saturation'))"
      class="scene__chart scene__wide"
      data-test="pbl-layer-pid_terms"
      :title="has('pid_terms') ? '控制器输出拆开看：P、I、D 三项' : '控制器输出 u'"
      x-label="时间 / s"
      y-label="°/s"
      :height="150"
      :series="termSeries"
      :lines="
        has('saturation')
          ? [
              { y: terms.uMax, label: `上限 ${terms.uMax}`, tone: 'danger' },
              { y: -terms.uMax, label: `下限 −${terms.uMax}`, tone: 'danger' },
            ]
          : []
      "
      :cursor="playhead < 1 ? time : null"
    />
    <p v-if="terms && has('saturation')" class="scene__caption scene__wide" data-test="pbl-layer-saturation">
      {{ saturated ? "输出顶到了上限：这段时间里再加大 Kp 也没用，电机已经全力了。" : "输出没有碰到上限。" }}
      此刻 u = {{ (terms.u[termIndex] ?? 0).toFixed(0) }} °/s。
    </p>
  </div>
</template>

<style scoped src="./scene.css"></style>
