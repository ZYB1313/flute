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
import { ErrCode, toApiError } from "@/api/client";
import PurchaseFlow from "@/components/auth/PurchaseFlow.vue";
import LightfallBackground from "@/components/common/LightfallBackground.vue";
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

type Mode = "login" | "register" | "trial";

const mode = ref<Mode>("login");
const email = ref("");
const code = ref("");
const activationCode = ref("");
/** Optional referral code (v1.5). Blank is fine; unknown codes are ignored server-side. */
const inviteCode = ref("");
/** 「邀请说明」面板开关，默认收起，点按钮展开。 */
const inviteInfoOpen = ref(false);
function toggleInviteInfo(): void {
  inviteInfoOpen.value = !inviteInfoOpen.value;
}
/** 邀请规则数字来自公开配置（与后端发放同源），缺省回退默认值。 */
const inviteRules = computed(() => {
  const c = site.config;
  const per = c?.invite_invitee_credits ?? 2000;
  const inviter = c?.invite_inviter_credits ?? 2000;
  const cap = c?.invite_inviter_cap_credits ?? 20000;
  return {
    per,
    inviter,
    cap,
    perPages: Math.round(per / 10),
    inviterPages: Math.round(inviter / 10),
    capPages: Math.round(cap / 10),
  };
});
/** Populated only in dev mail mode, to save opening an inbox while developing. */
const devCode = ref<string | null>(null);
const sending = ref(false);

/** Where to land after a successful sign-in. */
const redirectTo = computed<string>(() => {
  const raw = route.query.redirect;
  // 根路径已是官网宣传页（nginx 接管），登录默认落点为应用首页 /app。
  return typeof raw === "string" && raw.startsWith("/") ? raw : "/app";
});

const isRegister = computed(() => mode.value === "register");
const isTrial = computed(() => mode.value === "trial");
/** v1.9：试用 Tab 是否渲染（公开配置总开关，默认开）。 */
const trialEnabled = computed(() => site.config?.trial_enabled !== false);
const trialDays = computed(() => site.config?.trial_days ?? 7);
/** 三 Tab 的滑动指示条位置索引。 */
const tabIndex = computed(() => (mode.value === "login" ? 0 : mode.value === "trial" ? 1 : 2));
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
 * points are hidden now that the own-QR channel is the live one — but flipping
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
/** Whether the own-QR purchase flow is switched on, for its buy button. */
const manualPayEnabled = computed(() => Boolean(site.config?.manual_pay_enabled));

// ---------------------------------------------------------------------------
// buyer self-service code lookup
// ---------------------------------------------------------------------------

