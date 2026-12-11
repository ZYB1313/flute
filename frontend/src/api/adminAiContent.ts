/**
 * 管理端「用户发给 AI 的内容」API（1.2.1 任务B，站主改约 I20）。
 *
 * 查看走 adminGet（带 Bearer）；导出走「先签名再浏览器直连」——<a download>
 * 带不了 Authorization 头，沿用 v1.8 读者导出的签名 URL 模式。
 */

import { adminGet, adminPost } from "./adminClient";

/** 一条用户→AI 输入。 */
export interface AiContentRow {
  id: string;
  user_id: string;
  user_email: string;
  space_id: string | null;
  book_name: string;
  mode: string;
  mode_label: string;
  chapter: string;
  turn_index: number;
  round_id: string;
  content: string;
  /** v1.2.4：AI 回复全文；旧行/未落库时为空串或缺省。 */
  reply_content?: string;
  created_at: string | null;
}

export interface AiContentPage {
  items: AiContentRow[];
  total: number;
  page: number;
  size: number;
}

export interface AiContentFilters {
  user_id?: string;
  mode?: string;
  start_ts?: string;
  end_ts?: string;
}

/** 分页查询用户发给 AI 的内容。 */
export function listAiContent(
  filters: AiContentFilters,
  page = 1,
  size = 20,
): Promise<AiContentPage> {
  const params: Record<string, string | number> = { page, size };
  if (filters.user_id) params.user_id = filters.user_id;
  if (filters.mode) params.mode = filters.mode;
  if (filters.start_ts) params.start_ts = filters.start_ts;
  if (filters.end_ts) params.end_ts = filters.end_ts;
  return adminGet<AiContentPage>("/admin/ai-content", params);
}

/** 签发导出签名 URL（单次）。过滤条件走查询串（与导出端点绑定口径一致）。 */
export function signAiContentExport(
  filters: AiContentFilters,
): Promise<{ url: string; expires_at: number }> {
  const query = new URLSearchParams();
  if (filters.user_id) query.set("user_id", filters.user_id);
  if (filters.mode) query.set("mode", filters.mode);
  if (filters.start_ts) query.set("start_ts", filters.start_ts);
  if (filters.end_ts) query.set("end_ts", filters.end_ts);
  const suffix = query.toString();
  return adminPost(`/admin/ai-content/export/sign${suffix ? `?${suffix}` : ""}`, {});
}
