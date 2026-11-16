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
import PurchaseFlow from "@/components/auth/PurchaseFlow.vue";
import { FEEDBACK_EMAIL } from "@/constants/site";
import { refreshCaptcha, runWithCaptcha, setupCaptcha } from "@/composables/useAliyunCaptcha";
import { useAuthStore } from "@/stores/auth";
import { useSiteStore } from "@/stores/site";
import { useUiStore } from "@/stores/ui";

const auth = useAuthStore();
const site = useSiteStore();
const ui = useUiStore();
const router = useRouter();
const route = useRoute();
const message = useMessage();

/**
 * 登录页固定深色。
 *
 * 星空背景在浅色底上几乎看不见（星点是亮的），所以这一页不参与主题切换，
 * 进来就置为深色。离开登录页后顶栏的切换照常工作 —— 这里只是把**进入时的**
 * 呈现定为深色，不锁死全局偏好。
 */
/** 记住上次登录用的邮箱，仅用于自动填充输入框（不是保存凭证，更不是密码）。 */
const LAST_EMAIL_KEY = "kbsite.last_email";

/** 购买浮窗开关。 */
const purchaseOpen = ref(false);

function openPurchase(): void {
  purchaseOpen.value = true;
}

/**
 * 付款成功拿到码：填进注册输入框并切到注册页。
 *
 * 切模式而不是只填值：用户可能是在登录页点开的购买，付完当然要去注册。
 */
function onCodeAcquired(codeValue: string): void {
  activationCode.value = codeValue;
  if (mode.value !== "register") {
    switchMode("register");
    activationCode.value = codeValue;
  }
  showToast("激活码已填入，请获取验证码完成注册");
}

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
  ui.setThemeForLogin();
  // Drive the A1 resend countdown once per second.
  resendTimer = setInterval(() => auth.tickResend(), 1000);
  // Load the public config for the board and the afdian entry point. Failure is
  // non-fatal: the page keeps its static brand and simply shows no board.
  void site.load().then(() => {
    // 尽早初始化：官方要求脚本加载与验证请求间隔大于 2 秒，以便采集完整的
    // 环境信息并预载图片资源。放在配置读回之后，因为需要场景 ID 与身份标。
    void setupCaptcha(captchaOpts.value, requestCode);
  });
  // 回填上次用过的邮箱。只填输入框，不自动发码、不自动登录。
  try {
    const last = localStorage.getItem(LAST_EMAIL_KEY);
    if (last && !email.value) email.value = last;
  } catch {
    // 读不到就留空，用户自己输。
  }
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
  if (toastTimer) clearTimeout(toastTimer);
});

/**
 * 切换方向：登录在左、注册在右，据此决定新面板从哪侧滑入。
 *
 * 存方向而不是只存 mode：Vue 的 <transition> 需要知道「往哪个方向走」才能
 * 选对进离场曲线，否则来回切换都是同一个方向，看着像闪变而不是滑动。
 */
const slideDir = ref<"to-register" | "to-login">("to-register");

function switchMode(next: Mode): void {
  if (next === mode.value) return;
  slideDir.value = next === "register" ? "to-register" : "to-login";
  mode.value = next;
  code.value = "";
  devCode.value = null;
  auth.error = null;
}

/**
 * 底部浮窗提示。
 *
 * 用自绘浮窗而不是 naive 的 message：规格要求提示出现在**页面下方**并停留
 * 足够久让用户去翻邮箱，而 message 默认从顶部弹出、3 秒即消失。
 */
const toast = ref<string | null>(null);
let toastTimer: ReturnType<typeof setTimeout> | null = null;

function showToast(text: string, ms = 6000): void {
  toast.value = text;
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toast.value = null;
  }, ms);
}

/**
 * 发送验证码。
 *
 * 开启人机验证时，真正的发送由阿里云 SDK 在用户通过滑块后回调触发
 * （见 useAliyunCaptcha 的说明）；这里的 verifyParam 就是那次回调带来的。
 * 未开启时 verifyParam 为空串，流程与接入前完全一致。
 */
