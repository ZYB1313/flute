/**
 * Admin console endpoints, one function per route.
 *
 * Thin wrappers for the same reason `api/auth.ts` is thin: call sites deal in
 * typed domain values, and a backend route rename breaks HERE — in one place,
 * at compile time — instead of scattering 404s across every admin page. Every
 * path below was checked against the mounted router
 * (`backend/app/api/v1/admin/{config,afdian}.py`, `auth.py`).
 *
 * These go through `adminHttp`, not the reader's `http`: they carry the admin
 * audience token and sign out to the console, not the reading site.
 */

import { adminDelete, adminGet, adminPost, adminPut, adminUpload } from "./adminClient";
import type {
  AdminConfigOut,
  AdminSpaceOut,
  AfdianConnTestOut,
  AfdianOrder,
  AfdianOrderDetail,
  AfdianOrderPage,
  AfdianSyncOut,
  CodePoolGenerateOut,
  CodePoolStatus,
  ConfigWriteOut,
  ImportReport,
  IssuedCode,
  PaymentOrderDetail,
  PaymentOrderPage,
  PublicSiteConfig,
  ConfirmOut,
  UploadBatchOut,
} from "./adminTypes";
import type { AdminTotpEnrolOut, AdminTotpStatusOut, UserOut } from "./types";

// ---------------------------------------------------------------------------
// configuration (E8)
// ---------------------------------------------------------------------------

/**
 * Read every stored config row, secrets masked.
 *
 * Returns:
 *   Promise<AdminConfigOut>: `{items, notice_board}`.
 */
export function getAllConfig(): Promise<AdminConfigOut> {
  return adminGet<AdminConfigOut>("/admin/config");
}

/**
 * Write several config values at once (all-or-nothing).
 *
 * Args:
 *   values: key to value. A masked secret submitted unchanged is ignored, so a
 *     form can send back the whole object without clobbering a credential.
 *
 * Returns:
 *   Promise<ConfigWriteOut>: the keys written plus the refreshed public
 *   projection, so the caller needs no second request.
 */
export function putConfig(values: Record<string, unknown>): Promise<ConfigWriteOut> {
  return adminPut<ConfigWriteOut>("/admin/config", { values });
}

/**
 * Preview exactly what the login page will receive.
 *
 * Exists so an operator can confirm a credential is NOT leaking to the public
 * surface before publishing, rather than finding out afterwards in the browser's
 * network tab.
 *
 * Returns:
 *   Promise<PublicSiteConfig>: the public projection with the sanitised board.
 */
export function getPublicPreview(): Promise<PublicSiteConfig> {
  return adminGet<PublicSiteConfig>("/admin/config/public-preview");
}

/** 测试邮件结果。 */
export interface TestMailOut {
  sent: boolean;
  backend: string;
}

/**
 * 用当前保存的邮件配置真发一封测试信。
 *
 * 收到即证明整条发信链路通；失败时错误原因直接返回给后台显示。
 */
export function sendTestMail(to: string): Promise<TestMailOut> {
  return adminPost<TestMailOut>("/admin/config/test-mail", { to });
}

/** 验证码连通性自检结果。 */
export interface CaptchaCheckOut {
  reachable: boolean;
  config_ok: boolean;
  code: string;
  message: string;
}

/**
 * 不弹滑块，直接探测验证码配置是否正确。
 *
 * 后端用故意非法的参数问阿里云：走到业务判定层即证明密钥与签名正确。
 */
export function checkCaptcha(): Promise<CaptchaCheckOut> {
  return adminPost<CaptchaCheckOut>("/admin/config/captcha-check");
}

// ---------------------------------------------------------------------------
// afdian sales channel
// ---------------------------------------------------------------------------

/**
 * List sales orders, newest first.
 *
 * Args:
 *   params: page/size, plus an optional `status` filter (e.g. `pending_email`
 *     to see only orders awaiting an address).
 *
 * Returns:
 *   Promise<AfdianOrderPage>: paginated projections; code plaintext absent.
 */
export function listOrders(params?: {
  page?: number;
  size?: number;
  status?: string;
}): Promise<AfdianOrderPage> {
  return adminGet<AfdianOrderPage>("/admin/afdian/orders", params);
}

/**
 * Read one order in full, including the raw platform payload.
 *
 * Args:
 *   orderId: the local order id.
 *
 * Returns:
 *   Promise<AfdianOrderDetail>: the projection plus `raw_payload`.
 */
export function getOrder(orderId: string): Promise<AfdianOrderDetail> {
  return adminGet<AfdianOrderDetail>(`/admin/afdian/orders/${orderId}`);
}

