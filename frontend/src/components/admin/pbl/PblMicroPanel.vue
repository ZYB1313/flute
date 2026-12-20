<script setup lang="ts">
/** 微项目队列：待审优先；审核是显式动作，编辑在同一个工作区内完成。 */
import { computed, onMounted, ref, watch } from "vue";

import {
  deletePblMicro,
  getPblMicro,
  getPblTemplate,
  listPblMicros,
  listPblSources,
  PBL_MICRO_STATUS_LABELS,
  PBL_SOURCE_STATUS_LABELS,
  reviewPblMicros,
  type PblMeta,
  type PblMicroPack,
  type PblMicroRow,
  type PblMicroStatus,
  type PblSourceRow,
} from "@/api/adminPbl";
import { toApiError } from "@/api/client";
import PblMicroEditor from "./PblMicroEditor.vue";

type ReviewAction = "publish" | "submit" | "reject" | "archive";
type RowAction = ReviewAction | "delete";
interface MenuAction {
  action: RowAction;
  label: string;
  danger?: boolean;
  primary?: boolean;
}

interface EditorState {
  key?: number;
  id: string | null;
  pack: PblMicroPack;
  blockers: string[];
  warnings: string[];
  origin: string;
  status?: PblMicroStatus;
}

const props = defineProps<{
  meta: PblMeta;
  incomingDraft?: { pack: PblMicroPack; nonce: number } | null;
}>();
const emit = defineEmits<{ changed: []; draftConsumed: [] }>();

const rows = ref<PblMicroRow[]>([]);
const sources = ref<PblSourceRow[]>([]);
const loading = ref(true);
const error = ref("");
const flash = ref("");
const actionError = ref("");
const actingId = ref<string | null>(null);
const confirmKey = ref<string | null>(null);

const q = ref("");
const status = ref<string>("");
const note = ref("");
const page = ref(1);
const pages = ref(1);
const total = ref(0);
const size = 12;

const editor = ref<EditorState | null>(null);
const opening = ref(false);
let editorKey = 0;

const statusOptions = computed(() => [
  { value: "", label: "全部状态" },
  ...Object.entries(PBL_MICRO_STATUS_LABELS).map(([value, label]) => ({ value, label })),
]);

function statusBadge(value: PblMicroStatus): string {
  if (value === "published") return "pblx-badge pblx-badge--ok";
  if (value === "pending") return "pblx-badge pblx-badge--wait";
  if (value === "archived") return "pblx-badge pblx-badge--bad";
  return "pblx-badge";
}

function originLabel(value: string): string {
  return ({ manual: "手工", import: "导入", ai: "AI 草稿", starter: "起步包" } as Record<string, string>)[value] ?? value;
}

function fmtTime(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString("zh-CN", { hour12: false });
}

