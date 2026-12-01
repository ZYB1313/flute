<script setup lang="ts">
/**
 * 赞助发码管理页（v1.9 需求七.2）。
 *
 * 对照表增删查、批量导入（CSV：凭据类型,凭据,激活码或留空）、发放状态一览。
 * 凭据明文只在录入时可见，列表展示哈希前 8 位。删除二次确认带哈希前缀。
 */
import { onMounted, ref } from "vue";
import { NButton, NInput, NSelect, NSpin, NTag, useMessage } from "naive-ui";

import {
  createSponsorEntry,
  deleteSponsorEntry,
  importSponsorCsv,
  listSponsorEntries,
  type SponsorEntryRow,
} from "@/api/adminSponsor";
import { toApiError } from "@/api/client";

const message = useMessage();
const rows = ref<SponsorEntryRow[]>([]);
const loading = ref(false);
const page = ref(1);
const pages = ref(1);
const total = ref(0);
const statusFilter = ref("");
const statusOptions = [
  { label: "全部状态", value: "" },
  { label: "待发放", value: "unused" },
  { label: "已发码", value: "issued" },
  { label: "已兑换", value: "redeemed" },
];

const form = ref({ credential_type: "order_no", credential: "", code: "", source_note: "" });
const typeOptions = [
  { label: "订单号", value: "order_no" },
  { label: "邮箱", value: "email" },
];
const busy = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);

async function refresh(): Promise<void> {
  loading.value = true;
  try {
    const data = await listSponsorEntries(page.value, 20, statusFilter.value);
    rows.value = data.items;
    total.value = data.meta.total;
    pages.value = data.meta.pages;
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    loading.value = false;
  }
}
onMounted(refresh);

async function onCreate(): Promise<void> {
  if (!form.value.credential.trim()) {
    message.warning("凭据不能为空");
    return;
  }
  busy.value = true;
  try {
    await createSponsorEntry({
      credential_type: form.value.credential_type,
      credential: form.value.credential.trim(),
      code: form.value.code.trim(),
      source_note: form.value.source_note.trim(),
    });
    message.success("已录入");
    form.value.credential = "";
    form.value.code = "";
    form.value.source_note = "";
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    busy.value = false;
  }
}

async function onDelete(row: SponsorEntryRow): Promise<void> {
  if (!window.confirm(`确定删除对照记录 ${row.credential_hash_prefix}…？此操作不可撤销。`)) return;
  try {
    await deleteSponsorEntry(row.id);
    message.success("已删除");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

function pickFile(): void {
  fileInput.value?.click();
}
async function onFile(e: Event): Promise<void> {
  const input = e.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  busy.value = true;
  try {
    const result = await importSponsorCsv(file);
    message.success(`导入 ${result.imported} 条，跳过 ${result.skipped} 条`);
    if (result.errors.length) message.warning(result.errors.slice(0, 5).join("；"));
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    busy.value = false;
    input.value = "";
  }
}

function statusLabel(s: string): string {
  return s === "unused" ? "待发放" : s === "issued" ? "已发码" : "已兑换";
}
function statusType(s: string): "default" | "success" | "warning" {
  return s === "redeemed" ? "success" : s === "issued" ? "warning" : "default";
}
function fmtDate(iso: string | null): string {
  return iso ? new Date(iso).toLocaleDateString("zh-CN") : "—";
}
async function goPage(delta: number): Promise<void> {
  page.value += delta;
  await refresh();
}
</script>

<template>
  <div class="sp-view">
    <header class="sp-head">
      <h1 class="sp-title">赞助发码对照</h1>
      <p class="sp-sub">共 {{ total }} 条。凭据只存哈希，列表仅展示前 8 位；用户凭完全一致的凭据精确查询。</p>
    </header>

    <div class="sp-form">
      <NSelect v-model:value="form.credential_type" :options="typeOptions" size="small" :style="{ width: '110px' }" />
      <NInput v-model:value="form.credential" placeholder="凭据（订单号/邮箱）" size="small" :style="{ width: '220px' }" data-test="sp-credential" />
      <NInput v-model:value="form.code" placeholder="激活码（留空=待发放）" size="small" :style="{ width: '220px' }" data-test="sp-code" />
      <NInput v-model:value="form.source_note" placeholder="来源备注" size="small" :style="{ width: '160px' }" />
      <NButton size="small" type="primary" :loading="busy" data-test="sp-create" @click="onCreate">录入</NButton>
      <NButton size="small" secondary :loading="busy" data-test="sp-import" @click="pickFile">导入 CSV</NButton>
      <input ref="fileInput" type="file" accept=".csv,text/csv" hidden @change="onFile" />
    </div>

    <div class="sp-filter">
      <NSelect v-model:value="statusFilter" :options="statusOptions" size="small" :style="{ width: '150px' }" @update:value="() => { page = 1; refresh(); }" />
    </div>

    <NSpin :show="loading">
      <table class="sp-table">
        <thead>
          <tr>
            <th>凭据类型</th>
            <th>凭据哈希前8位</th>
            <th>激活码前缀</th>
            <th>状态</th>
            <th>来源备注</th>
            <th>录入时间</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in rows" :key="r.id" data-test="sp-row">
            <td>{{ r.credential_type === "email" ? "邮箱" : "订单号" }}</td>
            <td class="sp-hash">{{ r.credential_hash_prefix }}…</td>
            <td>{{ r.code_prefix ?? "—" }}</td>
            <td><NTag size="small" :type="statusType(r.status)">{{ statusLabel(r.status) }}</NTag></td>
            <td>{{ r.source_note ?? "—" }}</td>
            <td>{{ fmtDate(r.created_at) }}</td>
            <td><NButton size="tiny" type="error" secondary data-test="sp-delete" @click="onDelete(r)">删除</NButton></td>
          </tr>
          <tr v-if="rows.length === 0"><td colspan="7" class="sp-empty">暂无对照记录。</td></tr>
        </tbody>
      </table>
      <div class="sp-pager">
        <NButton size="small" :disabled="page <= 1" @click="goPage(-1)">上一页</NButton>
        <span>第 {{ page }} / {{ pages }} 页</span>
        <NButton size="small" :disabled="page >= pages" @click="goPage(1)">下一页</NButton>
      </div>
    </NSpin>
  </div>
</template>

<style scoped>
.sp-view { padding: var(--sp-5); overflow-y: auto; height: 100%; }
.sp-head { padding-bottom: var(--sp-3); border-bottom: 1px solid var(--c-border); }
.sp-title { margin: 0; font-size: var(--fs-xl); }
.sp-sub { margin: var(--sp-1) 0 0; font-size: var(--fs-sm); color: var(--c-text-muted); }
.sp-form { display: flex; flex-wrap: wrap; gap: var(--sp-2); margin-top: var(--sp-4); align-items: center; }
.sp-filter { margin-top: var(--sp-3); }
.sp-table { width: 100%; margin-top: var(--sp-3); font-size: var(--fs-sm); border-collapse: collapse; }
.sp-table th, .sp-table td { padding: var(--sp-2); text-align: left; border-bottom: 1px solid var(--c-border); }
.sp-table th { color: var(--c-text-muted); font-weight: 600; white-space: nowrap; }
.sp-hash { font-family: var(--font-mono, monospace); }
.sp-empty { color: var(--c-text-faint); text-align: center; }
.sp-pager { display: flex; gap: var(--sp-3); align-items: center; margin-top: var(--sp-3); font-size: var(--fs-sm); }
</style>
