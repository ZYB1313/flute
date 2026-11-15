/**
 * Admin console authentication state (E1).
 *
 * A deliberate near-twin of `stores/auth.ts`, kept separate rather than merged:
 * the console holds an admin-audience token in its own storage keys, talks to
 * `/auth/admin/*` and `/admin/*` through `adminHttp`, and signs out to the
 * console. Merging the two would mean every branch in both stores forks on
 * "am I a reader or an operator", which is how the two sessions end up
 * interfering — the exact failure the split exists to prevent.
 *
 * The same division of labour holds: this store owns *who the operator is*;
 * `api/adminToken.ts` owns *where the tokens live*, so `adminClient.ts` can read
 * and clear them without importing a store (which would recreate the cycle
 * `token.ts` was written to avoid).
 */

import { defineStore } from "pinia";
import { computed, ref } from "vue";

import { adminLogout, adminMe } from "@/api/adminApi";
import { adminLogin, adminLoginEnrol, adminLoginTotp } from "@/api/auth";
import { setAdminSignOutHandler } from "@/api/adminClient";
import { toApiError } from "@/api/client";
import {
  clearAdminTokens,
  getAdminStoredUser,
  setAdminSession,
  type StoredAdmin,
} from "@/api/adminToken";
import {
  isSession,
  type AdminLoginResult,
  type SessionOut,
  type UserOut,
} from "@/api/types";

/**
 * What the login form is waiting for.
 *
 * - `password`: the initial screen.
 * - `totp`: a challenge came back and the admin must type a code.
 * - `enrol`: a challenge came back with `enrolment_required`, so the admin must
 *   bind an authenticator first — and then the code from it completes login.
 *
 * Modelled as an explicit machine rather than "is a challenge set?" because the
 * two challenge kinds post to DIFFERENT endpoints and the enrol one has an extra
 * step (fetching the QR). Deriving that from a nullable string is how the two end
 * up swapped.
 */
export type AdminLoginStage = "password" | "totp" | "enrol";

