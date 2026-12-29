<script setup lang="ts">
/**
 * Library upload console (E2).
 *
 * The operator's job here is "put these notes online", so the page is built
 * around that single action rather than around the import machinery: pick a
 * library, drop an archive, see what happened.
 *
 * Three properties of the backend shape the UI:
 *
 * - **The import is incremental.** A file whose digest matches the stored node
 *   is skipped, a changed file updates it, a new path creates one. Uploading
 *   the same archive twice is a no-op, so the page can offer "upload again"
 *   after a fix without warning about duplicates.
 * - **Publication is a separate decision from upload.** Readers only ever see
 *   `published` nodes, so a new document imported as a draft is invisible to
 *   everyone. Publishing is therefore ON by default — an upload that silently
 *   changed nothing visible is the worst possible outcome — but an operator
 *   staging a big revision can turn it off and review first.
 * - **Upload progress is not import progress.** Bytes reaching 100% only means
 *   the archive arrived; extraction, diffing and parsing happen after that.
 *   The two phases are labelled separately so "100%" is never mistaken for
 *   "done".
 *
 * The report is rendered from the server's answer, never inferred from the
 * file list: only the server knows which entries it skipped, and a skipped
 * file that looked like it should have imported is exactly the thing an
 * operator needs to see.
 */
import {
  NAlert,
  NButton,
  NCard,
  NDataTable,
  NProgress,
  NSelect,
  NSwitch,
  NTag,
  useMessage,
  type DataTableColumns,
  type SelectOption,
} from "naive-ui";
import { computed, h, onMounted, ref } from "vue";

import {
  getImportReport,
  listAdminSpaces,
  listImportBatches,
  uploadImportZip,
} from "@/api/adminApi";
import { toApiError } from "@/api/client";
import type {
  AdminSpaceOut,
  ImportReport,
  UploadBatchOut,
} from "@/api/adminTypes";

const message = useMessage();

/** Server cap on one uploaded body, mirrored from `max_upload_mb`. */
const MAX_ZIP_MB = 200;
/** Extensions that become documents; anything else is reported as skipped. */
const ACCEPTED = ".zip";

const spaces = ref<AdminSpaceOut[]>([]);
const spacesLoading = ref(false);
const selectedSpaceId = ref<string | null>(null);
const publish = ref(true);

const pickedFile = ref<File | null>(null);
const uploading = ref(false);
const uploadPercent = ref(0);
/** True once the bytes are up and the server is extracting/parsing. */
const importing = ref(false);
const lastReport = ref<ImportReport | null>(null);
const lastError = ref<string | null>(null);

const batches = ref<UploadBatchOut[]>([]);
const batchesLoading = ref(false);

/** A non-.zip or oversized file is refused here rather than by the server. */
const fileError = computed<string | null>(() => {
  const file = pickedFile.value;
  if (!file) return null;
  if (!file.name.toLowerCase().endsWith(ACCEPTED)) {
    return "只支持 .zip 压缩包";
  }
  if (file.size > MAX_ZIP_MB * 1024 * 1024) {
    return `压缩包超过 ${MAX_ZIP_MB} MB 上限`;
  }
  return null;
});

const canUpload = computed(
  () =>
    pickedFile.value !== null &&
    selectedSpaceId.value !== null &&
    fileError.value === null &&
    !uploading.value,
);

/**
 * Libraries an import may target.
 *
 * Archived ones stay in the list but are marked and disabled: the model
 * contract says an archived library drops out of imports, and hiding it
 * outright would leave an operator wondering why a library they know exists
 * is missing.
 */
const spaceOptions = computed<SelectOption[]>(() =>
  spaces.value.map((s) => ({
    label: s.is_archived ? `${s.name}（已归档，不可导入）` : s.name,
    value: s.id,
    disabled: s.is_archived,
  })),
);

const selectedSpace = computed<AdminSpaceOut | null>(
  () => spaces.value.find((s) => s.id === selectedSpaceId.value) ?? null,
);

/** Human-readable size, so "48.2 MB" reads better than 50539110. */
function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatDateTime(iso: string | null): string {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString("zh-CN");
}

async function loadSpaces(): Promise<void> {
  spacesLoading.value = true;
  try {
    spaces.value = await listAdminSpaces();
    // Pre-select the first importable library: an operator with one library
    // (the common case) should not have to make a choice that has only one
    // possible answer.
    const firstOpen = spaces.value.find((s) => !s.is_archived);
    if (firstOpen && selectedSpaceId.value === null) {
      selectedSpaceId.value = firstOpen.id;
    }
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    spacesLoading.value = false;
  }
}

async function loadBatches(): Promise<void> {
  batchesLoading.value = true;
  try {
    batches.value = await listImportBatches();
  } catch (err) {
    // A history failure must not block uploading, so this is a toast rather
    // than a page-level error.
    message.error(`导入历史加载失败：${toApiError(err).message}`);
  } finally {
    batchesLoading.value = false;
  }
}

