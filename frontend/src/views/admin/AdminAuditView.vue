<script setup lang="ts">
/**
 * 审计日志页（I19）：复用**现有**流式导出，不另造一套。
 *
 * 导出交给浏览器
 * --------------
 * 后端 `/admin/audit/export` 是 StreamingResponse + 服务端游标。前端若用
 * axios 拉成 blob，会把整份 CSV 攒进内存再下载，服务端省下的内存在浏览器
 * 这边又吃回去。所以这里造一个 `<a download>` 点一下，边下边写盘。
 *
 * 只记操作不记内容
 * --------------
 * 页面只展示动作、目标与时间。I20 规定后台永远看不到用户的画线、批注、
 * 学习记录与对话内容 —— 后端本就不记这些，前端也不去别处拼。
 */
import { onMounted, ref } from "vue";
import { NButton, NInput, NSpin, useMessage } from "naive-ui";

import { adminGet } from "@/api/adminClient";
import { toApiError } from "@/api/client";
import { adminHttp } from "@/api/adminClient";

const message = useMessage();

interface AuditRow {
  id: string;
  actor_user_id: string | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  ip: string | null;
  ts: string;
}

const rows = ref<AuditRow[]>([]);
const total = ref(0);
const loading = ref(false);
const filters = ref({ action: "", actor_user_id: "", ip: "", start_ts: "", end_ts: "" });
const page = ref(1);
const size = 20;

function activeParams(): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(filters.value)) {
    if (value.trim()) out[key] = value.trim();
  }
  return out;
}

async function refresh(): Promise<void> {
  loading.value = true;
  try {
    const data = await adminGet<{ items: AuditRow[]; meta: { total: number } }>("/admin/audit", {
      ...activeParams(),
      page: page.value,
      size,
    });
    rows.value = data.items;
    total.value = data.meta?.total ?? data.items.length;
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    loading.value = false;
  }
}

onMounted(refresh);

async function onSearch(): Promise<void> {
  page.value = 1;
  await refresh();
}

/**
 * 导出：走浏览器下载，复用后端既有的流式 CSV 端点。
 *
 * 用 adminHttp 的 baseURL 拼地址，而不是硬编码 `/api/v1`：部署时前缀可能不同，
 * 硬编码会让下载打到前端路由上，用户下到一个 HTML。
 */
function onExport(): void {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(activeParams())) {
    query.set(key, String(value));
  }
  const suffix = query.toString();
  const base = adminHttp.defaults.baseURL ?? "";
  const link = document.createElement("a");
  link.href = `${base}/admin/audit/export${suffix ? `?${suffix}` : ""}`;
  link.download = "audit_export.csv";
  link.rel = "noopener";
  document.body.append(link);
  link.click();
  link.remove();
}

function fmtTime(iso: string): string {
  return new Date(iso).toLocaleString("zh-CN", { hour12: false });
}
</script>

<template>
  <div class="au-view">
    <header class="au-head">
      <div>
        <h1 class="au-title">审计日志</h1>
        <p class="au-sub">只记「谁在什么时候上传 / 删除 / 改了哪个 Key」，不记任何内容。</p>
      </div>
      <NButton data-test="audit-export" @click="onExport">导出 CSV（流式）</NButton>
    </header>

    <section class="au-filters">
      <NInput v-model:value="filters.action" size="small" placeholder="动作，如 channel_key_rotate" data-test="audit-action" />
      <NInput v-model:value="filters.actor_user_id" size="small" placeholder="操作者 id" />
      <NInput v-model:value="filters.ip" size="small" placeholder="来源 IP" />
      <input v-model="filters.start_ts" class="au-date" type="date" />
      <input v-model="filters.end_ts" class="au-date" type="date" />
      <NButton size="small" type="primary" data-test="audit-search" @click="onSearch">筛选</NButton>
    </section>

    <NSpin :show="loading">
      <table class="au-table">
        <thead><tr><th>时间</th><th>动作</th><th>目标类型</th><th>目标 id</th><th>操作者</th><th>IP</th></tr></thead>
        <tbody>
          <tr v-for="row in rows" :key="row.id" data-test="audit-row">
            <td>{{ fmtTime(row.ts) }}</td>
            <td><code>{{ row.action }}</code></td>
            <td>{{ row.target_type ?? "—" }}</td>
            <td>{{ row.target_id ?? "—" }}</td>
            <td>{{ row.actor_user_id ?? "系统" }}</td>
            <td>{{ row.ip ?? "—" }}</td>
          </tr>
          <tr v-if="rows.length === 0"><td colspan="6" class="au-empty">没有符合条件的记录。</td></tr>
        </tbody>
      </table>
      <div class="au-pager">
        <NButton size="tiny" :disabled="page <= 1" @click="page -= 1; refresh()">上一页</NButton>
        <span class="au-count">第 {{ page }} 页 · 共 {{ total }} 条</span>
        <NButton size="tiny" :disabled="page * size >= total" @click="page += 1; refresh()">下一页</NButton>
      </div>
    </NSpin>
  </div>
</template>

<style scoped>
.au-view { padding: var(--sp-5); overflow-y: auto; height: 100%; }
.au-head { display: flex; align-items: flex-end; justify-content: space-between; gap: var(--sp-3); padding-bottom: var(--sp-3); border-bottom: 1px solid var(--c-border); }
.au-title { margin: 0; font-size: var(--fs-xl); }
.au-sub { margin: var(--sp-1) 0 0; font-size: var(--fs-sm); color: var(--c-text-muted); }

.au-filters { display: flex; flex-wrap: wrap; gap: var(--sp-2); align-items: center; margin-top: var(--sp-4); }
.au-date { height: 28px; padding: 0 var(--sp-2); font: inherit; font-size: var(--fs-sm); color: var(--c-text); background: var(--c-bg-elev); border: 1px solid var(--c-border); border-radius: var(--r-sm); }

.au-table { width: 100%; margin-top: var(--sp-3); font-size: var(--fs-sm); border-collapse: collapse; }
.au-table th, .au-table td { padding: var(--sp-2); text-align: left; border-bottom: 1px solid var(--c-border); white-space: nowrap; }
.au-table th { color: var(--c-text-muted); font-weight: 600; }
.au-empty { color: var(--c-text-faint); text-align: center; }
.au-pager { display: flex; gap: var(--sp-3); align-items: center; margin-top: var(--sp-3); }
.au-count { font-size: var(--fs-sm); color: var(--c-text-muted); }
</style>