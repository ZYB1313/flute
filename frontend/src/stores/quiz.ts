/**
 * 命题模式状态机（D8：与对话模式「不同的前端 UI 与对话状态机」，两套完全区分）。
 *
 * 七个状态（setup store，与 ai/reader 同一形状）
 * ----------------------------------------
 * `idle`（未开始）→ `choosing`（前置条选会话类型，D3）→ `generating`（出题中，
 * K2 位次）→ `active`（逐题作答，E5 题号进度）→ `submitted`（结果 + 讲解 +
 * 复习队列按钮）；`degraded`（E6：出题两次失败降级普通对话，通知 + 对话正文都
 * 在本状态里展示）；`error`（人话错误）。
 *
 * 防泄题在 store 的落点（E3 第三层）
 * --------------------------------
 * `questions`（含 correct_index / explain）**只存内存**；`results` 在 submit()
 * 里才由本地判分产生。组件据此渲染：active 态只拿得到题干与选项，讲解与正确
 * 答案在 `submitted` 之后才出现在数据面——DOM 层的断言由 quiz-leak-guard 钉住。
 *
 * 判分为什么在前端（E4）
 * --------------------
 * 本地比对 `selected === correct_index`，零 token、零延迟。判分产物（含后端要的
 * selected/correct/stem）POST 给后端落 learning_entries（entry_type=quiz），
 * 响应带回刷新后的看板（C8）。
 *
 * 关闭浮窗（v2.0.1 需求7）= hideWindow()：**只隐藏，不 abort**。
 * SSE 继续生成、会话保留；generating 中的活会话也进缓存（controller 引用随
 * 会话保存），重开同章节同模式直接恢复、不重建流。只有「重新命题」（restart）
 * 与切书/切模式（reset）才真中止在途请求（需求9：被放弃的工作及时叫停）。
 * 「重新命题」清缓存回前置条。**不动** ai store 的输入与草稿（K1）。
 *
 * 跨组契约（v2.0.1，A 组 AiDock/AiCapsule 消费）
 * --------------------------------------------
 * `visible: Ref<boolean>` / `showWindow(): void` / `hideWindow(): void`。
 * open() = 开始/恢复会话并显示；showWindow() = 仅显示已有会话，若无会话则用
 * 当前上下文走 open 流程（无上下文则不显示空窗）。
 */

import { defineStore } from "pinia";
import { computed, ref } from "vue";

import { ApiError } from "@/api/client";
import {
  addToReviewQueue,
  fetchQuizBlueprint,
  newSubmissionId,
  streamQuiz,
  submitQuizAttempt,
  type MasterySummary,
  type QuizBlueprint,
  type QuizMode,
  type QuizQuestion,
  type QuizSessionType,
} from "@/api/quiz";
import { isExercisePage } from "@/utils/metaPage";

/** 命题模式状态机的七个状态。 */
export type QuizStatus =
  | "idle"
  | "choosing"
  | "generating"
  | "active"
  | "submitted"
  | "degraded"
  | "error";

/** 一条本地判分结果（提交后的展示数据）。 */
export interface JudgedAnswer {
  question: QuizQuestion;
  selected: number | null;
  correct: boolean;
}

/** 单章速测的默认题量。 */
export const QUIZ_QUESTION_COUNT = 4;

/** 单章速测的题量上限（V2.3.0）。 */
export const QUIZ_MAX_COUNT = 12;

/** 单章速测选定的笔记；路径用来分清同名的两篇。 */
export interface QuizNote {
  title: string;
  path: string;
}

/**
 * 流式消费循环可写入的会话字段（v2.0.1 需求7a）。
 *
 * 为什么抽这一层：隐藏浮窗后 SSE 继续跑；若用户此时切到别的章节开新会话，
 * 旧流就「脱离」了全局 refs——它必须改写入缓存里的会话快照，而不是污染新会话。
 * refSink 包全局 refs（当前会话），缓存记录本身就是同形状的普通对象。
 */
interface SessionFields {
  status: QuizStatus;
  questions: QuizQuestion[];
  answers: (number | null)[];
  currentIndex: number;
  results: JudgedAnswer[] | null;
  reviewAdded: number[];
  generatedCount: number;
  /** 本轮总题数：先按请求的题量，收到 plan 帧后以服务端为准。 */
  total: number;
  isGenerating: boolean;
  queuePosition: number | null;
  notice: string | null;
  degradedReply: string;
  error: string | null;
}

/** v1.6 需求1 + v2.0.1 需求7a：按「书+章节+模式」缓存，重开同模式不重新命题。 */
interface CachedQuizSession extends SessionFields {
  slug: string;
  chapter: string;
  type: QuizSessionType;
  mode: QuizMode;
  chapters: string[];
  note: QuizNote | null;
  count: number;
  submissionId: string | null;
  mastery: MasterySummary | null;
  /** 活会话的在途控制器：随会话保存，restore 不重建流（需求7a）。 */
  controller: AbortController | null;
}