/**
 * Bind an email to a parked order and mint its code.
 *
 * The manual recovery path for a paid order from which no address could be
 * parsed. Returns the plaintext code once.
 *
 * Args:
 *   orderId: the local order id.
 *   payload: the address plus optional code-shape overrides.
 *
 * Returns:
 *   Promise<IssuedCode>: the minted code, cleartext.
 */
export function bindOrderEmail(
  orderId: string,
  payload: {
    email: string;
    code_length?: number;
    code_kind?: "full" | "trial" | "internal";
    code_expire_days?: number;
  },
): Promise<IssuedCode> {
  return adminPost<IssuedCode>(
    `/admin/afdian/orders/${orderId}/bind-email`,
    payload as Record<string, unknown>,
  );
}

/**
 * Pull recent orders from the platform and intake anything new.
 *
 * Args:
 *   payload: a page to pull, or one `out_trade_no` to resolve.
 *
 * Returns:
 *   Promise<AfdianSyncOut>: counts plus the newly-intaken orders with codes.
 */
export function syncOrders(payload: {
  page?: number;
  out_trade_no?: string;
}): Promise<AfdianSyncOut> {
  return adminPost<AfdianSyncOut>("/admin/afdian/sync", payload);
}

/**
 * Record a payment that arrived outside afdian and mint its code.
 *
 * Reuses the same minting path as a platform order, so the buyer can retrieve
 * it through the public `/site/my-codes` endpoint exactly like a paid one.
 *
 * Args:
 *   payload: reference, buyer address, optional amount and code shape.
 *
 * Returns:
 *   Promise<IssuedCode>: the created order and its plaintext code.
 */
export function createManualOrder(payload: {
  out_trade_no: string;
  email: string;
  total_amount?: string;
  code_length?: number;
  code_kind?: "full" | "trial" | "internal";
  code_expire_days?: number;
  note?: string;
}): Promise<IssuedCode> {
  return adminPost<IssuedCode>(
    "/admin/afdian/orders",
    payload as Record<string, unknown>,
  );
}

/**
 * Verify the stored afdian credentials against the platform.
 *
 * Returns:
 *   Promise<AfdianConnTestOut>: `{ok, user_id}`; the token is never echoed.
 */
export function testConnection(): Promise<AfdianConnTestOut> {
  return adminPost<AfdianConnTestOut>("/admin/afdian/test-connection");
}

// ---------------------------------------------------------------------------
// libraries (spaces) and zip import (E2)
// ---------------------------------------------------------------------------

/**
 * List every library, for the import target picker.
 *
 * This is the admin surface, not the reader's `GET /spaces`: it is unscoped and
 * unfiltered by licence, and it reports `is_archived` so the picker can refuse
 * an archived target. An import into an archived library would silently write
 * content nobody is routed to.
 *
 * Returns:
 *   Promise<AdminSpaceOut[]>: all libraries in display order.
 */
export function listAdminSpaces(): Promise<AdminSpaceOut[]> {
  return adminGet<AdminSpaceOut[]>("/admin/spaces");
}

/**
 * Upload a zip archive and import it into one library.
 *
 * The import is incremental: a file whose sha256 matches the stored node is
 * skipped, a changed file updates the existing node, and a new path creates
 * one. Re-uploading the same archive is therefore a no-op rather than a
 * duplicate — which is what makes "just upload it again after fixing one
 * note" a safe thing for an operator to do.
 *
 * Args:
 *   file: the archive. Only `.md` and `.base` entries become documents;
 *     anything else is reported as skipped.
 *   spaceId: target library.
 *   options.publish: when true (the default) new documents go live at once and
 *     every reader whose licence covers the library sees them. Pass false to
 *     stage them as drafts for review first.
 *   options.onProgress: upload percentage, 0-100. Reaching 100 means the bytes
 *     arrived, NOT that the import finished — extraction, diffing and parsing
 *     all happen after that, and the promise resolves only when the server
 *     reports the outcome.
 *
 * Returns:
 *   Promise<ImportUploadOut>: 默认走**后台导入**，返回 `batch_id` 与
 *   `dispatched`，调用方据此轮询 `/imports/{id}/progress`。带 `sync=true`
 *   时才返回完整的 per-file 报告（小库与自动化测试用）。
 *
 * Throws:
 *   ApiError: on transport or business failure, including a rejected archive
 *     (an entry with an absolute path or a `..` component is a 400).
 */
export function uploadImportZip(
  file: File,
  spaceId: string,
  options: {
    publish?: boolean;
    onProgress?: (percent: number) => void;
    /** 当场导入而非派发后台。默认 false（后台），2G 机器上应始终保持后台。 */
    sync?: boolean;
  } = {},
): Promise<ImportReport & { batch_id?: string; dispatched?: boolean; message?: string }> {
  const form = new FormData();
  form.append("file", file);
  return adminUpload<ImportReport & { batch_id?: string; dispatched?: boolean; message?: string }>(
    // `space_id` and `publish` are query parameters on the route, not form
    // fields: FastAPI reads them from the query string, and putting them in the
    // multipart body would leave them at their defaults.
    `/admin/imports?space_id=${encodeURIComponent(spaceId)}&publish=${
      options.publish === false ? "false" : "true"
    }${options.sync ? "&sync=true" : ""}`,
    form,
    { onProgress: options.onProgress },
  );
}

