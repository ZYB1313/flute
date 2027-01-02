/**
 * V2.0.0 大题刷题与改错题（V-A1）的 API 层。
 *
 * 契约纪律
 * --------
 * * 判定三态 `correct | incorrect | uncertain`（V-D2）：`uncertain` 是诚实态，
 *   不是错误态 —— 前端不得把它渲染成「答错」，也不得据此扣分。
 * * 防泄露（V-F3）：题目投影只含题面与公开参考步骤；错题快照只含学生自己的
 *   作答。`first_error_idx` / `standard_reason` / 标准答案**不在任何响应里**，
 *   前端类型也不声明它们 —— 即使后端误传，类型层就没有渲染它们的入口。
 * * step2 是 solve 里唯一的 AI 入口（A1 强制 SSE），走与问答相同的
 *   fetchSseWithRefresh（401 静默刷新重放一次）；其余判定端点零模型调用（V-D4）。
 */

import { fetchSseWithRefresh } from "./aiStream";
import { ApiError, apiGet, apiPost, apiPut, BASE_URL } from "./client";
import { inkAttemptId, inkIncludedLeft } from "@/composables/inkAllowance";
import type { StepTrace } from "@/composables/writingTrace";

/**
 * 单步判定四态（与后端 SolveVerdict 的 wire 值一致）。
 * skipped（V2.0.5）：学生二次确认后主动跳过，不扣分、不产错题。
 */
export type SolveVerdict = "correct" | "incorrect" | "uncertain" | "skipped";

/** 改错三台阶进度（与后端 SolveErrorStage 的 wire 值一致）。 */
export type SolveErrorStage = "none" | "located" | "explained" | "corrected";

/** 公开参考步骤：学习材料，学生可见（kind 是教学元数据，不是秘密）。 */
/** V3.8.0 会了才省：某一类常规步独立做对的进度。 */
export interface SolvePractice {
  skill: string;
  /** 「代入求值」「求导计算」等。 */
  label: string;
  done: number;
  need: number;
}

export interface SolveRefStep {
  ordinal: number;
  /** 还要学生自己写的常规步为空串，写对后随判定下发。 */
  step_md: string;
  kind: string;
  practice?: SolvePractice;
}

/**
 * 学生视角的题目投影（V-F3）。
 *
 * 刻意**不**声明 answer_md / first_error_idx / standard_reason：
 * 类型里没有的字段，组件就没有顺手渲染它的机会。
 */
export interface SolveProblem {
  id: string;
  ordinal: number;
  title: string;
  statement_md: string;
  ref_steps: SolveRefStep[];
  /** V2.2.1（需求⑤）：开头引导（保留数学段），重进恢复用。旧后端可缺省。 */
  opening_md?: string;
  /** V2.1.1（契约1）：最近新出（跨书）投影附带的归属与时间；书内列表不带。 */
  space_slug?: string;
  space_name?: string;
  /** 最近列表只收 created_at 在最近 48 小时内的题（后端按数据库时钟判定）。 */
  created_at?: string | null;
}

/** V2.1.1（契约1）：最近做过的一条 attempt 摘要（跨书）。 */
export interface SolveRecentAttempt {
  attempt_id: string;
  problem_id: string;
  space_slug: string;
  space_name: string;
  title: string;
  status: string;
  created_at: string | null;
  steps_done: number;
}

/** GET /solve/recent 响应（契约1）：三个区各自按时间倒序，前端按返回顺序渲染。
 *  problems 只含最近 48 小时内发布的题（服务端过滤）；attempts/error_items 不受时间窗影响。 */
export interface SolveRecentResult {
  problems: SolveProblem[];
  attempts: SolveRecentAttempt[];
  error_items: SolveErrorItem[];
}

