<script setup lang="ts">
/** 版权投诉：按服务端状态机推进；下架/移除立即让学生端不可见，恢复不会自动上架。 */
import { onMounted, reactive, ref } from "vue";

import {
  listPblTakedowns,
  movePblTakedown,
  PBL_TAKEDOWN_STATUS_LABELS,
  type PblTakedownRow,
  type PblTakedownStatus,
} from "@/api/adminPbl";
import { toApiError } from "@/api/client";

const emit = defineEmits<{ changed: [] }>();

type NextStatus = Exclude<PblTakedownStatus, "received">;
interface NextAction {
  status: NextStatus;
  label: string;
  hint: string;
  danger?: boolean;
}

const items = ref<PblTakedownRow[]>([]);
const loading = ref(true);
const error = ref("");
const flash = ref("");
const actionError = ref("");
const notes = reactive<Record<string, string>>({});
const actingId = ref<string | null>(null);
const confirmKey = ref<string | null>(null);

function statusBadge(value: PblTakedownStatus): string {
  if (value === "restored") return "pblx-badge pblx-badge--ok";
  if (value === "received") return "pblx-badge pblx-badge--info";
  if (value === "reviewing") return "pblx-badge pblx-badge--wait";
  return "pblx-badge pblx-badge--bad";
}

function nextActions(value: PblTakedownStatus): NextAction[] {
  if (value === "received") {
    return [
      { status: "suspended", label: "立即下架并处置", hint: "学生端下一次请求就看不到，包括正在做的人。", danger: true },
      { status: "restored", label: "驳回投诉，不改变内容", hint: "投诉不成立时使用；内容状态保持不变。" },
    ];
  }
  if (value === "suspended") {
    return [{ status: "reviewing", label: "开始复核", hint: "进入复核后仍保持下架。" }];
  }
  if (value === "reviewing") {
    return [
      { status: "restored", label: "恢复并退回待审核", hint: "不会自动上架，需再人工点一次发布。" },
      { status: "removed", label: "永久移除", hint: "内容保持下架；该投诉单结束。", danger: true },
    ];
  }
  return [];
}

function needsConfirm(status: NextStatus): boolean {
  return status === "suspended" || status === "removed" || status === "restored";
}

function label(value: string): string {
  return PBL_TAKEDOWN_STATUS_LABELS[value as PblTakedownStatus] ?? value;
}

function fmtTime(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString("zh-CN", { hour12: false });
}