// 1.1: collapsed by default. The lookup is a secondary affordance — a buyer who
// needs it clicks the toggle; everyone else sees the sign-in form first.
const lookupOpen = ref(false);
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
  // 邮箱输入框默认必须为空（本地与线上一致）：不回填任何历史邮箱，
  // 避免共享设备暴露上一个使用者的邮箱、或误向旧地址发码。
  // 邀请链接（?invite=CODE）：预填可选邀请码并切到注册，减少流失。
  const inv = route.query.invite;
  if (typeof inv === "string" && inv.trim()) {
    inviteCode.value = inv.trim().toUpperCase();
    switchMode("register");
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

function switchMode(next: Mode): void {
  if (next === mode.value) return;
  mode.value = next;
  code.value = "";
  devCode.value = null;
  auth.error = null;
}

/**
 * 模式区高度衔接（1.2.1 需求2）。
 *
 * 0fr↔1fr 只覆盖「登录↔展开」的开合；试用↔注册两者都展开，行高随内容瞬时跳变。
 * 这里在交叉淡化的进出场钩子里量出新内容的真实高度，把外层行高写成像素值，
 * 让 grid-template-rows 在「旧高度↔新高度」之间连续过渡（像素↔像素可插值）。
 * 量不到高度（无布局环境）时回退类名驱动的 0fr/1fr，行为与旧版一致。
 */
const modeInner = ref<HTMLElement | null>(null);
const modeHeight = ref<number | null>(null);
const modeStyle = computed(() =>
  modeHeight.value !== null && (isRegister.value || isTrial.value)
    ? { gridTemplateRows: `${modeHeight.value}px` }
    : undefined,
);

function onModeEnter(el: Element): void {
  // enter 钩子在元素插入后触发，此时才量得到真实高度（before-enter 尚未入 DOM）。
  const h = (el as HTMLElement).getBoundingClientRect().height;
  if (h > 0) modeHeight.value = h;
}

function onModeBeforeLeave(): void {
  // 收起（回登录）时撤掉像素行高，让 0px 接管过渡；试用↔注册互切不撤。
  if (!isRegister.value && !isTrial.value) modeHeight.value = null;
}

function remeasureMode(): void {
  if (!isRegister.value && !isTrial.value) return;
  const inner = modeInner.value;
  // 叠放淡化期间 scrollHeight 取两者较大值，离场结束后复量得到精确高度。
  if (inner && inner.scrollHeight > 0) modeHeight.value = inner.scrollHeight;
}

onMounted(() => window.addEventListener("resize", remeasureMode));
onBeforeUnmount(() => window.removeEventListener("resize", remeasureMode));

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
    if (returned) {
      // 本地 dev 模式直接回码：保留自动填入的便利，但送达说明同样展示，
      // 与真实发信路径同一口径。
      code.value = returned;
    }
    // 这是一句需要读清的致歉说明，停留 10 秒而不是默认 6 秒。
    showToast("因技术原因，邮件送达速度较慢，敬请理解", 10000);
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
    if (isTrial.value) {
      // v1.9：免激活码试用注册，验证码通过即建号并开始试用。
      await auth.registerTrial(email.value.trim(), code.value.trim(), inviteCode.value.trim());
      message.success("试用已开通");
    } else if (isRegister.value) {
      await auth.registerWithCode(
        email.value.trim(),
        code.value.trim(),
        activationCode.value.trim(),
        inviteCode.value.trim(),
      );
      message.success("注册成功");
    } else {
      await auth.loginWithCode(email.value.trim(), code.value.trim());
      message.success("登录成功");
    }
    await router.replace(redirectTo.value);
  } catch {
    // 1.2.1 需求3：邮箱已注册（40115）不是失败终点——切回登录并保留邮箱，
    // 用户只需重新获取登录验证码；switchMode 会清掉注册用途的旧码。
    if ((isTrial.value || isRegister.value) && auth.errorCode === ErrCode.EMAIL_ALREADY_REGISTERED) {
      switchMode("login");
      showToast("该邮箱已注册，已为你切换到登录，请获取验证码登录");
    } else {
      message.error(auth.error ?? "登录失败");
    }
  }
}
</script>