/** 错题条目：steps 是学生自己的作答快照，绝非参考答案。 */
export interface SolveErrorItem {
  id: string;
  problem_id: string;
  problem_title: string;
  statement_md: string;
  /** V2.2.0：投影不含 verdict（防泄露 V-F3）；lead_md 是步骤间只读推理文字。 */
  steps: { ordinal: number; latex: string; lead_md?: string }[];
  stage: SolveErrorStage;
  /** V3.5.0：学生自己已经找对的错行（0-based）；没找对之前后端不下发（V-F3）。 */
  located_idx?: number;
  created_at: string | null;
  /**
   * 来源（公开教学元数据，不是秘密）：`attempt`=学生自己答错入队，
   * `auto`=系统自动命制（把关键步骤改成概念性错误等学生指出）。
   * 旧后端不带该字段时按 attempt 处理。
   */
  source?: "attempt" | "auto";
  /**
   * V2.1.1（契约5）：已生成的解释层数（=len(explain_history)，0 表示未解释）。
   * 旧后端不带该字段时按「本地是否已有解释文本」兜底。
   */
  explanation_level?: number;
  /** V2.1.1（契约1）：最近列表跨书投影附带的书籍归属（书内列表不带）。 */
  space_slug?: string;
  space_name?: string;
  /** v4.5.0：错因类别（找茬题注入的那类错，或学生自己的错对上的那类）。 */
  error_rule?: string | null;
  error_label?: string | null;
  /** v4.5.0：陪写时写错又当场改对的那一步。 */
  self_fixed?: boolean;
  /** v4.5.0：按时重做（1 天、3 天、7 天），满 review_rounds 轮算掌握。 */
  review_round?: number;
  review_rounds?: number;
  review_due_at?: string | null;
  review_due?: boolean;
  mastered?: boolean;
}

/**
 * 刷题试用额度：两小模式各 2 道、终身制（非每日）。
 * 非试用账号 trial=false，used 恒 0，前端不展示额度条。
 */
export interface SolveTrialQuota {
  trial: boolean;
  limit: number;
  practice_used: number;
  correction_used: number;
  /** v3.2.0：两个模式每成功生成一道新题的 Credits 定价（与后端扣费同源）。 */
  pricing?: { practice: number; correction: number; /** 手写识别每次成功的价格。 */ ink?: number };
}

/** 一次作答的收尾汇总（后端只写一条 learning_entries，V-C2）。 */
export interface SolveCompleteSummary {
  attempt_id: string;
  steps_total: number;
  correct: number;
  incorrect: number;
  uncertain: number;
  /** V2.0.5 主动跳过的关键步数；旧后端不带该字段时按 0 处理。 */
  skipped?: number;
  already_completed: boolean;
}

/** 符号检查结果。reason 是机器码（timeout/outside_whitelist…），仅供日志。 */
export interface SolveCheckResult {
  verdict: SolveVerdict;
  reason?: string;
}

/** step2 SSE 事件：与问答同形状的最小子集。 */
export type SolveExplainEvent =
  | { type: "delta"; text: string }
  | { type: "usage"; tokens: number }
  | { type: "done" };

/** V2.0.1 大题陪写：AI 生成大题的步骤骨架（key=学生写的关键步，routine=AI 补写）。 */
export type SolveGenStepKind = "key" | "routine";

export interface SolveGenStep {
  ordinal: number;
  kind: SolveGenStepKind;
  step_md: string;
  practice?: SolvePractice;
}

/** POST /solve/spaces/{slug}/generate 的响应（跨组契约，V2.0.1）。 */
/**
 * v4.5.0 出题选项：题型、难度，或用学生自己的作业 / 试卷作题源。
 * 全部缺省时与旧调用一致（按知识点、自动轮换）。
 */
export interface SolveGenerateOptions {
  problem_type?: "auto" | "calc" | "proof" | "synthesis" | "application";
  difficulty?: "auto" | "basic" | "medium" | "hard";
  /** original 照原题转写；variant 出同类新题。 */
  origin?: "book" | "original" | "variant";
  /** 本书里的一页（自建库导入的作业、试卷）。 */
  source_node_id?: string;
  /** 学生粘贴的题目文字。 */
  source_text?: string;
  /** 题号，如「第 3 题」。 */
  source_pick?: string;
  /** 改错题：优先造这一类错（来自学生自己常犯的错）。 */
  target_rule?: string;
}

export interface SolveGenerateResult {
  problem_id: string;
  title: string;
  statement_md: string;
  steps: SolveGenStep[];
  quota: SolveTrialQuota;
  /** v3.2.0：本次实际扣除的 Credits；试用免费额度内为 0。 */
  credits_charged?: number;
  /** V2.2.0：第一个关键步之前的答案开头引导（不含关键步本身）。旧后端可缺省。 */
  opening_md?: string;
  /** v4.6.0：这道题怎么付的——free 每日免费 / pass 通行证 / paid 扣 Credits / trial 试用额度。 */
  paid_by?: "free" | "pass" | "paid" | "trial";
}

/**
 * 多层次提示：重复调用 level 递增到 max_level，越来越直白。
 *
 * V2.1.1（契约4）：level==3 即「代写」——后端执行 reveal 并带回
 * revealed=true 与 routine 步骤窗口；level1/2 不带这两个字段。
 */
export interface SolveHintResult {
  level: number;
  max_level: number;
  hint_md: string;
  revealed?: boolean;
  steps?: { ordinal: number; kind: string; step_md: string }[];
}

