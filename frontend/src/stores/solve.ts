/**
 * V2.0.0 大题刷题与改错题状态机（V-A1 / D8）。
 *
 * 独立状态机：不与 ai / quiz / feynman 共享任何状态（D8 三套互不共享，
 * 这里是第四套）。切书、切题、切页都走自己的 reset，不碰别人的 store。
 *
 * 判定纪律（V-D2）
 * --------------
 * `uncertain` 是诚实态不是错误态：不扣分、不进错题队列、渲染成「待确认」，
 * 学生可以申诉（走 step2 解释）。store 里没有任何「把 uncertain 当 incorrect」
 * 的分支 —— 那正是「严禁冤枉」要防的。
 *
 * 防泄露（V-F3）
 * ------------
 * store 只持有后端投影过来的字段：题面、公开参考步骤、学生自己的作答快照。
 * first_error_idx / 标准错因 / 标准答案在类型层就不存在，DOM 自然写不进去。
 */

import { formulaLines } from "@/composables/formulaLines";
import type { StepTrace } from "@/composables/writingTrace";
import { defineStore } from "pinia";
import { computed, ref } from "vue";

import { ErrCode, toApiError } from "@/api/client";
import {
  buySolvePass,
  checkSolveExpressions,
  completeSolveAttempt,
  createSolveAttempt,
  fetchSolveCorrectAssist,
  fetchSolveErrorHint,
  fetchSolveErrorItems,
  fetchSolveHint,
  fetchSolveProblems,
  fetchSolveRecent,
  fetchSolveBilling,
  fetchSolveTrialQuota,
  generateSolveCorrection,
  generateSolveProblem,
  restartSolveAttempt,
  restartSolveErrorItem,
  revealSolveSteps,
  skipSolveStep,
  solveErrorStep1,
  solveErrorStep3,
  streamSolveContinue,
  streamSolveExplanation,
  submitSolveIdea,
  submitSolveStep,
  submitSolvePage,
  type SolvePageResult,
  type SolveBilling,
  type SolveCompleteSummary,
  type SolveErrorItem,
  type SolveErrorStage,
  type SolveFluency,
  type SolveReviewSummary,
  type SolveGenerateOptions,
  type SolveGenerateResult,
  type SolvePractice,
  type SolveProblem,
  type SolveRecentAttempt,
  type SolveRevealedStep,
  type SolveTrialQuota,
  type SolveVerdict,
} from "@/api/solve";

/**
 * V2.2.1（需求④）：参考步是否含难以手输的内容——命中即在关键步卡片弹
 * 气泡，建议学生只写公式名称或思路方向，由 AI 代写本步。
 * 系统性覆盖：极限式（\lim）、半角/倍角公式及其变形、多层嵌套分式。
 * 单层分式（如 \frac{a}{b}）不算复杂——口述转写已能覆盖。
 */
export function isComplexStepMd(md: string): boolean {
  // \lim 后常接 _{…}（下划线是单词字符，\b 会失效）——只挡字母续接。
  if (/\\lim(?![a-zA-Z])/.test(md)) return true;
  if (/半角|倍角/.test(md)) return true;
  // 嵌套分式：\frac 的分子或分母里又出现 \frac（含 \dfrac/\tfrac）。
  if (/\\[dt]?frac\{[^{}]*\\[dt]?frac/.test(md)) return true;
  if (/\\[dt]?frac\{(?:[^{}]|\{[^{}]*\})*\}\{[^{}]*\\[dt]?frac/.test(md)) return true;
  return false;
}

/** 扣费成功后通知顶栏余额徽标即时刷新（30s 轮询之外的同页反馈）。 */
function notifyCreditsChanged(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent("flute:credits-changed"));
  }
}

/** 一步作答的本地记录（ordinal 1-based，与后端契约一致）。 */
export interface SolveStepState {
  ordinal: number;
  latex: string;
  verdict: SolveVerdict | null;
  /** 提交中（防连点）。 */
  busy: boolean;
  /** 后端随判定下发的指出/提示文案（可选；缺省时用 hint 通路兜底）。 */
  feedbackMd: string | null;
  /** 一步写了多个式子时，每个式子自己的结论；内容一改就清掉。 */
  partVerdicts?: SolveVerdict[];
  /** V2.1.1（契约4）：本步文本由最高级提示代写填入（只读展示，不算写对）。 */
  revealed?: boolean;
  /** V2.2.1（需求④）：参考步含难手输内容（极限式/半角倍角变形/嵌套分式），
   *  视图弹气泡建议只写公式名或思路、由 AI 代写。 */
  complex?: boolean;
  /** V2.2.1（需求④）：AI 代写本步进行中（防连点）。 */
  assisting?: boolean;
  /** V3.8.0：还要自己写的常规步，带这一类的进度；学会后清掉。 */
  practice?: SolvePractice;
  /** 判对时说的那句话，一步一份，不随后面的步骤变。 */
  cheer?: string;
  /** v4.5.0：书写过程看出的犹豫（如「动笔前想了 40 秒、擦改了 6 处」）。 */
  traceNote?: string;
  fluency?: SolveFluency | null;
}

/** 某个关键步的多层次提示状态（level 递增到 max_level）。 */
export interface SolveHintState {
  level: number;
  max_level: number;
  hint_md: string;
  busy: boolean;
  error: string | null;
  /** V2.1.1（契约4）：最高级提示即代写，revealed=true 时 steps 已铺进框。 */
  revealed?: boolean;
}

/** V2.1.1（契约2）：某步的思路提交状态（引导气泡，一步一份）。 */
export interface SolveIdeaState {
  /** 学生写下的思路草稿（本地输入）。 */
  text: string;
  /** AI 引导文案（guidance_md）。 */
  guidance_md: string;
  busy: boolean;
  error: string | null;
  /** 思路输入框是否展开（视图控制）。 */
  open: boolean;
}

/** V2.1.3（需求一）：独立只读补写面板（SSE 流式，随输出延伸）。
 *  内容只进面板，绝不改动学生已输入的步骤。 */
export interface SolveContinuePanel {
  /** 锚步 ordinal（学生刚写对/跳过的步骤）。 */
  fromOrdinal: number;
  /** 累积的 Markdown 全文（首段=锚步参考正确内容）。 */
  text: string;
  /** 流式进行中。 */
  streaming: boolean;
  /** 失败的人话原因（null=无错误）。 */
  error: string | null;
}

/** 写对关键步后的随机鼓励语（胶囊文案）。 */
const CHEER_PHRASES = [
  "关键步写对了，漂亮！",
  "这一步抓得很准，继续！",
  "对啦！思路完全正确。",
  "很好，关键变形一次到位！",
  "正确！继续往下写。",
  "稳！这一步等价形式也认。",
  "写对了，离结论又近一步！",
  "漂亮的关键步，保持这个节奏！",
];

/** 改错三台阶的本地进度（stage 以后端为准，本地只记 UI 态）。 */
export interface ErrorItemProgress {
  /** 台阶一学生选中的错步下标（0-based，未选为 null）。 */
  guessIdx: number | null;
  /** 台阶一是否已被服务端接受。 */
  located: boolean;
  /** 台阶二解释文本（SSE 累积）。 */
  explanation: string;
  /** 台阶二进行中。 */
  explaining: boolean;
  /** 台阶三订正输入。 */
  correctedLatex: string;
  /** 台阶三最近一次判定。 */
  correctedVerdict: SolveVerdict | null;
  /** 台阶三提交中。 */
  correcting: boolean;
  /** V2.2.1（需求③）：AI 填写参考式进行中（防连点）。 */
  assisting: boolean;
  /** v4.5.0：订正框里的式子是 AI 填写的（这一轮复习不算数）。 */
  assisted?: boolean;
}

