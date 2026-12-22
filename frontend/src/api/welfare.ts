/** 发福利：登录用户查询当前活动与领取 Credits。 */
import { apiGet, apiPost } from "./client";

export interface WelfareStatus {
  active: boolean;
  campaign_id?: string;
  title?: string;
  message?: string;
  button_text?: string;
  credits?: number;
  audience?: string;
  expires_at?: number | null;
  claimed?: boolean;
}

export interface WelfareClaimResult {
  claimed: boolean;
  already_claimed: boolean;
  credits: number;
  balance: number;
  reason: string;
}

export function fetchWelfareStatus(): Promise<WelfareStatus> {
  return apiGet<WelfareStatus>("/welfare/current");
}

export function claimWelfare(campaignId: string): Promise<WelfareClaimResult> {
  return apiPost<WelfareClaimResult>("/welfare/claim", { campaign_id: campaignId });
}