/** V2.1.1（契约2）：提交思路 → AI 给一次引导（不代写、不泄答案）。 */
export interface SolveIdeaResult {
  step_ordinal: number;
  guidance_md: string;
}

/** reveal 返回的补写步。V2.1.2：include_anchor=true 时首行可为 key（锚步完整解答）。 */
export interface SolveRevealedStep {
  ordinal: number;
  kind: "routine" | "key";
  step_md: string;
}

/**
 * AI 生成一道与知识应用相关的大题（计算/证明应用题）。
 *
 * 试用超额 40313（SOLVE_TRIAL_LIMIT）：store 复用既有 quotaBlocked 通路。
 */
export function generateSolveProblem(
  slug: string,
  mode: "solve" | "correct",
  options?: SolveGenerateOptions,
): Promise<SolveGenerateResult> {
  // V2.0.3：服务端生成预算最长 180s（后台可配），全局 30s 会把慢而正常的
  // 生成误报成「请求超时」。190s > 180s 服务端上限，且 < nginx 200s。
  return apiPost<SolveGenerateResult>(
    `/solve/spaces/${encodeURIComponent(slug)}/generate`,
    { mode, ...options },
    { timeout: 190_000 },
  );
}

/** 请求某关键步的下一层提示（level 递增到 max_level）。 */
export function fetchSolveHint(
  attemptId: string,
  stepOrdinal: number,
): Promise<SolveHintResult> {
  // V2.0.3：提示生成服务端预算最长 60s，65s 覆盖它且 < nginx 200s。
  return apiPost<SolveHintResult>(
    `/solve/attempts/${encodeURIComponent(attemptId)}/hint`,
    { step_ordinal: stepOrdinal },
    { timeout: 65_000 },
  );
}

/**
 * V2.0.5 跳过本步（学生二次确认后）：只允许关键步，落 verdict=skipped，
 * 不扣分、不产错题；重复跳过幂等回放（already_skipped=true）。零模型调用。
 */
export function skipSolveStep(
  attemptId: string,
  stepOrdinal: number,
): Promise<{ step_ordinal: number; verdict: "skipped"; already_skipped: boolean; step_md?: string }> {
  return apiPost<{ step_ordinal: number; verdict: "skipped"; already_skipped: boolean; step_md?: string }>(
    `/solve/attempts/${encodeURIComponent(attemptId)}/skip`,
    { step_ordinal: stepOrdinal },
  );
}

/**
 * 用户写对某 key 步后，AI 补写该步之后到下一个 key 步之前的 routine 步。
 *
 * V2.0.4：补写内容由 AI 详尽生成（generated=true），生成失败回退参考步骤
 * （generated=false）；同 upto_ordinal 重复调用幂等回放，不重复生成。
 * V2.1.2：includeAnchor=true 时窗口含锚步本身——AI 先写该关键步的完整正确
 * 解答（kind="key"），再补写到下一关键步之前；缓存按 flag 区分不串。
 */
export function revealSolveSteps(
  attemptId: string,
  uptoOrdinal: number,
  includeAnchor = false,
): Promise<{ steps: SolveRevealedStep[]; generated?: boolean }> {
  // 补写走大题模型池短生成（服务端 ≤25s），70s 覆盖排队与回退重试。
  return apiPost<{ steps: SolveRevealedStep[]; generated?: boolean }>(
    `/solve/attempts/${encodeURIComponent(attemptId)}/reveal`,
    { upto_ordinal: uptoOrdinal, include_anchor: includeAnchor },
    { timeout: 70_000 },
  );
}

/** 列出本书已发布题目（仅 published；来源节点软删后自动隐藏）。
 *  V2.1.1（契约6）：AI 新题由后端置顶，前端按返回顺序渲染，不再排序。 */
export function fetchSolveProblems(slug: string): Promise<{ problems: SolveProblem[] }> {
  return apiGet<{ problems: SolveProblem[] }>(
    `/solve/spaces/${encodeURIComponent(slug)}/problems`,
  );
}

/**
 * V2.1.1（契约1）：未选书时的「最近」聚合（跨书，无 slug）。
 * problems ≤12 且只含最近 48 小时内发布的题（created_at，服务端按数据库时钟过滤）、
 * attempts ≤8、error_items ≤8，均按时间倒序；可见性=授权书 ∪ 本人私有书，
 * 由后端过滤，前端照单渲染，不再按本机时间二次筛选。
 */
export function fetchSolveRecent(): Promise<SolveRecentResult> {
  return apiGet<SolveRecentResult>("/solve/recent");
}

