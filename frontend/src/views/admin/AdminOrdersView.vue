<script setup lang="ts">
/**
 * Afdian order console.
 *
 * The operator's view of code sales. Five actions, all backed by an endpoint in
 * `api/adminApi.ts`:
 *
 * - list + filter orders by lifecycle status;
 * - open one order's raw platform payload (why an order parked for a missing
 *   email — the operator reads exactly what afdian sent);
 * - bind an email to a parked order and mint its code;
 * - record a payment that arrived offline and mint its code;
 * - pull recent orders from the platform on demand, and test the credentials.
 *
 * The plaintext code is shown ONLY in the result dialog of the three minting
 * actions (bind / manual / sync). It is never in the list or detail rows — those
 * carry just the prefix — because the backend does not return it there. The
 * dialog says plainly that this is the one chance to copy it, since a later sync
 * reports the order as a duplicate and discloses nothing.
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
  NSelect,
  NSpace,
  NTag,
  useMessage,
  type DataTableColumns,
} from "naive-ui";
import { computed, h, onMounted, ref } from "vue";

import {
  bindOrderEmail,
  createManualOrder,
  getAllConfig,
  getOrder,
  listOrders,
  putConfig,
  syncOrders,
  testConnection,
} from "@/api/adminApi";
import { toApiError } from "@/api/client";
import type {
  AfdianOrder,
  AfdianOrderDetail,
  IssuedCode,
} from "@/api/adminTypes";

const message = useMessage();

/** Status filter options; values match `AfdianOrderStatus` on the backend. */
const STATUS_OPTIONS = [
  { label: "全部", value: "" },
  { label: "待绑定邮箱", value: "pending_email" },
  { label: "已发码", value: "issued" },
  { label: "已使用", value: "redeemed" },
  { label: "手动登记", value: "manual" },
  { label: "未支付", value: "unpaid" },
];

/** Human label + tag type per status, so the table reads at a glance. */
const STATUS_META: Record<string, { label: string; type: "default" | "info" | "success" | "warning" | "error" }> = {
  unpaid: { label: "未支付", type: "default" },
  pending_email: { label: "待绑定邮箱", type: "warning" },
  issued: { label: "已发码", type: "success" },
  redeemed: { label: "已使用", type: "info" },
  manual: { label: "手动登记", type: "default" },
};