async function loadList(): Promise<void> {
  loading.value = true;
  error.value = "";
  try {
    const data = await listPblMicros({
      status: status.value || undefined,
      q: q.value.trim() || undefined,
      page: page.value,
      size,
    });
    rows.value = data.items;
    total.value = data.meta.total;
    pages.value = data.meta.pages;
    page.value = data.meta.page;
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

async function loadSources(): Promise<void> {
  try {
    sources.value = (await listPblSources()).items;
  } catch (err) {
    actionError.value = `内容源列表加载失败：${toApiError(err).message}`;
  }
}

async function search(): Promise<void> {
  page.value = 1;
  flash.value = "";
  await loadList();
}

async function reset(): Promise<void> {
  q.value = "";
  status.value = "";
  page.value = 1;
  await loadList();
}

async function go(next: number): Promise<void> {
  if (next < 1 || next > pages.value || loading.value) return;
  page.value = next;
  confirmKey.value = null;
  await loadList();
}

function openState(state: EditorState): void {
  editor.value = { ...state, key: ++editorKey };
  confirmKey.value = null;
  actionError.value = "";
}

async function edit(row: PblMicroRow): Promise<void> {
  if (opening.value) return;
  opening.value = true;
  actionError.value = "";
  flash.value = "";
  try {
    const detail = await getPblMicro(row.id);
    openState({
      id: detail.id,
      pack: detail.pack,
      blockers: detail.blockers,
      warnings: detail.warnings,
      origin: originLabel(detail.origin),
      status: detail.status,
    });
  } catch (err) {
    actionError.value = toApiError(err).message;
  } finally {
    opening.value = false;
  }
}

async function createFromTemplate(): Promise<void> {
  if (opening.value) return;
  opening.value = true;
  actionError.value = "";
  flash.value = "";
  try {
    const template = await getPblTemplate();
    const sample = template.micros[0];
    if (!sample) throw new Error("内置模板没有可用的微项目");
    const pack = JSON.parse(JSON.stringify(sample)) as PblMicroPack;
    const suffix = Date.now().toString(36).slice(-4);
    pack.code = `new-micro-${suffix}`;
    pack.title = "";
    pack.hook = "";
    pack.question = "";
    pack.tags = [];
    pack.demo_md = "";
    openState({
      id: null,
      pack,
      blockers: [],
      warnings: ["新建已带入内置示例的结构；请把标题、情境、知识点与三幕内容改成你的问题。"],
      origin: "内置模板",
    });
  } catch (err) {
    actionError.value = toApiError(err).message;
  } finally {
    opening.value = false;
  }
}

function actionsFor(value: PblMicroStatus): MenuAction[] {
  if (value === "pending") {
    return [
      { action: "publish", label: "通过并发布", primary: true },
      { action: "reject", label: "退回修改", danger: true },
    ];
  }
  if (value === "published") {
    return [{ action: "archive", label: "下架", danger: true }];
  }
  if (value === "archived") {
    return [
      { action: "submit", label: "重新提交审核", primary: true },
      { action: "delete", label: "删除", danger: true },
    ];
  }
  return [
    { action: "submit", label: "提交审核", primary: true },
    { action: "delete", label: "删除", danger: true },
  ];
}

function actionLabel(action: RowAction): string {
  return { publish: "发布", submit: "提交审核", reject: "退回修改", archive: "下架", delete: "删除" }[action];
}

function confirmLabel(action: RowAction): string {
  return {
    publish: "确认发布",
    submit: "确认提交审核",
    reject: "确认退回修改",
    archive: "确认下架",
    delete: "确认永久删除",
  }[action];
}

function needsConfirm(action: RowAction): boolean {
  return action === "reject" || action === "archive" || action === "delete";
}

async function runAction(row: PblMicroRow, action: RowAction): Promise<void> {
  if (actingId.value) return;
  actionError.value = "";
  flash.value = "";
  const key = `${row.id}:${action}`;
  if (needsConfirm(action) && confirmKey.value !== key) {
    confirmKey.value = key;
    return;
  }
  if (action === "reject" && !note.value.trim()) {
    actionError.value = "退回修改时请先在审核备注里写清楚要改什么。";
    return;
  }
  confirmKey.value = null;
  actingId.value = row.id;
  try {
    if (action === "delete") {
      await deletePblMicro(row.id);
      flash.value = `已删除「${row.title}」。`;
    } else {
      const data = await reviewPblMicros({
        ids: [row.id],
        action,
        note: note.value.trim() || undefined,
      });
      const result = data.results[0];
      if (!result?.ok) {
        actionError.value = `${row.title}：${result?.reasons.join("；") || "没有完成审核"}`;
        return;
      }
      flash.value = `「${row.title}」已${actionLabel(action)}。`;
      note.value = "";
    }
    if (rows.value.length === 1 && page.value > 1) page.value -= 1;
    await Promise.all([loadList(), loadSources()]);
    emit("changed");
  } catch (err) {
    actionError.value = toApiError(err).message;
  } finally {
    actingId.value = null;
  }
}

async function onSaved(payload: { id?: string; created: boolean; warnings: string[] }): Promise<void> {
  const name = editor.value?.pack.title || editor.value?.pack.code || "微项目";
  editor.value = null;
  page.value = 1;
  flash.value = payload.created
    ? `「${name}」已保存并进入待审核，学生端暂不可见。`
    : `「${name}」已保存${payload.warnings.length ? `；${payload.warnings[0]}` : ""}。`;
  await Promise.all([loadList(), loadSources()]);
  emit("changed");
}

watch(
  () => props.incomingDraft,
  (draft) => {
    if (!draft) return;
    openState({
      id: null,
      pack: draft.pack,
      blockers: [],
      warnings: ["这是 AI 草稿，尚未入库。请核对改写、知识点、答案和出处后保存。"],
      origin: "AI 拆解草稿",
    });
    emit("draftConsumed");
  },
  { immediate: true },
);

onMounted(() => {
  void Promise.all([loadList(), loadSources()]);
});
</script>

<template>
  <PblMicroEditor
    v-if="editor"
    :key="editor.key"
    :meta="meta"
    :sources="sources"
    :initial="editor.pack"
    :micro-id="editor.id"
    :blockers="editor.blockers"
    :warnings="editor.warnings"
    :origin="editor.origin"
    @saved="onSaved"
    @cancel="editor = null"
  />

  <div v-else class="pblx-panel" data-test="pbl-micro-panel">
    <div class="pblx-panel__head">
      <div>
        <h2>微项目</h2>
        <p>
          先看“待审核”，再用真实内容做决定。发布前请确认出处、知识点复习问答与每一步提示齐备；
          已经有人学过的内容只能下架，不能永久删除。
        </p>
      </div>
      <div class="pblx-actions">
        <button type="button" class="pblx-btn" :disabled="loading" @click="loadList">刷新</button>
        <button
          type="button"
          class="pblx-btn pblx-btn--primary"
          :disabled="opening"
          data-test="pbl-micro-new"
          @click="createFromTemplate"
        >
          {{ opening ? "正在准备…" : "＋ 新建微项目" }}
        </button>
      </div>
    </div>

    <p v-if="flash" class="pblx-notice pblx-notice--success" role="status" data-test="pbl-micro-flash">{{ flash }}</p>
    <p v-if="actionError" class="pblx-notice pblx-notice--error" role="alert" data-test="pbl-micro-error">{{ actionError }}</p>

    <form class="pblx-toolbar" @submit.prevent="search">
      <div class="pblx-field pblx-toolbar__grow">
        <label for="pbl-micro-search">搜索标题、code 或知识点</label>
        <input
          id="pbl-micro-search"
          v-model="q"
          class="pblx-input"
          data-test="pbl-micro-search"
          type="search"
          maxlength="60"
          placeholder="例如 贝叶斯 / risk-flag"
        />
      </div>
      <div class="pblx-field">
        <label for="pbl-micro-status">状态</label>
        <select id="pbl-micro-status" v-model="status" class="pblx-select" data-test="pbl-micro-status">
          <option v-for="item in statusOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
      </div>
      <button type="submit" class="pblx-btn pblx-btn--primary" :disabled="loading" data-test="pbl-micro-search-go">筛选</button>
      <button type="button" class="pblx-btn pblx-btn--ghost" :disabled="loading" data-test="pbl-micro-reset" @click="reset">清空条件</button>
    </form>

    <div class="pblx-field">
      <label for="pbl-micro-note">审核备注（退回时必填，随操作写入审计）</label>
      <input
        id="pbl-micro-note"
        v-model="note"
        class="pblx-input"
        data-test="pbl-review-note"
        maxlength="500"
        placeholder="例如：第 3 步提示直接给出了答案，请改成反问。"
      />
    </div>

    <div v-if="loading" class="pblx-loading" role="status">
      <span class="pblx-spinner" aria-hidden="true" />正在读取微项目…
    </div>
    <div v-else-if="error" class="pblx-empty" role="alert">
      <strong>列表没有加载出来</strong>
      <span>{{ error }}</span>
      <button type="button" class="pblx-btn" @click="loadList">重试</button>
    </div>
    <div v-else-if="rows.length === 0" class="pblx-empty" data-test="pbl-micro-empty">
      <strong>这里没有符合条件的微项目</strong>
      <span>可以清空筛选条件，或新建一个；也可以先去“导入与导出”装载起步内容包。</span>
      <button type="button" class="pblx-btn" @click="reset">清空条件</button>
    </div>
    <template v-else>
      <div class="pblx-pager">
        <span data-test="pbl-micro-total">共 {{ total }} 个 · 第 {{ page }} / {{ pages }} 页</span>
        <span>本页 {{ rows.length }} 个</span>
      </div>
      <ul class="pblx-records" data-test="pbl-micro-list">
        <li
          v-for="row in rows"
          :key="row.id"
          class="pblx-record"
          :class="{ 'pblx-record--selected': confirmKey?.startsWith(`${row.id}:`) }"
          data-test="pbl-micro-row"
          :data-code="row.code"
        >
          <div class="pblx-record__top">
            <div style="min-width: 0">
              <h3 class="pblx-record__title">{{ row.title }}</h3>
              <div class="pblx-record__meta">
                <span class="pblx-badge" :class="statusBadge(row.status)">{{ PBL_MICRO_STATUS_LABELS[row.status] }}</span>
                <span class="pblx-mono">{{ row.code }}</span>
                <span>{{ row.subject }} · {{ row.dimension }} · {{ row.difficulty }} · {{ row.minutes }} 分钟</span>
              </div>
            </div>
            <div class="pblx-record__meta" style="margin-top: 0">
              <span>{{ originLabel(row.origin) }} · v{{ row.version }}</span>
              <span>{{ fmtTime(row.updated_at) }}</span>
            </div>
          </div>
          <div v-if="row.knowledge.length || row.tags.length" class="pblx-tag-list" style="margin-top: 12px">
            <span v-for="item in row.knowledge" :key="`k-${item}`" class="pblx-badge pblx-badge--project">{{ item }}</span>
            <span v-for="item in row.tags" :key="`t-${item}`" class="pblx-badge"># {{ item }}</span>
          </div>
          <p v-if="row.source" class="pblx-record__body">
            出处：{{ row.source }}
            <span
              v-if="row.source_status"
              class="pblx-badge"
              :class="row.source_status === 'approved' ? 'pblx-badge--ok' : row.source_status === 'pending' ? 'pblx-badge--wait' : 'pblx-badge--bad'"
            >
              {{ PBL_SOURCE_STATUS_LABELS[row.source_status as keyof typeof PBL_SOURCE_STATUS_LABELS] ?? row.source_status }}
            </span>
          </p>
          <p v-if="row.review_note" class="pblx-notice pblx-notice--warning" style="margin-top: 12px">
            退回备注：{{ row.review_note }}
          </p>
          <div class="pblx-record__foot">
            <span class="pblx-muted" style="font-size: var(--fs-sm)">
              {{ row.starts }} 人开始 · {{ row.completed }} 人完成
            </span>
            <div class="pblx-actions">
              <button
                type="button"
                class="pblx-btn pblx-btn--small"
                :disabled="opening"
                :data-test="`pbl-micro-edit-${row.code}`"
                @click="edit(row)"
              >
                编辑
              </button>
              <button
                v-for="item in actionsFor(row.status)"
                :key="item.action"
                type="button"
                class="pblx-btn pblx-btn--small"
                :class="{ 'pblx-btn--primary': item.primary || (needsConfirm(item.action) && confirmKey === `${row.id}:${item.action}`), 'pblx-btn--danger': item.danger && confirmKey !== `${row.id}:${item.action}` }"
                :disabled="actingId === row.id"
                :data-test="`pbl-micro-${item.action}-${row.code}`"
                @click="runAction(row, item.action)"
              >
                {{ actingId === row.id && confirmKey === null ? "处理中…" : confirmKey === `${row.id}:${item.action}` ? confirmLabel(item.action) : item.label }}
              </button>
              <button
                v-if="confirmKey === `${row.id}:reject` || confirmKey === `${row.id}:archive` || confirmKey === `${row.id}:delete`"
                type="button"
                class="pblx-btn pblx-btn--ghost pblx-btn--small"
                @click="confirmKey = null"
              >
                取消
              </button>
            </div>
          </div>
          <p v-if="confirmKey === `${row.id}:delete`" class="pblx-inline-confirm" style="margin: 12px 0 0">
            删除后无法恢复；已有学习记录的微项目会被服务端拒绝，应改为“下架”。再点一次“确认永久删除”才会执行。
          </p>
        </li>
      </ul>
      <div class="pblx-pager">
        <button type="button" class="pblx-btn pblx-btn--small" :disabled="page <= 1 || loading" data-test="pbl-micro-prev" @click="go(page - 1)">上一页</button>
        <span>{{ page }} / {{ pages }}</span>
        <button type="button" class="pblx-btn pblx-btn--small" :disabled="page >= pages || loading" data-test="pbl-micro-next" @click="go(page + 1)">下一页</button>
      </div>
    </template>
  </div>
</template>
