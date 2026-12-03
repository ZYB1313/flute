<script setup lang="ts">
/**
 * 订阅：Credits 余额、页数与 Credits 对照表、加量包。
 *
 * 这一页要回答的三个问题
 * --------------------
 * 1. 「我买的永久授权到底永久了什么？」—— 阅读/搜索/图谱/测验/费曼永久不限次，
 *    费率表里明确标 0 Credits。这是用户敢再掏钱的前提。
 * 2. 「页数和 Credits 怎么换？」—— 对照表由后端下发，与计费同源，不硬编码。
 * 3. 「Credits 用完了怎么办？」—— 可自愿买加量包；**不买也不影响任何已有功能**。
 *
 * 为什么用 Credits 而不是页数
 * --------------------------
 * 将来会有别的付费功能。若每个功能各自一个余额，用户面前会出现三个互不相干的
 * 数字。Credits 把「买什么」和「花在哪」分开，页数只是其中一种计价单位。
 */
import { NButton, NSpin, NTag } from "naive-ui";
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import {
  TX_LABELS,
  fetchCreditTransactions,
  fetchMyTopupOrders,
  fetchShopOverview,
  getTopupStatus,
  type CreditTx,
  type MyTopupOrder,
  type Product,
  type ShopOverview,
} from "@/api/shop";
import { toApiError } from "@/api/client";
import { getInviteOverview, type InviteOverview } from "@/api/invite";
import TopupDialog from "@/components/shop/TopupDialog.vue";

const router = useRouter();
const data = ref<ShopOverview | null>(null);
const txs = ref<CreditTx[]>([]);
const loading = ref(true);
const errorMsg = ref<string | null>(null);
const showHistory = ref(false);

/** 购买弹窗：选中的加量包与开关。 */
const buyOpen = ref(false);
const buyProduct = ref<Product | null>(null);

function openBuy(p: Product): void {
  buyProduct.value = p;
  buyOpen.value = true;
}

/** 到账后刷新余额与流水。 */
async function onSettled(): Promise<void> {
  await load();
  await loadMyOrders();
  if (showHistory.value) {
    try {
      txs.value = await fetchCreditTransactions();
    } catch {
      // 流水刷新失败不阻塞余额展示。
    }
  }
}

/** v1.2.2：最近一笔加量包订单——购买结果展示 + 刷新/跳转回来后的轮询恢复。 */
const myOrders = ref<MyTopupOrder[]>([]);
const lastOrder = computed(() => myOrders.value[0] ?? null);
const pendingOrder = computed(
  () => myOrders.value.find((o) => o.status === "pending") ?? null,
);
let resumeTimer: ReturnType<typeof setInterval> | null = null;

function stopResume(): void {
  if (resumeTimer) clearInterval(resumeTimer);
  resumeTimer = null;
}

async function loadMyOrders(): Promise<void> {
  try {
    myOrders.value = await fetchMyTopupOrders();
  } catch {
    myOrders.value = [];
  }
  syncResume();
}

/** 有待付订单就后台轮询；付完自动刷余额并停轮。关窗/刷新后回来也能续上。 */
function syncResume(): void {
  const pending = pendingOrder.value;
  if (!pending) {
    stopResume();
    return;
  }
  if (resumeTimer) return;
  resumeTimer = setInterval(async () => {
    const target = pendingOrder.value;
    if (!target) {
      stopResume();
      return;
    }
    try {
      const st = await getTopupStatus(target.out_trade_no);
      if (st.status === "paid") {
        stopResume();
        await load();
        await loadMyOrders();
      } else if (st.status === "cancelled") {
        stopResume();
        await loadMyOrders();
      }
    } catch {
      // 单次失败不致命，下一轮重试。
    }
  }, 4000);
}

onBeforeUnmount(stopResume);

/** v1.2.2：爱发电加量包通道启用后同样放行购买入口。 */
const anyChannel = computed(
  () => !!data.value?.channels?.hupijiao || !!data.value?.channels?.afdian,
);

