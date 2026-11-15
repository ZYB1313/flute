<script setup lang="ts">
/**
 * Sign-in and registration (A1/A2).
 *
 * One screen with two modes rather than two routes: the flows share an email
 * field and a code field, and the backend tells us which one applies. The code
 * has two purposes (`login` / `register`) and a code requested for one cannot
 * complete the other, so the mode is part of the request, not just the UI.
 *
 * Dev-mode convenience: when the backend runs with dev mail it returns the code
 * in the response, and this view offers to fill it. That block is gated on the
 * response actually containing a code, so a production build (where `dev_code`
 * is always null) never renders it.
 */
import { NButton, NInput, NSpin, useMessage } from "naive-ui";
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";

import { getMyCodes } from "@/api/siteApi";
import type { BuyerCode } from "@/api/adminTypes";
import { toApiError } from "@/api/client";
import { useAuthStore } from "@/stores/auth";
import { useSiteStore } from "@/stores/site";
import { useUiStore } from "@/stores/ui";

const auth = useAuthStore();
const site = useSiteStore();
const ui = useUiStore();
const router = useRouter();
const route = useRoute();
const message = useMessage();

/** Current theme name, for the login-page toggle's tooltip. */
const themeLabel = computed<string>(() => {
  const map: Record<string, string> = { light: "浅色", dark: "深色", system: "跟随系统" };
  return map[ui.themeMode] ?? "主题";
});

type Mode = "login" | "register";

const mode = ref<Mode>("login");
const email = ref("");
const code = ref("");
const activationCode = ref("");
/** Populated only in dev mail mode, to save opening an inbox while developing. */
const devCode = ref<string | null>(null);
const sending = ref(false);

/** Where to land after a successful sign-in. */
const redirectTo = computed<string>(() => {
  const raw = route.query.redirect;
  return typeof raw === "string" && raw.startsWith("/") ? raw : "/";
});

const isRegister = computed(() => mode.value === "register");
const emailValid = computed(() => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value.trim()));
const canSubmit = computed(
  () =>
    emailValid.value &&
    code.value.trim().length >= 4 &&
    (!isRegister.value || activationCode.value.trim().length >= 4),
);

let resendTimer: ReturnType<typeof setInterval> | null = null;

// ---------------------------------------------------------------------------
// notice board + afdian entry point (E8)
// ---------------------------------------------------------------------------

/** The site display name; falls back to the static brand until config loads. */
const siteName = computed(() => site.config?.site_name || "Flute");
/** The board, only when the operator enabled it and gave it something to say. */
const board = computed(() => {
  const b = site.noticeBoard;
  return b.enabled && (b.title || b.body) ? b : null;
});
/**
 * The afdian "buy a code" affordance. Gated on TWO flags:
 * `afdian_enabled` (the channel is on) AND `afdian_entry_visible` (the operator
 * wants the buttons shown). The second defaults to false, so the afdian entry
 * points are hidden now that hupijiao is the live channel — but flipping
 * `afdian_entry_visible` in the admin re-opens them without a redeploy.
 */
const afdianUrl = computed(() => {
  const cfg = site.config;
  return cfg?.afdian_enabled && cfg.afdian_entry_visible && cfg.afdian_home_url
    ? cfg.afdian_home_url
    : "";
});
/** Whether the afdian code-lookup panel should render (same visibility gate). */
const afdianEntryVisible = computed(() => Boolean(site.config?.afdian_entry_visible));
/** Whether the hupijiao purchase flow is switched on, for its buy button. */
const hupijiaoEnabled = computed(() => Boolean(site.config?.hupijiao_enabled));

// ---------------------------------------------------------------------------
// buyer self-service code lookup
// ---------------------------------------------------------------------------

const lookupOpen = ref(true);
const lookupEmail = ref("");
const lookingUp = ref(false);
const lookupError = ref<string | null>(null);
const lookupCodes = ref<BuyerCode[] | null>(null);

const lookupEmailValid = computed(() =>
  /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(lookupEmail.value.trim()),
);

