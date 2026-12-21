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
  type AxiosRequestConfig,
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
    /** Set on the boot confirmation (/auth/me): transient refresh failures get one retry. */
    _bootProbe?: boolean;
  }
}

/**
 * The silent refresh reached NO verdict (timeout / 5xx / 429) — distinct from a
 * refusal. Carries the original request's HTTP status so callers can still read
 * it, but `transient` is the load-bearing field: the session was never judged,
 * so local sign-in state must be kept.
 */
export class TransientRefreshError extends Error {
  readonly transient = true as const;
  readonly httpStatus: number | null;

  constructor(httpStatus: number | null) {
    super("会话确认暂时不可用");
    this.name = "TransientRefreshError";
    this.httpStatus = httpStatus;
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
  /** 邮箱已注册（注册/试用注册 409）：登录页据此切回登录并保留邮箱。 */
  EMAIL_ALREADY_REGISTERED: 40115,
  EMAIL_NOT_REGISTERED: 40116,
  LICENSE_EXPIRED: 40301,
  LICENSE_REVOKED: 40302,
  NO_LICENSE: 40303,
  SPACE_FORBIDDEN: 40304,
  NODE_NOT_FOUND: 40401,
  /** v1.9 试用到期：拦截器据此弹常驻到期弹窗。 */
  ACCOUNT_EXPIRED: 40311,
  /** v1.9 试用态自建库锁定：拦截器据此跳试用锁落地页。 */
  TRIAL_BLOCKED: 40312,
  /** v1.9 试用每日 AI 额度用完：拦截器据此提示限额文案。 */
  AI_DAILY_LIMIT: 42901,
  /** V2.0.0 刷题试用额度用完（两小模式各 5 道，终身制）：视图据此弹购买激活码弹窗。 */
  SOLVE_TRIAL_LIMIT: 40313,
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

let refreshInFlight: Promise<RefreshOutcome> | null = null;

/**
 * Result of one silent-refresh attempt.
 *
 * "failed" and "transient" are deliberately different: a server that REFUSED the
 * session (401/403 — revoked, expired, disabled) means sign-out is correct, while
 * a timeout / dropped connection / 5xx / 429 says nothing about the session. The
 * old boolean collapsed the two, so one flaky request during a page reload signed
 * the reader out even though their 30-day session was perfectly alive.
 */
type RefreshOutcome = "ok" | "failed" | "transient";

async function doRefresh(): Promise<RefreshOutcome> {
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
      return "ok";
    }
    return "failed";
  } catch (err) {
    const status = axios.isAxiosError(err) ? (err.response?.status ?? 0) : 0;
    // 401/403: the server looked at the session and refused it — terminal.
    if (status === 401 || status === 403) {
      return "failed";
    }
    // No response (timeout, offline, DNS) or a server-side/ratelimit error: the
    // session was never judged. Keep the local state and let the caller retry.
    return "transient";
  }
}

/**
 * Refresh the access token, coalescing concurrent callers onto one request.
 *
 * 导出给 SSE 通道（aiStream/quiz/feynman 的原生 fetch）复用：它们绕过 axios
 * 拦截器，但 401 时必须走同一条静默刷新链路，而不是直接判「登录失效」。
 *
 * Returns:
 *   Promise<RefreshOutcome>: "ok" when a fresh access token is now stored,
 *   "failed" when the server refused the session, "transient" when the attempt
 *   could not reach a verdict.
 */
