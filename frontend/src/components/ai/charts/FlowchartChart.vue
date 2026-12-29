<script setup lang="ts">
import { computed, ref, useId, watch } from "vue";

import type { FlowchartSpec } from "@/api/charts";

const props = defineProps<{ spec: FlowchartSpec; mini?: boolean }>();

const steps = computed(() => props.spec.steps ?? []);
const stepCount = computed(() => steps.value.length);

/** Zero-based index of the step whose detail is open. */
const current = ref(0);
const activeStep = computed(() => steps.value[current.value] ?? null);
const hasTip = computed(() => Boolean(activeStep.value?.tip?.trim()));
const isFirst = computed(() => current.value <= 0);
const isLast = computed(() => current.value >= stepCount.value - 1);

const panelId = `fc-panel-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;

const stepsLabel = computed(() => {
  const title = props.spec.title?.trim();
  return `${title || "分步流程"}的步骤`;
});

const miniLabel = computed(() => {
  const title = props.spec.title?.trim();
  const titles = steps.value.map((step, index) => `${index + 1}. ${step.title || "未命名步骤"}`);
  return `${title || "分步流程"}：流程概览，共 ${stepCount.value} 步。${titles.join("；")}`;
});

watch(
  () => props.spec,
  () => {
    current.value = 0;
  },
);

watch(stepCount, (count) => {
  if (current.value > count - 1) current.value = Math.max(0, count - 1);
});

function go(index: number): void {
  if (props.mini) return;
  if (index < 0 || index >= stepCount.value) return;
  if (index === current.value) return;
  current.value = index;
}
</script>

<template>
  <div class="fc" :class="{ 'fc--mini': mini }">
    <!-- Read-only overview for thumbnails: two compact columns, every step numbered. -->
    <div v-if="mini" class="fc-overview" role="img" :aria-label="miniLabel">
      <span v-for="(step, index) in steps" :key="index" class="fc-overview__item">
        <span class="fc-overview__num" aria-hidden="true">{{ index + 1 }}</span>
        <span class="fc-overview__title" aria-hidden="true">{{ step.title || `第 ${index + 1} 步` }}</span>
        <svg
          v-if="index < stepCount - 1"
          class="fc-overview__arrow"
          viewBox="0 0 10 10"
          width="10"
          height="10"
          fill="none"
          aria-hidden="true"
        >
          <path
            d="M3.5 2 6.5 5l-3 3"
            stroke="currentColor"
            stroke-width="1.6"
            stroke-linecap="round"
            stroke-linejoin="round"
          />
        </svg>
      </span>
    </div>

    <template v-else-if="activeStep">
      <ol class="fc__steps" role="list" :aria-label="stepsLabel">
        <li
          v-for="(step, index) in steps"
          :key="index"
          class="fc__step"
          :class="{ 'is-current': current === index, 'is-done': index < current }"
        >
          <button
            type="button"
            class="fc__stepbtn"
            data-test="fc-step"
            :aria-current="current === index ? 'step' : undefined"
            :aria-label="`第 ${index + 1} 步，共 ${stepCount} 步：${step.title || '未命名步骤'}`"
            :aria-controls="panelId"
            @click="go(index)"
          >
            <span class="fc__node" aria-hidden="true">{{ index + 1 }}</span>
            <span class="fc__steptitle">{{ step.title || `第 ${index + 1} 步` }}</span>
          </button>
        </li>
      </ol>

      <div
        :id="panelId"
        class="fc__panel"
        data-test="fc-panel"
        role="region"
        :aria-label="`步骤详情：${activeStep.title || `第 ${current + 1} 步`}`"
        aria-live="polite"
        aria-atomic="true"
      >
        <div :key="current" class="fc__panel-body">
          <div class="fc__panel-head">
            <span class="fc__badge">第 {{ current + 1 }} 步 / 共 {{ stepCount }} 步</span>
            <h4 class="fc__panel-title">{{ activeStep.title || `第 ${current + 1} 步` }}</h4>
          </div>
          <p v-if="activeStep.detail" class="fc__detail">{{ activeStep.detail }}</p>
          <div v-if="hasTip" class="fc__tip">
            <svg
              class="fc__tip-icon"
              viewBox="0 0 16 16"
              width="15"
              height="15"
              fill="none"
              aria-hidden="true"
            >
              <path
                d="M8 1.6a4.3 4.3 0 0 0-2.6 7.7c.4.3.7.9.7 1.4v.3h3.8v-.3c0-.5.3-1.1.7-1.4A4.3 4.3 0 0 0 8 1.6Z"
                stroke="currentColor"
                stroke-width="1.3"
                stroke-linejoin="round"
              />
              <path
                d="M6.4 13h3.2M7.1 14.8h1.8"
                stroke="currentColor"
                stroke-width="1.3"
                stroke-linecap="round"
              />
            </svg>
            <div class="fc__tip-body">
              <strong class="fc__tip-label">小提示</strong>
              <p>{{ activeStep.tip }}</p>
            </div>
          </div>
        </div>
      </div>

      <div class="fc__controls">
        <button
          type="button"
          class="fc__nav"
          data-test="fc-prev"
          :disabled="isFirst"
          aria-label="上一步"
          @click="go(current - 1)"
        >
          <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
            <path
              d="M10 3 5 8l5 5"
              stroke="currentColor"
              stroke-width="1.8"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
          <span aria-hidden="true">上一步</span>
        </button>
        <span class="fc__count" aria-hidden="true">{{ current + 1 }} / {{ stepCount }}</span>
        <button
          type="button"
          class="fc__nav fc__nav--primary"
          data-test="fc-next"
          :disabled="isLast"
          aria-label="下一步"
          @click="go(current + 1)"
        >
          <span aria-hidden="true">下一步</span>
          <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
            <path
              d="m6 3 5 5-5 5"
              stroke="currentColor"
              stroke-width="1.8"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
        </button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.fc {
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
  container-type: inline-size;
}

.fc *,
.fc *::before,
.fc *::after {
  box-sizing: border-box;
}

/* ---------- steps: vertical timeline by default ---------- */

.fc__steps {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.fc__step {
  position: relative;
  min-width: 0;
}

/* Connector runs from this node's bottom edge to the next node's top edge. */
.fc__step:not(:last-child)::after {
  content: "";
  position: absolute;
  left: 22px;
  top: 36px;
  width: 2px;
  height: calc(100% - 28px);
  border-radius: 1px;
  background: var(--c-border-strong);
  transition: background-color var(--t-fast);
}

.fc__step.is-done:not(:last-child)::after {
  background: var(--c-accent);
}

.fc__stepbtn {
  position: relative;
  z-index: 1;
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  margin: 0;
  padding: 6px 10px 6px 8px;
  border: 1px solid transparent;
  border-radius: var(--r-lg);
  background: transparent;
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
  line-height: 1.45;
  text-align: left;
  cursor: pointer;
  transition:
    background-color var(--t-fast),
    border-color var(--t-fast),
    color var(--t-fast);
}

.fc__stepbtn:hover {
  background: var(--c-bg-hover);
  color: var(--c-text);
}

.fc__stepbtn:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

.fc__step.is-done .fc__stepbtn {
  color: var(--c-text);
}

.fc__step.is-current .fc__stepbtn {
  border-color: color-mix(in srgb, var(--c-accent) 32%, var(--c-border));
  background: var(--c-accent-soft);
  color: var(--c-text);
}

.fc__node {
  position: relative;
  z-index: 1;
  display: grid;
  place-items: center;
  flex: none;
  width: 30px;
  height: 30px;
  border: 1.5px solid var(--c-border-strong);
  border-radius: 50%;
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  font-weight: 700;
  line-height: 1;
  font-variant-numeric: tabular-nums;
  transition:
    background-color var(--t-fast),
    border-color var(--t-fast),
    color var(--t-fast),
    box-shadow var(--t-fast);
}

.fc__step.is-done .fc__node {
  border-color: color-mix(in srgb, var(--c-accent) 45%, var(--c-border));
  background: var(--c-accent-soft);
  color: var(--c-accent-hover);
}

.fc__step.is-current .fc__node {
  border-color: var(--c-accent);
  background: var(--c-accent);
  color: var(--c-text-inverse);
  box-shadow: 0 0 0 4px color-mix(in srgb, var(--c-accent) 16%, transparent);
}

.fc__steptitle {
  min-width: 0;
  font-weight: 600;
  overflow-wrap: anywhere;
}

.fc__step.is-current .fc__steptitle {
  font-weight: 700;
}

/* ---------- current step detail ---------- */

.fc__panel {
  margin-top: var(--sp-4);
  padding: var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background:
    radial-gradient(
      circle at 100% 0%,
      color-mix(in srgb, var(--c-accent) 9%, transparent),
      transparent 48%
    ),
    var(--c-bg-sunken);
}

.fc__panel-body {
  animation: fc-rise var(--t-base) both;
}

@keyframes fc-rise {
  from {
    opacity: 0;
    transform: translateY(4px);
  }

  to {
    opacity: 1;
    transform: translateY(0);
  }
}

.fc__panel-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1) var(--sp-2);
}

.fc__badge {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--c-accent-soft);
  color: var(--c-accent-hover);
  font-size: var(--fs-xs);
  font-weight: 650;
  line-height: 1.4;
  white-space: nowrap;
}

.fc__panel-title {
  flex: 1 1 auto;
  min-width: 0;
  margin: 0;
  color: var(--c-text);
  font-size: clamp(var(--fs-base), 2.1cqi, var(--fs-lg));
  font-weight: 680;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.fc__detail {
  margin: var(--sp-3) 0 0;
  color: var(--c-text);
  font-size: clamp(var(--fs-sm), 1.55cqi, var(--fs-base));
  line-height: 1.74;
  white-space: pre-line;
  overflow-wrap: anywhere;
}

.fc__tip {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-2);
  margin-top: var(--sp-3);
  padding: 9px var(--sp-3);
  border-left: 2px solid var(--co-hint-edge);
  border-radius: 0 var(--r-md) var(--r-md) 0;
  background: var(--co-hint-bg);
}

.fc__tip-icon {
  flex: none;
  margin-top: 3px;
  color: var(--co-hint-title);
}

.fc__tip-body {
  min-width: 0;
}

.fc__tip-label {
  display: block;
  color: var(--co-hint-title);
  font-size: var(--fs-xs);
  font-weight: 700;
  line-height: 1.5;
  letter-spacing: 0.02em;
}

.fc__tip-body p {
  margin: 2px 0 0;
  color: var(--c-text);
  font-size: var(--fs-sm);
  line-height: 1.68;
  white-space: pre-line;
  overflow-wrap: anywhere;
}

/* ---------- previous / next ---------- */

.fc__controls {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-top: var(--sp-3);
}

.fc__nav {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-height: 34px;
  margin: 0;
  padding: 6px var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  font-weight: 620;
  line-height: 1.4;
  white-space: nowrap;
  cursor: pointer;
  transition:
    background-color var(--t-fast),
    border-color var(--t-fast),
    color var(--t-fast),
    opacity var(--t-fast);
  box-shadow: var(--nm-raised);
}

.fc__nav:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--c-accent) 40%, var(--c-border-strong));
  background: var(--c-bg-hover);
  color: var(--c-accent-hover);
}

.fc__nav:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

.fc__nav:disabled {
  opacity: 0.42;
  cursor: not-allowed;
}

.fc__nav--primary {
  border-color: var(--c-accent);
  background: var(--c-accent);
  color: var(--c-text-inverse);
}

.fc__nav--primary:hover:not(:disabled) {
  border-color: var(--c-accent-hover);
  background: var(--c-accent-hover);
  color: var(--c-text-inverse);
}

.fc__nav svg {
  flex: none;
}

.fc__count {
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* ---------- wide detail page: horizontal step rail, detail card below ---------- */

@container (min-width: 560px) {
  .fc__steps {
    flex-direction: row;
    align-items: flex-start;
    gap: 0;
  }

  .fc__step {
    flex: 1 1 0;
  }

  .fc__step:not(:last-child)::after {
    left: calc(50% + 20px);
    top: 14px;
    width: calc(100% - 40px);
    height: 2px;
  }

  .fc__stepbtn {
    flex-direction: column;
    align-items: center;
    gap: var(--sp-2);
    padding: 0 4px 4px;
    border: 0;
    border-radius: var(--r-md);
    background: transparent;
    text-align: center;
  }

  .fc__stepbtn:hover {
    background: transparent;
  }

  .fc__step.is-current .fc__stepbtn {
    border-color: transparent;
    background: transparent;
  }

  .fc__steptitle {
    font-size: clamp(var(--fs-xs), 1.5cqi, var(--fs-sm));
    line-height: 1.5;
  }

  .fc__stepbtn:hover .fc__steptitle {
    color: var(--c-accent-hover);
  }

  .fc__step.is-current .fc__stepbtn:hover .fc__steptitle {
    color: var(--c-accent-hover);
  }

  .fc__step:not(.is-current) .fc__stepbtn:hover .fc__node {
    border-color: var(--c-accent);
    color: var(--c-accent-hover);
  }

  .fc__panel {
    margin-top: var(--sp-5);
    padding: var(--sp-4) var(--sp-5);
  }

  .fc__detail {
    margin-top: var(--sp-3);
  }

  .fc__controls {
    margin-top: var(--sp-4);
  }

  .fc__nav {
    min-height: 36px;
    padding: 7px var(--sp-4);
  }
}

/* ---------- mini preview: compact numbered overview, no controls ---------- */

.fc--mini {
  user-select: none;
  pointer-events: none;
}

/* Up to 7 steps occupy 4 rows (~114px), leaving room inside a 160px thumbnail. */
.fc-overview {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px 8px;
  width: 100%;
}

.fc-overview__item {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  padding: 2px 6px 2px 3px;
  overflow: hidden;
  border: 1px solid var(--nm-edge);
  border-radius: 999px;
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-size: var(--fs-xs);
  line-height: 1.35;
  box-shadow: var(--nm-raised);
}

.fc-overview__num {
  display: grid;
  place-items: center;
  flex: none;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--c-accent-soft);
  color: var(--c-accent-hover);
  font-size: var(--fs-xs);
  font-weight: 700;
  line-height: 1;
  font-variant-numeric: tabular-nums;
}

.fc-overview__title {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  font-weight: 600;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.fc-overview__arrow {
  flex: none;
  color: var(--c-text-faint);
}

@media (prefers-reduced-motion: reduce) {
  .fc__stepbtn,
  .fc__node,
  .fc__step:not(:last-child)::after,
  .fc__nav {
    transition: none;
  }

  .fc__panel-body {
    animation: none;
  }
}
</style>