onMounted(() => {
  // Drive the A1 resend countdown once per second.
  resendTimer = setInterval(() => auth.tickResend(), 1000);
  // Load the public config for the board and the afdian entry point. Failure is
  // non-fatal: the page keeps its static brand and simply shows no board.
  void site.load();
});

/**
 * Look up this buyer's activation codes by the email they paid with.
 *
 * The endpoint is rate-limited and returns an empty list for an unknown address,
 * so this deliberately cannot tell a buyer "no such email" — the message is the
 * same empty state either way, which is what stops it being an enumeration
 * oracle for other people's purchases.
 */
async function runLookup(): Promise<void> {
  if (!lookupEmailValid.value || lookingUp.value) return;
  lookingUp.value = true;
  lookupError.value = null;
  lookupCodes.value = null;
  try {
    const out = await getMyCodes(lookupEmail.value.trim());
    lookupCodes.value = out.codes;
    if (out.codes.length === 0) {
      // Same wording whether the address is unknown or has no live codes.
      message.info("未找到该邮箱对应的激活码，请确认购买邮箱，或稍后刷新重试");
    }
  } catch (err) {
    lookupError.value = toApiError(err).message;
    message.error(lookupError.value);
  } finally {
    lookingUp.value = false;
  }
}

function toggleLookup(): void {
  lookupOpen.value = !lookupOpen.value;
  if (!lookupOpen.value) {
    lookupError.value = null;
    lookupCodes.value = null;
  }
}

/**
 * Re-run the lookup and refresh the site config.
 *
 * The buyer's most common complaint is "I just paid and nothing shows". The code
 * is minted when the platform's order arrives, which can lag the payment by
 * seconds — so the right answer is a retry button, not "reload the whole page".
 * This also force-reloads the public config, so a notice board the operator just
 * edited appears without a manual refresh.
 *
 * Returns:
 *   Promise<void>: resolves once both refreshes settle.
 */
async function refreshLookup(): Promise<void> {
  await Promise.all([runLookup(), site.load(true)]);
}

async function copyCode(value: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(value);
    message.success("激活码已复制");
  } catch {
    // Clipboard access can be denied (insecure context, permission). Fall back
    // to telling the user to select it — the code is on screen either way.
    message.warning("复制失败，请手动选择激活码文本复制");
  }
}

onBeforeUnmount(() => {
  if (resendTimer) clearInterval(resendTimer);
});

function switchMode(next: Mode): void {
  mode.value = next;
  code.value = "";
  devCode.value = null;
  auth.error = null;
}

async function requestCode(): Promise<void> {
  if (!emailValid.value || sending.value) return;
  sending.value = true;
  try {
    const returned = await auth.requestCode(email.value.trim(), mode.value);
    devCode.value = returned;
    if (returned) {
      message.success(`开发模式：验证码 ${returned}（已自动填入）`);
      code.value = returned;
    } else {
      message.success(`验证码已发送至 ${email.value.trim()}`);
    }
  } catch {
    message.error(auth.error ?? "验证码发送失败");
  } finally {
    sending.value = false;
  }
}

async function submit(): Promise<void> {
  if (!canSubmit.value) return;
  try {
    if (isRegister.value) {
      await auth.registerWithCode(
        email.value.trim(),
        code.value.trim(),
        activationCode.value.trim(),
      );
      message.success("注册成功");
    } else {
      await auth.loginWithCode(email.value.trim(), code.value.trim());
      message.success("登录成功");
    }
    await router.replace(redirectTo.value);
  } catch {
    message.error(auth.error ?? "登录失败");
  }
}
</script>

