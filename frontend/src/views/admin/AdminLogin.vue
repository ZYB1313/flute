<script setup lang="ts">
/**
 * Admin console sign-in (E1), with TOTP two-step verification.
 *
 * Password-based, unlike the reader's email-code login: the console is a
 * low-frequency, high-privilege surface where a password is the right
 * credential, and the backend signs an admin-audience token that content routes
 * reject. There is deliberately no "register" or "forgot password" affordance
 * here — operators are created by `scripts/create_admin.py`, and self-service
 * account recovery on an admin surface is a larger risk than a convenience.
 *
 * THE FORM IS A STATE MACHINE, NOT ONE SCREEN
 * -------------------------------------------
 * `adminAuth.stage` drives which panel renders:
 *
 * - `password` — email + password, the original screen.
 * - `totp` — the password was right but the account has a second factor; collect
 *   a code and post it to the TOTP step.
 * - `enrol` — the deployment REQUIRES a second factor and this admin has none, so
 *   they bind one here and the same code completes the login.
 *
 * Plus one overlay that outranks all three: after a forced enrolment succeeds,
 * `pendingRecoveryCodes` is populated and the recovery-code screen shows INSTEAD,
 * because those codes exist nowhere else after that response and navigating away
 * would discard them. The operator confirms they saved them before entering.
 *
 * WHY THE CHALLENGE IS NEVER PERSISTED
 * ------------------------------------
 * The second-step challenge lives in the store's memory only. A reload drops it
 * and `boot()` resets the stage to `password`, so an abandoned half-login cannot
 * be resumed from a stolen browser profile — the operator simply signs in again.
 *
 * On success the store writes to the ADMIN token keys only, so an operator who
 * is also a reader in this browser keeps both sessions. `src/__tests__/
 * admin-auth.spec.ts` pins that separation.
 */
import { NButton, NInput, NSpin, useMessage } from "naive-ui";
import { computed, ref } from "vue";
import { useRoute, useRouter } from "vue-router";

import { adminLoginEnrolSetup } from "@/api/auth";
import { toApiError } from "@/api/client";
import type { AdminTotpEnrolOut } from "@/api/types";
import { useAdminAuthStore } from "@/stores/adminAuth";

const adminAuth = useAdminAuthStore();
const router = useRouter();
const route = useRoute();
const message = useMessage();

const email = ref("");
const password = ref("");
/** The code (TOTP or recovery) typed into the second-step input. */
const code = ref("");
/** Provisioning data for the forced-enrolment QR; null until fetched. */
const enrolData = ref<AdminTotpEnrolOut | null>(null);
const enrolLoading = ref(false);

/** Where to land after sign-in; the guard puts the intended page here. */
const redirectTo = computed<string>(() => {
  const raw = route.query.redirect;
  return typeof raw === "string" && raw.startsWith("/admin") ? raw : "/admin/config";
});

const emailValid = computed(() => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value.trim()));
const canSubmitPassword = computed(() => emailValid.value && password.value.length > 0);
/**
 * A TOTP code is 6 digits; a recovery code is 16+ characters. Requiring >= 6
 * accepts both while still rejecting an accidental single keystroke.
 */
const canSubmitCode = computed(() => code.value.trim().length >= 6);

const stage = computed(() => adminAuth.stage);
const recoveryCodes = computed<string[]>(() => adminAuth.pendingRecoveryCodes ?? []);
/** Recovery codes outrank every stage: they must be shown before navigating. */
const showRecovery = computed(() => recoveryCodes.value.length > 0);

/**
 * v4.0.1：回车会同时触发表单原生提交和输入框的 @keyup.enter，登录请求发两次、
 * 「已进入管理后台」弹两遍。进行中的提交直接忽略第二次触发。
 */
let inFlight = false;

async function submitPassword(): Promise<void> {
  if (!canSubmitPassword.value || inFlight) return;
  inFlight = true;
  try {
    const next = await adminAuth.login(email.value.trim(), password.value);
    if (next === "password") {
      message.success("已进入管理后台");
      await router.replace(redirectTo.value);
    } else if (next === "enrol") {
      // The challenge is held by the store; fetch the QR it unlocks.
      await loadEnrolQr();
    }
    // next === "totp": the panel switches on `stage` with nothing to fetch.
  } catch {
    message.error(adminAuth.error ?? "登录失败");
  } finally {
    inFlight = false;
  }
}

async function loadEnrolQr(): Promise<void> {
  const challenge = adminAuth.challenge;
  if (!challenge) {
    // No challenge means the login did not actually reach the enrol stage.
    adminAuth.resetLogin();
    return;
  }
  enrolLoading.value = true;
  try {
    enrolData.value = await adminLoginEnrolSetup(challenge);
  } catch (err) {
    message.error(toApiError(err).message || "获取绑定二维码失败");
    adminAuth.resetLogin();
  } finally {
    enrolLoading.value = false;
  }
}