async function requestCode(verifyParam = ""): Promise<{ captchaResult: boolean; bizResult: boolean }> {
  if (!emailValid.value || sending.value) {
    return { captchaResult: true, bizResult: false };
  }
  sending.value = true;
  try {
    const addr = email.value.trim();
    const returned = await auth.requestCode(addr, mode.value, verifyParam);
    devCode.value = returned;
    // 只记住邮箱地址，用于下次自动填充。**不是保存登录凭证，更不是密码**。
    try {
      localStorage.setItem(LAST_EMAIL_KEY, addr);
    } catch {
      // 隐私模式下写不进去也无妨，自动填充只是便利。
    }
    if (returned) {
      showToast(`开发模式：验证码 ${returned}（已自动填入）`);
      code.value = returned;
    } else {
      showToast("验证码已发送，请注意查收收件箱和垃圾箱");
    }
    return { captchaResult: true, bizResult: true };
  } catch {
    const msg = auth.error ?? "验证码发送失败，请稍后重试";
    showToast(msg);
    // 后端明确要求重新验证时，告诉 SDK 这次不算通过，它会换一道题。
    const needsCaptcha = auth.errorCode === 40119;
    if (needsCaptcha) refreshCaptcha();
    return { captchaResult: !needsCaptcha, bizResult: false };
  } finally {
    sending.value = false;
  }
}

/** 验证码场景配置，来自公开站点配置。未开通时 enabled 为 false。 */
const captchaOpts = computed(() => ({
  enabled: Boolean(site.config?.captcha_enabled),
  sceneId: String(site.config?.captcha_scene_id ?? ""),
  prefix: String(site.config?.captcha_prefix ?? ""),
  region: String(site.config?.captcha_region ?? "cn"),
  button: "#login-send-code",
  element: "#login-captcha-element",
}));

/**
 * 按钮点击入口。
 *
 * 开启验证时把动作交给 SDK 接管（它会在验证通过后回调 requestCode）；
 * 关闭时直接发送。两条路径都不会重复发码。
 */
