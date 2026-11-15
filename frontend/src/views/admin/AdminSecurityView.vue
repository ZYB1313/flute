<script setup lang="ts">
/**
 * Admin self-service two-step verification (E1 / security).
 *
 * This page governs ONE thing — the signed-in operator's own second factor. There
 * is deliberately no way to touch another admin's TOTP here, matching the backend:
 * a stolen session must not be able to strip the second factor from an account it
 * does not own.
 *
 * THREE STATES, DRIVEN BY THE SERVER
 * ----------------------------------
 * `getTotpStatus()` decides what renders, because the truth lives server-side:
 *
 * - Not enrolled → a "start" card that fetches a QR.
 * - Enrolled → a status card plus a "disable" form that RE-DEMANDS THE PASSWORD.
 * - Mid-enrolment (a QR was fetched) → the QR plus a confirm box.
 *
 * WHY DISABLE ASKS FOR THE PASSWORD AGAIN
 * ---------------------------------------
 * The operator is already authenticated to be on this page, so the password looks
 * redundant. It is not. The threat is an UNATTENDED CONSOLE or a lifted session
 * cookie: either reaches every admin endpoint. If turning 2FA off needed nothing
 * more, stealing a session would be a one-step path to permanently removing the
 * account's second factor. Requiring the password means a session thief gets a
 * session, not a downgrade.
 *
 * WHY RECOVERY CODES ARE SHOWN ONCE, INLINE
 * -----------------------------------------
 * `confirmTotp` returns plaintext recovery codes exactly once — only digests are
 * stored afterwards. They are rendered in a blocking panel the operator must
 * acknowledge, with no navigation that could discard them, because a second
 * request cannot fetch them again.
 */
import { NAlert, NButton, NCard, NInput, NSpin, useMessage } from "naive-ui";
import { computed, onMounted, ref } from "vue";

import {
  beginTotpSetup,
  confirmTotp,
  disableTotp,
  getTotpStatus,
} from "@/api/adminApi";
import { toApiError } from "@/api/client";
import type { AdminTotpEnrolOut, AdminTotpStatusOut } from "@/api/types";

const message = useMessage();

const loading = ref(true);
const busy = ref(false);
const status = ref<AdminTotpStatusOut | null>(null);

/** Provisioning data for an in-progress enrolment; null until "start" is clicked. */
const enrol = ref<AdminTotpEnrolOut | null>(null);
/** The 6-digit code the operator reads off their authenticator. */
const confirmCode = ref("");
/** Recovery codes to display once, immediately after a successful confirm. */
const recoveryCodes = ref<string[] | null>(null);
/** Password for the disable form. */
const disablePassword = ref("");

const enrolled = computed(() => status.value?.enabled === true);
const required = computed(() => status.value?.required === true);
const featureEnabled = computed(() => status.value?.feature_enabled !== false);
/** Enrolment started but not yet confirmed. */
const pending = computed(() => enrol.value !== null && recoveryCodes.value === null);

async function loadStatus(): Promise<void> {
  loading.value = true;
  try {
    status.value = await getTotpStatus();
  } catch (err) {
    message.error(toApiError(err).message || "读取安全设置失败");
  } finally {
    loading.value = false;
  }
}

async function startEnrol(): Promise<void> {
  busy.value = true;
  try {
    enrol.value = await beginTotpSetup();
    confirmCode.value = "";
  } catch (err) {
    message.error(toApiError(err).message || "获取二维码失败");
  } finally {
    busy.value = false;
  }
}

async function submitConfirm(): Promise<void> {
  const code = confirmCode.value.trim();
  if (code.length < 6) return;
  busy.value = true;
  try {
    const result = await confirmTotp(code);
    // Shown once. The panel below blocks until the operator dismisses it, because
    // these codes exist nowhere else after this response.
    recoveryCodes.value = result.recovery_codes;
    enrol.value = null;
    confirmCode.value = "";
    await loadStatus();
    message.success("两步验证已开启");
  } catch (err) {
    message.error(toApiError(err).message || "验证失败");
  } finally {
    busy.value = false;
  }
}

