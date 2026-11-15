/**
 * The single axios instance every API call goes through.
 *
 * Three responsibilities, all of which belong here rather than in callers:
 *
 * 1. **Envelope unwrapping.** The backend answers `{code, msg, data}` on
 *    success and `{code, msg, trace_id}` on failure, and an HTTP 200 can still
 *    carry a business failure. Callers therefore receive `data` directly and
 *    never re-check `code`.
 * 2. **One silent refresh.** An expired access token is refreshed exactly once
 *    and the original request replayed, so a 15-minute token lifetime is
 *    invisible to the user. Concurrent 401s share a single in-flight refresh
 *    rather than each firing their own -- N parallel requests would otherwise
 *    produce N refreshes and N-1 rotated-out tokens.
 * 3. **trace_id propagation.** Every failure carries the server's trace id so
 *    a user reporting "搜索报错了" can hand over something an admin can grep
 *    for in the access log.
 *
 * `signOut` is a callback registered by the auth store rather than a direct
 * import: this module sits below the stores, and importing one from here would
 * create the exact cycle `api/token.ts` exists to avoid.
 */

import axios, {
  type AxiosError,
  type AxiosInstance,
  type AxiosResponse,
} from "axios";

import {
  clearTokens,
  getAccessToken,
  peekLegacyRefreshToken,
  setSession,
} from "./token";
import type { ErrorEnvelope, OkEnvelope, SessionOut } from "./types";

// Augmenting the BASE config (which InternalAxiosRequestConfig extends) makes
// the flags visible both when constructing a request and when reading
// `error.config` back inside the interceptor.
declare module "axios" {
  export interface AxiosRequestConfig {
    /** Set once a request has been replayed after a successful refresh. */
    _replayed?: boolean;
    /** Set on the refresh call itself, which must never trigger a refresh. */
    _isRefresh?: boolean;
  }
}

/** A failure carrying the backend's business code and trace id. */
export class ApiError extends Error {
  /** Business error code, e.g. 40301 for an expired licence. */
  readonly code: number;
  /** Server-side correlation id, for support reports. */
  readonly traceId: string | null;
  /** HTTP status when the failure came off the wire, else null. */
  readonly httpStatus: number | null;

  constructor(
    message: string,
    code: number,
    traceId: string | null,
    httpStatus: number | null,
  ) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.traceId = traceId;
    this.httpStatus = httpStatus;
  }
}

/** Well-known business codes the UI branches on. */
export const ErrCode = {
  UNAUTHENTICATED: 40100,
  TOKEN_EXPIRED: 40101,
  TOKEN_INVALID: 40102,
  SESSION_REVOKED: 40103,
  EMAIL_NOT_REGISTERED: 40116,
  LICENSE_EXPIRED: 40301,
  LICENSE_REVOKED: 40302,
  NO_LICENSE: 40303,
  SPACE_FORBIDDEN: 40304,
  NODE_NOT_FOUND: 40401,
} as const;

export const BASE_URL: string = import.meta.env.VITE_API_BASE_URL || "/api/v1";

type SignOutHandler = () => void;
let onSignOut: SignOutHandler | null = null;

/**
 * Register the handler invoked when the session cannot be recovered.
 *
 * Args:
 *   handler: called after tokens are cleared, or null to unregister.
 */
export function setSignOutHandler(handler: SignOutHandler | null): void {
  onSignOut = handler;
}

export const http: AxiosInstance = axios.create({
  baseURL: BASE_URL,
  timeout: 30_000,
  // Send cookies on every request. The refresh token is an HttpOnly cookie scoped
  // to the API path, so the browser attaches it automatically -- but only when the
  // client opts into credentials. Same-origin requests carry cookies by default;
  // this is what makes a cross-origin deployment (API on a different host) work
  // too, and the backend already sets `allow_credentials=True` with an explicit
  // origin list rather than `*`.
  withCredentials: true,
});

// ---------------------------------------------------------------------------
// refresh
// ---------------------------------------------------------------------------

let refreshInFlight: Promise<boolean> | null = null;

async function doRefresh(): Promise<boolean> {
  // The refresh token lives in an HttpOnly cookie the browser attaches on its own,
  // so there is nothing to read here. The ONLY body case is migration: a browser
  // signed in before the cookie change still has a refresh token in localStorage,
  // and sending it once lets that session survive the deploy. The server prefers
  // the cookie when both are present, so this never overrides a live cookie.
  const legacy = peekLegacyRefreshToken();
  const body = legacy ? { refresh_token: legacy } : {};
  try {
    const res = await http.post<OkEnvelope<SessionOut>>(
      "/auth/refresh",
      body,
      // The reader client always refreshes the READER session. Naming the audience
      // is required: one browser can hold both cookies (an operator who is also a
      // reader), and without this the shared endpoint cannot know which to rotate.
      { params: { audience: "kb-site-user" }, _isRefresh: true },
    );
    const data = res.data;
    if (data && data.code === 0 && data.data) {
      const session = data.data;
      // Access token to memory, projection to localStorage. No refresh token is
      // handled here -- it arrived as a cookie and stays one.
      setSession(session.access_token, session.user);
      return true;
    }
    return false;
  } catch {
    // A failed refresh is not an error to report: the caller falls through to
    // sign-out, which is the correct user-facing outcome.
    return false;
  }
}

/**
 * Refresh the access token, coalescing concurrent callers onto one request.
 *
 * Returns:
 *   Promise<boolean>: true when a fresh access token is now stored.
 */
