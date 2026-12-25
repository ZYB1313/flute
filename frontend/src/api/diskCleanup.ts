/** 后台一键清理：先检查能清多少，再清。 */
import { adminGet, adminPost } from "@/api/adminClient";

export interface CleanupResult {
  id: string;
  action: "preview" | "clean";
  /** lost：开始后很久没有结果。 */
  state: "running" | "done" | "lost";
  at: number;
  before: { used: number; total: number } | null;
  after: { used: number; total: number } | null;
  items: { key: string; state: "ok" | "skip" | "fail"; bytes: number; note: string }[];
  files: { name: string; bytes: number }[];
  checks: { key: string; ok: boolean }[];
}

export interface CleanupState {
  /** 服务器上的清理程序是否在运行。 */
  online: boolean;
  busy: boolean;
  pending: "preview" | "clean" | null;
  result: CleanupResult | null;
}

export const getCleanup = (): Promise<CleanupState> => adminGet("/admin/system/cleanup");
export const startCleanup = (action: "preview" | "clean", previewId?: string): Promise<CleanupState> =>
  adminPost("/admin/system/cleanup", { action, preview_id: previewId ?? null });