function onFilePicked(event: Event): void {
  const input = event.target as HTMLInputElement | null;
  const file = input?.files?.[0] ?? null;
  pickedFile.value = file;
  lastReport.value = null;
  lastError.value = null;
  uploadPercent.value = 0;
  // Reset the input's own value so selecting the SAME file again still fires
  // a change event — otherwise a retry after a failure looks like a no-op.
  if (input) input.value = "";
}

function onDrop(event: DragEvent): void {
  event.preventDefault();
  const file = event.dataTransfer?.files?.[0] ?? null;
  if (!file) return;
  pickedFile.value = file;
  lastReport.value = null;
  lastError.value = null;
  uploadPercent.value = 0;
}

async function runUpload(): Promise<void> {
  const file = pickedFile.value;
  const spaceId = selectedSpaceId.value;
  if (!file || !spaceId || fileError.value || uploading.value) return;

  uploading.value = true;
  importing.value = false;
  uploadPercent.value = 0;
  lastReport.value = null;
  lastError.value = null;

  try {
    const report = await uploadImportZip(file, spaceId, {
      publish: publish.value,
      onProgress: (percent) => {
        uploadPercent.value = percent;
        // Bytes fully sent means the server now owns the work. Flipping the
        // phase here is what keeps "100%" from reading as "finished".
        if (percent >= 100) importing.value = true;
      },
    });
    lastReport.value = report;
    const total =
      report.added.length +
      report.updated.length +
      report.skipped.length +
      report.failed.length;
    if (total === 0) {
      message.warning("压缩包里没有可导入的内容（.md / .base）");
    } else if (report.failed.length) {
      message.warning(
        `导入完成，${report.failed.length} 个文件失败，请查看下方报告`,
      );
    } else {
      message.success(
        `导入完成：新增 ${report.added.length}，更新 ${report.updated.length}`,
      );
    }
    await Promise.all([loadBatches(), loadSpaces()]);
  } catch (err) {
    lastError.value = toApiError(err).message;
    message.error(lastError.value);
  } finally {
    uploading.value = false;
    importing.value = false;
  }
}

