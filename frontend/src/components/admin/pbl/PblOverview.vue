<script setup lang="ts">
/** 试点总览：只展示服务端从既有台账聚合的指标，不估算，不补零。 */
import { computed, onMounted, ref } from "vue";

import { getPblStats, type PblMeta, type PblMetric, type PblStats } from "@/api/adminPbl";
import { toApiError } from "@/api/client";

const props = defineProps<{ meta: PblMeta }>();
const emit = defineEmits<{ openTab: [key: "micros" | "sources" | "drafts" | "transfer"] }>();

const days = ref(30);
const stats = ref<PblStats | null>(null);
const loading = ref(true);
const error = ref("");

const funnelMax = computed(() => Math.max(1, ...(stats.value?.funnel.map((f) => f.value) ?? [1])));
const helpMax = computed(() => Math.max(1, ...(stats.value?.helps.map((h) => h.count) ?? [1])));
const helpTotal = computed(() => stats.value?.helps.reduce((sum, h) => sum + h.count, 0) ?? 0);
const stages = computed(() => [
  { title: "登记来源", body: `${props.meta.sources_pending} 个待审核`, tab: "sources" as const },
  { title: "导入或拆解", body: "JSON 内容包 / AI 草稿", tab: "transfer" as const },
  { title: "编辑与校验", body: `${props.meta.counts.pending} 个微项目待审核`, tab: "micros" as const },
  { title: "人工审核", body: "核对版权、知识点与提示", tab: "micros" as const },
  { title: "正式发布", body: `${props.meta.counts.published} 个学生可见`, tab: "micros" as const },
]);