<template>
  <div class="login">
    <button
      class="login__theme"
      type="button"
      :title="`主题：${themeLabel}（点击切换）`"
      @click="ui.cycleTheme()"
    >
      {{ ui.isDark ? "🌙" : "☀️" }}
    </button>

    <form class="login__card" @submit.prevent="submit">
      <div class="login__brand">
        <img class="login__logo" src="/flute.jpg" alt="Flute" />
        <h1 class="login__title">{{ siteName }}</h1>
        <p class="login__positioning">面向大学生的学习知识库</p>
        <p class="login__slogan">让知识被看见</p>
      </div>

      <!-- Notice board (E8): operator-authored, rendered as ESCAPED text. The
           backend sanitises link_url to http(s)-only, but the body is still
           bound as text ({{ }}), never v-html, so an admin-authored board can
           never inject markup into an unauthenticated page. -->
      <section v-if="board" class="login__notice" aria-label="站点公告">
        <h2 v-if="board.title" class="login__notice-title">{{ board.title }}</h2>
        <p v-if="board.body" class="login__notice-body">{{ board.body }}</p>
        <a
          v-if="board.link_url"
          class="login__notice-link"
          :href="board.link_url"
          target="_blank"
          rel="noopener noreferrer"
        >
          {{ board.link_text || board.link_url }}
        </a>
      </section>

      <!-- Purchase entry point. Hupijiao is the live channel: shown when the
           operator switched it on. Sits above the sign-in form because a
           first-time visitor's next step is to buy, not to log in. -->
      <button
        v-if="hupijiaoEnabled"
        type="button"
        class="login__buy login__buy--primary"
        @click="router.push({ name: 'purchase' })"
      >
        🎓 开通会员
      </button>

      <!-- Sales entry point: shown only when the operator switched the afdian
           channel on AND set a home URL AND re-enabled its entry points
           (afdian_entry_visible, off by default now that hupijiao is live). -->
      <a
        v-if="afdianUrl"
        class="login__buy"
        :href="afdianUrl"
        target="_blank"
        rel="noopener noreferrer"
      >
        💛 前往爱发电购买激活码
      </a>

      <!-- Buyer self-service code lookup, placed at the TOP of the card on
           purpose: a buyer who just paid arrives here to read their code, and
           burying it under the sign-in form would send them hunting. Open by
           default for the same reason.
           Gated on afdianEntryVisible: these are afdian-channel codes looked up
           by the email used on an afdian order, so the panel is hidden together
           with the rest of the afdian entry points. Hupijiao buyers need no
           lookup — paying binds the licence to their email and they sign in. -->
      <div v-if="afdianEntryVisible" class="login__lookup">
        <button type="button" class="login__lookup-toggle" @click="toggleLookup">
          {{ lookupOpen ? "收起激活码查询 ▲" : "已购买？点此查询激活码 ▼" }}
        </button>

        <div v-if="lookupOpen" class="login__lookup-panel">
          <p class="login__lookup-note">
            输入你在爱发电下单时使用的邮箱，查询自动发放的激活码。若刚完成支付还没显示，请点「刷新重试」或稍后再来。
          </p>

          <div class="login__code-row">
            <n-input
              v-model:value="lookupEmail"
              type="text"
              inputmode="email"
              placeholder="购买时使用的邮箱"
              size="large"
              :disabled="lookingUp"
              autocomplete="email"
              @keyup.enter="runLookup"
            />
            <n-button
              size="large"
              secondary
              :disabled="!lookupEmailValid || lookingUp"
              :loading="lookingUp"
              @click="runLookup"
            >
              查询
            </n-button>
          </div>

          <p v-if="lookupError" class="login__error" role="alert">{{ lookupError }}</p>

          <!-- A non-empty result renders each code with a copy button. The
               `status` is shown so a redeemed code reads as such rather than
               looking claimable again. -->
          <ul v-if="lookupCodes && lookupCodes.length" class="login__codes">
            <li v-for="c in lookupCodes" :key="c.out_trade_no" class="login__code-item">
              <code class="login__code-value">{{ c.code }}</code>
              <n-button size="tiny" secondary @click="copyCode(c.code)">复制</n-button>
              <span class="login__code-meta">{{ c.out_trade_no }} · {{ c.status }}</span>
            </li>
          </ul>

          <!-- Explicit retry: the buyer's most common failure is "I just paid and
               nothing shows". A button beats telling them to reload the tab, and
               it also re-reads the site config so a board edited mid-visit
               appears without a manual refresh. -->
          <n-button
            v-if="lookupEmail"
            size="tiny"
            tertiary
            :loading="lookingUp"
            class="login__lookup-retry"
            @click="refreshLookup"
          >
            刷新重试
          </n-button>
        </div>
      </div>

      <div class="login__tabs" role="tablist">
        <button
          type="button"
          role="tab"
          :aria-selected="!isRegister"
          class="login__tab"
          :class="{ 'login__tab--active': !isRegister }"
          @click="switchMode('login')"
        >
          登录
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="isRegister"
          class="login__tab"
          :class="{ 'login__tab--active': isRegister }"
          @click="switchMode('register')"
        >
          激活码注册
        </button>
      </div>

      <label class="login__field">
        <span class="login__label">邮箱</span>
        <n-input
          v-model:value="email"
          type="text"
          inputmode="email"
          placeholder="you@example.com"
          size="large"
          :disabled="sending"
          autocomplete="email"
        />
      </label>

      <label class="login__field">
        <span class="login__label">验证码</span>
        <div class="login__code-row">
          <n-input
            v-model:value="code"
            placeholder="6 位数字"
            size="large"
            inputmode="numeric"
            maxlength="10"
            autocomplete="one-time-code"
          />
          <n-button
            size="large"
            secondary
            :disabled="!emailValid || sending || auth.resendAfter > 0"
            :loading="sending"
            @click="requestCode"
          >
            {{ auth.resendAfter > 0 ? `${auth.resendAfter}s` : "获取验证码" }}
          </n-button>
        </div>
      </label>

      <label v-if="isRegister" class="login__field">
        <span class="login__label">激活码</span>
        <n-input
          v-model:value="activationCode"
          placeholder="站长发放的激活码，如 KB-XXXX-XXXX-XXXX-XXXX"
          size="large"
          autocomplete="off"
        />
      </label>

      <p v-if="devCode" class="login__dev">
        开发模式已直接返回验证码：<code>{{ devCode }}</code>
      </p>

      <p v-if="auth.error" class="login__error" role="alert">{{ auth.error }}</p>

      <n-button
        type="primary"
        size="large"
        block
        :disabled="!canSubmit"
        :loading="auth.submitting"
        attr-type="submit"
      >
        {{ isRegister ? "注册并登录" : "登录" }}
      </n-button>

      <p class="login__hint">
        登录使用邮箱验证码，无需密码。首次使用请在「激活码注册」中填写站长发放的激活码。
      </p>
    </form>

    <div v-if="auth.booting" class="login__boot">
      <n-spin :size="20" />
    </div>
  </div>