function tryRefresh(): Promise<boolean> {
  if (refreshInFlight === null) {
    refreshInFlight = doRefresh().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

function signOut(): void {
  clearTokens();
  if (onSignOut) {
    onSignOut();
  }
}

// ---------------------------------------------------------------------------
// interceptors
// ---------------------------------------------------------------------------

http.interceptors.request.use((config) => {
  const token = getAccessToken();
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

http.interceptors.response.use(
  (response) => response,
  async (error: AxiosError<ErrorEnvelope>) => {
    const config = error.config;
    const status = error.response?.status ?? 0;

    if (status === 401) {
      // The refresh call failing is terminal: there is nothing left to try.
      if (config?._isRefresh) {
        signOut();
        return Promise.reject(error);
      }
      // One replay per request. Without `_replayed` a request that keeps
      // getting 401 (revoked session, clock skew) would loop forever.
      if (config && !config._replayed) {
        const refreshed = await tryRefresh();
        if (refreshed) {
          config._replayed = true;
          const token = getAccessToken();
          if (token) {
            config.headers.Authorization = `Bearer ${token}`;
          }
          return http.request(config);
        }
      }
      signOut();
    }
    return Promise.reject(error);
  },
);

// ---------------------------------------------------------------------------
// envelope handling
// ---------------------------------------------------------------------------

function unwrap<T>(res: AxiosResponse<OkEnvelope<T>>): T {
  const body = res.data;
  if (body && typeof body.code === "number" && body.code !== 0) {
    // HTTP 200 carrying a business failure: the backend does this for cases
    // where the transport succeeded but the operation did not.
    throw new ApiError(body.msg || "请求失败", body.code, null, res.status);
  }
  return (body ? body.data : null) as T;
}

/**
 * Convert anything thrown by the stack into an ApiError with a trace id.
 *
 * Args:
 *   err: an ApiError, an AxiosError, or an unexpected exception.
 *
 * Returns:
 *   ApiError: always safe to read `.message`, `.code` and `.traceId` from.
 */
export function toApiError(err: unknown): ApiError {
  if (err instanceof ApiError) {
    return err;
  }
  if (axios.isAxiosError(err)) {
    const res = err.response;
    const body = res?.data as ErrorEnvelope | undefined;
    const code = typeof body?.code === "number" ? body.code : (res?.status ?? 0) * 100;
    const header = res?.headers?.["x-request-id"];
    const trace =
      body?.trace_id || (typeof header === "string" ? header : null) || null;
    return new ApiError(
      body?.msg || err.message || "网络请求失败",
      code,
      trace,
      res?.status ?? null,
    );
  }
  const message = err instanceof Error ? err.message : String(err);
  return new ApiError(message, -1, null, null);
}

/**
 * GET and unwrap.
 *
 * Args:
 *   url: path relative to the API base.
 *   params: query string values; axios omits undefined entries.
 *
 * Returns:
 *   Promise<T>: the envelope's `data`.
 *
 * Throws:
 *   ApiError: on any transport or business failure.
 */
export async function apiGet<T>(
  url: string,
  params?: Record<string, unknown>,
): Promise<T> {
  try {
    return unwrap<T>(await http.get<OkEnvelope<T>>(url, { params }));
  } catch (err) {
    throw toApiError(err);
  }
}

/**
 * POST and unwrap.
 *
 * Args:
 *   url: path relative to the API base.
 *   body: JSON payload, or undefined for an empty body.
 *
 * Returns:
 *   Promise<T>: the envelope's `data`.
 *
 * Throws:
 *   ApiError: on any transport or business failure.
 */
export async function apiPost<T>(
  url: string,
  body?: Record<string, unknown>,
): Promise<T> {
  try {
    return unwrap<T>(await http.post<OkEnvelope<T>>(url, body ?? {}));
  } catch (err) {
    throw toApiError(err);
  }
}

/**
 * DELETE and unwrap.
 *
 * Added for C8's 「一键清空个人学习数据」: the endpoint is a DELETE (it removes
 * rows), and expressing it as a POST would misrepresent the operation to every
 * cache and proxy in between. Same envelope handling and same ApiError conversion
 * as the other verbs, so callers get one error shape regardless of method.
 *
 * Args:
 *   url: path relative to the API base, including any query string. The caller
 *     owns the query because the confirmation flag is part of the contract, not
 *     a transport detail.
 *
 * Returns:
 *   Promise<T>: the envelope's `data`.
 *
 * Throws:
 *   ApiError: on any transport or business failure.
 */
export async function apiDelete<T>(url: string): Promise<T> {
  try {
    return unwrap<T>(await http.delete<OkEnvelope<T>>(url));
  } catch (err) {
    throw toApiError(err);
  }
}

/**
 * PATCH and unwrap.
 *
 * Added for I1's 批注编辑: the endpoint changes ONE field of an existing row,
 * which is what PATCH means. Expressing it as PUT would claim the whole
 * resource is being replaced -- and a future handler honouring that claim
 * would wipe the anchor fields the client did not send.
 *
 * Args:
 *   url: path relative to the API base.
 *   body: JSON payload with the fields to change.
 *
 * Returns:
 *   Promise<T>: the envelope's `data`.
 *
 * Throws:
 *   ApiError: on any transport or business failure.
 */
export async function apiPatch<T>(
  url: string,
  body?: Record<string, unknown>,
): Promise<T> {
  try {
    return unwrap<T>(await http.patch<OkEnvelope<T>>(url, body ?? {}));
  } catch (err) {
    throw toApiError(err);
  }
}