async function load(): Promise<void> {
  loading.value = true;
  error.value = "";
  try {
    items.value = (await listPblTakedowns()).items;
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

async function move(row: PblTakedownRow, next: NextStatus): Promise<void> {
  if (actingId.value) return;
  actionError.value = "";
  flash.value = "";
  const key = `${row.id}:${next}`;
  const note = (notes[row.id] ?? "").trim();
  if (!note) {
    actionError.value = "推进投诉状态前，请先在这个投诉单里填写处理备注（依据、核实结果或下一步）。";
    return;
  }
  if (needsConfirm(next) && confirmKey.value !== key) {
    confirmKey.value = key;
    return;
  }
  confirmKey.value = null;
  actingId.value = row.id;
  try {
    await movePblTakedown(row.id, { status: next, note });
    notes[row.id] = "";
    flash.value = `投诉单已更新为「${label(next)}」。`;
    await load();
    emit("changed");
  } catch (err) {
    actionError.value = toApiError(err).message;
  } finally {
    actingId.value = null;
  }
}

function actionButtonLabel(row: PblTakedownRow, action: NextAction): string {
  if (actingId.value === row.id) return "正在处理…";
  if (confirmKey.value === `${row.id}:${action.status}`) {
    return action.status === "suspended"
      ? "再点一次：确认立即下架"
      : action.status === "removed"
        ? "再点一次：确认永久移除"
        : "再点一次：确认恢复并待审";
  }
  return action.label;
}

onMounted(load);
</script>

<template>
  <div class="pblx-panel" data-test="pbl-takedown-panel">
    <div class="pblx-panel__head">
      <div>
        <h2>版权投诉</h2>
        <p>
          每一张投诉单都按“收到 → 下架 → 复核 → 恢复或移除”推进；下架立即生效，恢复只会回到待审核。
          每一步都要求备注并写入审计。
        </p>
      </div>
      <button type="button" class="pblx-btn" :disabled="loading" @click="load">刷新</button>
    </div>

    <p v-if="flash" class="pblx-notice pblx-notice--success" role="status" data-test="pbl-takedown-flash">{{ flash }}</p>
    <p v-if="actionError" class="pblx-notice pblx-notice--error" role="alert" data-test="pbl-takedown-error">{{ actionError }}</p>

    <div v-if="loading" class="pblx-loading" role="status">
      <span class="pblx-spinner" aria-hidden="true" />正在读取投诉单…
    </div>
    <div v-else-if="error" class="pblx-empty" role="alert">
      <strong>投诉单没有加载出来</strong>
      <span>{{ error }}</span>
      <button type="button" class="pblx-btn" @click="load">重试</button>
    </div>
    <div v-else-if="items.length === 0" class="pblx-empty" data-test="pbl-takedown-empty">
      <strong>目前没有版权投诉</strong>
      <span>学生在微项目页脚提交的投诉会出现在这里。没有需要处理的投诉时，不需要做任何操作。</span>
    </div>
    <ul v-else class="pblx-records" data-test="pbl-takedown-list">
      <li v-for="row in items" :key="row.id" class="pblx-record" data-test="pbl-takedown-row">
        <div class="pblx-record__top">
          <div style="min-width: 0">
            <h3 class="pblx-record__title">{{ row.micro_title || "（微项目已不存在）" }}</h3>
            <div class="pblx-record__meta">
              <span class="pblx-badge" :class="statusBadge(row.status)">{{ PBL_TAKEDOWN_STATUS_LABELS[row.status] }}</span>
              <span>收到于 {{ fmtTime(row.created_at) }}</span>
            </div>
          </div>
          <span class="pblx-mono pblx-muted" title="投诉单 id">{{ row.id.slice(0, 8) }}…</span>
        </div>

        <dl class="pblx-kv" style="margin-top: 14px">
          <dt>投诉人联系方式</dt>
          <dd>{{ row.contact }}</dd>
          <dt>投诉理由</dt>
          <dd>{{ row.reason }}</dd>
        </dl>

        <details v-if="row.history.length" class="pblx-details" open style="margin-top: 12px">
          <summary>处理记录 · {{ row.history.length }} 步</summary>
          <div class="pblx-details__body">
            <ol class="pblx-stack--sm" style="margin: 0; padding-left: 1.4rem">
              <li v-for="(step, index) in row.history" :key="`${index}-${step.at}`">
                <strong>{{ label(step.from) }} → {{ label(step.to) }}</strong>
                <span class="pblx-muted"> · {{ fmtTime(step.at) }}</span>
                <div>{{ step.note || "（无备注）" }}</div>
              </li>
            </ol>
          </div>
        </details>
        <p v-else class="pblx-hint" style="margin-top: 12px">还没有处理记录。</p>

        <template v-if="nextActions(row.status).length">
          <div class="pblx-field" style="margin-top: 16px">
            <label :for="`pbl-td-note-${row.id}`">处理备注（本次推进必填，写入审计）</label>
            <textarea
              :id="`pbl-td-note-${row.id}`"
              v-model="notes[row.id]"
              class="pblx-textarea"
              :data-test="`pbl-takedown-note-${row.id}`"
              rows="2"
              maxlength="500"
              placeholder="例如：已核对来源链接与举报材料，先下架并进入复核。"
            />
          </div>
          <div class="pblx-record__foot" style="border-top: 0; padding-top: 8px">
            <span class="pblx-hint">{{ nextActions(row.status)[0]?.hint }}</span>
            <div class="pblx-actions">
              <button
                v-for="action in nextActions(row.status)"
                :key="action.status"
                type="button"
                class="pblx-btn pblx-btn--small"
                :class="confirmKey === `${row.id}:${action.status}` ? 'pblx-btn--primary' : action.danger ? 'pblx-btn--danger' : ''"
                :disabled="actingId === row.id"
                :title="action.hint"
                :data-test="`pbl-takedown-${action.status}-${row.id}`"
                @click="move(row, action.status)"
              >
                {{ actionButtonLabel(row, action) }}
              </button>
              <button v-if="confirmKey?.startsWith(`${row.id}:`)" type="button" class="pblx-btn pblx-btn--ghost pblx-btn--small" @click="confirmKey = null">取消</button>
            </div>
          </div>
        </template>
        <p v-else class="pblx-footer-note">这张投诉单已经结案，记录仍保留供审计。</p>
      </li>
    </ul>
  </div>
</template>
