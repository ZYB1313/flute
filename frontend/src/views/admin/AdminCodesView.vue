<script setup lang="ts">
/**
 * 激活码批次页（I17）。
 *
 * 明文只显示一次
 * --------------
 * 后端只存哈希，生成响应是唯一一次能看到明文的机会。所以本页把明文放进一个
 * **独立面板**，带「复制全部 / 下载 txt」，并在关闭时把数组清空 —— 关闭之后
 * 前端也不再持有它，与后端「取不回」的事实保持一致。刻意不做「再看一次」按钮：
 * 那会诱导用户以为随时能取回，而实际上做不到。
 *
 * 四个旋钮全开（B2）
 * ----------------
 * 数量 / 绑定某本书还是全站 / 有效期 / 每码可用次数。此前的生成路径把 seats
 * 硬编码成 1，运营造不出多次码；这里把四个参数都暴露出来。
 */
import { computed, onMounted, ref } from "vue";
import {
  NButton,
  NInput,
  NInputNumber,
  NModal,
  NSelect,
  NSpin,
  NSwitch,
  NTag,
  useMessage,
} from "naive-ui";

import {
  bindCodeToAccount,
  createCodeBatch,
  getRestockConfig,
  listCodeBatches,
  listCodes,
  listSpaces,
  putRestockConfig,
  revokeCode,
} from "@/api/adminConsole";
import type { RestockConfig } from "@/api/adminConsole";
import type { ActivationBatch, ActivationCodeRow, SpaceRow } from "@/api/adminConsoleTypes";
import { toApiError } from "@/api/client";

const message = useMessage();

const batches = ref<ActivationBatch[]>([]);
const codes = ref<ActivationCodeRow[]>([]);
const spaces = ref<SpaceRow[]>([]);
const loading = ref(false);
const activeBatch = ref("");

/** 明文面板。关闭即清空，之后前端也不再持有。 */
const plaintext = ref<string[]>([]);
const plaintextBatch = ref("");

const draft = ref({
  count: 10,
  label: "",
  seats: 1,
  space_id: null as string | null,
  expire_days: 365,
  valid_from_days: 0,
});

const spaceOptions = computed(() => [
  { label: "全站（不限书）", value: "" },
  ...spaces.value.map((s) => ({ label: s.name, value: s.id })),
]);

const scopeValue = computed({
  get: () => draft.value.space_id ?? "",
  set: (v: string) => {
    draft.value.space_id = v || null;
  },
});

async function refresh(): Promise<void> {
  loading.value = true;
  try {
    const [batchData, spaceData] = await Promise.all([listCodeBatches(), listSpaces()]);
    batches.value = batchData.items;
    spaces.value = spaceData;
    const codeData = await listCodes(activeBatch.value || undefined);
    codes.value = codeData.items;
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    loading.value = false;
  }
}

onMounted(() => {
  void refresh();
  void loadRestock();
});