/**
 * V2.1.1（契约2）：提交某步的思路文本，AI 评估方向并给一次引导
 * （guidance_md），不代写、不泄答案；同 step 幂等缓存回放。
 */
export function submitSolveIdea(
  attemptId: string,
  stepOrdinal: number,
  ideaText: string,
): Promise<SolveIdeaResult> {
  // 思路引导走大题模型池短生成（服务端 ≤60s），65s 覆盖它且 < nginx 200s。
  return apiPost<SolveIdeaResult>(
    `/solve/attempts/${encodeURIComponent(attemptId)}/idea`,
    { step_ordinal: stepOrdinal, idea_text: ideaText },
    { timeout: 65_000 },
  );
}

/** V3.5.0「说动作」的结果：formula/move 带式子，ask 带反问，unavailable=没写成。 */
export interface SolveMoveResult {
  kind: "formula" | "move" | "ask" | "unavailable";
  latex: string;
  /** 机器核对：verified 已核对 / unverified 核对不了 / mismatch 与上一行不相等。 */
  check: "verified" | "unverified" | "mismatch" | "none";
  question: string;
  options: string[];
}

/** V3.5.0 手写识别的单价与余额；trial_left 仅试用账号有值（累计 3 次）。 */
export interface SolveInkQuote {
  enabled: boolean;
  price: number;
  balance: number;
  trial_left: number | null;
}

export interface SolveInkResult {
  /** 为空表示没认出来（不扣费）。 */
  latex: string;
  confidence: number;
  doubtful: boolean;
  charged: number;
  /** v4.6.0：这道题还剩几次含在题价里的识别（不带题目时为 0）。 */
  included_left?: number;
  quote: SolveInkQuote;
}

export function fetchSolveInkQuote(): Promise<SolveInkQuote> {
  return apiGet<SolveInkQuote>("/solve/ink");
}

/** 平板手写识别：image 为 PNG data URL；成功识别才扣 Credits。 */
export async function recognizeSolveInk(image: string): Promise<SolveInkResult> {
  // 服务端排队 ≤10s、限流重试 ≤2.2s、单次识别 ≤12s。
  // v4.6.0：带上正在做的那道题，前几次识别含在题价里不另扣。
  const attemptId = inkAttemptId.value;
  const out = await apiPost<SolveInkResult>(
    "/solve/ink",
    attemptId ? { image, attempt_id: attemptId } : { image },
    { timeout: 45_000 },
  );
  if (attemptId && typeof out.included_left === "number") inkIncludedLeft.value = out.included_left;
  return out;
}

/** 说这一步做什么，系统写出式子；只代笔，不判分、不落步骤。 */
export function writeSolveMove(
  attemptId: string,
  stepOrdinal: number,
  text: string,
  baseLatex: string,
): Promise<SolveMoveResult> {
  // 服务端最多两次 25s 书写加符号核对，65s 覆盖它且 < nginx 200s。
  return apiPost<SolveMoveResult>(
    `/solve/attempts/${encodeURIComponent(attemptId)}/move`,
    { step_ordinal: stepOrdinal, text, base_latex: baseLatex },
    { timeout: 65_000 },
  );
}

/** 确定性符号检查（V-D1/V-D4：零模型调用）。 */
export function checkSolveExpressions(
  latexA: string,
  latexB: string,
): Promise<SolveCheckResult> {
  // V2.0.3：等价性兜底可能走一次短 AI 判定，40s 覆盖其服务端预算。
  return apiPost<SolveCheckResult>(
    "/solve/check",
    { latex_a: latexA, latex_b: latexB },
    { timeout: 40_000 },
  );
}

/** 开始（或续用）一次作答。space_id 由路径 slug 服务端注入（H1）。 */
export function createSolveAttempt(
  slug: string,
  problemId: string,
): Promise<{ attempt_id: string; resumed: boolean }> {
  return apiPost<{ attempt_id: string; resumed: boolean }>(
    `/solve/spaces/${encodeURIComponent(slug)}/attempts`,
    { problem_id: problemId },
  );
}

/**
 * 提交一步作答，返回确定性判定 + 可选 AI 反馈（V2.0.3）。
 *
 * feedback_md 是判定之外的附加引导/鼓励文案：判定本身仍是纯符号三态，
 * 反馈生成失败时后端回退静态文案，旧后端不带该字段时前端按无反馈处理。
 */