/** 功能未开放（后端 solve_enabled 关闭时端点 404）的降级标记。 */
const DISABLED_MESSAGE = "功能未开放";

export const useSolveStore = defineStore("solve", () => {
  // ---- 书与题目 -----------------------------------------------------------
  const slug = ref<string | null>(null);
  const problems = ref<SolveProblem[]>([]);
  const problemsLoading = ref(false);
  /** 功能未开放 / 加载失败的人话原因。 */
  const problemsError = ref<string | null>(null);
  const featureDisabled = ref(false);

  // ---- 当前作答 -----------------------------------------------------------
  const currentProblemId = ref<string | null>(null);
  const attemptId = ref<string | null>(null);
  const steps = ref<SolveStepState[]>([]);
  const starting = ref(false);
  const completing = ref(false);
  const summary = ref<SolveCompleteSummary | null>(null);
  const attemptError = ref<string | null>(null);

  // ---- 改错 ---------------------------------------------------------------
  const errorItems = ref<SolveErrorItem[]>([]);
  const errorLoading = ref(false);
  const errorListError = ref<string | null>(null);
  const currentItemId = ref<string | null>(null);
  const progress = ref<Record<string, ErrorItemProgress>>({});
  /** 台阶一最近一次反馈（accepted=false 时提示再试，不扣分）。 */
  const step1Feedback = ref<string | null>(null);
  /** V2.0.6 各错题条目的分级 AI 提示状态（key=itemId，形状与陪写 hints 一致）。 */
  const errorHints = ref<Record<string, SolveHintState>>({});

  // ---- 试用额度与购买弹窗（V2.0.0 补充需求） -------------------------------
  /** 额度视图：非试用态 trial=false，视图不展示额度条。 */
  const quota = ref<SolveTrialQuota | null>(null);
  /** 额度用完（40313）时置真：视图据此打开与自建库一致的购买弹窗。 */
  const quotaBlocked = ref(false);
  /** 自动命制改错题进行中（防连点）。 */
  const generating = ref(false);
  /** 自动命制失败的人话原因（无题可命/网络等），与额度弹窗互斥展示。 */
  const generateError = ref<string | null>(null);

  // ---- V2.0.1 大题陪写：AI 生成 + 只写关键步 + 提示 + AI 补写 ---------------
  /** generate(mode=solve) 进行中（按钮 loading 态）。 */
  const solvingGenerating = ref(false);
  /** 生成失败的人话原因（与额度弹窗互斥展示）。 */
  const solvingGenerateError = ref<string | null>(null);
  /** 当前陪写题（generate 响应投影；与列表题分开持有）。 */
  const solvingProblem = ref<SolveGenerateResult | null>(null);
  /**
   * V2.2.1（需求⑤）：开头引导独立持有——generate 与列表题开答（含重进/
   * 最近续答/深链）都写它，resetSolving 不再把它清丢；视图两模式共用。
   */
  const openingMd = ref<string | null>(null);
  /** 陪写模式的关键步槽位（只铺 key 步；ordinal 与后端步骤序一致）。 */
  const solvingSteps = ref<SolveStepState[]>([]);
  /** 已揭晓的 routine 步（reveal 返回，只读渲染）。 */
  const revealedSteps = ref<SolveRevealedStep[]>([]);
  /** 各关键步的提示状态（key=ordinal）。 */
  const hints = ref<Record<number, SolveHintState>>({});
  /** V2.1.1（契约2）：各步的思路提交状态（key=ordinal）。 */
  const ideas = ref<Record<number, SolveIdeaState>>({});
  /** 最近一次鼓励文案与流水号（同文案连发也能重新触发胶囊）。 */
  const cheerText = ref("");
  const cheerSeq = ref(0);
  /** V2.1.3（需求一）：独立只读补写面板（一次一个，重开即中止旧流）。 */
  const continuePanel = ref<SolveContinuePanel | null>(null);
  /** v4.9.0：每次「从头重做」成功 +1；骨架作答面板以它为 key 整个重建，本地的提示、示范、草稿一起清掉。 */
  const restartSeq = ref(0);
  let continueAbort: AbortController | null = null;

  // ---- V2.1.1（契约1）：未选书时的最近聚合 -------------------------------
  const recentProblems = ref<SolveProblem[]>([]);
  const recentAttempts = ref<SolveRecentAttempt[]>([]);
  const recentErrorItems = ref<SolveErrorItem[]>([]);
  const recentLoading = ref(false);
  const recentError = ref<string | null>(null);

  /** V2.1.1（契约14）：超时自愈的米色纸面 toast（顶滑入 ~2s 自动消）。 */
  const paperToast = ref("");
  const paperToastSeq = ref(0);

  /** 当前题目对象（列表里找，找不到为 null）。 */
  const currentProblem = computed(
    () => problems.value.find((p) => p.id === currentProblemId.value) ?? null,
  );

  /** 关键步 ordinal 升序清单。 */
  const keyOrdinals = computed(() =>
    (solvingProblem.value?.steps ?? [])
      .filter((s) => s.kind === "key")
      .map((s) => s.ordinal)
      .sort((a, b) => a - b),
  );

  /** 当前待写关键步槽位：第一个未判 correct/uncertain/skipped 的 key 槽；全过为 null。 */
  const activeKeyStep = computed(() => {
    for (const step of solvingSteps.value) {
      if (step.verdict !== "correct" && step.verdict !== "uncertain" && step.verdict !== "skipped") {
        return step;
      }
    }
    return null;
  });

  /** 当前改错条目。 */
  const currentItem = computed(
    () => errorItems.value.find((i) => i.id === currentItemId.value) ?? null,
  );

  /**  steps 里已判定的统计（uncertain 单列，绝不并入 incorrect）。 */
  const stepCounts = computed(() => {
    let correct = 0;
    let incorrect = 0;
    let uncertain = 0;
    for (const step of steps.value) {
      if (step.verdict === "correct") correct += 1;
      else if (step.verdict === "incorrect") incorrect += 1;
      else if (step.verdict === "uncertain") uncertain += 1;
    }
    return { correct, incorrect, uncertain };
  });

  function emptyProgress(): ErrorItemProgress {
    return {
      guessIdx: null,
      located: false,
      explanation: "",
      explaining: false,
      correctedLatex: "",
      correctedVerdict: null,
      correcting: false,
      assisting: false,
    };
  }

  function progressFor(itemId: string): ErrorItemProgress {
    let entry = progress.value[itemId];
    if (!entry) {
      entry = emptyProgress();
      progress.value[itemId] = entry;
    }
    return entry;
  }

  /** 找对错行后：记住是哪一行，并以错误原式为起点开始修改。 */
  function openLine(item: SolveErrorItem, idx: number): void {
    const entry = progressFor(item.id);
    entry.guessIdx = idx;
    if (!entry.correctedLatex) entry.correctedLatex = item.steps[idx]?.latex ?? "";
  }

  /** 把后端 stage 同步进本地进度（located/explained/corrected 的既成事实）。 */
  function syncStage(item: SolveErrorItem): void {
    const entry = progressFor(item.id);
    const stage: SolveErrorStage = item.stage;
    if (stage === "located" || stage === "explained" || stage === "corrected") {
      entry.located = true;
      if (item.located_idx !== undefined) openLine(item, item.located_idx);
    }
    if (stage === "corrected") {
      entry.correctedVerdict = "correct";
    }
  }

  // ---- 题目列表 -----------------------------------------------------------

  /** 拉本书题目；404/403 视为功能未开放或无权限，降级不白屏。 */
  async function loadProblems(nextSlug: string): Promise<void> {
    slug.value = nextSlug;
    problemsLoading.value = true;
    problemsError.value = null;
    featureDisabled.value = false;
    // 切书即清作答态：另一本书的 attempt 不该跟过来。
    resetAttempt();
    try {
      const out = await fetchSolveProblems(nextSlug);
      problems.value = Array.isArray(out.problems) ? out.problems : [];
    } catch (err) {
      const api = toApiError(err);
      problems.value = [];
      if (api.httpStatus === 404 || api.httpStatus === 403) {
        featureDisabled.value = true;
        problemsError.value = DISABLED_MESSAGE;
      } else {
        problemsError.value = api.message;
      }
    } finally {
      problemsLoading.value = false;
    }
  }

  /**
   * V2.1.1（契约1）：拉未选书时的最近聚合。失败静默降级为空态提示，
   * 不影响「选书后看该书题目列表」的原通路（loadProblems 才是那条路）。
   * 「最近新出」的 48 小时窗口由后端权威过滤，这里按返回顺序照单渲染。
   */
  async function loadRecent(): Promise<void> {
    recentLoading.value = true;
    recentError.value = null;
    try {
      const out = await fetchSolveRecent();
      // 新题置顶由后端排序保证：前端按返回顺序渲染，不再二次排序。
      recentProblems.value = Array.isArray(out?.problems) ? out.problems : [];
      recentAttempts.value = Array.isArray(out?.attempts) ? out.attempts : [];
      recentErrorItems.value = Array.isArray(out?.error_items) ? out.error_items : [];
    } catch (err) {
      const api = toApiError(err);
      recentProblems.value = [];
      recentAttempts.value = [];
      recentErrorItems.value = [];
      recentError.value =
        api.httpStatus === 404 || api.httpStatus === 403 ? DISABLED_MESSAGE : api.message;
    } finally {
      recentLoading.value = false;
    }
  }

  /** V2.1.1（契约14）：弹一条米色纸面 toast（自愈提示，不用红错误条）。 */
  function notifyPaperToast(text: string): void {
    paperToast.value = text;
    paperToastSeq.value += 1;
  }

  // ---- 作答 ---------------------------------------------------------------

  function resetAttempt(): void {
    currentProblemId.value = null;
    attemptId.value = null;
    steps.value = [];
    summary.value = null;
    attemptError.value = null;
    resetSolving();
  }

  /** 陪写态清空（切书/离开/登出共用）。 */
  function resetSolving(): void {
    solvingProblem.value = null;
    openingMd.value = null;
    solvingSteps.value = [];
    revealedSteps.value = [];
    hints.value = {};
    ideas.value = {};
    solvingGenerateError.value = null;
    dismissContinue();
  }

  /** 选题开答：创建/续用 attempt，并按参考步骤数铺好输入行。 */
  async function startProblem(problemId: string): Promise<void> {
    if (!slug.value || starting.value) return;
    const problem = problems.value.find((p) => p.id === problemId);
    if (!problem) return;
    starting.value = true;
    attemptError.value = null;
    try {
      const out = await createSolveAttempt(slug.value, problemId);
      currentProblemId.value = problemId;
      attemptId.value = out.attempt_id;
      summary.value = null;
      resetSolving();
      // V2.2.1（需求⑤）：重进恢复——投影带 opening_md 就重建开头引导，
      // 不再随 resetSolving 丢失（缺陷⑤「再进去就没了」的根因）。
      openingMd.value = problem.opening_md ?? null;
      // 参考步骤数是公开的步数骨架；每一步的内容仍由学生自己写。
      const count = Math.max(problem.ref_steps.length, 1);
      steps.value = Array.from({ length: count }, (_, i) => ({
        ordinal: i + 1,
        latex: "",
        verdict: null,
        busy: false,
        feedbackMd: null,
        complex: isComplexStepMd(problem.ref_steps[i]?.step_md ?? ""),
        practice: problem.ref_steps[i]?.practice,
      }));
    } catch (err) {
      const api = toApiError(err);
      attemptError.value = api.message;
      // 试用额度用完：弹与自建库一致的购买激活码弹窗（后端是唯一的锁）。
      if (api.code === ErrCode.SOLVE_TRIAL_LIMIT) {
        quotaBlocked.value = true;
        void loadQuota();
      }
    } finally {
      starting.value = false;
    }
  }

  // ---- V2.0.1 陪写：生成 → 只写关键步 → AI 补常规 ---------------------------

  /** 40313 统一闸口：置 quotaBlocked 并刷新额度（后端是唯一的锁）。 */
  function handleQuotaBlock(api: ReturnType<typeof toApiError>): boolean {
    if (api.code !== ErrCode.SOLVE_TRIAL_LIMIT) return false;
    quotaBlocked.value = true;
    void loadQuota();
    return true;
  }

  /**
   * V2.0.6 生成类失败是否属于「慢而非坏」：客户端超时（ECONNABORTED 归一化
   * 后 httpStatus=null、文案含超时）、网关 504、后端 50300 生成超时。
   * 这类失败后台往往仍会落库——调用方应刷新列表把成品捞回来，而不是
   * 只甩一句「请求超时」（学生刷新后才看到题的根因）。
   */
  function isGenerateTimeout(api: ReturnType<typeof toApiError>): boolean {
    if (api.httpStatus === 504 || api.code === 50300) return true;
    return api.httpStatus === null && api.message.includes("超时");
  }

  /**
   * AI 生成一道大题并直接开答（V2.0.1 新语义）。
   *
   * 只铺 key 步输入槽；routine 步等学生写对关键步后由 reveal 补写。
   * 40313 走既有购买弹窗；其余失败给人话降级，不白屏。
   */
  async function generateSolving(
    targetSlug?: string,
    options?: SolveGenerateOptions,
  ): Promise<void> {
    // V2.0.4：出题选书弹窗传入目标书籍；未传时沿用当前已选书。
    if (targetSlug) slug.value = targetSlug;
    if (!slug.value || solvingGenerating.value) return;
    solvingGenerating.value = true;
    solvingGenerateError.value = null;
    attemptError.value = null;
    try {
      // 不带选项时保持旧调用形状。
      const out = options
        ? await generateSolveProblem(slug.value, "solve", options)
        : await generateSolveProblem(slug.value, "solve");
      const attempt = await createSolveAttempt(slug.value, out.problem_id);
      currentProblemId.value = out.problem_id;
      attemptId.value = attempt.attempt_id;
      summary.value = null;
      steps.value = [];
      solvingProblem.value = out;
      openingMd.value = out.opening_md ?? null;
      revealedSteps.value = [];
      hints.value = {};
      // V3.8.0：除了关键步，还没学会的常规步也由学生写。
      const keySteps = (Array.isArray(out.steps) ? out.steps : [])
        .filter((s) => s.kind === "key" || s.practice)
        .sort((a, b) => a.ordinal - b.ordinal);
      solvingSteps.value = keySteps.map((s) => ({
        ordinal: s.ordinal,
        latex: "",
        verdict: null,
        busy: false,
        feedbackMd: null,
        complex: isComplexStepMd(s.step_md),
        practice: s.practice,
      }));
      // generate 直接带回最新额度；失败静默兜底。
      if (out.quota) quota.value = out.quota;
      else void loadQuota();
      void loadBilling();
      if ((out.credits_charged ?? 0) > 0) notifyCreditsChanged();
    } catch (err) {
      const api = toApiError(err);
      if (!handleQuotaBlock(api)) {
        if (api.httpStatus === 404) {
          solvingGenerateError.value = "本书暂时生成不了大题，稍后再试或先去题列表练几道。";
        } else if (isGenerateTimeout(api)) {
          // 慢而非坏：后台可能仍在命制，刷新列表把成品捞回来。
          // 不走 loadProblems（它会清空当前作答态），只换列表数据。
          const target = slug.value;
          if (target) {
            try {
              const out = await fetchSolveProblems(target);
              problems.value = Array.isArray(out.problems) ? out.problems : [];
            } catch {
              // 刷新失败静默：保留原列表与原错误提示路径。
            }
          }
          solvingGenerateError.value = "生成用时较长，已为你刷新题目列表；若新题已出现可直接开练。";
          // V2.1.1（契约14）：自愈提示用米色纸面 toast，不用红错误条。
          notifyPaperToast(solvingGenerateError.value);
        } else {
          solvingGenerateError.value = api.message;
        }
      }
    } finally {
      solvingGenerating.value = false;
    }
  }

  /** 编辑关键步输入（陪写与列表题共用入口）。 */
  function setStepLatex(ordinal: number, latex: string): void {
    const step =
      solvingSteps.value.find((s) => s.ordinal === ordinal) ??
      steps.value.find((s) => s.ordinal === ordinal);
    if (!step) return;
    step.latex = latex;
    step.partVerdicts = [];
  }

  /** 追加一行（学生想多写几步时；仅列表题模式）。 */
  function addStep(): void {
    const next = steps.value.length + 1;
    steps.value.push({ ordinal: next, latex: "", verdict: null, busy: false, feedbackMd: null });
  }

  /** 随机鼓励胶囊：写对关键步时触发（流水号保证重复文案也能重新弹出）。 */
  function cheer(): void {
    cheerText.value = CHEER_PHRASES[Math.floor(Math.random() * CHEER_PHRASES.length)] ?? "写对了！";
    cheerSeq.value += 1;
  }

  /**
   * 提交一步：确定性判定，uncertain 原样保留不扣分。
   *
   * 陪写模式下写对 key 步：弹鼓励胶囊 → reveal 补 routine → 推进下一 key 槽；
   * 写错：展示后端指出/提示文案（缺省时自动取第一层 hint），停留本槽直到写对。
   */
  async function submitStep(ordinal: number, trace?: StepTrace): Promise<void> {
    if (!attemptId.value) return;
    const solving = solvingProblem.value !== null;
    const step = (solving ? solvingSteps.value : steps.value).find(
      (s) => s.ordinal === ordinal,
    );
    if (!step || step.busy || !step.latex.trim()) return;
    step.busy = true;
    attemptError.value = null;
    try {
      const lines = formulaLines(step.latex);
      const latex = step.latex.trim();
      // 没有书写过程时保持旧调用形状。
      const raw = await (trace
        ? submitSolveStep(attemptId.value, ordinal, latex, lines.length > 1 ? lines : [], trace)
        : lines.length > 1
          ? submitSolveStep(attemptId.value, ordinal, latex, lines)
          : submitSolveStep(attemptId.value, ordinal, latex));
      step.verdict = raw.verdict;
      step.fluency = raw.fluency ?? null;
      step.traceNote = raw.trace_note || undefined;
      step.partVerdicts = raw.part_verdicts ?? [];
      // 契约主体只有 verdict/reason；后端增强后可能带指出文案，防御性读取。
      const feedback = (raw as { feedback_md?: unknown }).feedback_md;
      step.feedbackMd = typeof feedback === "string" && feedback.trim() ? feedback : null;
      if (raw.verdict === "correct") {
        // V2.1.3（需求一）：写对后开独立只读面板——先填锚步参考正确内容，
        // 再流式补写到下一关键步前；绝不改动学生已输入的步骤。
        // 陪写与列表题两种模式都走独立面板（列表题不再覆盖式填框）。
        if (raw.step_md) showReference(ordinal, raw.step_md);
        if (raw.practice) settlePractice(ordinal, raw.practice);
        else if (solving) cheer();
        step.cheer = raw.practice || solving ? cheerText.value : "写对了，漂亮！继续保持这个节奏。";
        void startContinue(ordinal);
      } else if (solving && raw.verdict === "incorrect" && !step.feedbackMd) {
        // 后端没给指出文案时，取第一层提示兜底（不阻塞提交流程；仅陪写）。
        void requestHint(ordinal);
      }
    } catch (err) {
      attemptError.value = toApiError(err).message;
    } finally {
      step.busy = false;
    }
  }

  /** 练习步写完或跳过：参考栏补上它的写法，不再标「自己写」。 */
  function showReference(ordinal: number, stepMd: string): void {
    for (const ref of [...(solvingProblem.value?.steps ?? []), ...(currentProblem.value?.ref_steps ?? [])]) {
      if (ref.ordinal === ordinal) Object.assign(ref, { step_md: stepMd, practice: undefined });
    }
    for (const row of [...solvingSteps.value, ...steps.value]) {
      if (row.ordinal === ordinal) row.practice = undefined;
    }
  }

  /**
   * V3.8.0 会了才省：一个练习步写对之后，更新同类步骤的进度。
   * 学会了就把后面同类、还没动笔的槽位撤掉，改由 AI 补写。
   */
  function settlePractice(
    ordinal: number,
    result: SolvePractice & { counted: boolean },
  ): void {
    const { counted, ...now } = result;
    const learned = now.done >= now.need;
    for (const ref of [...(solvingProblem.value?.steps ?? []), ...(currentProblem.value?.ref_steps ?? [])]) {
      if (ref.practice?.skill === now.skill) ref.practice = learned ? undefined : now;
    }
    for (const row of [...solvingSteps.value, ...steps.value]) {
      if (row.practice?.skill === now.skill && !learned) row.practice = now;
    }
    if (learned) {
      const waiting = (s: SolveStepState): boolean =>
        s.practice?.skill === now.skill && s.verdict === null && !s.latex.trim();
      solvingSteps.value = solvingSteps.value.filter((s) => s.ordinal === ordinal || !waiting(s));
      for (const row of [...solvingSteps.value, ...steps.value]) {
        if (row.practice?.skill === now.skill) row.practice = undefined;
      }
    }
    cheerText.value = learned && counted
      ? `「${now.label}」学会了，以后 AI 替你写`
      : counted
        ? `独立做对 ${now.done}/${now.need}，再对 ${now.need - now.done} 次，「${now.label}」就交给 AI`
        : `写对了。看过提示，这次不计入「${now.label}」`;
    cheerSeq.value += 1;
  }

  /**
   * V2.1.1：把 reveal/hint 下发的 routine 步落到界面。
   * 陪写模式 → 只读 routine 块（原逻辑）；列表题模式 → 填入对应步骤框
   * 并标记已揭示（revealed），学生不必再手写这些中间步。
   * V2.1.2：kind="key" 的锚步完整解答不填学生框，两模式都进 revealedSteps
   * 由视图渲染「AI 完整解答」只读面板。
   */
  function applyRevealedSteps(
    fresh: { ordinal: number; kind: string; step_md: string }[],
  ): void {
    if (solvingProblem.value) {
      const seen = new Set(revealedSteps.value.map((s) => s.ordinal));
      for (const s of fresh) {
        if (!seen.has(s.ordinal)) {
          revealedSteps.value.push({
            ordinal: s.ordinal,
            kind: s.kind === "key" ? "key" : "routine",
            step_md: s.step_md,
          });
        }
      }
      revealedSteps.value.sort((a, b) => a.ordinal - b.ordinal);
      return;
    }
    for (const s of fresh) {
      if (s.kind === "key") {
        // 锚步完整解答：只读面板，不覆盖学生输入。
        if (!revealedSteps.value.some((r) => r.ordinal === s.ordinal && r.kind === "key")) {
          revealedSteps.value.push({ ordinal: s.ordinal, kind: "key", step_md: s.step_md });
          revealedSteps.value.sort((a, b) => a.ordinal - b.ordinal);
        }
        continue;
      }
      const box = steps.value.find((b) => b.ordinal === s.ordinal);
      if (box && box.verdict !== "correct") {
        box.latex = s.step_md;
        box.revealed = true;
      } else if (!box) {
        // 学生还没追加到这一步：补一行已揭示框。
        while (steps.value.length < s.ordinal) {
          const next = steps.value.length + 1;
          steps.value.push({ ordinal: next, latex: "", verdict: null, busy: false, feedbackMd: null });
        }
        const added = steps.value.find((b) => b.ordinal === s.ordinal);
        if (added) {
          added.latex = s.step_md;
          added.revealed = true;
        }
      }
    }
  }

  /**
   * V2.1.3（需求一）：开独立只读补写面板（SSE 流式）。
   *
   * 第一帧是锚步参考正确内容（服务端确定性给出），随后流式补写到下一关键步
   * 之前；面板随输出延伸。重开同一/新窗口先中止旧流。失败不挡作答：面板内
   * 显示人话原因，学生可关闭或重试。
   */
  async function startContinue(fromOrdinal: number): Promise<void> {
    if (!attemptId.value) return;
    continueAbort?.abort();
    const controller = new AbortController();
    continueAbort = controller;
    continuePanel.value = { fromOrdinal, text: "", streaming: true, error: null };
    const attempt = attemptId.value;
    try {
      for await (const event of streamSolveContinue(attempt, fromOrdinal, controller.signal)) {
        if (controller.signal.aborted) return;
        const panel = continuePanel.value;
        if (!panel || panel.fromOrdinal !== fromOrdinal) return;
        if (event.type === "delta") panel.text += event.text;
        else if (event.type === "done") {
          // V2.2.0（需求⑦）：done 帧即补写完成——立刻停光标，
          // 不再等服务端落库后的连接关闭（落库慢时学生看到光标一直闪）。
          panel.streaming = false;
          break;
        }
      }
      const panel = continuePanel.value;
      if (panel && panel.fromOrdinal === fromOrdinal) panel.streaming = false;
    } catch (err) {
      if (controller.signal.aborted) return;
      const panel = continuePanel.value;
      if (panel && panel.fromOrdinal === fromOrdinal) {
        panel.streaming = false;
        panel.error = `补写中断：${toApiError(err).message}（不影响继续作答，可重试）`;
      }
    }
  }

  /** 关闭补写面板（中止进行中的流）。 */
  function dismissContinue(): void {
    continueAbort?.abort();
    continueAbort = null;
    continuePanel.value = null;
  }

  /** 写对 key 步后请 AI 补写 routine；失败不挡推进，人话提示可重试。
   *  V2.1.1（契约3）：anchor 放宽为任意 ordinal，列表题也可「AI写到下一关键步前」。
   *  V2.1.2：includeAnchor=true 时含锚步完整解答（kind="key" 只读面板）。
   *  V2.1.3：主通路改走 startContinue 独立流式面板；本函数保留给旧调用方。 */
  async function revealAfter(ordinal: number, includeAnchor = false): Promise<void> {
    if (!attemptId.value) return;
    try {
      const out = await revealSolveSteps(attemptId.value, ordinal, includeAnchor);
      applyRevealedSteps(Array.isArray(out.steps) ? out.steps : []);
    } catch (err) {
      attemptError.value = `常规过程补写失败：${toApiError(err).message}（不影响继续作答）`;
    }
  }

  /**
   * V2.0.5 跳过本步（视图层二次确认后调用）：落 verdict=skipped，
   * 不扣分、不产错题；与写对同口径补写 routine 中间步，推进下一 key 槽。
   */
  async function skipStep(ordinal: number): Promise<void> {
    if (!attemptId.value) return;
    const step = solvingSteps.value.find((s) => s.ordinal === ordinal);
    if (!step || step.busy || step.verdict === "correct" || step.verdict === "skipped") return;
    step.busy = true;
    attemptError.value = null;
    try {
      const out = await skipSolveStep(attemptId.value, ordinal);
      if (out?.step_md) showReference(ordinal, out.step_md);
      step.verdict = "skipped";
      step.feedbackMd = null;
      // V2.1.3（需求一）：跳过后的中间演算同样进独立只读面板。
      void startContinue(ordinal);
    } catch (err) {
      attemptError.value = toApiError(err).message;
    } finally {
      step.busy = false;
    }
  }

  /**
   * V2.2.1（需求④）：复杂关键步「AI 帮我写」——reveal 带 include_anchor=true，
   * AI 先写本步完整正确解答（只读面板），再补写到下一关键步前。
   * 不覆盖学生输入框、不自动判对：学生仍可自己写公式名/思路提交判定。
   */
  async function assistKeyStep(ordinal: number): Promise<void> {
    if (!attemptId.value) return;
    const step =
      solvingSteps.value.find((s) => s.ordinal === ordinal) ??
      steps.value.find((s) => s.ordinal === ordinal);
    if (!step || step.assisting) return;
    step.assisting = true;
    attemptError.value = null;
    try {
      const out = await revealSolveSteps(attemptId.value, ordinal, true);
      // V4.3.0：点哪一步的「AI 帮我写」就填哪一步的框。之前锚步解答进了只读面板，
      // 后面的常规步却覆盖了下一格（点第 1 步，填进了第 2 步）。
      const fresh = Array.isArray(out.steps) ? out.steps : [];
      const own = fresh.find((s) => s.ordinal === ordinal);
      // 大题陪写里常规步本来就没有框，照旧作为只读行插在两关键步之间；列表题的后面几格留给学生。
      if (solvingProblem.value) applyRevealedSteps(fresh.filter((s) => s.ordinal !== ordinal));
      if (own && step.verdict !== "correct") {
        step.latex = own.step_md;
        step.partVerdicts = [];
      }
    } catch (err) {
      attemptError.value = `AI 代写失败：${toApiError(err).message}（不影响继续作答，可重试）`;
    } finally {
      step.assisting = false;
    }
  }

  /** 某关键步的提示状态（不存在时给空态）。
   *  必须返回 reactive 代理（重读一次），否则对原始对象的后续赋值
   *  不触发视图更新 —— 提示文案会停在「生成中」。 */
  function hintFor(ordinal: number): SolveHintState {
    if (!hints.value[ordinal]) {
      hints.value[ordinal] = { level: 0, max_level: 0, hint_md: "", busy: false, error: null };
    }
    return hints.value[ordinal]!;
  }

  /** 点「提示」：level 递增到 max_level；到顶后视图禁用按钮。
   *  V2.1.1（契约4）：最高级提示即代写——revealed=true 时把 steps 铺进
   *  对应框并标记已揭示；ref 放宽为任意 kind（列表题每步都可点）。 */
  async function requestHint(ordinal: number): Promise<void> {
    if (!attemptId.value) return;
    const entry = hintFor(ordinal);
    if (entry.busy) return;
    if (entry.max_level > 0 && entry.level >= entry.max_level) return;
    entry.busy = true;
    entry.error = null;
    try {
      const out = await fetchSolveHint(attemptId.value, ordinal);
      entry.level = out.level;
      entry.max_level = out.max_level;
      entry.hint_md = out.hint_md;
      if (out.revealed === true) {
        entry.revealed = true;
        const drill = [...solvingSteps.value, ...steps.value].some((s) => s.ordinal === ordinal && s.practice);
        // V3.8.0：练习步的示范放进只读面板，不填学生的框——看懂后还要自己写。
        applyRevealedSteps(
          (Array.isArray(out.steps) ? out.steps : []).map((s) =>
            drill && s.ordinal === ordinal ? { ...s, kind: "key" } : s,
          ),
        );
        // v4.5.1：大题陪写里最高级提示只补写本步之后的常规步，本步自己没写出来，
        // 两关键步之间没有常规步时界面上什么都看不到。本步还没写对/跳过时，
        // 走「AI 帮我写」同一通路把本步解答填进本步的框。
        const own = solvingSteps.value.find((s) => s.ordinal === ordinal);
        if (
          solvingProblem.value &&
          !drill &&
          own &&
          own.verdict !== "correct" &&
          own.verdict !== "skipped"
        ) {
          await assistKeyStep(ordinal);
        }
      }
    } catch (err) {
      entry.error = toApiError(err).message;
    } finally {
      entry.busy = false;
    }
  }

  /** V2.1.1（契约2）：某步的思路提交状态（不存在时给空态，返回 reactive 代理）。 */
  function ideaFor(ordinal: number): SolveIdeaState {
    if (!ideas.value[ordinal]) {
      ideas.value[ordinal] = { text: "", guidance_md: "", busy: false, error: null, open: false };
    }
    return ideas.value[ordinal]!;
  }

  /** 提交思路：POST idea，guidance_md 展示为引导气泡；同 step 幂等回放。 */
  async function submitIdea(ordinal: number): Promise<void> {
    if (!attemptId.value) return;
    const entry = ideaFor(ordinal);
    const text = entry.text.trim();
    if (entry.busy || !text || text.length > 2000) return;
    entry.busy = true;
    entry.error = null;
    try {
      const out = await submitSolveIdea(attemptId.value, ordinal, text);
      entry.guidance_md = typeof out.guidance_md === "string" ? out.guidance_md : "";
    } catch (err) {
      entry.error = toApiError(err).message;
    } finally {
      entry.busy = false;
    }
  }

  /**
   * V2.0.6 某错题条目的分级提示状态（不存在时给空态）。
   * 与 hintFor 同理：必须返回 reactive 代理，否则「生成中」不会更新。
   */
  function errorHintFor(itemId: string): SolveHintState {
    if (!errorHints.value[itemId]) {
      errorHints.value[itemId] = { level: 0, max_level: 0, hint_md: "", busy: false, error: null };
    }
    return errorHints.value[itemId]!;
  }

  /** 点改错面板「提示」球：level 递增到 max_level；到顶后视图禁用。 */
  async function requestErrorHint(itemId: string): Promise<void> {
    const entry = errorHintFor(itemId);
    if (entry.busy) return;
    if (entry.max_level > 0 && entry.level >= entry.max_level) return;
    entry.busy = true;
    entry.error = null;
    try {
      const out = await fetchSolveErrorHint(itemId);
      entry.level = out.level;
      entry.max_level = out.max_level;
      entry.hint_md = out.hint_md;
    } catch (err) {
      entry.error = toApiError(err).message;
    } finally {
      entry.busy = false;
    }
  }

  /** 收尾：一条学习汇总；错题由后端入队，前端随后刷新队列。 */
  // ---- v4.5.0 整页手写批改 ---------------------------------------------------
  const pageBusy = ref(false);
  const pageResult = ref<SolvePageResult | null>(null);
  const pageError = ref<string | null>(null);

  /** 整页交上去批改；批出来的关键步结论写回各步（写对过的不改）。 */
  async function submitPage(lines: string[], trace?: StepTrace): Promise<void> {
    if (!attemptId.value || pageBusy.value || !lines.length) return;
    pageBusy.value = true;
    pageError.value = null;
    try {
      const out = await submitSolvePage(attemptId.value, lines, trace);
      pageResult.value = out;
      const list = solvingProblem.value ? solvingSteps.value : steps.value;
      for (const key of out.keys) {
        if (key.verdict === "missing" || key.line === null) continue;
        const step = list.find((s) => s.ordinal === key.ordinal);
        if (!step || step.verdict === "correct") continue;
        step.latex = out.lines[key.line - 1]?.latex ?? step.latex;
        step.verdict = key.verdict;
        step.partVerdicts = [];
        step.feedbackMd = key.verdict === "incorrect" ? out.comment_md || null : null;
        if (key.verdict === "correct") step.cheer = "整页批改：这一步写对了。";
      }
    } catch (err) {
      pageError.value = toApiError(err).message;
    } finally {
      pageBusy.value = false;
    }
  }

  function clearPageResult(): void {
    pageResult.value = null;
    pageError.value = null;
  }

  async function completeAttempt(): Promise<void> {
    if (!attemptId.value || completing.value) return;
    completing.value = true;
    attemptError.value = null;
    try {
      summary.value = await completeSolveAttempt(attemptId.value);
      if (slug.value) await loadErrorItems(slug.value);
    } catch (err) {
      attemptError.value = toApiError(err).message;
    } finally {
      completing.value = false;
    }
  }

  /** 放弃当前作答，回到题列表（不删后端数据）。 */
  function leaveProblem(): void {
    resetAttempt();
  }

  /**
   * V2.2.0（需求④）「从头重做」：后端清空步骤与过程事件后，本地同步归零。
   * 题目对象（含 opening_md 开头引导）与 attemptId 保留——重做的是同一道题；
   * 输入/判定/补写/提示/思路/收尾汇总全部清空，补写流中止。失败给人话。
   */
  async function restartAttempt(): Promise<void> {
    if (!attemptId.value || completing.value) return;
    attemptError.value = null;
    try {
      await restartSolveAttempt(attemptId.value);
      for (const step of solvingSteps.value) {
        step.latex = "";
        step.verdict = null;
        step.busy = false;
        step.feedbackMd = null;
        step.revealed = false;
      }
      for (const step of steps.value) {
        step.latex = "";
        step.verdict = null;
        step.busy = false;
        step.feedbackMd = null;
        step.revealed = false;
      }
      revealedSteps.value = [];
      hints.value = {};
      ideas.value = {};
      summary.value = null;
      pageResult.value = null;
      pageError.value = null;
      cheerText.value = "";
      dismissContinue();
      restartSeq.value += 1;
    } catch (err) {
      attemptError.value = toApiError(err).message;
    }
  }

  // ---- 改错三台阶 ---------------------------------------------------------

  /** v4.5.0 错题本：今天该重做几道、已掌握几道、常犯的错。 */
  const reviewSummary = ref<SolveReviewSummary | null>(null);

  /** 只刷新复习信息（订正之后），不打乱当前列表和进度。 */
  async function refreshReview(): Promise<void> {
    if (!slug.value) return;
    try {
      const out = await fetchSolveErrorItems(slug.value);
      reviewSummary.value = out.review ?? null;
      const fresh = new Map((out.items ?? []).map((i) => [i.id, i]));
      for (const item of errorItems.value) {
        const next = fresh.get(item.id);
        if (!next) continue;
        item.review_due_at = next.review_due_at;
        item.review_due = next.review_due;
        item.review_round = next.review_round;
        item.mastered = next.mastered;
      }
    } catch {
      // 复习信息只是提醒，拿不到不影响订正。
    }
  }

  async function loadErrorItems(targetSlug: string): Promise<void> {
    // 改错页切书也同步 slug：自动命制按钮据此知道给哪本书出题。
    slug.value = targetSlug;
    errorLoading.value = true;
    errorListError.value = null;
    try {
      const out = await fetchSolveErrorItems(targetSlug);
      errorItems.value = Array.isArray(out.items) ? out.items : [];
      reviewSummary.value = out.review ?? null;
      for (const item of errorItems.value) syncStage(item);
    } catch (err) {
      const api = toApiError(err);
      errorItems.value = [];
      errorListError.value =
        api.httpStatus === 404 || api.httpStatus === 403 ? DISABLED_MESSAGE : api.message;
    } finally {
      errorLoading.value = false;
    }
  }

  /** 拉试用额度（失败静默：额度条只是表现层，真正的锁在后端 40313）。 */
  async function loadQuota(): Promise<void> {
    void loadBilling();
    try {
      quota.value = await fetchSolveTrialQuota();
    } catch {
      quota.value = null;
    }
  }

  /** v4.6.0：今天还剩几道免费、通行证、题价（失败静默，扣费以后端为准）。 */
  const billing = ref<SolveBilling | null>(null);
  const passBuying = ref(false);
  const passError = ref<string | null>(null);

  async function loadBilling(): Promise<void> {
    try {
      billing.value = await fetchSolveBilling();
    } catch {
      billing.value = null;
    }
  }

  /** v4.6.0：用 Credits 买一张考试季通行证（已有就顺延）。 */
  async function buyPass(): Promise<boolean> {
    if (passBuying.value) return false;
    passBuying.value = true;
    passError.value = null;
    try {
      const out = await buySolvePass();
      billing.value = out.billing;
      notifyCreditsChanged();
      return true;
    } catch (err) {
      passError.value = toApiError(err).message;
      return false;
    } finally {
      passBuying.value = false;
    }
  }

  /** v4.6.0 骨架作答交卷后，作答已在后端结束：记下汇总、刷新错题本。 */
  function applySkeletonFinish(result: SolveCompleteSummary): void {
    summary.value = result;
    if (slug.value) void loadErrorItems(slug.value);
  }

  /**
   * 自动命制一道改错题：系统把关键步骤改成概念性错误，等学生指出。
   *
   * 成功后刷新队列并直接打开新条目；额度用完（40313）置 quotaBlocked，
   * 视图弹与自建库一致的购买弹窗；无可命制题目（404）给人话降级。
   */
  async function generateCorrection(
    targetSlug?: string,
    options?: SolveGenerateOptions,
  ): Promise<void> {
    // V2.0.4：出题选书弹窗传入目标书籍；未传时沿用当前已选书。
    if (targetSlug) slug.value = targetSlug;
    if (!slug.value || generating.value) return;
    generating.value = true;
    generateError.value = null;
    try {
      const out = options
        ? await generateSolveCorrection(slug.value, options)
        : await generateSolveCorrection(slug.value);
      await loadErrorItems(slug.value);
      void loadQuota();
      if ((out.credits_charged ?? 0) > 0) notifyCreditsChanged();
      const item = out.item;
      if (item && errorItems.value.some((i) => i.id === item.id)) {
        openErrorItem(item.id);
      }
    } catch (err) {
      const api = toApiError(err);
      if (api.code === ErrCode.SOLVE_TRIAL_LIMIT) {
        quotaBlocked.value = true;
        void loadQuota();
      } else if (api.httpStatus === 404) {
        generateError.value = "本书暂无可自动命制的题目，先去大题陪写练几道吧。";
      } else if (isGenerateTimeout(api)) {
        // V2.0.6 慢而非坏：后端在客户端断开后仍会 commit，刷新队列
        // 把成品捞回来；捞到最新一条就直接打开（学生不再「刷新才见题」）。
        const before = new Set(errorItems.value.map((i) => i.id));
        await loadErrorItems(slug.value);
        // 队列按 created_at 倒序：只有最新一条是新增时才认定后台成品，
        // 避免把并发出现的旧条目误当新题打开。
        const newest = errorItems.value[0];
        const fresh = newest && !before.has(newest.id) ? newest : null;
        if (fresh) {
          openErrorItem(fresh.id);
          generateError.value = null;
        } else {
          generateError.value =
            "生成用时较长，后台可能仍在命制；已刷新队列，稍后再点一次即可看到新题。";
        }
      } else {
        generateError.value = api.message;
      }
    } finally {
      generating.value = false;
    }
  }

  /** 关闭购买弹窗（稍后再说）；额度状态保留，下次触发仍会弹。 */
  function dismissQuotaModal(): void {
    quotaBlocked.value = false;
  }

  /** 购买激活成功后：刷新额度并收起弹窗（access.onActivated 由视图另行调用）。 */
  async function onQuotaUnlocked(): Promise<void> {
    quotaBlocked.value = false;
    await loadQuota();
  }

  function openErrorItem(itemId: string): void {
    currentItemId.value = itemId;
    step1Feedback.value = null;
    const item = errorItems.value.find((i) => i.id === itemId);
    if (item) syncStage(item);
  }

  function closeErrorItem(): void {
    currentItemId.value = null;
    step1Feedback.value = null;
  }

  /** 台阶一：学生选第几步错（0-based）。服务端判，只回 accepted。 */
  async function submitStep1(itemId: string, idx: number): Promise<void> {
    const entry = progressFor(itemId);
    entry.guessIdx = idx;
    step1Feedback.value = null;
    try {
      const out = await solveErrorStep1(itemId, idx);
      if (out.accepted) {
        entry.located = true;
        const item = errorItems.value.find((i) => i.id === itemId);
        if (item) {
          if (item.stage === "none") item.stage = "located";
          item.located_idx = idx;
          openLine(item, idx);
        }
        step1Feedback.value = "找对了！这一行已放大，点一下要改的地方直接改。";
      } else if (out.is_error) {
        // V2.2.0 多错步：猜中的确是错步，但不是第一个——诚实反馈，
        // 不泄露其余错步位置，仍从第一个错步开始订正。
        step1Feedback.value = "这一步确实有错，不过请从第一个出错的步骤开始订正。";
      } else {
        // V-D2：猜错不扣分、不惩罚，提示再试。
        step1Feedback.value = "这一步似乎没错，再看看其他步骤。";
      }
    } catch (err) {
      step1Feedback.value = toApiError(err).message;
    }
  }

  /**
   * 台阶二：SSE 错因解释。失败降级「已记录暂不判定」，绝不扣分。
   *
   * V2.1.1（契约5）：level 可选——不传时服务端按 explain_history 自动
   * 递增（min(len+1,3)）；成功后本地乐观推进 explanation_level（角标 L1/3），
   * 下次 loadErrorItems 以后端投影为准。
   */
  async function runStep2(itemId: string, level?: number): Promise<void> {
    const entry = progressFor(itemId);
    if (entry.explaining) return;
    entry.explaining = true;
    entry.explanation = "";
    try {
      for await (const event of streamSolveExplanation(itemId, undefined, level)) {
        if (event.type === "delta") entry.explanation += event.text;
        if (event.type === "done") break;
      }
      if (!entry.explanation.trim()) {
        entry.explanation = "已记录，暂不判定。你可以先继续订正，稍后再看解释。";
      }
      const item = errorItems.value.find((i) => i.id === itemId);
      if (item) {
        if (item.stage === "none" || item.stage === "located") {
          item.stage = "explained";
        }
        const prev = item.explanation_level ?? 0;
        item.explanation_level = level !== undefined ? Math.min(Math.max(level, 1), 3) : Math.min(prev + 1, 3);
      }
    } catch {
      // 降级文案与后端 _EXPLAIN_FALLBACK 同口径：诚实告知，不装成判定。
      entry.explanation = "已记录，暂不判定。你可以先继续订正，稍后再看解释。";
    } finally {
      entry.explaining = false;
    }
  }

  /** 台阶三：订正表达式符号检查。correct 才算订正通过。 */
  async function submitStep3(itemId: string): Promise<void> {
    const entry = progressFor(itemId);
    if (entry.correcting || !entry.correctedLatex.trim()) return;
    entry.correcting = true;
    try {
      const out = entry.assisted
        ? await solveErrorStep3(itemId, entry.correctedLatex.trim(), true)
        : await solveErrorStep3(itemId, entry.correctedLatex.trim());
      entry.correctedVerdict = out.verdict;
      if (out.verdict === "correct") {
        const item = errorItems.value.find((i) => i.id === itemId);
        if (item) item.stage = "corrected";
        step1Feedback.value = null;
        // v4.5.0：订正后排了下一次复习，拉一次最新的复习信息。
        void refreshReview();
      }
    } catch (err) {
      entry.correctedVerdict = null;
      step1Feedback.value = toApiError(err).message;
    } finally {
      entry.correcting = false;
    }
  }

  /**
   * V2.2.1（需求③）台阶三「AI 填写」：取参考步原式填进订正框。
   * 只填写不自动提交——订正仍由学生点「提交订正」走符号判定。
   * 失败不动已有输入（诚实降级，错误走 step1Feedback）。
   */
  async function assistCorrect(itemId: string): Promise<void> {
    const entry = progressFor(itemId);
    if (entry.assisting) return;
    entry.assisting = true;
    try {
      const out = await fetchSolveCorrectAssist(itemId);
      entry.correctedLatex = out.corrected_latex;
      entry.assisted = true;
    } catch (err) {
      step1Feedback.value = toApiError(err).message;
    } finally {
      entry.assisting = false;
    }
  }

  /**
   * V2.1.2「再做一遍」：错题三台阶整体归零重刷。
   *
   * 服务端清解释/订正式/提示与解释历史；本地同步归零进度、阶段、
   * 解释层与分级提示缓存。失败不动本地态（诚实降级，错误走 step1Feedback）。
   * 错步快照与判定依据保留：重刷的是同一处错误。
   */
  async function restartErrorItem(itemId: string): Promise<void> {
    try {
      const out = await restartSolveErrorItem(itemId);
      const item = errorItems.value.find((i) => i.id === itemId);
      if (item) {
        item.stage = out.stage ?? "none";
        item.explanation_level = out.explanation_level ?? 0;
        delete item.located_idx;
      }
      progress.value[itemId] = emptyProgress();
      errorHints.value[itemId] = {
        level: 0,
        max_level: 0,
        hint_md: "",
        busy: false,
        error: null,
      };
      if (currentItemId.value === itemId) step1Feedback.value = null;
    } catch (err) {
      step1Feedback.value = toApiError(err).message;
    }
  }

  /** 申诉/复核：对任意两步表达式做符号检查（uncertain 不扣分的出口）。 */
  async function appealCheck(latexA: string, latexB: string): Promise<SolveVerdict> {
    try {
      const out = await checkSolveExpressions(latexA, latexB);
      return out.verdict;
    } catch {
      return "uncertain";
    }
  }

  /** 全量重置（切书/登出）。 */
  function reset(): void {
    slug.value = null;
    problems.value = [];
    problemsError.value = null;
    featureDisabled.value = false;
    resetAttempt();
    solvingGenerating.value = false;
    cheerText.value = "";
    errorItems.value = [];
    errorListError.value = null;
    currentItemId.value = null;
    progress.value = {};
    errorHints.value = {};
    step1Feedback.value = null;
    quota.value = null;
    quotaBlocked.value = false;
    generating.value = false;
    generateError.value = null;
    recentProblems.value = [];
    recentAttempts.value = [];
    recentErrorItems.value = [];
    recentError.value = null;
    paperToast.value = "";
  }

  return {
    slug,
    problems,
    problemsLoading,
    problemsError,
    featureDisabled,
    currentProblemId,
    currentProblem,
    attemptId,
    steps,
    starting,
    completing,
    summary,
    billing,
    passBuying,
    passError,
    loadBilling,
    buyPass,
    applySkeletonFinish,
    attemptError,
    stepCounts,
    errorItems,
    errorLoading,
    errorListError,
    currentItemId,
    currentItem,
    progress,
    step1Feedback,
    quota,
    quotaBlocked,
    generating,
    generateError,
    loadQuota,
    generateCorrection,
    reviewSummary,
    refreshReview,
    dismissQuotaModal,
    onQuotaUnlocked,
    loadProblems,
    loadRecent,
    recentProblems,
    recentAttempts,
    recentErrorItems,
    recentLoading,
    recentError,
    paperToast,
    paperToastSeq,
    notifyPaperToast,
    startProblem,
    setStepLatex,
    addStep,
    submitStep,
    completeAttempt,
    leaveProblem,
    restartAttempt,
    restartSeq,
    solvingGenerating,
    solvingGenerateError,
    solvingProblem,
    openingMd,
    solvingSteps,
    revealedSteps,
    hints,
    hintFor,
    cheerText,
    cheerSeq,
    keyOrdinals,
    activeKeyStep,
    generateSolving,
    pageBusy,
    pageResult,
    pageError,
    submitPage,
    clearPageResult,
    requestHint,
    ideas,
    ideaFor,
    submitIdea,
    revealAfter,
    assistKeyStep,
    continuePanel,
    startContinue,
    dismissContinue,
    skipStep,
    loadErrorItems,
    openErrorItem,
    closeErrorItem,
    errorHints,
    errorHintFor,
    requestErrorHint,
    progressFor,
    submitStep1,
    runStep2,
    submitStep3,
    assistCorrect,
    restartErrorItem,
    appealCheck,
    reset,
  };
});
