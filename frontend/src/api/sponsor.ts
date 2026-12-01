/**
 * Sponsor credential lookup API (v1.9 D6 / 需求五).
 *
 * 「已赞助，查询激活码」：凭据精确匹配，绝不模糊。凭据类型由后台配置
 * 决定（order_no | email），前端只出一个输入框。
 */
import { apiGet, apiPost } from "./client";

export interface SponsorConfig {
  credential_type: "order_no" | "email";
}

export interface SponsorLookupOut {
  found: boolean;
  status: "unused" | "issued" | "redeemed" | null;
  code: string | null;
  message: string | null;
}

/** Fetch the configured credential type for the query form. */
export function getSponsorConfig(): Promise<SponsorConfig> {
  return apiGet<SponsorConfig>("/sponsor/config");
}

/** Exact-match self-service lookup. */
export function lookupSponsorCode(credential: string): Promise<SponsorLookupOut> {
  return apiPost<SponsorLookupOut>("/sponsor/lookup", { credential });
}
