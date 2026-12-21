<script setup lang="ts">
import { NButton, NSpin } from "naive-ui";
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import { fetchMyCharts, type ChartData } from "@/api/charts";
import { toApiError } from "@/api/client";
import AiChartRenderer from "@/components/ai/charts/AiChartRenderer.vue";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";

const router = useRouter();
const charts = ref<ChartData[]>([]);
const loading = ref(true);
const error = ref<string | null>(null);
const expanded = ref<Set<string>>(new Set());

function formatDate(value: string | null): string {
  if (!value) return "日期未知";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "日期未知";
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "short",
    day: "numeric",
  }).format(date);
}

function preview(text: string): string {
  const clean = text
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/[#>*_`~[\]]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  return clean.length > 210 ? `${clean.slice(0, 210)}…` : clean;
}

function toggleReply(id: string): void {
  const next = new Set(expanded.value);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  expanded.value = next;
}

function openChart(id: string): void {
  void router.push({ name: "chart-detail", params: { id } });
}

function goRead(): void {
  void router.push({ name: "home" });
}

async function load(): Promise<void> {
  loading.value = true;
  error.value = null;
  try {
    charts.value = await fetchMyCharts(30);
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

onMounted(() => void load());
</script>

<template>
  <section class="mycharts">
    <div class="mycharts__inner">
      <header class="mycharts__head">
        <div>
          <p class="mycharts__eyebrow">学习 · 我的图表</p>
          <h1 class="mycharts__title">我的图表</h1>
          <p class="mycharts__sub">
            每次生图都会把交互图解与当时的 AI 回答一起存进当前账号，只有你能看到。
          </p>
        </div>
        <div v-if="!loading && !error" class="mycharts__count" aria-label="已保存图表数量">
          <strong>{{ charts.length }}</strong>
          <span>张已保存</span>
        </div>
      </header>

      <div v-if="loading" class="mycharts__loading" role="status">
        <NSpin size="small" />
        <span>正在加载你的图表…</span>
      </div>

      <div v-else-if="error" class="mycharts__state" role="alert">
        <p>{{ error }}</p>
        <NButton size="small" secondary @click="load">重新加载</NButton>
      </div>

      <div v-else-if="!charts.length" class="mycharts__empty">
        <span class="mycharts__empty-art" aria-hidden="true">
          <svg viewBox="0 0 120 84" fill="none">
            <rect x="8" y="12" width="66" height="46" rx="12" stroke="currentColor" stroke-width="2" />
            <path d="M24 45c8-22 14 4 22-15 5-11 10 8 15-1" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" />
            <circle cx="78" cy="45" r="15" fill="var(--c-accent-soft)" stroke="currentColor" stroke-width="2" />
            <path d="M91 59 108 76" stroke="currentColor" stroke-width="4" stroke-linecap="round" />
            <path d="M21 24h24" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" opacity=".5" />
          </svg>
        </span>
        <h2>还没有保存的图表</h2>
        <p>在 AI 问答里遇到适合图解的讲解，点回答下方的「生图演示」。</p>
        <NButton type="primary" size="small" @click="goRead">去阅读和提问</NButton>
      </div>

      <div v-else class="mycharts__grid">
        <article
          v-for="chart in charts"
          :key="chart.id"
          class="chart-card"
          data-test="chart-card"
        >
          <div class="chart-card__thumb">
            <AiChartRenderer :kind="chart.kind" :spec="chart.spec" mini />
            <button
              type="button"
              class="chart-card__hit"
              :aria-label="`打开交互图解：${chart.title}`"
              @click="openChart(chart.id)"
            />
          </div>
          <div class="chart-card__main">
            <div class="chart-card__meta">
              <span class="chart-card__kind">{{ chart.kind_label }}</span>
              <time :datetime="chart.created_at ?? undefined">{{ formatDate(chart.created_at) }}</time>
            </div>
            <button type="button" class="chart-card__title" @click="openChart(chart.id)">
              {{ chart.title }}
            </button>
            <div class="chart-card__reply">
              <span class="chart-card__reply-label">生成这张图时的 AI 回答</span>
              <AiMarkdown v-if="expanded.has(chart.id)" :text="chart.answer_markdown" />
              <p v-else class="chart-card__preview">{{ preview(chart.answer_markdown) }}</p>
              <button
                type="button"
                class="chart-card__more"
                :aria-expanded="expanded.has(chart.id)"
                @click="toggleReply(chart.id)"
              >
                {{ expanded.has(chart.id) ? "收起回答" : "展开完整回答" }}
              </button>
            </div>
            <div class="chart-card__actions">
              <NButton size="small" type="primary" secondary @click="openChart(chart.id)">
                查看互动图解
              </NButton>
            </div>
          </div>
        </article>
      </div>
    </div>
  </section>
</template>

<style scoped>
.mycharts {
  width: 100%;
  min-height: 100%;
  padding: clamp(18px, 3vw, 38px) clamp(14px, 3vw, 34px) 56px;
  overflow-x: clip;
}

.mycharts__inner {
  width: min(100%, 1180px);
  margin: 0 auto;
}

.mycharts__head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 20px;
  margin-bottom: 24px;
}

.mycharts__eyebrow {
  margin: 0 0 8px;
  color: var(--c-accent);
  font-size: var(--fs-xs);
  font-weight: 650;
  letter-spacing: 0.06em;
}

.mycharts__title {
  margin: 0;
  color: var(--c-text);
  font-size: clamp(25px, 3.1vw, 38px);
  line-height: 1.2;
  letter-spacing: -0.025em;
}

.mycharts__sub {
  max-width: 640px;
  margin: 10px 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.75;
}

.mycharts__count {
  display: flex;
  align-items: baseline;
  gap: 5px;
  flex: none;
  padding: 9px 13px;
  border: 1px solid var(--c-border);
  border-radius: 12px;
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
}

.mycharts__count strong {
  color: var(--c-text);
  font-size: 20px;
}

.mycharts__loading,
.mycharts__state {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  min-height: 220px;
  border: 1px dashed var(--c-border);
  border-radius: 18px;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.mycharts__state {
  flex-direction: column;
}

.mycharts__empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: clamp(32px, 8vw, 72px) 20px;
  border: 1px dashed color-mix(in srgb, var(--c-accent) 26%, var(--c-border));
  border-radius: 22px;
  background:
    radial-gradient(circle at 50% 30%, color-mix(in srgb, var(--c-accent) 9%, transparent), transparent 54%),
    var(--c-bg-elev);
  text-align: center;
}

.mycharts__empty-art {
  display: block;
  width: 138px;
  color: var(--c-accent);
}

.mycharts__empty-art svg {
  display: block;
  width: 100%;
}

.mycharts__empty h2 {
  margin: 16px 0 0;
  font-size: 19px;
}

.mycharts__empty p {
  max-width: 430px;
  margin: 7px 0 18px;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.mycharts__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 420px), 1fr));
  gap: 20px;
  align-items: start;
}