<template>
  <div class="login">
    <!-- Lightfall 光流背景（用户提供的 WebGL 源码移植，见 useLightfall.ts）。
         DPR 封顶 1.25、30fps、页签隐藏暂停；WebGL 不可用时组件内部回退 CSS 星空。 -->
    <LightfallBackground />

    <div class="login__shell">
      <aside class="login__hero">
      <div class="login__brand">
        <img class="login__logo" src="/flute-icon-dark.png" alt="Flute" />
        <h1 class="login__title">{{ siteName }}</h1>
        <p class="login__positioning">面向大学生的学习知识库</p>
        <p class="login__slogan">让知识被看见</p>
      </div>

      <!-- V2.0.4：产品亮点与官网「核心功能」对齐（四条卖点）。 -->
      <ul class="login__features">
        <li>资料一键入库 · 教材讲义导入即成知识库</li>
        <li>费曼对话树 · 答错处长出可点击的追问分叉</li>
        <li>AI 大题陪写 · 关键步自己写，演算 AI 代写</li>
        <li>改错题训练 · 在错误解法里找茬，补上薄弱点</li>
      </ul>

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

      <!-- Purchase entry point. The own-QR channel is the live one: shown when
           the operator switched it on. Sits above the sign-in form because a
           first-time visitor's next step is to buy, not to log in. -->
      <button
        v-if="manualPayEnabled"
        type="button"
        class="login__buy login__buy--primary"
        @click="router.push({ name: 'purchase' })"
      >
        开通会员
      </button>

      <!-- Sales entry point: shown only when the operator switched the afdian
           channel on AND set a home URL AND re-enabled its entry points
           (afdian_entry_visible, off by default now that the own-QR channel is live). -->
      <a
        v-if="afdianUrl"
        class="login__buy"
        :href="afdianUrl"
        target="_blank"
        rel="noopener noreferrer"
      >
        前往爱发电赞助激活码
      </a>

      <!-- Buyer self-service code lookup, placed at the TOP of the card on
           purpose: a buyer who just paid arrives here to read their code, and
           burying it under the sign-in form would send them hunting. COLLAPSED
           by default (1.1): the toggle keeps it one click away without pushing
           the sign-in form down for every other visitor.
           Gated on afdianEntryVisible: these are afdian-channel codes looked up
           by the email used on an afdian order, so the panel is hidden together
           with the rest of the afdian entry points. Own-QR buyers need no
           lookup — paying binds the licence to their email and they sign in. -->
      <div v-if="afdianEntryVisible" class="login__lookup">
        <button type="button" class="login__lookup-toggle" @click="toggleLookup">
          {{ lookupOpen ? "收起激活码查询 ▲" : "已赞助？点此查询激活码 ▼" }}
        </button>

        <div v-if="lookupOpen" class="login__lookup-panel">
          <p class="login__lookup-note">
            输入你在爱发电赞助时填写的邮箱，查询自动发放的激活码。若刚完成赞助还没显示，请点「刷新重试」或稍后再来。
          </p>

          <div class="login__code-row">
            <n-input
              v-model:value="lookupEmail"
              type="text"
              inputmode="email"
              placeholder="赞助时填写的邮箱"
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
      </aside>

      <form class="login__card" @submit.prevent="submit">
      <div class="login__tabs" :class="{ 'login__tabs--three': trialEnabled }" role="tablist">
        <!-- 滑动指示条：一个实体在标签间平移，比各自闪变背景更有方向感。
             v1.9 三 Tab（登录/免费试用/注册），位置由 tabIndex 驱动。 -->
        <span
          class="login__tab-glide"
          :style="{ transform: `translateX(calc(${tabIndex} * (100% + var(--sp-1) + 2px)))` }"
          aria-hidden="true"
        />
        <button
          type="button"
          role="tab"
          :aria-selected="mode === 'login'"
          class="login__tab"
          :class="{ 'login__tab--active': mode === 'login' }"
          @click="switchMode('login')"
        >
          登录
        </button>
        <button
          v-if="trialEnabled"
          type="button"
          role="tab"
          :aria-selected="isTrial"
          class="login__tab"
          :class="{ 'login__tab--active': isTrial }"
          data-test="tab-trial"
          @click="switchMode('trial')"
        >
          {{ trialDays }} 天免费试用
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="isRegister"
          class="login__tab"
          :class="{ 'login__tab--active': isRegister }"
          @click="switchMode('register')"
        >
          注册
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

      <!-- 高度平滑容器：grid-rows 0fr↔1fr 过渡，切换时卡片高度连续变化不跳变。
           v1.9：试用态也展开（只露邀请码可选字段，不消耗激活码、不弹购买须知）。 -->
      <div
        class="login__mode"
        :class="{ 'login__mode--open': isRegister || isTrial }"
        :style="modeStyle"
      >
        <div ref="modeInner" class="login__mode-inner">
      <transition
        name="login-fade"
        appear
        @enter="onModeEnter"
        @before-leave="onModeBeforeLeave"
        @after-leave="remeasureMode"
      >
        <div v-if="isTrial" key="trial" class="login__field-group">
          <p class="login__trial-note" data-test="trial-note">
            注册即开始 {{ trialDays }} 天免费试用：官方知识库阅读/搜索/图谱、AI 问答/命题/费曼、
            画线批注/收藏/错题/学习地图全开；自建库为激活专属。试用无需激活码。
          </p>
          <label class="login__field">
            <span class="login__label">邀请码（可选）</span>
            <n-input
              v-model:value="inviteCode"
              placeholder="好友的邀请码，填了双方得 Credits"
              size="large"
              autocomplete="off"
              maxlength="16"
            />
          </label>
        </div>
        <div v-else-if="isRegister" key="register" class="login__field-group">
          <label class="login__field">
            <span class="login__label">
              激活码
              <button
                type="button"
                class="login__buy-link"
                data-test="open-purchase"
                @click="openPurchase"
              >
                没有激活码？点此赞助
              </button>
            </span>
            <n-input
              v-model:value="activationCode"
              placeholder="站长发放的激活码，如 KB-XXXX-XXXX-XXXX-XXXX"
              size="large"
              autocomplete="off"
            />
          </label>
          <label class="login__field">
            <span class="login__label">
              邀请码（可选）
              <button
                type="button"
                class="login__invite-info-btn"
                data-test="invite-info"
                :aria-expanded="inviteInfoOpen"
                @click="toggleInviteInfo"
              >
                邀请说明
              </button>
            </span>
            <n-input
              v-model:value="inviteCode"
              placeholder="好友的邀请码，填了双方得 Credits"
              size="large"
              autocomplete="off"
              maxlength="16"
            />
          </label>
        </div>
      </transition>
        </div>
      </div>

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
        {{ isTrial ? "开始免费试用" : isRegister ? "注册并登录" : "登录" }}
      </n-button>

      <p class="login__hint">
        登录使用邮箱验证码，无需密码。新用户可点「{{ trialDays }} 天免费试用」直接注册试用；已有激活码请在「注册」中填写。
      </p>

      <footer class="login__footer">
        问题反馈邮箱：<a class="login__feedback" :href="`mailto:${FEEDBACK_EMAIL}`">{{
          FEEDBACK_EMAIL
        }}</a>
      </footer>
      </form>
    </div>

    <!-- 邀请说明浮窗：Teleport 到 body，固定定位，不占登录页布局高度。 -->
    <Teleport to="body">
      <transition name="login-invite">
        <div
          v-if="inviteInfoOpen"
          class="login__invite-overlay"
          data-test="invite-overlay"
          @click.self="toggleInviteInfo"
        >
          <div class="login__invite-modal" role="dialog" aria-label="邀请规则">
            <h3 class="login__invite-rules-title">邀请规则</h3>
            <ul class="login__invite-rules-list">
              <li>注册时填写好友邀请码（可选），注册成功你得 {{ inviteRules.per }} Credits（约 {{ inviteRules.perPages }} 页）。</li>
              <li>你完成首次成功解析后，邀请人再得 {{ inviteRules.inviter }} Credits（约 {{ inviteRules.inviterPages }} 页）。</li>
              <li>邀请人累计上限 {{ inviteRules.cap }} Credits（约 {{ inviteRules.capPages }} 页），防刷量。</li>
              <li>邀请码可反复使用；也可把带码链接发给好友，打开自动填入。</li>
              <li>Credits 可用于自建库解析、AI 生图与刷题 AI 出题；阅读 / 测验 / 费曼 / 图谱永久免费，不受影响。</li>
            </ul>
            <button type="button" class="login__invite-close" @click="toggleInviteInfo">
              知道了
            </button>
          </div>
        </div>
      </transition>
    </Teleport>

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
  height: 100%;
  display: grid;
  place-items: center;
  padding: var(--sp-3);
  /* 站主要求：严格单屏，禁止下拉滚动。内容靠压缩与媒体查询适配。 */
  overflow: hidden;
  /* 深空底色。登录页固定深色，所以这里用确定的深色值而不是主题变量：
     星空的星点是亮的，浅色底上会整片消失。 */
  background: radial-gradient(120% 90% at 50% 0%, #131a2e 0%, #080b14 55%, #05070d 100%);
}