/** 可恢复的状态（v2.0.1：generating 活会话也可缓存恢复；choosing 无内容可存）。 */
const RESTORABLE_STATUSES: QuizStatus[] = [
  "generating",
  "active",
  "submitted",
  "degraded",
  "error",
];

const sessionCache = new Map<string, CachedQuizSession>();

/**
 * 测试专用：清空模块级会话缓存（生产不调用）。缓存是模块级单例，跨测试用例
 * 会串会话；各 spec 在 beforeEach 里调用它保证隔离。
 */
export function __resetQuizSessionCacheForTests(): void {
  for (const cached of sessionCache.values()) {
    cached.controller?.abort();
  }
  sessionCache.clear();
}

function cacheKey(
  slug: string,
  chapter: string,
  type: QuizSessionType,
  mode: QuizMode = "single",
  chapters: string[] = [],
  note: QuizNote | null = null,
): string {
  // v1.7 需求6：综合模式键含排序章节——乱序多选命中同一会话。
  const comp = mode === "comprehensive" ? `::comp::${[...chapters].sort().join("|")}` : "";
  // V2.3.0：在 A 章打开却选了 B 篇命题，是另一轮，不能覆盖 A 的会话。
  const picked = mode === "single" && note ? `::note::${note.path || note.title}` : "";
  return `${slug}::${chapter}::${type}${comp}${picked}`;
}