/** 产品卡渠道展示：只展示后端目录里真实支持的渠道。 */
function visibleChannels(list: string[]): string[] {
  return list.filter((c) => c === "hupijiao" || c === "afdian");
}

const channelNames: Record<string, string> = {
  hupijiao: "在线支付",
  afdian: "爱发电",
  manual: "扫码转账",
};

async function load(): Promise<void> {
  loading.value = true;
  errorMsg.value = null;
  try {
    data.value = await fetchShopOverview();
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

async function toggleHistory(): Promise<void> {
  showHistory.value = !showHistory.value;
  if (showHistory.value && !txs.value.length) {
    try {
      txs.value = await fetchCreditTransactions();
    } catch (err) {
      errorMsg.value = toApiError(err).message;
    }
  }
}

function goSelfBuild(): void {
  void router.push({ name: "self-build" });
}

/** 我的邀请（v1.5）：分享码与战绩。失败不阻塞订阅页主体。 */
const invite = ref<InviteOverview | null>(null);
const inviteLink = computed(() =>
  invite.value ? `${window.location.origin}/login?invite=${invite.value.code}` : "",
);
async function loadInvite(): Promise<void> {
  try {
    invite.value = await getInviteOverview();
  } catch {
    invite.value = null;
  }
}
async function copyInvite(): Promise<void> {
  try {
    await navigator.clipboard.writeText(inviteLink.value);
  } catch {
    // 剪贴板被拒时不报错，链接仍在屏上可手动复制。
  }
}

onMounted(() => {
  void load();
  void loadInvite();
  void loadMyOrders();
});
</script>

<template>
  <section class="sub">
    <div class="sub__inner">
      <header class="sub__head">
        <div>
          <h1 class="sub__title">订阅</h1>
          <p class="sub__subtitle">
            Credits 是平台通用货币：购买加 Credits，各功能按下方费率消耗
          </p>
        </div>
        <NButton size="small" secondary @click="goSelfBuild">去自建库</NButton>
      </header>

      <NSpin v-if="loading" />
      <p v-else-if="errorMsg" class="sub__error" role="alert">{{ errorMsg }}</p>

      <template v-else-if="data">
        <!-- 余额 -->
        <div class="sub__wallet">
          <div class="sub__stat sub__stat--main">
            <span class="sub__stat-value">{{ data.wallet.balance }}</span>
            <span class="sub__stat-label">Credits 余额</span>
          </div>
          <div class="sub__stat">
            <span class="sub__stat-value">{{ data.wallet.pages_remaining }}</span>
            <span class="sub__stat-label">约可解析页数</span>
          </div>
          <div class="sub__stat">
            <span class="sub__stat-value">{{ data.wallet.pages_month_remaining }}</span>
            <span class="sub__stat-label">本月可解析</span>
          </div>
          <div class="sub__stat">
            <span class="sub__stat-value">{{ data.wallet.spent_total }}</span>
            <span class="sub__stat-label">累计消耗</span>
          </div>
        </div>

        <!-- 永久授权说明：这是用户敢再掏钱的前提，必须写在最前面 -->
        <div class="sub__permanent">
          <strong>你的永久授权包含什么</strong>
          <p>
            激活码是<strong>永久授权</strong>：阅读、全文搜索、知识图谱、命题测验、
            费曼讲解、「我的学习」看板，<strong>永久不限次、不再收费、不消耗 Credits</strong>。
            Credits 只用于「上传 PDF / PPT 自动建库」这类需要真实 AI 算力的功能。
            <strong>Credits 用尽也不影响任何已有功能</strong>，已建好的书永久可读可练。
          </p>
        </div>

        <!-- 费率对照表：站主要求明确写出页数与 Credits 的关系 -->
        <section class="sub__block">
          <h2 class="sub__block-title">页数与 Credits 对照表</h2>
          <p class="sub__hint">
            当前换算：<strong>1 页 = {{ data.wallet.credits_per_page }} Credits</strong>。
            下表与系统实际计费同源，展示即将扣除的数额。
          </p>
          <table class="sub__table">
            <thead>
              <tr>
                <th>功能</th>
                <th>计量单位</th>
                <th>消耗 Credits</th>
                <th>说明</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in data.rates" :key="row.feature">
                <td>{{ row.label }}</td>
                <td>{{ row.unit }}</td>
                <td>
                  <NTag v-if="row.credits === 0" size="small" type="success">免费</NTag>
                  <span v-else>{{ row.credits }}</span>
                </td>
                <td class="sub__note">{{ row.note }}</td>
              </tr>
            </tbody>
          </table>
          <p class="sub__hint">
            月度上限 {{ data.wallet.month_cap }} Credits（约
            {{ Math.floor(data.wallet.month_cap / data.wallet.credits_per_page) }} 页），
            只为避免大家挤在同一时间把解析服务占满，不是第二份收费额度。
          </p>
        </section>

        <!-- 加量包 -->
        <section class="sub__block">
          <h2 class="sub__block-title">加量包（可选）</h2>
          <p class="sub__hint">
            自愿购买，<strong>不买不影响任何已有功能</strong>。加量包<strong>永不过期</strong>，
            绑定当前账号、不可转赠。价格调整只对新购生效，已购 Credits 永不追溯。
          </p>
          <ul class="sub__products">
            <li
              v-for="p in data.products"
              :key="p.id"
              :class="['sub__product', p.highlight ? 'is-highlight' : '']"
            >
              <div class="sub__product-head">
                <span class="sub__product-name">{{ p.label }}</span>
                <NTag v-if="p.highlight" size="small" type="warning">推荐</NTag>
              </div>
              <span class="sub__product-credits">{{ p.credits }} Credits</span>
              <span class="sub__product-pages">约 {{ p.pages }} 页</span>
              <span class="sub__product-price">¥{{ p.price }}</span>
              <span class="sub__product-unit">
                每 100 页 ¥{{ p.price_per_100_pages }}
              </span>
              <span class="sub__product-channels">
                {{ visibleChannels(p.channels).map((c) => channelNames[c] ?? c).join(" · ") }}
              </span>
              <NButton
                size="small"
                type="primary"
                class="sub__buy"
                :disabled="!anyChannel || data.sales_paused"
                @click="openBuy(p)"
              >
                购买
              </NButton>
            </li>
          </ul>
          <p v-if="data.sales_paused" class="sub__hint" role="alert">
            成本护栏已暂停新购：当前定价低于成本，请联系站长调整。已购 Credits 不受影响。
          </p>
          <p v-else-if="!anyChannel" class="sub__hint">
            支付渠道尚未开放。需要补充 Credits 请联系站长，或在后台开启渠道后即可自助购买。
          </p>
          <p v-else class="sub__hint">
            自愿购买，未使用的加量包可退，已使用部分不退。
          </p>
          <p v-if="data.notice" class="sub__notice">{{ data.notice }}</p>

          <!-- v1.2.2：最近一笔购买结果；待付订单自动轮询，付完这里变「已到账」。 -->
          <div v-if="lastOrder" class="sub__last-order" role="status">
            <template v-if="lastOrder.status === 'paid'">
              <NTag type="success" size="small">已到账</NTag>
              <span>
                +{{ lastOrder.credits }} Credits · ¥{{ lastOrder.amount }} ·
                {{ lastOrder.channel === "afdian" ? "爱发电" : "在线支付" }} ·
                {{ (lastOrder.paid_at ?? "").slice(0, 16).replace("T", " ") }}
              </span>
            </template>
            <template v-else-if="lastOrder.status === 'pending'">
              <NTag type="warning" size="small">待付款</NTag>
              <span>
                ¥{{ lastOrder.amount }} · {{ lastOrder.credits }} Credits ·
                {{ lastOrder.channel === "afdian" ? "爱发电" : "在线支付" }}
              </span>
              <NButton
                v-if="lastOrder.channel === 'afdian' && data.afdian_home_url"
                size="tiny"
                secondary
                tag="a"
                :href="data.afdian_home_url"
                target="_blank"
              >
                去爱发电支付
              </NButton>
              <span class="sub__hint">支付完成后本页自动更新，无需刷新。</span>
            </template>
            <template v-else>
              <NTag size="small">已取消</NTag>
              <span>订单 {{ lastOrder.out_trade_no }} 未付款已关闭。</span>
            </template>
          </div>
        </section>

        <!-- 流水 -->
        <section class="sub__block">
          <div class="sub__block-head">
            <h2 class="sub__block-title">Credits 流水</h2>
            <NButton size="tiny" secondary @click="toggleHistory">
              {{ showHistory ? "收起" : "查看明细" }}
            </NButton>
          </div>
          <p class="sub__hint">
            每一笔增减都留痕、只追加不修改，余额恒等于流水之和。有疑问可据此核对。
          </p>
          <ul v-if="showHistory" class="sub__txs">
            <li v-for="(tx, i) in txs" :key="i" class="sub__tx">
              <span :class="['sub__tx-delta', tx.delta > 0 ? 'is-plus' : 'is-minus']">
                {{ tx.delta > 0 ? "+" : "" }}{{ tx.delta }}
              </span>
              <span class="sub__tx-reason">{{ TX_LABELS[tx.reason] ?? tx.reason }}</span>
              <span class="sub__tx-balance">余额 {{ tx.balance_after }}</span>
              <span class="sub__tx-time">{{ (tx.created_at ?? "").slice(0, 16).replace("T", " ") }}</span>
            </li>
            <li v-if="!txs.length" class="sub__hint">暂无流水。</li>
          </ul>
        </section>

        <!-- 我的邀请（v1.5） -->
        <section v-if="invite && invite.enabled" class="sub__block">
          <div class="sub__block-head">
            <h2 class="sub__block-title">我的邀请</h2>
            <NButton size="tiny" secondary @click="copyInvite">复制邀请链接</NButton>
          </div>
          <div class="sub__invite-notice" role="note">
            <h3 class="sub__invite-notice-title">邀请须知</h3>
            <ul>
              <li>好友注册时填你的邀请码，好友得 {{ invite.invitee_credits }} Credits。</li>
              <li>好友完成<strong>首次成功解析</strong>后，你再得 {{ invite.inviter_credits_per_invite }} Credits；空注册不发奖。</li>
              <li>你的累计奖励上限 {{ invite.cap_credits }} Credits。</li>
              <li>邀请码可反复使用；复制下方链接发给好友，打开自动填入。</li>
              <li>Credits 仅用于自建库解析；阅读 / 测验 / 费曼 / 图谱永久免费。</li>
            </ul>
          </div>
          <div class="sub__invite">
            <code class="sub__invite-code">{{ invite.code }}</code>
            <span class="sub__invite-stat">已邀请 {{ invite.invitee_count }} 人</span>
            <span class="sub__invite-stat">已转化 {{ invite.converted_count }} 人</span>
            <span class="sub__invite-stat">已得 {{ invite.earned_credits }} Credits</span>
          </div>
          <p class="sub__invite-link">{{ inviteLink }}</p>
        </section>
      </template>
    </div>

    <TopupDialog
      v-model:open="buyOpen"
      :product="buyProduct"
      :channels="data?.channels ?? { hupijiao: false, afdian: false, manual: false }"
      :sales-paused="data?.sales_paused ?? false"
      @settled="onSettled"
    />
  </section>
</template>

<style scoped>
.sub {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.sub__inner {
  max-width: 54rem;
  margin: 0 auto;
  padding: var(--sp-7) var(--sp-5);
  display: flex;
  flex-direction: column;
  gap: var(--sp-5);
}

.sub__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-4);
}

.sub__title {
  margin: 0;
  font-size: var(--fs-2xl);
}

.sub__subtitle {
  margin: var(--sp-1) 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.sub__invite-notice {
  padding: var(--sp-3) var(--sp-4);
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--c-accent) 8%, transparent);
  border: 1px solid color-mix(in srgb, var(--c-accent) 30%, transparent);
}