export function submitSolveStep(
  attemptId: string,
  ordinal: number,
  latex: string,
  /** 这一步写了多个式子时逐个传，逐个判定。 */
  parts: string[] = [],
  /** v4.5.0：这一步的书写过程（停顿、擦改），不影响对错。 */
  trace?: StepTrace,
): Promise<{
  ordinal: number;
  verdict: SolveVerdict;
  reason?: string;
  feedback_md?: string;
  part_verdicts?: SolveVerdict[];
  practice?: SolvePractice & { counted: boolean };
  step_md?: string;
  fluency?: SolveFluency | null;
  trace_note?: string;
}> {
  // V2.0.3：判定后可能追加一次短反馈生成（服务端 ≤60s），70s 覆盖它。
  return apiPost<{
    ordinal: number;
    verdict: SolveVerdict;
    part_verdicts?: SolveVerdict[];
    practice?: SolvePractice & { counted: boolean };
    step_md?: string;
    reason?: string;
    feedback_md?: string;
  }>(
    `/solve/attempts/${encodeURIComponent(attemptId)}/steps`,
    {
      ordinal,
      latex,
      ...(parts.length > 1 ? { parts } : {}),
      ...(trace ? { trace } : {}),
    },
    { timeout: 70_000 },
  );
}

/** v4.5.0 书写过程看出来的熟练程度。 */
export type SolveFluency = "fluent" | "hesitant" | "struggled";

/** v4.5.0 整页手写批改的结果。 */
export interface SolvePageResult {
  lines: { n: number; latex: string; verdict: SolveVerdict }[];
  keys: { ordinal: number; verdict: "correct" | "incorrect" | "missing"; line: number | null }[];
  first_error: number | null;
  comment_md: string;
  fluency: SolveFluency | null;
  trace_note: string;
  left: number;
}

/** v4.5.0 整页手写：整道题的解答一次交上来批改（判定计入题价，不另收费）。 */
export function submitSolvePage(
  attemptId: string,
  lines: string[],
  trace?: StepTrace,
): Promise<SolvePageResult> {
  return apiPost<SolvePageResult>(
    `/solve/attempts/${encodeURIComponent(attemptId)}/page`,
    trace ? { lines, trace } : { lines },
    { timeout: 90_000 },
  );
}

/** v4.5.0 掌握度：按知识点、步骤类型汇总（含书写过程里的犹豫与擦改）。 */
export interface SolveMasteryRow {
  name: string;
  score: number;
  level: "solid" | "shaky" | "weak";
  level_label: string;
  evidence: number;
}

export interface SolveReviewSummary {
  due: number;
  mastered: number;
  own_total: number;
  weak: { rule: string; label: string; count: number }[];
}

export interface SolveMastery {
  topics: SolveMasteryRow[];
  skills: SolveMasteryRow[];
  fluency: Record<string, number>;
  evidence: number;
  review: SolveReviewSummary;
}

export function fetchSolveMastery(space?: string): Promise<SolveMastery> {
  return apiGet<SolveMastery>("/solve/mastery", space ? { space } : undefined);
}

/** 收尾：一条学习汇总 + 错题入队（幂等）。 */
export function completeSolveAttempt(attemptId: string): Promise<SolveCompleteSummary> {
  return apiPost<SolveCompleteSummary>(
    `/solve/attempts/${encodeURIComponent(attemptId)}/complete`,
  );
}

/** 本书的改错队列（V-F3 投影）。 */
export function fetchSolveErrorItems(
  slug: string,
): Promise<{ items: SolveErrorItem[]; review?: SolveReviewSummary }> {
  return apiGet<{ items: SolveErrorItem[]; review?: SolveReviewSummary }>(
    `/solve/spaces/${encodeURIComponent(slug)}/error-items`,
  );
}

/** 刷题试用额度：两小模式各 2 道、终身制。非试用态 trial=false。 */
export function fetchSolveTrialQuota(): Promise<SolveTrialQuota> {
  return apiGet<SolveTrialQuota>("/solve/trial-quota");
}

/**
 * 自动命制一道改错题（系统把关键步骤改成概念性错误，等学生指出）。
 *
 * 试用额度用完时后端回 403 / SOLVE_TRIAL_LIMIT(40313)，store 据此弹
 * 与自建库一致的购买激活码弹窗；无可命制题目时 404 人话降级。
 */
export function generateSolveCorrection(
  slug: string,
  options?: SolveGenerateOptions,
): Promise<{ item: SolveErrorItem; credits_charged?: number }> {
  // V2.0.6：改错命制走 AI 兜底时与陪写同预算（服务端最长 180s）。
  // 全局 30s 会把慢而正常的生成误报成「请求超时」，而后台仍会落库
  // ——这正是「报超时但刷新后题目出现」的根因。190s > 180s 且 < nginx 200s。
  return apiPost<{ item: SolveErrorItem; credits_charged?: number }>(
    `/solve/spaces/${encodeURIComponent(slug)}/corrections/generate`,
    options ? { ...options } : undefined,
    { timeout: 190_000 },
  );
}

