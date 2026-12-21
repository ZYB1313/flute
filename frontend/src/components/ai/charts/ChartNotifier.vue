<script setup lang="ts">
import { watch } from "vue";
import { useRouter } from "vue-router";

import { useAuthStore } from "@/stores/auth";
import { useChartStore, type ChartNotice } from "@/stores/charts";

const store = useChartStore();
const auth = useAuthStore();
const router = useRouter();

function open(notice: ChartNotice): void {
  if (notice.status !== "success" || !notice.chartId) return;
  void router.push({ name: "chart-detail", params: { id: notice.chartId } });
  store.dismissNotice(notice.key);
}

watch(
  () => auth.user?.id,
  (id) => {
    if (!id) store.reset();
  },
);
</script>

<template>
  <div class="chart-notices" aria-live="polite" aria-atomic="false">
    <TransitionGroup name="chart-notice">
      <div
        v-for="notice in store.notices"
        :key="notice.key"
        class="chart-notice"
        :class="`chart-notice--${notice.status}`"
        :role="notice.status === 'error' ? 'alert' : 'status'"
        data-test="chart-notice"
      >
        <span class="chart-notice__icon" aria-hidden="true">
          <svg v-if="notice.status === 'generating'" viewBox="0 0 20 20" class="spin">
            <circle cx="10" cy="10" r="7" fill="none" stroke="currentColor" stroke-opacity=".22" stroke-width="2.2" />
            <path d="M10 3a7 7 0 0 1 7 7" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" />
          </svg>
          <svg v-else-if="notice.status === 'success'" viewBox="0 0 20 20">
            <path d="m4 10.5 4 4 8-9" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          <svg v-else viewBox="0 0 20 20">
            <path d="M10 5v6M10 14.5v.7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" />
          </svg>
        </span>
        <component
          :is="notice.status === 'success' ? 'button' : 'div'"
          class="chart-notice__body"
          :type="notice.status === 'success' ? 'button' : undefined"
          @click="open(notice)"
        >
          <span class="chart-notice__eyebrow">
            {{ notice.status === "generating" ? "AI 生图进行中" : notice.status === "success" ? "AI 生图完成" : "AI 生图未完成" }}
          </span>
          <strong class="chart-notice__title">{{ notice.title }}</strong>
          <span class="chart-notice__message">{{ notice.message }}</span>
        </component>
        <button
          type="button"
          class="chart-notice__close"
          :aria-label="notice.status === 'generating' ? '停止等待并关闭通知' : '关闭通知'"
          @click="store.dismissNotice(notice.key)"
        >
          ×
        </button>
      </div>
    </TransitionGroup>
  </div>
</template>

<style scoped>
.chart-notices {
  position: fixed;
  top: calc(var(--h-header) + 12px);
  right: 18px;
  z-index: 96;
  display: flex;
  flex-direction: column;
  gap: 10px;
  width: min(360px, calc(100vw - 24px));
  pointer-events: none;
}

.chart-notice {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px 10px 12px 13px;
  border: 1px solid var(--c-border);
  border-radius: 16px;
  background: color-mix(in srgb, var(--c-bg-elev) 94%, transparent);
  box-shadow: var(--shadow-2);
  backdrop-filter: blur(18px) saturate(1.3);
  pointer-events: auto;
  animation: chart-notice-in 260ms cubic-bezier(0.22, 1, 0.36, 1) both;
}

.chart-notice--success {
  border-color: color-mix(in srgb, var(--c-accent) 40%, var(--c-border));
}

.chart-notice--error {
  border-color: color-mix(in srgb, var(--c-danger) 36%, var(--c-border));
}

.chart-notice__icon {
  display: grid;
  place-items: center;
  flex: none;
  width: 28px;
  height: 28px;
  border-radius: 10px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
}

.chart-notice--error .chart-notice__icon {
  background: color-mix(in srgb, var(--c-danger) 12%, transparent);
  color: var(--c-danger);
}

.chart-notice__icon svg {
  width: 18px;
  height: 18px;
}

.chart-notice__icon .spin {
  animation: chart-notice-spin 900ms linear infinite;
}

.chart-notice__body {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
}

button.chart-notice__body {
  cursor: pointer;
}

button.chart-notice__body:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 3px;
  border-radius: 6px;
}

.chart-notice__eyebrow {
  color: var(--c-text-muted);
  font-size: 11px;
  font-weight: 650;
  letter-spacing: 0.04em;
}

.chart-notice--success .chart-notice__eyebrow {
  color: var(--c-accent);
}

.chart-notice--error .chart-notice__eyebrow {
  color: var(--c-danger);
}

.chart-notice__title {
  overflow: hidden;
  color: var(--c-text);
  font-size: var(--fs-sm);
  font-weight: 650;
  line-height: 1.45;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chart-notice__message {
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.chart-notice__close {
  flex: none;
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--c-text-faint);
  font: inherit;
  font-size: 19px;
  line-height: 1;
  cursor: pointer;
}

.chart-notice__close:hover {
  background: var(--c-bg-hover);
  color: var(--c-text);
}

.chart-notice-enter-active,
.chart-notice-leave-active {
  transition: opacity 190ms ease, transform 230ms cubic-bezier(0.22, 1, 0.36, 1);
}

.chart-notice-enter-from,
.chart-notice-leave-to {
  opacity: 0;
  transform: translateX(18px) scale(0.97);
}

@keyframes chart-notice-in {
  from {
    opacity: 0;
    transform: translateY(-8px) scale(0.97);
  }
}

@keyframes chart-notice-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (max-width: 640px) {
  .chart-notices {
    top: calc(var(--h-header) + 8px);
    right: 12px;
    left: 12px;
    width: auto;
  }
  .chart-notice__close {
    width: 40px;
    height: 40px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .chart-notice,
  .chart-notice__icon .spin {
    animation: none;
  }
  .chart-notice-enter-active,
  .chart-notice-leave-active {
    transition: none;
  }
}
</style>