async function onSendClick(): Promise<void> {
  await runWithCaptcha(captchaOpts.value, requestCode);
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
    <!-- Galaxy 星空背景（参照 reactbits 的 galaxy 背景）。
         纯 CSS 多层星点 + 缓慢漂移，不引第三方库、不用 canvas：
         登录页是第一屏，多一个 JS 动画库就多一份首屏负担，而星点用
         radial-gradient 平铺即可得到同等观感，且天然尊重减少动效设置。 -->
    <div class="login__galaxy" aria-hidden="true">
      <span class="login__stars login__stars--far" />
      <span class="login__stars login__stars--mid" />
      <span class="login__stars login__stars--near" />
      <span class="login__nebula" />
    </div>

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
        开通会员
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
        前往爱发电购买激活码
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
        <!-- 滑动指示条：一个实体在两个标签间平移，比各自闪变背景更有方向感。 -->
        <span
          class="login__tab-glide"
          :class="{ 'login__tab-glide--right': isRegister }"
          aria-hidden="true"
        />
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
            id="login-send-code"
            size="large"
            secondary
            :disabled="!emailValid || sending || auth.resendAfter > 0"
            :loading="sending"
            @click="onSendClick"
          >
            {{ auth.resendAfter > 0 ? `${auth.resendAfter}s` : "获取验证码" }}
          </n-button>
        </div>
      </label>

      <!-- 阿里云验证码的渲染容器。未开启时脚本不加载，这里始终是空元素。 -->
      <div id="login-captcha-element" />

      <transition :name="`login-slide-${slideDir}`" mode="out-in">
        <div v-if="isRegister" key="register" class="login__field-group">
          <label class="login__field">
            <span class="login__label">
              激活码
              <button
                type="button"
                class="login__buy-link"
                data-test="open-purchase"
                @click="openPurchase"
              >
                没有激活码？点此购买
              </button>
            </span>
            <n-input
              v-model:value="activationCode"
              placeholder="站长发放的激活码，如 KB-XXXX-XXXX-XXXX-XXXX"
              size="large"
              autocomplete="off"
            />
          </label>
        </div>
        <div v-else key="login" class="login__field-group login__field-group--empty" />
      </transition>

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

      <footer class="login__footer">
        问题反馈邮箱：<a class="login__feedback" :href="`mailto:${FEEDBACK_EMAIL}`">{{
          FEEDBACK_EMAIL
        }}</a>
      </footer>
    </form>

    <!-- 底部浮窗：发码结果提示。固定在页面下方，停留 6 秒够用户去翻邮箱。 -->
    <transition name="login-toast">
      <div v-if="toast" class="login__toast" role="status" data-test="login-toast">
        {{ toast }}
      </div>
    </transition>

    <PurchaseFlow
      v-model:open="purchaseOpen"
      :email="email"
      @acquired="onCodeAcquired"
    />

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
  overflow: hidden;
  /* 深空底色。登录页固定深色，所以这里用确定的深色值而不是主题变量：
     星空的星点是亮的，浅色底上会整片消失。 */
  background: radial-gradient(120% 90% at 50% 0%, #131a2e 0%, #080b14 55%, #05070d 100%);
}

/* ---- Galaxy 星空 -------------------------------------------------------
   三层星点以不同速度缓慢平移，形成视差。用 radial-gradient 平铺而不是
   canvas/第三方库：登录页是第一屏，省一份 JS 与一份运行时开销。 */
.login__galaxy {
  position: absolute;
  inset: 0;
  pointer-events: none;
  overflow: hidden;
}

.login__stars {
  position: absolute;
  inset: -50% -50% -50% -50%;
  background-repeat: repeat;
  opacity: 0.9;
}

.login__stars--far {
  background-image:
    radial-gradient(1px 1px at 20px 30px, rgba(255, 255, 255, 0.7), transparent),
    radial-gradient(1px 1px at 90px 120px, rgba(255, 255, 255, 0.5), transparent),
    radial-gradient(1px 1px at 160px 60px, rgba(255, 255, 255, 0.6), transparent),
    radial-gradient(1px 1px at 230px 180px, rgba(255, 255, 255, 0.45), transparent);
  background-size: 260px 220px;
  animation: login-drift 160s linear infinite;
}

.login__stars--mid {
  background-image:
    radial-gradient(1.6px 1.6px at 50px 80px, rgba(190, 215, 255, 0.85), transparent),
    radial-gradient(1.4px 1.4px at 200px 40px, rgba(255, 240, 220, 0.7), transparent),
    radial-gradient(1.5px 1.5px at 130px 200px, rgba(210, 225, 255, 0.75), transparent);
  background-size: 340px 300px;
  animation: login-drift 110s linear infinite reverse;
}

.login__stars--near {
  background-image:
    radial-gradient(2.2px 2.2px at 80px 150px, rgba(255, 255, 255, 0.95), transparent),
    radial-gradient(2px 2px at 300px 90px, rgba(170, 200, 255, 0.9), transparent);
  background-size: 420px 380px;
  animation:
    login-drift 75s linear infinite,
    login-twinkle 5.5s ease-in-out infinite;
}

/* 星云：两团低饱和光晕，给星空一点层次而不是纯黑加白点。 */
.login__nebula {
  position: absolute;
  inset: 0;
  background:
    radial-gradient(45% 35% at 22% 28%, rgba(88, 120, 255, 0.18), transparent 70%),
    radial-gradient(40% 32% at 78% 68%, rgba(150, 90, 255, 0.14), transparent 70%);
  animation: login-nebula 24s ease-in-out infinite alternate;
}

@keyframes login-drift {
  from { transform: translate3d(0, 0, 0); }
  to { transform: translate3d(-260px, -220px, 0); }
}

@keyframes login-twinkle {
  0%, 100% { opacity: 0.55; }
  50% { opacity: 1; }
}

@keyframes login-nebula {
  from { opacity: 0.7; transform: scale(1); }
  to { opacity: 1; transform: scale(1.06); }
}

/* 卡片浮在星空之上，用半透明玻璃质感而不是实心底，让背景透出来。 */
.login__card {
  position: relative;
  z-index: 1;
  background: color-mix(in srgb, var(--c-bg-elev) 82%, transparent);
  backdrop-filter: blur(14px) saturate(1.1);
  border-color: rgba(255, 255, 255, 0.1);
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
  position: relative;
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--sp-1);
  padding: var(--sp-1);
  background: var(--c-bg-sunken);
  border-radius: var(--r-md);
}

/* 滑动指示条：宽度占一半减去内边距，靠 translateX 在两个位置间平移。
   用百分比而不是量 DOM：两个标签等宽，百分比天然对齐且随窗口自适应。 */
