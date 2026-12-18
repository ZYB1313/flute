/**
 * Admin console wire types, mirrored field-for-field from
 * `backend/app/schemas/admin.py`.
 *
 * Kept in their own file rather than appended to `api/types.ts` for the same
 * reason the backend keeps `schemas/admin.py` separate: the admin surface must
 * never share a projection with the public one by accident. A single shared
 * file invites someone to widen a public type with an admin field and ship it.
 *
 * Two shapes here deserve a note because they are security-relevant, not just
 * structural:
 *
 * - `AfdianOrderOut.code_plaintext` is typed `null` and documented as ALWAYS
 *   null. The backend keeps that field so the shape is stable, but the list and
 *   detail routes never populate it — only the three minting endpoints return a
 *   plaintext code, via `IssuedCodeOut`. Typing it as `null` means any attempt
 *   to render it is a compile error rather than a runtime surprise.
 * - `ConfigEntryOut.value` for a secret key is the mask string, never the real
 *   value, so the edit form can show "已配置" without holding a credential.
 */

import type { PageMeta } from "./types";

// ---------------------------------------------------------------------------
// public site config (read by the login/register pages)
// ---------------------------------------------------------------------------

/** The admin-editable notice shown on the login and register pages. */
export interface NoticeBoard {
  /** Whether to render the board at all. */
  enabled: boolean;
  title: string;
  /** Free text, rendered as escaped text — never as HTML. */
  body: string;
  /** http(s) target, already sanitised server-side; empty when unusable. */
  link_url: string;
  link_text: string;
}

/** The unauthenticated payload backing the login/register pages. */
export interface PublicSiteConfig {
  site_name: string;
  site_logo_url: string;
  registration_enabled: boolean;
  notice_board: NoticeBoard;
  /** Whether the afdian sales channel is switched on. */
  afdian_enabled: boolean;
  afdian_home_url: string;
  /**
   * Whether the afdian *frontend entry points* are shown. Distinct from
   * `afdian_enabled`: the channel can stay on (its webhook still serving
   * historical orders) while its buyer-facing buttons are hidden because
   * the own-QR channel is now the live one. Defaults to false (hidden).
   */
  afdian_entry_visible: boolean;
  /** Whether the own-QR purchase flow is on, so the page shows its button. */
  manual_pay_enabled: boolean;
  /** Whether the own-QR buyer-facing entry points are shown. */
  manual_pay_entry_visible: boolean;
  /**
   * Aliyun Captcha 2.0. All optional because an older backend simply omits
   * them, and an absent value must mean "off" rather than break the page.
   * The AccessKey pair is never sent here -- only these public identifiers.
   */
  captcha_enabled?: boolean;
  captcha_scene_id?: string;
  captcha_prefix?: string;
  captcha_region?: string;
  /** Referral promo terms (v1.5), public so the login page can explain them. */
  invite_enabled?: boolean;
  invite_invitee_credits?: number;
  invite_inviter_credits?: number;
  invite_inviter_cap_credits?: number;
  /** Free trial (v1.9): master switch and length, public for the login tab. */
  trial_enabled?: boolean;
  trial_days?: number;
  /**
   * V2.0.0 solve master switch, public so the top bar can hide the
   * 「大题刷题/改错题」 entries when the feature is off. Optional: an older
   * backend omits it, and an absent value means "on" (the backend endpoints
   * remain the real gate either way).
   */
  solve_enabled?: boolean;
}

// ---------------------------------------------------------------------------
// manual QR payment (own payment code, operator-confirmed)
// ---------------------------------------------------------------------------

/** A freshly created order and its payment instructions. */
export interface CreateOrderOut {
  /** Our merchant order number; used to poll status. */
  out_trade_no: string;
  status: string;
  /** The price charged, as a string to avoid float drift. */
  amount: string;
  /** The site's static payment QR image URL — not a five-minute gateway code. */
  qrcode_url: string;
  /** The payment channel; currently always "manual". */
  channel: string;
  /** Payee name shown next to the QR so the buyer can verify the recipient. */
  payee_name: string;
  /** Operator notice shown with the QR (e.g. payment remark rules). */
  notice: string;
  /** H5 URL, kept for shape stability; empty on the manual channel. */
  mobile_url: string;
  /** Order expiry (ISO string); manual orders await operator confirmation. */
  expires_at: string | null;
}

