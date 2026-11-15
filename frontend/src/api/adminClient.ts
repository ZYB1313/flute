/**
 * The admin console's axios instance — separate from `api/client.ts`.
 *
 * Why a second instance instead of a flag on the first: the two audiences have
 * different tokens, different refresh handling, different sign-out targets, and
 * different failure semantics (a reader 401 means "go sign in again", an admin
 * 401 means "the console session ended"). Threading an `isAdmin` flag through
 * every interceptor branch of `client.ts` would mean each of those concerns
 * exists in two shapes in one file, which is exactly how the two sessions end up
 * interfering. Two small files, each with one job.
 *
 * It reuses the reader client's *error normalisation* (`toApiError`) so a caller
 * in either half of the app gets the same `ApiError` shape — one place knows how
 * to turn an axios failure into a message plus a trace id.
 */

import axios, {
  type AxiosError,
  type AxiosInstance,
  type AxiosResponse,
} from "axios";

import {
  clearAdminTokens,
  getAdminAccessToken,
  peekLegacyAdminRefreshToken,
  setAdminSession,
} from "./adminToken";
import { ApiError, toApiError } from "./client";
import type { ErrorEnvelope, OkEnvelope, SessionOut } from "./types";

declare module "axios" {
  export interface AxiosRequestConfig {
    /** Set once a request has been replayed after a successful refresh. */
    _adminReplayed?: boolean;
    /** Set on the refresh call itself, which must never trigger a refresh. */
    _adminIsRefresh?: boolean;
  }
}

const BASE_URL: string = import.meta.env.VITE_API_BASE_URL || "/api/v1";

type AdminSignOutHandler = () => void;
let onAdminSignOut: AdminSignOutHandler | null = null;

/**
 * Register the handler invoked when the admin session cannot be recovered.
 *
 * Args:
 *   handler: called after admin tokens are cleared, or null to unregister.
 */
export function setAdminSignOutHandler(handler: AdminSignOutHandler | null): void {
  onAdminSignOut = handler;
}

export const adminHttp: AxiosInstance = axios.create({
  baseURL: BASE_URL,
  timeout: 30_000,
  // See client.ts: cookies carry the refresh token, so every request must opt into
  // credentials for the browser to attach them.
  withCredentials: true,
});

// ---------------------------------------------------------------------------
// refresh
// ---------------------------------------------------------------------------

let adminRefreshInFlight: Promise<boolean> | null = null;

async function doAdminRefresh(): Promise<boolean> {
  // Migration-only body: a console signed in before the cookie change still holds
  // its refresh token in localStorage. The cookie wins server-side when both are
  // present, so this cannot override a live session.
  const legacy = peekLegacyAdminRefreshToken();
  const body = legacy ? { refresh_token: legacy } : {};
  try {
    // The same `/auth/refresh` route the reader uses. The AUDIENCE parameter is
    // what makes it safe to share: one browser can hold both cookies (an operator
    // who is also a reader), and the parameter says which one to rotate. Omitting
    // it would default to the reader audience and read the wrong cookie -- the
    // console would fail to refresh for anyone who is also signed in as a reader.
    //
    // The token itself is still verified server-side (signature, expiry, session
    // row, idle budget), and the audience actually issued is read from the session
    // row, so this parameter selects a cookie rather than granting anything.
    const res = await adminHttp.post<OkEnvelope<SessionOut>>(
      "/auth/refresh",
      body,
      { params: { audience: "kb-site-admin" }, _adminIsRefresh: true },
    );
    const data = res.data;
    if (data && data.code === 0 && data.data) {
      const session = data.data;
      setAdminSession(session.access_token, session.user);
      return true;
    }
    return false;
  } catch {
    // A failed refresh is not an error to report: the caller falls through to
    // sign-out, which is the correct outcome.
    return false;
  }
}

function tryAdminRefresh(): Promise<boolean> {
  if (adminRefreshInFlight === null) {
    adminRefreshInFlight = doAdminRefresh().finally(() => {
      adminRefreshInFlight = null;
    });
  }
  return adminRefreshInFlight;
}

function adminSignOut(): void {
  clearAdminTokens();
  if (onAdminSignOut) {
    onAdminSignOut();
  }
}

// ---------------------------------------------------------------------------
// interceptors
// ---------------------------------------------------------------------------