</template>

<style scoped>
.login {
  position: relative;
  min-height: 100%;
  display: grid;
  place-items: center;
  padding: var(--sp-5);
  background:
    radial-gradient(
      1200px 600px at 50% -10%,
      var(--c-accent-soft),
      transparent 60%
    ),
    var(--c-bg);
}

.login__theme {
  position: absolute;
  top: var(--sp-4);
  right: var(--sp-4);
  width: 34px;
  height: 34px;
  display: grid;
  place-items: center;
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  cursor: pointer;
  font-size: var(--fs-base);
  box-shadow: var(--shadow-1);
}

.login__theme:hover {
  border-color: var(--c-accent);
  color: var(--c-text);
}

.login__card {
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

.login__brand {
  text-align: center;
  margin-bottom: var(--sp-2);
}

.login__logo {
  width: 64px;
  height: 64px;
  border-radius: 50%;
  object-fit: cover;
  display: block;
  margin: 0 auto;
  box-shadow: var(--shadow-1);
}

.login__title {
  margin: var(--sp-3) 0 2px;
  font-size: var(--fs-xl);
  font-weight: 680;
  letter-spacing: -0.01em;
}

.login__positioning {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.login__slogan {
  margin: var(--sp-1) 0 0;
  font-size: var(--fs-sm);
  font-weight: 600;
  letter-spacing: 0.08em;
  color: var(--c-accent);
}

.login__tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--sp-1);
  padding: var(--sp-1);
  background: var(--c-bg-sunken);
  border-radius: var(--r-md);
}

