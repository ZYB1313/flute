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
 * 关闭浮窗（E5 + v1.6 需求1）= close()：真 abort 在途请求（不烧通道槽，A5/A10）；
 * 终态会话按「书+章节+模式」写入内存缓存后隐藏，重开同章节同模式直接恢复、
 * 不重新命题；「重新命题」按钮（restart）清缓存回前置条。**不动** ai store 的
 * 输入与草稿（K1 的输入不丢由 ai store 自己管）。
 */

import { defineStore } from "pinia";
import { computed, ref } from "vue";

import { ApiError } from "@/api/client";
import {
  addToReviewQueue,
  newSubmissionId,
  streamQuiz,
  submitQuizAttempt,
  type MasterySummary,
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

/** 每轮固定 4 题（E1/E2）。 */
export const QUIZ_QUESTION_COUNT = 4;

/** v1.6 需求1：关闭浮窗不丢会话——按「书+章节+模式」缓存，重开同模式不重新命题。 */
interface CachedQuizSession {
  slug: string;
  chapter: string;
  type: QuizSessionType;
  mode: QuizMode;
  chapters: string[];
  status: QuizStatus;
  questions: QuizQuestion[];
  answers: (number | null)[];
  currentIndex: number;
  results: JudgedAnswer[] | null;
  submissionId: string | null;
  reviewAdded: number[];
  notice: string | null;
  degradedReply: string;
  error: string | null;
  mastery: MasterySummary | null;
}

/** 可恢复的终态（generating/choosing 不缓存：在途请求关闭即真中断）。 */
const RESTORABLE_STATUSES: QuizStatus[] = ["active", "submitted", "degraded", "error"];

const sessionCache = new Map<string, CachedQuizSession>();

function cacheKey(
  slug: string,
  chapter: string,
  type: QuizSessionType,
  mode: QuizMode = "single",
  chapters: string[] = [],
): string {
  // v1.7 需求6：综合模式键含排序章节——乱序多选命中同一会话。
  const comp = mode === "comprehensive" ? `::comp::${[...chapters].sort().join("|")}` : "";
  return `${slug}::${chapter}::${type}${comp}`;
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

  let activeController: AbortController | null = null;

  /** 全部 4 题都已作答（提交按钮的开关，E1）。 */
  const allAnswered = computed(
    () => answers.value.filter((a) => a !== null).length === QUIZ_QUESTION_COUNT,
  );

  /** E5 的「第 N/4 题」展示文案（1 起）。 */
  const progressLabel = computed(
    () => `第 ${Math.min(currentIndex.value + 1, QUIZ_QUESTION_COUNT)}/${QUIZ_QUESTION_COUNT} 题`,
  );

  /** 把当前会话写入缓存（关闭浮窗时调用；仅终态可恢复）。 */
  function saveToCache(): void {
    const slug = spaceSlug.value;
    const chap = chapter.value;
    const type = sessionType.value;
    if (!slug || !chap || !type || !RESTORABLE_STATUSES.includes(status.value)) {
      return;
    }
    sessionCache.set(cacheKey(slug, chap, type, mode.value, chapters.value), {
      slug,
      chapter: chap,
      type,
      mode: mode.value,
      chapters: chapters.value,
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
    });
  }

  /** 从缓存恢复某模式的历史会话；返回是否恢复成功。 */
  function restoreFromCache(
    slug: string,
    chap: string,
    type: QuizSessionType,
    m: QuizMode = "single",
    chs: string[] = [],
  ): boolean {
    const cached = sessionCache.get(cacheKey(slug, chap, type, m, chs));
    if (!cached) {
      return false;
    }
    spaceSlug.value = cached.slug;
    chapter.value = cached.chapter;
    sessionType.value = cached.type;
    mode.value = cached.mode;
    chapters.value = cached.chapters;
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
    generatedCount.value = cached.questions.length;
    isGenerating.value = false; // 缓存的都是终态会话，没有在途命制。
    status.value = cached.status;
    return true;
  }

  /**
   * 打开浮窗：进入会话类型选择（D3 的前置条）；若该章节已有缓存会话则直接恢复，
   * 不重新命题（v1.6 需求1）。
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
    if (preferredType && restoreFromCache(slug, currentChapter, preferredType, m, chs)) {
      return;
    }
    spaceSlug.value = slug;
    chapter.value = currentChapter;
    mode.value = m;
    chapters.value = chs;
    sessionType.value = preferredType ?? null;
    status.value = "choosing";
    if (!preferredType) {
      // 无指定模式时，恢复该章节最近一次会话的模式与进度。
      for (const cached of sessionCache.values()) {
        if (cached.slug === slug && cached.chapter === currentChapter) {
          restoreFromCache(slug, currentChapter, cached.type, cached.mode, cached.chapters);
          return;
        }
      }
    }
  }

  /** v1.7 需求6：前置条切换测试模式（综合测试需多选章节）。 */
  function setMode(m: QuizMode, chs: string[] = []): void {
    mode.value = m;
    chapters.value = chs;
  }

  /** v1.6：用户主动「重新命题」——清掉该章节全部缓存并回到前置条。 */
  function restart(): void {
    const slug = spaceSlug.value;
    const chap = chapter.value;
    if (slug && chap) {
      for (const key of [...sessionCache.keys()]) {
        if (key.startsWith(`${slug}::${chap}::`)) {
          sessionCache.delete(key);
        }
      }
    }
    activeController?.abort();
    activeController = null;
    const keepMode = mode.value;
    const keepChapters = chapters.value;
    clearSession();
    mode.value = keepMode;
    chapters.value = keepChapters;
    generatedCount.value = 0;
    status.value = "choosing";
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
    const targets = mode.value === "comprehensive" ? chapters.value : [currentChapter];
    const exercise = targets.find((t) => isExercisePage(t, ""));
    if (exercise) {
      error.value = `「${exercise}」是习题章节，不能用于命题；请选择正文笔记章节`;
      return;
    }

    status.value = "generating";
    error.value = null;
    queuePosition.value = null;
    generatedCount.value = 0;
    isGenerating.value = false;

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

    while (attempt < 2) {
      let streamError: unknown = null;
      let sawErrorFrame = false;
      try {
        for await (const event of streamQuiz({
          slug,
          sessionType: type,
          chapter: currentChapter,
          mode: mode.value,
          chapters: chapters.value,
          signal: controller.signal,
        })) {
          if (controller.signal.aborted) {
            break;
          }
          if (event.type === "question") {
            // 逐题展示：每校验通过一题立即上屏（第 1 题即进入 active），
            // 不等收齐全部题目；进度计数保留（「正在命制第 xx 题」）。
            appendQuestion(event.question);
            generatedCount.value = Math.min(event.index, QUIZ_QUESTION_COUNT);
            continue;
          }
          if (event.type === "reset") {
            // 上游整轮重试：清掉已展示的题目回到出题中，等新的逐题帧。
            questions.value = [];
            answers.value = [];
            currentIndex.value = 0;
            generatedCount.value = 0;
            isGenerating.value = false;
            status.value = "generating";
            continue;
          }
          if (event.type === "questions") {
            if (questions.value.length > 0) {
              // 已逐题上屏：终帧只补齐答案数组并宣告命制结束，
              // 绝不重置 currentIndex / 已作答（用户可能已经答到第 3 题）。
              answers.value = questions.value.map((_, i) => answers.value[i] ?? null);
              isGenerating.value = false;
            } else {
              acceptQuestions(event.questions);
            }
            gotQuestions = true;
            break;
          }
          if (event.type === "degraded") {
            notice.value = event.text;
            degradedReply.value = "";
            degraded = true;
            status.value = "degraded";
            continue;
          }
          if (event.type === "delta") {
            if (degraded) {
              degradedReply.value += event.text;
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
            queuePosition.value = event.position;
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
              notice.value = "本次改为普通讲解";
              degradedReply.value = said;
              degraded = true;
              status.value = "degraded";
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
        break; // 关闭浮窗：按取消处理，close() 已复位状态，下面的收尾不再覆盖。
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
          notice.value = "本次改为普通讲解";
          degradedReply.value = said;
          degraded = true;
          status.value = "degraded";
        } else {
          terminalError = "本次没有出成题，请稍后重试";
        }
      }
      break;
    }

    const cancelled = controller.signal.aborted;
    activeController = null;
    queuePosition.value = null;
    isGenerating.value = false;

    if (cancelled) {
      // E5：关闭浮窗即中断。close() 已经把状态复位成 idle —— 这里绝不能把
      // 「用户主动取消」改写成 error（与 ai store 取消路径同一纪律）。
      return;
    }
    if (gotQuestions || degraded) {
      return;
    }
    status.value = "error";
    error.value = terminalError ?? "出题失败，请稍后重试";
  }

  /**
   * 接收校验通过的题目：切到 active 态并初始化作答数组。
   *
   * Args:
   *   payload: 后端校验后的题目（恰好 4 题；防御性裁剪到 4）。
   */
  function acceptQuestions(payload: QuizQuestion[]): void {
    questions.value = payload.slice(0, QUIZ_QUESTION_COUNT);
    answers.value = questions.value.map(() => null);
    currentIndex.value = 0;
    results.value = null;
    reviewAdded.value = [];
    isGenerating.value = false;
    status.value = "active";
  }

  /**
   * 逐题追加（边收边答）：question 帧到达即上屏。
   *
   * 第 1 题就把状态机切到 active，后续帧只追加题目与未答槽位，不动
   * currentIndex 与已作答——用户可能正在答前面的题。超出 4 题的帧防御性忽略。
   *
   * Args:
   *   question: 后端校验通过的单个题目。
   */
  function appendQuestion(question: QuizQuestion): void {
    if (questions.value.length >= QUIZ_QUESTION_COUNT) {
      return;
    }
    questions.value = [...questions.value, question];
    answers.value = [...answers.value, null];
    isGenerating.value = true;
    if (status.value === "generating") {
      status.value = "active";
    }
  }

  /**
   * 点选当前题的一个选项（E1：点选即高亮）。
   *
   * Args:
   *   optionIndex: 选项下标。
   */
  function select(optionIndex: number): void {
    if (status.value !== "active") {
      return;
    }
    answers.value[currentIndex.value] = optionIndex;
  }

  /** 下一题（E5 的题号进度推进；越界即停）。 */
  function next(): void {
    if (currentIndex.value < QUIZ_QUESTION_COUNT - 1) {
      currentIndex.value += 1;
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
        chapter: chapter.value ?? "",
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
        chapter: chapter.value,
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
   * 关闭浮窗（E5 + v1.6 需求1）：真中止在途请求；**终态会话写入缓存**后隐藏，
   * 重开同章节同模式直接恢复、不重新命题。不动 ai store 的输入。
   * 降级态关闭时，调用方（组件）先把通知转给对话面板，再调这里。
   */
  function close(): void {
    activeController?.abort();
    activeController = null;
    saveToCache();
    clearSession();
    status.value = "idle";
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
    // 换轮才换标识。留在 clearSession 而不是 submit 里，是为了让「同一轮重试」
    // 与「开新一轮」走两条不同的路径——前者不经过这里，标识得以保留。
    submissionId.value = null;
  }

  /**
   * 全量复位（模式切换 / 切书时由 ai store 调用，D8：清空上下文与状态机）。
   * 连章节与 slug 一起清——换书后旧章节没有意义。
   */
  function reset(): void {
    activeController?.abort();
    activeController = null;
    const slug = spaceSlug.value;
    const chap = chapter.value;
    if (slug && chap) {
      for (const key of [...sessionCache.keys()]) {
        if (key.startsWith(`${slug}::${chap}::`)) {
          sessionCache.delete(key);
        }
      }
    }
    clearSession();
    spaceSlug.value = null;
    chapter.value = null;
    mastery.value = null;
    status.value = "idle";
  }

  return {
    status,
    spaceSlug,
    chapter,
    sessionType,
    mode,
    chapters,
    setMode,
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
    allAnswered,
    progressLabel,
    open,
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
