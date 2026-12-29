<script setup lang="ts">
import { NButton, NModal, NSpin } from "naive-ui";
import { computed, ref, watch } from "vue";

import { toApiError } from "@/api/client";
import {
  cancelTopupOrder,
  previewCancelTopup,
  type CancelOrderOut,
  type CancelPreview,
} from "@/api/shop";

const props = defineProps<{ open: boolean; outTradeNo: string | null }>();
const emit = defineEmits<{
  "update:open": [value: boolean];
  cancelled: [result: CancelOrderOut];
}>();

const preview = ref<CancelPreview | null>(null);
const loading = ref(false);
const submitting = ref(false);
const error = ref<string | null>(null);

const quota = computed(() => preview.value?.cancel_quota ?? null);
const canConfirm = computed(
  () => !!preview.value?.can_cancel && !loading.value && !submitting.value,
);
const resetText = computed(() => {
  const value = quota.value?.reset_at;
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      timeZone: quota.value?.timezone || "Asia/Shanghai",
      month: "long",
      day: "numeric",
      weekday: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(date);
  } catch {
    return value;
  }
});

async function loadPreview(): Promise<void> {
  const orderNo = props.outTradeNo;
  preview.value = null;
  error.value = null;
  if (!props.open || !orderNo) return;
  loading.value = true;
  try {
    preview.value = await previewCancelTopup(orderNo);
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

function close(): void {
  if (submitting.value) return;
  emit("update:open", false);
}

async function confirm(): Promise<void> {
  if (!canConfirm.value || !props.outTradeNo) return;
  submitting.value = true;
  error.value = null;
  try {
    const result = await cancelTopupOrder(props.outTradeNo);
    submitting.value = false;
    emit("cancelled", result);
    emit("update:open", false);
  } catch (err) {
    error.value = toApiError(err).message;
    submitting.value = false;
    await loadPreview();
  }
}

watch(
  () => [props.open, props.outTradeNo] as const,
  () => void loadPreview(),
  { immediate: true },
);
</script>

<template>
  <NModal
    :show="open"
    preset="card"
    title="取消待支付订单？"
    :style="{ width: 'min(92vw, 500px)' }"
    :bordered="false"
    :closable="!submitting"
    :mask-closable="!submitting"
    @update:show="(value: boolean) => !value && close()"
  >
    <div class="cancel-order" data-test="cancel-order-dialog">
      <div v-if="loading && !preview" class="cancel-order__loading" role="status">
        <NSpin size="small" />
        <span>正在核对该订单与本周取消次数…</span>
      </div>

      <template v-else-if="preview">
        <div class="cancel-order__summary">
          <span class="cancel-order__summary-label">将取消</span>
          <strong>{{ preview.title || "Credits 加量包" }}</strong>
          <span>¥{{ preview.amount }} · {{ preview.credits }} Credits</span>
          <code>{{ preview.out_trade_no }}</code>
        </div>

        <div v-if="quota" class="cancel-order__quota" data-test="cancel-order-quota">
          <template v-if="preview.can_cancel">
            <strong>本周还能取消 {{ quota.remaining }} 次</strong>
            <span>每周最多 {{ quota.limit }} 次，本周已成功取消 {{ quota.used }} 次；这次确认后还剩 {{ Math.max(0, quota.remaining - 1) }} 次。</span>
          </template>
          <template v-else>
            <strong>{{ preview.blocked_reason || "当前订单不能取消" }}</strong>
            <span v-if="quota.remaining === 0">
              本周已成功取消 {{ quota.used }} / {{ quota.limit }} 次，额度会在 {{ resetText }} 恢复。
            </span>
            <span v-else>本次不会扣除每周取消机会。</span>
          </template>
        </div>

        <ul class="cancel-order__rules">
          <li><strong>只统计成功取消。</strong>取消失败、重复点击或订单已支付都不会占用次数。</li>
          <li><strong>每周一 00:00 恢复额度</strong>（北京时间），取消成功后本次机会不返还。下次恢复时间：{{ resetText }}。</li>
          <li><strong>取消后订单不可恢复</strong>，需要重新下单；页面上的二维码和继续支付入口会立即隐藏。</li>
          <li class="cancel-order__warning">
            <strong>已经扫码或转账的订单请不要取消。</strong>取消不会自动退款或入账，请先联系站长核实。取消后也请勿继续付款。
          </li>
          <li v-if="preview.channel === 'afdian'" class="cancel-order__warning">
            爱发电订单由平台支付流程处理，暂不支持自助取消。
          </li>
        </ul>
        <p v-if="error" class="cancel-order__error" role="alert">{{ error }}</p>
        <p v-else-if="preview.requires_manual_review && preview.can_cancel" class="cancel-order__hint">
          这是扫码收款订单；取消只会关闭本站订单，不会撤销已发生的转账。
        </p>
        <div class="cancel-order__actions">
          <NButton secondary :disabled="submitting" data-test="cancel-order-keep" @click="close">
            先不取消
          </NButton>
          <NButton
            type="error"
            :loading="submitting"
            :disabled="!canConfirm"
            data-test="cancel-order-confirm"
            @click="confirm"
          >
            确认取消订单
          </NButton>
        </div>
      </template>

      <template v-else>
        <p class="cancel-order__error" role="alert">{{ error || "订单不存在或暂时无法核对" }}</p>
        <div class="cancel-order__actions">
          <NButton secondary @click="close">关闭</NButton>
          <NButton secondary @click="loadPreview">重试</NButton>
        </div>
      </template>
    </div>
  </NModal>
</template>

<style scoped>
.cancel-order {
  display: flex;
  flex-direction: column;
  gap: 13px;
}

.cancel-order__loading {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 9px;
  min-height: 150px;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.cancel-order__summary {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 5px 9px;
  padding: 12px 13px;
  border: 1px solid transparent;
  border-radius: 12px;
  background: var(--c-bg-sunken);
  font-size: var(--fs-sm);
  box-shadow: var(--nm-inset-sm);
}

.cancel-order__summary-label {
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
}

.cancel-order__summary strong {
  color: var(--c-text);
}

.cancel-order__summary span:not(.cancel-order__summary-label) {
  color: var(--c-text-muted);
}

.cancel-order__summary code {
  width: 100%;
  margin-top: 2px;
  color: var(--c-text-faint);
  font-size: 11.5px;
  overflow-wrap: anywhere;
}

.cancel-order__quota {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 12px 13px;
  border: 1px solid color-mix(in srgb, var(--c-accent) 30%, var(--c-border));
  border-radius: 12px;
  background: var(--c-accent-soft);
  color: var(--c-text);
  font-size: var(--fs-sm);
  line-height: 1.65;
}

.cancel-order__quota strong {
  color: var(--c-accent);
  font-size: var(--fs-base);
}

.cancel-order__quota span {
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
}

.cancel-order__rules {
  display: flex;
  flex-direction: column;
  gap: 7px;
  margin: 0;
  padding-left: 18px;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.75;
}

.cancel-order__rules strong {
  color: var(--c-text);
}

.cancel-order__warning {
  color: var(--c-danger);
}

.cancel-order__warning strong {
  color: var(--c-danger);
}

.cancel-order__hint {
  margin: 0;
  color: var(--c-text-faint);
  font-size: 11.5px;
  line-height: 1.6;
}

.cancel-order__error {
  margin: 0;
  color: var(--c-danger);
  font-size: var(--fs-sm);
  line-height: 1.6;
}

.cancel-order__actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 2px;
}

@media (pointer: coarse) {
  .cancel-order__actions :deep(button) {
    min-height: 44px;
  }
}
</style>
