<script setup lang="ts">
/** 学习路径：只是已发布微项目的聚合视图，按 code 新建或覆盖。 */
import { computed, onMounted, ref } from "vue";

import {
  deletePblPath,
  listPblMicros,
  listPblPaths,
  savePblPath,
  type PblPathRow,
  type PblPathSpec,
} from "@/api/adminPbl";
import { toApiError } from "@/api/client";

const emit = defineEmits<{ changed: [] }>();

const items = ref<PblPathRow[]>([]);
const microOptions = ref<{ code: string; title: string }[]>([]);
const loading = ref(true);
const error = ref("");
const flash = ref("");
const actionError = ref("");
const deletingId = ref<string | null>(null);
const confirmDelete = ref<string | null>(null);

const editingCode = ref<string | null>(null);
const showForm = ref(false);
const form = ref<PblPathSpec>(blankPath());
const itemsText = ref("");
const formErrors = ref<string[]>([]);
const formWarnings = ref<string[]>([]);
const saving = ref(false);

function blankPath(): PblPathSpec {
  return { code: "", title: "", intro: "", items: [], ordinal: 0, published: false };
}

const selectedItems = computed(() =>
  itemsText.value
    .split(/[\n,，]+/)
    .map((code) => code.trim())
    .filter(Boolean),
);
function statusLabel(value: string): string {
  return ({ published: "已发布", pending: "待审核", draft: "草稿", archived: "已下架", missing: "找不到" } as Record<string, string>)[value] ?? value;
}

function statusBadge(value: string): string {
  if (value === "published") return "pblx-badge pblx-badge--ok";
  if (value === "pending") return "pblx-badge pblx-badge--wait";
  if (value === "archived" || value === "missing") return "pblx-badge pblx-badge--bad";
  return "pblx-badge";
}