/**
 * List import batches, newest first.
 *
 * Returns:
 *   Promise<UploadBatchOut[]>: the import history shown under the uploader.
 */
export function listImportBatches(): Promise<UploadBatchOut[]> {
  return adminGet<UploadBatchOut[]>("/admin/imports");
}

/**
 * Read the stored report of one import batch.
 *
 * The report is immutable once written: there is no endpoint to edit it, so
 * what an operator sees here is what the import actually did.
 *
 * Args:
 *   batchId: the batch to inspect.
 *
 * Returns:
 *   Promise<ImportReport>: the per-file outcome of that batch.
 */
export function getImportReport(batchId: string): Promise<ImportReport> {
  return adminGet<ImportReport>(`/admin/imports/${batchId}/report`);
}

// ---------------------------------------------------------------------------
// console session
// ---------------------------------------------------------------------------

/**
 * Revoke the current admin session server-side.
 *
 * Lives HERE rather than in `api/auth.ts` even though its path is under
 * `/auth`, because of which client carries it: `api/auth.ts` helpers go through
 * the reader's `http` instance, which attaches the **user**-audience token. The
 * route resolves its principal via `CurrentAdmin`, so a user token would be
 * rejected outright and the console would appear to sign out while the session
 * row stayed live until expiry.
 *
 * `adminLogin` stays in `api/auth.ts`: a login carries no token yet, so either
 * client works and it belongs with the other credential flows.
 *
 * Returns:
 *   Promise<{revoked}>: whether a session row was actually revoked.
 */
export function adminLogout(): Promise<{ revoked: boolean }> {
  return adminPost<{ revoked: boolean }>("/auth/admin/logout", {});
}

/**
 * Fetch the authenticated admin's projection.
 *
 * The console counterpart of `me()`. Used on boot to confirm a stored admin
 * session is still valid server-side — a token in localStorage may be revoked,
 * expired past the refresh window, or belong to a disabled account, none of
 * which is knowable offline. Goes through `adminGet` so it carries the admin
 * token; a user token would be rejected by `CurrentAdmin`.
 *
 * Returns:
 *   Promise<UserOut>: id, email, role and licence state.
 */
export function adminMe(): Promise<UserOut> {
  return adminGet<UserOut>("/auth/admin/me");
}

// Re-exported for callers that only need the order row shape.
export type { AfdianOrder };

// ---------------------------------------------------------------------------
// manual QR payment channel
// ---------------------------------------------------------------------------

/**
 * List payment orders, newest first.
 *
 * Args:
 *   params: page/size, plus an optional `status` filter (`pending` / `paid` /
 *     `cancelled`).
 *
 * Returns:
 *   Promise<PaymentOrderPage>: paginated projections; code plaintext absent.
 */
export function listPaymentOrders(params?: {
  page?: number;
  size?: number;
  status?: string;
}): Promise<PaymentOrderPage> {
  return adminGet<PaymentOrderPage>("/admin/payments/orders", params);
}

/**
 * Read one order in full: recorded evidence plus every callback attempt.
 *
 * The screen for "the buyer says they paid". The log shows whether a
 * confirmation was recorded, was a duplicate, or failed — which is what turns
 * a dispute into a diagnosis.
 *
 * Args:
 *   orderId: the local order id.
 *
 * Returns:
 *   Promise<PaymentOrderDetail>: the projection with `raw_response` and
 *   `callbacks`, newest first.
 */
export function getPaymentOrder(orderId: string): Promise<PaymentOrderDetail> {
  return adminGet<PaymentOrderDetail>(`/admin/payments/orders/${orderId}`);
}

/**
 * Confirm a pending manual order once the payment is verified received.
 *
 * The operator's act for the own-QR channel: the buyer scanned the site QR and
 * paid, the operator checked the money arrived, and now confirms. Restricted to
 * the manual channel and a still-pending order; idempotent and audited.
 *
 * Args:
 *   orderId: the local order id.
 *
 * Returns:
 *   Promise<ConfirmOut>: the order's status and the settlement verdict.
 */
export function confirmPaymentOrder(orderId: string): Promise<ConfirmOut> {
  return adminPost<ConfirmOut>(`/admin/payments/orders/${orderId}/confirm`, {});
}

/**
 * Report activation-code pool stock.
 *
 * An `available` count of zero means ordering will fail until codes are
 * generated — the single most important operational fact about this channel.
 *
 * Returns:
 *   Promise<CodePoolStatus>: counts per status plus a total.
 */
