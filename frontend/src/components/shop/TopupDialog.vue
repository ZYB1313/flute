<script setup lang="ts">
/**
 * 加量包购买弹窗（v1.4）。
 *
 * 与激活码购买（PurchaseFlow）的根本区别
 * ------------------------------------
 * 激活码发生在**还没有账号**时，所以要邮箱验证码证明邮箱归属、付完铸码绑定。
 * 加量包绑定**已登录账号**，由会话鉴权，付完直接给这个账号加 Credits，不铸码、
 * 不填注册框。因此这里没有验证码步骤，也没有「码回填」。
 *
 * 付法（站内收款码与爱发电双渠道均可用，入口由后台开关控制）
 * ------------------------------------------------------
 * 收款码：下单拿站点静态收款二维码，用户站内扫码支付，站长核实到账确认后，
 * 轮询自动显示购买结果并加 Credits。轮询只读状态，绝不自结算。
 * 爱发电：下单拿匹配邮箱/金额，跳转创作者页赞助，轮询匹配入账（历史订单同样保留）。
 *
 * 成本护栏
 * --------
 * 后端在定价低于成本时会拒绝新购（sales_paused）。弹窗如实告知，不画付款按钮。
 */
import { NButton, NModal, NSpin, NTag } from "naive-ui";
import { computed, onBeforeUnmount, ref, watch } from "vue";

import { toApiError } from "@/api/client";
import {
  createTopupOrder,
  getTopupStatus,
  type Product,
  type TopupOrderOut,
} from "@/api/shop";
import CancelOrderDialog from "@/components/shop/CancelOrderDialog.vue";

const props = defineProps<{
  open: boolean;
  product: Product | null;
  channels: { afdian: boolean; manual: boolean };
  salesPaused: boolean;
}>();
const emit = defineEmits<{
  "update:open": [value: boolean];
  /** 到账成功，通知订阅页刷新余额。 */
  settled: [];
  /** 取消或状态变化，通知订阅页刷新订单列表。 */
  changed: [];
}>();

// 收款码为默认渠道；爱发电保留为备选——下单拿匹配邮箱/金额，跳转赞助后轮询到账。
type Step = "choose" | "pay" | "afdian" | "done" | "cancelled" | "error";
const step = ref<Step>("choose");
const channel = ref<"manual" | "afdian">("manual");
const creating = ref(false);
const errText = ref("");
const order = ref<TopupOrderOut | null>(null);
const paid = ref(false);
const pollStopped = ref(false);
const cancelOpen = ref(false);

let pollTimer: ReturnType<typeof setInterval> | null = null;

const availableChannels = computed(() => {
  const list: { key: "manual" | "afdian"; label: string }[] = [];
  if (props.channels.manual) list.push({ key: "manual", label: "扫码支付" });
  if (props.channels.afdian) list.push({ key: "afdian", label: "爱发电" });
  return list;
});

function close(): void {
  emit("update:open", false);
}

function stopPolling(): void {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = null;
}

watch(
  () => props.open,
  (open) => {
    if (!open) {
      stopPolling();
      return;
    }
    step.value = "choose";
    errText.value = "";
    order.value = null;
    paid.value = false;
    pollStopped.value = false;
    cancelOpen.value = false;
    channel.value = props.channels.manual ? "manual" : "afdian";
  },
);

onBeforeUnmount(stopPolling);

async function startOrder(): Promise<void> {
  if (!props.product || creating.value) return;
  creating.value = true;
  errText.value = "";
  try {
    const out = await createTopupOrder(props.product.id, channel.value);
    order.value = out;
    if (channel.value === "afdian") {
      step.value = "afdian";
      startPolling(out.out_trade_no, 1800);
    } else {
      step.value = "pay";
      // 收款码无网关回调，到账以站长确认为准，给三十分钟等待窗口。
      startPolling(out.out_trade_no, 1800);
    }
  } catch (err) {
    errText.value = toApiError(err).message;
    step.value = "error";
  } finally {
    creating.value = false;
  }
}

function startPolling(outTradeNo: string, capSeconds = 600): void {
  stopPolling();
  pollStopped.value = false;
  let elapsed = 0;
  pollTimer = setInterval(async () => {
    elapsed += 3;
    // 收款码与爱发电都以站长/平台确认为准，给三十分钟等待窗口；
    // 超时只停轮询，订单不会被取消，重新打开弹窗或刷新页面可继续查看。
    if (elapsed > capSeconds) {
      stopPolling();
      pollStopped.value = true;
      return;
    }
    try {
      const status = await getTopupStatus(outTradeNo);
      if (status.status === "paid") {
        stopPolling();
        paid.value = true;
        step.value = "done";
        emit("settled");
      } else if (status.status === "cancelled") {
        stopPolling();
        step.value = "cancelled";
        emit("changed");
      }
    } catch {
      // 轮询失败不致命：站长确认仍会落库，下一次轮询重试。
    }
  }, 3000);
}