async function load(): Promise<void> {
  loading.value = true;
  error.value = "";
  try {
    const [paths, micros] = await Promise.all([listPblPaths(), listPblMicros({ size: 200 })]);
    items.value = paths.items;
    microOptions.value = micros.items.map((m) => ({ code: m.code, title: m.title }));
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

function openNew(): void {
  editingCode.value = null;
  form.value = blankPath();
  itemsText.value = "";
  formErrors.value = [];
  formWarnings.value = [];
  actionError.value = "";
  flash.value = "";
  showForm.value = true;
}

function edit(row: PblPathRow): void {
  editingCode.value = row.code;
  form.value = {
    code: row.code,
    title: row.title,
    intro: row.intro,
    items: [...row.items],
    ordinal: row.ordinal,
    published: row.published,
  };
  itemsText.value = row.items.join("\n");
  formErrors.value = [];
  formWarnings.value = [];
  actionError.value = "";
  flash.value = "";
  showForm.value = true;
}

function addMicro(code: string): void {
  if (selectedItems.value.includes(code) || selectedItems.value.length >= 12) return;
  itemsText.value = [...selectedItems.value, code].join("\n");
}

async function save(): Promise<void> {
  if (saving.value) return;
  saving.value = true;
  formErrors.value = [];
  formWarnings.value = [];
  actionError.value = "";
  try {
    const spec: PblPathSpec = {
      code: form.value.code.trim(),
      title: form.value.title.trim(),
      intro: form.value.intro.trim(),
      items: [...new Set(selectedItems.value)],
      ordinal: Number(form.value.ordinal) || 0,
      published: Boolean(form.value.published),
    };
    const result = await savePblPath(spec);
    formWarnings.value = result.warnings;
    if (!result.ok) {
      formErrors.value = result.errors;
      return;
    }
    flash.value = `路径「${spec.title}」已保存。${spec.published ? "已标记为发布；其中的微项目仍需各自已发布。" : "当前未发布。"}`;
    showForm.value = false;
    editingCode.value = null;
    await load();
    emit("changed");
  } catch (err) {
    formErrors.value = [toApiError(err).message];
  } finally {
    saving.value = false;
  }
}

async function remove(row: PblPathRow): Promise<void> {
  if (deletingId.value) return;
  if (confirmDelete.value !== row.id) {
    confirmDelete.value = row.id;
    return;
  }
  confirmDelete.value = null;
  deletingId.value = row.id;
  actionError.value = "";
  flash.value = "";
  try {
    await deletePblPath(row.id);
    flash.value = `已删除路径「${row.title}」。`;
    await load();
    emit("changed");
  } catch (err) {
    actionError.value = toApiError(err).message;
  } finally {
    deletingId.value = null;
  }
}

onMounted(load);
</script>

<template>
  <div class="pblx-panel" data-test="pbl-path-panel">
    <div class="pblx-panel__head">
      <div>
        <h2>学习路径</h2>
        <p>把一个知识点族的 2–12 个微项目串成一条可选的推荐路线。每个微项目仍能独立完成。</p>
      </div>
      <div class="pblx-actions">
        <button type="button" class="pblx-btn" :disabled="loading" @click="load">刷新</button>
        <button type="button" class="pblx-btn pblx-btn--primary" data-test="pbl-path-new" @click="openNew">＋ 新建路径</button>
      </div>
    </div>

    <p v-if="flash" class="pblx-notice pblx-notice--success" role="status" data-test="pbl-path-flash">{{ flash }}</p>
    <p v-if="actionError" class="pblx-notice pblx-notice--error" role="alert" data-test="pbl-path-error">{{ actionError }}</p>

    <section v-if="showForm" class="pblx-card pblx-card--accent">
      <div class="pblx-section-title">
        <h3>{{ editingCode ? `编辑路径 · ${editingCode}` : "新建学习路径" }}</h3>
        <span class="pblx-muted">保存时会校验微项目 code 是否存在。</span>
      </div>
      <div v-if="formErrors.length" class="pblx-notice pblx-notice--error" role="alert" style="margin-bottom: 16px">
        <ul class="pblx-issues">
          <li v-for="msg in formErrors" :key="msg">{{ msg }}</li>
        </ul>
      </div>
      <div v-if="formWarnings.length" class="pblx-notice pblx-notice--warning" role="status" style="margin-bottom: 16px">
        <ul class="pblx-issues">
          <li v-for="msg in formWarnings" :key="msg">{{ msg }}</li>
        </ul>
      </div>
      <form class="pblx-stack" @submit.prevent="save">
        <div class="pblx-form-grid pblx-form-grid--three">
          <div class="pblx-field">
            <label for="pbl-path-code">路径编码 code *</label>
            <input id="pbl-path-code" v-model="form.code" class="pblx-input pblx-mono" data-test="pbl-path-code" :disabled="Boolean(editingCode)" placeholder="例如 probability-core" autocomplete="off" />
          </div>
          <div class="pblx-field" style="grid-column: span 2">
            <label for="pbl-path-title">路径标题 *</label>
            <input id="pbl-path-title" v-model="form.title" class="pblx-input" data-test="pbl-path-title" maxlength="120" />
          </div>
          <div class="pblx-field pblx-span-2">
            <label for="pbl-path-intro">路径简介</label>
            <textarea id="pbl-path-intro" v-model="form.intro" class="pblx-textarea" data-test="pbl-path-intro" rows="3" maxlength="1000" />
          </div>
          <div class="pblx-field">
            <label for="pbl-path-ordinal">排序值（越小越靠前）</label>
            <input id="pbl-path-ordinal" v-model.number="form.ordinal" class="pblx-input" type="number" step="1" data-test="pbl-path-ordinal" />
          </div>
          <div class="pblx-field pblx-span-2">
            <label for="pbl-path-items">微项目 code（每行一个，2–12 个）*</label>
            <textarea id="pbl-path-items" v-model="itemsText" class="pblx-textarea pblx-mono" data-test="pbl-path-items" rows="5" spellcheck="false" placeholder="risk-flag&#10;trend-decay" />
            <span class="pblx-field__help">已填 {{ selectedItems.length }} 个。下方可点已有微项目快速追加：</span>
          </div>
        </div>
        <div class="pblx-tag-list">
          <button
            v-for="micro in microOptions"
            :key="micro.code"
            type="button"
            class="pblx-badge"
            :class="selectedItems.includes(micro.code) ? 'pblx-badge--project' : ''"
            style="min-height: 34px; border-color: var(--c-border); cursor: pointer"
            :title="micro.title"
            :data-test="`pbl-path-add-${micro.code}`"
            :disabled="selectedItems.includes(micro.code) || selectedItems.length >= 12"
            @click="addMicro(micro.code)"
          >
            {{ selectedItems.includes(micro.code) ? "✓" : "＋" }} {{ micro.code }}
          </button>
          <span v-if="microOptions.length === 0" class="pblx-hint">还没有微项目可加入路径。</span>
        </div>
        <label class="pblx-check">
          <input v-model="form.published" type="checkbox" data-test="pbl-path-published" />
          发布这条路径（聚合页可见；其中的微项目仍按各自状态显示）
        </label>
        <div class="pblx-actions">
          <button type="submit" class="pblx-btn pblx-btn--primary" :disabled="saving" data-test="pbl-path-save">
            {{ saving ? "正在保存…" : "校验并保存路径" }}
          </button>
          <button type="button" class="pblx-btn pblx-btn--ghost" :disabled="saving" data-test="pbl-path-cancel" @click="showForm = false">取消</button>
        </div>
      </form>
    </section>

    <div v-if="loading" class="pblx-loading" role="status">
      <span class="pblx-spinner" aria-hidden="true" />正在读取路径…
    </div>
    <div v-else-if="error" class="pblx-empty" role="alert">
      <strong>路径没有加载出来</strong>
      <span>{{ error }}</span>
      <button type="button" class="pblx-btn" @click="load">重试</button>
    </div>
    <div v-else-if="items.length === 0" class="pblx-empty" data-test="pbl-path-empty">
      <strong>还没有学习路径</strong>
      <span>新建一条，把同知识点族的 2–12 个微项目串起来；也可以从“导入与导出”的内容包里带入。</span>
      <button type="button" class="pblx-btn pblx-btn--primary" @click="openNew">新建第一条路径</button>
    </div>
    <ul v-else class="pblx-records" data-test="pbl-path-list">
      <li v-for="row in items" :key="row.id" class="pblx-record" data-test="pbl-path-row" :data-code="row.code">
        <div class="pblx-record__top">
          <div style="min-width: 0">
            <h3 class="pblx-record__title">{{ row.title }}</h3>
            <div class="pblx-record__meta">
              <span class="pblx-badge" :class="row.published ? 'pblx-badge--ok' : 'pblx-badge--wait'">{{ row.published ? "已发布" : "未发布" }}</span>
              <span class="pblx-mono">{{ row.code }}</span>
              <span>排序 {{ row.ordinal }}</span>
            </div>
          </div>
        </div>
        <p class="pblx-record__body">{{ row.intro || "还没有简介。" }}</p>
        <ol class="pblx-tag-list" style="margin-top: 12px; flex-direction: column">
          <li v-for="(micro, index) in row.micros" :key="micro.code" class="pblx-record__meta" style="margin-top: 0">
            <span class="pblx-mono">{{ index + 1 }}.</span>
            <span class="pblx-mono">{{ micro.code }}</span>
            <span>{{ micro.title }}</span>
            <span class="pblx-badge" :class="statusBadge(micro.status)">{{ statusLabel(micro.status) }}</span>
          </li>
        </ol>
        <div class="pblx-record__foot">
          <span class="pblx-hint">若存在已付费评审，服务端会拒绝删除；此时请取消发布。</span>
          <div class="pblx-actions">
            <button type="button" class="pblx-btn pblx-btn--small" :data-test="`pbl-path-edit-${row.code}`" @click="edit(row)">编辑</button>
            <button
              type="button"
              class="pblx-btn pblx-btn--small"
              :class="confirmDelete === row.id ? 'pblx-btn--primary' : 'pblx-btn--danger'"
              :disabled="deletingId === row.id"
              :data-test="`pbl-path-delete-${row.code}`"
              @click="remove(row)"
            >
              {{ deletingId === row.id ? "删除中…" : confirmDelete === row.id ? "确认永久删除" : "删除" }}
            </button>
            <button v-if="confirmDelete === row.id" type="button" class="pblx-btn pblx-btn--ghost pblx-btn--small" @click="confirmDelete = null">取消</button>
          </div>
        </div>
      </li>
    </ul>
  </div>
</template>
