/**
 * 阿里云验证码 2.0 的前端封装。
 *
 * 交互模型（由阿里云 SDK 决定，不是我们自选的）
 * ------------------------------------------
 * SDK 绑定「发送验证码」按钮：用户点击 → 弹出滑块 → 通过后 SDK 回调
 * `captchaVerifyCallback(captchaVerifyParam)` → **在这个回调里发业务请求**
 * → 返回 `{captchaResult, bizResult}` 告诉 SDK 结果。
 *
 * 也就是说业务请求不是我们主动发的，而是 SDK 在验证通过后替我们触发。
 * 所以本模块提供 `runWithCaptcha(action)`：把「发码」这个动作交给 SDK，
 * 由它决定何时执行。
 *
 * 未开启时怎么办
 * ------------
 * 站长还没开通验证码服务时，`runWithCaptcha` 直接执行动作，不加载任何外部
 * 脚本、不改变现有交互。这是默认状态。
 *
 * 为什么必须动态加载官方脚本
 * ------------------------
 * 阿里云明确要求不得把 JS 拉到本地部署 —— 那样脚本无法更新，风控能力会失效
 * 甚至误拦截。所以这里按需注入官方 CDN 地址。
 */

/** SDK 挂在 window 上的初始化函数。 */
interface AliyunCaptchaInstance {
  refresh?: () => void;
}

declare global {
  interface Window {
    AliyunCaptchaConfig?: { region: string; prefix: string };
    initAliyunCaptcha?: (options: Record<string, unknown>) => void;
    AliyunCaptcha?: AliyunCaptchaInstance;
  }
}

/** 业务动作的结果。captchaResult 供 SDK 判断是否要重新弹验证。 */
export interface CaptchaActionResult {
  captchaResult: boolean;
  bizResult: boolean;
}

/** 一个需要人机验证保护的业务动作，入参是 SDK 回传的验证串。 */
export type CaptchaAction = (verifyParam: string) => Promise<CaptchaActionResult>;

export interface CaptchaOptions {
  enabled: boolean;
  sceneId: string;
  prefix: string;
  region: string;
  /** 触发验证的按钮选择器。 */
  button: string;
  /** 渲染验证码的容器选择器。 */
  element: string;
}

const SCRIPT_URL = "https://o.alicdn.com/captcha-frontend/aliyunCaptcha/AliyunCaptcha.js";

let scriptPromise: Promise<void> | null = null;
let initialisedFor = "";

/** 注入官方脚本，重复调用共享同一个 Promise。 */
function loadScript(): Promise<void> {
  if (scriptPromise) return scriptPromise;
  scriptPromise = new Promise<void>((resolve, reject) => {
    const el = document.createElement("script");
    el.src = SCRIPT_URL;
    el.async = true;
    el.onload = () => resolve();
    el.onerror = () => {
      // 允许下次重试：一次网络抖动不该让整页永久失去验证能力。
      scriptPromise = null;
      reject(new Error("captcha_script_load_failed"));
    };
    document.head.appendChild(el);
  });
  return scriptPromise;
}

/**
 * 初始化验证码并接管按钮。
 *
 * 同一组配置只初始化一次 —— 官方文档明确说 initAliyunCaptcha 不支持重复调用。
 * 登录/注册切换会改变按钮文案但不改变按钮本身，所以用配置指纹去重。
 *
 * @param opts 场景配置与 DOM 选择器。
 * @param action 验证通过后要执行的业务动作。
 */
export async function setupCaptcha(opts: CaptchaOptions, action: CaptchaAction): Promise<void> {
  if (!opts.enabled || !opts.sceneId || !opts.prefix) return;

  const fingerprint = `${opts.sceneId}|${opts.prefix}|${opts.button}|${opts.element}`;
  if (initialisedFor === fingerprint) return;

  window.AliyunCaptchaConfig = { region: opts.region || "cn", prefix: opts.prefix };
  await loadScript();
  if (!window.initAliyunCaptcha) return;

  window.initAliyunCaptcha({
    SceneId: opts.sceneId,
    mode: "popup",
    element: opts.element,
    button: opts.button,
    language: "cn",
    slideStyle: { width: 340, height: 40 },
    getInstance: (instance: AliyunCaptchaInstance) => {
      window.AliyunCaptcha = instance;
    },
    captchaVerifyCallback: async (verifyParam: string) => action(verifyParam),
    // 业务结果由调用方在 action 内部自行提示（登录页有自己的浮窗提示），
    // 这里不再弹 alert，避免两套提示叠加。
    onBizResultCallback: () => undefined,
  });
  initialisedFor = fingerprint;
}

/**
 * 执行一个受人机验证保护的动作。
 *
 * 开启时：动作交给 SDK，由它在验证通过后回调触发，本函数立即返回。
 * 关闭时：直接执行，行为与接入前完全一致。
 *
 * @param opts 场景配置。
 * @param action 业务动作。
 */
export async function runWithCaptcha(opts: CaptchaOptions, action: CaptchaAction): Promise<void> {
  if (!opts.enabled || !opts.sceneId || !opts.prefix) {
    await action("");
    return;
  }
  // 已初始化：按钮点击由 SDK 接管，这里不重复执行，否则会发两次码。
  if (initialisedFor) return;
  await setupCaptcha(opts, action);
}

/** 验证失败后让 SDK 换一道题。 */
export function refreshCaptcha(): void {
  window.AliyunCaptcha?.refresh?.();
}

/** 仅供测试：重置模块级状态。 */
export function __resetCaptchaState(): void {
  scriptPromise = null;
  initialisedFor = "";
}
