<script setup lang="ts">
/**
 * Hupijiao purchase flow (buyer-facing).
 *
 * A separate route rather than a panel inside LoginView, for the same reason
 * ExpiredView is separate: this is a self-contained flow with its own state
 * machine (email → verification code → order → QR → paid) and its own polling
 * timer. Folding it into the 760-line login card would tangle two unrelated
 * forms and make the timer cleanup easy to get wrong.
 *
 * THREE STEPS, ONE SCREEN:
 *   1. email  — the buyer enters the address the licence will be bound to, and
 *               requests a verification code (purpose="purchase").
 *   2. pay    — the code unlocks order creation; the gateway's QR / H5 URLs come
 *               back and we poll for payment.
 *   3. done   — payment confirmed; the licence is already bound, so the buyer
 *               just signs in. No activation code is shown, because in the pool
 *               model a code's plaintext is unrecoverable and the buyer never
 *               needed one.
 *
 * WHY A VERIFICATION CODE BEFORE THE QR
 * -------------------------------------
 * Creating an order locks a real activation code out of a finite pool *before*
 * any money moves. Without proving control of the mailbox, anyone could drain
 * the pool by ordering against addresses they do not own — a denial of service
 * the per-IP rate limit cannot stop, since IPs are cheap to rotate and mailboxes
 * are not.
 *
 * QR RENDERING
 * ------------
 * No QR library is bundled, and calling a third-party QR image service would
 * send the payment URL off-site — unacceptable for a payment link. Instead we
 * embed the gateway's own `url_qrcode` page (which renders the scannable code)
 * in an iframe, with an "open in a new window" fallback in case the gateway
 * disallows framing. The `url` field is offered as the mobile / H5 path.
 */
import { NButton, NInput, NSpin, useMessage } from "naive-ui";
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import { createOrder, getOrderStatus } from "@/api/paymentApi";
import type { CreateOrderOut } from "@/api/adminTypes";
import { toApiError } from "@/api/client";
import PurchaseFlow from "@/components/auth/PurchaseFlow.vue";
import { useAuthStore } from "@/stores/auth";
import { useSiteStore } from "@/stores/site";
import { useUiStore } from "@/stores/ui";

const auth = useAuthStore();
const site = useSiteStore();
const ui = useUiStore();
const router = useRouter();
const message = useMessage();

type Step = "email" | "pay" | "done";

const step = ref<Step>("email");
const email = ref("");
const code = ref("");
const sending = ref(false);
const creating = ref(false);
const error = ref<string | null>(null);

/** The live order, populated once creation succeeds. */
const order = ref<CreateOrderOut | null>(null);

const emailValid = computed(() => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value.trim()));
const codeValid = computed(() => code.value.trim().length >= 4);

/**
 * Afdian mode (compliance): Hupijiao is disabled, so the purchase page shows the
 * creator's Afdian homepage instead of the email-verification-code + QR flow.
 * The buyer pays on Afdian (entering their registration email in the custom
 * info field); the code then appears in the persistent floating widget.
 */
const afdianMode = computed(
  () => !!site.config?.afdian_enabled && !site.config?.hupijiao_enabled,
);
const afdianUrl = computed(() => site.config?.afdian_home_url || "");
/** 赞助须知弹窗（复用 PurchaseFlow 的须知页，爱发电模式下下一步跳主页）。 */
const noticeOpen = ref(false);

// ---------------------------------------------------------------------------
// timers: one for the resend countdown, one for payment polling
// ---------------------------------------------------------------------------

let resendTimer: ReturnType<typeof setInterval> | null = null;
let pollTimer: ReturnType<typeof setInterval> | null = null;

/** Poll every 6s — inside the gateway's recommended 5-10s band. */
const POLL_INTERVAL_MS = 6000;
/** Stop polling after 10 minutes, per the gateway's guidance. */
const POLL_MAX_MS = 10 * 60 * 1000;
/** The QR is valid for about five minutes; nudge the buyer to refresh after. */
const QR_VALID_SECONDS = 300;

let pollStartedAt = 0;
/** Seconds left on the current QR, for the "please refresh" hint. */
const qrSecondsLeft = ref(QR_VALID_SECONDS);
let qrTimer: ReturnType<typeof setInterval> | null = null;

function stopPolling(): void {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
  if (qrTimer) {
    clearInterval(qrTimer);
    qrTimer = null;
  }
}

