<script setup lang="ts">
/**
 * 书籍详情页（I10 / I12 / I13 / I14）。
 *
 * 四段进度用轮询而不是 SSE：导入是批处理，进度粒度是「段」不是「字」，
 * 一条长连接会白占 uvicorn 单 worker 的一个连接位。轮询间隔 2 秒、
 * 终态即停、组件卸载必清定时器 —— 与 PurchaseView 的支付轮询同一套模式。
 *
 * 软删的可见性（I13）
 * ------------------
 * 已删除节点**默认仍然显示**，灰显并标「已删除」，因为它们仍承载画线锚点。
 * 「隐藏已删除」是纯前端偏好，不发第二次请求。
 *
 * 失败清单的复制用后端拼好的整段文本，不在前端二次拼装：格式只有一处定义，
 * 运营复制出来的东西和屏幕上看到的完全一致。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { NButton, NProgress, NSpin, NTag, useMessage } from "naive-ui";

import {
  cleanupTemp,
  getBatchFailures,
  getBatchProgress,
  getSpace,
  getSpaceTree,
  listVersions,
  renameSpace,
  replaceNode,
  restoreNode,
  retryBatch,
  softDeleteNode,
} from "@/api/adminConsole";
import type {
  BatchFailureList,
  BatchProgress,
  SpaceDetail,
  SpaceTreeNode,
} from "@/api/adminConsoleTypes";
import { toApiError } from "@/api/client";
import { getImportReport, listImportBatches, uploadImportZip } from "@/api/adminApi";

const props = defineProps<{ spaceId: string }>();
const message = useMessage();

const detail = ref<SpaceDetail | null>(null);
const tree = ref<SpaceTreeNode[]>([]);
const loading = ref(false);
const hideDeleted = ref(false);

const batches = ref<{ id: string; label: string | null; status: string; created_at: string }[]>([]);
const activeBatchId = ref("");
const progress = ref<BatchProgress | null>(null);
const failures = ref<BatchFailureList | null>(null);
const report = ref<Record<string, unknown> | null>(null);

const uploadPercent = ref(0);
const uploading = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);
const replaceTarget = ref<SpaceTreeNode | null>(null);
const replaceInput = ref<HTMLInputElement | null>(null);
const versions = ref<unknown[]>([]);
const versionNode = ref("");

/** 轮询：2 秒一次，终态即停，卸载必清。 */
const POLL_MS = 2000;
let pollTimer: ReturnType<typeof setInterval> | null = null;

const visibleTree = computed(() =>
  hideDeleted.value ? tree.value.filter((n) => !n.deleted_at) : tree.value,
);

const STAGE_LABELS: Record<string, string> = {
  extract: "解压",
  dedupe: "去重",
  persist: "入库",
  reindex: "重建索引",
};

const stagePercent = computed(() => {
  if (!progress.value) return 0;
  return Math.round((progress.value.completed_stages / progress.value.stages.length) * 100);
});

const isTerminal = computed(() =>
  progress.value ? ["success", "partial_success", "failed"].includes(progress.value.status) : true,
);

