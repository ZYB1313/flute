/**
 * 微项目（V2.3.0「做 · 项目」）学生端 API。
 *
 * 标准答案、干扰卡片的身份、没看过的提示都**不会**出现在这些响应里：判定在服务端，
 * 前端只负责把学生的作答原样送上去。这里的类型就是服务端白名单的镜像。
 */

import { fetchSseWithRefresh } from "./aiStream";
import { ApiError, apiGet, apiPost, BASE_URL, friendlyHttpMessage, http, toApiError } from "./client";

export type Mastery = "red" | "yellow" | "green";
export type Familiarity = "new" | "vague" | "known";

export const MASTERY_LABELS: Record<Mastery, string> = {
  red: "还不稳",
  yellow: "半掌握",
  green: "已掌握",
};

export const FAMILIARITY_LABELS: Record<Familiarity, string> = {
  new: "没学过",
  vague: "有点印象",
  known: "比较熟",
};

export interface MicroCard {
  code: string;
  title: string;
  hook: string;
  question: string;
  subject: string;
  dimension: string;
  dimension_label: string;
  difficulty: string;
  difficulty_label: string;
  lang: string;
  minutes: number;
  tags: string[];
  knowledge: string[];
  source: string;
  progress: "new" | "active" | "done";
  act: number;
  mastery: Mastery | null;
  /** 推荐理由（只在「接着做什么」里有）。 */
  reason?: string;
}

export interface Facet {
  value: string;
  label: string;
  count: number;
  mastery?: Mastery | null;
}

export interface Facets {
  total: number;
  subjects: Facet[];
  dimensions: Facet[];
  difficulties: Facet[];
  langs: Facet[];
  knowledge: Facet[];
}

export interface MicroQuery {
  q?: string;
  subject?: string;
  dimension?: string;
  difficulty?: string;
  knowledge?: string;
  progress?: string;
  max_minutes?: number;
  sort?: string;
  page?: number;
  size?: number;
}

export interface MicroHead {
  code: string;
  title: string;
  hook: string;
  question: string;
  scenario_md: string;
  subject: string;
  dimension_label: string;
  difficulty_label: string;
  minutes: number;
  tags: string[];
  knowledge: { name: string; brief: string }[];
  step_count: number;
  source: {
    title: string;
    ref: string;
    url: string;
    license: string;
    tier: string;
    attribution: string;
  } | null;
}

export interface MicroDetail extends MicroHead {
  active: { id: string; act: number } | null;
  last_completed: string | null;
  completed_count: number;
  related: MicroCard[];
  copyright_contact: string;
}

export interface ThreadCard {
  id: string;
  title: string;
  detail: string;
}

export interface ThreadState {
  placed: string[];
  excluded: string[];
  pinned: string[];
  checks: number;
  passed: boolean;
}

export interface ThreadView extends ThreadState {
  intro: string;
  cards: ThreadCard[];
  whys: { id: string; why: string }[];
}

export interface PlotAxis {
  min: number;
  max: number;
  step: number;
  label: string;
}

export interface PlotHandle {
  id: string;
  label: string;
  start: [number, number];
  lock: "x" | "y" | "";
}

export interface TableCell {
  blank?: boolean;
  given?: string | number;
}

export type StepKind =
  | "choice"
  | "numeric"
  | "formula"
  | "table"
  | "plot"
  | "text"
  | "sim"
  // v4.0.0
  | "explain"
  | "calc_verify"
  | "diagnose"
  | "predict"
  | "formula_sim"
  | "fit";

/** v4.0.0 分镜动画的一帧：在模型画面上停一下，配一句说明。 */
export interface StoryFrame {
  caption_md: string;
  values: Record<string, number>;
  layers: string[];
  hold_ms: number;
}

export interface ChoiceFace {
  prompt_md: string;
  options: { id: string; text: string }[];
  multi: boolean;
}

/** 互动实验的「先想后调」：选完就给反馈，不阻塞。 */
export interface IntentFace {
  prompt_md: string;
  options: { id: string; text: string; good: boolean; feedback: string }[];
}

export interface FitParam extends SimParam {}

export interface ClipFace {
  model: string;
  fixed: Record<string, number>;
  frames: StoryFrame[];
  spec?: unknown;
}

/** v3.9.0 互动实验：学生可调的一个量。 */
export interface SimParam {
  id: string;
  label: string;
  unit: string;
  min: number;
  max: number;
  step: number;
  start: number;
}

/** 达标条件。目标本身就是任务，所以下发；能达标的参数不下发。 */
export interface SimGoal {
  id: string;
  metric: string;
  op: "<=" | ">=" | "<" | ">";
  value: number;
  label: string;
}