onMounted(() => {
  // Drive the shared A1 resend countdown once per second.
  resendTimer = setInterval(() => auth.tickResend(), 1000);
  // Load the public config so the page can confirm the channel is enabled.
  void site.load();
});

onBeforeUnmount(() => {
  if (resendTimer) clearInterval(resendTimer);
  stopPolling();
});

// ---------------------------------------------------------------------------
// step 1 → 2: send code, then create the order
// ---------------------------------------------------------------------------

async function requestCode(): Promise<void> {
  if (!emailValid.value || sending.value) return;
  sending.value = true;
  error.value = null;
  try {
    const dev = await auth.requestCode(email.value.trim(), "purchase");
    if (dev) {
      // Dev mail mode returns the code directly; fill it to save opening an inbox.
      message.success(`开发模式：验证码 ${dev}（已自动填入）`);
      code.value = dev;
    } else {
      message.success(`验证码已发送至 ${email.value.trim()}`);
    }
  } catch {
    error.value = auth.error ?? "验证码发送失败";
    message.error(error.value);
  } finally {
    sending.value = false;
  }
}

async function createPayment(): Promise<void> {
  if (!emailValid.value || !codeValid.value || creating.value) return;
  creating.value = true;
  error.value = null;
  try {
    const out = await createOrder(email.value.trim(), code.value.trim());
    order.value = out;
    step.value = "pay";
    startPolling(out.out_trade_no);
  } catch (err) {
    error.value = toApiError(err).message;
    message.error(error.value);
  } finally {
    creating.value = false;
  }
}

/**
 * Refresh the QR by creating a fresh order.
 *
 * The gateway's QR expires after ~5 minutes. Rather than show a dead code, the
 * buyer can start over: the previous order stays pending and its code is released
 * by the daily sweep if it is never paid. We stop the old poll first so two
 * timers never race on two order numbers.
 */
async function refreshOrder(): Promise<void> {
  stopPolling();
  order.value = null;
  step.value = "email";
  code.value = "";
}

// ---------------------------------------------------------------------------
// step 2 → 3: poll until paid
// ---------------------------------------------------------------------------

function startPolling(outTradeNo: string): void {
  stopPolling();
  pollStartedAt = Date.now();
  qrSecondsLeft.value = QR_VALID_SECONDS;

  qrTimer = setInterval(() => {
    if (qrSecondsLeft.value > 0) qrSecondsLeft.value -= 1;
  }, 1000);

  pollTimer = setInterval(async () => {
    // Hard stop at the max window even if the gateway still says "waiting".
    if (Date.now() - pollStartedAt > POLL_MAX_MS) {
      stopPolling();
      return;
    }
    try {
      const status = await getOrderStatus(outTradeNo);
      if (status.status === "paid") {
        stopPolling();
        step.value = "done";
      } else if (status.status === "cancelled") {
        stopPolling();
        error.value = "订单已取消，请重新下单";
      }
    } catch {
      // A failed poll is not fatal: the next tick retries, and the backend's
      // query fallback can still settle the order. Stay silent to avoid a wall
      // of toasts on a flaky connection.
    }
  }, POLL_INTERVAL_MS);
}

const qrExpired = computed(() => qrSecondsLeft.value <= 0);

function goLogin(): void {
  void router.push({ name: "login" });
}
</script>