const loading = ref(false);
const rows = ref<AfdianOrder[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const statusFilter = ref("");

// Detail drawer.
const detailOpen = ref(false);
const detail = ref<AfdianOrderDetail | null>(null);
const detailLoading = ref(false);

// Bind-email modal (for a parked order).
const bindOpen = ref(false);
const bindTarget = ref<AfdianOrder | null>(null);
const bindEmailValue = ref("");
const binding = ref(false);

// Manual-order modal.
const manualOpen = ref(false);
const manualForm = ref({ out_trade_no: "", email: "", total_amount: "", note: "" });
const creating = ref(false);

// Sync modal.
const syncOpen = ref(false);
const syncing = ref(false);
const syncPage = ref(1);
const syncTradeNo = ref("");

// Issued-code result dialog: the ONE place a plaintext code is shown.
const issuedOpen = ref(false);
const issued = ref<IssuedCode | null>(null);

async function load(): Promise<void> {
  loading.value = true;
  try {
    const data = await listOrders({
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

function onStatusChange(): void {
  page.value = 1;
  void load();
}

function onPageChange(p: number): void {
  page.value = p;
  void load();
}

async function openDetail(row: AfdianOrder): Promise<void> {
  detailOpen.value = true;
  detailLoading.value = true;
  detail.value = null;
  try {
    detail.value = await getOrder(row.id);
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    detailLoading.value = false;
  }
}

function openBind(row: AfdianOrder): void {
  bindTarget.value = row;
  bindEmailValue.value = row.buyer_email ?? "";
  bindOpen.value = true;
}

async function submitBind(): Promise<void> {
  if (!bindTarget.value || binding.value) return;
  binding.value = true;
  try {
    const result = await bindOrderEmail(bindTarget.value.id, {
      email: bindEmailValue.value.trim(),
    });
    bindOpen.value = false;
    issued.value = result;
    issuedOpen.value = true;
    await load();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    binding.value = false;
  }
}

async function submitManual(): Promise<void> {
  if (creating.value) return;
  creating.value = true;
  try {
    const result = await createManualOrder({
      out_trade_no: manualForm.value.out_trade_no.trim(),
      email: manualForm.value.email.trim(),
      total_amount: manualForm.value.total_amount.trim() || undefined,
      note: manualForm.value.note.trim() || undefined,
    });
    manualOpen.value = false;
    manualForm.value = { out_trade_no: "", email: "", total_amount: "", note: "" };
    issued.value = result;
    issuedOpen.value = true;
    await load();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    creating.value = false;
  }
}

async function submitSync(): Promise<void> {
  if (syncing.value) return;
  syncing.value = true;
  try {
    const out = await syncOrders({
      page: syncPage.value,
      out_trade_no: syncTradeNo.value.trim() || undefined,
    });
    syncOpen.value = false;
    message.success(`拉取 ${out.fetched} 单，新增 ${out.created}，发码 ${out.codes_issued}`);
    // If the sync minted codes, surface the first so the operator can relay it.
    const firstIssued = out.orders.find((o) => o.code);
    if (firstIssued && firstIssued.email && firstIssued.code) {
      issued.value = {
        order_id: firstIssued.order_id,
        out_trade_no: firstIssued.out_trade_no,
        email: firstIssued.email,
        code: firstIssued.code,
        status: firstIssued.status,
      };
      issuedOpen.value = true;
    }
    await load();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    syncing.value = false;
  }
}

async function onTestConnection(): Promise<void> {
  try {
    const out = await testConnection();
    message.success(`连接正常，user_id=${out.user_id}`);
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function copyIssued(): Promise<void> {
  if (!issued.value) return;
  try {
    await navigator.clipboard.writeText(issued.value.code);
    message.success("激活码已复制");
  } catch {
    message.warning("复制失败，请手动选择文本复制");
  }
}

const columns = computed<DataTableColumns<AfdianOrder>>(() => [
  { title: "订单号", key: "out_trade_no", ellipsis: { tooltip: true }, width: 180 },
  {
    title: "状态",
    key: "status",
    width: 110,
    render: (row) => {
      const meta = STATUS_META[row.status] ?? { label: row.status, type: "default" as const };
      return h(NTag, { type: meta.type, size: "small", bordered: false }, { default: () => meta.label });
    },
  },
  {
    title: "买家邮箱",
    key: "buyer_email",
    ellipsis: { tooltip: true },
    render: (row) => row.buyer_email ?? h("span", { class: "orders__muted" }, "（未绑定）"),
  },
  { title: "金额", key: "total_amount", width: 90, render: (row) => row.total_amount ?? "—" },
  { title: "激活码前缀", key: "code_prefix", width: 130, render: (row) => row.code_prefix ?? "—" },
  {
    title: "操作",
    key: "actions",
    width: 180,
    render: (row) =>
      h(NSpace, { size: 8 }, {
        default: () => [
          h(NButton, { size: "tiny", onClick: () => openDetail(row) }, { default: () => "详情" }),
          // Binding only makes sense for a paid order that has no code yet.
          row.status === "pending_email" || (!row.code_id && row.status !== "unpaid")
            ? h(
                NButton,
                { size: "tiny", type: "primary", onClick: () => openBind(row) },
                { default: () => row.buyer_email ? "改邮箱" : "绑定邮箱" },
              )
            : null,
        ],
      }),
  },
]);

// v1.2.4：爱发电售卖状态可见 + 一键启用（不再静态标注「暂不启用」）。
const afdianEnabled = ref(false);
const afdianEntryVisible = ref(false);
/** 凭据是否齐备：user_id / token / 作者主页链接三者都有值。 */
const afdianReady = ref(false);
const cfgLoading = ref(false);
const enabling = ref(false);

async function loadAfdianState(): Promise<void> {
  cfgLoading.value = true;
  try {
    const cfg = await getAllConfig();
    const map = new Map(cfg.items.map((i) => [i.key, i.value]));
    const truthy = (v: unknown): boolean => v === true || v === "true" || v === 1 || v === "1";
    const nonEmpty = (v: unknown): boolean => typeof v === "string" && v.trim() !== "" && v !== "***set***";
    afdianEnabled.value = truthy(map.get("afdian_enabled"));
    afdianEntryVisible.value = truthy(map.get("afdian_entry_visible"));
    // 密钥类字段返回掩码即视为已配置。
    const tokenSet = map.get("afdian_token") === "***set***" || nonEmpty(map.get("afdian_token"));
    afdianReady.value =
      nonEmpty(map.get("afdian_user_id")) && tokenSet && nonEmpty(map.get("afdian_home_url"));
  } catch {
    // 配置读取失败不阻塞订单列表；横幅保持未知态。
  } finally {
    cfgLoading.value = false;
  }
}

async function enableAfdian(): Promise<void> {
  if (enabling.value) return;
  enabling.value = true;
  try {
    await putConfig({ afdian_enabled: true, afdian_entry_visible: true });
    message.success("爱发电售卖已启用，登录页入口与购买渠道同步开放。");
    if (!afdianReady.value) {
      message.warning("尚未配置爱发电 user_id / token / 作者主页，回调自动发码暂不可用，请到「站点配置 → 爱发电赞助」补齐。");
    }
    await loadAfdianState();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    enabling.value = false;
  }
}

onMounted(() => {
  void load();
  void loadAfdianState();
});
</script>

<template>
  <div class="orders">
    <n-alert
      v-if="afdianEnabled"
      type="success"
      :bordered="false"
      class="orders__notice"
    >
      爱发电售卖已启用{{ afdianEntryVisible ? "，登录页入口已显示" : "（入口开关未打开，买家看不到入口）" }}。
      本页可查询订单、补绑邮箱发码、手动登记与从平台拉单。
      <template v-if="!afdianReady">
        凭据尚未配齐（user_id / token / 作者主页），自动发码暂不可用，请到「站点配置 → 爱发电赞助」补齐。
      </template>
    </n-alert>
    <n-alert v-else type="info" :bordered="false" class="orders__notice">
      爱发电售卖当前未开启，购买走站内「去支付」。历史订单查询与补绑能力不受影响。
      <n-button
        size="small"
        type="primary"
        :loading="enabling || cfgLoading"
        class="orders__enable"
        @click="enableAfdian"
      >
        一键启用爱发电售卖
      </n-button>
    </n-alert>
    <div class="orders__toolbar">
      <n-space align="center" :size="12" wrap>
        <n-select
          class="orders__filter"
          :value="statusFilter"
          :options="STATUS_OPTIONS"
          size="small"
          @update:value="(v: string) => { statusFilter = v; onStatusChange(); }"
        />
        <n-button size="small" :loading="loading" @click="load">刷新</n-button>
        <n-button size="small" @click="syncOpen = true">从爱发电拉取</n-button>
        <n-button size="small" type="primary" @click="manualOpen = true">手动登记订单</n-button>
        <n-button size="small" tertiary @click="onTestConnection">测试连接</n-button>
      </n-space>
    </div>

    <n-data-table
      :columns="columns"
      :data="rows"
      :loading="loading"
      :row-key="(r: AfdianOrder) => r.id"
      size="small"
      :scroll-x="820"
    />

    <div class="orders__pager">
      <n-pagination
        :page="page"
        :page-size="pageSize"
        :item-count="total"
        @update:page="onPageChange"
      />
    </div>

    <!-- Order detail drawer -->
    <n-drawer v-model:show="detailOpen" :width="520" placement="right">
      <n-drawer-content title="订单详情" closable>
        <n-spin :show="detailLoading">
          <div v-if="detail" class="orders__detail">
            <p><strong>订单号：</strong>{{ detail.out_trade_no }}</p>
            <p><strong>状态：</strong>{{ STATUS_META[detail.status]?.label ?? detail.status }}</p>
            <p><strong>买家邮箱：</strong>{{ detail.buyer_email ?? "（未绑定）" }}</p>
            <p><strong>金额：</strong>{{ detail.total_amount ?? "—" }}</p>
            <p><strong>激活码前缀：</strong>{{ detail.code_prefix ?? "—" }}</p>
            <p><strong>支付时间：</strong>{{ detail.paid_at ?? "—" }}</p>
            <p class="orders__remark"><strong>订单留言：</strong>{{ detail.remark ?? "（无）" }}</p>
            <p class="orders__raw-label"><strong>平台原始数据：</strong></p>
            <pre class="orders__raw">{{ JSON.stringify(detail.raw_payload ?? {}, null, 2) }}</pre>
          </div>
        </n-spin>
      </n-drawer-content>
    </n-drawer>

    <!-- Bind email modal -->
    <n-modal v-model:show="bindOpen" preset="dialog" title="绑定买家邮箱并发码" positive-text="绑定并发码" negative-text="取消" :loading="binding" @positive-click="submitBind">
      <n-form label-placement="top">
        <n-form-item label="买家邮箱">
          <n-input v-model:value="bindEmailValue" placeholder="buyer@example.com" />
        </n-form-item>
      </n-form>
      <p class="orders__modal-hint">
        用于已支付但没能从订单留言里解析出邮箱的订单。绑定后立即生成激活码。
      </p>
    </n-modal>

    <!-- Manual order modal -->
    <n-modal v-model:show="manualOpen" preset="dialog" title="手动登记订单" positive-text="创建并发码" negative-text="取消" :loading="creating" @positive-click="submitManual">
      <n-form label-placement="top">
        <n-form-item label="订单参考号" required>
          <n-input v-model:value="manualForm.out_trade_no" placeholder="例如 MANUAL-2026-001" />
        </n-form-item>
        <n-form-item label="买家邮箱" required>
          <n-input v-model:value="manualForm.email" placeholder="buyer@example.com" />
        </n-form-item>
        <n-form-item label="金额（选填）">
          <n-input v-model:value="manualForm.total_amount" placeholder="例如 29.90" />
        </n-form-item>
        <n-form-item label="备注（选填）">
          <n-input v-model:value="manualForm.note" type="textarea" :rows="2" />
        </n-form-item>
      </n-form>
      <p class="orders__modal-hint">用于银行转账、当面收款等平台外交易，生成的激活码买家同样可凭邮箱自助查询。</p>
    </n-modal>

    <!-- Sync modal -->
    <n-modal v-model:show="syncOpen" preset="dialog" title="从爱发电拉取订单" positive-text="拉取" negative-text="取消" :loading="syncing" @positive-click="submitSync">
      <n-form label-placement="top">
        <n-form-item label="指定订单号（选填）">
          <n-input v-model:value="syncTradeNo" placeholder="留空则按页拉取最近订单" />
        </n-form-item>
        <n-form-item v-if="!syncTradeNo" label="起始页">
          <n-input-number v-model:value="syncPage" :min="1" :max="1000" placeholder="1" />
        </n-form-item>
      </n-form>
      <p class="orders__modal-hint">拉取会用平台签名接口核实订单真实性，比信任回调更安全。</p>
    </n-modal>

    <!-- Issued code result: the ONE place a plaintext code is shown -->
    <n-modal v-model:show="issuedOpen" preset="dialog" title="激活码已生成" positive-text="复制激活码" negative-text="关闭" @positive-click="copyIssued">
      <div v-if="issued" class="orders__issued">
        <p><strong>订单号：</strong>{{ issued.out_trade_no }}</p>
        <p><strong>绑定邮箱：</strong>{{ issued.email }}</p>
        <p class="orders__issued-code"><code>{{ issued.code }}</code></p>
        <p class="orders__issued-warn">
          请立即复制并转交买家。此激活码明文只显示这一次；列表与详情里只会看到前缀。买家之后也可凭邮箱在登录页自助查询。
        </p>
      </div>
    </n-modal>
  </div>
</template>

<style scoped>
.orders {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.orders__enable {
  margin-left: var(--sp-3);
}

.orders__toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-3);
}

.orders__filter {
  width: 160px;
}

.orders__pager {
  display: flex;
  justify-content: flex-end;
}

.orders__muted {
  color: var(--c-text-faint);
}

.orders__detail p {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.orders__remark {
  white-space: pre-wrap;
}

.orders__raw-label {
  margin-top: var(--sp-3) !important;
}

.orders__raw {
  margin: 0;
  padding: var(--sp-3);
  max-height: 240px;
  overflow: auto;
  font-size: var(--fs-xs);
  line-height: 1.6;
  background: var(--c-bg-sunken);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
}

.orders__modal-hint {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-xs);
  line-height: 1.7;
  color: var(--c-text-faint);
}

.orders__issued p {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
}

.orders__issued-code {
  padding: var(--sp-3);
  background: var(--c-bg-sunken);
  border: 1px dashed var(--c-border-strong);
  border-radius: var(--r-md);
}

.orders__issued-code code {
  user-select: all;
  font-size: var(--fs-base);
  font-weight: 700;
  color: var(--c-accent);
  letter-spacing: 0.06em;
}

.orders__issued-warn {
  font-size: var(--fs-xs) !important;
  line-height: 1.7;
  color: var(--c-warning);
}
</style>