export interface SimMetricSpec {
  id: string;
  label: string;
  unit: string;
}

/** 互动实验的作答：参数、试了几组、最近的实验记录（服务器复算，不信任浏览器的结论）。 */
export interface SimAnswer {
  values: Record<string, number>;
  trials: number;
  log: { values: Record<string, number>; ok: boolean }[];
  /** v4.0.0「先想后调」选的选项。 */
  intent?: string[];
}

/** 一步的题面；哪些字段有值取决于 kind。 */
export interface StepFace {
  id: string;
  kind: StepKind;
  title: string;
  prompt_md: string;
  block_title: string;
  hint_levels: number;
  options?: { id: string; text: string }[];
  multi?: boolean;
  fields?: { id: string; label: string; unit: string }[];
  prefix?: string;
  symbols?: { latex: string; label: string }[];
  corner?: string;
  columns?: string[];
  rows?: { label: string; cells: TableCell[] }[];
  x?: PlotAxis;
  y?: PlotAxis;
  series?: { label: string; style: "line" | "dots"; points: [number, number][] }[];
  connect?: boolean;
  handles?: PlotHandle[];
  placeholder?: string;
  model?: string;
  fixed?: Record<string, number>;
  params?: SimParam[];
  goals?: SimGoal[];
  metrics?: SimMetricSpec[];
  min_trials?: number;
  // ---- v4.0.0 ----
  spec?: unknown;
  layers?: string[];
  intent?: IntentFace;
  frames?: StoryFrame[];
  check?: ChoiceFace;
  formula_md?: string;
  cause_prompt?: string;
  causes?: { id: string; text: string }[];
  fix_prompt?: string;
  fixes?: { id: string; text: string }[];
  mode?: "choice" | "curve";
  change?: Record<string, number>;
  observe?: string;
  curve_x?: number[];
  hook?: string;
  hook_label?: string;
  variables?: { name: string; label: string }[];
  outputs?: string[];
  cases?: { id: string; label: string; fixed: Record<string, number>; goals: SimGoal[] }[];
  target?: string;
  x_var?: string;
  x_label?: string;
  y_label?: string;
  constants?: Record<string, number>;
  fit_params?: FitParam[];
  data?: [number, number][];
  tolerance?: { kind: "rel" | "rmse"; value: number };
  save_as?: string[];
  optional?: boolean;
  clip?: ClipFace;
  /** 用到的、来自学生自己前面结果的常量（课内 / 跨课传值）。 */
  carried?: { key: string; label: string; unit: string; value: number }[];
}

export interface OpenStep extends StepFace {
  locked: false;
  status: "open" | "done" | "waived" | "deferred" | "skipped";
  attempts: number;
  answer: StepAnswer;
  hints: string[];
  can_defer: boolean;
  success_md: string;
  /** 是否已在本轮查看过这一步的参考答案。 */
  answer_viewed?: boolean;
  /** 只有查看过答案后才由服务端下发。 */
  answer_md?: string;
  /** v4.0.0 先猜再验：已经锁定的预测。 */
  prediction?: unknown;
  prediction_ok?: boolean | null;
}

export interface LockedStep {
  id: string;
  title: string;
  block_title: string;
  locked: true;
}

export type RunStep = OpenStep | LockedStep;

/** 作答：choice 是选项 id 数组，其余见后端 `judge.py`。 */
export type StepAnswer =
  | string
  | string[]
  | Record<string, string>
  | Record<string, [number, number]>
  | SimAnswer
  /** v4.0.0 新题型的作答对象（形状见 components/pbl/steps/*）。 */
  | { [key: string]: unknown }
  | null;

export interface ChapterLink {
  space: string;
  slug: string;
  path: string;
  title: string;
  node_id: string;
}

export interface RunSummary {
  knowledge: {
    name: string;
    brief: string;
    before: Familiarity | null;
    after: Mastery | null;
    next_review: string | null;
    chapters: ChapterLink[];
  }[];
  sample: string;
  next: MicroCard[];
  path: { code: string; title: string; done: number; total: number } | null;
}

export interface CoachTurn {
  q: string;
  a: string;
  persona?: string;
}