.sub__invite-notice-title {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
  font-weight: 700;
  color: var(--c-accent);
}

.sub__invite-notice ul {
  margin: 0;
  padding-left: 1.1em;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  font-size: var(--fs-sm);
  line-height: 1.7;
  color: var(--c-text-muted);
}

.sub__invite-notice strong {
  color: var(--c-text);
}

.sub__invite {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-4);
}

.sub__invite-code {
  user-select: all;
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-lg);
  font-weight: 700;
  letter-spacing: 0.08em;
  color: var(--c-accent);
}

.sub__invite-stat {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.sub__invite-link {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  word-break: break-all;
}

.sub__wallet {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-6);
  padding: var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
}

.sub__stat {
  display: flex;
  flex-direction: column;
}

.sub__stat-value {
  font-size: var(--fs-xl);
  font-weight: 680;
}

.sub__stat--main .sub__stat-value {
  font-size: var(--fs-2xl);
}

.sub__stat-label {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.sub__permanent {
  padding: var(--sp-4);
  border: 1px solid color-mix(in srgb, var(--c-success, var(--c-border-strong)) 40%, transparent);
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--c-success, var(--c-bg-sunken)) 8%, transparent);
  font-size: var(--fs-sm);
  line-height: 1.9;
}

.sub__permanent strong {
  display: inline;
}

