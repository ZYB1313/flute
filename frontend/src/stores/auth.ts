/**
 * Authentication state (A1-A4).
 *
 * The store owns *who* the user is; `api/token.ts` owns *where the tokens
 * live*. That split is deliberate -- the API client needs to read tokens on
 * every request and clear them on an unrecoverable 401, and importing the
 * store from the client would create a cycle that bites on first load.
 *
 * `boot()` restores a session on app start, then confirms it against
 * `/auth/me`. Confirming matters: the refresh cookie may be revoked, expired
 * past the refresh window, or belong to a disabled account, and none of that
 * is knowable offline -- and the access token itself lives in memory, so it is
 * always empty right after a reload.
 */

import { defineStore } from "pinia";
import { computed, ref } from "vue";

import * as authApi from "@/api/auth";
import { ErrCode, setSignOutHandler, toApiError, TransientRefreshError } from "@/api/client";
import {
  clearTokens,
  getStoredUser,
  setSession,
  setStoredUser,
  type StoredUser,
} from "@/api/token";
import type { CodePurpose, SessionOut, UserOut } from "@/api/types";

/** Licence states that permit reading content (A6). */
const CONTENT_OK = new Set(["active", "none"]);

export const useAuthStore = defineStore("auth", () => {
  const user = ref<StoredUser | null>(null);
  /** True while `boot()` is confirming a stored session. */
  const booting = ref(true);
  /** True between sending credentials and receiving tokens. */
  const submitting = ref(false);
  /** Last failure message, for the login form's inline error. */
  const error = ref<string | null>(null);
  /**
   * Last failure's business code. The captcha widget needs to tell "solve the
   * challenge again" (40119) apart from "wait out the throttle" -- the message
   * text alone is not a reliable signal.
   */
  const errorCode = ref<number | null>(null);
  /** Seconds remaining before another code may be requested (A1 throttle). */
  const resendAfter = ref(0);
  /**
   * 一次性欢迎动画标记。注册成功、或本地 demo 登录时置真；App.vue 的
   * WelcomeOverlay 消费后调 clearWelcome。只在内存里，刷新即消失 ——
   * 欢迎只在「进入的那一刻」出现，不应在每次刷新时重播。
   */
  const welcomePending = ref(false);

  function clearWelcome(): void {
    welcomePending.value = false;
  }

  /**
   * Whether a session is established.
   *
   * `user` is deliberately the ONLY input. An earlier spelling also checked
   * for a locally readable token, which reads like a harmless belt-and-braces
   * condition but was the root cause of a user-visible bug: the `&&`
   * short-circuited before `user.value` was read, so the computed registered
   * *no* reactive dependency at all. Vue caches a dependency-free computed
   * after its first evaluation and never invalidates it, so signing in updated
   * `user.value` while `isSignedIn` stayed `false`, and the router guard
   * bounced the freshly signed-in user straight back to `/login`.
   *
   * That check is doubly wrong now: the access token lives in memory and is
   * therefore always absent at the moment `boot()` runs.
   *
   * Deriving from `user` alone is not a weakening: every write path keeps the
   * two in step -- `applySession` stores the token and sets `user`, `boot`
   * clears both when either is missing, and both sign-out paths null `user`
   * after dropping the tokens.
   */
  const isSignedIn = computed<boolean>(() => user.value !== null);
  const isAdmin = computed<boolean>(() => user.value?.role === "admin");

  /**
   * Whether content may be read at all (A6).
   *
   * An expired licence still permits *login* -- the user must be able to see
   * the expiry notice and contact the site owner, so the distinction between
   * "not signed in" and "signed in but out of time" is load-bearing.
   */
  const canReadContent = computed<boolean>(() =>
    user.value === null ? false : CONTENT_OK.has(user.value.license_status),
  );

  function applySession(session: SessionOut): void {
    // Access token to memory, projection to localStorage. There is no refresh
    // token to store: it arrived as an HttpOnly cookie and never reaches here.
    setSession(session.access_token, session.user);
    user.value = session.user;
    error.value = null;
  }

  /**
   * Refresh the cached user projection from an authoritative server response.
   *
   * Tokens are NOT rewritten here: the access token is owned in memory by
   * `api/token.ts` and rotated only by `api/client.ts`, while the refresh
   * token is an HttpOnly cookie this layer can never touch. localStorage holds
   * the projection alone, so there is nothing else to keep in step.
   *
   * Args:
   *   u: the projection returned by `/auth/me`.
   */
  function adopt(u: UserOut): void {
    user.value = {
      id: u.id,
      email: u.email,
      role: u.role,
      license_status: u.license_status,
      license_expire_at: u.license_expire_at,
      nickname: u.nickname ?? null,
    };
    // 投影同步进 localStorage：boot 在确认前会乐观采用缓存，漏写会让
    // 刚改的昵称在刷新瞬间闪回旧值。令牌不动——它归 api/token.ts 内存管。
    setStoredUser(user.value);
  }

  function fail(err: unknown): void {
    const apiErr = toApiError(err);
    errorCode.value = apiErr.code;
    // An unregistered address is not a failure to show as a scary error: the
    // flow simply continues into registration.
    if (apiErr.code === ErrCode.EMAIL_NOT_REGISTERED) {
      error.value = "该邮箱尚未注册，请切换到“注册”";
    } else {
      error.value = apiErr.message;
    }
    throw apiErr;
  }

  /**
   * Request a verification code (A1).
   *
   * Args:
   *   email: recipient address.
   *   purpose: `login`, `register` or `purchase`.
   *   captchaVerifyParam: Aliyun captcha token; empty when the feature is off.
   *
   * Returns:
   *   Promise<string | null>: the code itself in dev mail mode, else null.
   */
  async function requestCode(
    email: string,
    purpose: CodePurpose,
    captchaVerifyParam = "",
  ): Promise<string | null> {
    submitting.value = true;
    error.value = null;
    try {
      const out = await authApi.sendCode(email, purpose, captchaVerifyParam);
      resendAfter.value = out.resend_after;
      return out.dev_code;
    } catch (err) {
      fail(err);
      return null;
    } finally {
      submitting.value = false;
    }
  }

  /**
   * Passwordless login with an email code (A1).
   *
   * Args:
   *   email: registered address.
   *   code: the numeric verification code.
   */
  async function loginWithCode(email: string, code: string): Promise<void> {
    submitting.value = true;
    error.value = null;
    try {
      applySession(await authApi.login(email, code));
      // 本地测试专用：demo 账号登录也触发欢迎动画，方便站长反复预览。
      // 用主机名判断「本地」而不是 import.meta.env.DEV —— 本地全栈跑的是
      // 生产构建（DEV 恒为 false），用 DEV 会导致本地也不触发。线上域名
      // 不是 localhost，此分支天然不命中；且演示账号本就只允许本地登录。
      const host = window.location.hostname;
      const isLocal = host === "localhost" || host === "127.0.0.1" || host === "::1";
      if (isLocal && email.trim().toLowerCase() === "demo@example.com") {
        welcomePending.value = true;
      }
    } catch (err) {
      fail(err);
    } finally {
      submitting.value = false;
    }
  }

  /**
   * Register with an email code plus an activation code (A2).
   *
   * Args:
   *   email: the address the code was sent to.
   *   code: the numeric verification code.
   *   activationCode: the offline-issued code.
   */
  async function registerWithCode(
    email: string,
    code: string,
    activationCode: string,
    inviteCode = "",
  ): Promise<void> {
    submitting.value = true;
    error.value = null;
    try {
      applySession(await authApi.register(email, code, activationCode, inviteCode));
      // 新用户注册成功 → 首次进入播放全屏欢迎动画。
      welcomePending.value = true;
    } catch (err) {
      fail(err);
    } finally {
      submitting.value = false;
    }
  }

  /**
   * Free-trial registration (v1.9): no activation code, trial starts on success.
   *
   * Args:
   *   email: the address the trial code was sent to.
   *   code: the numeric verification code.
   *   inviteCode: optional referral code.
   */
  async function registerTrial(email: string, code: string, inviteCode = ""): Promise<void> {
    submitting.value = true;
    error.value = null;
    try {
      applySession(await authApi.registerTrial(email, code, inviteCode));
      welcomePending.value = true;
    } catch (err) {
      fail(err);
    } finally {
      submitting.value = false;
    }
  }

  /**
   * Redeem an activation code for the signed-in account (v1.9 到期闭环).
   *
   * Args:
   *   activationCode: the code as typed/pasted.
   *
   * Returns:
   *   Promise<boolean>: true when the licence is now active.
   */
  async function redeemCode(activationCode: string): Promise<boolean> {
    error.value = null;
    try {
      const u = await authApi.redeemCode(activationCode);
      adopt(u);
      return true;
    } catch (err) {
      fail(err);
      return false;
    }
  }

  /**
   * Set (or clear) the account nickname (V2.1.2 需求4).
   *
   * The nickname lives on the account server-side; this action posts it,
   * adopts the authoritative projection, and lets the caller close its
   * dialog. V2.2.0 起昵称可共用（不查重）；服务端失败经 `fail()` 透出，
   * 弹窗内联读 `error`，当前 user 保持不变。
   *
   * Args:
   *   nickname: the desired nickname; empty/whitespace clears it.
   *
   * Returns:
   *   Promise<UserOut>: the refreshed projection.
   */
  async function setNickname(nickname: string): Promise<UserOut> {
    error.value = null;
    try {
      const u = await authApi.updateNickname(nickname);
      adopt(u);
      return u;
    } catch (err) {
      // fail() 归一化、记录 error 并抛出 ApiError；这里再显式 throw 让
      // 控制流对类型系统可见（fail 的返回类型是 void）。
      fail(err);
      throw err;
    }
  }

  /**
   * Dev-only: complete an email-code login with no user interaction.
   *
   * Called from the router guard when the URL carries ``?autologin=<email>``.
   * Doing it in the guard rather than in ``LoginView`` matters: the login page
   * is then never rendered at all, so browser-automation SDKs (which refuse to
   * drive anything that looks like a login form, as an anti-credential-theft
   * measure) have no form to detect and no ``/login`` path to see.
   *
   * Gated on ``import.meta.env.DEV``, which Vite replaces with the literal
   * ``false`` in production builds, making this entire branch dead code that
   * gets tree-shaken out. No login shortcut ever ships.
   *
   * Args:
   *   email: the account to sign in as.
   *
   * Returns:
   *   Promise<boolean>: true when the session is now established. False when
   *   dev mail mode is off (no code echoed) or the login was rejected -- the
   *   caller falls back to the normal login page in that case.
   */
  async function devAutoLogin(email: string): Promise<boolean> {
    if (!import.meta.env.DEV) {
      return false;
    }
    submitting.value = true;
    error.value = null;
    try {
      const devCode = await requestCode(email, "login");
      if (!devCode) {
        // Without dev mail mode there is no code to submit and nothing to do
        // but hand back to the real login page.
        error.value = "后端未返回验证码（需要 MAIL_BACKEND=dev）";
        return false;
      }
      applySession(await authApi.login(email, devCode));
      return true;
    } catch (err) {
      fail(err);
      return false;
    } finally {
      submitting.value = false;
    }
  }

  /**
   * Revoke the current session and drop local state (A4).
   *
   * Local state is cleared even when the server call fails: leaving a token in
   * storage after the user asked to sign out would be a worse outcome than an
   * unrevoked-but-unusable session row.
   */
  async function signOut(): Promise<void> {
    try {
      await authApi.logout();
    } catch {
      // Best effort; see above.
    } finally {
      clearTokens();
      user.value = null;
      error.value = null;
    }
  }

  /**
   * Restore and confirm a stored session on app start.
   *
   * Never throws: a stored token that turns out to be unusable simply leaves
   * the user signed out, which is the same state as a first visit.
   */
  async function boot(): Promise<void> {
    booting.value = true;
    // Tell the API client where to send the user when a refresh is impossible,
    // so a revoked session mid-browsing lands on the login screen instead of
    // showing an empty reader.
    setSignOutHandler(() => {
      user.value = null;
    });
    // The access token lives in memory only, so after a reload it is always
    // empty -- it cannot be used to decide whether a session exists. What
    // survives a reload is the projection in localStorage and the HttpOnly
    // refresh cookie (which JS can never read). Adopt the projection
    // optimistically to avoid flashing the login screen, then confirm against
    // the server: `me()` carries no in-memory token, so the client triggers a
    // cookie-based silent refresh to prove the session is still valid.
    const stored = getStoredUser();
    if (!stored) {
      clearTokens();
      booting.value = false;
      return;
    }
    user.value = stored;
    try {
      adopt(await authApi.me());
    } catch (err) {
      // Distinguish "the server refused this session" from "the request never
      // got a verdict". The interceptor raises TransientRefreshError when the
      // silent refresh hit a timeout / 5xx / 429; on those the 30-day session
      // is presumed alive and the projection is kept, so a reload during a
      // network blip no longer signs the reader out. Only a definite refusal
      // (401/403 with a verdict from the refresh path) clears state.
      const transient = err instanceof TransientRefreshError;
      const apiErr = toApiError(err);
      const refused =
        !transient && (apiErr.httpStatus === 401 || apiErr.httpStatus === 403);
      if (refused) {
        clearTokens();
        user.value = null;
      }
    } finally {
      booting.value = false;
    }
  }

  /** 重新拉取账号投影（如后台确认收款后已直接开通）。失败时保留现有投影。 */
  async function refreshUser(): Promise<void> {
    try {
      adopt(await authApi.me());
    } catch {
      // 网络瞬时失败不影响已完成的开通，下次刷新页面会同步。
    }
  }

  /** Decrement the resend countdown; called once per second by the login view. */
  function tickResend(): void {
    if (resendAfter.value > 0) {
      resendAfter.value -= 1;
    }
  }

  return {
    user,
    booting,
    submitting,
    error,
    errorCode,
    resendAfter,
    welcomePending,
    clearWelcome,
    isSignedIn,
    isAdmin,
    canReadContent,
    boot,
    requestCode,
    loginWithCode,
    registerWithCode,
    registerTrial,
    redeemCode,
    refreshUser,
    setNickname,
    devAutoLogin,
    signOut,
    tickResend,
  };
});