export interface Run {
  /** v4.0.0 跨课传值：开课时从前一课带来的值（没做过时用典型值）。 */
  carry?: Record<string, { value: number; from_default: boolean; label: string }>;
  id: string;
  status: "active" | "completed" | "abandoned";
  act: number;
  prediction: string;
  self_ratings: Record<string, Familiarity>;
  thread: ThreadView | null;
  steps: RunStep[];
  ready_to_deliver: boolean;
  delivery_prompt: string;
  delivery: string;
  delivery_tier: string | null;
  help_count: number;
  demo_ready: boolean;
  demo_after: number;
  coach_log: CoachTurn[];
  completed_at: string | null;
  micro: MicroHead;
  demo: { unlocked: boolean; price: number; free_left: number } | null;
  /** 当前生效的 PBL 功能价格，用于查看答案等二次确认前明示费用。 */
  prices?: Record<string, number>;
  summary?: RunSummary;
}

export interface ThreadResult {
  passed: boolean;
  code: string;
  ask: string;
  at: number | null;
  card: string | null;
  session?: Run;
}

export interface StepResult {
  verdict: "correct" | "incorrect" | "unreadable" | "uncertain";
  passed: boolean;
  ask: string;
  wrong: string[];
  tier: string;
  success_md?: string;
  can_defer?: boolean;
  session?: Run;
  /** v4.0.0：服务器复算的结果，用来在画面里回放。 */
  replay?: Record<string, unknown>;
  /** v4.0.0 先猜再验：真实结果与预测对比。 */
  reveal?: PredictReveal;
}

export interface PredictReveal {
  before: Record<string, number>;
  after: Record<string, number>;
  prediction: unknown;
  prediction_ok: boolean;
  metrics_before: Record<string, number>;
  metrics_after: Record<string, number>;
  actual?: number[];
}

export interface RevealAnswerResult {
  answer_md: string;
  credits: number;
  session: Run;
}

export interface HelpResult {
  level: number;
  text: string;
  step: string | null;
  exhausted: boolean;
  card: string | null;
  at?: number | null;
  thread?: ThreadState;
  help_count: number;
  demo_ready: boolean;
}

export interface DeliverResult {
  completed: boolean;
  tier: string;
  ask: string;
  grade?: Mastery;
  session?: Run;
}

export interface MyPbl {
  active: {
    session_id: string;
    code: string;
    title: string;
    question: string;
    act: number;
    steps_done: number;
    step_count: number;
    updated_at: string;
  }[];
  mastery: {
    knowledge: string;
    before: Familiarity | null;
    state: Mastery;
    due_at: string | null;
  }[];
  completed: number;
  due_count: number;
  retry_count: number;
}

export interface ReviewCard {
  id: string;
  knowledge: string;
  state: Mastery;
  stage: number;
  question: string;
  answer: string;
  micro: { code: string; title: string };
}

export interface RetryItem {
  session_id: string;
  micro: { code: string; title: string };
  question: string;
  step: StepFace;
}

export interface Reviews {
  cards: ReviewCard[];
  retries: RetryItem[];
  upcoming: { knowledge: string; due_at: string; state: Mastery }[];
}

export interface PathSummary {
  code: string;
  title: string;
  intro: string;
  items: MicroCard[];
  done: number;
  total: number;
  minutes: number;
  knowledge: string[];
  completed: boolean;
}

export interface PathReview {
  seq: number;
  content_md: string;
  at: string;
}

export interface PathDetail extends PathSummary {
  checklist: { knowledge: string; state: Mastery | null; chapters: ChapterLink[] }[];
  reviews: PathReview[];
  review_price: number;
  review_left: number;
}

export interface MicroPage {
  items: MicroCard[];
  meta: { page: number; size: number; total: number; pages: number };
}

/** 有模型参与判定的请求：服务端自己有上限，比全局 30 秒长。 */
const JUDGE = { timeout: 60_000 };

const enc = encodeURIComponent;

export function listMicros(query: MicroQuery): Promise<MicroPage> {
  const params = Object.fromEntries(
    Object.entries(query).filter(([, v]) => v !== undefined && v !== ""),
  );
  return apiGet("/pbl/micros", params);
}

export const fetchFacets = (): Promise<Facets> => apiGet("/pbl/facets");
export const fetchMicro = (code: string): Promise<MicroDetail> => apiGet(`/pbl/micros/${enc(code)}`);
export const startRun = (code: string, restart = false): Promise<Run> =>
  apiPost(`/pbl/micros/${enc(code)}/sessions`, { restart });
export const fetchRun = (id: string): Promise<Run> => apiGet(`/pbl/sessions/${enc(id)}`);
export const savePrediction = (
  id: string,
  body: { text: string; ratings: Record<string, Familiarity> },
): Promise<Run> => apiPost(`/pbl/sessions/${enc(id)}/prediction`, body);

/** 自动保存画布，不判定。 */
export async function saveThread(
  id: string,
  body: { placed: string[]; excluded: string[] },
): Promise<void> {
  try {
    await http.put(`/pbl/sessions/${enc(id)}/thread`, body);
  } catch (err) {
    throw toApiError(err);
  }
}

