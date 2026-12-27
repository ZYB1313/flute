/**
 * 「PBL 与内容源」管理后台接口。
 *
 * 这份文件只做传输与类型：路径、请求体和返回字段都对应
 * `backend/app/api/v1/admin/pbl.py`。内容校验与发布闸门在服务端，界面不另造规则。
 */

import { adminDelete, adminGet, adminPost, adminPut } from "./adminClient";

export type PblMicroStatus = "draft" | "pending" | "published" | "archived";
export type PblSourceStatus = "pending" | "approved" | "rejected";
export type PblTakedownStatus = "received" | "suspended" | "reviewing" | "restored" | "removed";

export const PBL_MICRO_STATUS_LABELS: Record<PblMicroStatus, string> = {
  draft: "草稿",
  pending: "待审核",
  published: "已发布",
  archived: "已下架",
};

export const PBL_SOURCE_STATUS_LABELS: Record<PblSourceStatus, string> = {
  pending: "待审核",
  approved: "已通过",
  rejected: "已驳回",
};

export const PBL_TAKEDOWN_STATUS_LABELS: Record<PblTakedownStatus, string> = {
  received: "已收到",
  suspended: "已下架",
  reviewing: "复核中",
  restored: "已恢复",
  removed: "已移除",
};

export interface PblOption {
  value: string;
  label: string;
}

export interface PblMeta {
  format: string;
  subjects: string[];
  dimensions: PblOption[];
  difficulties: PblOption[];
  langs: PblOption[];
  step_kinds: PblOption[];
  source_kinds: PblOption[];
  counts: Record<PblMicroStatus, number>;
  sources_pending: number;
  cases_open: number;
}

export interface PblMetric {
  key: string;
  label: string;
  value: number | null;
  target: number;
  better: "high" | "low";
  hint: string;
}

export interface PblStats {
  days: number;
  learners: number;
  funnel: { key: string; label: string; value: number }[];
  metrics: PblMetric[];
  thread: { first_pass: number | null; avg_checks: number | null };
  helps: { level: string; count: number }[];
  credits: { demo: number; demo_free: number; review: number };
  micros: {
    title: string;
    starts: number;
    completed: number;
    helps_per_run: number;
    median_minutes: number | null;
    completion: number | null;
  }[];
  cases: { title: string; prediction: string; delivery: string; at: string | null }[];
}

export interface PblMicroRow {
  id: string;
  code: string;
  title: string;
  subject: string;
  dimension: string;
  difficulty: string;
  minutes: number;
  knowledge: string[];
  tags: string[];
  source: string;
  source_status: string | null;
  status: PblMicroStatus;
  review_note: string;
  origin: string;
  version: number;
  starts: number;
  completed: number;
  updated_at: string;
}

export interface PblPage<T> {
  items: T[];
  meta: { page: number; size: number; total: number; pages: number };
}

export interface PblKnowledgeDraft {
  name: string;
  brief: string;
  recall_q: string;
  recall_a: string;
}

/** Authoring JSON. Complex act definitions stay open so validation remains server-owned. */
export interface PblMicroPack {
  code: string;
  title: string;
  hook: string;
  question: string;
  scenario_md: string;
  subject: string;
  dimension: string;
  difficulty: string;
  lang: string;
  minutes: number;
  tags: string[];
  source: { code: string; ref: string };
  knowledge: PblKnowledgeDraft[];
  thread: Record<string, unknown>;
  steps: Record<string, unknown>[];
  delivery: Record<string, unknown>;
  demo_md: string;
  [key: string]: unknown;
}

export interface PblCheckReport {
  ok: boolean;
  errors: string[];
  warnings: string[];
}

export interface PblMutationResult {
  ok: boolean;
  id?: string;
  errors: string[];
  warnings: string[];
}

export interface PblMicroDetail {
  id: string;
  status: PblMicroStatus;
  version: number;
  origin: string;
  review_note: string;
  pack: PblMicroPack;
  warnings: string[];
  blockers: string[];
}

export interface PblMicroReviewResult {
  id: string;
  title: string;
  ok: boolean;
  reasons: string[];
  status: PblMicroStatus;
}