/* 背景由 LightfallBackground.vue 自带样式（WebGL 光流 + CSS 星空回退）。 */

/* 双栏外壳：左品牌/购买/查询，右表单。整体限高保证单屏。 */
.login__shell {
  position: relative;
  z-index: 1;
  width: min(980px, 100%);
  display: grid;
  grid-template-columns: minmax(0, 5fr) minmax(0, 6fr);
  gap: var(--sp-6);
  align-items: center;
}

.login__hero {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  min-width: 0;
}

.login__features {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.login__features li {
  position: relative;
  padding: var(--sp-2) var(--sp-3);
  border-radius: 16px;
  background: rgba(255, 255, 255, 0.08);
  border: 1px solid rgba(255, 255, 255, 0.14);
  backdrop-filter: blur(12px) saturate(1.3);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.18);
}

.login__features li::before {
  content: "";
  position: absolute;
  left: var(--sp-3);
  top: 50%;
  transform: translateY(-50%);
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--c-accent);
}

.login__features li {
  padding-left: calc(var(--sp-3) + 14px);
}

/* iOS 液态玻璃：高模糊+饱和、半透明底、镜面高光描边、顶部光泽与外投影。 */
.login__card {
  position: relative;
  z-index: 1;
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-4);
  background: linear-gradient(
    160deg,
    rgba(255, 255, 255, 0.14) 0%,
    rgba(255, 255, 255, 0.06) 40%,
    rgba(255, 255, 255, 0.03) 100%
  );
  backdrop-filter: blur(28px) saturate(1.6);
  -webkit-backdrop-filter: blur(28px) saturate(1.6);
  border: 1px solid rgba(255, 255, 255, 0.22);
  border-radius: 26px;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.3),
    inset 0 -1px 0 rgba(255, 255, 255, 0.06),
    0 24px 60px -24px rgba(0, 0, 0, 0.6);
  overflow: hidden;
}