/** 跳转爱发电作者页；订单已建好，轮询在后台继续等匹配入账。 */
function openAfdian(): void {
  const url = order.value?.afdian_home_url;
  if (url) window.open(url, "_blank", "noopener");
}

function onOrderCancelled(): void {
  stopPolling();
  step.value = "cancelled";
  emit("changed");
}

</script>

<template>
  <n-modal
    :show="props.open"
    preset="card"
    :title="props.product ? `购买 ${props.product.label}` : '购买加量包'"
    :style="{ width: 'min(92vw, 480px)' }"
    :bordered="false"
    size="huge"
    @update:show="(v: boolean) => emit('update:open', v)"
  >
    <template v-if="props.product">
      <!-- 成本护栏：定价低于成本时拒绝新购 -->
      <div v-if="props.salesPaused" class="tp__paused" role="alert">
        成本护栏已暂停新购：当前定价低于成本。请联系站长调整后再试，已购 Credits 不受影响。
      </div>

      <!-- 第一步：选渠道 -->
      <section v-else-if="step === 'choose'" class="tp__step">
        <div class="tp__summary">
          <span class="tp__credits">{{ props.product.credits }} Credits</span>
          <span class="tp__pages">约 {{ props.product.pages }} 页</span>
          <span class="tp__price">¥{{ props.product.price }}</span>
        </div>
        <p class="tp__hint">
          加量包绑定当前账号、永不过期、不可转赠。未使用部分可退，已使用部分不退。
        </p>
        <div v-if="availableChannels.length" class="tp__channels">
          <button
            v-for="c in availableChannels"
            :key="c.key"
            type="button"
            :class="['tp__channel', channel === c.key ? 'is-active' : '']"
            @click="channel = c.key"
          >
            {{ c.label }}
          </button>
        </div>
        <p v-else class="tp__hint">支付渠道尚未开放，请联系站长。</p>
        <p v-if="errText" class="tp__error" role="alert">{{ errText }}</p>
        <div class="tp__actions">
          <n-button size="small" secondary @click="close">取消</n-button>
          <n-button
            size="small"
            type="primary"
            :loading="creating"
            :disabled="!availableChannels.length"
            @click="startOrder"
          >
            去支付
          </n-button>
        </div>
      </section>

      <!-- 收款码：站内静态二维码 + 轮询等待站长确认 -->
      <section v-else-if="step === 'pay'" class="tp__step">
        <p class="tp__hint">
          请用手机扫码支付 ¥{{ order?.amount }}<template v-if="order?.payee_name">
            （收款方：{{ order.payee_name }}）</template>。
        </p>
        <div class="tp__qr">
          <img v-if="order?.qr_url" :src="order.qr_url" alt="收款二维码" />
          <NSpin v-else />
        </div>
        <p v-if="order?.notice" class="tp__hint">{{ order.notice }}</p>
        <p class="tp__hint">
          订单号：{{ order?.out_trade_no }}。付款后站长核实到账即自动入账，本页会自动显示购买结果。
        </p>
        <p v-if="pollStopped" class="tp__hint" role="status">
          暂未确认到账。订单不会取消，支付完成后重新打开本弹窗或刷新订阅页即可看到结果；仍有问题联系站长。
        </p>
        <p v-else class="tp__hint" role="status">正在等待付款确认…（每 3 秒自动检查）</p>
        <div class="tp__actions">
          <n-button size="small" secondary @click="cancelOpen = true">取消订单</n-button>
          <n-button size="small" secondary @click="close">稍后查看</n-button>
        </div>
      </section>

      <!-- 爱发电：跳转赞助 + 邮箱/金额匹配 + 轮询到账 -->
      <section v-else-if="step === 'afdian'" class="tp__step">
        <p class="tp__hint">
          订单已创建。请前往爱发电，用<strong>下面这个邮箱</strong>赞助<strong>精确金额</strong>，
          付完回到本页会自动显示到账结果。
        </p>
        <div class="tp__match">
          <span class="tp__match-row">赞助邮箱：{{ order?.match_email }}</span>
          <span class="tp__match-row">赞助金额：¥{{ order?.match_amount }}</span>
        </div>
        <p class="tp__hint">
          邮箱或金额不一致将无法自动入账；同一邮箱同一金额请只保留一笔待付订单。
        </p>
        <div class="tp__actions">
          <n-button size="small" type="primary" @click="openAfdian">去爱发电支付</n-button>
          <n-button size="small" secondary @click="close">稍后查看</n-button>
        </div>
        <p v-if="pollStopped" class="tp__hint" role="status">
          暂未收到付款。支付完成后重新打开本弹窗或刷新订阅页即可看到结果；仍有问题联系站长。
        </p>
        <p v-else class="tp__hint" role="status">正在等待付款到账…（每 3 秒自动检查）</p>
      </section>

      <!-- 订单已取消 -->
      <section v-else-if="step === 'cancelled'" class="tp__step" data-test="topup-cancelled">
        <div class="tp__done">
          <NTag size="large">订单已取消</NTag>
          <p class="tp__done-text">
            本订单已关闭，不会继续等待付款或入账；需要购买时请重新下单。
          </p>
          <p class="tp__hint">
            如果此前已经扫码或转账，请先联系站长核实，不要重复付款。
          </p>
        </div>
        <div class="tp__actions">
          <n-button size="small" secondary @click="close">关闭</n-button>
          <n-button size="small" type="primary" @click="step = 'choose'">重新选择</n-button>
        </div>
      </section>

      <!-- 到账成功 -->
      <section v-else-if="step === 'done'" class="tp__step">
        <div class="tp__done">
          <NTag type="success" size="large">已到账</NTag>
          <p class="tp__done-text">
            {{ props.product.credits }} Credits 已加入你的账户，可立即用于 PDF / PPT 建库。
          </p>
          <p class="tp__hint">
            订单 {{ order?.out_trade_no }}<template v-if="order?.channel === 'afdian'"> · 爱发电</template><template v-else-if="order?.channel === 'manual'"> · 扫码支付</template>
          </p>
        </div>
        <div class="tp__actions">
          <n-button size="small" type="primary" @click="close">完成</n-button>
        </div>
      </section>

      <!-- 错误 -->
      <section v-else class="tp__step">
        <p class="tp__error" role="alert">{{ errText || "下单失败，请稍后重试。" }}</p>
        <div class="tp__actions">
          <n-button size="small" secondary @click="close">关闭</n-button>
          <n-button size="small" type="primary" @click="step = 'choose'">重试</n-button>
        </div>
      </section>
    </template>
  </n-modal>
  <CancelOrderDialog
    v-model:open="cancelOpen"
    :out-trade-no="order?.out_trade_no ?? null"
    @cancelled="onOrderCancelled"
  />