.login__tab {
  border: 0;
  background: none;
  padding: 7px 0;
  border-radius: var(--r-sm);
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.login__tab--active {
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.login__field {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.login__label {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  font-weight: 550;
}

.login__code-row {
  display: flex;
  gap: var(--sp-2);
}

.login__code-row :deep(.n-input) {
  flex: 1;
  min-width: 0;
}

.login__code-row :deep(.n-button) {
  flex: none;
  white-space: nowrap;
}

.login__dev {
  margin: 0;
  padding: var(--sp-3);
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  background: var(--c-bg-sunken);
  border: 1px dashed var(--c-border-strong);
  border-radius: var(--r-md);
}

.login__dev code {
  user-select: all;
  font-weight: 650;
  color: var(--c-accent);
  letter-spacing: 0.06em;
}

.login__error {
  margin: 0;
  padding: var(--sp-3);
  font-size: var(--fs-sm);
  color: var(--c-danger);
  background: color-mix(in srgb, var(--c-danger) 9%, transparent);
  border: 1px solid color-mix(in srgb, var(--c-danger) 28%, transparent);
  border-radius: var(--r-md);
}

.login__hint {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.7;
  color: var(--c-text-faint);
  text-align: center;
}

.login__notice {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4);
  background: color-mix(in srgb, var(--c-accent) 7%, transparent);
  border: 1px solid color-mix(in srgb, var(--c-accent) 22%, transparent);
  border-radius: var(--r-md);
}

.login__notice-title {
  margin: 0;
  font-size: var(--fs-sm);
  font-weight: 650;
  color: var(--c-accent);
}

.login__notice-body {
  margin: 0;
  font-size: var(--fs-sm);
  line-height: 1.7;
  color: var(--c-text-muted);
  white-space: pre-wrap;
}

.login__notice-link {
  align-self: flex-start;
  font-size: var(--fs-sm);
  color: var(--c-accent);
  text-decoration: none;
}

.login__notice-link:hover {
  text-decoration: underline;
}

.login__buy {
  display: block;
  padding: var(--sp-3);
  text-align: center;
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--c-text);
  text-decoration: none;
  background: color-mix(in srgb, var(--c-warning) 14%, transparent);
  border: 1px solid color-mix(in srgb, var(--c-warning) 40%, transparent);
  border-radius: var(--r-md);
}

.login__buy:hover {
  background: color-mix(in srgb, var(--c-warning) 22%, transparent);
}

/* The hupijiao entry is the primary action, so it reads in the accent colour
   rather than the warning tone used by the (now-hidden) afdian link. It is a
   <button> that navigates via the router, hence cursor/width/font that an <a>
   would inherit for free. */
.login__buy--primary {
  width: 100%;
  cursor: pointer;
  font-family: inherit;
  color: #fff;
  background: var(--c-accent, var(--c-primary, #18a058));
  border: 1px solid transparent;
}

.login__buy--primary:hover {
  background: color-mix(in srgb, var(--c-accent, var(--c-primary, #18a058)) 88%, #000);
}

.login__lookup {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.login__lookup-toggle {
  border: 0;
  background: none;
  padding: 0;
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  text-align: center;
}

.login__lookup-toggle:hover {
  color: var(--c-accent);
}

.login__lookup-panel {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-3);
  background: var(--c-bg-sunken);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
}

.login__lookup-note {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.7;
  color: var(--c-text-faint);
}

.login__codes {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.login__code-item {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  background: var(--c-bg-elev);
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
}

.login__code-value {
  flex: 1;
  min-width: 120px;
  user-select: all;
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-sm);
  font-weight: 650;
  color: var(--c-accent);
  letter-spacing: 0.04em;
}

.login__code-meta {
  width: 100%;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.login__lookup-retry {
  align-self: flex-end;
}

.login__boot {
  position: fixed;
  inset: 0;
  display: grid;
  place-items: center;
  background: color-mix(in srgb, var(--c-bg) 70%, transparent);
  z-index: var(--z-overlay);
}
</style>