<template>
  <div class="purchase">
    <button
      class="purchase__theme"
      type="button"
      :title="`主题：${ui.isDark ? '深色' : '浅色'}（点击切换）`"
      @click="ui.cycleTheme()"
    >
      {{ ui.isDark ? "深色" : "浅色" }}
    </button>

    <div class="purchase__card">
      <div class="purchase__brand">
        <img class="purchase__logo" src="/flute.jpg" alt="Flute" />
        <h1 class="purchase__title">{{ site.config?.site_name || "Flute" }}</h1>
        <p class="purchase__slogan">让知识真正被看见</p>
      </div>

      <!-- AFDIAN MODE: homepage link replaces the verification-code area ---- -->
      <section v-if="afdianMode" class="purchase__step" data-test="purchase-afdian">
        <p class="purchase__hint">
          请前往爱发电，赞助作者，永久使用。在作者主页赞助作者的第一个发电（18.80），并在
          <strong>自定义信息</strong> 中准确填写你的注册邮箱；激活码会与该邮箱
          一对一绑定，并显示在页面底部的常驻浮窗中。
        </p>
        <a
          class="purchase__afdian-link"
          :href="afdianUrl"
          target="_blank"
          rel="noopener noreferrer"
          data-test="purchase-afdian-link"
        >
          前往爱发电主页赞助 →
        </a>
        <p class="purchase__hint purchase__hint--center">{{ afdianUrl }}</p>
        <p class="purchase__hint">
          赞助后回到本站，底部浮窗会高亮显示你的激活码（可自动/手动复制）。
          注册并登录成功后，浮窗将不再显示。
        </p>
        <n-button text class="purchase__back" data-test="purchase-notice-open" @click="noticeOpen = true">
          赞助须知
        </n-button>
        <n-button text class="purchase__back" @click="goLogin">← 返回登录 / 注册</n-button>
      </section>

      <!-- STEP 1: email + verification code ------------------------------ -->
      <section v-else-if="step === 'email'" class="purchase__step">
        <p class="purchase__hint">
          输入邮箱并获取验证码。支付成功后，会员权限将自动绑定到该邮箱，用邮箱验证码即可登录。
        </p>

        <div class="purchase__field">
          <n-input
            v-model:value="email"
            type="text"
            inputmode="email"
            placeholder="你的邮箱"
            size="large"
            :disabled="sending || creating"
            autocomplete="email"
          />
        </div>

        <div class="purchase__field purchase__field--row">
          <n-input
            v-model:value="code"
            type="text"
            inputmode="numeric"
            placeholder="邮箱验证码"
            size="large"
            :disabled="creating"
            @keyup.enter="createPayment"
          />
          <n-button
            size="large"
            secondary
            :disabled="!emailValid || sending || auth.resendAfter > 0"
            :loading="sending"
            @click="requestCode"
          >
            {{ auth.resendAfter > 0 ? `${auth.resendAfter}s 后重发` : "获取验证码" }}
          </n-button>
        </div>

        <p v-if="error" class="purchase__error" role="alert">{{ error }}</p>

        <n-button
          type="primary"
          size="large"
          block
          :disabled="!emailValid || !codeValid"
          :loading="creating"
          @click="createPayment"
        >
          下一步：生成支付二维码
        </n-button>

        <n-button text class="purchase__back" @click="goLogin">← 返回登录</n-button>
      </section>

      <!-- STEP 2: pay ---------------------------------------------------- -->
      <section v-else-if="step === 'pay' && order" class="purchase__step">
        <p class="purchase__amount">
          应付金额：<strong>¥{{ order.amount }}</strong>
        </p>

        <div class="purchase__qr">
          <!-- The gateway's own QR page, framed. A payment link is never sent to a
               third-party QR service; this is the gateway's rendering of it. -->
          <iframe
            v-if="order.qrcode_url"
            class="purchase__qr-frame"
            :src="order.qrcode_url"
            title="支付二维码"
            referrerpolicy="no-referrer"
          />
          <n-spin v-else size="large" />
        </div>

        <p v-if="qrExpired" class="purchase__warn">
          二维码可能已过期（有效期约 5 分钟）。请刷新后重新生成。
        </p>
        <p v-else class="purchase__hint purchase__hint--center">
          请使用微信 / 支付宝扫描二维码完成支付，本页会自动确认。
        </p>

        <div class="purchase__links">
          <a
            v-if="order.qrcode_url"
            class="purchase__link"
            :href="order.qrcode_url"
            target="_blank"
            rel="noopener noreferrer"
          >
            在新窗口打开二维码
          </a>
          <a
            v-if="order.mobile_url"
            class="purchase__link"
            :href="order.mobile_url"
            target="_blank"
            rel="noopener noreferrer"
          >
            手机打开支付页
          </a>
        </div>

        <div class="purchase__polling">
          <n-spin size="small" />
          <span>正在等待支付确认…</span>
        </div>

        <n-button secondary block @click="refreshOrder">刷新 / 重新下单</n-button>
        <n-button text class="purchase__back" @click="goLogin">← 返回登录</n-button>
      </section>

      <!-- STEP 3: done --------------------------------------------------- -->
      <section v-else class="purchase__step purchase__step--center">
        <div class="purchase__done-icon">✓</div>
        <h2 class="purchase__done-title">支付成功，会员已开通</h2>
        <p class="purchase__hint purchase__hint--center">
          权限已绑定到 <strong>{{ email }}</strong>。请返回登录页，用该邮箱获取验证码登录即可开始学习。
        </p>
        <n-button type="primary" size="large" block @click="goLogin">前往登录</n-button>
      </section>
    </div>

    <!-- 赞助须知弹窗：爱发电模式下读完须知下一步跳作者主页。 -->
    <PurchaseFlow v-model:open="noticeOpen" :email="email" />
  </div>