</template>

<style scoped>
.tp__step {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.tp__summary {
  display: flex;
  align-items: baseline;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.tp__credits {
  font-size: var(--fs-xl);
  font-weight: 680;
}

.tp__pages {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.tp__price {
  font-size: var(--fs-lg);
  font-weight: 640;
  margin-left: auto;
}

.tp__hint {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  line-height: 1.8;
}

.tp__channels {
  display: flex;
  gap: var(--sp-2);
}

.tp__channel {
  flex: 1;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  cursor: pointer;
  font-size: var(--fs-sm);
  box-shadow: var(--nm-raised);
}

.tp__channel.is-active {
  border-color: var(--c-border-strong);
  font-weight: 640;
}

.tp__qr {
  display: flex;
  justify-content: center;
  padding: var(--sp-3);
}

.tp__qr img {
  width: 200px;
  height: 200px;
  object-fit: contain;
}

.tp__match {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--r-sm);
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}

.tp__match-row {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
}

.tp__match-label {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  min-width: 4rem;
}

.tp__match-value {
  font-size: var(--fs-sm);
  font-weight: 640;
  word-break: break-all;
}

.tp__actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.tp__error {
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--r-sm);
  background: color-mix(in srgb, var(--c-danger) 12%, transparent);
  color: var(--c-danger);
  font-size: var(--fs-sm);
}

.tp__paused {
  padding: var(--sp-3);
  border-radius: var(--r-sm);
  background: color-mix(in srgb, var(--c-warning, var(--c-danger)) 12%, transparent);
  color: var(--c-text);
  font-size: var(--fs-sm);
  line-height: 1.8;
}

.tp__done {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-4) 0;
}

.tp__done-text {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  text-align: center;
}
</style>