/* 顶部镜面光泽：一条斜向高光，模拟玻璃反射。 */
.login__card::before {
  content: "";
  position: absolute;
  inset: 0;
  pointer-events: none;
  background: linear-gradient(
    120deg,
    rgba(255, 255, 255, 0.16) 0%,
    rgba(255, 255, 255, 0) 32%
  );
  border-radius: inherit;
}

/* 输入控件统一玻璃化：半透明、细高光边、圆角胶囊感。 */
.login__card :deep(.n-input) {
  --n-border: 1px solid rgba(255, 255, 255, 0.18) !important;
  --n-border-hover: 1px solid rgba(255, 255, 255, 0.32) !important;
  --n-border-focus: 1px solid var(--c-accent) !important;
  --n-color: rgba(255, 255, 255, 0.08) !important;
  --n-color-focus: rgba(255, 255, 255, 0.12) !important;
  --n-border-radius: 14px !important;
  --n-text-color: var(--c-text) !important;
  backdrop-filter: blur(8px);
}

.login__card :deep(.n-button.n-button--secondary-type) {
  --n-color: rgba(255, 255, 255, 0.12) !important;
  --n-color-hover: rgba(255, 255, 255, 0.2) !important;
  --n-border: 1px solid rgba(255, 255, 255, 0.2) !important;
  --n-text-color: var(--c-text) !important;
  --n-border-radius: 14px !important;
}

/* tabs 容器玻璃化，滑动指示条为亮玻璃片。 */
.login__tabs {
  background: rgba(255, 255, 255, 0.08);
  border: 1px solid rgba(255, 255, 255, 0.12);
  backdrop-filter: blur(10px);
}

.login__tab-glide {
  background: rgba(255, 255, 255, 0.22);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.3), 0 4px 14px -6px rgba(0, 0, 0, 0.4);
}

.login__brand {
  text-align: left;
  margin-bottom: 0;
}

.login__logo {
  width: 56px;
  height: 56px;
  /* v2.2.1 新 logo：徽章 PNG 自带圆角与深色底，不再圆形裁切。 */
  border-radius: 12px;
  display: block;
  margin: 0;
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
  transition: transform 460ms cubic-bezier(0.3, 1.12, 0.35, 1);
  z-index: 0;
}

.login__tab-glide--right {
  transform: translateX(calc(100% + var(--sp-1) + 2px));
}

/* v1.9 三 Tab：等宽三列，指示条宽度按三分之一计。位置由内联 transform
   驱动（tabIndex），这里只改几何。试用关闭时回退两列旧布局。 */
