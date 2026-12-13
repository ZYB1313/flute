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

import { defineStore } from "pinia";
import { computed, ref } from "vue";

import { ErrCode, toApiError } from "@/api/client";
import {
  checkSolveExpressions,
  completeSolveAttempt,
  createSolveAttempt,
  fetchSolveErrorItems,
  fetchSolveProblems,
  fetchSolveTrialQuota,
  generateSolveCorrection,
  solveErrorStep1,
  solveErrorStep3,
  streamSolveExplanation,
  submitSolveStep,
  type SolveCompleteSummary,
  type SolveErrorItem,
  type SolveErrorStage,
  type SolveProblem,
  type SolveTrialQuota,
  type SolveVerdict,
} from "@/api/solve";

/** 一步作答的本地记录（ordinal 1-based，与后端契约一致）。 */
export interface SolveStepState {
  ordinal: number;
  latex: string;
  verdict: SolveVerdict | null;
  /** 提交中（防连点）。 */
  busy: boolean;
}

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

  // ---- 试用额度与购买弹窗（V2.0.0 补充需求） -------------------------------
  /** 额度视图：非试用态 trial=false，视图不展示额度条。 */
  const quota = ref<SolveTrialQuota | null>(null);
  /** 额度用完（40313）时置真：视图据此打开与自建库一致的购买弹窗。 */
  const quotaBlocked = ref(false);
  /** 自动命制改错题进行中（防连点）。 */
  const generating = ref(false);
  /** 自动命制失败的人话原因（无题可命/网络等），与额度弹窗互斥展示。 */
  const generateError = ref<string | null>(null);

  /** 当前题目对象（列表里找，找不到为 null）。 */
  const currentProblem = computed(
    () => problems.value.find((p) => p.id === currentProblemId.value) ?? null,
  );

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

  /** 把后端 stage 同步进本地进度（located/explained/corrected 的既成事实）。 */
  function syncStage(item: SolveErrorItem): void {
    const entry = progressFor(item.id);
    const stage: SolveErrorStage = item.stage;
    if (stage === "located" || stage === "explained" || stage === "corrected") {
      entry.located = true;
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

  // ---- 作答 ---------------------------------------------------------------

  function resetAttempt(): void {
    currentProblemId.value = null;
    attemptId.value = null;
    steps.value = [];
    summary.value = null;
    attemptError.value = null;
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
      // 参考步骤数是公开的步数骨架；每一步的内容仍由学生自己写。
      const count = Math.max(problem.ref_steps.length, 1);
      steps.value = Array.from({ length: count }, (_, i) => ({
        ordinal: i + 1,
        latex: "",
        verdict: null,
        busy: false,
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

  /** 编辑某步输入（不提交）。 */
  function setStepLatex(ordinal: number, latex: string): void {
    const step = steps.value.find((s) => s.ordinal === ordinal);
    if (step) step.latex = latex;
  }

  /** 追加一行（学生想多写几步时）。 */
  function addStep(): void {
    const next = steps.value.length + 1;
    steps.value.push({ ordinal: next, latex: "", verdict: null, busy: false });
  }

  /** 提交一步：确定性判定，uncertain 原样保留不扣分。 */
  async function submitStep(ordinal: number): Promise<void> {
    if (!attemptId.value) return;
    const step = steps.value.find((s) => s.ordinal === ordinal);
    if (!step || step.busy || !step.latex.trim()) return;
    step.busy = true;
    attemptError.value = null;
    try {
      const out = await submitSolveStep(attemptId.value, ordinal, step.latex.trim());
      step.verdict = out.verdict;
    } catch (err) {
      attemptError.value = toApiError(err).message;
    } finally {
      step.busy = false;
    }
  }

  /** 收尾：一条学习汇总；错题由后端入队，前端随后刷新队列。 */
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

  // ---- 改错三台阶 ---------------------------------------------------------

  async function loadErrorItems(targetSlug: string): Promise<void> {
    // 改错页切书也同步 slug：自动命制按钮据此知道给哪本书出题。
    slug.value = targetSlug;
    errorLoading.value = true;
    errorListError.value = null;
    try {
      const out = await fetchSolveErrorItems(targetSlug);
      errorItems.value = Array.isArray(out.items) ? out.items : [];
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
    try {
      quota.value = await fetchSolveTrialQuota();
    } catch {
      quota.value = null;
    }
  }

  /**
   * 自动命制一道改错题：系统把关键步骤改成概念性错误，等学生指出。
   *
   * 成功后刷新队列并直接打开新条目；额度用完（40313）置 quotaBlocked，
   * 视图弹与自建库一致的购买弹窗；无可命制题目（404）给人话降级。
   */
  async function generateCorrection(): Promise<void> {
    if (!slug.value || generating.value) return;
    generating.value = true;
    generateError.value = null;
    try {
      const out = await generateSolveCorrection(slug.value);
      await loadErrorItems(slug.value);
      void loadQuota();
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
        if (item && item.stage === "none") item.stage = "located";
        step1Feedback.value = "定位正确，进入下一步。";
      } else {
        // V-D2：猜错不扣分、不惩罚，提示再试。
        step1Feedback.value = "这一步似乎没错，再看看其他步骤。";
      }
    } catch (err) {
      step1Feedback.value = toApiError(err).message;
    }
  }

  /** 台阶二：SSE 错因解释。失败降级「已记录暂不判定」，绝不扣分。 */
  async function runStep2(itemId: string): Promise<void> {
    const entry = progressFor(itemId);
    if (entry.explaining) return;
    entry.explaining = true;
    entry.explanation = "";
    try {
      for await (const event of streamSolveExplanation(itemId)) {
        if (event.type === "delta") entry.explanation += event.text;
        if (event.type === "done") break;
      }
      if (!entry.explanation.trim()) {
        entry.explanation = "已记录，暂不判定。你可以先继续订正，稍后再看解释。";
      }
      const item = errorItems.value.find((i) => i.id === itemId);
      if (item && (item.stage === "none" || item.stage === "located")) {
        item.stage = "explained";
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
      const out = await solveErrorStep3(itemId, entry.correctedLatex.trim());
      entry.correctedVerdict = out.verdict;
      if (out.verdict === "correct") {
        const item = errorItems.value.find((i) => i.id === itemId);
        if (item) item.stage = "corrected";
      }
    } catch (err) {
      entry.correctedVerdict = null;
      step1Feedback.value = toApiError(err).message;
    } finally {
      entry.correcting = false;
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
    errorItems.value = [];
    errorListError.value = null;
    currentItemId.value = null;
    progress.value = {};
    step1Feedback.value = null;
    quota.value = null;
    quotaBlocked.value = false;
    generating.value = false;
    generateError.value = null;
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
    dismissQuotaModal,
    onQuotaUnlocked,
    loadProblems,
    startProblem,
    setStepLatex,
    addStep,
    submitStep,
    completeAttempt,
    leaveProblem,
    loadErrorItems,
    openErrorItem,
    closeErrorItem,
    progressFor,
    submitStep1,
    runStep2,
    submitStep3,
    appealCheck,
    reset,
  };
});

