/**
 * Reader session storage — access token in memory, identity in localStorage.
 *
 * WHY THE ACCESS TOKEN IS NOT IN localStorage ANYMORE
 * ---------------------------------------------------
 * The refresh token moved to an HttpOnly cookie so that script running in the
 * page cannot read it (see `backend/app/core/session_cookies.py`). Keeping the
 * ACCESS token in localStorage would have undone half of that: an XSS could still
 * read a credential and call the API with it. In memory it dies with the tab.
 *
 * The consequence is the reason this module looks the way it does: after a page
 * reload there is no token to read, so "am I signed in?" cannot be answered
 * locally. `boot()` in the store asks the server instead, via a silent refresh
 * that rides the cookie.
 *
 * WHAT IS STILL PERSISTED, AND WHY THAT IS SAFE
 * ---------------------------------------------
 * The user projection (id, email, role, licence state) stays in localStorage. It
 * is not a credential — every request still needs the access token, which is
 * memory-only — and persisting it lets the shell render a signed-in layout before
 * the boot refresh resolves. It is treated as a cache: `boot()` overwrites it from
 * the authoritative response, and any refresh failure clears it.
 *
 * MIGRATION FROM THE localStorage ERA
 * -----------------------------------
 * A browser signed in before this change still holds `kbsite.refresh_token` and
 * `kbsite.access_token` in localStorage. The old refresh token is consumed ONCE
 * (the backend still accepts it in the request body) so that session survives the
 * deploy instead of being dropped mid-work; the response sets the cookie and both
 * legacy keys are then deleted. The access token is deleted without being used —
 * it is a credential sitting in localStorage, which is exactly what this change
 * removes, so leaving it behind would defeat the purpose.
 *
 * Same import-free discipline as before: this sits below both the client and the
 * store, so neither direction can create a cycle.
 */

/** The access token, in memory only. Never written to any storage. */
let accessToken: string | null = null;

const USER_KEY = "kbsite.user";

/** Legacy keys from before the hybrid-session change. Read once, then deleted. */
const LEGACY_ACCESS_KEY = "kbsite.access_token";
const LEGACY_REFRESH_KEY = "kbsite.refresh_token";

/** The minimal user shape persisted next to the session. */
export interface StoredUser {
  id: string;
  email: string;
  role: string;
  license_status: string;
  license_expire_at: string | null;
  /** 账号昵称（V2.1.2）；旧缓存可能缺省，视同未设置。 */
  nickname?: string | null;
}

/**
 * Persist the user projection alone, without touching the in-memory token.
 *
 * Used when the server returns an updated projection mid-session (nickname
 * change): the session itself is unchanged, so `setSession` would be the wrong
 * tool -- it expects an access token this caller does not have.
 *
 * Args:
 *   user: the projection to cache for the next reload.
 */
export function setStoredUser(user: StoredUser): void {
  try {
    localStorage.setItem(USER_KEY, JSON.stringify(user));
  } catch {
    // Same tolerance as setSession: a quota/privacy-mode failure must not
    // break the live session; only the post-reload convenience is lost.
  }
}

/**
 * The current access token, or null when there is none.
 *
 * Returns null after a reload even for a signed-in user, because memory does not
 * survive navigation. Callers must not treat null as "signed out" — `boot()`
 * resolves that by asking the server.
 *
 * Returns:
 *   string | null: the token to send as a Bearer credential.
 */
export function getAccessToken(): string | null {
  return accessToken;
}

/**
 * Read the cached user projection.
 *
 * Returns:
 *   StoredUser | null: the projection, or null when absent or unparseable. A
 *   corrupt value is treated as absent rather than thrown: the boot refresh will
 *   replace it either way, and crashing the app on a bad cache entry would be a
 *   worse outcome than rendering signed-out.
 */
export function getStoredUser(): StoredUser | null {
  try {
    const raw = localStorage.getItem(USER_KEY);
    return raw ? (JSON.parse(raw) as StoredUser) : null;
  } catch {
    // Private-mode Safari and some embedded browsers throw on localStorage.
    return null;
  }
}

/**
 * Store a session: access token in memory, projection in localStorage.
 *
 * There is deliberately no refresh-token parameter. The refresh token never
 * reaches JavaScript at all — it is set by the server as an HttpOnly cookie — so
 * there is nothing for a caller to pass and no way for one to leak it into
 * storage by accident.
 *
 * Args:
 *   access: the access token.
 *   user: the projection, or null to store no user row.
 */
export function setSession(access: string, user: StoredUser | null): void {
  accessToken = access;
  try {
    if (user) {
      localStorage.setItem(USER_KEY, JSON.stringify(user));
    } else {
      localStorage.removeItem(USER_KEY);
    }
    // A successful session write is the moment the legacy keys become pointless:
    // the cookie now carries the refresh token. Dropping them here rather than in
    // `takeLegacyRefreshToken` means the migration completes even if the first
    // refresh came from the cookie rather than from the legacy token.
    localStorage.removeItem(LEGACY_ACCESS_KEY);
    localStorage.removeItem(LEGACY_REFRESH_KEY);
  } catch {
    // A quota or privacy-mode failure must not silently drop a successful login:
    // the access token is already in memory, so this tab keeps working. Only the
    // post-reload convenience is lost.
    console.warn("[kbsite] 会话信息无法写入本地存储，刷新页面后需重新登录");
  }
}

/**
 * Read the legacy localStorage refresh token WITHOUT deleting it.
 *
 * Returns:
 *   string | null: the token, or null when there is none.
 *
 * Notes:
 *   The legacy ACCESS token is deleted eagerly here: it is a credential sitting in
 *   localStorage, it is never used (the server issues a fresh one), and leaving it
 *   behind is exactly what this change exists to prevent.
 *
 *   The legacy REFRESH token is deliberately NOT deleted. It is sent once as a
 *   body fallback so a browser signed in before this change survives the deploy.
 *   Deleting it on read would make a transient network failure unrecoverable — the
 *   operator would be signed out by a dropped packet. :func:`setSession` removes it
 *   on success, which is the moment the cookie has taken over and the fallback is
 *   no longer needed.
 */
export function peekLegacyRefreshToken(): string | null {
  try {
    localStorage.removeItem(LEGACY_ACCESS_KEY);
    return localStorage.getItem(LEGACY_REFRESH_KEY);
  } catch {
    return null;
  }
}

/**
 * Clear the reader session only.
 *
 * Leaves any admin session intact — the operator may also be a reader in the same
 * browser, and reader sign-out must not evict them. The admin half lives in
 * `adminToken.ts` with its own memory slot and storage key.
 */
export function clearTokens(): void {
  accessToken = null;
  try {
    localStorage.removeItem(USER_KEY);
    localStorage.removeItem(LEGACY_ACCESS_KEY);
    localStorage.removeItem(LEGACY_REFRESH_KEY);
  } catch {
    // Nothing actionable; the in-memory token is already cleared.
  }
}