async function submitDisable(): Promise<void> {
  if (!disablePassword.value) return;
  busy.value = true;
  try {
    const result = await disableTotp(disablePassword.value);
    disablePassword.value = "";
    await loadStatus();
    message.success(result.disabled ? "两步验证已关闭" : "当前未开启两步验证");
  } catch (err) {
    message.error(toApiError(err).message || "关闭失败，请确认密码");
  } finally {
    busy.value = false;
  }
}

function dismissRecovery(): void {
  recoveryCodes.value = null;
}

async function copyCodes(): Promise<void> {
  const codes = recoveryCodes.value ?? [];
  try {
    await navigator.clipboard.writeText(codes.join("\n"));
    message.success("恢复码已复制到剪贴板");
  } catch {
    message.error("复制失败，请手动抄录保存");
  }
}

onMounted(loadStatus);
</script>

<template>
  <div class="sec">
    <n-spin :show="loading">
      <!-- Recovery codes: shown once, blocking, before anything else. -->
      <n-card v-if="recoveryCodes" title="保存恢复码" class="sec__card">
        <n-alert type="warning" :show-icon="true" class="sec__alert">
          以下恢复码<strong>仅显示这一次</strong>。若丢失验证器，可用它登录。请立即抄录或妥善保存，
          关闭后无法再次查看。
        </n-alert>
        <ul class="sec__codes">
          <li v-for="item in recoveryCodes" :key="item" class="sec__code-item">{{ item }}</li>
        </ul>
        <div class="sec__actions">
          <n-button secondary @click="copyCodes">复制全部</n-button>
          <n-button type="primary" @click="dismissRecovery">我已保存</n-button>
        </div>
      </n-card>

      <template v-else>
        <!-- Status card -->
        <n-card title="两步验证" class="sec__card">
          <p class="sec__lead">
            为管理员账号增加第二重验证：登录时除密码外，还需验证器 App（如 Google
            Authenticator）生成的动态验证码。即使密码泄露，攻击者也无法登录。
          </p>

          <div v-if="status" class="sec__state">
            <span class="sec__badge" :class="enrolled ? 'sec__badge--on' : 'sec__badge--off'">
              {{ enrolled ? "已开启" : "未开启" }}
            </span>
            <span v-if="status.pending" class="sec__note">
              有一个待确认的绑定尚未完成
            </span>
            <span v-if="status.recovery_codes_left > 0" class="sec__note">
              剩余恢复码：{{ status.recovery_codes_left }} 个
            </span>
          </div>

          <n-alert v-if="!featureEnabled" type="info" :show-icon="true" class="sec__alert">
            当前部署已在服务端关闭两步验证功能（总开关为关）。如需启用，请站长在服务器配置中开启。
          </n-alert>
          <n-alert v-else-if="required && !enrolled" type="warning" :show-icon="true" class="sec__alert">
            本站要求所有管理员开启两步验证。请尽快完成绑定。
          </n-alert>
        </n-card>

        <!-- Enrolment: not yet enabled -->
        <n-card v-if="!enrolled && featureEnabled" title="开启两步验证" class="sec__card">
          <template v-if="!pending">
            <p class="sec__hint">
              点击下方按钮获取二维码，用验证器 App 扫描，然后输入 App 中显示的 6 位验证码完成绑定。
            </p>
            <div class="sec__actions">
              <n-button type="primary" :loading="busy" @click="startEnrol">获取绑定二维码</n-button>
            </div>
          </template>

          <template v-else-if="enrol">
            <div class="sec__qr">
              <img :src="enrol.qr_png" alt="两步验证绑定二维码" />
            </div>
            <p class="sec__hint">
              扫码，或手动输入密钥：
              <code class="sec__secret">{{ enrol.secret }}</code>
            </p>
            <label class="sec__field">
              <span class="sec__label">App 中显示的 6 位验证码</span>
              <n-input
                v-model:value="confirmCode"
                type="text"
                inputmode="numeric"
                placeholder="000000"
                :disabled="busy"
                @keyup.enter="submitConfirm"
              />
            </label>
            <div class="sec__actions">
              <n-button secondary :disabled="busy" @click="enrol = null">取消</n-button>
              <n-button
                type="primary"
                :loading="busy"
                :disabled="confirmCode.trim().length < 6"
                @click="submitConfirm"
              >
                确认绑定
              </n-button>
            </div>
          </template>
        </n-card>

        <!-- Disable: already enabled -->
        <n-card v-if="enrolled" title="关闭两步验证" class="sec__card">
          <n-alert type="warning" :show-icon="true" class="sec__alert">
            关闭后，仅凭密码即可登录本账号，安全性显著下降。除非验证器丢失且无可用恢复码，否则不建议关闭。
          </n-alert>
          <p class="sec__hint">
            为防止会话被盗后被人关闭保护，关闭两步验证需要再次输入账号密码。
          </p>
          <label class="sec__field">
            <span class="sec__label">管理员密码</span>
            <n-input
              v-model:value="disablePassword"
              type="password"
              show-password-on="click"
              placeholder="请输入当前密码以确认"
              :disabled="busy || required"
              autocomplete="current-password"
              @keyup.enter="submitDisable"
            />
          </label>
          <n-alert v-if="required" type="info" :show-icon="true" class="sec__alert">
            本站已强制要求两步验证，无法自行关闭。如确需关闭，请站长在服务器配置中调整。
          </n-alert>
          <div class="sec__actions">
            <n-button
              type="error"
              secondary
              :loading="busy"
              :disabled="!disablePassword || required"
              @click="submitDisable"
            >
              确认关闭
            </n-button>
          </div>
        </n-card>
      </template>
    </n-spin>
  </div>
