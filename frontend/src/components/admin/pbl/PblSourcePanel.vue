<script setup lang="ts">
/** 内容源注册表：先登记出处与许可，再审核。没有通过的来源不能支撑发布。 */
import { onMounted, reactive, ref } from "vue";

import {
  createPblSource,
  deletePblSource,
  listPblSources,
  PBL_SOURCE_STATUS_LABELS,
  reviewPblSource,
  updatePblSource,
  type PblMeta,
  type PblSourceRow,
  type PblSourceSpec,
  type PblSourceStatus,
} from "@/api/adminPbl";
import { toApiError } from "@/api/client";

defineProps<{ meta: PblMeta }>();
const emit = defineEmits<{ changed: [] }>();

function blankSource(): PblSourceSpec {
  return {
    code: "",
    kind: "manual",
    title: "",
    url: "",
    license_spdx: "FACTS-ONLY",
    license_tier: "T2",
    attribution: "",
    notes: "",
    fetch_spec: {},
  };
}

const items = ref<PblSourceRow[]>([]);
const loading = ref(true);
const error = ref("");
const flash = ref("");
const actionError = ref("");
const note = ref("");
const actingId = ref<string | null>(null);
const confirmKey = ref<string | null>(null);

const showForm = ref(false);
const editingId = ref<string | null>(null);
const form = reactive<PblSourceSpec>(blankSource());
const formErrors = ref<string[]>([]);
const formWarnings = ref<string[]>([]);
const saving = ref(false);

function statusBadge(value: PblSourceStatus): string {
  return value === "approved"
    ? "pblx-badge pblx-badge--ok"
    : value === "pending"
      ? "pblx-badge pblx-badge--wait"
      : "pblx-badge pblx-badge--bad";
}

function tierLabel(value: string): string {
  return ({ T1: "T1 平台原创", T2: "T2 公开或许可", T3: "T3 用户自有" } as Record<string, string>)[value] ?? value;
}

