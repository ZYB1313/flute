<script setup lang="ts">
import { NButton, NSpin } from "naive-ui";
import { onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

import { fetchChart, type ChartData } from "@/api/charts";
import { toApiError } from "@/api/client";
import AiChartRenderer from "@/components/ai/charts/AiChartRenderer.vue";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";

const props = defineProps<{ id: string }>();
const router = useRouter();
const chart = ref<ChartData | null>(null);
const loading = ref(true);
const error = ref<string | null>(null);

function formatDate(value: string | null): string {
  if (!value) return "日期未知";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "日期未知";
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "long",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function back(): void {
  void router.push({ name: "charts" });
}

async function load(): Promise<void> {
  loading.value = true;
  error.value = null;
  try {
    chart.value = await fetchChart(props.id);
  } catch (err) {
    error.value = toApiError(err).message;
    chart.value = null;
  } finally {
    loading.value = false;
  }
}

watch(
  () => props.id,
  () => void load(),
);
onMounted(() => void load());
</script>

<template>
  <section class="chart-detail">
    <div class="chart-detail__inner">
      <button type="button" class="chart-detail__back" @click="back">
        <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
          <path d="M10 3 5 8l5 5" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
        返回我的图表
      </button>

      <div v-if="loading" class="chart-detail__state" role="status">
        <NSpin size="small" />
        <span>正在打开图解…</span>
      </div>

      <div v-else-if="error || !chart" class="chart-detail__state" role="alert">
        <p>{{ error ?? "图表不存在" }}</p>
        <NButton size="small" secondary @click="load">重新加载</NButton>
        <NButton size="small" text @click="back">回到我的图表</NButton>
      </div>

      <template v-else>
        <header class="chart-detail__head">
          <span class="chart-detail__kind">{{ chart.kind_label }}</span>
          <h1>{{ chart.title }}</h1>
          <p>
            <span>生成于 {{ formatDate(chart.created_at) }}</span>
            <span aria-hidden="true">·</span>
            <span>已保存到当前账号，可反复交互查看</span>
          </p>
        </header>

        <div class="chart-detail__stage">
          <AiChartRenderer :kind="chart.kind" :spec="chart.spec" embedded />
        </div>

        <div class="chart-detail__answer">
          <div class="chart-detail__answer-head">
            <span class="chart-detail__answer-mark" aria-hidden="true">AI</span>
            <div>
              <h2>生成这张图时的文字回答</h2>
              <p>图解与回答一起保存在你的账号里，二者的对应关系不会随新对话改变。</p>
            </div>
          </div>
          <details v-if="chart.question" class="chart-detail__question">
            <summary>当时的问题</summary>
            <p>{{ chart.question }}</p>
          </details>
          <div class="chart-detail__answer-body">
            <AiMarkdown :text="chart.answer_markdown" />
          </div>
        </div>
      </template>
    </div>
  </section>
</template>

<style scoped>
.chart-detail {
  width: 100%;
  height: 100%;
  min-height: 0;
  padding: clamp(14px, 2.4vw, 24px) clamp(12px, 2.4vw, 24px) 40px;
  overflow-x: clip;
  overflow-y: auto;
  overscroll-behavior: contain;
  -webkit-overflow-scrolling: touch;
}

.chart-detail__inner {
  width: min(100%, 940px);
  margin: 0 auto;
}

.chart-detail__back {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 36px;
  margin-bottom: 14px;
  padding: 4px 9px 4px 5px;
  border: 0;
  border-radius: 9px;
  background: transparent;
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.chart-detail__back:hover {
  background: var(--c-bg-hover);
  color: var(--c-text);
}

.chart-detail__state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  min-height: 260px;
  border: 1px dashed var(--c-border);
  border-radius: 18px;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.chart-detail__state p {
  margin: 0;
}

.chart-detail__head {
  margin-bottom: 12px;
}

.chart-detail__kind {
  display: inline-flex;
  align-items: center;
  min-height: 24px;
  padding: 2px 10px;
  border: 1px solid color-mix(in srgb, var(--c-accent) 30%, transparent);
  border-radius: 999px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: var(--fs-xs);
  font-weight: 650;
  letter-spacing: 0.04em;
}

.chart-detail__head h1 {
  margin: 7px 0 4px;
  color: var(--c-text);
  font-size: clamp(21px, 2.8vw, 30px);
  line-height: 1.28;
  letter-spacing: -0.025em;
  overflow-wrap: anywhere;
}

.chart-detail__head p {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.6;
}

.chart-detail__stage {
  padding: clamp(8px, 1.6vw, 14px);
  border: 1px solid var(--c-border);
  border-radius: 18px;
  background:
    radial-gradient(circle at 88% 12%, color-mix(in srgb, var(--c-accent) 8%, transparent), transparent 38%),
    var(--c-bg-elev);
  box-shadow: 0 7px 22px rgb(20 31 52 / 7%);
}

.chart-detail__stage :deep(.aic) {
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
}

.chart-detail__stage :deep(.aic__head) {
  padding: 2px 3px 2px;
}

.chart-detail__stage :deep(.aic__title) {
  font-size: clamp(18px, 2.8vw, 25px);
}

.chart-detail__stage :deep(.aic__body) {
  margin-top: 4px;
}

.chart-detail__stage :deep(.fp__svg),
.chart-detail__stage :deep(.geo__svg) {
  max-height: 360px;
}

.chart-detail__stage :deep(.cm__svg) {
  max-height: 300px;
}

.chart-detail__stage :deep(.aic__embedded-summary) {
  margin: 0 2px 8px;
  font-size: var(--fs-xs);
  line-height: 1.6;
}

.chart-detail__answer {
  margin-top: 16px;
  padding: clamp(14px, 2.4vw, 20px);
  border: 1px solid var(--nm-edge);
  border-radius: 16px;
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}

.chart-detail__answer-head {
  display: flex;
  align-items: flex-start;
  gap: 11px;
}

.chart-detail__answer-mark {
  display: grid;
  place-items: center;
  flex: none;
  width: 36px;
  height: 36px;
  border-radius: 12px;
  background: var(--c-accent);
  color: #fff;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.03em;
}

.chart-detail__answer h2 {
  margin: 0;
  color: var(--c-text);
  font-size: 17px;
  line-height: 1.45;
}

.chart-detail__answer-head p {
  margin: 3px 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.6;
}

.chart-detail__question {
  margin: 14px 0 0 47px;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.chart-detail__question summary {
  width: fit-content;
  cursor: pointer;
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
}

.chart-detail__question p {
  margin: 7px 0 0;
  padding: 9px 11px;
  border-radius: 10px;
  background: var(--c-bg-sunken);
  line-height: 1.7;
  white-space: pre-wrap;
  box-shadow: var(--nm-inset-sm);
}

.chart-detail__answer-body {
  margin-top: 16px;
  padding-top: 15px;
  border-top: 1px solid var(--c-border);
  color: var(--c-text);
  font-size: var(--fs-base);
  line-height: 1.8;
}

.chart-detail__answer-body :deep(.ai-md) {
  line-height: 1.8;
}

@media (max-width: 640px) {
  .chart-detail__stage {
    padding: 7px;
    border-radius: 16px;
  }
  .chart-detail__question {
    margin-left: 0;
  }
}
</style>