async function onGenerate(): Promise<void> {
  if (!draft.value.label.trim()) {
    message.warning("请先填批次名，例如「2026秋季班」");
    return;
  }
  try {
    const result = await createCodeBatch({
      count: draft.value.count,
      label: draft.value.label.trim(),
      seats: draft.value.seats,
      space_id: draft.value.space_id,
      expire_days: draft.value.expire_days,
      valid_from_days: draft.value.valid_from_days,
    });
    plaintext.value = result.codes;
    plaintextBatch.value = result.batch;
    message.success(`已生成 ${result.count} 个激活码`);
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function onCopyAll(): Promise<void> {
  try {
    await navigator.clipboard.writeText(plaintext.value.join("\n"));
    message.success("已复制全部激活码");
  } catch {
    message.warning("浏览器拒绝了剪贴板访问，请手动选中复制");
  }
}

function onDownload(): void {
  const blob = new Blob([plaintext.value.join("\n") + "\n"], {
    type: "text/plain;charset=utf-8",
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${plaintextBatch.value.replace(/[^\w-]/g, "_")}.txt`;
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

function dismissPlaintext(): void {
  // 清空数组：关闭之后前端也不该再持有明文，与后端「只存哈希」保持一致。
  plaintext.value = [];
  plaintextBatch.value = "";
}

async function onViewBatch(batch: string): Promise<void> {
  activeBatch.value = batch;
  try {
    codes.value = (await listCodes(batch)).items;
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function onRevoke(row: ActivationCodeRow): Promise<void> {
  if (!window.confirm(`确定吊销激活码 ${row.code_prefix}…？吊销后不可再兑换。`)) return;
  try {
    await revokeCode(row.id);
    message.success("已吊销");
    await onViewBatch(activeBatch.value);
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

function fmtDate(iso: string | null): string {
  return iso ? new Date(iso).toLocaleDateString("zh-CN") : "永久";
}

/**
 * 手动绑定：把一张码直接发给某个邮箱。
 *
 * 用弹窗而不是 window.prompt：prompt 在部分浏览器会被拦截，且无法说明
 * 「账号不存在会自动创建」这个副作用 —— 站长需要知道自己正在发放权限。
 */
const bindTarget = ref<ActivationCodeRow | null>(null);
const bindEmail = ref("");
const binding = ref(false);

function openBind(row: ActivationCodeRow): void {
  bindTarget.value = row;
  bindEmail.value = "";
}

async function onConfirmBind(): Promise<void> {
  const row = bindTarget.value;
  const email = bindEmail.value.trim();
  if (!row) return;
  if (!email.includes("@")) {
    message.warning("请填写完整的邮箱地址");
    return;
  }
  binding.value = true;
  try {
    await bindCodeToAccount(row.id, email);
    message.success(`已发放给 ${email}`);
    bindTarget.value = null;
    await onViewBatch(activeBatch.value);
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    binding.value = false;
  }
}

/** 自动补货设置。库存低于阈值时由后台任务补到目标水位。 */
const restock = ref<RestockConfig>({ enabled: true, threshold: 100, target: 200 });
const restockSaving = ref(false);

async function loadRestock(): Promise<void> {
  try {
    restock.value = await getRestockConfig();
  } catch {
    // 读不到就保留默认值显示，不弹错误打断整页 —— 这一页的主职责是批次管理。
  }
}

async function onSaveRestock(): Promise<void> {
  if (restock.value.target < restock.value.threshold) {
    message.warning("补货目标不能低于触发阈值");
    return;
  }
  restockSaving.value = true;
  try {
    restock.value = await putRestockConfig(restock.value);
    message.success("已保存自动补货设置");
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    restockSaving.value = false;
  }
}
</script>

<template>
  <div class="cd-view">
    <header class="cd-head">
      <h1 class="cd-title">激活码批次</h1>
      <p class="cd-sub">明文只在生成后显示一次，请立即复制或下载。</p>
    </header>

    <section class="cd-form">
      <div class="cd-grid">
        <label class="cd-field">
          <span>批次名</span>
          <NInput v-model:value="draft.label" data-test="code-label-input" placeholder="2026秋季班" />
        </label>
        <label class="cd-field">
          <span>数量</span>
          <NInputNumber v-model:value="draft.count" :min="1" :max="1000" data-test="code-count-input" />
        </label>
        <label class="cd-field">
          <span>绑定范围</span>
          <NSelect v-model:value="scopeValue" :options="spaceOptions" data-test="code-scope" />
        </label>
        <label class="cd-field">
          <span>每码可用次数</span>
          <NInputNumber v-model:value="draft.seats" :min="1" :max="1000" data-test="code-seats-input" />
        </label>
        <label class="cd-field">
          <span>有效期（天，0=永久）</span>
          <NInputNumber v-model:value="draft.expire_days" :min="0" :max="3650" />
        </label>
        <label class="cd-field">
          <span>几天后生效</span>
          <NInputNumber v-model:value="draft.valid_from_days" :min="0" :max="3650" />
        </label>
      </div>
      <div class="cd-actions">
        <NButton type="primary" data-test="code-generate" @click="onGenerate">生成批次</NButton>
      </div>
    </section>

    <section class="cd-form" data-test="restock-panel">
      <h2 class="cd-section">自动补货</h2>
      <p class="cd-sub">
        售卖池的可用激活码低于阈值时，系统每 10 分钟自动补到目标数量，避免买家付款后无码可发。
      </p>
      <div class="cd-grid">
        <label class="cd-field">
          <span>启用自动补货</span>
          <NSwitch v-model:value="restock.enabled" data-test="restock-enabled" />
        </label>
        <label class="cd-field">
          <span>低于多少张时补货</span>
          <NInputNumber v-model:value="restock.threshold" :min="1" :max="100000" />
        </label>
        <label class="cd-field">
          <span>补到多少张</span>
          <NInputNumber v-model:value="restock.target" :min="1" :max="100000" />
        </label>
      </div>
      <div class="cd-actions">
        <NButton
          type="primary"
          :loading="restockSaving"
          data-test="restock-save"
          @click="onSaveRestock"
        >
          保存设置
        </NButton>
      </div>
    </section>

    <section v-if="plaintext.length" class="cd-plaintext" data-test="code-plaintext">
      <h2 class="cd-section">
        本批明文（{{ plaintext.length }} 个）
        <NTag type="warning" size="small">只显示一次，关闭后无法再取回</NTag>
      </h2>
      <pre class="cd-codes">{{ plaintext.join("\n") }}</pre>
      <div class="cd-actions">
        <NButton data-test="code-copy-all" @click="onCopyAll">复制全部</NButton>
        <NButton data-test="code-download" @click="onDownload">下载 txt</NButton>
        <NButton data-test="code-plaintext-dismiss" type="error" secondary @click="dismissPlaintext">
          我已保存，关闭
        </NButton>
      </div>
    </section>

    <NSpin :show="loading">
      <h2 class="cd-section">批次列表</h2>
      <table class="cd-table">
        <thead>
          <tr><th>批次</th><th>已用 / 总数</th><th>已吊销</th><th>每码次数</th><th>创建</th><th>到期</th><th></th></tr>
        </thead>
        <tbody>
          <tr v-for="b in batches" :key="b.batch" data-test="code-batch-row">
            <td>{{ b.batch }}</td>
            <td>{{ b.used }} / {{ b.total }}</td>
            <td>{{ b.revoked }}</td>
            <td>{{ b.seats }}</td>
            <td>{{ fmtDate(b.created_at) }}</td>
            <td>{{ fmtDate(b.expire_at) }}</td>
            <td><NButton size="tiny" @click="onViewBatch(b.batch)">查看明细</NButton></td>
          </tr>
          <tr v-if="batches.length === 0"><td colspan="7" class="cd-empty">还没有批次。</td></tr>
        </tbody>
      </table>

      <h2 class="cd-section">激活码明细{{ activeBatch ? `（${activeBatch}）` : "" }}</h2>
      <table class="cd-table">
        <thead>
          <tr><th>前缀</th><th>状态</th><th>已用/可用</th><th>生效</th><th>到期</th><th></th></tr>
        </thead>
        <tbody>
          <tr v-for="c in codes" :key="c.id" data-test="code-row">
            <td><code>{{ c.code_prefix }}…</code></td>
            <td>{{ c.status }}</td>
            <td>{{ c.seats_used }} / {{ c.seats }}</td>
            <td>{{ fmtDate(c.valid_from) }}</td>
            <td>{{ fmtDate(c.expire_at) }}</td>
            <td>
              <NButton
                v-if="!c.revoked_at && c.status === 'available'"
                size="tiny"
                data-test="code-bind"
                @click="openBind(c)"
              >
                绑定账号
              </NButton>
              <NButton
                v-if="!c.revoked_at"
                size="tiny"
                type="error"
                secondary
                data-test="code-revoke"
                @click="onRevoke(c)"
              >
                吊销
              </NButton>
              <NTag v-else size="small" type="error">已吊销</NTag>
            </td>
          </tr>
          <tr v-if="codes.length === 0"><td colspan="6" class="cd-empty">暂无明细。</td></tr>
        </tbody>
      </table>
    </NSpin>

    <NModal
      :show="bindTarget !== null"
      preset="card"
      title="手动绑定激活码"
      :style="{ width: 'min(92vw, 440px)' }"
      :bordered="false"
      @update:show="(v: boolean) => { if (!v) bindTarget = null; }"
    >
      <p class="cd-sub">
        把激活码 <code>{{ bindTarget?.code_prefix }}…</code> 发放给下面这个邮箱。
        该邮箱若还没有账号，系统会自动创建，对方用邮箱验证码登录即可。
      </p>
      <NInput
        v-model:value="bindEmail"
        placeholder="接收权限的邮箱"
        data-test="code-bind-email"
      />
      <div class="cd-actions">
        <NButton :loading="binding" type="primary" data-test="code-bind-confirm" @click="onConfirmBind">
          确认发放
        </NButton>
        <NButton @click="bindTarget = null">取消</NButton>
      </div>
    </NModal>
  </div>
</template>

<style scoped>
.cd-view { padding: var(--sp-5); overflow-y: auto; height: 100%; }
.cd-head { padding-bottom: var(--sp-3); border-bottom: 1px solid var(--c-border); }
.cd-title { margin: 0; font-size: var(--fs-xl); }
.cd-sub { margin: var(--sp-1) 0 0; font-size: var(--fs-sm); color: var(--c-text-muted); }
.cd-section { display: flex; gap: var(--sp-2); align-items: center; margin: var(--sp-5) 0 var(--sp-2); font-size: var(--fs-lg); }

.cd-form,
.cd-plaintext {
  margin-top: var(--sp-4);
  padding: var(--sp-4);
  background: var(--c-bg-elev);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  box-shadow: var(--nm-raised);
}

.cd-plaintext { border-color: var(--c-warning); }
.cd-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: var(--sp-3); }
.cd-field { display: flex; flex-direction: column; gap: var(--sp-1); font-size: var(--fs-sm); }
.cd-field > span { color: var(--c-text-muted); }
.cd-actions { display: flex; gap: var(--sp-2); justify-content: flex-end; margin-top: var(--sp-3); }

.cd-codes {
  max-height: 240px;
  padding: var(--sp-3);
  margin: 0;
  overflow-y: auto;
  font-size: var(--fs-sm);
  line-height: 1.8;
  background: var(--c-bg-sunken);
  border-radius: var(--r-sm);
  user-select: all;
  box-shadow: var(--nm-inset-sm);
}

.cd-table { width: 100%; font-size: var(--fs-sm); border-collapse: collapse; }
.cd-table th, .cd-table td { padding: var(--sp-2); text-align: left; border-bottom: 1px solid var(--c-border); white-space: nowrap; }
.cd-table th { color: var(--c-text-muted); font-weight: 600; }
.cd-empty { color: var(--c-text-faint); text-align: center; }
</style>