/**
 * The result of polling an order's status.
 *
 * `activation_code` is present **only once the order is paid**, and only for
 * that order's own code (migration 0017 added a reversible ciphertext so the
 * buyer can be shown what they bought). Pending/cancelled orders never carry
 * it — otherwise polling an order number would hand out unpaid goods.
 */
export interface OrderStatusOut {
  out_trade_no: string;
  status: string;
  activation_code?: string | null;
}

/** One recorded callback or query attempt, for the admin order detail view. */
export interface CallbackLogOut {
  id: number;
  direction: string;
  signature_valid: boolean;
  amount_matched: boolean | null;
  result: string;
  error_detail: string | null;
  /** Exactly what was recorded (callback payload or confirmation detail).
   * Admin-only: this is the evidence trail for a disputed payment. */
  raw_payload: string | null;
  request_ip: string | null;
  created_at: string | null;
}

/** An order as shown in the admin console. */
export interface PaymentOrderOut {
  id: string;
  channel: string;
  out_trade_no: string;
  status: string;
  buyer_email: string | null;
  amount: string | null;
  title: string | null;
  transaction_id: string | null;
  open_order_id: string | null;
  platform_status: string | null;
  code_prefix: string | null;
  code_id: string | null;
  paid_at: string | null;
  cancelled_at: string | null;
  created_at: string | null;
  /** Always null — a pool code's plaintext is unrecoverable after generation. */
  code_plaintext: null;
}

/** The plaintext codes from a pool generation run, returned exactly once. */
export interface CodePoolGenerateOut {
  count: number;
  batch: string;
  codes: string[];
}

/** `GET /admin/payments/orders` — paginated order list. */
export interface PaymentOrderPage {
  items: PaymentOrderOut[];
  meta: PageMeta;
}

/** `GET /admin/payments/orders/{id}` — one order, its evidence and log. */
export interface PaymentOrderDetail extends PaymentOrderOut {
  /** Exactly what was recorded at order time, kept for diagnosis. */
  raw_response: string | null;
  /** Every callback and confirmation attempt against this order, newest first. */
  callbacks: CallbackLogOut[];
}

/** `GET /admin/payments/pool` — activation-code stock by status. */
export interface CodePoolStatus {
  available: number;
  locked: number;
  used: number;
  expired: number;
  revoked: number;
  total: number;
}

/** `POST /admin/payments/orders/{id}/confirm` — manual confirmation outcome. */
export interface ConfirmOut {
  order_id: string;
  out_trade_no: string;
  status: string;
  result: string;
}

// ---------------------------------------------------------------------------
// buyer self-service code retrieval
// ---------------------------------------------------------------------------

/** One live activation code belonging to the buyer who asked. */
export interface BuyerCode {
  /** The order the code came from, so several orders stay distinguishable. */
  out_trade_no: string;
  /** The code in cleartext — the only endpoint that discloses one. */
  code: string;
  status: string;
  created_at: string | null;
}

/** Response of `POST /site/my-codes`. */
export interface BuyerCodesOut {
  email: string;
  /** Empty for an unknown address, deliberately indistinguishable. */
  codes: BuyerCode[];
}

// ---------------------------------------------------------------------------
// admin configuration
// ---------------------------------------------------------------------------

/** One stored config row as the admin form sees it. */
export interface ConfigEntry {
  key: string;
  /** The value, or the mask string for a secret. */
  value: unknown;
  /** Whether the value is masked, so the form can warn on overwrite. */
  is_secret: boolean;
  updated_at: string | null;
}

/** Response of `GET /admin/config`. */
export interface AdminConfigOut {
  items: ConfigEntry[];
  /** The sanitised board the login page actually renders. */
  notice_board: NoticeBoard;
}

/** Response of `PUT /admin/config`. */
export interface ConfigWriteOut {
  /** The keys that were actually written (a masked secret unchanged is skipped). */
  written: string[];
  /** The refreshed public projection, so no second request is needed. */
  public: PublicSiteConfig;
}

// ---------------------------------------------------------------------------
// afdian sales channel
// ---------------------------------------------------------------------------