.login__tab-glide {
  position: absolute;
  top: var(--sp-1);
  left: var(--sp-1);
  width: calc(50% - var(--sp-1) - 2px);
  height: calc(100% - var(--sp-1) * 2);
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-1);
  transition: transform 420ms cubic-bezier(0.34, 1.06, 0.4, 1);
  z-index: 0;
}

.login__tab-glide--right {
  transform: translateX(calc(100% + var(--sp-1) + 2px));
}

.login__tab {
  position: relative;
  z-index: 1;
  border: 0;
  background: none;
  padding: 7px 0;
  border-radius: var(--r-sm);
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  transition: color 260ms ease;
}

.login__tab--active {
  color: var(--c-text);
  font-weight: 600;
}

/* 注册字段区的进出场：往注册走时新内容从右滑入，回登录时反向。 */
.login-slide-to-register-enter-active,
.login-slide-to-login-enter-active {
  transition:
    opacity 300ms ease,
    transform 380ms cubic-bezier(0.22, 1, 0.36, 1);
}

.login-slide-to-register-leave-active,
.login-slide-to-login-leave-active {
  transition: opacity 180ms ease, transform 220ms ease;
}

.login-slide-to-register-enter-from {
  opacity: 0;
  transform: translateX(26px);
}

.login-slide-to-register-leave-to {
  opacity: 0;
  transform: translateX(-18px);
}

.login-slide-to-login-enter-from {
  opacity: 0;
  transform: translateX(-26px);
}

.login-slide-to-login-leave-to {
  opacity: 0;
  transform: translateX(18px);
}

.login__field-group {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

/* 登录态下这块是空的，但保留一个极小的占位高度，避免切换时卡片高度突变。 */
.login__field-group--empty {
  min-height: 0;
}

.login__buy-link {
  float: right;
  border: 0;
  background: none;
  padding: 0;
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--c-accent);
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 3px;
}

.login__buy-link:hover {
  opacity: 0.8;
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

/* ---- 页脚反馈邮箱 ---- */
.login__footer {
  margin-top: var(--sp-2);
  padding-top: var(--sp-3);
  border-top: 1px solid var(--c-border);
  text-align: center;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.login__feedback {
  color: var(--c-accent);
  text-decoration: none;
}

.login__feedback:hover {
  text-decoration: underline;
}

/* ---- 底部浮窗 ----
   固定在视口下方而不是卡片内：用户视线在表单上，提示从下方升起不遮挡输入。 */
.login__toast {
  position: fixed;
  left: 50%;
  bottom: var(--sp-6);
  transform: translateX(-50%);
  z-index: 300;
  max-width: min(92vw, 460px);
  padding: var(--sp-3) var(--sp-5);
  border-radius: 999px;
  background: color-mix(in srgb, var(--c-bg-elev) 94%, transparent);
  border: 1px solid color-mix(in srgb, var(--c-accent) 32%, var(--c-border));
  box-shadow: 0 14px 40px -14px rgba(0, 0, 0, 0.65);
  backdrop-filter: blur(10px);
  color: var(--c-text);
  font-size: var(--fs-sm);
  text-align: center;
}

.login-toast-enter-active {
  transition:
    opacity 280ms ease,
    transform 420ms cubic-bezier(0.22, 1, 0.36, 1);
}

.login-toast-leave-active {
  transition: opacity 240ms ease, transform 280ms ease;
}

.login-toast-enter-from {
  opacity: 0;
  transform: translate(-50%, 22px);
}

.login-toast-leave-to {
  opacity: 0;
  transform: translate(-50%, 14px);
}

@media (prefers-reduced-motion: reduce) {
  .login__stars,
  .login__nebula {
    animation: none;
  }
  .login__tab-glide,
  .login-slide-to-register-enter-active,
  .login-slide-to-register-leave-active,
  .login-slide-to-login-enter-active,
  .login-slide-to-login-leave-active,
  .login-toast-enter-active,
  .login-toast-leave-active {
    transition-duration: 1ms;
  }
  .login-slide-to-register-enter-from,
  .login-slide-to-register-leave-to,
  .login-slide-to-login-enter-from,
  .login-slide-to-login-leave-to {
    transform: none;
  }
}
</style>