/**
 * V2.0.6 改错题分级 AI 提示：重复调用 level 递增到 max_level，
 * 越来越直白（方向 → 概念名 → 错误类型），但绝不报出错步下标（V-F3）。
 */
export function fetchSolveErrorHint(itemId: string): Promise<SolveHintResult> {
  // 提示生成服务端预算最长 60s，65s 覆盖它且 < nginx 200s。
  return apiPost<SolveHintResult>(
    `/solve/error-items/${encodeURIComponent(itemId)}/hint`,
    {},
    { timeout: 65_000 },
  );
}

/** 台阶一：学生自己定位第一个错步（0-based）。
 *  accepted=是否第一个错步（推进台阶二）；V2.2.0 多错步：is_error=所猜是否
 *  任一错步（猜中非首个错步时给诚实反馈，不泄露其余错步位置）。 */
export function solveErrorStep1(
  itemId: string,
  firstErrorIdx: number,
): Promise<{ accepted: boolean; is_error?: boolean }> {
  return apiPost<{ accepted: boolean; is_error?: boolean }>(
    `/solve/error-items/${encodeURIComponent(itemId)}/step1`,
    { first_error_idx: firstErrorIdx },
  );
}

/** 台阶三：订正表达式的符号检查（零模型）。 */
export function solveErrorStep3(
  itemId: string,
  correctedLatex: string,
  /** v4.5.0：订正式来自「AI 填写」时为 true，这一轮复习不算数。 */
  assisted?: boolean,
): Promise<SolveCheckResult> {
  return apiPost<SolveCheckResult>(
    `/solve/error-items/${encodeURIComponent(itemId)}/step3`,
    assisted ? { corrected_latex: correctedLatex, assisted: true } : { corrected_latex: correctedLatex },
  );
}

/**
 * V2.2.1（需求③）台阶三「AI 填写」：零模型返回参考步原式，
 * 学生确认后仍需自己点「提交订正」走符号判定。守卫与 step3 同口径。
 */
export function fetchSolveCorrectAssist(
  itemId: string,
): Promise<{ corrected_latex: string }> {
  return apiPost<{ corrected_latex: string }>(
    `/solve/error-items/${encodeURIComponent(itemId)}/correct-assist`,
  );
}

/**
 * V2.1.2「再做一遍」：把一道错题的三台阶进度整体归零重刷。
 * 服务端清空解释/订正式/提示与解释历史，stage 回 none；错步快照与
 * 判定依据保留（重刷同一处错误）。响应是学生投影（V-F3：无下标无错因）。
 */
export function restartSolveErrorItem(itemId: string): Promise<SolveErrorItem> {
  return apiPost<SolveErrorItem>(
    `/solve/error-items/${encodeURIComponent(itemId)}/restart`,
  );
}

/**
 * V2.2.0（需求④）「从头重做」：把一次大题作答整体归零重写。
 * 服务端清空全部步骤与过程事件（提交/跳过/提示/揭晓/思路），状态回
 * in_progress；学习台账与改错队列保留（同一作答只入账一次）。零 AI。
 */
export function restartSolveAttempt(
  attemptId: string,
): Promise<{ attempt_id: string; reset: boolean }> {
  return apiPost<{ attempt_id: string; reset: boolean }>(
    `/solve/attempts/${encodeURIComponent(attemptId)}/restart`,
  );
}

/** SSE 帧分隔符：一个空行。 */
const FRAME_DELIMITER = "\n\n";

/** 从非 2xx 响应构造 ApiError（与 feynman/quiz 同口径）。 */
async function errorFromResponse(response: Response): Promise<ApiError> {
  let message = "请求失败，请稍后重试";
  let code = -1;
  try {
    const body = (await response.json()) as { msg?: string; code?: number };
    if (typeof body.msg === "string" && body.msg) {
      message = body.msg;
    }
    if (typeof body.code === "number") {
      code = body.code;
    }
  } catch {
    // 响应体不是 JSON（网关 502 之类）：保留人话默认值。
  }
  return new ApiError(message, code, null, response.status);
}