</template>

<style scoped>
.sec {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  max-width: 720px;
}

.sec__card {
  border-radius: var(--r-lg);
}

.sec__lead {
  margin: 0 0 var(--sp-3);
  font-size: var(--fs-sm);
  line-height: 1.7;
  color: var(--c-text-muted);
}

.sec__hint {
  margin: 0 0 var(--sp-3);
  font-size: var(--fs-sm);
  line-height: 1.7;
  color: var(--c-text-faint);
}

.sec__state {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-3);
  margin-bottom: var(--sp-3);
}

.sec__badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 10px;
  font-size: var(--fs-sm);
  font-weight: 600;
  border-radius: var(--r-pill, 999px);
}

.sec__badge--on {
  color: var(--c-success, #16a34a);
  background: color-mix(in srgb, var(--c-success, #22c55e) 14%, transparent);
}

.sec__badge--off {
  color: var(--c-text-muted);
  background: color-mix(in srgb, var(--c-text-muted) 14%, transparent);
}

.sec__note {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.sec__alert {
  margin-bottom: var(--sp-3);
}

.sec__qr {
  display: grid;
  place-items: center;
  padding: var(--sp-4);
  margin-bottom: var(--sp-3);
  background: #fff;
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
}

.sec__qr img {
  width: 200px;
  height: 200px;
  image-rendering: pixelated;
}

.sec__secret {
  display: inline-block;
  margin-top: var(--sp-1);
  padding: 2px 6px;
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-sm);
  letter-spacing: 0.04em;
  color: var(--c-text);
  background: color-mix(in srgb, var(--c-accent) 10%, transparent);
  border-radius: var(--r-sm);
  word-break: break-all;
}

.sec__field {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
}

.sec__label {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  font-weight: 550;
}

.sec__actions {
  display: flex;
  gap: var(--sp-3);
  justify-content: flex-end;
}

.sec__codes {
  margin: var(--sp-3) 0;
  padding: var(--sp-3);
  list-style: none;
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: var(--sp-2);
  background: var(--c-bg);
  border: 1px dashed var(--c-border);
  border-radius: var(--r-md);
}

.sec__code-item {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-sm);
  letter-spacing: 0.02em;
  color: var(--c-text);
  text-align: center;
}
</style>