.login__tabs--three {
  grid-template-columns: 1fr 1fr 1fr;
}
.login__tabs--three .login__tab-glide {
  width: calc(33.333% - var(--sp-1) - 2px);
}
.login__trial-note {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  line-height: 1.6;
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

/* 高度平滑容器：0fr↔1fr 让注册区展开/收起时卡片高度连续过渡，
   配合内层 overflow 裁切，避免内容在高度动画中溢出闪现。 */
.login__mode {
  display: grid;
  /* 0px 而非 0fr：与测量出的像素行高同类型才可连续插值（1.2.1 需求2）。 */
  grid-template-rows: 0px;
  transition: grid-template-rows 460ms cubic-bezier(0.25, 1, 0.35, 1);
}

.login__mode--open {
  grid-template-rows: 1fr;
}

.login__mode-inner {
  overflow: hidden;
  min-height: 0;
}

/* 液态交叉淡化：新旧内容叠放在同一格（grid-area 1/1），旧的同时淡出、
   新的淡入并极轻微缩放，配合外层高度连续过渡，观感是「内容溶解切换」而非滑入。 */
.login__mode-inner {
  display: grid;
  /* 顶对齐：叠放淡化时新旧内容各自保持自然高度，进场钩子才量得准。 */
  align-items: start;
}

.login__mode-inner > * {
  grid-area: 1 / 1;
}

.login-fade-enter-active {
  transition:
    opacity 360ms cubic-bezier(0.25, 1, 0.35, 1),
    transform 440ms cubic-bezier(0.25, 1, 0.35, 1);
}

.login-fade-leave-active {
  transition:
    opacity 240ms cubic-bezier(0.4, 0, 0.6, 1),
    transform 300ms cubic-bezier(0.4, 0, 0.6, 1);
  pointer-events: none;
}

.login-fade-enter-from {
  opacity: 0;
  transform: scale(0.985);
}

.login-fade-leave-to {
  opacity: 0;
  transform: scale(1.012);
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

/* 「邀请说明」小按钮：玻璃胶囊，与液态玻璃卡片同语言。 */
.login__invite-info-btn {
  float: right;
  margin-left: var(--sp-2);
  border: 1px solid rgba(255, 255, 255, 0.22);
  background: rgba(255, 255, 255, 0.12);
  backdrop-filter: blur(8px);
  padding: 1px 10px;
  border-radius: 999px;
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--c-text);
  cursor: pointer;
  transition: background 200ms ease;
}

.login__invite-info-btn:hover {
  background: rgba(255, 255, 255, 0.2);
}

/* 邀请说明浮窗：固定遮罩+居中玻璃面板，Teleport 到 body，不影响登录页高度。 */
.login__invite-overlay {
  position: fixed;
  inset: 0;
  z-index: 400;
  display: grid;
  place-items: center;
  padding: var(--sp-4);
  background: rgba(4, 6, 12, 0.55);
  backdrop-filter: blur(6px);
}

.login__invite-modal {
  width: min(420px, 100%);
  max-height: 80vh;
  overflow-y: auto;
  padding: var(--sp-5);
  border-radius: 22px;
  background: linear-gradient(160deg, rgba(30, 36, 54, 0.92), rgba(14, 18, 30, 0.92));
  border: 1px solid rgba(255, 255, 255, 0.22);
  backdrop-filter: blur(28px) saturate(1.6);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.25), 0 24px 60px -24px rgba(0, 0, 0, 0.7);
}

.login__invite-rules-title {
  margin: 0 0 var(--sp-3);
  font-size: var(--fs-base);
  font-weight: 650;
  color: var(--c-accent);
}

.login__invite-rules-list {
  margin: 0;
  padding-left: 1.1em;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
  line-height: 1.7;
  color: var(--c-text-muted);
}

.login__invite-close {
  margin-top: var(--sp-4);
  width: 100%;
  padding: var(--sp-2) 0;
  border: 1px solid rgba(255, 255, 255, 0.22);
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.14);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.login__invite-close:hover {
  background: rgba(255, 255, 255, 0.22);
}

/* 浮窗专用进出场：遮罩淡入 + 面板自下方缩放升起（iOS sheet 感），
   离场快速下沉淡出。整屏遮罩不做水平位移（旧误用 toast 曲线会整屏横移）。 */
.login-invite-enter-active {
  transition: opacity 280ms cubic-bezier(0.25, 1, 0.35, 1);
}

.login-invite-enter-active .login__invite-modal {
  transition:
    transform 420ms cubic-bezier(0.3, 1.18, 0.4, 1),
    opacity 260ms cubic-bezier(0.25, 1, 0.35, 1);
}

.login-invite-leave-active {
  transition: opacity 180ms ease;
}

.login-invite-leave-active .login__invite-modal {
  transition:
    transform 200ms cubic-bezier(0.4, 0, 1, 1),
    opacity 160ms ease;
}