export interface PblImportItem {
  kind: "source" | "micro" | "path";
  code: string;
  title: string;
  result: "created" | "updated" | "unchanged" | "skipped" | "invalid";
  errors: string[];
  warnings: string[];
}

export interface PblImportReport {
  dry_run: boolean;
  summary: Record<PblImportItem["result"], number>;
  items: PblImportItem[];
}

export interface PblSourceSpec {
  code: string;
  kind: string;
  title: string;
  url: string;
  license_spdx: string;
  license_tier: string;
  attribution: string;
  notes: string;
  fetch_spec: Record<string, unknown>;
  [key: string]: unknown;
}

export interface PblSourceRow extends PblSourceSpec {
  id: string;
  kind_label: string;
  review_status: PblSourceStatus;
  micros: number;
}

export interface PblPathSpec {
  code: string;
  title: string;
  intro: string;
  items: string[];
  ordinal: number;
  published: boolean;
  [key: string]: unknown;
}

export interface PblPathRow extends PblPathSpec {
  id: string;
  micros: { code: string; title: string; status: string }[];
}

export interface PblPack {
  format?: string;
  sources: PblSourceSpec[];
  micros: PblMicroPack[];
  paths: PblPathSpec[];
}

export interface PblDraftItem {
  pack: PblMicroPack;
  errors: string[];
  warnings: string[];
}

export interface PblPromptVersion {
  version: string;
  content: string;
  created_at: string | null;
  builtin: boolean;
}

export interface PblPromptRow {
  name: string;
  label: string;
  active: string;
  guard: string;
  versions: PblPromptVersion[];
}

export interface PblTakedownHistory {
  from: string;
  to: string;
  note: string;
  by: string;
  at: string;
}

export interface PblTakedownRow {
  id: string;
  micro_title: string;
  contact: string;
  reason: string;
  status: PblTakedownStatus;
  history: PblTakedownHistory[];
  created_at: string;
}

const enc = encodeURIComponent;

export const getPblMeta = (): Promise<PblMeta> => adminGet<PblMeta>("/admin/pbl/meta");
export const getPblStats = (days = 30): Promise<PblStats> =>
  adminGet<PblStats>("/admin/pbl/stats", { days });

export function listPblMicros(
  query: { status?: string; q?: string; page?: number; size?: number } = {},
): Promise<PblPage<PblMicroRow>> {
  return adminGet<PblPage<PblMicroRow>>("/admin/pbl/micros", query);
}

export const getPblMicro = (id: string): Promise<PblMicroDetail> =>
  adminGet<PblMicroDetail>(`/admin/pbl/micros/${enc(id)}`);
export const validatePblMicro = (pack: PblMicroPack): Promise<PblCheckReport> =>
  adminPost<PblCheckReport>("/admin/pbl/validate", { pack });
/** v4.0.0：每一步的学生视图 + 参考答案（服务器投影，与学生端一致）。 */
export interface PblStepPreview extends PblCheckReport {
  steps: { face: import("@/api/pbl").StepFace; answer_md: string }[];
}
export const previewPblSteps = (pack: PblMicroPack): Promise<PblStepPreview> =>
  adminPost<PblStepPreview>("/admin/pbl/preview-steps", { pack });
export const createPblMicro = (pack: PblMicroPack): Promise<PblMutationResult> =>
  adminPost<PblMutationResult>("/admin/pbl/micros", { pack });
export const updatePblMicro = (id: string, pack: PblMicroPack): Promise<PblMutationResult> =>
  adminPut<PblMutationResult>(`/admin/pbl/micros/${enc(id)}`, { pack });
export const deletePblMicro = (id: string): Promise<{ deleted: boolean }> =>
  adminDelete<{ deleted: boolean }>(`/admin/pbl/micros/${enc(id)}`);
export const reviewPblMicros = (body: {
  ids: string[];
  action: "publish" | "submit" | "reject" | "archive";
  note?: string;
}): Promise<{ results: PblMicroReviewResult[]; done: number; blocked: number }> =>
  adminPost("/admin/pbl/micros/review", body);