adminHttp.interceptors.request.use((config) => {
  const token = getAdminAccessToken();
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

adminHttp.interceptors.response.use(
  (response) => response,
  async (error: AxiosError<ErrorEnvelope>) => {
    const config = error.config;
    const status = error.response?.status ?? 0;

    if (status === 401) {
      if (config?._adminIsRefresh) {
        adminSignOut();
        return Promise.reject(error);
      }
      if (config && !config._adminReplayed) {
        const refreshed = await tryAdminRefresh();
        if (refreshed) {
          config._adminReplayed = true;
          const token = getAdminAccessToken();
          if (token) {
            config.headers.Authorization = `Bearer ${token}`;
          }
          return adminHttp.request(config);
        }
      }
      adminSignOut();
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
    throw new ApiError(body.msg || "请求失败", body.code, null, res.status);
  }
  return (body ? body.data : null) as T;
}

/**
 * GET through the admin instance and unwrap.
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
export async function adminGet<T>(
  url: string,
  params?: Record<string, unknown>,
): Promise<T> {
  try {
    return unwrap<T>(await adminHttp.get<OkEnvelope<T>>(url, { params }));
  } catch (err) {
    throw toApiError(err);
  }
}

/**
 * POST through the admin instance and unwrap.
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
export async function adminPost<T>(
  url: string,
  body?: Record<string, unknown>,
): Promise<T> {
  try {
    return unwrap<T>(await adminHttp.post<OkEnvelope<T>>(url, body ?? {}));
  } catch (err) {
    throw toApiError(err);
  }
}

/**
 * POST a multipart form through the admin instance and unwrap.
 *
 * Separate from `adminPost` rather than a flag on it: JSON and multipart need
 * different serialisation, and passing a `FormData` through the JSON helper
 * would let axios set `Content-Type: application/json` on a body that is not
 * JSON — a failure that shows up as an opaque 422 from the server. Letting
 * axios derive the boundary from the FormData is the whole point of this
 * helper, so it never sets a content type itself.
 *
 * Args:
 *   url: path relative to the API base.
 *   form: the multipart body; its entries become the request fields.
 *   options.onProgress: called with a 0-100 percentage as bytes are sent.
 *     Upload-only progress — the server still has to extract and import after
 *     the last byte leaves, so 100% does not mean "done".
 *   options.timeoutMs: override for this request. A large archive over a slow
 *     uplink exceeds the instance's 30s default long before it finishes.
 *
 * Returns:
 *   Promise<T>: the envelope's `data`.
 *
 * Throws:
 *   ApiError: on any transport or business failure.
 */
export async function adminUpload<T>(
  url: string,
  form: FormData,
  options: {
    onProgress?: (percent: number) => void;
    timeoutMs?: number;
  } = {},
): Promise<T> {
  try {
    const res = await adminHttp.post<OkEnvelope<T>>(url, form, {
      // Never set the content type here: axios adds the correct
      // `multipart/form-data; boundary=...` when the body is FormData.
      timeout: options.timeoutMs ?? adminHttp.defaults.timeout,
      onUploadProgress: (event) => {
        const total = event.total;
        if (options.onProgress && total) {
          options.onProgress(Math.round((event.loaded / total) * 100));
        }
      },
    });
    return unwrap<T>(res);
  } catch (err) {
    throw toApiError(err);
  }
}

/**
 * PUT through the admin instance and unwrap.
 *
 * Args:
 *   url: path relative to the API base.
 *   body: JSON payload.
 *
 * Returns:
 *   Promise<T>: the envelope's `data`.
 *
 * Throws:
 *   ApiError: on any transport or business failure.
 */
export async function adminPut<T>(
  url: string,
  body?: Record<string, unknown>,
): Promise<T> {
  try {
    return unwrap<T>(await adminHttp.put<OkEnvelope<T>>(url, body ?? {}));
  } catch (err) {
    throw toApiError(err);
  }
}

/**
 * DELETE through the admin instance and unwrap.
 *
 * Added for I13/I15: deleting a node (soft) and removing a tag are genuine
 * deletions, and expressing them as POST would misrepresent the operation to
 * every cache and proxy in between — the same reasoning as the reader-side
 * `apiDelete`.
 *
 * Args:
 *   url: path relative to the API base, including any query string.
 *
 * Returns:
 *   Promise<T>: the envelope's `data`.
 *
 * Throws:
 *   ApiError: on any transport or business failure.
 */
export async function adminDelete<T>(url: string): Promise<T> {
  try {
    return unwrap<T>(await adminHttp.delete<OkEnvelope<T>>(url));
  } catch (err) {
    throw toApiError(err);
  }
}

/**
 * PATCH through the admin instance and unwrap.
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
export async function adminPatch<T>(
  url: string,
  body?: Record<string, unknown>,
): Promise<T> {
  try {
    return unwrap<T>(await adminHttp.patch<OkEnvelope<T>>(url, body ?? {}));
  } catch (err) {
    throw toApiError(err);
  }
}