export const useQuizStore = defineStore("quiz", () => {
  const status = ref<QuizStatus>("idle");
  /** 当前书的 slug（由打开浮窗的调用方注入，与 ai store 的 setSpace 同源）。 */
  const spaceSlug = ref<string | null>(null);
  /** 当前阅读章节（T31：服务端固化章节归属，前端只负责传上下文）。 */
  const chapter = ref<string | null>(null);
  const sessionType = ref<QuizSessionType | null>(null);
  /** v1.7 需求6：测试模式（single 默认；comprehensive 多选章节）。 */
  const mode = ref<QuizMode>("single");
  /** v1.7 需求6：综合测试多选章节（仅限正文）。 */
  const chapters = ref<string[]>([]);
  /** V2.3.0：单章速测选定的笔记；null = 正在读的这一篇。 */
  const note = ref<QuizNote | null>(null);
  /** V2.3.0：单章速测的题量（1-12）。 */
  const count = ref(QUIZ_QUESTION_COUNT);
  /** 组卷说明（题量从哪来）；null = 还没选好或正在算。 */
  const blueprint = ref<QuizBlueprint | null>(null);
  const blueprintLoading = ref(false);
  const blueprintError = ref<string | null>(null);
  /** 题目（含 correct_index/explain——只存内存，绝不进提交前的 DOM）。 */
  const questions = ref<QuizQuestion[]>([]);
  /** 每题的选择（null=未答）。 */
  const answers = ref<(number | null)[]>([]);
  /** 当前展示的题号（0 起，E5 的「第 N/4 题」）。 */
  const currentIndex = ref(0);
  /** 本地判分结果（submit 时产生）。 */
  const results = ref<JudgedAnswer[] | null>(null);
  /**
   * 本轮提交标识（幂等键）。首次 submit 时生成，重试复用，换轮由 clearSession 清空。
   * 后端据此识别重复提交，避免网络重试把同一轮作答写两遍。
   */
  const submissionId = ref<string | null>(null);
  /** 看板（提交/复习队列响应带回的刷新值）。 */
  const mastery = ref<MasterySummary | null>(null);
  /** 已加入复习队列的题号（按钮点过即置灰）。 */
  const reviewAdded = ref<number[]>([]);
  /** 排队位次（A5：null = 算不出，只显示「正在排队」）。 */
  const queuePosition = ref<number | null>(null);
  /** v1.6 需求1：已校验通过的题数（0=还没产出），驱动「正在命制第 xx 题」。 */
  const generatedCount = ref(0);
  /**
   * 逐题展示：active 态下 SSE 是否仍在命制后续题目。
   * 收到第 1 题即进入 active（边收边答），本旗标让组件能提示「其余题目命制中」，
   * questions 终帧 / 流结束 / reset 时复位。
   */
  const isGenerating = ref(false);
  const error = ref<string | null>(null);
  /** 降级通知（E6 的人话提示）。 */
  const notice = ref<string | null>(null);
  /** 降级后普通对话的正文。 */
  const degradedReply = ref<string>("");
  /**
   * 浮窗是否可见（v2.0.1 需求7d 跨组契约）。隐藏 ≠ 放弃：会话与在途 SSE 保留。
   */
  const visible = ref(false);

  let activeController: AbortController | null = null;

  /** 本轮总题数（v2.0.1 需求7b：导航上限按总题数而不是已收题数）。 */
  const total = ref(QUIZ_QUESTION_COUNT);

  /** 尚未命制到的题数（占位题数量；提交按钮的禁用原因文案用）。 */
  const pendingCount = computed(() => Math.max(0, total.value - questions.value.length));

  /** 全部题目都已收齐且作答（提交按钮的开关，E1 + v2.0.1 需求7b）。 */
  const allAnswered = computed(
    () =>
      questions.value.length > 0 &&
      questions.value.length === total.value &&
      answers.value.length === total.value &&
      answers.value.every((a) => a !== null),
  );

  /** E5 的「第 N/总数 题」展示文案（1 起）。 */
  const progressLabel = computed(
    () => `第 ${Math.min(currentIndex.value + 1, total.value)}/${total.value} 题`,
  );

  /** 本次实际命题的笔记名（单章速测）。 */
  const noteTitle = computed(() => note.value?.title ?? chapter.value ?? "");

  /** 本轮得分：组卷按分值折百分制，速测按答对题数折算。 */
  const roundScore = computed(() => {
    const list = results.value ?? [];
    const worth = (item: JudgedAnswer): number => item.question.score ?? 1;
    const all = list.reduce((sum, item) => sum + worth(item), 0);
    const got = list.reduce((sum, item) => sum + (item.correct ? worth(item) : 0), 0);
    return {
      right: list.filter((item) => item.correct).length,
      count: list.length,
      score: all > 0 ? Math.round((got / all) * 100) : 0,
    };
  });

  /** 全局 refs 的会话字段视图：当前会话（流拥有 refs 时）写这里。 */
  const refSink: SessionFields = {
    get status() { return status.value; },
    set status(v) { status.value = v; },
    get questions() { return questions.value; },
    set questions(v) { questions.value = v; },
    get answers() { return answers.value; },
    set answers(v) { answers.value = v; },
    get currentIndex() { return currentIndex.value; },
    set currentIndex(v) { currentIndex.value = v; },
    get results() { return results.value; },
    set results(v) { results.value = v; },
    get reviewAdded() { return reviewAdded.value; },
    set reviewAdded(v) { reviewAdded.value = v; },
    get generatedCount() { return generatedCount.value; },
    set generatedCount(v) { generatedCount.value = v; },
    get total() { return total.value; },
    set total(v) { total.value = v; },
    get isGenerating() { return isGenerating.value; },
    set isGenerating(v) { isGenerating.value = v; },
    get queuePosition() { return queuePosition.value; },
    set queuePosition(v) { queuePosition.value = v; },
    get notice() { return notice.value; },
    set notice(v) { notice.value = v; },
    get degradedReply() { return degradedReply.value; },
    set degradedReply(v) { degradedReply.value = v; },
    get error() { return error.value; },
    set error(v) { error.value = v; },
  };

  /** 把当前会话写入缓存（隐藏/切换上下文时调用；generating 活会话也可恢复）。 */
  function saveToCache(): void {
    const slug = spaceSlug.value;
    const chap = chapter.value;
    const type = sessionType.value;
    if (!slug || !chap || !type || !RESTORABLE_STATUSES.includes(status.value)) {
      return;
    }
    sessionCache.set(cacheKey(slug, chap, type, mode.value, chapters.value, note.value), {
      slug,
      chapter: chap,
      type,
      mode: mode.value,
      chapters: chapters.value,
      note: note.value,
      count: count.value,
      total: total.value,
      status: status.value,
      questions: questions.value,
      answers: answers.value,
      currentIndex: currentIndex.value,
      results: results.value,
      submissionId: submissionId.value,
      reviewAdded: reviewAdded.value,
      notice: notice.value,
      degradedReply: degradedReply.value,
      error: error.value,
      mastery: mastery.value,
      generatedCount: generatedCount.value,
      isGenerating: isGenerating.value,
      queuePosition: queuePosition.value,
      controller: activeController,
    });
  }

  /** 从缓存恢复某模式的历史会话（含 generating 活会话）；返回是否恢复成功。 */
  function restoreFromCache(
    slug: string,
    chap: string,
    type: QuizSessionType,
    m: QuizMode = "single",
    chs: string[] = [],
    picked: QuizNote | null = null,
  ): boolean {
    const cached = sessionCache.get(cacheKey(slug, chap, type, m, chs, picked));
    if (!cached) {
      return false;
    }
    if (cached.controller !== null && cached.controller === activeController) {
      // 该活会话此刻就持有全局 refs：refs 比快照新，直接沿用，不做回退覆盖。
      return true;
    }
    if (activeController !== null && activeController !== cached.controller) {
      // 当前另有活会话在跑：先把它（连同 controller）存好再让位，不 abort。
      saveToCache();
    }
    spaceSlug.value = cached.slug;
    chapter.value = cached.chapter;
    sessionType.value = cached.type;
    mode.value = cached.mode;
    chapters.value = cached.chapters;
    note.value = cached.note;
    count.value = cached.count;
    total.value = cached.total;
    questions.value = cached.questions;
    answers.value = cached.answers;
    currentIndex.value = cached.currentIndex;
    results.value = cached.results;
    submissionId.value = cached.submissionId;
    reviewAdded.value = cached.reviewAdded;
    notice.value = cached.notice;
    degradedReply.value = cached.degradedReply;
    error.value = cached.error;
    mastery.value = cached.mastery;
    generatedCount.value = cached.generatedCount;
    isGenerating.value = cached.isGenerating;
    queuePosition.value = cached.queuePosition;
    // 活会话：controller 随会话恢复，流继续写 refs，不重建（需求7a）。
    activeController = cached.controller;
    status.value = cached.status;
    return true;
  }

  /**
   * 打开浮窗：开始/恢复会话并显示（v2.0.1 需求7d）。
   * 同上下文已有会话（含 generating 活会话）→ 直接显示，不重建流；
   * 换上下文 → 先把当前会话（含活流）写入缓存再切，旧流脱离 refs 继续跑。
   *
   * Args:
   *   slug: 当前书的 slug。
   *   currentChapter: 当前阅读章节。
   *   preferredType: 可选，指定要恢复/进入的模式（前置条点选时传）。
   */
  function open(
    slug: string,
    currentChapter: string,
    preferredType?: QuizSessionType,
    m: QuizMode = "single",
    chs: string[] = [],
  ): void {
    visible.value = true;
    const sameContext =
      status.value !== "idle" &&
      spaceSlug.value === slug &&
      chapter.value === currentChapter;
    if (sameContext) {
      if (status.value === "choosing") {
        if (preferredType) {
          if (restoreFromCache(slug, currentChapter, preferredType, m, chs)) {
            return;
          }
          sessionType.value = preferredType;
          mode.value = m;
          chapters.value = chs;
        }
        return;
      }
      // 活会话（含 generating）：按请求模式命中缓存则恢复，否则直接显示现状。
      if (preferredType && restoreFromCache(slug, currentChapter, preferredType, m, chs)) {
        return;
      }
      if (!preferredType || preferredType === sessionType.value) {
        return;
      }
      // 请求了不同类型且无缓存：保存当前会话后回前置条重选（不 abort）。
    }
    // 上下文切换或新会话：先存当前（含活流 controller），再让位。
    saveToCache();
    activeController = null; // 旧流若仍在跑：脱离 refs，改写入缓存快照。
    clearSession();
    spaceSlug.value = slug;
    chapter.value = currentChapter;
    mode.value = m;
    chapters.value = chs;
    sessionType.value = preferredType ?? null;
    if (preferredType && restoreFromCache(slug, currentChapter, preferredType, m, chs)) {
      return;
    }
    status.value = "choosing";
    if (!preferredType) {
      // 无指定模式时，恢复该章节最近一次会话的模式与进度。
      for (const cached of sessionCache.values()) {
        if (cached.slug === slug && cached.chapter === currentChapter) {
          restoreFromCache(
            slug,
            currentChapter,
            cached.type,
            cached.mode,
            cached.chapters,
            cached.note,
          );
          return;
        }
      }
    }
  }

  /** 仅显示已有会话（跨组契约）；无会话时用当前上下文走 open 流程。 */
  function showWindow(): void {
    if (status.value !== "idle" || questions.value.length > 0) {
      visible.value = true;
      return;
    }
    const slug = spaceSlug.value;
    const chap = chapter.value;
    if (slug && chap) {
      open(slug, chap);
    }
    // 无会话也无上下文：不显示空窗（调用方应先 open 注入上下文）。
  }

  /** 只隐藏窗口（跨组契约）：会话与在途 SSE 保留，快照进缓存（需求7a）。 */
  function hideWindow(): void {
    saveToCache();
    visible.value = false;
  }

  /** v1.7 需求6：前置条切换测试模式（综合测试需多选章节）。 */
  function setMode(m: QuizMode, chs: string[] = []): void {
    mode.value = m;
    chapters.value = chs;
  }

  /** V2.3.0：单章速测换一篇笔记（传 null 回到正在读的这一篇）。 */
  function setNote(next: QuizNote | null): void {
    note.value = next;
    error.value = null;
  }

  /** V2.3.0：单章速测的题量，越界收回 1-12。 */
  function setCount(next: number): void {
    const n = Number.isFinite(next) ? Math.round(next) : QUIZ_QUESTION_COUNT;
    count.value = Math.min(QUIZ_MAX_COUNT, Math.max(1, n));
  }

  let blueprintSeq = 0;

  /**
   * 重算组卷说明。连续勾选时只认最后一次的结果；算不出来不拦着出题。
   */
  async function loadBlueprint(): Promise<void> {
    const seq = ++blueprintSeq;
    blueprint.value = null;
    blueprintError.value = null;
    const slug = spaceSlug.value;
    const comp = mode.value === "comprehensive";
    const picked = comp ? chapters.value : noteTitle.value ? [noteTitle.value] : [];
    if (!slug || picked.length < (comp ? 2 : 1) || (!comp && isExercisePage(picked[0], ""))) {
      blueprintLoading.value = false;
      return;
    }
    blueprintLoading.value = true;
    try {
      const data = await fetchQuizBlueprint(slug, {
        chapters: picked,
        ...(sessionType.value ? { session_type: sessionType.value } : {}),
        ...(!comp && note.value?.path ? { chapter_path: note.value.path } : {}),
      });
      if (seq === blueprintSeq) blueprint.value = data;
    } catch (err) {
      if (seq === blueprintSeq) {
        blueprintError.value = err instanceof ApiError ? err.message : "暂时算不出题量";
      }
    } finally {
      if (seq === blueprintSeq) blueprintLoading.value = false;
    }
  }

  /** 清掉某章节的全部缓存会话；活会话的 controller 一并叫停（需求9）。 */
  function dropChapterCache(slug: string, chap: string): void {
    for (const key of [...sessionCache.keys()]) {
      if (key.startsWith(`${slug}::${chap}::`)) {
        const cached = sessionCache.get(key);
        cached?.controller?.abort();
        sessionCache.delete(key);
      }
    }
  }

  /** v1.6：用户主动「重新命题」——清掉该章节全部缓存并回到前置条（真 abort）。 */
  function restart(): void {
    const slug = spaceSlug.value;
    const chap = chapter.value;
    if (slug && chap) {
      dropChapterCache(slug, chap);
    }
    activeController?.abort();
    activeController = null;
    const keepMode = mode.value;
    const keepChapters = chapters.value;
    const keepNote = note.value;
    const keepCount = count.value;
    clearSession();
    mode.value = keepMode;
    chapters.value = keepChapters;
    note.value = keepNote;
    count.value = keepCount;
    generatedCount.value = 0;
    status.value = "choosing";
    visible.value = true;
  }

  /**
   * 选定会话类型（前置条的点选，不立即出题）。
   *
   * Args:
   *   next: 会话类型。
   */
  function choose(next: QuizSessionType): void {
    if (status.value !== "choosing") {
      return;
    }
    sessionType.value = next;
  }

  /**
   * 开始出题：SSE 消费循环。连接层失败静默重试一次（A9 的同一纪律——尚未向
   * 用户展示任何内容）；业务拒答与流内 error 帧不重试。
   *
   * v2.0.1 需求7a：循环写入的目标按「是否仍持有全局 refs」路由——持有则写
   * refSink（UI 实时可见）；被切换上下文脱离后写缓存快照，恢复时原样接回。
   */
  async function start(): Promise<void> {
    const slug = spaceSlug.value;
    const currentChapter = chapter.value;
    const type = sessionType.value;
    if (!slug || !currentChapter || !type || status.value !== "choosing") {
      return;
    }
    if (mode.value === "comprehensive" && chapters.value.length < 2) {
      error.value = "综合测试至少选择 2 个章节";
      return;
    }
    // 1.2.1 任务二：习题章节不可命题（当前阅读章恰为习题时的前置拦截）。
    const comprehensive = mode.value === "comprehensive";
    const target = note.value?.title ?? currentChapter;
    const targets = comprehensive ? chapters.value : [target];
    const exercise = targets.find((t) => isExercisePage(t, ""));
    if (exercise) {
      error.value = `「${exercise}」是习题章节，不能用于命题；请选择正文笔记章节`;
      return;
    }

    status.value = "generating";
    error.value = null;
    notice.value = null;
    total.value = comprehensive ? (blueprint.value?.count ?? QUIZ_QUESTION_COUNT) : count.value;
    queuePosition.value = null;
    generatedCount.value = 0;
    isGenerating.value = false;

    const key = cacheKey(slug, currentChapter, type, mode.value, chapters.value, note.value);
    const request = {
      slug,
      sessionType: type,
      chapter: target,
      mode: mode.value,
      chapters: chapters.value,
      ...(comprehensive ? {} : { count: count.value }),
      ...(!comprehensive && note.value?.path ? { chapterPath: note.value.path } : {}),
    };
    let attempt = 0;
    let terminalError: string | null = null;
    // 终态用**局部旗标**跟踪而不用 `status.value === "active"` 比较：TS 的控制流
    // 分析会把 `status.value = "generating"` 之后的读取收窄到字面量类型，跨
    // await/循环边界看不出 acceptQuestions/status 赋值的副作用，从而把比较判成
    // 「永假」（TS2367）。旗标是本函数内的普通布尔，分析准确。
    let gotQuestions = false;
    let degraded = false;
    /** 出题前收到的正文（通常是拒答说明）。跨重试累积，终态时优先如实转述。 */
    let preface = "";
    const controller = new AbortController();
    activeController = controller;
    /** 本帧该写哪里：持有 refs 写 UI；脱离后写缓存快照；快照被清则丢弃。 */
    const sinkFor = (): SessionFields | null =>
      activeController === controller ? refSink : (sessionCache.get(key) ?? null);

    while (attempt < 2) {
      let streamError: unknown = null;
      let sawErrorFrame = false;
      try {
        for await (const event of streamQuiz({ ...request, signal: controller.signal })) {
          if (controller.signal.aborted) {
            break;
          }
          const sink = sinkFor();
          if (!sink) {
            continue; // 会话已被丢弃（restart/reset 同时会 abort，正常走不到这）。
          }
          if (event.type === "question") {
            // 逐题展示：每校验通过一题立即上屏（第 1 题即进入 active），
            // 不等收齐全部题目；进度计数保留（「正在命制第 xx 题」）。
            appendQuestion(sink, event.question);
            sink.generatedCount = Math.min(event.index, sink.total);
            continue;
          }
          if (event.type === "plan") {
            if (event.total > 0) sink.total = event.total;
            continue;
          }
          if (event.type === "notice") {
            sink.notice = event.text;
            continue;
          }
          if (event.type === "reset") {
            // 上游整轮重试：清掉已展示的题目回到出题中，等新的逐题帧。
            sink.questions = [];
            sink.answers = [];
            sink.currentIndex = 0;
            sink.generatedCount = 0;
            sink.isGenerating = false;
            sink.status = "generating";
            continue;
          }
          if (event.type === "questions") {
            if (sink.questions.length > 0) {
              // 已逐题上屏：终帧只补齐答案数组并宣告命制结束，
              // 绝不重置 currentIndex / 已作答（用户可能已经答到第 3 题）。
              sink.answers = sink.questions.map((_, i) => sink.answers[i] ?? null);
              // 个别题没过查重/质量检查时，实际题数会少于原定：以收到的为准，
              // 否则用户永远等不到那几题，也就永远交不了卷。
              sink.total = sink.questions.length;
              sink.currentIndex = Math.min(sink.currentIndex, sink.total - 1);
              sink.isGenerating = false;
            } else {
              acceptQuestions(sink, event.questions);
            }
            gotQuestions = true;
            break;
          }
          if (event.type === "degraded") {
            sink.notice = event.text;
            sink.degradedReply = "";
            degraded = true;
            sink.status = "degraded";
            continue;
          }
          if (event.type === "delta") {
            if (degraded) {
              sink.degradedReply += event.text;
            } else {
              // 出题**之前**的 delta 也要留住。后端在「本章节检索不到资料」时
              // 只发 delta(拒答模板) + done，不发 questions 也不发 degraded
              // （quiz.py 的 _refusal）。以前这里直接丢弃，用户看到的是
              // 「本次没有出成题，请稍后重试」——把「书里没有这章」误报成
              // 「系统故障」，读者会一直重试而永远不可能成功。
              preface += event.text;
            }
            continue;
          }
          if (event.type === "queued") {
            sink.queuePosition = event.position;
            continue;
          }
          if (event.type === "error") {
            sawErrorFrame = true;
            terminalError = event.text;
            break;
          }
          // usage/done：done 意味着流自然结束；questions 前的 done 属异常静默流，
          // 按未产出处理（落到「本次没有出成题」的人话错误）。
          if (event.type === "done" && !gotQuestions && !degraded) {
            const said = preface.trim();
            if (said) {
              // 后端明确说了原因（通常是「本书未收录相关内容」）：照实转述，
              // 走 degraded 态展示，而不是报一个让读者反复重试的假故障。
              const sink2 = sinkFor();
              if (sink2) {
                sink2.notice = "本次改为普通讲解";
                sink2.degradedReply = said;
                sink2.status = "degraded";
              }
              degraded = true;
            } else {
              terminalError = "本次没有出成题，请稍后重试";
            }
            break;
          }
        }
      } catch (err) {
        streamError = err;
      }

      if (controller.signal.aborted) {
        break; // restart/reset：按取消处理，状态已由调用方复位，收尾不再覆盖。
      }
      if (gotQuestions || degraded) {
        break; // 已经拿到终态，成功。
      }
      if (sawErrorFrame) {
        break; // 流内 error 帧：终态，不重试（与 ai store 同一区分）。
      }
      if (streamError !== null) {
        const business = streamError instanceof ApiError && streamError.code !== -1;
        if (business) {
          terminalError = (streamError as ApiError).message;
          break;
        }
        // A9 的边界：只有「尚未向用户展示任何内容」才可静默重试。
        // 逐题上屏后重发会替换/重复用户已见的题目，改为终态人话错误。
        if (questions.value.length > 0) {
          terminalError = "出题中断，请重试";
          break;
        }
        attempt += 1;
        if (attempt < 2) {
          continue; // 连接层失败：静默重试一次（A9）。
        }
        terminalError = "出题中断，请重试";
        break;
      }
      // 流自然结束但既没有 questions 也没有 degraded：视为一次未产出的失败，
      // 不再重试（上游说了 done）。
      if (terminalError === null) {
        const said = preface.trim();
        if (said) {
          const sink = sinkFor();
          if (sink) {
            sink.notice = "本次改为普通讲解";
            sink.degradedReply = said;
            sink.status = "degraded";
          }
          degraded = true;
        } else {
          terminalError = "本次没有出成题，请稍后重试";
        }
      }
      break;
    }

    const cancelled = controller.signal.aborted;
    const owns = activeController === controller;
    const sink = sinkFor();
    if (owns) {
      activeController = null;
    }
    if (sink && !cancelled) {
      sink.queuePosition = null;
      sink.isGenerating = false;
      if (!gotQuestions && !degraded) {
        // 用户主动取消（restart/reset）不改写成 error；其余未产出走人话错误。
        sink.status = "error";
        sink.error = terminalError ?? "出题失败，请稍后重试";
      }
    }
    const rec = sessionCache.get(key);
    if (rec && rec.controller === controller) {
      rec.controller = null; // 流已结束：快照不再持有活 controller。
    }
    if (owns && !cancelled) {
      saveToCache(); // 隐藏期间流跑完：把最终状态刷新进既有快照。
    }
  }

  /**
   * 接收校验通过的题目：切到 active 态并初始化作答数组。
   *
   * Args:
   *   sink: 写入目标（当前会话 refs 或脱离后的缓存快照）。
   *   payload: 后端校验后的题目。
   */
  function acceptQuestions(sink: SessionFields, payload: QuizQuestion[]): void {
    sink.questions = [...payload];
    sink.total = payload.length;
    sink.answers = sink.questions.map(() => null);
    sink.currentIndex = 0;
    sink.results = null;
    sink.reviewAdded = [];
    sink.isGenerating = false;
    sink.status = "active";
  }

  /**
   * 逐题追加（边收边答）：question 帧到达即上屏。
   *
   * 第 1 题就把状态机切到 active，后续帧只追加题目与未答槽位，不动
   * currentIndex 与已作答——用户可能正在答前面的题。超出总题数的帧防御性忽略。
   *
   * Args:
   *   sink: 写入目标（当前会话 refs 或脱离后的缓存快照）。
   *   question: 后端校验通过的单个题目。
   */
  function appendQuestion(sink: SessionFields, question: QuizQuestion): void {
    if (sink.questions.length >= sink.total) {
      return;
    }
    sink.questions = [...sink.questions, question];
    sink.answers = [...sink.answers, null];
    sink.isGenerating = true;
    if (sink.status === "generating") {
      sink.status = "active";
    }
  }

  /**
   * 点选当前题的一个选项（E1：点选即高亮）。
   * 占位题（尚未命制到）不可作答——否则 answers 会被写出空洞。
   *
   * Args:
   *   optionIndex: 选项下标。
   */
  function select(optionIndex: number): void {
    if (status.value !== "active") {
      return;
    }
    if (currentIndex.value >= questions.value.length) {
      return;
    }
    answers.value[currentIndex.value] = optionIndex;
  }

  /** 下一题（E5 的题号进度推进；上限按总题数常量，未命制到的题位是占位）。 */
  function next(): void {
    if (currentIndex.value < total.value - 1) {
      currentIndex.value += 1;
    }
  }

  /** 直接跳到某一题（题号条）。 */
  function goTo(index: number): void {
    if (index >= 0 && index < total.value) {
      currentIndex.value = index;
    }
  }

  /** 上一题。 */
  function prev(): void {
    if (currentIndex.value > 0) {
      currentIndex.value -= 1;
    }
  }

  /**
   * 本地判分 + 提交落库（E4）。判分是纯同步比对；POST 失败转 error 态并保留
   * 判分结果（可再次 submit 重试；注意重试可能产生重复记录，见交接文档已知偏差）。
   */
  async function submit(): Promise<void> {
    const slug = spaceSlug.value;
    const type = sessionType.value;
    if (status.value !== "active" || !slug || !type || !allAnswered.value) {
      return;
    }
    // 一轮一个标识，**重试复用**。生成放在 try 之外并且只在为空时赋值：
    // 失败后 status 变 error，用户点重试会再次走到这里，此时必须沿用同一个值，
    // 否则后端认不出是同一轮，照样重复落库。换轮时由 reset 清空。
    if (!submissionId.value) submissionId.value = newSubmissionId();
    // 本地判分（零 token、零延迟，E4）。
    const judged: JudgedAnswer[] = questions.value.map((question, index) => ({
      question,
      selected: answers.value[index],
      correct: answers.value[index] === question.correct_index,
    }));
    results.value = judged;

    try {
      const response = await submitQuizAttempt(slug, {
        chapter: noteTitle.value,
        session_type: type,
        submission_id: submissionId.value,
        answers: judged.map((item, index) => ({
          question_index: index + 1,
          stem: item.question.stem,
          concept_name: item.question.concept_name,
          difficulty: item.question.difficulty,
          selected_index: item.selected,
          correct_index: item.question.correct_index,
          chapter: item.question.chapter,
        })),
      });
      mastery.value = response.mastery;
      status.value = "submitted";
    } catch (err) {
      status.value = "error";
      error.value =
        err instanceof ApiError ? err.message : "提交失败，请检查网络后重试";
    }
  }

  /**
   * 答错题一键加入复习队列（E5）：写一条 weakness 记录并刷新看板。
   *
   * Args:
   *   questionIndex: 题号（0 起）。
   */
  async function addReview(questionIndex: number): Promise<void> {
    const slug = spaceSlug.value;
    if (status.value !== "submitted" || !slug) {
      return;
    }
    const judged = results.value?.[questionIndex];
    if (!judged || judged.correct || reviewAdded.value.includes(questionIndex)) {
      return;
    }
    try {
      const response = await addToReviewQueue(slug, {
        concept_name: judged.question.concept_name,
        chapter: judged.question.chapter ?? noteTitle.value,
      });
      reviewAdded.value = [...reviewAdded.value, questionIndex];
      mastery.value = response.mastery;
    } catch (err) {
      status.value = "error";
      error.value =
        err instanceof ApiError ? err.message : "加入复习队列失败，请稍后重试";
    }
  }

  /**
   * 关闭浮窗（v2.0.1 需求7a）：语义已改为**只隐藏**——SSE 继续生成、会话保留，
   * 重开直接恢复。保留函数名兼容既有调用方（AiDock/AiCapsule 由 A 组改接
   * hideWindow）。真中止只发生在 restart / reset（需求9）。
   * 降级态关闭时，调用方（组件）先把通知转给对话面板，再调这里。
   */
  function close(): void {
    hideWindow();
  }

  /** 清空本次会话的会话内状态（题目/作答/结果/通知），保留章节上下文。 */
  function clearSession(): void {
    questions.value = [];
    answers.value = [];
    currentIndex.value = 0;
    results.value = null;
    reviewAdded.value = [];
    error.value = null;
    notice.value = null;
    degradedReply.value = "";
    queuePosition.value = null;
    generatedCount.value = 0;
    isGenerating.value = false;
    sessionType.value = null;
    mode.value = "single";
    chapters.value = [];
    note.value = null;
    count.value = QUIZ_QUESTION_COUNT;
    total.value = QUIZ_QUESTION_COUNT;
    blueprint.value = null;
    blueprintError.value = null;
    // 换轮才换标识。留在 clearSession 而不是 submit 里，是为了让「同一轮重试」
    // 与「开新一轮」走两条不同的路径——前者不经过这里，标识得以保留。
    submissionId.value = null;
  }

  /**
   * 全量复位（模式切换 / 切书时由 ai store 调用，D8：清空上下文与状态机）。
   * 连章节与 slug 一起清——换书后旧章节没有意义。在途请求真 abort（需求9）。
   */
  function reset(): void {
    activeController?.abort();
    activeController = null;
    const slug = spaceSlug.value;
    const chap = chapter.value;
    if (slug && chap) {
      dropChapterCache(slug, chap);
    }
    // 需求9：切书/切模式放弃的是**全部**在途工作——脱离到缓存的活会话
    // （其它章节的 generating 流）也一并叫停并移除，不留永远转圈的假会话。
    for (const [key, cached] of [...sessionCache.entries()]) {
      if (cached.controller !== null) {
        cached.controller.abort();
        sessionCache.delete(key);
      }
    }
    clearSession();
    spaceSlug.value = null;
    chapter.value = null;
    mastery.value = null;
    status.value = "idle";
    visible.value = false;
  }

  return {
    status,
    spaceSlug,
    chapter,
    sessionType,
    mode,
    chapters,
    setMode,
    note,
    noteTitle,
    setNote,
    count,
    setCount,
    blueprint,
    blueprintLoading,
    blueprintError,
    loadBlueprint,
    roundScore,
    goTo,
    questions,
    answers,
    currentIndex,
    results,
    mastery,
    reviewAdded,
    queuePosition,
    generatedCount,
    isGenerating,
    error,
    notice,
    degradedReply,
    visible,
    total,
    pendingCount,
    allAnswered,
    progressLabel,
    open,
    showWindow,
    hideWindow,
    choose,
    restart,
    start,
    select,
    next,
    prev,
    submit,
    addReview,
    close,
    reset,
  };
});