export function getCodePoolStatus(): Promise<CodePoolStatus> {
  return adminGet<CodePoolStatus>("/admin/payments/pool");
}

/**
 * Generate a batch of codes into the allocatable pool.
 *
 * The plaintext codes are returned here and nowhere else: only their digests are
 * stored, so this response is the operator's single chance to save them.
 *
 * Args:
 *   payload: count, tier, expiry window and an optional batch label.
 *
 * Returns:
 *   Promise<CodePoolGenerateOut>: the count, batch label and plaintext codes.
 */
export function generatePoolCodes(payload: {
  count: number;
  kind?: "full" | "trial" | "internal";
  expire_days?: number;
  label?: string;
}): Promise<CodePoolGenerateOut> {
  return adminPost<CodePoolGenerateOut>(
    "/admin/payments/pool/generate",
    payload as Record<string, unknown>,
  );
}

// ---------------------------------------------------------------------------
// self-service two-step verification
// ---------------------------------------------------------------------------
//
// All four act on the CALLING admin only — there is no endpoint for managing
// somebody else's second factor, so a stolen session cannot strip the 2FA from an
// account it does not own. These go through `adminHttp` (admin audience); the
// disable step additionally re-demands the password server-side, which is the one
// control that survives an unattended console tab.

/**
 * Read the calling admin's second-factor state.
 *
 * Returns:
 *   Promise<AdminTotpStatusOut>: `enabled`, `required`, `feature_enabled`,
 *   `pending`, and `recovery_codes_left` — a count, never the codes themselves.
 */
export function getTotpStatus(): Promise<AdminTotpStatusOut> {
  return adminGet<AdminTotpStatusOut>("/admin/security/totp");
}

/**
 * Mint a pending secret and return the provisioning data.
 *
 * Does NOT enable anything: the second factor stays inactive until
 * `confirmTotp` proves the admin can read a code from it. Calling this again
 * replaces any pending secret, which is the right behaviour for "I lost the first
 * QR code".
 *
 * Returns:
 *   Promise<AdminTotpEnrolOut>: the plaintext secret (shown once), the
 *   `otpauth://` URI and an inline PNG data URI.
 */
export function beginTotpSetup(): Promise<AdminTotpEnrolOut> {
  return adminPost<AdminTotpEnrolOut>("/admin/security/totp/setup");
}

/**
 * Activate the pending second factor once a real code proves it works.
 *
 * Args:
 *   code: a 6-digit code from the authenticator app.
 *
 * Returns:
 *   Promise<{ recovery_codes: string[] }>: the plaintext one-shot codes, shown
 *   EXACTLY once. Only digests are stored, so dismissing this response loses them.
 */
export function confirmTotp(code: string): Promise<{ recovery_codes: string[] }> {
  return adminPost<{ recovery_codes: string[] }>("/admin/security/totp/confirm", { code });
}

/**
 * Turn off the calling admin's second factor.
 *
 * Re-demands the PASSWORD even though the caller is already authenticated: a
 * stolen session cookie or an unattended browser tab reaches every other admin
 * endpoint, and must not be enough to permanently remove the second factor.
 *
 * Args:
 *   password: the admin password, re-supplied.
 *
 * Returns:
 *   Promise<{ disabled: boolean }>: whether a second factor was actually removed
 *   (false when there was none, so a double-click is not an error).
 */
export function disableTotp(password: string): Promise<{ disabled: boolean }> {
  return adminPost<{ disabled: boolean }>("/admin/security/totp/disable", { password });
}

// ---------------------------------------------------------------------------
// v4.2.0 官网宣传页页脚（联系方式与二维码）
// ---------------------------------------------------------------------------

export interface LandingContact {
  label: string;
  value: string;
  /** 只有 http(s) 与 mailto 会生效，其它值服务端置空。 */
  url: string;
}

export interface LandingFooter {
  title: string;
  items: LandingContact[];
  /** 已上传二维码的公开地址；空串表示宣传页用自带的默认图。 */
  qr_url: string;
}

export function getLandingFooter(): Promise<LandingFooter> {
  return adminGet<LandingFooter>("/admin/config/landing-footer");
}

export function saveLandingFooter(footer: Pick<LandingFooter, "title" | "items">): Promise<unknown> {
  return adminPut("/admin/config", { values: { landing_footer: footer } });
}

export function uploadLandingQr(file: File): Promise<LandingFooter> {
  const form = new FormData();
  form.append("file", file);
  return adminUpload<LandingFooter>("/admin/config/landing-qr", form);
}

export function resetLandingQr(): Promise<LandingFooter> {
  return adminDelete<LandingFooter>("/admin/config/landing-qr");
}
