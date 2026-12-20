<script setup lang="ts">
/**
 * 管理端「用户发给 AI 的内容」（1.2.1 任务B，站主改约 I20）。
 *
 * 站主明确要求能看到不同模式下用户发给 AI 的内容并下载为 .md；v1.2.4 再次
 * 改约：AI 回复也同屏展示、随导出下载。按用户/模式/时间过滤；导出走「先签名
 * 再浏览器直连」（<a download> 带不了 Bearer 头）。每次查看/导出后端都写审计。
 */
import { NButton, NInput, NSelect, NSpin, useMessage } from "naive-ui";
import { onMounted, ref } from "vue";

import {
  listAiContent,
  signAiContentExport,
  type AiContentFilters,
  type AiContentRow,
} from "@/api/adminAiContent";
import { adminHttp } from "@/api/adminClient";
import { toApiError } from "@/api/client";

const message = useMessage();

const rows = ref<AiContentRow[]>([]);
const total = ref(0);
const page = ref(1);
const size = 20;
const loading = ref(false);
const exporting = ref(false);
const errorMsg = ref<string | null>(null);

const filters = ref<{ user_id: string; mode: string; start_ts: string; end_ts: string }>({
  user_id: "",
  mode: "",
  start_ts: "",
  end_ts: "",
});

const modeOptions = [
  { label: "全部模式", value: "" },
  { label: "AI 问答", value: "chat" },
  { label: "费曼讲解", value: "feynman" },
  { label: "命题测验", value: "quiz" },
  { label: "微项目教练", value: "pbl" },
];

function activeFilters(): AiContentFilters {
  const f: AiContentFilters = {};
  if (filters.value.user_id.trim()) f.user_id = filters.value.user_id.trim();
  if (filters.value.mode) f.mode = filters.value.mode;
  if (filters.value.start_ts) f.start_ts = filters.value.start_ts;
  if (filters.value.end_ts) f.end_ts = filters.value.end_ts;
  return f;
}