.sub__permanent > strong:first-child {
  display: block;
  margin-bottom: var(--sp-1);
}

.sub__permanent p {
  margin: 0;
}

.sub__block {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.sub__block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
}

.sub__block-title {
  margin: 0;
  font-size: var(--fs-md);
}

.sub__hint {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  line-height: 1.8;
}

.sub__notice {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  line-height: 1.8;
}

.sub__last-order {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  margin-top: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  background: var(--c-bg-sunken);
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.sub__error {
  margin: 0;
  padding: var(--sp-3);
  border-radius: var(--r-sm);
  background: color-mix(in srgb, var(--c-danger) 12%, transparent);
  color: var(--c-danger);
  font-size: var(--fs-sm);
}

.sub__table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--fs-sm);
}

.sub__table th,
.sub__table td {
  padding: var(--sp-2) var(--sp-3);
  border-bottom: 1px solid var(--c-border);
  text-align: left;
}

.sub__table th {
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.sub__note {
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
}

.sub__products {
  margin: 0;
  padding: 0;
  list-style: none;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(13rem, 1fr));
  gap: var(--sp-3);
}

.sub__product {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  padding: var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
}

.sub__product.is-highlight {
  border-color: var(--c-border-strong);
}

.sub__product-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.sub__product-name {
  font-weight: 640;
}

.sub__product-credits {
  font-size: var(--fs-lg);
  font-weight: 680;
}

.sub__product-pages,
.sub__product-unit,
.sub__product-channels {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.sub__product-price {
  font-size: var(--fs-md);
  font-weight: 640;
}

.sub__buy {
  margin-top: var(--sp-2);
}

.sub__txs {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.sub__tx {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border-bottom: 1px solid var(--c-border);
  font-size: var(--fs-xs);
}

.sub__tx-delta {
  min-width: 4rem;
  font-weight: 640;
}

.sub__tx-delta.is-plus {
  color: var(--c-success, var(--c-text));
}

.sub__tx-delta.is-minus {
  color: var(--c-text-muted);
}

.sub__tx-reason {
  flex: 1;
}

.sub__tx-balance,
.sub__tx-time {
  color: var(--c-text-faint);
}
</style>