export const importPblPack = (body: {
  payload: unknown;
  dry_run?: boolean;
  update?: boolean;
}): Promise<PblImportReport> => adminPost<PblImportReport>("/admin/pbl/import", body);
/** 内置内容包：数学建模起步包（默认）或 v3.9.0 的机器人互动课。 */
export type PblBundledPack = "starter" | "robotics" | "robotics_v2";
export const installPblStarter = (pack: PblBundledPack = "starter"): Promise<PblImportReport> =>
  adminPost<PblImportReport>(
    pack === "starter" ? "/admin/pbl/starter-pack" : `/admin/pbl/starter-pack?pack=${pack}`,
  );
export const exportPblPack = (codes?: string[]): Promise<PblPack> =>
  adminGet<PblPack>("/admin/pbl/export", codes?.length ? { codes: codes.join(",") } : undefined);
export const getPblTemplate = (): Promise<PblPack> => adminGet<PblPack>("/admin/pbl/template");
export const generatePblDrafts = (body: {
  brief: string;
  count: number;
  source_code?: string;
  source_ref?: string;
  /** v3.9.0：engineering 出带互动实验的工程类草稿；不传即数学类。 */
  domain?: "engineering";
}): Promise<{ items: PblDraftItem[]; reason: string }> => adminPost("/admin/pbl/drafts", body);

/** v3.9.0：互动实验可用的仿真模型（输入的默认值与硬边界、可写目标的指标）。 */
export interface PblSimModelInput {
  id: string;
  label: string;
  unit: string;
  default: number;
  low: number;
  high: number;
}
export interface PblSimModel {
  id: string;
  title: string;
  inputs: PblSimModelInput[];
  metrics: { id: string; label: string; unit: string }[];
}
export const listPblSimModels = (): Promise<{ items: PblSimModel[] }> =>
  adminGet<{ items: PblSimModel[] }>("/admin/pbl/sim-models");

export const listPblSources = (): Promise<{ items: PblSourceRow[] }> =>
  adminGet<{ items: PblSourceRow[] }>("/admin/pbl/sources");
export const createPblSource = (spec: PblSourceSpec): Promise<PblMutationResult> =>
  adminPost<PblMutationResult>("/admin/pbl/sources", { spec });
export const updatePblSource = (id: string, spec: PblSourceSpec): Promise<PblMutationResult> =>
  adminPut<PblMutationResult>(`/admin/pbl/sources/${enc(id)}`, { spec });
export const reviewPblSource = (
  id: string,
  body: { action: "approve" | "reject"; note?: string },
): Promise<{ id: string; review_status: PblSourceStatus }> =>
  adminPost(`/admin/pbl/sources/${enc(id)}/review`, body);
export const deletePblSource = (id: string): Promise<{ deleted: boolean }> =>
  adminDelete<{ deleted: boolean }>(`/admin/pbl/sources/${enc(id)}`);

export const listPblPaths = (): Promise<{ items: PblPathRow[] }> =>
  adminGet<{ items: PblPathRow[] }>("/admin/pbl/paths");
export const savePblPath = (spec: PblPathSpec): Promise<PblMutationResult> =>
  adminPost<PblMutationResult>("/admin/pbl/paths", { spec });
export const deletePblPath = (id: string): Promise<{ deleted: boolean }> =>
  adminDelete<{ deleted: boolean }>(`/admin/pbl/paths/${enc(id)}`);

/** v3.9.0：提示词按学科领域分组；不传即数学类（与旧接口一致）。 */
export type PblPromptDomain = "math" | "engineering";
export const listPblPrompts = (domain: PblPromptDomain = "math"): Promise<{ items: PblPromptRow[] }> =>
  adminGet<{ items: PblPromptRow[] }>(
    domain === "math" ? "/admin/pbl/prompts" : `/admin/pbl/prompts?domain=${domain}`,
  );
export const addPblPrompt = (
  name: string,
  body: { version: string; content: string; activate: boolean },
): Promise<{ name: string; version: string; active: boolean }> =>
  adminPost(`/admin/pbl/prompts/${enc(name)}`, body);
export const activatePblPrompt = (
  name: string,
  version: string,
): Promise<{ name: string; active: string }> =>
  adminPost(`/admin/pbl/prompts/${enc(name)}/activate`, { version });

