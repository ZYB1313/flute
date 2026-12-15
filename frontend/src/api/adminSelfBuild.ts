/**
 * 自建库控制台（v1.3）的 API 层。
 *
 * 关于「余额」
 * ----------
 * MinerU 免费内测，**没有货币余额**。这里展示的是真正决定链路能不能跑的数字：
 * 今日已提交页数 / 每日优先额度 / 失败率 / 冷却 / **到期时间**。Qwen 侧给出用量与
 * **估算**费用（后端明确标注 cost_is_estimate），不假装是账单。
 *
 * 令牌纪律
 * --------
 * 响应里只有「已配置/未配置」，没有明文也没有密文。轮换靠提交新值。
 */

import { adminDelete, adminGet, adminPatch, adminPost } from "./adminClient";

/** 一个 MinerU 令牌的可见状态。 */
export interface MineruTokenRow {
  id: string;
  name: string;
  configured: string;
  account_group: string;
  daily_priority_pages: number;
  day_pages: number;
  day_key: string | null;
  headroom: number;
  enabled: boolean;
  expires_at: string | null;
  expired: boolean;
  expires_soon: boolean;
  success_count: number;
  fail_count: number;
  fail_rate: number;
  cooldown_until: string | null;
  cooling: boolean;
  last_error: string;
  last_used_at: string | null;
  configured_flag: boolean;
}

/** 一个账号组的共享额度（同账号多 token 共用一份额度）。 */
export interface MineruGroupRow {
  group: string;
  budget: number;
  used: number;
  tokens: number;
  headroom: number;
  congested: boolean;
}

/** 任务里的一个上传文件（1.2.1 任务A：管理员可见可下载）。 */
export interface AdminJobFile {
  index: number;
  filename: string;
  pages: number;
  done: boolean;
}

/** v2.0.1：任务细进度（阶段中文＋页/批＋重试/错误＋最近活动心跳）。 */
export interface AdminProgressDetail {
  stage?: string;
  stage_label?: string;
  pages_done?: number;
  pages_total?: number;
  batches_done?: number;
  batches_total?: number;
  current_batch?: number;
  retries?: number;
  last_error?: string;
  model?: string;
  last_progress_at?: string;
}

/** 解析任务监控行。 */
export interface AdminJobRow {
  id: string;
  user_email: string;
  title: string;
  filename: string;
  files: AdminJobFile[];
  page_count: number;
  part_count: number;
  stage: string;
  progress: number;
  /** v2.0.1：细进度；旧任务可能为空对象或缺省。 */
  progress_detail?: AdminProgressDetail | null;
  status: string;
  error_code: string;
  error_detail: string;
  retry_count: number;
  charged_pages: number;
  tokens_used: number;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  duration_seconds: number | null;
}

/** 任务总览与成本估算。 */
export interface AdminJobSummary {
  jobs: AdminJobRow[];
  counters: Record<string, number>;
  total_pages: number;
  total_tokens: number;
  estimated_cost_cny: number;
  cost_is_estimate: boolean;
  price_note: string;
}

/** 用户额度行。 */
export interface AdminQuotaRow {
  user_id: string;
  user_email: string;
  lifetime_pages: number;
  bonus_pages: number;
  used_pages: number;
  remaining_pages: number;
  month_pages: number;
  month_key: string;
}

/** 令牌与拥堵总览。 */
export function listMineruTokens(): Promise<{
  tokens: MineruTokenRow[];
  groups: MineruGroupRow[];
}> {
  return adminGet("/admin/self-build/tokens");
}

/** 新增令牌（明文只在入参中出现）。 */
export function createMineruToken(payload: {
  name: string;
  token: string;
  account_group: string;
  daily_priority_pages: number;
  expires_at?: string | null;
  enabled: boolean;
}): Promise<MineruTokenRow> {
  return adminPost("/admin/self-build/tokens", payload as unknown as Record<string, unknown>);
}

/** 修改令牌：轮换、改组、改额度、改到期、启停。 */
export function updateMineruToken(
  id: string,
  payload: {
    token?: string;
    account_group?: string;
    daily_priority_pages?: number;
    expires_at?: string | null;
    enabled?: boolean;
  },
): Promise<MineruTokenRow> {
  return adminPatch(`/admin/self-build/tokens/${id}`, payload as unknown as Record<string, unknown>);
}

/** 删除令牌。 */
export function deleteMineruToken(id: string): Promise<{ id: string }> {
  return adminDelete(`/admin/self-build/tokens/${id}`);
}

/** 解析任务监控。 */
export function listSelfBuildJobs(status = "all", limit = 50): Promise<AdminJobSummary> {
  return adminGet("/admin/self-build/jobs", { status, limit });
}

/** 管理员取消一个解析任务（v2.0.2：按已消耗 token 折算扣 Credits，终态幂等）。 */
export function cancelSelfBuildJob(
  jobId: string,
): Promise<{
  id: string;
  status: string;
  cancel_info?: {
    was_running: boolean;
    consumed_pages: number;
    cancel_charge_credits: number;
    charged_credits?: number;
    cost_cny: number;
    message: string;
  } | null;
}> {
  return adminPost(`/admin/self-build/jobs/${jobId}/cancel`, {});
}

/** 用户额度一览。 */
export function listSelfBuildQuotas(limit = 50): Promise<AdminQuotaRow[]> {
  return adminGet("/admin/self-build/quotas", { limit });
}

/** 给某用户加赠额（终身授予额不可改，保持可审计）。 */
export function patchSelfBuildQuota(
  userId: string,
  bonusPages: number,
): Promise<{ user_id: string; remaining_pages: number }> {
  return adminPatch(`/admin/self-build/quotas/${userId}`, { bonus_pages: bonusPages });
}

/** 签发某个上传文件的单次下载 URL（1.2.1 任务A）。 */
export function signSelfBuildFile(
  jobId: string,
  fileIndex: number,
): Promise<{ url: string; expires_at: number; filename: string }> {
  return adminPost(`/admin/self-build/jobs/${jobId}/files/${fileIndex}/sign`, {});
}

// ---------------------------------------------------------------------------
// v2.0.6 MinerU 健康检测（需求⑩）：手动探测（真实打上游）＋读缓存
// ---------------------------------------------------------------------------

/** 一把 MinerU 令牌的探测结果（与通道探测同一 wire 形状，无 Key/密文）。 */
export interface MineruTokenProbeRow {
  token_id: string;
  name: string;
  ok: boolean;
  reachable: boolean;
  latency_ms: number | null;
  error_kind: string;
  message: string;
  checked_at: string | null;
  status: number | null;
}

/** 手动检测全部已配置令牌的健康度；不消耗页数配额，探通即解除冷却。 */
export function probeMineruTokens(): Promise<{ items: MineruTokenProbeRow[] }> {
  return adminPost<{ items: MineruTokenProbeRow[] }>("/admin/self-build/probe-tokens", {});
}

/** 令牌最近一次探测结果（读缓存，不打上游）。未探测过的令牌缺席。 */
export function listMineruTokenProbes(): Promise<{ items: MineruTokenProbeRow[] }> {
  return adminGet<{ items: MineruTokenProbeRow[] }>("/admin/self-build/token-probes");
}
