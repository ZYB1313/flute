<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

import type { ChartKind } from "@/api/charts";
import { chartSourceKey, useChartStore } from "@/stores/charts";
import { recommendChartKinds } from "@/utils/chartSuggestion";

const props = defineProps<{ question: string; answer: string }>();
const store = useChartStore();
const open = ref(false);
const root = ref<HTMLElement | null>(null);

const DEFAULT_KINDS: { value: ChartKind; label: string }[] = [
  { value: "concept_map", label: "概念关系图" },
  { value: "comparison_table", label: "对比表" },
  { value: "flowchart", label: "分步流程图" },
  { value: "function_plot", label: "参数 / 函数图像" },
  { value: "geometry", label: "几何探索" },
];

const recommended = computed(() => recommendChartKinds(props.question, props.answer));
const options = computed(() => store.meta?.kinds ?? DEFAULT_KINDS);
const ordered = computed(() => {
  const rank = new Map(recommended.value.map((kind, index) => [kind, index]));
  return [...options.value].sort(
    (a, b) => (rank.get(a.value) ?? 99) - (rank.get(b.value) ?? 99),
  );
});
const busyKinds = computed(() =>
  options.value
    .filter((item) =>
      store.isGenerating(chartSourceKey(item.value, props.question, props.answer)),
    )
    .map((item) => item.label),
);
const busy = computed(() => busyKinds.value.length > 0);
const canOpen = computed(() => recommended.value.length > 0);
const priceText = computed(() => (store.meta ? `${store.meta.price} Credits / 次` : "查看价格"));

function isBusy(kind: ChartKind): boolean {
  return store.isGenerating(chartSourceKey(kind, props.question, props.answer));
}

function toggle(): void {
  if (!canOpen.value) return;
  open.value = !open.value;
  if (open.value && !store.meta) void store.loadMeta();
}

function choose(kind: ChartKind): void {
  if (!store.enabled || isBusy(kind)) return;
  open.value = false;
  void store.generate({ kind, question: props.question, answer: props.answer });
}

function onDocPointer(event: Event): void {
  if (!open.value) return;
  if (root.value && !root.value.contains(event.target as Node)) open.value = false;
}

function onKey(event: KeyboardEvent): void {
  if (event.key === "Escape") open.value = false;
}

watch(open, (value) => {
  if (value) {
    document.addEventListener("pointerdown", onDocPointer);
    document.addEventListener("keydown", onKey);
  } else {
    document.removeEventListener("pointerdown", onDocPointer);
    document.removeEventListener("keydown", onKey);
  }
});

onMounted(() => void store.loadMeta());
onBeforeUnmount(() => {
  document.removeEventListener("pointerdown", onDocPointer);
  document.removeEventListener("keydown", onKey);
});
</script>

<template>
  <div v-if="canOpen" ref="root" class="chart-open">
    <button
      type="button"
      class="chart-open__button"
      :class="{ 'is-busy': busy }"
      :aria-expanded="open"
      aria-haspopup="menu"
      data-test="ai-chart-open"
      @click="toggle"
    >
      <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
        <path
          d="M3 12.5 5.6 6l4.2 3.1L12.8 3M3 12.5h10"
          stroke="currentColor"
          stroke-width="1.4"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
        <circle cx="5.6" cy="6" r="1.25" fill="currentColor" />
        <circle cx="9.8" cy="9.1" r="1.25" fill="currentColor" />
        <circle cx="12.8" cy="3" r="1.25" fill="currentColor" />
      </svg>
      <span>{{ busy ? "正在生图…" : "生图演示" }}</span>
      <span v-if="!busy" class="chart-open__price">{{ priceText }}</span>
    </button>

    <Transition name="chart-menu">
      <div v-if="open" class="chart-open__menu" role="menu" aria-label="选择图解类型">
        <div class="chart-open__menu-head">
          <strong>想把这段回答变成什么图？</strong>
          <span v-if="store.meta">
            {{ store.meta.price }} Credits / 次 · 生成失败自动退回
          </span>
          <span v-else class="chart-open__loading">正在读取价格…</span>
        </div>
        <p v-if="store.meta && !store.meta.enabled" class="chart-open__disabled" role="alert">
          AI 生图暂不可用：当前定价低于成本。
        </p>
        <button
          v-for="item in ordered"
          :key="item.value"
          type="button"
          role="menuitem"
          class="chart-open__option"
          :disabled="!store.enabled || isBusy(item.value)"
          :data-test="`ai-chart-kind-${item.value}`"
          @click="choose(item.value)"
        >
          <span class="chart-open__option-title">{{ item.label }}</span>
          <span v-if="isBusy(item.value)" class="chart-open__tag">正在生成</span>
          <span v-else-if="recommended.includes(item.value)" class="chart-open__tag">推荐</span>
          <span v-else class="chart-open__tag chart-open__tag--quiet">也可生成</span>
        </button>
        <p class="chart-open__foot">
          图与当前 AI 回答一起保存到你的账号，可在「学习 → 我的图表」反复查看。
        </p>
      </div>
    </Transition>
  </div>