/** Order lifecycle as THIS site tracks it — not the platform's numeric status. */
export type AfdianOrderStatus =
  | "unpaid"
  | "pending_email"
  | "issued"
  | "redeemed"
  | "manual";

/** An order as shown in the admin console. */
export interface AfdianOrder {
  id: string;
  out_trade_no: string;
  status: AfdianOrderStatus | string;
  /** Bound address, or null when the order is parked awaiting one. */
  buyer_email: string | null;
  /** The buyer's order note, verbatim — read when extraction failed. */
  remark: string | null;
  /** Amount paid, as a string to avoid float drift. */
  total_amount: string | null;
  show_amount: string | null;
  plan_id: string | null;
  platform_user_id: string | null;
  paid_at: string | null;
  created_at: string | null;
  /** ALWAYS null. Present only so the shape is stable; typed `null` on purpose. */
  code_plaintext: null;
  /** First 8 characters, enough to match a buyer's screenshot. */
  code_prefix: string | null;
  code_id: string | null;
}

/** `GET /admin/afdian/orders` — paginated order list. */
export interface AfdianOrderPage {
  items: AfdianOrder[];
  meta: PageMeta;
}

/** `GET /admin/afdian/orders/{id}` — one order plus the raw platform payload. */
export interface AfdianOrderDetail extends AfdianOrder {
  /** Exactly what the platform sent; the operator reads this to bind by hand. */
  raw_payload: Record<string, unknown> | null;
}

/**
 * The result of any endpoint that MINTS a code.
 *
 * The plaintext code appears here and nowhere else. The operator must relay it
 * or copy it in the moment — a later sync reports the order as a duplicate and
 * discloses nothing, though the buyer can still retrieve it by email.
 */
export interface IssuedCode {
  order_id: string;
  out_trade_no: string;
  /** The buyer's address the code is bound to. */
  email: string;
  /** The activation code, cleartext, shown once. */
  code: string;
  status: AfdianOrderStatus | string;
}

/** `POST /admin/afdian/sync` — result of pulling orders from the platform. */
export interface AfdianSyncOut {
  /** How many orders the platform returned. */
  fetched: number;
  /** How many were new to this site (duplicates excluded). */
  created: number;
  /** How many of those had a code minted immediately. */
  codes_issued: number;
  /** Newly-intaken orders, each carrying its plaintext code if one was minted. */
  orders: Array<{
    order_id: string;
    out_trade_no: string;
    status: string;
    /** Null when the order parked awaiting an address. */
    email: string | null;
    /** Null when no code was minted for this order. */
    code: string | null;
  }>;
}

/** `POST /admin/afdian/test-connection`. */
export interface AfdianConnTestOut {
  ok: boolean;
  /** Echoed for confirmation; the token is never returned. */
  user_id: string;
}

// ---------------------------------------------------------------------------
// libraries (spaces) and zip import (E2)
// ---------------------------------------------------------------------------

/**
 * One library as the console's import picker sees it.
 *
 * Wider than the reader's `SpaceOut` on purpose: it carries `is_archived`,
 * because an archived library is readable but must NOT accept an import. The
 * reader projection omits the flag — a reader never sees archived libraries at
 * all, so there is nothing for them to distinguish.
 */
export interface AdminSpaceOut {
  id: string;
  slug: string;
  name: string;
  description: string | null;
  visibility: string;
  node_count: number;
  is_archived: boolean;
}

/** Per-file outcome of one import run, mirrored from `ImportReportOut`. */
export interface ImportReport {
  added: string[];
  updated: string[];
  skipped: string[];
  failed: Array<{ path: string; reason: string }>;
}

/** Lifecycle state of an import batch, as stored on `UploadBatch`. */
export type UploadBatchStatus =
  | "pending"
  | "running"
  | "success"
  | "partial"
  | "failed";

/** One row of the import history list, mirrored from `UploadBatchOut`. */
export interface UploadBatchOut {
  id: string;
  /** `zip` / `git` / `single`. */
  source: string;
  status: UploadBatchStatus | string;
  label: string | null;
  /** Null while the batch is still running. */
  report: Record<string, unknown> | null;
  created_at: string;
}
