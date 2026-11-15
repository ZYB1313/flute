/**
 * Admin console session storage — deliberately separate from `api/token.ts`.
 *
 * The backend signs two audiences that are NOT interchangeable: `kb-site-user`
 * for the reading site and `kb-site-admin` for the console. A content endpoint
 * rejects an admin token outright, and a console endpoint rejects a user token.
 * If both lived under one set of keys, signing into the console would overwrite
 * the reader's session — and the reader's interceptor would then start sending an
 * admin token to content routes, producing "the console logged me out of the
 * reading site", a bug that is near-impossible to diagnose from the reader side.
 *
 * The two refresh cookies are likewise separate server-side
 * (`kbsite_rt_admin` / `kbsite_rt_user`), so an operator can hold both sessions in
 * one browser and signing out of one leaves the other.
 *
 * WHY THE ACCESS TOKEN IS IN MEMORY
 * ---------------------------------
 * Same reasoning as `token.ts`: the refresh token now travels as an HttpOnly
 * cookie that script cannot read, and leaving the access token in localStorage
 * would keep a usable credential sitting where any XSS could pick it up. In
 * memory it dies with the tab; `boot()` re-establishes the session by refreshing
 * against the cookie.
 *
 * MIGRATION
 * ---------
 * A console signed in before this change still holds `kbsite.admin.refresh_token`
 * in localStorage. It is consumed once (the backend still accepts it in the body)
 * so an operator is not dropped mid-work by a deploy, then deleted. The legacy
 * access token is deleted without being used — storing a credential in
 * localStorage is exactly what this change removes.
 *
 * Same import-free discipline as `token.ts`: it sits below both the client and the
 * store, so neither direction can create a cycle.
 */

/** The admin access token, in memory only. */
let adminAccessToken: string | null = null;

const ADMIN_USER_KEY = "kbsite.admin.user";

/** Legacy keys from before the hybrid-session change. */
const LEGACY_ADMIN_ACCESS_KEY = "kbsite.admin.access_token";
const LEGACY_ADMIN_REFRESH_KEY = "kbsite.admin.refresh_token";

/** The admin shape persisted next to the session. */
export interface StoredAdmin {
  id: string;
  email: string;
  role: string;
  license_status: string;
  license_expire_at: string | null;
}

/**
 * The current admin access token, or null when there is none.
 *
 * Returns null after a reload even for a signed-in operator. Callers must not
 * read that as "signed out" — `boot()` resolves it via a silent refresh.
 *
 * Returns:
 *   string | null: the token to send as a Bearer credential.
 */
export function getAdminAccessToken(): string | null {
  return adminAccessToken;
}

/**
 * Read the cached admin projection.
 *
 * Returns:
 *   StoredAdmin | null: the projection, or null when absent or unparseable.
 */
export function getAdminStoredUser(): StoredAdmin | null {
  try {
    const raw = localStorage.getItem(ADMIN_USER_KEY);
    return raw ? (JSON.parse(raw) as StoredAdmin) : null;
  } catch {
    return null;
  }
}

/**
 * Store an admin session: access token in memory, projection in localStorage.
 *
 * No refresh-token parameter, for the same reason as `setSession` in `token.ts`:
 * the refresh token never reaches JavaScript, so there is nothing to pass and no
 * way to leak it into storage by accident.
 *
 * Writes ONLY the admin keys. The reader's session is never touched here — that
 * independence is the entire reason this module exists.
 *
 * Args:
 *   access: the admin access token (audience `kb-site-admin`).
 *   user: the projection, or null to store no user row.
 */
export function setAdminSession(access: string, user: StoredAdmin | null): void {
  adminAccessToken = access;
  try {
    if (user) {
      localStorage.setItem(ADMIN_USER_KEY, JSON.stringify(user));
    } else {
      localStorage.removeItem(ADMIN_USER_KEY);
    }
    localStorage.removeItem(LEGACY_ADMIN_ACCESS_KEY);
    localStorage.removeItem(LEGACY_ADMIN_REFRESH_KEY);
  } catch {
    console.warn("[kbsite] 管理员会话无法写入本地存储，刷新页面后需重新登录");
  }
}

/**
 * Read the legacy localStorage admin refresh token WITHOUT deleting it.
 *
 * Returns:
 *   string | null: the token, or null when there is none.
 *
 * Notes:
 *   The legacy access token is deleted eagerly (an unused credential in
 *   localStorage); the refresh token is not, so a transient refresh failure stays
 *   recoverable. :func:`setAdminSession` removes it on success.
 */
export function peekLegacyAdminRefreshToken(): string | null {
  try {
    localStorage.removeItem(LEGACY_ADMIN_ACCESS_KEY);
    return localStorage.getItem(LEGACY_ADMIN_REFRESH_KEY);
  } catch {
    return null;
  }
}

/**
 * Clear the admin session only.
 *
 * Leaves any reader session intact — the operator may still be a reader in the
 * same browser, and console sign-out must not evict them.
 */
export function clearAdminTokens(): void {
  adminAccessToken = null;
  try {
    localStorage.removeItem(ADMIN_USER_KEY);
    localStorage.removeItem(LEGACY_ADMIN_ACCESS_KEY);
    localStorage.removeItem(LEGACY_ADMIN_REFRESH_KEY);
  } catch {
    // Nothing actionable; the in-memory token is already cleared.
  }
}