</template>

<style scoped>
.chart-open {
  position: relative;
  display: flex;
  justify-content: flex-end;
  margin-top: 10px;
  pointer-events: auto;
}

.chart-open__button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 34px;
  padding: 4px 10px;
  border: 1px solid color-mix(in srgb, var(--c-accent) 34%, var(--c-border));
  border-radius: 999px;
  background: color-mix(in srgb, var(--c-accent) 9%, var(--c-bg-elev));
  color: var(--c-accent);
  font: inherit;
  font-size: var(--fs-xs);
  font-weight: 650;
  cursor: pointer;
  transition: background 180ms ease, transform 180ms ease;
}

.chart-open__button:hover {
  background: var(--c-accent-soft);
}

.chart-open__button:active {
  transform: translateY(1px);
}

.chart-open__button:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

.chart-open__button.is-busy {
  opacity: 0.78;
}

.chart-open__price {
  padding-left: 6px;
  border-left: 1px solid color-mix(in srgb, currentColor 22%, transparent);
  font-weight: 500;
  opacity: 0.82;
}

.chart-open__menu {
  position: absolute;
  right: 0;
  bottom: calc(100% + 8px);
  z-index: 30;
  display: flex;
  flex-direction: column;
  gap: 5px;
  width: min(308px, calc(100vw - 54px));
  padding: 10px;
  border: 1px solid var(--c-border);
  border-radius: 15px;
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-2);
  pointer-events: auto;
}

.chart-open__menu-head {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 3px 5px 5px;
}

.chart-open__menu-head strong {
  color: var(--c-text);
  font-size: var(--fs-sm);
}

.chart-open__menu-head span {
  color: var(--c-text-muted);
  font-size: 11.5px;
  line-height: 1.5;
}

.chart-open__option {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-height: 38px;
  padding: 6px 9px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  text-align: left;
  cursor: pointer;
}

.chart-open__option:hover:not(:disabled) {
  border-color: var(--c-border);
  background: var(--c-bg-hover);
}

.chart-open__option:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.chart-open__option-title {
  flex: 1;
}

.chart-open__tag {
  flex: none;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: 10.5px;
  font-weight: 650;
}

.chart-open__tag--quiet {
  background: var(--c-bg-sunken);
  color: var(--c-text-faint);
  font-weight: 500;
}

.chart-open__foot {
  margin: 3px 5px 0;
  color: var(--c-text-faint);
  font-size: 11.5px;
  line-height: 1.6;
}

.chart-open__disabled {
  margin: 2px 5px 4px;
  color: var(--c-danger);
  font-size: var(--fs-xs);
}

.chart-menu-enter-active,
.chart-menu-leave-active {
  transition: opacity 170ms ease, transform 190ms cubic-bezier(0.22, 1, 0.36, 1);
  transform-origin: bottom right;
}

.chart-menu-enter-from,
.chart-menu-leave-to {
  opacity: 0;
  transform: translateY(6px) scale(0.97);
}

@media (pointer: coarse) {
  .chart-open__button,
  .chart-open__option {
    min-height: 44px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .chart-open__button,
  .chart-menu-enter-active,
  .chart-menu-leave-active {
    transition: none;
  }
}
</style>
