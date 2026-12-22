<script setup lang="ts">
/** 打开站点后自动提示领取站长发的 Credits 福利；每轮每人只弹到领取为止。 */
import { NButton } from "naive-ui";
import { computed, ref, watch } from "vue";

import { toApiError } from "@/api/client";
import {
  claimWelfare,
  fetchWelfareStatus,
  type WelfareClaimResult,
  type WelfareStatus,
} from "@/api/welfare";
import { useAuthStore } from "@/stores/auth";

const auth = useAuthStore();
const offer = ref<WelfareStatus | null>(null);
const result = ref<WelfareClaimResult | null>(null);
const claiming = ref(false);
const errorMsg = ref<string | null>(null);

const expiresText = computed<string>(() => {
  const ms = offer.value?.expires_at;
  if (!ms) return "";
  return new Date(ms).toLocaleString("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
});

function reset(): void {
  offer.value = null;
  result.value = null;
  errorMsg.value = null;
}

async function refresh(): Promise<void> {
  reset();
  if (auth.booting || !auth.isSignedIn || auth.welcomePending) return;
  try {
    const status = await fetchWelfareStatus();
    if (status.active && !status.claimed && status.campaign_id) {
      offer.value = status;
    }
  } catch {
    // 福利是附加提醒：接口失败不打扰用户，下次打开再查。
  }
}

async function claim(): Promise<void> {
  if (!offer.value?.campaign_id || claiming.value) return;
  claiming.value = true;
  errorMsg.value = null;
  try {
    result.value = await claimWelfare(offer.value.campaign_id);
    window.dispatchEvent(new CustomEvent("flute:credits-changed"));
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  } finally {
    claiming.value = false;
  }
}

function dismiss(): void {
  reset();
}

watch(
  () => [auth.booting, auth.isSignedIn, auth.welcomePending, auth.user?.id] as const,
  () => {
    void refresh();
  },
  { immediate: true },
);
</script>

<template>
  <Transition name="wf-fade">
    <div
      v-if="offer || result"
      class="wf"
      data-test="welfare-dialog"
      @click.self="dismiss"
    >
      <section
        class="wf__card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="wf-title"
      >
        <button class="wf__close" type="button" aria-label="关闭福利弹窗" @click="dismiss">
          ×
        </button>

        <template v-if="result">
          <div class="wf__gift" aria-hidden="true">✓</div>
          <p class="wf__eyebrow">领取成功</p>
          <h2 id="wf-title" class="wf__title">福利已到账</h2>
          <div class="wf__amount">+{{ result.credits.toLocaleString() }}<span>Credits</span></div>
          <p class="wf__message">已存入你的账户，当前余额 {{ result.balance.toLocaleString() }} Credits。</p>
          <NButton type="primary" size="large" block data-test="welfare-dismiss" @click="dismiss">
            收下福利
          </NButton>
        </template>

        <template v-else-if="offer">
          <div class="wf__gift" aria-hidden="true">🎁</div>
          <p class="wf__eyebrow">FLUTE 福利</p>
          <h2 id="wf-title" class="wf__title">{{ offer.title }}</h2>
          <p class="wf__message">{{ offer.message }}</p>
          <div class="wf__amount">
            +{{ (offer.credits ?? 0).toLocaleString() }}<span>Credits</span>
          </div>
          <p v-if="expiresText" class="wf__hint">领取截止：{{ expiresText }}</p>
          <p v-if="errorMsg" class="wf__error" role="alert">{{ errorMsg }}</p>
          <NButton
            type="primary"
            size="large"
            block
            :loading="claiming"
            data-test="welfare-claim"
            @click="claim"
          >
            {{ offer.button_text || "领取福利" }}
          </NButton>
          <button type="button" class="wf__later" @click="dismiss">暂不领取</button>
        </template>
      </section>
    </div>
  </Transition>
</template>

<style scoped>
.wf {
  position: fixed;
  inset: 0;
  z-index: 9500;
  display: grid;
  place-items: center;
  padding: 20px;
  background: rgba(5, 8, 16, 0.58);
  backdrop-filter: blur(5px);
}

.wf__card {
  position: relative;
  width: min(420px, 100%);
  padding: 30px 28px 24px;
  border: 1px solid var(--c-border, rgba(127, 145, 180, 0.28));
  border-radius: 24px;
  background:
    radial-gradient(120% 90% at 50% 0%, rgba(255, 188, 92, 0.18), transparent 58%),
    var(--c-bg-elev, #161d2c);
  box-shadow: 0 24px 70px rgba(0, 0, 0, 0.35);
  text-align: center;
}

.wf__close {
  position: absolute;
  top: 12px;
  right: 14px;
  border: 0;
  background: transparent;
  color: var(--c-text-muted, #8d98ad);
  font-size: 24px;
  line-height: 1;
  cursor: pointer;
}

.wf__gift {
  width: 58px;
  height: 58px;
  margin: 0 auto 12px;
  display: grid;
  place-items: center;
  border-radius: 18px;
  background: rgba(255, 178, 66, 0.16);
  font-size: 30px;
  font-weight: 800;
  color: #d9901f;
}

.wf__eyebrow {
  margin: 0 0 6px;
  color: var(--c-accent, #3c7cff);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.14em;
}

.wf__title {
  margin: 0 0 10px;
  color: var(--c-text, #eef2fb);
  font-size: 24px;
  font-weight: 800;
}

.wf__message {
  margin: 0 auto 18px;
  color: var(--c-text-muted, #a5b0c4);
  line-height: 1.7;
  white-space: pre-line;
}

.wf__amount {
  margin-bottom: 18px;
  color: #e9a12d;
  font-size: 42px;
  font-weight: 850;
  letter-spacing: -0.03em;
}

.wf__amount span {
  margin-left: 6px;
  font-size: 16px;
  font-weight: 700;
}

.wf__hint {
  margin: -8px 0 14px;
  color: var(--c-text-faint, #7f8ba1);
  font-size: 12px;
}

.wf__error {
  margin: 0 0 12px;
  color: var(--c-danger, #e05b5b);
  font-size: 13px;
}

.wf__later {
  margin-top: 12px;
  border: 0;
  background: transparent;
  color: var(--c-text-muted, #8d98ad);
  font-size: 13px;
  cursor: pointer;
}

.wf-fade-enter-active,
.wf-fade-leave-active {
  transition: opacity 180ms ease;
}

.wf-fade-enter-from,
.wf-fade-leave-to {
  opacity: 0;
}

@media (prefers-reduced-motion: reduce) {
  .wf-fade-enter-active,
  .wf-fade-leave-active {
    transition: none;
  }
}
</style>
