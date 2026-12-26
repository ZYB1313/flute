<script setup lang="ts">
/** 达标条件清单：给了指标就逐条打勾（服务器复算的结果或浏览器预览）。 */
import type { SimGoal, SimMetricSpec } from "@/api/pbl";
import { goalMet } from "@/sim";

const props = defineProps<{
  goals: SimGoal[];
  metrics?: Record<string, number> | null;
  specs?: SimMetricSpec[];
}>();

function fmt(value: number | undefined): string {
  if (value === undefined || !Number.isFinite(value)) return "—";
  const digits = Math.abs(value) >= 100 ? 1 : Math.abs(value) >= 1 ? 2 : 3;
  return String(Number(value.toFixed(digits)));
}

function unit(metric: string): string {
  return props.specs?.find((m) => m.id === metric)?.unit ?? "";
}

function ok(goal: SimGoal): boolean | null {
  const v = props.metrics?.[goal.metric];
  return v === undefined ? null : goalMet(goal.op, v, goal.value);
}
</script>

<template>
  <ul class="vstep__goals" data-test="pbl-goal-list">
    <li v-for="g in goals" :key="g.id">
      <span>
        <span v-if="ok(g) !== null" :class="ok(g) ? 'vstep__ok' : 'vstep__no'">{{ ok(g) ? "✓" : "✗" }}</span>
        {{ g.label }}
      </span>
      <strong v-if="metrics">{{ fmt(metrics[g.metric]) }}{{ unit(g.metric) }}</strong>
    </li>
  </ul>
</template>

<style scoped src="./steps.css"></style>