/** 解析一帧 SSE；心跳/坏 JSON/未知 type 一律忽略。 */
function parseFrame(frame: string): SolveExplainEvent | null {
  const dataLines: string[] = [];
  for (const rawLine of frame.split("\n")) {
    const line = rawLine.trim();
    if (line === "" || line.startsWith(":")) continue;
    if (line.startsWith("data:")) {
      dataLines.push(line.slice("data:".length).trim());
    }
  }
  if (dataLines.length === 0) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(dataLines.join("\n"));
  } catch {
    return null;
  }
  if (typeof parsed !== "object" || parsed === null) return null;
  const record = parsed as Record<string, unknown>;
  switch (record.type) {
    case "delta":
      return { type: "delta", text: String(record.text ?? "") };
    case "usage":
      return { type: "usage", tokens: Number(record.tokens ?? 0) };
    case "done":
      return { type: "done" };
    default:
      return null;
  }
}

/**
 * V2.1.3（需求一）：独立只读面板的流式补写（SSE）。
 *
 * 第一帧是锚步（fromOrdinal）的参考正确内容（确定性、零模型），随后流式
 * 补写到下一关键步之前。内容只进新面板，绝不改动学生已输入的步骤。
 * 帧形状与 step2 相同（delta/usage/done），复用同一解析器。
 */
export async function* streamSolveContinue(
  attemptId: string,
  fromOrdinal: number,
  signal?: AbortSignal,
): AsyncGenerator<SolveExplainEvent> {
  const response = await fetchSseWithRefresh(
    `${BASE_URL}/solve/attempts/${encodeURIComponent(attemptId)}/continue`,
    {
      method: "POST",
      credentials: "include",
      signal,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ from_ordinal: fromOrdinal }),
    },
  );
  if (!response.ok) {
    throw await errorFromResponse(response);
  }
  const contentType = response.headers.get("content-type") || "";
  if (!contentType.includes("text/event-stream")) {
    throw await errorFromResponse(response);
  }
  if (!response.body) {
    throw new ApiError("连接中断，请重试", -1, null, response.status);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index: number;
      while ((index = buffer.indexOf(FRAME_DELIMITER)) !== -1) {
        const frame = buffer.slice(0, index);
        buffer = buffer.slice(index + FRAME_DELIMITER.length);
        const event = parseFrame(frame);
        if (event !== null) yield event;
      }
    }
    buffer += decoder.decode();
    if (buffer.trim().length > 0) {
      const event = parseFrame(buffer);
      if (event !== null) yield event;
    }
  } finally {
    reader.releaseLock();
  }
}

/**
 * 台阶二：错因解释（solve 唯一的 AI 入口，A1 强制 SSE）。
 *
 * 生成器在 done 后自然结束。调用方（store）负责降级文案与重试，
 * 这一层只把一次连接的帧如实吐出来。
 *
 * Args:
 *   itemId: 错题条目 id。
 *   signal: 取消信号（切页/放弃时中止连接）。
 *   level: V2.1.1（契约5）可选解释等级；不传时服务端按历史自动递增（{} 兼容）。
 *
 * Yields:
 *   SolveExplainEvent: delta / usage / done。
 */
export async function* streamSolveExplanation(
  itemId: string,
  signal?: AbortSignal,
  level?: number,
): AsyncGenerator<SolveExplainEvent> {
  const response = await fetchSseWithRefresh(
    `${BASE_URL}/solve/error-items/${encodeURIComponent(itemId)}/step2`,
    {
      method: "POST",
      credentials: "include",
      signal,
      headers: { "Content-Type": "application/json" },
      body: level !== undefined ? JSON.stringify({ level }) : "{}",
    },
  );
  if (!response.ok) {
    throw await errorFromResponse(response);
  }
  const contentType = response.headers.get("content-type") || "";
  if (!contentType.includes("text/event-stream")) {
    throw await errorFromResponse(response);
  }
  if (!response.body) {
    throw new ApiError("连接中断，请重试", -1, null, response.status);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index: number;
      while ((index = buffer.indexOf(FRAME_DELIMITER)) !== -1) {
        const frame = buffer.slice(0, index);
        buffer = buffer.slice(index + FRAME_DELIMITER.length);
        const event = parseFrame(frame);
        if (event !== null) yield event;
      }
    }
    buffer += decoder.decode();
    if (buffer.trim().length > 0) {
      const event = parseFrame(buffer);
      if (event !== null) yield event;
    }
  } finally {
    reader.releaseLock();
  }
}


// ---------------------------------------------------------------------------
// v4.6.0「你写骨架，AI 补间隙」
// ---------------------------------------------------------------------------

/** 一行的判定：ok 绿点、wrong 红点、unsure 黄点（没把握，不算错）、pending 还没批。 */
/** idea：边想边写的打算、提问（v4.8.0），不判对错。 */
export type SkeletonVerdict = "ok" | "wrong" | "unsure" | "idea" | "pending";

