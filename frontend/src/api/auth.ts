/**
 * Auth endpoints (A1-A4), one function per route.
 *
 * Thin wrappers: they exist so call sites deal in typed domain values rather
 * than URL strings, and so a backend route rename breaks here -- in one place,
 * at compile time -- instead of scattering 404s across the app.
 */

import { apiGet, apiPost } from "./client";
import type {
  AdminLoginResult,
  AdminTotpEnrolOut,
  CodePurpose,
  SendCodeOut,
  SessionOut,
  UserOut,
} from "./types";

/**
 * Request an email verification code (A1).
 *
 * Args:
 *   email: recipient address.
 *   purpose: `login`, `register` or `purchase`; the purposes are kept apart
 *     server-side so a code requested for one flow cannot complete the other.
 *   captchaVerifyParam: the token Aliyun Captcha hands back after the user
 *     solves the challenge. Empty when the feature is off; the server rejects
 *     an empty value only when it has captcha enabled.
 *
 * Returns:
 *   Promise<SendCodeOut>: includes `dev_code` only in dev mail mode.
 */
export function sendCode(
  email: string,
  purpose: CodePurpose,
  captchaVerifyParam = "",
): Promise<SendCodeOut> {
  return apiPost<SendCodeOut>("/auth/send-code", {
    email,
    purpose,
    captcha_verify_param: captchaVerifyParam,
  });
}

/**
 * Register with an email code plus an activation code (A2).
 *
 * Args:
 *   email: the address the code was sent to.
 *   code: the numeric verification code.
 *   activation_code: the offline-issued code; consumed on success.
 *
 * Returns:
 *   Promise<SessionOut>: the new session. The refresh token arrives as an HttpOnly
 *   cookie, not in this body.
 */
export function register(
  email: string,
  code: string,
  activation_code: string,
  invite_code = "",
): Promise<SessionOut> {
  return apiPost<SessionOut>("/auth/register", {
    email,
    code,
    activation_code,
    invite_code,
  });
}

/**
 * Passwordless login with an email verification code (A1).
 *
 * Args:
 *   email: registered address.
 *   code: the numeric verification code.
 *
 * Returns:
 *   Promise<SessionOut>: a **user-audience** session. The refresh token is set as
 *   an HttpOnly cookie by the server.
 */
export function login(email: string, code: string): Promise<SessionOut> {
  return apiPost<SessionOut>("/auth/login", { email, code });
}

/**
 * Free-trial registration (v1.9): no activation code consumed.
 *
 * Args:
 *   email: the address the trial code was sent to.
 *   code: the numeric verification code (purpose `trial`).
 *   invite_code: optional referral code.
 *
 * Returns:
 *   Promise<SessionOut>: the new trial session.
 */
export function registerTrial(
  email: string,
  code: string,
  invite_code = "",
): Promise<SessionOut> {
  return apiPost<SessionOut>("/auth/register", {
    email,
    code,
    mode: "trial",
    invite_code,
  });
}

/**
 * Redeem an activation code for the signed-in account (v1.9 到期闭环).
 *
 * Args:
 *   activation_code: the code as typed/pasted.
 *
 * Returns:
 *   Promise<UserOut>: the refreshed user projection (licence now active).
 */
export function redeemCode(activation_code: string): Promise<UserOut> {
  return apiPost<UserOut>("/auth/redeem", { activation_code });
}

/**
 * Set (or clear) the account nickname (V2.1.2 需求4).
 *
 * The nickname is bound to the account server-side (users.username). Since
 * V2.2.0 it is a display name only -- different accounts may share it (no
 * uniqueness check). An empty or whitespace-only value clears it, falling
 * back to the email in the UI.
 *
 * Args:
 *   nickname: the desired nickname; server trims and caps at 20 chars.
 *
 * Returns:
 *   Promise<UserOut>: the refreshed projection including the new nickname.
 */
export function updateNickname(nickname: string): Promise<UserOut> {
  return apiPost<UserOut>("/auth/me/nickname", { nickname });
}

/** Derived access state from GET /me/access (v1.9, frontend's only source). */
export interface AccessInfo {
  state: "activated" | "trial" | "expired";
  trial_end: string | null;
  days_left: number;
  day_index: number;
  trial_days: number;
  ai_used_today: number;
  ai_limit: number | null;
  data_expires_at: string | null;
  stats: { lines: number; annotations: number; ai_asks: number };
}

/**
 * Fetch the current account's derived access state (v1.9).
 *
 * Returns:
 *   Promise<AccessInfo>: state / trial_end / days_left / ai quota / retention.
 */
export function fetchAccess(): Promise<AccessInfo> {
  return apiGet<AccessInfo>("/me/access");
}