async function submitCode(): Promise<void> {
  if (!canSubmitCode.value || inFlight) return;
  inFlight = true;
  const value = code.value.trim();
  try {
    if (stage.value === "enrol") {
      // On success the store sets pendingRecoveryCodes, so `showRecovery` flips
      // and the recovery screen renders. Deliberately NOT navigating here — the
      // codes are shown once and only on that screen.
      await adminAuth.completeForcedEnrolment(value);
    } else {
      await adminAuth.verifySecondFactor(value);
      message.success("已进入管理后台");
      await router.replace(redirectTo.value);
    }
    code.value = "";
  } catch {
    message.error(adminAuth.error ?? "验证失败");
  } finally {
    inFlight = false;
  }
}

/** Abandon the second step and return to the password form. */
function backToPassword(): void {
  adminAuth.resetLogin();
  enrolData.value = null;
  code.value = "";
}

/** The operator has saved their recovery codes; enter the console. */
async function finishRecovery(): Promise<void> {
  adminAuth.dismissRecoveryCodes();
  message.success("已进入管理后台");
  await router.replace(redirectTo.value);
}

async function copyCodes(): Promise<void> {
  try {
    await navigator.clipboard.writeText(recoveryCodes.value.join("\n"));
    message.success("恢复码已复制到剪贴板");
  } catch {
    message.error("复制失败，请手动抄录保存");
  }
}
</script>

<template>
  <div class="alogin">
    <!-- Recovery codes: shown once after a forced enrolment, before entering. -->
    <form v-if="showRecovery" class="alogin__card" @submit.prevent="finishRecovery">
      <div class="alogin__brand">
        <span class="alogin__mark" aria-hidden="true">KB</span>
        <h1 class="alogin__title">保存恢复码</h1>
        <p class="alogin__subtitle">两步验证已开启</p>
      </div>

      <p class="alogin__warn" role="alert">
        以下恢复码<strong>仅显示这一次</strong>。丢失验证器时可用它登录，请立即抄录或妥善保存。
      </p>

      <ul class="alogin__codes">
        <li v-for="item in recoveryCodes" :key="item" class="alogin__code-item">{{ item }}</li>
      </ul>

      <n-button size="large" block secondary attr-type="button" @click="copyCodes">复制全部</n-button>
      <n-button type="primary" size="large" block attr-type="submit">我已保存，进入后台</n-button>
    </form>

    <!-- Forced enrolment: bind an authenticator, then the code logs you in. -->
    <form v-else-if="stage === 'enrol'" class="alogin__card" @submit.prevent="submitCode">
      <div class="alogin__brand">
        <span class="alogin__mark" aria-hidden="true">KB</span>
        <h1 class="alogin__title">绑定两步验证</h1>
        <p class="alogin__subtitle">本站要求管理员开启两步验证</p>
      </div>

      <div class="alogin__qr">
        <n-spin v-if="enrolLoading" :size="24" />
        <img v-else-if="enrolData" :src="enrolData.qr_png" alt="两步验证绑定二维码" />
      </div>

      <p v-if="enrolData" class="alogin__hint">
        用验证器 App（如 Google Authenticator）扫描二维码，或手动输入密钥：
        <code class="alogin__secret">{{ enrolData.secret }}</code>
      </p>

      <label class="alogin__field">
        <span class="alogin__label">App 中显示的 6 位验证码</span>
        <n-input
          v-model:value="code"
          type="text"
          inputmode="numeric"
          placeholder="000000"
          size="large"
          :disabled="adminAuth.submitting || enrolLoading"
          autocomplete="one-time-code"
          @keyup.enter="submitCode"
        />
      </label>

      <p v-if="adminAuth.error" class="alogin__error" role="alert">{{ adminAuth.error }}</p>

      <n-button
        type="primary"
        size="large"
        block
        :disabled="!canSubmitCode || enrolLoading"
        :loading="adminAuth.submitting"
        attr-type="submit"
      >
        绑定并登录
      </n-button>

      <a class="alogin__back" href="#" @click.prevent="backToPassword">← 返回重新登录</a>
    </form>

    <!-- Second factor: the password was right, now prove the device. -->
    <form v-else-if="stage === 'totp'" class="alogin__card" @submit.prevent="submitCode">
      <div class="alogin__brand">
        <span class="alogin__mark" aria-hidden="true">KB</span>
        <h1 class="alogin__title">两步验证</h1>
        <p class="alogin__subtitle">输入验证码完成登录</p>
      </div>

      <label class="alogin__field">
        <span class="alogin__label">验证码 / 恢复码</span>
        <n-input
          v-model:value="code"
          type="text"
          placeholder="6 位验证码，或 16 位恢复码"
          size="large"
          :disabled="adminAuth.submitting"
          autocomplete="one-time-code"
          @keyup.enter="submitCode"
        />
      </label>

      <p v-if="adminAuth.error" class="alogin__error" role="alert">{{ adminAuth.error }}</p>

      <n-button
        type="primary"
        size="large"
        block
        :disabled="!canSubmitCode"
        :loading="adminAuth.submitting"
        attr-type="submit"
      >
        验证并登录
      </n-button>

      <a class="alogin__back" href="#" @click.prevent="backToPassword">← 返回重新登录</a>
    </form>

    <!-- Password: the default screen. -->
    <form v-else class="alogin__card" @submit.prevent="submitPassword">
      <div class="alogin__brand">
        <span class="alogin__mark" aria-hidden="true">KB</span>
        <h1 class="alogin__title">管理后台</h1>
        <p class="alogin__subtitle">站长登录</p>
      </div>

      <label class="alogin__field">
        <span class="alogin__label">管理员邮箱</span>
        <n-input
          v-model:value="email"
          type="text"
          inputmode="email"
          placeholder="admin@example.com"
          size="large"
          :disabled="adminAuth.submitting"
          autocomplete="username"
        />
      </label>

      <label class="alogin__field">
        <span class="alogin__label">密码</span>
        <n-input
          v-model:value="password"
          type="password"
          show-password-on="click"
          placeholder="管理员密码"
          size="large"
          :disabled="adminAuth.submitting"
          autocomplete="current-password"
          @keyup.enter="submitPassword"
        />
      </label>

      <p v-if="adminAuth.error" class="alogin__error" role="alert">
        {{ adminAuth.error }}
      </p>

      <n-button
        type="primary"
        size="large"
        block
        :disabled="!canSubmitPassword"
        :loading="adminAuth.submitting"
        attr-type="submit"
      >
        登录
      </n-button>

      <p class="alogin__hint">
        管理后台使用邮箱 + 密码登录，与前台阅读账号相互独立。账号由站长在服务器上创建。
      </p>

      <router-link class="alogin__back" :to="{ name: 'login' }">← 返回前台登录</router-link>
    </form>

    <div v-if="adminAuth.booting" class="alogin__boot">
      <n-spin :size="20" />
    </div>
  </div>