export interface SkeletonLine {
  latex: string;
  verdict: SkeletonVerdict;
  /** symbolic 符号确认 / model 模型批 / ai AI 补写 / appeal 申诉改判 / limit 次数用完。 */
  by: string;
  /** 错行的三级提示：位置、错因类型、自己能做的检验。 */
  hints: string[];
  /** 和上一行之间省掉了过程。 */
  skipped: boolean;
  /** 期末阅卷会因为没写这段过程扣分。 */
  exam_required: boolean;
  /** 考场要补写什么（只在 exam_required 时有）。 */
  note: string;
  /** AI 对学生说的一句话：思路行的回应、没看明白时怎么改写（v4.8.0，旧数据没有）。 */
  reply?: string;
  points: number;
  /** AI 补写的行。 */
  ai: boolean;
  /** 这一行错过（之后改对了就是自己改对）。 */
  was_wrong: boolean;
  /** 看过示范。 */
  shown: boolean;
  appealed: boolean;
}

export interface SkeletonState {
  lines: SkeletonLine[];
  checks: number;
  assists: number;
  appeals: number;
  refunded: boolean;
  finished: boolean;
  checks_left: number;
  assists_left: number;
  appeals_left: number;
  /** PUT 时这次重批了哪些行（0 起）。 */
  checked?: number[];
  /** v4.9.0：GET 时带上的完整参考答案（页面底部默认折叠）。 */
  answer?: SkeletonAnswerStep[];
}

export interface SkeletonAnswerStep {
  ordinal: number;
  kind: string;
  step_md: string;
}

export interface SkeletonAssistResult {
  action: "expand" | "fix" | "direction";
  inserted?: number;
  latex?: string;
  why?: string;
  text?: string;
  state: SkeletonState;
}

export interface SkeletonAppealResult {
  overturned: boolean;
  reason: string;
  refunded: number;
  state: SkeletonState;
}

export interface SkeletonFinishSummary {
  own_lines: number;
  ai_lines: number;
  self_fixed: number;
  wrong_left: number;
  exam_notes: { line: number; note: string; points: number }[];
  keys: { ordinal: number; verdict: string; line: number | null }[];
  comment_md: string;
  graded: boolean;
}

export interface SkeletonFinishResult {
  summary: SkeletonFinishSummary;
  complete: SolveCompleteSummary;
}

const skeletonBase = (attemptId: string): string =>
  `/solve/attempts/${encodeURIComponent(attemptId)}/skeleton`;

export function fetchSkeleton(attemptId: string): Promise<SkeletonState> {
  return apiGet<SkeletonState>(skeletonBase(attemptId));
}

/** 交上整份解答（一行一项）；后端只重批变了的行。 */
export function saveSkeleton(attemptId: string, lines: string[]): Promise<SkeletonState> {
  return apiPut<SkeletonState>(skeletonBase(attemptId), { lines }, { timeout: 90_000 });
}

export function skeletonAssist(
  attemptId: string,
  action: "expand" | "fix" | "direction",
  index = 0,
): Promise<SkeletonAssistResult> {
  return apiPost<SkeletonAssistResult>(
    `${skeletonBase(attemptId)}/assist`,
    { action, index },
    { timeout: 60_000 },
  );
}

export function skeletonAppeal(
  attemptId: string,
  index: number,
  reason: string,
): Promise<SkeletonAppealResult> {
  return apiPost<SkeletonAppealResult>(
    `${skeletonBase(attemptId)}/appeal`,
    { index, reason },
    { timeout: 60_000 },
  );
}

export function finishSkeleton(attemptId: string, trace?: StepTrace): Promise<SkeletonFinishResult> {
  return apiPost<SkeletonFinishResult>(
    `${skeletonBase(attemptId)}/finish`,
    trace ? { trace } : {},
    { timeout: 90_000 },
  );
}

// ---------------------------------------------------------------------------
// v4.6.0 计费：每日免费、考试季通行证
// ---------------------------------------------------------------------------

export interface SolvePassStatus {
  expires_at: string;
  daily_cap: number;
  days: number;
  used_today: number;
  left_today: number;
}

export interface SolveBilling {
  trial: boolean;
  daily_free: number;
  free_left: number;
  prices: { practice: number; correction: number; ink: number };
  ink_included: number;
  balance: number;
  pass: SolvePassStatus | null;
  pass_offer: { enabled: boolean; days: number; daily_cap: number; price: number };
}

export function fetchSolveBilling(): Promise<SolveBilling> {
  return apiGet<SolveBilling>("/solve/billing");
}

export function buySolvePass(): Promise<{
  bought: { expires_at: string; days: number; daily_cap: number; credits: number };
  billing: SolveBilling;
}> {
  return apiPost("/solve/pass", {});
}