async function viewBatchReport(batch: UploadBatchOut): Promise<void> {
  try {
    lastReport.value = await getImportReport(batch.id);
    lastError.value = null;
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

function resetSelection(): void {
  pickedFile.value = null;
  lastReport.value = null;
  lastError.value = null;
  uploadPercent.value = 0;
}

const statusTagType: Record<string, "success" | "warning" | "error" | "info"> = {
  success: "success",
  partial: "warning",
  failed: "error",
  running: "info",
  pending: "info",
};

const batchColumns = computed<DataTableColumns<UploadBatchOut>>(() => [
  { title: "时间", key: "created_at", width: 180, render: (r) => formatDateTime(r.created_at) },
  { title: "文件", key: "label", ellipsis: { tooltip: true }, render: (r) => r.label ?? "—" },
  { title: "来源", key: "source", width: 80 },
  {
    title: "状态",
    key: "status",
    width: 100,
    render: (r) =>
      h(
        NTag,
        { size: "small", type: statusTagType[r.status] ?? "default", bordered: false },
        { default: () => String(r.status) },
      ),
  },
  {
    title: "操作",
    key: "actions",
    width: 90,
    render: (r) =>
      h(
        NButton,
        { size: "tiny", tertiary: true, onClick: () => void viewBatchReport(r) },
        { default: () => "报告" },
      ),
  },
]);

const reportRows = computed(() => {
  const report = lastReport.value;
  if (!report) return [];
  const rows: Array<{ kind: string; path: string; reason: string }> = [];
  for (const p of report.added) rows.push({ kind: "新增", path: p, reason: "" });
  for (const p of report.updated) rows.push({ kind: "更新", path: p, reason: "" });
  for (const p of report.skipped) rows.push({ kind: "跳过", path: p, reason: "内容未变化或非 .md/.base 文件" });
  for (const f of report.failed) rows.push({ kind: "失败", path: f.path, reason: f.reason });
  return rows;
});

const reportColumns: DataTableColumns<{ kind: string; path: string; reason: string }> = [
  {
    title: "结果",
    key: "kind",
    width: 78,
    render: (r) => {
      const type =
        r.kind === "失败" ? "error" : r.kind === "跳过" ? "default" : "success";
      return h(NTag, { size: "small", type, bordered: false }, { default: () => r.kind });
    },
  },
  { title: "文件", key: "path", ellipsis: { tooltip: true } },
  { title: "说明", key: "reason", width: 260, ellipsis: { tooltip: true } },
];

onMounted(() => {
  void loadSpaces();
  void loadBatches();
});
</script>

<template>
  <div class="import">
    <n-card title="上传知识库压缩包" :bordered="false" class="import__card">
      <template #header-extra>
        <n-button size="small" tertiary :loading="batchesLoading" @click="loadBatches">
          刷新历史
        </n-button>
      </template>

      <n-alert type="info" :bordered="false" class="import__note">
        上传 <code>.zip</code> 压缩包，网站会自动解析其中的 <code>.md</code> 与
        <code>.base</code> 文件并导入所选知识库。已存在且内容未变的文件会自动跳过，
        因此可以反复上传同一个压缩包来更新内容。单个压缩包上限
        {{ MAX_ZIP_MB }} MB。
      </n-alert>

      <div class="import__row">
        <span class="import__label">目标知识库</span>
        <n-select
          v-model:value="selectedSpaceId"
          :options="spaceOptions"
          :loading="spacesLoading"
          placeholder="选择要导入的知识库"
          class="import__select"
        />
      </div>

      <p v-if="selectedSpace" class="import__space-meta">
        {{ selectedSpace.name }} · 现有 {{ selectedSpace.node_count }} 篇文档
        <template v-if="selectedSpace.is_archived">
          · <strong>已归档，不可作为导入目标</strong>
        </template>
      </p>

      <div class="import__row import__row--inline">
        <span class="import__label">导入后立即发布</span>
        <n-switch v-model:value="publish" />
        <span class="import__hint">
          {{
            publish
              ? "新文档导入即发布，读者立刻可见"
              : "新文档存为草稿，需到内容管理里手动发布"
          }}
        </span>
      </div>

      <label
        class="import__drop"
        :class="{ 'import__drop--has': pickedFile !== null }"
        @drop.prevent="onDrop"
        @dragover.prevent
      >
        <input
          type="file"
          accept=".zip"
          class="import__file"
          @change="onFilePicked"
        />
        <span class="import__drop-text">
          <template v-if="pickedFile">
            已选择：{{ pickedFile.name }}（{{ formatSize(pickedFile.size) }}）
          </template>
          <template v-else>点击选择或拖拽 .zip 压缩包到此处</template>
        </span>
      </label>

      <p v-if="fileError" class="import__error">{{ fileError }}</p>

      <div v-if="uploading" class="import__progress">
        <n-progress
          type="line"
          :percentage="uploadPercent"
          :status="importing ? 'info' : 'default'"
          indicator-placement="inside"
        />
        <span class="import__phase">
          {{ importing ? "上传完成，服务器正在解析并导入…" : "正在上传…" }}
        </span>
      </div>

      <div class="import__actions">
        <n-button
          type="primary"
          :disabled="!canUpload"
          :loading="uploading"
          @click="runUpload"
        >
          上传并导入
        </n-button>
        <n-button
          tertiary
          :disabled="uploading || pickedFile === null"
          @click="resetSelection"
        >
          清除
        </n-button>
      </div>

      <n-alert v-if="lastError" type="error" :bordered="false" class="import__alert">
        {{ lastError }}
      </n-alert>
    </n-card>

    <n-card
      v-if="reportRows.length"
      title="导入结果"
      :bordered="false"
      class="import__card"
    >
      <template #header-extra>
        <span class="import__counts">
          共 {{ reportRows.length }} 项 · 新增
          {{ lastReport?.added?.length ?? 0 }} · 更新
          {{ lastReport?.updated?.length ?? 0 }} · 跳过
          {{ lastReport?.skipped?.length ?? 0 }} · 失败
          {{ lastReport?.failed?.length ?? 0 }}
        </span>
      </template>
      <n-data-table
        :columns="reportColumns"
        :data="reportRows"
        :max-height="320"
        size="small"
        :bordered="false"
      />
    </n-card>

    <n-card title="导入历史" :bordered="false" class="import__card">
      <n-data-table
        :columns="batchColumns"
        :data="batches"
        :loading="batchesLoading"
        :max-height="360"
        size="small"
        :bordered="false"
      />
    </n-card>
  </div>
</template>

<style scoped>
.import {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.import__card {
  background: var(--c-bg-elev);
}

.import__note {
  margin-bottom: var(--sp-4);
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.import__row {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  margin-bottom: var(--sp-3);
}

.import__row--inline {
  flex-wrap: wrap;
}

.import__label {
  flex: none;
  width: 7.5rem;
  font-size: var(--fs-sm);
  font-weight: 550;
  color: var(--c-text-muted);
}

.import__select {
  flex: 1;
  min-width: 0;
  max-width: 26rem;
}

.import__hint {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.import__space-meta {
  margin: calc(-1 * var(--sp-2)) 0 var(--sp-3) 8.5rem;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.import__drop {
  display: grid;
  place-items: center;
  min-height: 104px;
  padding: var(--sp-4);
  margin-bottom: var(--sp-3);
  border: 1px dashed var(--c-border-strong);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  cursor: pointer;
  text-align: center;
  box-shadow: var(--nm-inset-sm);
}

.import__drop--has {
  border-style: solid;
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.import__drop-text {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.import__file {
  display: none;
}

.import__error {
  margin: 0 0 var(--sp-3);
  font-size: var(--fs-sm);
  color: var(--c-danger);
}

.import__progress {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
}

.import__phase {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.import__actions {
  display: flex;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
}

.import__alert {
  margin-top: var(--sp-2);
}

.import__counts {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}
</style>