</template>

<style scoped>
.purchase {
  position: relative;
  height: 100%;
  display: grid;
  /* safe：内容超高时回退 start，避免居中裁切、保证能滚到底。 */
  place-content: safe center;
  justify-items: center;
  /* 底部预留常驻浮窗高度，内容不被遮挡、滚动可达。 */
  padding: var(--sp-7) var(--sp-5) 150px;
  overflow-y: auto;
}

.purchase__theme {
  position: absolute;
  top: var(--sp-4);
  right: var(--sp-4);
  width: 34px;
  height: 34px;
  display: grid;
  place-items: center;
  border: 1px solid var(--c-border);
  border-radius: var(--r-md, 8px);
  background: var(--c-bg-elev, var(--c-bg));
  color: var(--c-text-muted, var(--c-text-faint));
  cursor: pointer;
  font-size: var(--fs-base, 14px);
  box-shadow: var(--shadow-1, 0 1px 3px rgb(0 0 0 / 10%));
}

.purchase__theme:hover {
  border-color: var(--c-accent, var(--c-primary, #18a058));
}

.purchase__card {
  width: min(440px, 100%);
  display: flex;
  flex-direction: column;
  gap: var(--sp-5);
  padding: var(--sp-7);
  border: 1px solid var(--c-border);
  border-radius: var(--radius-lg, 12px);
  background: var(--c-bg);
  box-shadow: 0 8px 32px rgb(0 0 0 / 8%);
}

.purchase__brand {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--sp-2);
  text-align: center;
}

.purchase__logo {
  width: 52px;
  height: 52px;
  border-radius: 50%;
  object-fit: cover;
}

.purchase__title {
  margin: 0;
  font-size: var(--fs-xl, 20px);
  font-weight: 600;
}

.purchase__slogan {
  margin: 0;
  font-size: var(--fs-sm, 13px);
  color: var(--c-text-faint);
}

.purchase__step {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.purchase__step--center {
  align-items: center;
  text-align: center;
}

.purchase__field {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.purchase__field--row {
  flex-direction: row;
  gap: var(--sp-2);
}

.purchase__field--row :deep(.n-input) {
  flex: 1;
}

.purchase__hint {
  margin: 0;
  font-size: var(--fs-sm, 13px);
  color: var(--c-text-muted, var(--c-text-faint));
  line-height: 1.6;
}

.purchase__hint--center {
  text-align: center;
}

.purchase__afdian-link {
  display: block;
  padding: 12px 16px;
  border-radius: var(--radius-md, 8px);
  background: var(--c-accent, #2f6feb);
  color: #fff;
  font-weight: 700;
  text-align: center;
  text-decoration: none;
}
.purchase__afdian-link:hover {
  filter: brightness(1.08);
}

.purchase__error {
  margin: 0;
  font-size: var(--fs-sm, 13px);
  color: var(--c-error, #d03050);
}

.purchase__warn {
  margin: 0;
  font-size: var(--fs-sm, 13px);
  color: var(--c-warning, #f0a020);
  text-align: center;
}

.purchase__amount {
  margin: 0;
  text-align: center;
  font-size: var(--fs-md, 15px);
}

.purchase__amount strong {
  font-size: var(--fs-xl, 20px);
  color: var(--c-primary, #18a058);
}

.purchase__qr {
  display: grid;
  place-content: center;
  min-height: 240px;
  padding: var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md, 8px);
  background: #fff;
}

.purchase__qr-frame {
  width: 240px;
  height: 240px;
  border: 0;
}

.purchase__links {
  display: flex;
  justify-content: center;
  gap: var(--sp-4);
  flex-wrap: wrap;
}

.purchase__link {
  font-size: var(--fs-sm, 13px);
  color: var(--c-primary, #18a058);
  text-decoration: none;
}

.purchase__link:hover {
  text-decoration: underline;
}

.purchase__polling {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--sp-2);
  font-size: var(--fs-sm, 13px);
  color: var(--c-text-faint);
}

.purchase__back {
  align-self: center;
  margin-top: var(--sp-1);
}

.purchase__done-icon {
  display: grid;
  place-content: center;
  width: 56px;
  height: 56px;
  border-radius: 50%;
  background: var(--c-primary, #18a058);
  color: #fff;
  font-size: 28px;
}

.purchase__done-title {
  margin: 0;
  font-size: var(--fs-lg, 17px);
  font-weight: 600;
}
</style>