</template>

<style scoped>
.alogin {
  min-height: 100vh;
  display: grid;
  place-items: center;
  padding: var(--sp-5);
  background:
    radial-gradient(1000px 520px at 50% -10%, var(--c-accent-soft), transparent 60%),
    var(--c-bg);
}

.alogin__card {
  width: min(420px, 100%);
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  padding: var(--sp-6) var(--sp-5);
  background: var(--c-bg-elev);
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  box-shadow: var(--shadow-2);
}

.alogin__brand {
  text-align: center;
  margin-bottom: var(--sp-2);
}

.alogin__mark {
  display: inline-grid;
  place-items: center;
  width: 40px;
  height: 40px;
  font-size: var(--fs-sm);
  font-weight: 700;
  color: #fff;
  background: var(--c-accent);
  border-radius: var(--r-md);
}

.alogin__title {
  margin: var(--sp-3) 0 2px;
  font-size: var(--fs-xl);
  font-weight: 680;
  letter-spacing: -0.01em;
}

.alogin__subtitle {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-faint);
}

.alogin__field {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.alogin__label {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  font-weight: 550;
}

.alogin__error {
  margin: 0;
  padding: var(--sp-3);
  font-size: var(--fs-sm);
  color: var(--c-danger);
  background: color-mix(in srgb, var(--c-danger) 9%, transparent);
  border: 1px solid color-mix(in srgb, var(--c-danger) 28%, transparent);
  border-radius: var(--r-md);
}

.alogin__hint {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.7;
  color: var(--c-text-faint);
  text-align: center;
}

.alogin__back {
  align-self: center;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  text-decoration: none;
}

.alogin__back:hover {
  color: var(--c-accent);
}

.alogin__boot {
  position: fixed;
  inset: 0;
  display: grid;
  place-items: center;
  background: color-mix(in srgb, var(--c-bg) 70%, transparent);
  z-index: var(--z-overlay);
}

/* --- two-step verification panels --- */

.alogin__qr {
  display: grid;
  place-items: center;
  min-height: 180px;
  padding: var(--sp-3);
  background: #fff;
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
}

.alogin__qr img {
  width: 180px;
  height: 180px;
  image-rendering: pixelated;
}

.alogin__secret {
  display: inline-block;
  margin-top: var(--sp-2);
  padding: 2px 6px;
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-sm);
  letter-spacing: 0.04em;
  color: var(--c-text);
  background: color-mix(in srgb, var(--c-accent) 10%, transparent);
  border-radius: var(--r-sm);
  word-break: break-all;
}

.alogin__warn {
  margin: 0;
  padding: var(--sp-3);
  font-size: var(--fs-sm);
  line-height: 1.6;
  color: var(--c-warning, #b45309);
  background: color-mix(in srgb, var(--c-warning, #f59e0b) 12%, transparent);
  border: 1px solid color-mix(in srgb, var(--c-warning, #f59e0b) 32%, transparent);
  border-radius: var(--r-md);
}

.alogin__codes {
  margin: 0;
  padding: var(--sp-3);
  list-style: none;
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--sp-2);
  background: var(--c-bg);
  border: 1px dashed var(--c-border);
  border-radius: var(--r-md);
}

.alogin__code-item {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-sm);
  letter-spacing: 0.02em;
  color: var(--c-text);
  text-align: center;
}
</style>