async function load(): Promise<void> {
  loading.value = true;
  error.value = "";
  try {
    items.value = (await listPblSources()).items;
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

function openNew(): void {
  editingId.value = null;
  Object.assign(form, blankSource());
  formErrors.value = [];
  formWarnings.value = [];
  actionError.value = "";
  flash.value = "";
  showForm.value = true;
}

function edit(row: PblSourceRow): void {
  editingId.value = row.id;
  Object.assign(form, {
    code: row.code,
    kind: row.kind,
    title: row.title,
    url: row.url,
    license_spdx: row.license_spdx,
    license_tier: row.license_tier,
    attribution: row.attribution,
    notes: row.notes,
    fetch_spec: row.fetch_spec ?? {},
  });
  formErrors.value = [];
  formWarnings.value = [];
  actionError.value = "";
  flash.value = "";
  showForm.value = true;
}

async function saveSource(): Promise<void> {
  if (saving.value) return;
  saving.value = true;
  formErrors.value = [];
  formWarnings.value = [];
  actionError.value = "";
  try {
    const spec = JSON.parse(JSON.stringify(form)) as PblSourceSpec;
    const result = editingId.value
      ? await updatePblSource(editingId.value, spec)
      : await createPblSource(spec);
    formWarnings.value = result.warnings;
    if (!result.ok) {
      formErrors.value = result.errors;
      return;
    }
    flash.value = editingId.value
      ? `已保存内容源「${spec.title}」${result.warnings.length ? `；${result.warnings.join("；")}` : "。"}`
      : `已登记「${spec.title}」，当前是待审核。请核对链接与许可后再通过。`;
    showForm.value = false;
    editingId.value = null;
    await load();
    emit("changed");
  } catch (err) {
    formErrors.value = [toApiError(err).message];
  } finally {
    saving.value = false;
  }
}

async function runReview(row: PblSourceRow, action: "approve" | "reject"): Promise<void> {
  if (actingId.value) return;
  actionError.value = "";
  flash.value = "";
  const key = `${row.id}:${action}`;
  if (action === "reject" && confirmKey.value !== key) {
    confirmKey.value = key;
    return;
  }
  if (action === "reject" && !note.value.trim()) {
    actionError.value = "驳回内容源时请先写审核备注，说明要补什么或许可哪里不清楚。";
    return;
  }
  confirmKey.value = null;
  actingId.value = row.id;
  try {
    await reviewPblSource(row.id, { action, note: note.value.trim() || undefined });
    flash.value = `「${row.title}」已${action === "approve" ? "通过审核" : "驳回"}。`;
    note.value = "";
    await load();
    emit("changed");
  } catch (err) {
    actionError.value = toApiError(err).message;
  } finally {
    actingId.value = null;
  }
}

async function remove(row: PblSourceRow): Promise<void> {
  if (actingId.value) return;
  const key = `${row.id}:delete`;
  if (confirmKey.value !== key) {
    confirmKey.value = key;
    return;
  }
  confirmKey.value = null;
  actingId.value = row.id;
  actionError.value = "";
  flash.value = "";
  try {
    await deletePblSource(row.id);
    flash.value = `已删除内容源「${row.title}」。`;
    await load();
    emit("changed");
  } catch (err) {
    actionError.value = toApiError(err).message;
  } finally {
    actingId.value = null;
  }
}

onMounted(load);
</script>

<template>
  <div class="pblx-panel" data-test="pbl-source-panel">
    <div class="pblx-panel__head">
      <div>
        <h2>内容源</h2>
        <p>
          每个微项目都要能回答“问题从哪里来”。在这里登记原题、数据集、教材或原创说明；
          许可或链接有改动会重新进入待审核。
        </p>
      </div>
      <div class="pblx-actions">
        <button type="button" class="pblx-btn" :disabled="loading" @click="load">刷新</button>
        <button type="button" class="pblx-btn pblx-btn--primary" data-test="pbl-source-new" @click="openNew">
          ＋ 登记内容源
        </button>
      </div>
    </div>

    <p v-if="flash" class="pblx-notice pblx-notice--success" role="status" data-test="pbl-source-flash">{{ flash }}</p>
    <p v-if="actionError" class="pblx-notice pblx-notice--error" role="alert" data-test="pbl-source-error">{{ actionError }}</p>

    <section v-if="showForm" class="pblx-card pblx-card--accent" aria-labelledby="pbl-source-form-title">
      <div class="pblx-section-title">
        <h3 id="pbl-source-form-title">{{ editingId ? "编辑内容源" : "登记新内容源" }}</h3>
        <span class="pblx-muted">保存后为待审核；通过前不能支撑微项目发布。</span>
      </div>
      <div v-if="formErrors.length" class="pblx-notice pblx-notice--error" role="alert" style="margin-bottom: 16px">
        <ul class="pblx-issues">
          <li v-for="item in formErrors" :key="item">{{ item }}</li>
        </ul>
      </div>
      <div v-if="formWarnings.length" class="pblx-notice pblx-notice--warning" role="status" style="margin-bottom: 16px">
        <ul class="pblx-issues">
          <li v-for="item in formWarnings" :key="item">{{ item }}</li>
        </ul>
      </div>
      <form class="pblx-form-grid" @submit.prevent="saveSource">
        <div class="pblx-field">
          <label for="pbl-source-code">来源编码 code *</label>
          <input
            id="pbl-source-code"
            v-model="form.code"
            class="pblx-input pblx-mono"
            data-test="pbl-source-code"
            :disabled="Boolean(editingId)"
            placeholder="例如 cumcm-2024-c"
            autocomplete="off"
          />
          <span class="pblx-field__help">稳定业务键，微项目靠它引用来源；保存后不能改。</span>
        </div>
        <div class="pblx-field">
          <label for="pbl-source-title">来源名称 *</label>
          <input id="pbl-source-title" v-model="form.title" class="pblx-input" data-test="pbl-source-title" maxlength="200" />
        </div>
        <div class="pblx-field">
          <label for="pbl-source-kind">来源类别 *</label>
          <select id="pbl-source-kind" v-model="form.kind" class="pblx-select" data-test="pbl-source-kind">
            <option v-for="item in meta.source_kinds" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
        </div>
        <div class="pblx-field">
          <label for="pbl-source-tier">内容分级 *</label>
          <select id="pbl-source-tier" v-model="form.license_tier" class="pblx-select" data-test="pbl-source-tier">
            <option value="T1">T1 · 平台原创</option>
            <option value="T2">T2 · 公开或许可内容</option>
            <option value="T3">T3 · 用户自有内容</option>
          </select>
        </div>
        <div class="pblx-field pblx-span-2">
          <label for="pbl-source-url">官方链接</label>
          <input
            id="pbl-source-url"
            v-model="form.url"
            class="pblx-input"
            type="url"
            data-test="pbl-source-url"
            placeholder="https://…（学生页脚要能点回出处；通过审核时必填）"
            maxlength="500"
          />
        </div>
        <div class="pblx-field">
          <label for="pbl-source-spdx">许可标识 SPDX / FACTS-ONLY</label>
          <input
            id="pbl-source-spdx"
            v-model="form.license_spdx"
            class="pblx-input pblx-mono"
            data-test="pbl-source-spdx"
            maxlength="64"
            placeholder="CC-BY-4.0 / CC0-1.0 / FACTS-ONLY"
          />
          <span class="pblx-field__help">T2 只取题目事实时写 FACTS-ONLY；CC-NC 内容要注明非商业。</span>
        </div>
        <div class="pblx-field">
          <label for="pbl-source-attribution">署名句 *</label>
          <input
            id="pbl-source-attribution"
            v-model="form.attribution"
            class="pblx-input"
            data-test="pbl-source-attribution"
            maxlength="500"
            placeholder="学生页脚展示的出处说明；原创可写 Flute 原创"
          />
        </div>
        <div class="pblx-field pblx-span-2">
          <label for="pbl-source-notes">审核备注 / 许可核对记录</label>
          <textarea id="pbl-source-notes" v-model="form.notes" class="pblx-textarea" data-test="pbl-source-notes" rows="3" maxlength="2000" />
        </div>
        <div class="pblx-actions pblx-span-2">
          <button type="submit" class="pblx-btn pblx-btn--primary" :disabled="saving" data-test="pbl-source-save">
            {{ saving ? "正在保存…" : editingId ? "保存修改" : "登记并进入待审核" }}
          </button>
          <button type="button" class="pblx-btn pblx-btn--ghost" :disabled="saving" data-test="pbl-source-cancel" @click="showForm = false">
            取消
          </button>
        </div>
      </form>
    </section>

    <div class="pblx-field">
      <label for="pbl-source-review-note">审核备注（驳回时必填，随操作写入审计）</label>
      <input
        id="pbl-source-review-note"
        v-model="note"
        class="pblx-input"
        data-test="pbl-source-review-note"
        maxlength="500"
        placeholder="例如：链接打不开；许可待补；署名句与原题编号不一致。"
      />
    </div>

    <div v-if="loading" class="pblx-loading" role="status">
      <span class="pblx-spinner" aria-hidden="true" />正在读取内容源…
    </div>
    <div v-else-if="error" class="pblx-empty" role="alert">
      <strong>内容源没有加载出来</strong>
      <span>{{ error }}</span>
      <button type="button" class="pblx-btn" @click="load">重试</button>
    </div>
    <div v-else-if="items.length === 0" class="pblx-empty" data-test="pbl-source-empty">
      <strong>还没有登记内容源</strong>
      <span>先登记一个真实出处，或者去“导入与导出”装载内置起步包。</span>
      <button type="button" class="pblx-btn pblx-btn--primary" @click="openNew">登记第一个内容源</button>
    </div>
    <ul v-else class="pblx-records" data-test="pbl-source-list">
      <li v-for="row in items" :key="row.id" class="pblx-record" data-test="pbl-source-row" :data-code="row.code">
        <div class="pblx-record__top">
          <div style="min-width: 0">
            <h3 class="pblx-record__title">{{ row.title }}</h3>
            <div class="pblx-record__meta">
              <span class="pblx-badge" :class="statusBadge(row.review_status)">{{ PBL_SOURCE_STATUS_LABELS[row.review_status] }}</span>
              <span class="pblx-mono">{{ row.code }}</span>
              <span>{{ row.kind_label }}</span>
              <span>{{ tierLabel(row.license_tier) }}</span>
              <span v-if="row.license_spdx" class="pblx-mono">{{ row.license_spdx }}</span>
            </div>
          </div>
          <span class="pblx-muted" style="font-size: var(--fs-sm)">{{ row.micros }} 个微项目引用</span>
        </div>
        <dl class="pblx-kv" style="margin-top: 14px">
          <dt>官方链接</dt>
          <dd>
            <a v-if="row.url" :href="row.url" target="_blank" rel="noopener noreferrer" style="color: var(--c-accent); overflow-wrap: anywhere">{{ row.url }}</a>
            <span v-else class="pblx-muted">未填写（不能通过审核）</span>
          </dd>
          <dt>署名句</dt>
          <dd>{{ row.attribution || "未填写" }}</dd>
          <template v-if="row.notes">
            <dt>审核备注</dt>
            <dd>{{ row.notes }}</dd>
          </template>
        </dl>
        <details v-if="row.fetch_spec && Object.keys(row.fetch_spec).length" class="pblx-details" style="margin-top: 12px">
          <summary>抓取参数（当前只登记）</summary>
          <pre class="pblx-json-preview" style="margin: 12px">{{ JSON.stringify(row.fetch_spec, null, 2) }}</pre>
        </details>
        <div class="pblx-record__foot">
          <span class="pblx-hint">改动许可、链接、署名或类别后会自动重新待审核。</span>
          <div class="pblx-actions">
            <button type="button" class="pblx-btn pblx-btn--small" :data-test="`pbl-source-edit-${row.code}`" @click="edit(row)">编辑</button>
            <button
              v-if="row.review_status !== 'approved'"
              type="button"
              class="pblx-btn pblx-btn--primary pblx-btn--small"
              :disabled="actingId === row.id"
              :data-test="`pbl-source-approve-${row.code}`"
              @click="runReview(row, 'approve')"
            >
              {{ actingId === row.id ? "处理中…" : "通过审核" }}
            </button>
            <button
              v-if="row.review_status !== 'rejected'"
              type="button"
              class="pblx-btn pblx-btn--small"
              :class="confirmKey === `${row.id}:reject` ? 'pblx-btn--primary' : 'pblx-btn--danger'"
              :disabled="actingId === row.id"
              :data-test="`pbl-source-reject-${row.code}`"
              @click="runReview(row, 'reject')"
            >
              {{ confirmKey === `${row.id}:reject` ? "确认驳回" : "驳回" }}
            </button>
            <button
              v-if="row.micros === 0"
              type="button"
              class="pblx-btn pblx-btn--small"
              :class="confirmKey === `${row.id}:delete` ? 'pblx-btn--primary' : 'pblx-btn--danger'"
              :disabled="actingId === row.id"
              :data-test="`pbl-source-delete-${row.code}`"
              @click="remove(row)"
            >
              {{ confirmKey === `${row.id}:delete` ? "确认删除（不可恢复）" : "删除" }}
            </button>
            <button v-if="confirmKey?.startsWith(`${row.id}:`)" type="button" class="pblx-btn pblx-btn--ghost pblx-btn--small" @click="confirmKey = null">取消</button>
          </div>
        </div>
      </li>
    </ul>
  </div>
</template>
