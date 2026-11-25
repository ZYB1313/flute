/** Referral panel (v1.5): my share code, counts and earned Credits. */

import { apiGet } from "./client";

export interface InviteOverview {
  enabled: boolean;
  code: string;
  invitee_count: number;
  converted_count: number;
  earned_credits: number;
  cap_credits: number;
  inviter_credits_per_invite: number;
  invitee_credits: number;
}

export function getInviteOverview(): Promise<InviteOverview> {
  return apiGet<InviteOverview>("/invite/overview");
}