export function tryRefresh(): Promise<RefreshOutcome> {
  if (refreshInFlight === null) {
    refreshInFlight = doRefresh().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

/**
 * Attempt a silent refresh for the boot path, retrying transient failures once.
 *
 * Exported for `stores/auth.ts::boot()`: a reload must not sign the reader out
 * because ONE refresh request hit a timeout or a 429. A refusal ("failed") is
 * returned immediately — retrying a revoked session only wastes a round trip.
 *
 * Returns:
 *   Promise<RefreshOutcome>: the verdict of the last attempt.
 */
export async function tryRefreshForBoot(): Promise<RefreshOutcome> {
  const first = await tryRefresh();
  if (first !== "transient") {
    return first;
  }
  return tryRefresh();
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
        // The boot confirmation gets one extra chance on transient failures:
        // it is the request that decides "signed in or not" after a reload,
        // and a single dropped packet must not answer that question.
        const outcome = config._bootProbe ? await tryRefreshForBoot() : await tryRefresh();
        if (outcome === "ok") {
          config._replayed = true;
          const token = getAccessToken();
          if (token) {
            config.headers.Authorization = `Bearer ${token}`;
          }
          return http.request(config);
        }
        if (outcome === "transient") {
          // The refresh never reached a verdict (timeout / 5xx / 429). The
          // session may be perfectly alive; signing out here is what made a
          // flaky network look like "刷新就登出". Reject this one request and
          // keep the local session — the next call retries the refresh.
          // A dedicated error type lets boot() tell "no verdict" apart from a
          // real refusal: the original 401 alone would read as "refused".
          return Promise.reject(new TransientRefreshError(status || null));
        }
      }
      signOut();
    }

    // v1.9：按业务码分发（后端是唯一的锁，这里只做表现层联动）。
    const bizCode = error.response?.data?.code;
    if (bizCode === ErrCode.ACCOUNT_EXPIRED) {
      // 到期：触发常驻弹窗。延迟 import 避免 client↔store 循环依赖。
      void import("@/stores/access").then(({ useAccessStore }) => {
        useAccessStore().onAccountExpired();
      });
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
      body?.msg || friendlyHttpMessage(res?.status, err.code),
      code,
      trace,
      res?.status ?? null,
    );
  }
  const message = err instanceof Error ? err.message : String(err);
  return new ApiError(message, -1, null, null);
}

/**
 * v1.6 需求10：后端没带人话文案（nginx HTML 错误页、网关超时等）时，
 * 按状态码/网络错误类型给出可读原因，绝不把 axios 英文或纯错误码甩给用户。
 *
 * Args:
 *   status: HTTP 状态码（无响应时 undefined）。
 *   errCode: axios 错误码（ECONNABORTED / ERR_NETWORK 等）。
 *
 * Returns:
 *   string: 人话原因。
 */
export function friendlyHttpMessage(status?: number, errCode?: string): string {
  if (status === undefined) {
    if (errCode === "ECONNABORTED") return "请求超时：网络或服务响应过慢，请稍后重试";
    return "网络连接失败：请检查网络后重试";
  }
  const map: Record<number, string> = {
    400: "请求参数有误：请检查输入后重试",
    401: "登录状态已失效：请重新登录",
    403: "没有访问权限：当前账号无权执行该操作",
    404: "请求的内容不存在或已被删除",
    409: "与现有数据冲突：请刷新后重试",
    413: "上传内容过大：请压缩或拆分文件后重试",
    429: "操作过于频繁：请稍后再试",
    500: "服务器内部错误：请稍后重试，若持续出现请联系管理员",
    502: "服务暂时不可用（网关错误）：请稍后重试",
    503: "服务暂时不可用：可能正在维护，请稍后重试",
    504: "服务响应超时：请稍后重试",
  };
  return map[status] ?? `请求失败（HTTP ${status}）：请稍后重试`;
}

/**
 * GET and unwrap.
 *
 * Args:
 *   url: path relative to the API base.
 *   params: query string values; axios omits undefined entries.
 *   config: extra axios config (e.g. the `_bootProbe` flag). Optional; existing
 *     callers are unaffected.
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
  config?: AxiosRequestConfig,
): Promise<T> {
  try {
    return unwrap<T>(await http.get<OkEnvelope<T>>(url, { params, ...config }));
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
 *   config: optional per-request overrides (e.g. `timeout` for slow AI
 *     endpoints whose server-side budget exceeds the global 30s default).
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
  config?: AxiosRequestConfig,
): Promise<T> {
  try {
    return unwrap<T>(await http.post<OkEnvelope<T>>(url, body ?? {}, config));
  } catch (err) {
    throw toApiError(err);
  }
}

/** PUT a complete resource and unwrap (used by the account project snapshot). */
export async function apiPut<T>(
  url: string,
  body: Record<string, unknown>,
  config?: AxiosRequestConfig,
): Promise<T> {
  try {
    return unwrap<T>(await http.put<OkEnvelope<T>>(url, body, config));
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