export const checkThread = (
  id: string,
  body: { placed: string[]; excluded: string[] },
): Promise<ThreadResult> => apiPost(`/pbl/sessions/${enc(id)}/thread/check`, body);
export const checkStep = (id: string, step: string, answer: StepAnswer): Promise<StepResult> =>
  apiPost(`/pbl/sessions/${enc(id)}/steps/${enc(step)}/check`, { answer }, JUDGE);
export const revealStepAnswer = (id: string, step: string): Promise<RevealAnswerResult> =>
  apiPost(`/pbl/sessions/${enc(id)}/steps/${enc(step)}/answer`, {}, JUDGE);
export const deferStep = (id: string, step: string): Promise<Run> =>
  apiPost(`/pbl/sessions/${enc(id)}/steps/${enc(step)}/defer`);
/** v4.0.0：跳过挑战步（不影响掌握度）。 */
export const skipChallenge = (id: string, step: string): Promise<Run> =>
  apiPost(`/pbl/sessions/${enc(id)}/steps/${enc(step)}/skip`);
export const askHelp = (id: string): Promise<HelpResult> => apiPost(`/pbl/sessions/${enc(id)}/help`);
export const openDemo = (
  id: string,
): Promise<{ demo_md: string; free: boolean; credits: number }> =>
  apiPost(`/pbl/sessions/${enc(id)}/demo`);
export const deliver = (id: string, text: string): Promise<DeliverResult> =>
  apiPost(`/pbl/sessions/${enc(id)}/deliver`, { text }, JUDGE);
export const checkRetry = (id: string, step: string, answer: StepAnswer): Promise<StepResult> =>
  apiPost(`/pbl/sessions/${enc(id)}/retries/${enc(step)}`, { answer }, JUDGE);

export const fetchMyPbl = (): Promise<MyPbl> => apiGet("/pbl/me");
export const fetchReviews = (): Promise<Reviews> => apiGet("/pbl/reviews");
export const rateReview = (id: string, rating: "good" | "fuzzy" | "forgot"): Promise<unknown> =>
  apiPost(`/pbl/reviews/${enc(id)}/rate`, { rating });
export const fetchPaths = (): Promise<{ items: PathSummary[] }> => apiGet("/pbl/paths");
export const fetchPath = (code: string): Promise<PathDetail> => apiGet(`/pbl/paths/${enc(code)}`);
export const requestPathReview = (code: string): Promise<PathReview> =>
  apiPost(`/pbl/paths/${enc(code)}/review`, {}, { timeout: 180_000 });
export const reportMicro = (
  code: string,
  body: { reason: string; contact: string },
): Promise<{ id: string }> => apiPost(`/pbl/micros/${enc(code)}/report`, body);

export type CoachEvent = { type: "delta"; text: string } | { type: "queued" } | { type: "done" };

/**
 * 问教练：逐帧产出回答。
 *
 * Throws:
 *   ApiError: 次数用完、功能关闭或网络失败（都发生在开流之前）。
 */
export async function* streamCoach(
  id: string,
  question: string,
  signal?: AbortSignal,
  simValues?: Record<string, number> | null,
): AsyncGenerator<CoachEvent> {
  const response = await fetchSseWithRefresh(`${BASE_URL}/pbl/sessions/${enc(id)}/coach`, {
    method: "POST",
    credentials: "include",
    signal,
    headers: { "Content-Type": "application/json" },
    // v3.9.0：互动实验步带上学生此刻的参数，服务器复算结果后交给教练。
    body: JSON.stringify(simValues ? { question, sim_values: simValues } : { question }),
  });
  if (!response.ok || !response.body) {
    let message = friendlyHttpMessage(response.status);
    let code = response.status * 100;
    try {
      const body = (await response.json()) as { code?: number; msg?: string };
      message = body.msg || message;
      code = body.code ?? code;
    } catch {
      /* 不是 JSON：用状态码对应的说明。 */
    }
    throw new ApiError(message, code, null, response.status);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      const frames = buffer.split("\n\n");
      buffer = done ? "" : (frames.pop() ?? "");
      for (const frame of frames) {
        const line = frame.split("\n").find((l) => l.startsWith("data:"));
        if (!line) continue;
        let event: CoachEvent;
        try {
          event = JSON.parse(line.slice(5)) as CoachEvent;
        } catch {
          continue; // 坏帧跳过，不中断整段回答。
        }
        yield event;
      }
      if (done) break;
    }
  } finally {
    reader.releaseLock();
  }
}