async function refresh(): Promise<void> {
  loading.value = true;
  errorMsg.value = null;
  try {
    const data = await listAiContent(activeFilters(), page.value, size);
    rows.value = data.items;
    total.value = data.total;
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

async function onSearch(): Promise<void> {
  page.value = 1;
  await refresh();
}

async function onPrev(): Promise<void> {
  if (page.value > 1) {
    page.value -= 1;
    await refresh();
  }
}

async function onNext(): Promise<void> {
  if (page.value * size < total.value) {
    page.value += 1;
    await refresh();
  }
}

/** 导出 .md：先签名（带 Bearer），再用签名 URL 浏览器直连下载。 */
async function onExport(): Promise<void> {
  exporting.value = true;
  try {
    const { url } = await signAiContentExport(activeFilters());
    const base = adminHttp.defaults.baseURL ?? "";
    // 签名 URL 已含 /api/v1 前缀；baseURL 同前缀时去掉重复段。
    const href = url.startsWith(base) ? url : `${base}${url.replace(/^\/api\/v1/, "")}`;
    const link = document.createElement("a");
    link.href = href;
    link.download = "ai_content_export.md";
    link.rel = "noopener";
    document.body.append(link);
    link.click();
    link.remove();
    message.success("已开始下载 .md（单次链接）");
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    exporting.value = false;
  }
}

function fmtTime(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString("zh-CN", { hour12: false }) : "";
}

onMounted(refresh);
</script>

<template>
  <div class="aic">
    <header class="aic__head">
      <div>
        <h1 class="aic__title">用户发给 AI 的内容</h1>
        <p class="aic__sub">
          各种模式（AI 问答 / 费曼讲解 / 命题测验 / 微项目教练）下用户发送的原话与 AI 回复，
          同屏可查、可导出。每次查看与导出都会记录审计。
        </p>
      </div>
      <NButton type="primary" :loading="exporting" data-test="aic-export" @click="onExport">
        导出为 .md
      </NButton>
    </header>

    <section class="aic__filters">
      <NInput v-model:value="filters.user_id" size="small" placeholder="用户 id（可空）" data-test="aic-user" />
      <NSelect v-model:value="filters.mode" size="small" :options="modeOptions" data-test="aic-mode" />
      <input v-model="filters.start_ts" class="aic__date" type="date" />
      <input v-model="filters.end_ts" class="aic__date" type="date" />
      <NButton size="small" type="primary" data-test="aic-search" @click="onSearch">筛选</NButton>
    </section>

    <p v-if="errorMsg" class="aic__error" role="alert">{{ errorMsg }}</p>
    <NSpin v-if="loading" />

    <template v-else>
      <p class="aic__count">共 {{ total }} 条</p>
      <ul class="aic__list" data-test="aic-list">
        <li v-for="row in rows" :key="row.id" class="aic__item">
          <div class="aic__meta">
            <span class="aic__mode" :data-mode="row.mode">{{ row.mode_label }}</span>
            <span class="aic__who">{{ row.user_email || row.user_id }}</span>
            <span v-if="row.book_name" class="aic__book">《{{ row.book_name }}》</span>
            <span v-if="row.chapter" class="aic__chapter">{{ row.chapter }}</span>
            <span v-if="row.mode === 'feynman' && row.turn_index" class="aic__turn">
              第 {{ row.turn_index }} 题
            </span>
            <span class="aic__time">{{ fmtTime(row.created_at) }}</span>
          </div>
          <pre class="aic__content">{{ row.content }}</pre>
          <div v-if="row.reply_content" class="aic__reply" data-test="aic-reply">
            <span class="aic__reply-label">AI 回复</span>
            <pre class="aic__reply-body">{{ row.reply_content }}</pre>
          </div>
        </li>
      </ul>
      <div class="aic__pager">
        <NButton size="small" :disabled="page <= 1" @click="onPrev">上一页</NButton>
        <span>第 {{ page }} 页</span>
        <NButton size="small" :disabled="page * size >= total" @click="onNext">下一页</NButton>
      </div>
    </template>
  </div>
</template>

<style scoped>
.aic { display: flex; flex-direction: column; gap: var(--sp-4); }
.aic__head { display: flex; align-items: flex-start; justify-content: space-between; gap: var(--sp-3); }
.aic__title { margin: 0; font-size: var(--fs-lg); font-weight: 700; }
.aic__sub { margin: 4px 0 0; font-size: var(--fs-xs); color: var(--c-text-muted); max-width: 60ch; }
.aic__filters { display: flex; flex-wrap: wrap; gap: var(--sp-2); align-items: center; }
.aic__filters .n-input { width: 220px; }
.aic__filters .n-select { width: 150px; }
.aic__date {
  height: 28px; padding: 0 8px; border: 1px solid var(--c-border);
  border-radius: var(--r-sm); background: var(--c-bg-elev); color: var(--c-text); font: inherit;
}
.aic__error { color: var(--c-danger, #d4380d); font-size: var(--fs-sm); }
.aic__count { margin: 0; font-size: var(--fs-xs); color: var(--c-text-faint); }
.aic__list { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: var(--sp-3); }
.aic__item {
  border: 1px solid var(--c-border); border-radius: var(--r-md);
  background: var(--c-bg-elev); padding: var(--sp-3);
}
.aic__meta { display: flex; flex-wrap: wrap; gap: var(--sp-2); align-items: center; font-size: var(--fs-xs); color: var(--c-text-muted); }
.aic__mode {
  padding: 1px 8px; border-radius: 999px; font-weight: 600;
  background: color-mix(in srgb, var(--c-accent) 14%, transparent); color: var(--c-accent);
}
.aic__mode[data-mode="feynman"] { background: color-mix(in srgb, #7c3aed 14%, transparent); color: #7c3aed; }
.aic__mode[data-mode="quiz"] { background: color-mix(in srgb, #0891b2 14%, transparent); color: #0891b2; }
.aic__who { font-weight: 600; color: var(--c-text); }
.aic__time { margin-left: auto; color: var(--c-text-faint); }
.aic__content {
  margin: var(--sp-2) 0 0; white-space: pre-wrap; word-break: break-word;
  font-family: inherit; font-size: var(--fs-sm); line-height: 1.6; color: var(--c-text);
}
.aic__reply {
  margin-top: var(--sp-2); padding: var(--sp-2) var(--sp-3);
  border-left: 3px solid var(--c-accent);
  background: color-mix(in srgb, var(--c-accent) 6%, transparent);
  border-radius: 0 var(--r-sm) var(--r-sm) 0;
}
.aic__reply-label { font-size: var(--fs-xs); font-weight: 600; color: var(--c-accent); }
.aic__reply-body {
  margin: 4px 0 0; white-space: pre-wrap; word-break: break-word;
  font-family: inherit; font-size: var(--fs-sm); line-height: 1.6; color: var(--c-text);
}
.aic__pager { display: flex; align-items: center; gap: var(--sp-3); font-size: var(--fs-sm); }
</style>