.login-invite-enter-from,
.login-invite-leave-to {
  opacity: 0;
}

.login-invite-enter-from .login__invite-modal {
  opacity: 0;
  transform: translateY(26px) scale(0.94);
}

.login-invite-leave-to .login__invite-modal {
  opacity: 0;
  transform: translateY(12px) scale(0.97);
}

.login__field {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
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

/* The own-QR purchase entry is the primary action, so it reads in the accent colour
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

/* 窄屏（手机/老电脑小窗）回退单列：品牌在上、表单在下。
   V2.0.4：亮点与告示板不再整块隐藏——老窄屏上也要看得到卖点与公告，
   改用紧凑排版；视口实在放不下时由下方 max-height 规则开滚动兜底。 */
@media (max-width: 860px) {
  .login__shell {
    grid-template-columns: 1fr;
    gap: var(--sp-4);
    width: min(440px, 100%);
  }
  .login__features {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--sp-1);
    font-size: var(--fs-xs);
  }
  .login__features li {
    padding: var(--sp-1) var(--sp-2);
    padding-left: calc(var(--sp-2) + 12px);
    border-radius: 12px;
    line-height: 1.5;
  }
  .login__features li::before {
    left: var(--sp-2);
    width: 5px;
    height: 5px;
  }
  .login__notice {
    padding: var(--sp-2) var(--sp-3);
    gap: var(--sp-1);
  }
  .login__brand {
    text-align: center;
  }
  .login__logo {
    margin: 0 auto;
  }
}

/* 矮屏（横屏手机/小窗）压缩间距，尽量单屏。 */
@media (max-height: 760px) {
  .login__card {
    gap: var(--sp-1);
    padding: var(--sp-3);
  }
  .login__hero {
    gap: var(--sp-2);
  }
  .login__logo {
    width: 44px;
    height: 44px;
  }
  .login__hint,
  .login__footer,
  .login__slogan {
    display: none;
  }
  .login__card :deep(.n-input) {
    --n-height: 34px !important;
  }
}

/* 极矮视口：继续压缩，但亮点与告示板保留（V2.0.4：不再 display:none）。
   单屏优先；内容仍放不下时开纵向滚动兜底，保证任何屏幕上都能读到。 */
@media (max-height: 620px) {
  .login {
    overflow-y: auto;
    place-items: start center;
  }
  .login__shell {
    padding: var(--sp-2) 0;
  }
  .login__features {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--sp-1);
    font-size: var(--fs-xs);
  }
  .login__features li {
    padding: 2px var(--sp-2);
    padding-left: calc(var(--sp-2) + 12px);
    border-radius: 10px;
    line-height: 1.45;
  }
  .login__features li::before {
    left: var(--sp-2);
    width: 5px;
    height: 5px;
  }
  .login__notice {
    padding: var(--sp-2) var(--sp-3);
    gap: var(--sp-1);
  }
  .login__positioning {
    display: none;
  }
  .login__logo {
    width: 36px;
    height: 36px;
  }
  .login__title {
    font-size: var(--fs-lg);
    margin: var(--sp-1) 0 0;
  }
}

/* 窄屏单列：品牌收成一行，其余块紧凑保留（V2.0.4：公告/查询/定位不再隐藏）。 */
@media (max-width: 860px) {
  .login__brand {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    text-align: left;
  }
  .login__positioning {
    display: none;
  }
  .login__logo {
    width: 36px;
    height: 36px;
    margin: 0;
  }
  .login__title {
    margin: 0;
    font-size: var(--fs-lg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .login__tab-glide,
  .login__mode,
  .login-fade-enter-active,
  .login-fade-leave-active,
  .login-invite-enter-active,
  .login-invite-leave-active,
  .login-invite-enter-active .login__invite-modal,
  .login-invite-leave-active .login__invite-modal,
  .login-toast-enter-active,
  .login-toast-leave-active {
    transition-duration: 1ms;
    transition-delay: 0ms;
  }
  .login-fade-enter-from,
  .login-fade-leave-to,
  .login-invite-enter-from .login__invite-modal,
  .login-invite-leave-to .login__invite-modal {
    transform: none;
  }
}
</style>
