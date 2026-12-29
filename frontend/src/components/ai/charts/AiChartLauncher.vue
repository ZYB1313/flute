<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

import { chartSourceKey, useChartStore } from "@/stores/charts";
import { proposeChart } from "@/utils/chartSuggestion";

const props = withDefaults(
  defineProps<{ question: string; answer: string; streaming?: boolean }>(),
  { streaming: false },
);
const store = useChartStore();
const open = ref(false);
const root = ref<HTMLElement | null>(null);

const proposal = computed(() => proposeChart(props.question, props.answer));
const canOpen = computed(() => proposal.value !== null && !props.streaming);
const busy = computed(() => {
  const current = proposal.value;
  return current
    ? store.isGenerating(chartSourceKey(current.kind, props.question, props.answer))
    : false;
});
const trial = computed(() => store.meta?.trial ?? null);
const trialExhausted = computed(() => trial.value !== null && trial.value.remaining <= 0);
const canConfirm = computed(
  () => canOpen.value && store.enabled && !trialExhausted.value && !busy.value,
);
const priceText = computed(() =>
  store.meta ? `${store.meta.price} Credits / 次` : "查看价格",
);
const trialText = computed(() => {
  const value = trial.value;
  return value ? `试用体验剩余 ${value.remaining}/${value.limit} 次` : "";
});

function toggle(): void {
  if (!canOpen.value) return;
  if (open.value) {
    open.value = false;
    return;
  }
  open.value = true;
  // Quota can change elsewhere (another tab, another answer); refresh on open.
  void store.loadMeta(true);
}

function close(): void {
  open.value = false;
}

function confirm(): void {
  const current = proposal.value;
  if (!current || !canConfirm.value) return;
  open.value = false;
  void store.generate({ kind: current.kind, question: props.question, answer: props.answer });
}

function onDocPointer(event: Event): void {
  if (!open.value) return;
  if (root.value && !root.value.contains(event.target as Node)) close();
}

function onKey(event: KeyboardEvent): void {
  if (event.key === "Escape") close();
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

watch([() => props.streaming, proposal], ([streaming, current]) => {
  if (streaming || !current) close();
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
      aria-haspopup="dialog"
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
      <span v-if="!busy" class="chart-open__button-price">{{ priceText }}</span>
    </button>

    <Transition name="chart-menu">
      <div
        v-if="open && proposal"
        class="chart-open__card"
        role="dialog"
        aria-label="确认生成互动图解"
      >
        <div class="chart-open__head">
          <span class="chart-open__eyebrow">根据这段回答自动建议</span>
          <strong class="chart-open__title">{{ proposal.label }}</strong>
        </div>
        <p class="chart-open__reason">{{ proposal.reason }}</p>
        <div class="chart-open__facts">
          <span v-if="store.meta" class="chart-open__price">
            {{ store.meta.price }} Credits / 次
          </span>
          <span v-else-if="store.metaLoading" class="chart-open__loading">
            正在读取价格与剩余次数…
          </span>
          <span v-if="trial" class="chart-open__trial" :class="{ 'is-empty': trialExhausted }">
            {{ trialText }}
          </span>
        </div>
        <p v-if="store.meta && !store.meta.enabled" class="chart-open__disabled" role="alert">
          AI 生图暂不可用：当前定价低于成本。
        </p>
        <p v-else-if="trialExhausted" class="chart-open__disabled" role="alert">
          体验次数已用完，激活后可解锁更多生图次数。
        </p>
        <p v-else-if="!store.meta && !store.metaLoading" class="chart-open__disabled" role="alert">
          暂时无法读取价格与剩余次数，请稍后再试。
        </p>
        <p v-else-if="store.meta" class="chart-open__policy">
          会自动换用更通用的图解形式重试；生成失败自动退回 Credits，且不占体验次数
        </p>
        <div class="chart-open__actions">
          <button
            type="button"
            class="chart-open__cancel"
            data-test="ai-chart-cancel"
            @click="close"
          >
            取消
          </button>
          <button
            type="button"
            class="chart-open__confirm"
            data-test="ai-chart-confirm"
            :disabled="!canConfirm"
            @click="confirm"
          >
            {{ busy ? "正在生图…" : "确认生成" }}
          </button>
        </div>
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

.chart-open__button-price {
  padding-left: 6px;
  border-left: 1px solid color-mix(in srgb, currentColor 22%, transparent);
  font-weight: 500;
  opacity: 0.82;
}

.chart-open__card {
  position: absolute;
  right: 0;
  bottom: calc(100% + 8px);
  z-index: 30;
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: min(340px, calc(100vw - 54px));
  padding: 14px;
  border: 1px solid var(--nm-edge);
  border-radius: 16px;
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-2);
  pointer-events: auto;
}

.chart-open__head {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.chart-open__eyebrow {
  color: var(--c-text-muted);
  font-size: 11px;
  font-weight: 650;
  letter-spacing: 0.03em;
}

.chart-open__title {
  color: var(--c-text);
  font-size: var(--fs-sm);
}

.chart-open__reason {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.65;
}

.chart-open__facts {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.chart-open__price,
.chart-open__trial {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font-size: 11.5px;
  font-weight: 600;
  box-shadow: var(--nm-inset-sm);
}

.chart-open__trial {
  background: var(--c-accent-soft);
  color: var(--c-accent);
}

.chart-open__trial.is-empty {
  background: color-mix(in srgb, var(--c-danger) 12%, transparent);
  color: var(--c-danger);
}

.chart-open__policy {
  margin: 0;
  color: var(--c-text-faint);
  font-size: 11.5px;
  line-height: 1.5;
}

.chart-open__disabled {
  margin: 0;
  color: var(--c-danger);
  font-size: var(--fs-xs);
  line-height: 1.55;
}

.chart-open__loading {
  color: var(--c-text-muted);
  font-size: 11.5px;
}

.chart-open__actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 2px;
}

.chart-open__cancel,
.chart-open__confirm {
  min-height: 36px;
  padding: 6px 12px;
  border-radius: 10px;
  font: inherit;
  font-size: var(--fs-xs);
  font-weight: 650;
  cursor: pointer;
  transition: background 160ms ease;
}

.chart-open__cancel {
  border: 1px solid var(--c-border);
  background: transparent;
  color: var(--c-text-muted);
}

.chart-open__cancel:hover {
  background: var(--c-bg-hover);
  color: var(--c-text);
}

.chart-open__confirm {
  border: 1px solid var(--c-accent);
  background: var(--c-accent);
  color: var(--c-on-accent, #fff);
}

.chart-open__confirm:hover:not(:disabled) {
  border-color: var(--c-accent-hover);
  background: var(--c-accent-hover);
}

.chart-open__confirm:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.chart-open__cancel:focus-visible,
.chart-open__confirm:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

.chart-open__foot {
  margin: 0;
  color: var(--c-text-faint);
  font-size: 11.5px;
  line-height: 1.6;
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
  .chart-open__cancel,
  .chart-open__confirm {
    min-height: 44px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .chart-open__button,
  .chart-open__cancel,
  .chart-open__confirm,
  .chart-menu-enter-active,
  .chart-menu-leave-active {
    transition: none;
  }
}
</style>
