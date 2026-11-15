/**
 * Public site endpoints reachable WITHOUT a session (login/register pages).
 *
 * These deliberately go through the reader's `http` instance, not `adminHttp`:
 * they are unauthenticated, and routing them through the admin client would
 * attach an admin token (if one happens to be stored) to a request that has no
 * business carrying one. An anonymous endpoint must look anonymous on the wire.
 */

import { apiGet, apiPost } from "./client";
import type {
  BuyerCodesOut,
  NoticeBoard,
  PublicSiteConfig,
} from "./adminTypes";

/**
 * Fetch the unauthenticated site config for the login/register pages.
 *
 * Carries only the public whitelist: site name, registration switch, the notice
 * board and the afdian entry point. SMTP credentials, the afdian token and the
 * AI key are excluded by the backend's whitelist, not filtered here.
 *
 * Returns:
 *   Promise<PublicSiteConfig>: the public projection with the sanitised board.
 */
export function getSiteConfig(): Promise<PublicSiteConfig> {
  return apiGet<PublicSiteConfig>("/site/config");
}

/**
 * Fetch the login-page notice board on its own.
 *
 * Separate from `/site/config` so the login page can refresh just the board —
 * an admin edits it far more often than the site name — without re-fetching
 * everything, and so it can be polled cheaply after a purchase.
 *
 * Returns:
 *   Promise<NoticeBoard>: the sanitised board.
 */
export function getNotice(): Promise<NoticeBoard> {
  return apiGet<NoticeBoard>("/site/notice");
}

/**
 * Retrieve a buyer's activation codes by the email they paid with.
 *
 * POST rather than GET on purpose: the email is the buyer's only credential
 * here, and a GET would put it in the query string, which lands in access logs,
 * proxy logs and browser history. The endpoint is rate-limited per IP and
 * returns an empty list for an unknown address, deliberately indistinguishable
 * from an address with no codes — it must not be an enumeration oracle.
 *
 * Args:
 *   email: the address used on the afdian order.
 *
 * Returns:
 *   Promise<BuyerCodesOut>: `{email, codes}`; `codes` may be empty.
 */
export function getMyCodes(email: string): Promise<BuyerCodesOut> {
  return apiPost<BuyerCodesOut>("/site/my-codes", { email });
}
