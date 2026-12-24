/**
 * 自建库（v1.3）的 API 层：上传 PDF、轮询进度、重试、查额度。
 *
 * 为什么是轮询而不是 SSE
 * ----------------------
 * 解析一本书可能几分钟到几十分钟，期间用户可能切页、锁屏、断网。SSE 断线要重连并
 * 补状态，而进度本身已经落在任务行上 —— 轮询一个 GET 就够，且天然幂等。后台 zip
 * 导入用的是同一套模式（AdminBookDetailView），这里沿用，避免第二套进度机制。
 *
 * 上传用 FormData
 * --------------
 * 与后台一致：**绝不手动设 Content-Type**，axios 会带上正确的 boundary。
 */

import { apiGet, apiPost, ApiError, http, toApiError } from "./client";
import type { OkEnvelope } from "./types";

/** 解析额度（终身池 + 月上限）。 */
export interface SelfBuildQuota {
  lifetime_pages: number;
  bonus_pages: number;
  used_pages: number;
  remaining_pages: number;
  month_used: number;
  month_cap: number;
  month_remaining: number;
  enabled: boolean;
  max_upload_mb: number;
  split_pages: number;
  /** v1.4：Credits 是账本，上面的页数是派生视图。 */
  credits_balance?: number;
  credits_per_page?: number;
  credits_month_remaining?: number;
  /** v1.2.4 J：当前解析模式（vision / mineru_vision / mineru），旧后端可能缺省。 */
  parse_engine?: string;
}

/** 一个分片的状态。 */
export interface JobPart {
  index: number;
  pages: number;
  done: boolean;
  error: string;
}

/** 解析报告：图片漏斗统计、机检发现、来源映射。 */
export interface JobReport {
  files?: number;
  images_total?: number;
  images_kept?: number;
  images_dropped?: number;
  image_decisions?: { name: string; keep: boolean; reason: string }[];
  findings?: { code: string; detail: string; path: string }[];
  tags?: string[];
  imported?: { added: number; failed: number };
  tokens_used?: number;
  charged_pages?: number;
  vision_enabled?: boolean;
}

