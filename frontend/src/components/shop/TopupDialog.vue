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
 * 两渠道两种付法
 * --------------
 * 虎皮椒：下单拿二维码，轮询订单状态，付完自动到账。
 * 爱发电：平台不回传我们的订单号，所以靠「邮箱 + 精确金额」把赞助匹配回订单。
 *   弹窗给出作者主页链接，并明确要求用户在自定义信息填**这个邮箱**、赞助**这个
 *   金额**；webhook 核实平台订单后按这两项匹配入账。匹配不上会挂起，由站长后台
 *   人工绑定，不会丢单。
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

const props = defineProps<{
  open: boolean;
  product: Product | null;
  channels: { hupijiao: boolean; afdian: boolean; manual: boolean };
  salesPaused: boolean;
}>();
const emit = defineEmits<{
  "update:open": [value: boolean];
  /** 到账成功，通知订阅页刷新余额。 */
  settled: [];
}>();

type Step = "choose" | "pay" | "afdian" | "done" | "error";
const step = ref<Step>("choose");
const channel = ref<"hupijiao" | "afdian">("hupijiao");
const creating = ref(false);
const errText = ref("");
const order = ref<TopupOrderOut | null>(null);
const paid = ref(false);

let pollTimer: ReturnType<typeof setInterval> | null = null;

const availableChannels = computed(() => {
  const list: { key: "hupijiao" | "afdian"; label: string }[] = [];
  if (props.channels.hupijiao) list.push({ key: "hupijiao", label: "在线支付" });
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
    channel.value = props.channels.hupijiao ? "hupijiao" : "afdian";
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
    if (channel.value === "hupijiao") {
      step.value = "pay";
      startPolling(out.out_trade_no);
    } else {
      step.value = "afdian";
    }
  } catch (err) {
    errText.value = toApiError(err).message;
    step.value = "error";
  } finally {
    creating.value = false;
  }
}

function startPolling(outTradeNo: string): void {
  stopPolling();
  let elapsed = 0;
  pollTimer = setInterval(async () => {
    elapsed += 3;
    // 二维码约五分钟有效；十分钟后停止轮询，与虎皮椒指引一致。
    if (elapsed > 600) {
      stopPolling();
      return;
    }
    try {
      const status = await getTopupStatus(outTradeNo);
      if (status.status === "paid") {
        stopPolling();
        paid.value = true;
        step.value = "done";
        emit("settled");
      }
    } catch {
      // 轮询失败不致命：回调可能仍会到达，下一次轮询重试。
    }
  }, 3000);
}

function openAfdian(): void {
  const url = order.value?.afdian_home_url;
  if (url) window.open(url, "_blank", "noopener");
}

async function checkAfdian(): Promise<void> {
  if (!order.value) return;
  errText.value = "";
  try {
    const status = await getTopupStatus(order.value.out_trade_no);
    if (status.status === "paid") {
      paid.value = true;
      step.value = "done";
      emit("settled");
    } else {
      errText.value = "尚未收到这笔赞助的到账通知。请确认已在爱发电填写下方邮箱与金额；若已付款，可稍后再查或联系站长。";
    }
  } catch (err) {
    errText.value = toApiError(err).message;
  }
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

      <!-- 虎皮椒：二维码 + 轮询 -->
      <section v-else-if="step === 'pay'" class="tp__step">
        <p class="tp__hint">请用扫码支付 ¥{{ order?.amount }}，付完自动到账。</p>
        <div class="tp__qr">
          <img v-if="order?.qrcode_url" :src="order.qrcode_url" alt="支付二维码" />
          <NSpin v-else />
        </div>
        <p class="tp__hint">二维码约五分钟有效。支付成功后本页会自动更新。</p>
        <div class="tp__actions">
          <n-button size="small" secondary @click="close">关闭</n-button>
          <n-button
            v-if="order?.mobile_url"
            size="small"
            tag="a"
            :href="order.mobile_url"
            target="_blank"
          >
            手机支付
          </n-button>
        </div>
      </section>

      <!-- 爱发电：作者主页 + 必须填写的邮箱/金额 -->
      <section v-else-if="step === 'afdian'" class="tp__step">
        <p class="tp__hint">
          请在爱发电作者主页赞助 <strong>¥{{ order?.match_amount }}</strong>，并在自定义信息中
          <strong>准确填写下方邮箱</strong>。赞助成功后系统按「邮箱 + 金额」自动匹配到账。
        </p>
        <div class="tp__match">
          <div class="tp__match-row">
            <span class="tp__match-label">填写邮箱</span>
            <code class="tp__match-value">{{ order?.match_email }}</code>
          </div>
          <div class="tp__match-row">
            <span class="tp__match-label">赞助金额</span>
            <code class="tp__match-value">¥{{ order?.match_amount }}</code>
          </div>
        </div>
        <p class="tp__hint">
          邮箱与金额必须与上方完全一致，否则无法自动匹配，需站长人工处理。
        </p>
        <p v-if="errText" class="tp__error" role="alert">{{ errText }}</p>
        <div class="tp__actions">
          <n-button size="small" secondary @click="close">关闭</n-button>
          <n-button size="small" secondary @click="checkAfdian">我已付款，查询</n-button>
          <n-button size="small" type="primary" @click="openAfdian">前往爱发电</n-button>
        </div>
      </section>

      <!-- 到账成功 -->
      <section v-else-if="step === 'done'" class="tp__step">
        <div class="tp__done">
          <NTag type="success" size="large">已到账</NTag>
          <p class="tp__done-text">
            {{ props.product.credits }} Credits 已加入你的账户，可立即用于 PDF 建库。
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
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  cursor: pointer;
  font-size: var(--fs-sm);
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
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  background: var(--c-bg-sunken);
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