async function load(nextDays = days.value): Promise<void> {
  days.value = nextDays;
  loading.value = true;
  error.value = "";
  try {
    stats.value = await getPblStats(nextDays);
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

function percent(value: number | null): string {
  return value === null ? "—" : `${(value * 100).toFixed(value * 100 >= 10 ? 0 : 1)}%`;
}

function metricWidth(metric: PblMetric): string {
  if (metric.value === null) return "0%";
  return `${Math.max(0, Math.min(100, metric.value * 100))}%`;
}

function metricMet(metric: PblMetric): boolean | null {
  if (metric.value === null) return null;
  return metric.better === "high" ? metric.value >= metric.target : metric.value <= metric.target;
}

function metricTone(metric: PblMetric): string {
  const met = metricMet(metric);
  if (met === null) return "";
  if (metric.better === "low" && !met) return "pblx-meter pblx-meter--over";
  return met ? "pblx-meter" : "pblx-meter pblx-meter--warm";
}

function targetText(metric: PblMetric): string {
  return `${metric.better === "high" ? "≥" : "≤"} ${Math.round(metric.target * 100)}%`;
}

function fmtTime(iso: string | null): string {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString("zh-CN", { hour12: false });
}

onMounted(() => load());
</script>

<template>
  <div class="pblx-panel" data-test="pbl-overview">
    <div class="pblx-panel__head">
      <div>
        <h2>先看内容流水线，再看学习结果</h2>
        <p>“待审核”是闸门，不是待办装饰。点击任一环节可直接去处理。</p>
      </div>
      <div class="pblx-segmented" aria-label="统计时间范围">
        <button
          v-for="d in [7, 30, 90]"
          :key="d"
          type="button"
          :aria-pressed="days === d"
          :data-test="`pbl-stats-days-${d}`"
          :disabled="loading"
          @click="load(d)"
        >
          近 {{ d }} 天
        </button>
      </div>
    </div>

    <ol class="pblx-pipeline" aria-label="内容从登记到发布">
      <li v-for="stage in stages" :key="stage.title">
        <button
          type="button"
          class="pblx-btn pblx-btn--ghost pblx-btn--small"
          style="justify-content: flex-start; padding: 0; width: 100%"
          @click="emit('openTab', stage.tab)"
        >
          <span>
            <strong>{{ stage.title }}</strong>
            <small>{{ stage.body }}</small>
          </span>
        </button>
      </li>
    </ol>

    <div v-if="loading" class="pblx-loading" role="status">
      <span class="pblx-spinner" aria-hidden="true" />正在聚合学习数据…
    </div>
    <div v-else-if="error && !stats" class="pblx-empty" role="alert">
      <strong>统计没有加载出来</strong>
      <span>{{ error }}</span>
      <button type="button" class="pblx-btn" data-test="pbl-stats-retry" @click="load()">重试</button>
    </div>
    <template v-else-if="stats">
      <p v-if="error" class="pblx-notice pblx-notice--warning" role="alert">{{ error }}</p>
      <section aria-labelledby="pbl-metrics-title">
        <div class="pblx-section-title">
          <h3 id="pbl-metrics-title">学习效果</h3>
          <span class="pblx-muted">近 {{ stats.days }} 天 · {{ stats.learners }} 位学习者</span>
        </div>
        <div class="pblx-metrics" data-test="pbl-metrics">
          <article v-for="metric in stats.metrics" :key="metric.key" class="pblx-metric">
            <div class="pblx-metric__label">
              <span>{{ metric.label }}</span>
              <span class="pblx-muted pblx-mono">目标 {{ targetText(metric) }}</span>
            </div>
            <div class="pblx-metric__value">{{ percent(metric.value) }}</div>
            <div
              :class="metricTone(metric)"
              role="progressbar"
              :aria-label="metric.label"
              :aria-valuemin="0"
              :aria-valuemax="100"
              :aria-valuenow="metric.value === null ? undefined : Math.round(metric.value * 100)"
            >
              <span :style="{ width: metricWidth(metric) }" />
            </div>
            <div class="pblx-muted" style="font-size: var(--fs-sm)">
              {{ metric.hint }}
              <template v-if="metricMet(metric) !== null">
                · {{ metricMet(metric) ? "达到目标" : "未达目标" }}
              </template>
            </div>
          </article>
        </div>
        <p v-if="stats.metrics.every((m) => m.value === null)" class="pblx-hint" style="margin-top: 12px">
          还没有足够的学习记录，暂不计算比率；“暂无数据”不等于 0%。
        </p>
      </section>

      <div class="pblx-split pblx-split--even">
        <section class="pblx-card">
          <div class="pblx-section-title">
            <h3>从逛库到交付</h3>
            <span class="pblx-muted">人数 / 次数</span>
          </div>
          <ul class="pblx-bars" data-test="pbl-funnel">
            <li v-for="item in stats.funnel" :key="item.key" class="pblx-bar">
              <span>{{ item.label }}</span>
              <span class="pblx-bar__track">
                <span
                  class="pblx-bar__fill"
                  :style="{ width: `${Math.max(2, (item.value / funnelMax) * 100)}%` }"
                />
              </span>
              <span class="pblx-bar__value">{{ item.value }}</span>
            </li>
          </ul>
          <p class="pblx-footer-note">
            思路图首次通过率 {{ percent(stats.thread.first_pass) }}，平均检查
            {{ stats.thread.avg_checks ?? "—" }} 次。
          </p>
        </section>

        <section class="pblx-card">
          <div class="pblx-section-title">
            <h3>求助阶梯与 Credits</h3>
            <span class="pblx-muted">共 {{ helpTotal }} 次触达</span>
          </div>
          <ul class="pblx-bars" data-test="pbl-helps">
            <li v-for="item in stats.helps" :key="item.level" class="pblx-bar">
              <span>{{ item.level === "L4" ? "L4 相似题示范" : `${item.level} 教练提示` }}</span>
              <span class="pblx-bar__track">
                <span
                  class="pblx-bar__fill"
                  :style="{ width: `${Math.max(2, (item.count / helpMax) * 100)}%` }"
                />
              </span>
              <span class="pblx-bar__value">{{ item.count }}</span>
            </li>
          </ul>
          <dl class="pblx-kv" style="margin-top: var(--sp-4)">
            <dt>示范消耗</dt>
            <dd>{{ stats.credits.demo }} Credits（含免费 {{ stats.credits.demo_free }} 次）</dd>
            <dt>路径评审</dt>
            <dd>{{ stats.credits.review }} Credits</dd>
          </dl>
        </section>
      </div>

      <div class="pblx-split pblx-split--even">
        <section class="pblx-card">
          <div class="pblx-section-title">
            <h3>逐个微项目</h3>
            <span class="pblx-muted">按开始数排列 · 最多 50 条</span>
          </div>
          <div v-if="stats.micros.length === 0" class="pblx-empty">这段时间还没有学习记录。</div>
          <div v-else style="overflow-x: auto">
            <table style="width: 100%; border-collapse: collapse; font-size: var(--fs-sm)">
              <thead>
                <tr style="text-align: left; color: var(--c-text-muted)">
                  <th style="padding: 8px 4px">微项目</th>
                  <th style="padding: 8px 4px">开始</th>
                  <th style="padding: 8px 4px">完成</th>
                  <th style="padding: 8px 4px">完成率</th>
                  <th style="padding: 8px 4px">中位时长</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in stats.micros" :key="row.title" style="border-top: 1px solid var(--c-border)">
                  <td style="padding: 8px 4px; min-width: 140px">{{ row.title || "（未找到标题）" }}</td>
                  <td style="padding: 8px 4px">{{ row.starts }}</td>
                  <td style="padding: 8px 4px">{{ row.completed }}</td>
                  <td style="padding: 8px 4px">{{ percent(row.completion) }}</td>
                  <td style="padding: 8px 4px">{{ row.median_minutes === null ? "—" : `${row.median_minutes} 分` }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section class="pblx-card">
          <div class="pblx-section-title">
            <h3>可回看的预判与交付</h3>
            <span class="pblx-muted">仅最近的合格交付 · 最多 10 条</span>
          </div>
          <div v-if="stats.cases.length === 0" class="pblx-empty">还没有可以展示的前后对比案例。</div>
          <div v-else class="pblx-stack">
            <article v-for="item in stats.cases" :key="`${item.title}-${item.at}`" class="pblx-record">
              <h4 class="pblx-record__title">{{ item.title }}</h4>
              <p class="pblx-record__body"><strong>起初猜：</strong>{{ item.prediction }}</p>
              <p class="pblx-record__body"><strong>后来讲：</strong>{{ item.delivery }}</p>
              <p class="pblx-hint" style="margin: 8px 0 0">{{ fmtTime(item.at) }}</p>
            </article>
          </div>
        </section>
      </div>
    </template>
  </div>
</template>