export const listPblTakedowns = (): Promise<{ items: PblTakedownRow[] }> =>
  adminGet<{ items: PblTakedownRow[] }>("/admin/pbl/takedowns");
export const movePblTakedown = (
  id: string,
  body: { status: Exclude<PblTakedownStatus, "received">; note?: string },
): Promise<{ id: string; status: PblTakedownStatus }> =>
  adminPost(`/admin/pbl/takedowns/${enc(id)}`, body);

// ---------------------------------------------------------------------------
// v4.0.0 AI 课程工作室
// ---------------------------------------------------------------------------

export interface StudioRevisionRow {
  n: number;
  source: "ai" | "operator" | "repair" | "import";
  note: string;
  ok: boolean;
  errors: number;
  created_at: string;
}

export interface StudioMessage {
  role: "user" | "assistant" | "system" | "student";
  content: string;
  revision_n: number | null;
  created_at: string;
}

export interface StudioSession {
  id: string;
  title: string;
  brief: string;
  domain: string;
  status: "outline" | "drafting" | "ready" | "saved";
  busy: boolean;
  progress: { stage?: string; text?: string; at?: string; done?: number; total?: number };
  outline: Record<string, unknown>;
  current_revision: number;
  saved_micro_id: string | null;
  pack: PblMicroPack | null;
  report: PblCheckReport | null;
  revisions: StudioRevisionRow[];
  messages: StudioMessage[];
}

export interface StudioSessionRow {
  id: string;
  title: string;
  status: string;
  busy: boolean;
  current_revision: number;
  updated_at: string;
}

const STUDIO = "/admin/pbl/studio";

export const listStudioSessions = (): Promise<{ items: StudioSessionRow[] }> => adminGet(`${STUDIO}/sessions`);
export const createStudioSession = (brief: string, title = ""): Promise<StudioSession> =>
  adminPost(`${STUDIO}/sessions`, { brief, title });
export const importStudioPack = (pack: PblMicroPack): Promise<StudioSession> => adminPost(`${STUDIO}/import`, { pack });
export const getStudioSession = (id: string): Promise<StudioSession> => adminGet(`${STUDIO}/sessions/${enc(id)}`);
export const getStudioRevision = (
  id: string,
  n: number,
): Promise<{ n: number; pack: PblMicroPack; report: PblCheckReport; patch: Record<string, unknown> }> =>
  adminGet(`${STUDIO}/sessions/${enc(id)}/revisions/${n}`);
export const confirmStudioOutline = (id: string, outline: Record<string, unknown> | null): Promise<StudioSession> =>
  adminPost(`${STUDIO}/sessions/${enc(id)}/outline`, { outline });
export const retryStudioOutline = (id: string): Promise<StudioSession> =>
  adminPost(`${STUDIO}/sessions/${enc(id)}/retry-outline`, {});
export const sendStudioMessage = (id: string, text: string): Promise<StudioSession> =>
  adminPost(`${STUDIO}/sessions/${enc(id)}/messages`, { text });
export const simulateStudioStudent = (id: string): Promise<StudioSession> =>
  adminPost(`${STUDIO}/sessions/${enc(id)}/simulate`, {});
export const revertStudio = (id: string, n: number): Promise<StudioSession> =>
  adminPost(`${STUDIO}/sessions/${enc(id)}/revert`, { n });
export const editStudio = (
  id: string,
  body: { pack?: PblMicroPack; block_from?: number; block_path?: string; note?: string },
): Promise<StudioSession> => adminPost(`${STUDIO}/sessions/${enc(id)}/edit`, body);
export const branchStudio = (id: string, n: number): Promise<StudioSession> =>
  adminPost(`${STUDIO}/sessions/${enc(id)}/branch`, { n });
export const saveStudio = (id: string): Promise<{ micro_id: string; session: StudioSession }> =>
  adminPost(`${STUDIO}/sessions/${enc(id)}/save`, {});
export const deleteStudio = (id: string): Promise<{ deleted: boolean }> => adminDelete(`${STUDIO}/sessions/${enc(id)}`);