/**
 * Admin console login with a password (A4 / E1).
 *
 * Returns an **admin-audience** session, OR — when the account has a second
 * factor, or the deployment requires one — a `TotpChallengeOut` instead. The
 * caller MUST branch on the result: treating a challenge as a session would read
 * a nonexistent `access_token`. Use `isSession` from `./types`.
 *
 * Note that content routes reject admin-audience tokens outright: the two
 * audiences are not interchangeable, so the admin console and the reader site are
 * separate front-ends by design.
 *
 * Args:
 *   email: admin address.
 *   password: admin password.
 *
 * Returns:
 *   Promise<AdminLoginResult>: a session, or a challenge for the second step.
 */
export function adminLogin(email: string, password: string): Promise<AdminLoginResult> {
  return apiPost<AdminLoginResult>("/auth/admin/login", { email, password });
}

/**
 * Complete an admin login by supplying the second factor.
 *
 * The second half of `adminLogin`. The challenge proves the password was correct
 * moments ago; the code proves the admin holds the authenticator. Both are
 * required — neither alone yields a session.
 *
 * Args:
 *   challenge: the token from the login response.
 *   code: a 6-digit TOTP code OR a recovery code. One field accepts both, so an
 *     admin with a dead phone is not hunting for a separate form.
 *
 * Returns:
 *   Promise<SessionOut>: the admin session, with the refresh token set as an
 *   HttpOnly cookie.
 */
export function adminLoginTotp(challenge: string, code: string): Promise<SessionOut> {
  return apiPost<SessionOut>("/auth/admin/login/totp", { challenge, code });
}

/**
 * Finish FORCED enrolment and sign in, on a deployment that requires TOTP.
 *
 * Consumes an `enrolment_required` challenge: the admin binds an authenticator
 * and lands in the console in one motion, rather than being stranded outside a
 * console they administer.
 *
 * Args:
 *   challenge: the enrolment challenge from the login response.
 *   code: a 6-digit code from the app they just scanned.
 *
 * Returns:
 *   Promise<SessionOut & { recovery_codes: string[] }>: the session plus the
 *   plaintext recovery codes, returned EXACTLY once. Only digests are stored, so
 *   an admin who dismisses this has lost them and must re-enrol.
 */
export function adminLoginEnrol(
  challenge: string,
  code: string,
): Promise<SessionOut & { recovery_codes: string[] }> {
  return apiPost<SessionOut & { recovery_codes: string[] }>("/auth/admin/login/enrol", {
    challenge,
    code,
  });
}

/**
 * Fetch the provisioning QR for a FORCED enrolment, before any session exists.
 *
 * The console's voluntary setup endpoint needs an authenticated session, which an
 * un-enrolled admin on a `admin_totp_required` deployment cannot have — that is
 * the point of requiring the factor. This endpoint takes the ENROLMENT challenge
 * from the login response and returns the QR, closing that gap so forced
 * enrolment is not a dead end.
 *
 * A LOGIN challenge is refused here, so a password-only attacker cannot use it to
 * bind their own authenticator.
 *
 * Args:
 *   challenge: the enrolment challenge from the login response.
 *
 * Returns:
 *   Promise<AdminTotpEnrolOut>: the plaintext secret, the `otpauth://` URI and an
 *   inline PNG data URI. The secret is returned once and never again.
 */
export function adminLoginEnrolSetup(challenge: string): Promise<AdminTotpEnrolOut> {
  // `code` is part of the shared request schema but ignored by this endpoint; a
  // placeholder satisfies it without implying the code matters here.
  return apiPost<AdminTotpEnrolOut>("/auth/admin/login/enrol/setup", {
    challenge,
    code: "000000",
  });
}

/**
 * Revoke the current session (A4).
 *
 * The server resolves the session from the access token's `sid` claim, so an
 * empty body still revokes correctly. `refresh_token` is accepted only to name
 * a *different* device session to drop; it can never widen the caller's
 * authority.
 *
 * Args:
 *   refresh_token: optional, to revoke another device's session.
 *
 * Returns:
 *   Promise<{revoked}>: whether a session was actually revoked.
 */
export function logout(refresh_token?: string): Promise<{ revoked: boolean }> {
  return apiPost<{ revoked: boolean }>("/auth/logout", { refresh_token });
}

/**
 * Fetch the signed-in user's projection.
 *
 * Carries `_bootProbe`: this is the request `boot()` uses to confirm a stored
 * session after a reload, so a transient refresh failure (timeout / 5xx / 429)
 * gets one retry instead of signing the reader out.
 *
 * Returns:
 *   Promise<UserOut>: id, email, role and licence state.
 */
export function me(): Promise<UserOut> {
  return apiGet<UserOut>("/auth/me", undefined, { _bootProbe: true });
}
