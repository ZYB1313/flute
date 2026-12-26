<script setup lang="ts">
/** 拟合实测数据（v4.0.0）：拖动参数让模型曲线贴住带噪声的数据点，实时显示均方根误差。 */
import { computed, ref, watch } from "vue";

import type { StepFace } from "@/api/pbl";
import SimChart from "@/components/pbl/sim/SimChart.vue";
import { renderTex } from "@/composables/tex";
import { compileExpr, toLatex } from "@/sim";

export interface FitAnswer {
  values: Record<string, number>;
}

const props = defineProps<{
  step: StepFace;
  modelValue: FitAnswer | null;
  wrong?: string[];
  disabled?: boolean;
}>();
const emit = defineEmits<{ "update:modelValue": [value: FitAnswer] }>();

const params = computed(() => props.step.fit_params ?? []);
const data = computed(() => props.step.data ?? []);
const xName = computed(() => props.step.x_var ?? "t");
const fn = computed(() => compileExpr(props.step.target ?? "").fn);
const values = ref<Record<string, number>>({
  ...Object.fromEntries(params.value.map((p) => [p.id, p.start])),
  ...(props.modelValue?.values ?? {}),
});

watch(
  () => props.step.id,
  () => {
    values.value = Object.fromEntries(params.value.map((p) => [p.id, p.start]));
  },
);

function evalAt(x: number): number | null {
  return fn.value ? fn.value({ ...(props.step.constants ?? {}), ...values.value, [xName.value]: x }) : null;
}

const curve = computed(() => {
  const xs = data.value.map((d) => d[0]);
  const lo = Math.min(0, ...xs);
  const hi = Math.max(...xs, 1) * 1.05;
  const x: number[] = [];
  const y: number[] = [];
  for (let k = 0; k <= 120; k++) {
    const xv = lo + ((hi - lo) * k) / 120;
    const yv = evalAt(xv);
    if (yv !== null) {
      x.push(xv);
      y.push(yv);
    }
  }
  return { x, y };
});
const rmse = computed(() => {
  let total = 0;
  for (const [x, y] of data.value) {
    const v = evalAt(x);
    if (v === null) return null;
    total += (v - y) ** 2;
  }
  return data.value.length ? Math.sqrt(total / data.value.length) : null;
});
const formula = computed(() =>
  fn.value
    ? renderTex(toLatex(fn.value.tree), { throwOnError: false, output: "html", strict: false, trust: false })
    : "",
);

function set(id: string, event: Event): void {
  values.value = { ...values.value, [id]: Number((event.target as HTMLInputElement).value) };
  emit("update:modelValue", { values: { ...values.value } });
}

if (!props.modelValue) emit("update:modelValue", { values: { ...values.value } });

const savedLabels = computed(() =>
  (props.step.save_as ?? []).map((k) => params.value.find((p) => p.id === k)?.label ?? k).join("、"),
);

function fmt(v: number | null): string {
  return v === null ? "算不出" : String(Number(v.toPrecision(3)));
}
</script>

<template>
  <div class="vstep" data-test="pbl-fit">
    <!-- eslint-disable-next-line vue/no-v-html -- KaTeX 输出，来自本地解析的语法树 -->
    <div class="vstep__formula" v-html="formula" />
    <SimChart
      title="实测数据与你的模型曲线"
      :x-label="step.x_label"
      :y-label="step.y_label"
      :series="[
        { x: data.map((d) => d[0]), y: data.map((d) => d[1]), tone: 'project', dots: true, label: '实测数据' },
        { ...curve, tone: 'accent', label: '你的模型' },
      ]"
      :height="200"
    />
    <p class="vstep__caption" aria-live="polite" data-test="pbl-fit-rmse">
      均方根误差 RMSE = {{ fmt(rmse) }}
      <template v-if="step.tolerance?.kind === 'rmse'">（要求 ≤ {{ step.tolerance.value }}）</template>
      <template v-else>（参数要和生成数据用的真实值相差不到 {{ Math.round((step.tolerance?.value ?? 0) * 100) }}%）</template>
    </p>
    <div v-for="p in params" :key="p.id" class="vstep__field">
      <span>{{ p.label }} = <strong>{{ values[p.id] }}</strong> {{ p.unit }}</span>
      <input
        type="range"
        :min="p.min"
        :max="p.max"
        :step="p.step"
        :value="values[p.id]"
        :disabled="disabled"
        :data-test="`pbl-fit-${p.id}`"
        @input="set(p.id, $event)"
      />
    </div>
    <p v-if="(step.save_as ?? []).length" class="vstep__note">
      拟合出的 {{ savedLabels }} 会带到后面的步骤里用。
    </p>
  </div>
</template>

<style scoped src="./steps.css"></style>