function stopPolling(): void {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function startPolling(batchId: string): void {
  stopPolling();
  activeBatchId.value = batchId;
  void tick();
  pollTimer = setInterval(tick, POLL_MS);
}

async function tick(): Promise<void> {
  if (!activeBatchId.value) return;
  try {
    progress.value = await getBatchProgress(activeBatchId.value);
    if (isTerminal.value) {
      stopPolling();
      await loadFailures();
      await refresh();
    }
  } catch {
    // 单次失败不致命，下一 tick 重试；终态判断只在成功读取后做。
  }
}

async function loadFailures(): Promise<void> {
  if (!activeBatchId.value) return;
  try {
    failures.value = await getBatchFailures(activeBatchId.value);
    report.value = (await getImportReport(activeBatchId.value)) as unknown as Record<string, unknown>;
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

/** v4.7.0：书名改名（slug 不变）。前端只拦空名和超长，其余由服务端判。 */
const renameOpen = ref(false);
const renameDraft = ref("");
const renaming = ref(false);
const renameError = ref<string | null>(null);

function startRename(): void {
  renameDraft.value = detail.value?.name ?? "";
  renameError.value = null;
  renameOpen.value = true;
}

async function saveRename(): Promise<void> {
  if (renaming.value) return;
  const name = renameDraft.value.trim();
  if (!name) {
    renameError.value = "名称不能为空";
    return;
  }
  if (name.length > 200) {
    renameError.value = "名称最多 200 个字";
    return;
  }
  renaming.value = true;
  renameError.value = null;
  try {
    const out = await renameSpace(props.spaceId, renameDraft.value);
    if (detail.value) detail.value = { ...detail.value, name: out.name };
    renameOpen.value = false;
    message.success(out.changed ? `已改名为「${out.name}」` : "名称没有变化");
  } catch (err) {
    renameError.value = toApiError(err).message;
  } finally {
    renaming.value = false;
  }
}

async function refresh(): Promise<void> {
  loading.value = true;
  try {
    const [spaceData, treeData, batchData] = await Promise.all([
      getSpace(props.spaceId),
      getSpaceTree(props.spaceId),
      listImportBatches(),
    ]);
    detail.value = spaceData;
    tree.value = treeData.items;
    batches.value = (batchData as unknown as { id: string; label: string | null; status: string; created_at: string }[])
      .filter((b) => b.id);
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    loading.value = false;
  }
}

onMounted(refresh);
onBeforeUnmount(stopPolling);
watch(() => props.spaceId, () => {
  stopPolling();
  activeBatchId.value = "";
  progress.value = null;
  failures.value = null;
  void refresh();
});

async function onUpload(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  uploading.value = true;
  uploadPercent.value = 0;
  try {
    const result = await uploadImportZip(file, props.spaceId, {
      onProgress: (p) => {
        uploadPercent.value = p;
      },
    });
    const payload = result as unknown as {
      unchanged?: boolean;
      message?: string;
      batch_id?: string;
      dispatched?: boolean;
    };
    if (payload.unchanged) {
      message.info(payload.message ?? "已导入，无变更");
    } else if (payload.dispatched === false) {
      // 派发失败：批次已被标为 failed，不能让站长以为在后台跑着。
      message.error(payload.message ?? "导入任务派发失败，请稍后重试");
    } else if (payload.dispatched) {
      // 后台导入：字节已到达，解析入库在 worker 里继续，下面会轮询进度。
      message.success("已加入后台导入队列，正在处理，可在此查看进度");
    } else {
      message.success("上传完成");
    }
    if (payload.batch_id) startPolling(payload.batch_id);
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    uploading.value = false;
    input.value = "";
  }
}

async function onDelete(node: SpaceTreeNode): Promise<void> {
  if (!window.confirm(`确定删除「${node.title}」？删除后读者不可见，但可在此恢复。`)) return;
  try {
    await softDeleteNode(node.id);
    message.success("已删除（可恢复）");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function onRestore(node: SpaceTreeNode): Promise<void> {
  try {
    await restoreNode(node.id);
    message.success("已恢复");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

function pickReplace(node: SpaceTreeNode): void {
  replaceTarget.value = node;
  replaceInput.value?.click();
}

async function onReplaceFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  const node = replaceTarget.value;
  if (!file || !node) return;
  try {
    await replaceNode(node.id, file);
    message.success("已替换，旧版本已归档（保留最近 3 版）");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    input.value = "";
    replaceTarget.value = null;
  }
}

async function onVersions(node: SpaceTreeNode): Promise<void> {
  versionNode.value = node.id;
  try {
    versions.value = (await listVersions(node.id)).items;
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function onCopyFailures(): Promise<void> {
  if (!failures.value?.text) return;
  try {
    await navigator.clipboard.writeText(failures.value.text);
    message.success("失败清单已复制");
  } catch {
    message.warning("浏览器拒绝了剪贴板访问，请手动选中复制");
  }
}

async function onRetry(): Promise<void> {
  if (!activeBatchId.value) return;
  try {
    const result = await retryBatch(activeBatchId.value);
    message.info(result.message);
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function onCleanup(): Promise<void> {
  try {
    const result = await cleanupTemp();
    message.info(result.message);
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

function fmtDate(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString("zh-CN", { hour12: false }) : "—";
}
</script>

<template>
  <div class="bd-view">
    <header class="bd-head">
      <div>
        <form v-if="renameOpen" class="bd-rename" data-test="bd-rename-form" @submit.prevent="saveRename">
          <input
            v-model="renameDraft"
            class="bd-rename__input"
            type="text"
            aria-label="新书名"
            maxlength="220"
            data-test="bd-rename-input"
            @input="renameError = null"
          />
          <NButton size="small" type="primary" attr-type="submit" :loading="renaming" data-test="bd-rename-save">
            保存
          </NButton>
          <NButton size="small" :disabled="renaming" @click="renameOpen = false">取消</NButton>
          <p v-if="renameError" class="bd-rename__err" role="alert" data-test="bd-rename-error">{{ renameError }}</p>
        </form>
        <h1 v-else class="bd-title">
          {{ detail?.name ?? "书籍详情" }}
          <NButton v-if="detail" size="tiny" quaternary data-test="bd-rename" @click="startRename">改名</NButton>
        </h1>
        <p v-if="detail" class="bd-sub">
          文档 {{ detail.documents }} · 标签 {{ detail.tags }} · 图谱节点 {{ detail.graph_nodes }}
        </p>
      </div>
      <div class="bd-head__actions">
        <NButton type="primary" data-test="bd-upload" :loading="uploading" @click="fileInput?.click()">
          新增文件（zip）
        </NButton>
        <NButton size="small" data-test="bd-cleanup" @click="onCleanup">清理残留临时目录</NButton>
      </div>
      <input ref="fileInput" type="file" accept=".zip" hidden data-test="bd-upload-input" @change="onUpload" />
      <input ref="replaceInput" type="file" accept=".md,.base" hidden data-test="bd-replace-input" @change="onReplaceFile" />
    </header>

    <section v-if="uploading || progress" class="bd-progress">
      <NProgress :percentage="uploading ? uploadPercent : stagePercent" />
      <ol class="bd-stages">
        <li
          v-for="(stage, i) in progress?.stages ?? ['extract', 'dedupe', 'persist', 'reindex']"
          :key="stage"
          data-test="bd-stage"
          class="bd-stage"
          :class="{ 'bd-stage--done': progress ? i < progress.completed_stages : false }"
        >
          {{ STAGE_LABELS[stage] ?? stage }}
        </li>
      </ol>
      <p v-if="progress" class="bd-progress__meta">
        状态 {{ progress.status }} · 已处理 {{ progress.processed }} 条
        （新增 {{ progress.added }} / 更新 {{ progress.updated }} / 跳过 {{ progress.skipped }} / 失败 {{ progress.failed }}）
      </p>
    </section>

    <NSpin :show="loading">
      <section class="bd-tree">
        <div class="bd-tree__bar">
          <h2 class="bd-section">文件树</h2>
          <label class="bd-toggle">
            <input v-model="hideDeleted" type="checkbox" data-test="bd-hide-deleted" />
            隐藏已删除
          </label>
        </div>
        <table class="bd-table">
          <thead>
            <tr><th>路径</th><th>类型</th><th>状态</th><th>更新时间</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr
              v-for="node in visibleTree"
              :key="node.id"
              data-test="bd-node"
              :class="{ 'bd-node--deleted': node.deleted_at }"
            >
              <td>{{ node.path }}</td>
              <td>{{ node.kind }}</td>
              <td>
                <NTag v-if="node.deleted_at" size="small" type="error">已删除</NTag>
                <NTag v-else size="small">{{ node.published_status }}</NTag>
              </td>
              <td>{{ fmtDate(node.updated_at) }}</td>
              <td class="bd-ops">
                <template v-if="node.deleted_at">
                  <NButton size="tiny" data-test="bd-restore" @click="onRestore(node)">恢复</NButton>
                </template>
                <template v-else>
                  <NButton size="tiny" data-test="bd-replace" @click="pickReplace(node)">替换</NButton>
                  <NButton size="tiny" type="error" secondary data-test="bd-delete" @click="onDelete(node)">
                    删除
                  </NButton>
                </template>
                <NButton size="tiny" quaternary data-test="bd-versions" @click="onVersions(node)">
                  版本历史
                </NButton>
              </td>
            </tr>
            <tr v-if="visibleTree.length === 0">
              <td colspan="5" class="bd-empty">这本书还没有文件。</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section v-if="versionNode" class="bd-versions">
        <h2 class="bd-section">版本历史（保留最近 3 版）</h2>
        <pre class="bd-json">{{ JSON.stringify(versions, null, 2) }}</pre>
      </section>

      <section class="bd-log">
        <h2 class="bd-section">任务日志</h2>
        <div class="bd-log__bar">
          <select v-model="activeBatchId" class="bd-select" data-test="bd-batch-select" @change="loadFailures">
            <option value="">选择批次</option>
            <option v-for="b in batches" :key="b.id" :value="b.id">
              {{ b.label ?? b.id }} · {{ b.status }}
            </option>
          </select>
          <NButton size="tiny" data-test="bd-retry" :disabled="!activeBatchId" @click="onRetry">
            重试本次任务（断点续跑）
          </NButton>
        </div>

        <template v-if="failures">
          <p v-if="failures.items.length" class="bd-fail-stage">
            失败阶段：{{ failures.stage === "extract" ? "解压" : "入库" }} · 共 {{ failures.items.length }} 条
          </p>
          <pre v-if="failures.items.length" class="bd-failures" data-test="bd-failures">{{ failures.text }}</pre>
          <NButton
            v-if="failures.items.length"
            size="tiny"
            data-test="bd-copy-failures"
            @click="onCopyFailures"
          >
            复制失败清单
          </NButton>
          <p v-else class="bd-empty">本次任务没有失败条目。</p>
        </template>
      </section>
    </NSpin>
  </div>
</template>

<style scoped>
.bd-view { padding: var(--sp-5); overflow-y: auto; height: 100%; }
.bd-head { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: var(--sp-3); padding-bottom: var(--sp-3); border-bottom: 1px solid var(--c-border); }
.bd-title { margin: 0; font-size: var(--fs-xl); display: flex; align-items: center; gap: var(--sp-2); }
.bd-rename { display: flex; flex-wrap: wrap; align-items: center; gap: var(--sp-2); }
.bd-rename__input { min-width: 260px; min-height: 34px; padding: 0 var(--sp-2); border: 1px solid var(--c-border); border-radius: var(--r-md); background: var(--c-bg); color: var(--c-text); font: inherit; font-size: var(--fs-lg); }
.bd-rename__err { flex-basis: 100%; margin: 0; font-size: var(--fs-sm); color: var(--c-danger); }
.bd-sub { margin: var(--sp-1) 0 0; font-size: var(--fs-sm); color: var(--c-text-muted); }
.bd-head__actions { display: flex; gap: var(--sp-2); }
.bd-section { margin: var(--sp-5) 0 var(--sp-2); font-size: var(--fs-lg); }

.bd-progress { margin-top: var(--sp-4); padding: var(--sp-3); background: var(--c-bg-elev); border: 1px solid var(--c-border); border-radius: var(--r-md); }
.bd-stages { display: flex; gap: var(--sp-4); padding: 0; margin: var(--sp-3) 0 0; list-style: none; font-size: var(--fs-sm); }
.bd-stage { color: var(--c-text-faint); }
.bd-stage--done { color: var(--c-success); font-weight: 600; }
.bd-progress__meta { margin: var(--sp-2) 0 0; font-size: var(--fs-xs); color: var(--c-text-muted); }

.bd-tree__bar { display: flex; align-items: center; justify-content: space-between; }
.bd-toggle { display: flex; gap: var(--sp-1); align-items: center; font-size: var(--fs-sm); color: var(--c-text-muted); }

.bd-table { width: 100%; font-size: var(--fs-sm); border-collapse: collapse; }
.bd-table th, .bd-table td { padding: var(--sp-2); text-align: left; border-bottom: 1px solid var(--c-border); }
.bd-table th { color: var(--c-text-muted); font-weight: 600; }
.bd-node--deleted td { color: var(--c-text-faint); background: var(--c-bg-sunken); }
.bd-ops { display: flex; gap: var(--sp-1); }
.bd-empty { color: var(--c-text-faint); text-align: center; }

.bd-json, .bd-failures { max-height: 220px; padding: var(--sp-3); margin: 0 0 var(--sp-2); overflow: auto; font-size: var(--fs-xs); background: var(--c-bg-sunken); border-radius: var(--r-sm); }
.bd-log__bar { display: flex; gap: var(--sp-2); align-items: center; margin-bottom: var(--sp-2); }
.bd-select { height: 30px; padding: 0 var(--sp-2); font: inherit; font-size: var(--fs-sm); color: var(--c-text); background: var(--c-bg-elev); border: 1px solid var(--c-border); border-radius: var(--r-sm); }
.bd-fail-stage { margin: 0 0 var(--sp-2); font-size: var(--fs-sm); color: var(--c-warning); }
</style>