export const useAdminAuthStore = defineStore("adminAuth", () => {
  const admin = ref<StoredAdmin | null>(null);
  /** True while `boot()` is confirming a stored session. */
  const booting = ref(true);
  /** True between sending credentials and receiving tokens. */
  const submitting = ref(false);
  /** Last failure message, for the login form's inline error. */
  const error = ref<string | null>(null);
  /** Which step of the login flow the form should render. */
  const stage = ref<AdminLoginStage>("password");
  /**
   * The challenge from the password step, held only while `stage !== "password"`.
   *
   * Deliberately NOT persisted to localStorage: it is a bearer credential for the
   * second step, and surviving a page reload would mean a stolen browser profile
   * could resume a half-finished admin login. Losing it on reload is the safe
   * failure — the admin just signs in again.
   */
  const challenge = ref<string | null>(null);
  /**
   * Recovery codes from a FORCED enrolment, shown once before entering the
   * console. The voluntary path shows them on the security settings screen
   * instead, so this stays null there.
   */
  const pendingRecoveryCodes = ref<string[] | null>(null);

  /**
   * Whether a console session is established.
   *
   * Derived from `admin` ALONE — deliberately the same lesson the reader-side
   * bug taught this batch. The broken spelling there also checked for a locally
   * readable token first: the `&&` short-circuited before `user.value` was read,
   * so the computed registered NO reactive dependency and Vue cached its first
   * (false) answer forever. Signing in then updated `admin` while `isSignedIn`
   * stayed false until a reload. Reading only `admin` cannot short-circuit, so
   * it is always reactive. `src/__tests__/admin-auth.spec.ts` pins this from a
   * cold start on purpose.
   *
   * That check would be doubly wrong now: the access token lives in memory and
   * is therefore always absent at the moment `boot()` runs.
   *
   * Not a weakening: every write path keeps token and `admin` in step —
   * `applySession` stores both, `boot` clears both when either is unusable, and
   * both sign-out paths null `admin` after dropping the tokens.
   */
  const isSignedIn = computed<boolean>(() => admin.value !== null);

  /**
   * Whether the established session actually belongs to an ADMINISTRATOR (I8).
   *
   * `isSignedIn` alone is not sufficient for the route guard, and treating it as
   * if it were is the bug this pins. `isSignedIn` means "a projection exists",
   * and that projection comes from localStorage -- it can carry `role: "user"`
   * because it was hand-edited, or because a reader projection was written into
   * the console's storage key by a bug. Either way the guard would let the
   * navigation through, the console shell would render, and then every API call
   * inside it would 403 (the server's `AdminRoleGuardMiddleware` answers 403 for
   * a non-admin token). That is the worst kind of front-end failure: a console
   * that looks healthy and errors on every single action.
   *
   * Deliberately a SEPARATE computed rather than a change to `isSignedIn`. The
   * latter has one job -- "is there a session" -- and `admin-auth.spec.ts` pins
   * its exact derivation from `admin` alone. Folding a role test into it would
   * silently change what every other caller means by "signed in", including the
   * sign-out path that must work for a session the server is about to reject.
   *
   * Read reactively from `admin` only, for the same reason as `isSignedIn`: no
   * short-circuit on a token that is absent at boot time.
   */
  const isConsoleAdmin = computed<boolean>(
    () => admin.value !== null && admin.value.role === "admin",
  );

  function applySession(session: SessionOut): void {
    // Access token to memory, projection to localStorage. The refresh token
    // arrived as an HttpOnly cookie and never reaches this layer.
    const projection: StoredAdmin = {
      id: session.user.id,
      email: session.user.email,
      role: session.user.role,
      license_status: session.user.license_status,
      license_expire_at: session.user.license_expire_at,
    };
    setAdminSession(session.access_token, projection);
    admin.value = projection;
    error.value = null;
  }

  /**
   * Refresh the cached admin projection from an authoritative server response.
   *
   * Args:
   *   u: the projection returned by `/auth/admin/me`.
   */
  function adopt(u: UserOut): void {
    admin.value = {
      id: u.id,
      email: u.email,
      role: u.role,
      license_status: u.license_status,
      license_expire_at: u.license_expire_at,
    };
  }

  /**
   * Sign in to the console with a password (E1).
   *
   * Three outcomes, and the caller must not assume the first:
   *
   * - A `SessionOut` — signed in, `stage` stays `"password"` for the next visit.
   * - A challenge — `stage` becomes `"totp"` and the form must collect a code.
   * - A challenge with `enrolment_required` — `stage` becomes `"enrol"` and the
   *   form must run the QR binding flow first.
   *
   * The challenge branch does NOT throw, so a caller awaiting `login()` and then
   * navigating would send an operator to the console with no token. Callers must
   * check `stage` (or use the returned value) before navigating.
   *
   * Args:
   *   email: admin address.
   *   password: admin password.
   *
   * Returns:
   *   Promise<AdminLoginStage>: the stage the form should now render. `"password"`
   *   means the login completed.
   *
   * Throws:
   *   ApiError: re-thrown so the caller can surface it; `error` is set first for
   *   inline display.
   */
  async function login(email: string, password: string): Promise<AdminLoginStage> {
    submitting.value = true;
    error.value = null;
    try {
      const result: AdminLoginResult = await adminLogin(email, password);
      if (isSession(result)) {
        applySession(result);
        stage.value = "password";
        challenge.value = null;
        return "password";
      }
      // A challenge is not a session. Hold it in memory only and move the form on.
      challenge.value = result.challenge;
      stage.value = result.enrolment_required ? "enrol" : "totp";
      return stage.value;
    } catch (err) {
      error.value = toApiError(err).message;
      throw err;
    } finally {
      submitting.value = false;
    }
  }

  /**
   * Complete a login that stopped at the second factor.
   *
   * Args:
   *   code: a 6-digit TOTP code or a recovery code — one field accepts both, so an
   *     admin with a dead phone is not hunting for a separate form.
   *
   * Returns:
   *   Promise<void>: resolves once the session is stored.
   *
   * Throws:
   *   ApiError: an invalid/expired challenge or a wrong code. `error` is set for
   *   inline display first. The challenge is KEPT on failure so a typo does not
   *   force a full re-login; it is cleared on success and by `resetLogin`.
   */
  async function verifySecondFactor(code: string): Promise<void> {
    const held = challenge.value;
    if (!held) {
      error.value = "登录状态已失效，请重新登录";
      throw new Error(error.value);
    }
    submitting.value = true;
    error.value = null;
    try {
      applySession(await adminLoginTotp(held, code));
      stage.value = "password";
      challenge.value = null;
    } catch (err) {
      error.value = toApiError(err).message;
      throw err;
    } finally {
      submitting.value = false;
    }
  }

  /**
   * Finish a FORCED enrolment: bind the authenticator and sign in at once.
   *
   * Used only when the deployment requires TOTP and this admin has none. The QR
   * itself comes from `fetchEnrolQr`; this posts the code read off it.
   *
   * The recovery codes are parked on `pendingRecoveryCodes` rather than returned
   * only, because the form needs to show them BEFORE navigating away — they exist
   * nowhere else after this response, and a route change would discard them.
   *
   * Args:
   *   code: a 6-digit code from the authenticator just bound.
   *
   * Returns:
   *   Promise<void>: resolves once the session and codes are stored.
   *
   * Throws:
   *   ApiError: an invalid challenge or a code that does not match.
   */
  async function completeForcedEnrolment(code: string): Promise<void> {
    const held = challenge.value;
    if (!held) {
      error.value = "登录状态已失效，请重新登录";
      throw new Error(error.value);
    }
    submitting.value = true;
    error.value = null;
    try {
      const result = await adminLoginEnrol(held, code);
      pendingRecoveryCodes.value = result.recovery_codes;
      applySession(result);
      stage.value = "password";
      challenge.value = null;
    } catch (err) {
      error.value = toApiError(err).message;
      throw err;
    } finally {
      submitting.value = false;
    }
  }

  /**
   * Discard the recovery codes once the operator has saved them.
   *
   * Called by the modal's close action. They are kept in memory (never storage)
   * only for the duration of that one screen.
   */
  function dismissRecoveryCodes(): void {
    pendingRecoveryCodes.value = null;
  }

  /**
   * Abandon the second step and go back to the password form.
   *
   * Drops the challenge, so the operator cannot resume a half-finished login
   * later — they sign in again. Also what the form calls on mount, so a challenge
   * left over from an abandoned attempt never survives a navigation.
   */
  function resetLogin(): void {
    stage.value = "password";
    challenge.value = null;
    error.value = null;
  }

  /**
   * Revoke the console session and drop local state.
   *
   * Calls the server revoke so the session row dies immediately rather than
   * lingering until expiry — a still-valid row is one a stolen refresh token
   * could resume. Local state is cleared even when the server call fails:
   * leaving a token in storage after the operator asked to sign out is worse
   * than an unrevoked-but-unreachable session. Reader tokens are never touched;
   * `clearAdminTokens` is scoped to the admin keys by design.
   */
  async function signOut(): Promise<void> {
    try {
      await adminLogout();
    } catch {
      // Best effort; see above.
    } finally {
      clearAdminTokens();
      admin.value = null;
      // Drop the second-step state too: an operator who signs out from the middle
      // of a login must not come back to a live challenge.
      challenge.value = null;
      stage.value = "password";
      pendingRecoveryCodes.value = null;
      error.value = null;
    }
  }

  /**
   * Restore and confirm a console session on app start.
   *
   * Never throws: a session that turns out unusable simply leaves the operator
   * signed out, which is the same state as a first visit. Confirms via
   * `/auth/admin/me` because the refresh cookie may be revoked, expired past the
   * refresh window, or belong to a disabled account — none knowable offline.
   */
  async function boot(): Promise<void> {
    booting.value = true;
    // A fresh app load always starts at the password step. If a previous session
    // was abandoned mid-login, its challenge was in memory only and is already
    // gone; resetting the stage here keeps the form from rendering a stale
    // second step on reload.
    stage.value = "password";
    challenge.value = null;
    // Tell the admin client where to go when a refresh is impossible, so a
    // revoked session mid-editing lands on the console login rather than an
    // empty shell.
    setAdminSignOutHandler(() => {
      admin.value = null;
    });
    // The access token lives in memory only, so after a reload it is always
    // empty and cannot be used to decide whether a session exists. What survives
    // a reload is the projection in localStorage and the HttpOnly refresh cookie
    // (which JS can never read). Adopt the projection optimistically to avoid
    // flashing the login screen, then confirm: `adminMe()` carries no in-memory
    // token, so the client triggers a cookie-based silent refresh to prove the
    // session is still valid.
    const stored = getAdminStoredUser();
    if (!stored) {
      clearAdminTokens();
      booting.value = false;
      return;
    }
    admin.value = stored;
    try {
      adopt(await adminMe());
    } catch {
      clearAdminTokens();
      admin.value = null;
    } finally {
      booting.value = false;
    }
  }

  return {
    admin,
    booting,
    submitting,
    error,
    stage,
    challenge,
    pendingRecoveryCodes,
    isSignedIn,
    isConsoleAdmin,
    boot,
    login,
    verifySecondFactor,
    completeForcedEnrolment,
    dismissRecoveryCodes,
    resetLogin,
    signOut,
  };
});
