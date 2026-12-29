<script setup lang="ts">
/**
 * Manual QR payment console.
 *
 * The operator's view of the own-QR sales channel. It sells from a PRE-GENERATED
 * pool, so it leads with stock: an empty pool means ordering fails for every
 * buyer, and that is the one operational fact an operator must see first.
 *
 * Actions:
 * - list + filter orders by lifecycle status;
 * - open one order's detail and its full confirmation log;
 * - confirm receipt of a pending MANUAL order — the ONLY settlement path for
 *   this channel. The operator verifies the transfer against the order number
 *   in their collection account first; buyer polling never settles anything;
 * - generate a batch of codes into the pool.
 *
 * No plaintext code is shown for an ORDER: in the pool model a code's plaintext
 * is unrecoverable after generation, and a paying buyer never needs one (payment
 * binds the licence to their email and they sign in). The ONE place plaintexts
 * appear is the generate-codes dialog, which is the operator's single chance to
 * save them.
 */
import {
  NAlert,
  NButton,
  NDataTable,
  NDrawer,
  NDrawerContent,
  NForm,
  NFormItem,
  NInput,
  NInputNumber,
  NModal,
  NPagination,
  NPopconfirm,
  NSelect,
  NSpace,
  NStatistic,
  NTag,
  useMessage,
  type DataTableColumns,
} from "naive-ui";
import { computed, h, onMounted, ref } from "vue";

import {
  generatePoolCodes,
  getCodePoolStatus,
  getPaymentOrder,
  listPaymentOrders,
  confirmPaymentOrder,
} from "@/api/adminApi";
import { toApiError } from "@/api/client";
import SalesChannelSwitch from "@/components/admin/SalesChannelSwitch.vue";
import type {
  CodePoolGenerateOut,
  CodePoolStatus,
  PaymentOrderDetail,
  PaymentOrderOut,
} from "@/api/adminTypes";

const message = useMessage();

/** Status filter options; values match `PaymentOrderStatus` on the backend. */
const STATUS_OPTIONS = [
  { label: "全部", value: "" },
  { label: "待支付", value: "pending" },
  { label: "已支付", value: "paid" },
  { label: "已取消", value: "cancelled" },
];

/** Human label + tag type per status, so the table reads at a glance. */
const STATUS_META: Record<
  string,
  { label: string; type: "default" | "info" | "success" | "warning" | "error" }
> = {
  pending: { label: "待支付", type: "warning" },
  paid: { label: "已支付", type: "success" },
  cancelled: { label: "已取消", type: "default" },
};

/** Human label per callback verdict, for the detail drawer. */
const CALLBACK_META: Record<string, string> = {
  accepted: "已受理并发卡",
  duplicate: "重复回调（已忽略）",
  rejected_signature: "验签失败",
  rejected_amount: "金额不符",
  rejected_status: "非支付成功状态",
  not_found: "订单不存在",
  error: "处理异常",
};

