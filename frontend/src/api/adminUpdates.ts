/**
 * v4.0.1 一键更新（后台「系统更新」页）。
 *
 * 网站只提交申请、读进度；真正执行的是服务器上的 flute-updater 执行器。
 * 「一键更新」「退回上一版本」需要二次确认：开了两步验证填动态码，否则填登录密码。
 */
import { adminGet, adminPost } from "@/api/adminClient";

export type UpdateAction = "check" | "update" | "rollback" | "cleanup";
export type StepStatus = "pending" | "running" | "done" | "failed" | "skipped";
export type JobState = "running" | "done" | "failed" | "rolled_back" | "noop";

export interface UpdateStep {
  key: string;
  label: string;
  hint: string;
  status: StepStatus;
  started_at: string | null;
  finished_at: string | null;
  note: string;
}

export interface UpdateError {
  code: string;
  step: string;
  title: string;
  advice: string;
  /** 出错时网站是否仍正常运行。 */
  site_ok: boolean;
  detail: string;
  retryable: boolean;
}

export interface UpdateStatus {
  id: string;
  action: UpdateAction;
  state: JobState;
  requested_by: string;
  started_at: string;
  finished_at: string | null;
  current_step: string | null;
  steps: UpdateStep[];
  recent_log: string[];
  error: UpdateError | null;
  conclusion: string;
  from_sha?: string;
  to_sha?: string;
}

export interface CommitInfo {
  sha: string;
  short: string;
  subject: string;
  date: string;
  author?: string;
}

export interface UpdateCheck {
  checked_at: string;
  error: string | null;
  current?: CommitInfo;
  latest?: CommitInfo;
  behind?: number;
  commits?: CommitInfo[];
  migrations?: string[];
  notices?: string[];
  files_changed?: number;
}

export interface UpdateHistoryRow {
  id: string;
  action: UpdateAction;
  state: JobState;
  requested_by: string;
  started_at: string;
  finished_at: string;
  conclusion: string;
  error: string | null;
  from_sha?: string | null;
  to_sha?: string | null;
}

export interface UpdateOverview {
  executor: { installed: boolean; online: boolean; age_seconds: number | null; version: string | null };
  status: UpdateStatus | null;
  check: UpdateCheck | null;
  version: { sha: string; short: string; subject: string; committed_at: string; deployed_at: string } | null;
  history: UpdateHistoryRow[];
  pending: string[];
  build_sha: string | null;
  confirm_with: "code" | "password";
}

// type 而非 interface：adminPost 的 body 要求 Record<string, unknown>，interface 不满足索引签名。
export type ConfirmBody = {
  password?: string;
  code?: string;
};

export const getUpdateOverview = (): Promise<UpdateOverview> => adminGet<UpdateOverview>("/admin/updates");
export const checkForUpdates = (): Promise<{ job_id: string }> => adminPost("/admin/updates/check");
export const cleanupBuildCache = (): Promise<{ job_id: string }> => adminPost("/admin/updates/cleanup");
export const startUpdate = (body: ConfirmBody): Promise<{ job_id: string }> =>
  adminPost("/admin/updates/update", body);
export const startRollback = (body: ConfirmBody): Promise<{ job_id: string }> =>
  adminPost("/admin/updates/rollback", body);
export const getUpdateLog = (jobId: string): Promise<{ job_id: string; text: string }> =>
  adminGet(`/admin/updates/logs/${encodeURIComponent(jobId)}`);