/** v2.0.1：细进度（每批完成即更新；last_progress_at 是看门狗读的心跳）。 */
export interface ProgressDetail {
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

/** v2.0.2：取消预估/结算信息（后端 cancel-preview 与 cancel 响应附带）。 */
export interface CancelInfo {
  /** 心跳新鲜＝任务正常进行中；否则已停滞。 */
  was_running: boolean;
  /** 已消耗（已计费）页数。 */
  consumed_pages: number;
  /** 预计补扣 Credits（cancel 响应里以 charged_credits 为实际扣减）。 */
  cancel_charge_credits: number;
  /** 实际扣减 Credits（仅 cancel 响应）。 */
  charged_credits?: number;
  /** 已消耗 token 的成本（元，估算）。 */
  cost_cny: number;
  /** 给用户看的中文说明。 */
  message: string;
}

/** 一个自建库任务。 */
export interface SelfBuildJob {
  id: string;
  /** 本人更早的未完成任务数（只统计自己的，不泄漏他人活动）。 */
  queue_ahead?: number | null;
  /** 上游每日优先额度用满，正在降级排队。这不是失败。 */
  upstream_degraded?: boolean;
  title: string;
  filename: string;
  space_id: string | null;
  /** 建好的书的 slug（由后端回传，前端不自行拼接）。 */
  space_slug?: string | null;
  page_count: number;
  part_count: number;
  stage: string;
  progress: number;
  /** v2.0.1：细进度；旧后端/旧任务可能为空对象或缺省。 */
  progress_detail?: ProgressDetail | null;
  status: "pending" | "running" | "success" | "failed" | "cancelled";
  error_code: string;
  error_detail: string;
  retry_count: number;
  charged_pages: number;
  parts: JobPart[];
  report: JobReport;
  /** v2.0.2：仅取消响应附带。 */
  cancel_info?: CancelInfo | null;
  created_at: string | null;
}

/** 阶段的中文名与用户提示（进度条旁的文案）。 */
export const STAGE_LABELS: Record<string, string> = {
  uploaded: "已上传，准备解析",
  splitting: "正在检查页数并拆分",
  parsing: "正在解析 PDF（这一步最耗时）",
  merging: "正在合并正文与图片",
  building: "正在生成学习笔记",
  importing: "正在建库",
  done: "已完成",
};

/** 查我的额度。 */
export async function fetchQuota(): Promise<SelfBuildQuota> {
  return apiGet<SelfBuildQuota>("/self-build/quota");
}

/** 查我的任务列表（最新在前）。 */
export async function fetchJobs(): Promise<SelfBuildJob[]> {
  return apiGet<SelfBuildJob[]>("/self-build/jobs");
}

/** 查单个任务进度。 */
export async function fetchJob(id: string): Promise<SelfBuildJob> {
  return apiGet<SelfBuildJob>(`/self-build/jobs/${encodeURIComponent(id)}`);
}

/**
 * 上传 PDF 并开始建库。
 *
 * Args:
 *   file: 用户选择的 PDF。
 *   title: 可选书名（留空则用文件名）。
 *   onProgress: 上传字节进度（不是解析进度）。
 *
 * Returns:
 *   Promise<SelfBuildJob>: 新建的任务，随后用它轮询解析进度。
 */
export async function uploadPdf(
  file: File,
  title = "",
  onProgress?: (percent: number) => void,
): Promise<SelfBuildJob> {
  return uploadFiles([file], title, onProgress);
}

/** v2.1.1（契约7）：文件角色——教材/PPT 或 习题/题库。 */
export type SelfBuildFileRole = "textbook" | "bank";

/** 建库颗粒度：同一份资料拆成多少篇、每篇写多细。 */
export type SelfBuildGranularity = "coarse" | "standard" | "fine";

/**
 * 上传一个或多个文件并开始建库（1.2.1 任务五b：多选按序合并）。
 *
 * **数组顺序即合并顺序**：后端按 files 字段的 multipart 顺序整理成一个库。
 * 单文件也走同一函数（files 字段），后端兼容旧 file 字段。
 *
 * Args:
 *   files: 用户选择的文件（有序）。
 *   title: 可选书名（留空则用首个文件名）。
 *   onProgress: 上传字节进度（不是解析进度）。
 *   fileRoles: v2.1.1（契约7）：与 files 对齐的角色数组；缺省全教材。
 *     含 bank 时后端练习以题库原题为主、不足才自命。
 *
 * Returns:
 *   Promise<SelfBuildJob>: 新建的任务，随后用它轮询解析进度。
 */
export async function uploadFiles(
  files: File[],
  title = "",
  onProgress?: (percent: number) => void,
  fileRoles?: SelfBuildFileRole[],
  granularity: SelfBuildGranularity = "standard",
): Promise<SelfBuildJob> {
  const form = new FormData();
  for (const file of files) {
    form.append("files", file);
  }
  // 角色与文件一一对齐；调用方没给就全教材（与旧后端缺省语义一致）。
  const roles: SelfBuildFileRole[] =
    fileRoles && fileRoles.length === files.length
      ? fileRoles
      : files.map(() => "textbook");
  form.append("file_roles", JSON.stringify(roles));
  try {
    const res = await http.post<OkEnvelope<SelfBuildJob>>("/self-build/jobs", form, {
      // 后端把这几项当查询参数读；file_roles 只放在表单里会被忽略。
      params: { ...(title ? { title } : {}), file_roles: JSON.stringify(roles), granularity },
      // 大文件上传要放宽超时；解析本身在后台，不占这个请求。
      timeout: 600000,
      onUploadProgress: (event) => {
        if (onProgress && event.total) {
          onProgress(Math.round((event.loaded / event.total) * 100));
        }
      },
    });
    const job = res.data.data;
    if (!job) {
      throw new ApiError("上传成功但没有返回任务，请刷新后查看解析记录", -1, null, res.status);
    }
    return job;
  } catch (err) {
    throw toApiError(err);
  }
}

/** 重试失败任务（已完成分片不重跑、不重复扣页数）。 */
export async function retryJob(id: string): Promise<SelfBuildJob> {
  return apiPost<SelfBuildJob>(`/self-build/jobs/${encodeURIComponent(id)}/retry`);
}

/** 取消未完成任务（v2.0.2：按已消耗 token 折算扣 Credits，响应带 cancel_info）。 */
export async function cancelJob(id: string): Promise<SelfBuildJob> {
  return apiPost<SelfBuildJob>(`/self-build/jobs/${encodeURIComponent(id)}/cancel`);
}

/** v2.0.2：取消前预估——是否正常进行、已消耗页数、将扣多少 Credits。 */
export async function cancelPreview(id: string): Promise<CancelInfo> {
  return apiGet<CancelInfo>(`/self-build/jobs/${encodeURIComponent(id)}/cancel-preview`);
}

/** 任务是否已到终态（轮询据此停止）。 */
export function isTerminal(job: SelfBuildJob): boolean {
  return job.status === "success" || job.status === "failed" || job.status === "cancelled";
}

export { ApiError };