const loading = ref(false);
const rows = ref<PaymentOrderOut[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const statusFilter = ref("");

// Pool stock.
const pool = ref<CodePoolStatus | null>(null);
const poolLoading = ref(false);

// Detail drawer.
const detailOpen = ref(false);
const detail = ref<PaymentOrderDetail | null>(null);
const detailLoading = ref(false);

// Generate-codes modal.
const genOpen = ref(false);
const genForm = ref({ count: 50, kind: "full", expire_days: 0, label: "" });
const generating = ref(false);
const generated = ref<CodePoolGenerateOut | null>(null);
const generatedOpen = ref(false);

async function load(): Promise<void> {
  loading.value = true;
  try {
    const data = await listPaymentOrders({
      page: page.value,
      size: pageSize.value,
      status: statusFilter.value || undefined,
    });
    rows.value = data.items;
    total.value = data.meta.total;
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    loading.value = false;
  }
}

async function loadPool(): Promise<void> {
  poolLoading.value = true;
  try {
    pool.value = await getCodePoolStatus();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    poolLoading.value = false;
  }
}

function onStatusChange(): void {
  page.value = 1;
  void load();
}

function onPageChange(p: number): void {
  page.value = p;
  void load();
}

async function openDetail(row: PaymentOrderOut): Promise<void> {
  detailOpen.value = true;
  detailLoading.value = true;
  detail.value = null;
  try {
    detail.value = await getPaymentOrder(row.id);
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    detailLoading.value = false;
  }
}

/** Settle a pending MANUAL order after the operator verified the transfer. */
async function onConfirm(row: PaymentOrderOut): Promise<void> {
  try {
    const out = await confirmPaymentOrder(row.id);
    if (out.status === "paid") {
      message.success(`订单 ${out.out_trade_no} 已确认收款并入账`);
    } else {
      message.warning(`订单未入账（当前：${STATUS_META[out.status]?.label ?? out.status}）`);
    }
    await Promise.all([load(), loadPool()]);
    if (detailOpen.value && detail.value?.id === row.id) {
      detail.value = await getPaymentOrder(row.id);
    }
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function submitGenerate(): Promise<void> {
  if (generating.value) return;
  generating.value = true;
  try {
    const out = await generatePoolCodes({
      count: genForm.value.count,
      kind: genForm.value.kind as "full" | "trial" | "internal",
      expire_days: genForm.value.expire_days,
      label: genForm.value.label.trim() || undefined,
    });
    genOpen.value = false;
    generated.value = out;
    generatedOpen.value = true;
    await loadPool();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    generating.value = false;
  }
}

async function copyCodes(): Promise<void> {
  if (!generated.value) return;
  try {
    await navigator.clipboard.writeText(generated.value.codes.join("\n"));
    message.success(`已复制 ${generated.value.codes.length} 个激活码`);
  } catch {
    message.warning("复制失败，请手动选择文本复制");
  }
}

function callbackType(result: string): "success" | "error" | "warning" | "default" | "info" {
  if (result === "accepted") return "success";
  if (result === "duplicate") return "info";
  if (result.startsWith("rejected") || result === "error") return "error";
  return "default";
}

const columns = computed<DataTableColumns<PaymentOrderOut>>(() => [
  { title: "订单号", key: "out_trade_no", ellipsis: { tooltip: true }, width: 190 },
  {
    title: "状态",
    key: "status",
    width: 100,
    render: (row) => {
      const meta = STATUS_META[row.status] ?? { label: row.status, type: "default" as const };
      return h(NTag, { type: meta.type, size: "small", bordered: false }, { default: () => meta.label });
    },
  },
  { title: "买家邮箱", key: "buyer_email", ellipsis: { tooltip: true } },
  { title: "金额", key: "amount", width: 90, render: (row) => (row.amount ? `¥${row.amount}` : "—") },
  { title: "激活码前缀", key: "code_prefix", width: 120, render: (row) => row.code_prefix ?? "—" },
  {
    title: "创建时间",
    key: "created_at",
    width: 170,
    render: (row) => (row.created_at ? row.created_at.replace("T", " ").slice(0, 19) : "—"),
  },
  {
    title: "操作",
    key: "actions",
    width: 150,
    render: (row) =>
      h(NSpace, { size: 8 }, {
        default: () => [
          h(NButton, { size: "tiny", onClick: () => openDetail(row) }, { default: () => "详情" }),
          // Only a pending MANUAL order can be confirmed; terminal ones are
          // already settled or cancelled, and other channels settle on their own.
          row.status === "pending" && row.channel === "manual"
            ? h(
                NPopconfirm,
                { onPositiveClick: () => onConfirm(row) },
                {
                  default: () => `确认已收到订单 ${row.out_trade_no} 的款项？确认后立即发卡或加 Credits，操作不可撤销。`,
                  trigger: () =>
                    h(NButton, { size: "tiny", type: "primary" }, { default: () => "确认收款" }),
                },
              )
            : null,
        ],
      }),
  },
]);

onMounted(() => {
  void load();
  void loadPool();
});
</script>

<template>
  <div class="pay">
    <SalesChannelSwitch />
    <!-- Pool stock first: an empty pool blocks every purchase. -->
    <div class="pay__pool">
      <n-alert
        v-if="pool && pool.available === 0"
        type="error"
        :bordered="false"
        class="pay__pool-alert"
      >
        激活码池已空，买家将无法下单。请立即生成激活码。
      </n-alert>
      <n-alert v-else-if="pool && pool.available < 10" type="warning" :bordered="false" class="pay__pool-alert">
        激活码池存量偏低（{{ pool.available }} 个），建议尽快补充。
      </n-alert>

      <div class="pay__pool-stats">
        <n-statistic label="可用" :value="pool?.available ?? 0" />
        <n-statistic label="锁定中" :value="pool?.locked ?? 0" />
        <n-statistic label="已使用" :value="pool?.used ?? 0" />
        <n-statistic label="已过期" :value="pool?.expired ?? 0" />
        <n-statistic label="已吊销" :value="pool?.revoked ?? 0" />
        <n-statistic label="合计" :value="pool?.total ?? 0" />
      </div>
      <n-space :size="8">
        <n-button size="small" :loading="poolLoading" @click="loadPool">刷新存量</n-button>
        <n-button size="small" type="primary" @click="genOpen = true">生成激活码</n-button>
      </n-space>
    </div>

    <div class="pay__toolbar">
      <n-space align="center" :size="12" wrap>
        <n-select
          class="pay__filter"
          :value="statusFilter"
          :options="STATUS_OPTIONS"
          size="small"
          @update:value="(v: string) => { statusFilter = v; onStatusChange(); }"
        />
        <n-button size="small" :loading="loading" @click="load">刷新</n-button>
      </n-space>
    </div>

    <n-data-table
      :columns="columns"
      :data="rows"
      :loading="loading"
      :row-key="(r: PaymentOrderOut) => r.id"
      size="small"
      :scroll-x="900"
    />

    <div class="pay__pager">
      <n-pagination :page="page" :page-size="pageSize" :item-count="total" @update:page="onPageChange" />
    </div>

    <!-- Order detail drawer: order snapshot + full confirmation log -->
    <n-drawer v-model:show="detailOpen" :width="600" placement="right">
      <n-drawer-content title="订单详情" closable>
        <n-spin :show="detailLoading">
          <div v-if="detail" class="pay__detail">
            <p><strong>订单号：</strong>{{ detail.out_trade_no }}</p>
            <p><strong>状态：</strong>{{ STATUS_META[detail.status]?.label ?? detail.status }}</p>
            <p><strong>买家邮箱：</strong>{{ detail.buyer_email ?? "—" }}</p>
            <p><strong>金额：</strong>{{ detail.amount ? `¥${detail.amount}` : "—" }}</p>
            <p><strong>商品：</strong>{{ detail.title ?? "—" }}</p>
            <p><strong>交易流水号：</strong>{{ detail.transaction_id ?? "—" }}</p>
            <p><strong>平台订单号：</strong>{{ detail.open_order_id ?? "—" }}</p>
            <p><strong>平台状态：</strong>{{ detail.platform_status ?? "—" }}</p>
            <p><strong>激活码前缀：</strong>{{ detail.code_prefix ?? "—" }}</p>
            <p><strong>支付时间：</strong>{{ detail.paid_at ?? "—" }}</p>
            <p><strong>取消时间：</strong>{{ detail.cancelled_at ?? "—" }}</p>

            <p v-if="detail.status === 'pending' && detail.channel === 'manual'" class="pay__detail-action">
              <n-popconfirm @positive-click="onConfirm(detail as PaymentOrderOut)">
                <template #trigger>
                  <n-button size="tiny" type="primary">确认收款并入账</n-button>
                </template>
                确认已收到此订单的款项？确认后立即发卡或加 Credits，操作不可撤销。
              </n-popconfirm>
            </p>

            <p class="pay__raw-label"><strong>下单响应快照：</strong></p>
            <pre class="pay__raw">{{ detail.raw_response ?? "（无）" }}</pre>

            <p class="pay__raw-label"><strong>确认 / 回调记录（{{ detail.callbacks.length }}）：</strong></p>
            <div v-if="detail.callbacks.length" class="pay__callbacks">
              <div v-for="cb in detail.callbacks" :key="cb.id" class="pay__callback">
                <div class="pay__callback-head">
                  <n-tag :type="callbackType(cb.result)" size="small" :bordered="false">
                    {{ CALLBACK_META[cb.result] ?? cb.result }}
                  </n-tag>
                  <span class="pay__callback-dir">{{ cb.direction === "notify" ? "回调" : cb.direction === "query" ? "查单" : "人工确认" }}</span>
                  <span class="pay__callback-time">{{ cb.created_at?.replace("T", " ").slice(0, 19) ?? "" }}</span>
                </div>
                <div class="pay__callback-meta">
                  验签：{{ cb.signature_valid ? "通过" : "失败" }} ·
                  金额：{{ cb.amount_matched === null ? "未核对" : cb.amount_matched ? "一致" : "不符" }}
                  <span v-if="cb.error_detail"> · {{ cb.error_detail }}</span>
                </div>
                <pre class="pay__callback-raw">{{ cb.raw_payload }}</pre>
              </div>
            </div>
            <p v-else class="pay__muted">暂无确认或回调记录。</p>
          </div>
        </n-spin>
      </n-drawer-content>
    </n-drawer>

    <!-- Generate codes modal -->
    <n-modal
      v-model:show="genOpen"
      preset="dialog"
      title="生成激活码入池"
      positive-text="生成"
      negative-text="取消"
      :loading="generating"
      @positive-click="submitGenerate"
    >
      <n-form label-placement="top">
        <n-form-item label="数量">
          <n-input-number v-model:value="genForm.count" :min="1" :max="10000" class="pay__full" />
        </n-form-item>
        <n-form-item label="类型">
          <n-select
            v-model:value="genForm.kind"
            :options="[
              { label: '正式（full）', value: 'full' },
              { label: '试用（trial）', value: 'trial' },
              { label: '内部（internal）', value: 'internal' },
            ]"
          />
        </n-form-item>
        <n-form-item label="有效天数（0 为永久）">
          <n-input-number v-model:value="genForm.expire_days" :min="0" :max="3650" class="pay__full" />
        </n-form-item>
        <n-form-item label="批次标签（选填）">
          <n-input v-model:value="genForm.label" placeholder="例如 2026春季" />
        </n-form-item>
      </n-form>
      <p class="pay__modal-hint">
        生成的激活码进入可用池，买家支付成功后自动分配。明文只在生成后展示一次（库存量存哈希），如需人工发放请及时保存。
      </p>
    </n-modal>

    <!-- Generated codes result: the ONE place plaintext codes are shown -->
    <n-modal
      v-model:show="generatedOpen"
      preset="dialog"
      title="激活码已生成"
      positive-text="复制全部"
      negative-text="关闭"
      @positive-click="copyCodes"
    >
      <div v-if="generated" class="pay__generated">
        <p><strong>批次：</strong>{{ generated.batch }} · <strong>数量：</strong>{{ generated.count }}</p>
        <pre class="pay__generated-codes">{{ generated.codes.join("\n") }}</pre>
        <p class="pay__generated-warn">
          明文只显示这一次。池内码在买家支付后自动分配，通常无需手动发放；如需人工发放请立即复制保存。
        </p>
      </div>
    </n-modal>
  </div>
</template>

<style scoped>
.pay {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.pay__pool {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.pay__pool-alert {
  margin: 0;
}

.pay__pool-stats {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-5);
  padding: var(--sp-3) var(--sp-4);
  background: var(--c-bg-sunken);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  box-shadow: var(--nm-inset-sm);
}

.pay__toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-3);
}

.pay__filter {
  width: 160px;
}

.pay__pager {
  display: flex;
  justify-content: flex-end;
}

.pay__full {
  width: 100%;
}

.pay__muted {
  color: var(--c-text-faint);
  font-size: var(--fs-sm);
}

.pay__detail p {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.pay__detail-action {
  margin: var(--sp-3) 0;
}

.pay__raw-label {
  margin-top: var(--sp-3) !important;
}

.pay__raw {
  margin: 0;
  padding: var(--sp-3);
  max-height: 160px;
  overflow: auto;
  font-size: var(--fs-xs);
  line-height: 1.6;
  background: var(--c-bg-sunken);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  white-space: pre-wrap;
  word-break: break-all;
  box-shadow: var(--nm-inset-sm);
}

.pay__callbacks {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.pay__callback {
  padding: var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
}

.pay__callback-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-bottom: var(--sp-1);
}

.pay__callback-dir,
.pay__callback-time {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.pay__callback-time {
  margin-left: auto;
}

.pay__callback-meta {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  margin-bottom: var(--sp-2);
}

.pay__callback-raw {
  margin: 0;
  padding: var(--sp-2);
  max-height: 120px;
  overflow: auto;
  font-size: var(--fs-xs);
  line-height: 1.5;
  background: var(--c-bg-sunken);
  border-radius: var(--r-sm);
  white-space: pre-wrap;
  word-break: break-all;
  box-shadow: var(--nm-inset-sm);
}

.pay__modal-hint {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-xs);
  line-height: 1.7;
  color: var(--c-text-faint);
}

.pay__generated p {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
}

.pay__generated-codes {
  padding: var(--sp-3);
  max-height: 260px;
  overflow: auto;
  background: var(--c-bg-sunken);
  border: 1px dashed var(--c-border-strong);
  border-radius: var(--r-md);
  user-select: all;
  font-size: var(--fs-sm);
  line-height: 1.8;
  letter-spacing: 0.04em;
  box-shadow: var(--nm-inset-sm);
}

.pay__generated-warn {
  font-size: var(--fs-xs) !important;
  line-height: 1.7;
  color: var(--c-warning);
}
</style>