.chart-card {
  min-width: 0;
  overflow: hidden;
  border: 1px solid var(--c-border);
  border-radius: 20px;
  background: var(--c-bg-elev);
  box-shadow: 0 8px 28px rgb(20 31 52 / 6%);
  transition: transform 210ms ease, box-shadow 210ms ease, border-color 210ms ease;
}

.chart-card:hover {
  transform: translateY(-2px);
  border-color: color-mix(in srgb, var(--c-accent) 30%, var(--c-border));
  box-shadow: 0 13px 32px rgb(20 31 52 / 10%);
}

.chart-card__thumb {
  position: relative;
  display: grid;
  place-items: stretch;
  height: 196px;
  overflow: hidden;
  border-bottom: 1px solid var(--c-border);
  background:
    radial-gradient(circle at 18% 20%, color-mix(in srgb, var(--c-accent) 13%, transparent), transparent 46%),
    var(--c-bg-sunken);
}

.chart-card__thumb :deep(.aic) {
  display: flex;
  align-items: center;
  height: 100%;
  padding: 14px;
}

.chart-card__thumb :deep(.aic__body) {
  flex: 1;
  max-height: 100%;
}

.chart-card__thumb :deep(.cm__svg) {
  max-height: 166px;
}

.chart-card__hit {
  position: absolute;
  inset: 0;
  z-index: 2;
  padding: 0;
  border: 0;
  background: transparent;
  cursor: pointer;
}

.chart-card__hit:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: -3px;
  border-radius: 18px;
}

.chart-card__main {
  padding: 15px 16px 16px;
}

.chart-card__meta {
  display: flex;
  align-items: center;
  gap: 9px;
  color: var(--c-text-faint);
  font-size: 11.5px;
}

.chart-card__kind {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-weight: 650;
}

.chart-card__title {
  display: block;
  width: 100%;
  margin: 9px 0 11px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--c-text);
  font: inherit;
  font-size: 18px;
  font-weight: 680;
  line-height: 1.45;
  text-align: left;
  overflow-wrap: anywhere;
  cursor: pointer;
}

.chart-card__title:hover {
  color: var(--c-accent);
}

.chart-card__reply {
  padding: 11px 12px;
  border-left: 2px solid color-mix(in srgb, var(--c-accent) 40%, var(--c-border));
  border-radius: 0 11px 11px 0;
  background: var(--c-bg-sunken);
}

.chart-card__reply-label {
  display: block;
  margin-bottom: 6px;
  color: var(--c-text-faint);
  font-size: 11px;
  font-weight: 650;
  letter-spacing: 0.03em;
}

.chart-card__reply :deep(.ai-md) {
  font-size: var(--fs-sm);
  max-height: 360px;
  overflow-y: auto;
}

.chart-card__preview {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.7;
  overflow-wrap: anywhere;
}

.chart-card__more {
  margin-top: 7px;
  padding: 2px 0;
  border: 0;
  background: transparent;
  color: var(--c-accent);
  font: inherit;
  font-size: var(--fs-xs);
  font-weight: 600;
  cursor: pointer;
}

.chart-card__actions {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
}

@media (max-width: 720px) {
  .mycharts__head {
    align-items: flex-start;
  }
  .mycharts__count {
    display: none;
  }
  .chart-card__thumb {
    height: 176px;
  }
  .chart-card__thumb :deep(.aic) {
    padding: 10px;
  }
  .chart-card__thumb :deep(.cm__svg) {
    max-height: 152px;
  }
  .chart-card:hover {
    transform: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .chart-card {
    transition: none;
  }
}
</style>
