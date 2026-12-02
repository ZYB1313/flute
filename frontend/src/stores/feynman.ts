/**
 * 费曼模式状态机（D8：与对话/命题三套完全独立的状态机）。
 *
 * 六个状态
 * --------
 * `idle`（未打开）→ `setup`（选章节/熟练度/题数，D3 控件注入）→ `streaming`
 * （本轮 SSE 在跑）→ `awaiting`（**本轮已结束，等用户讲述**）→ `closed`（收尾
 * 清单已落库）；`closing_failed`（D7 解析失败，保留原文可重试）；`error`（人话错误）。
 *
 * A10 按轮开关流：这个 store 的核心不变量
 * --------------------------------------
 * **一次 `runTurn` = 一条 SSE = 一轮**。流结束即 `awaiting`，此时 `inFlight`
 * 必为 false —— 用户思考、打字的几十秒里没有任何请求开着，通道槽已由网关的
 * `finally` 释放。用户提交讲述时才 `runTurn` 重新抢槽。
 *
 * 这不是「记得关流」的纪律，而是结构上没有别的写法：没有任何函数会让流跨轮存活，
 * `activeController` 在每轮收尾处一律置 null。所以「一条长连接霸占槽位」在这个
 * store 里写不出来。
 *
 * 为什么 history 由前端重放
 * ------------------------
 * 服务端不保存轮次会话对象（无状态、可水平扩容），每次请求把此前对话带上，
 * C5 的「只留最近 6 轮」由后端裁剪。副作用是 D8「切换模式清空上下文」变成一次
 * 本地 reset —— 不需要通知服务端销毁会话。
 */

import { defineStore } from "pinia";
import { computed, ref } from "vue";

import { ApiError } from "@/api/client";
import { isWeakNetwork } from "@/composables/useNetworkQuality";
import { isExercisePage } from "@/utils/metaPage";
import {
  DEFAULT_GUIDE,
  DEFAULT_PERSONA,
  DEFAULT_QUESTIONS,
  MAX_QUESTIONS,
  MIN_QUESTIONS,
  streamFeynmanTurn,
  type FeynmanGuide,
  type FeynmanLevel,
  type FeynmanPersona,
  type WeaknessItem,
} from "@/api/feynman";

/** 费曼状态机的七个状态。 */
export type FeynmanStatus =
  | "idle"
  | "setup"
  | "streaming"
  | "awaiting"
  | "closed"
  | "closing_failed"
  | "error";

/** 一条重放消息（服务端按 C5 裁剪到最近 6 轮）。 */
export interface FeynmanMessage {
  role: string;
  content: string;
}

/**
 * 1.2.1 任务六：关闭边栏时保留的「最近一轮」快照。
 *
 * 仅保留最近一轮（单槽覆盖）：关闭再打开，上一轮以可展开抽屉呈现，
 * 展开后问答记录与收尾清单完整。开新轮（start）即清——抽屉是「上一轮」，
 * 不是历史档案。
 */
export interface FeynmanRoundSnapshot {
  slug: string;
  chapter: string;
  history: FeynmanMessage[];
  assistantText: string;
  weaknesses: WeaknessItem[];
  passed: string[];
  turnIndex: number;
  questionCount: number;
}

/** 讲解草稿的存储键（K1）。与 ai store 的草稿分开，两种模式的输入互不覆盖。 */
const DRAFT_KEY = "kbsite.feynman.draft";

/**
 * 读取上次留下的讲解草稿。
 *
 * Returns:
 *   string: 草稿内容；存储不可用或没有草稿时返回空串。
 */
function readDraft(): string {
  try {
    return localStorage.getItem(DRAFT_KEY) ?? "";
  } catch {
    return "";
  }
}

export const useFeynmanStore = defineStore("feynman", () => {
  const status = ref<FeynmanStatus>("idle");
  const spaceSlug = ref<string | null>(null);
  /** 章节：默认当前阅读章节（假设①）。 */
  const chapter = ref<string>("");
  /** 熟练度：默认入门（假设③，原文要求必须明确，此处补默认以免开流阻塞）。 */
  const level = ref<FeynmanLevel>("beginner");
  /** 1.2（F63）：AI 性格，setup 下拉选定，整轮不变；默认好奇的学生。 */
  const persona = ref<FeynmanPersona>(DEFAULT_PERSONA);
  /** 1.2.1 任务四：引导档位，setup 选定整轮不变；默认备考复习。 */
  const guide = ref<FeynmanGuide>(DEFAULT_GUIDE);
  /** v1.7 需求6：测试模式（single 默认；comprehensive 多选章节）。 */
  const mode = ref<"single" | "comprehensive">("single");
  /** v1.7 需求6：综合测试多选章节（仅限正文）。 */
  const chapters = ref<string[]>([]);
  const questionCount = ref<number>(DEFAULT_QUESTIONS);
  /** 已完成的轮次下标（0 起；下一次请求用它）。 */
  const turnIndex = ref<number>(0);
  /** 本轮会话 id：整轮不变，供落库与追溯（D1 的 prompt 哈希挂在同一轮上）。 */
  const roundId = ref<string>("");
  /** 当前轮的助手正文（提问或讲解）。 */
  const assistantText = ref<string>("");
  /** 重放历史。 */
  const history = ref<FeynmanMessage[]>([]);
  /** 收尾清单（D7 四字段）。 */
  const weaknesses = ref<WeaknessItem[]>([]);
  /** 1.2（F73）：本轮判正确且复测守住的概念名（全对时清单为空、此处列全部）。 */
  const passed = ref<string[]>([]);
  /** 收尾解析失败时保留的原文（禁止静默丢弃）。 */
  const closingRawText = ref<string>("");
  const queuePosition = ref<number | null>(null);
  const error = ref<string | null>(null);
  /** 本轮是否有请求在途。A10 的可观测指标：awaiting 态必为 false。 */
  const inFlight = ref<boolean>(false);
  /** 本轮是否走了一次性渲染（K5 弱网降级）。 */
  const degradedRender = ref<boolean>(false);
  /**
   * 用户讲解草稿（K1：刷新、断连后不丢）。
   *
   * 改造前这份草稿只活在 FeynmanPanel 的组件内 ref 里，切文档或刷新就没了 ——
   * 而费曼一轮讲解可能写几百字，丢掉的代价远大于普通问答的一句话。
   * 移到 store 并持久化，与 ai store 的草稿同一套纪律。
   */
  const draft = ref<string>(readDraft());

  /** 1.2.1 任务六：最近一轮快照（关闭边栏不丢对话，仅留最近一轮）。 */
  const lastRound = ref<FeynmanRoundSnapshot | null>(null);

  let activeController: AbortController | null = null;

  /**
   * 写入讲解草稿并持久化。
   *
   * Args:
   *   value: 新草稿内容。
   */
  function setDraft(value: string): void {
    draft.value = value;
    try {
      localStorage.setItem(DRAFT_KEY, value);
    } catch {
      // 存储不可用时内存值仍生效，不影响本轮提交。
    }
  }

  /** 收尾解析是否失败（组件据此显示重试按钮）。 */
  const closingFailed = computed(() => status.value === "closing_failed");

  /** 进度文案（K3 的「第 N/M 题」；1 起，越界夹住）。 */
  const progressLabel = computed(
    () => `第 ${Math.min(turnIndex.value + 1, questionCount.value)}/${questionCount.value} 题`,
  );

  /** 是否已到最后一题（组件据此把「提交」换成「生成收尾清单」）。 */
  const isLastTurn = computed(() => turnIndex.value >= questionCount.value - 1);

  /**
   * 生成一个轮次 id。
   *
   * 用 crypto.randomUUID（浏览器原生，非安全上下文下退回时间戳+随机数）——
   * 这个 id 只是会话关联键，不是凭据，不需要密码学强度的唯一性保证。
   *
   * Returns:
   *   string: 轮次 id。
   */
  function newRoundId(): string {
    const cryptoRef = globalThis.crypto;
    if (cryptoRef && typeof cryptoRef.randomUUID === "function") {
      return cryptoRef.randomUUID();
    }
    return `r-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  }

  /**
   * 打开费曼面板：进入参数设置态，**不发请求**（D3）。
   *
   * Args:
   *   slug: 当前书的 slug。
   *   currentChapter: 当前阅读章节，作为默认值。
   */
  function open(slug: string, currentChapter: string): void {
    spaceSlug.value = slug;
    chapter.value = currentChapter;
    level.value = "beginner";
    persona.value = DEFAULT_PERSONA;
    guide.value = DEFAULT_GUIDE;
    questionCount.value = DEFAULT_QUESTIONS;
    clearRound();
    status.value = "setup";
  }

  /**
   * 设置熟练度。
   *
   * Args:
   *   next: 三档之一。
   */
  function setLevel(next: FeynmanLevel): void {
    level.value = next;
  }

  /**
   * 设置 AI 性格（1.2 F63）。只在 setup 态可改；开轮后整轮保持。
   *
   * Args:
   *   next: 两档之一。
   */
  function setPersona(next: FeynmanPersona): void {
    persona.value = next;
  }

  /**
   * 设置引导档位（1.2.1 任务四）。只在 setup 态可改；开轮后整轮保持。
   *
   * Args:
   *   next: 两档之一。
   */
  function setGuide(next: FeynmanGuide): void {
    guide.value = next;
  }

  /**
   * 设置题数并夹到 3–10（假设④）。
   *
   * Args:
   *   next: 期望题数。
   */
  function setQuestionCount(next: number): void {
    if (!Number.isFinite(next)) {
      return;
    }
    questionCount.value = Math.min(MAX_QUESTIONS, Math.max(MIN_QUESTIONS, Math.round(next)));
  }

  /**
   * 设置章节。
   *
   * Args:
   *   next: 章节名。
   */
  function setChapter(next: string): void {
    chapter.value = next;
  }

  /** v1.7 需求6：切换测试模式（综合测试需多选章节）。 */
  function setMode(m: "single" | "comprehensive", chs: string[] = []): void {
    mode.value = m;
    chapters.value = chs;
    if (m === "comprehensive" && chs.length > 0) {
      chapter.value = chs[0];
    }
  }

  /** 开轮：出第一题。参数不全则不发请求。 */
  async function start(): Promise<void> {
    if (status.value !== "setup" || !spaceSlug.value || chapter.value.trim() === "") {
      return;
    }
    if (mode.value === "comprehensive" && chapters.value.length < 2) {
      error.value = "综合测试至少选择 2 个章节";
      return;
    }
    // 1.2.1 任务二：习题章节不可讲解（自定义输入绕过下拉禁选时的第二道闸）。
    const targets = mode.value === "comprehensive" ? chapters.value : [chapter.value];
    const exercise = targets.find((t) => isExercisePage(t, ""));
    if (exercise) {
      error.value = `「${exercise}」是习题章节，不能用于费曼讲解；请选择正文笔记章节`;
      return;
    }
    roundId.value = newRoundId();
    turnIndex.value = 0;
    history.value = [];
    // 1.2.1 任务六：开新轮即清「上一轮」抽屉（它只属于上一轮）。
    lastRound.value = null;
    await runTurn("", false);
  }

  /**
   * 提交本轮讲述：重新抢槽跑下一轮（A10）。
   *
   * Args:
   *   text: 用户用自己的话给出的回答。
   */
  async function submitAnswer(text: string): Promise<void> {
    if (status.value !== "awaiting" || text.trim() === "") {
      return;
    }
    history.value = [...history.value, { role: "user", content: text }];
    turnIndex.value += 1;
    await runTurn(text, false);
  }

  /**
   * 请求收尾清单（D7）。仍是独立一轮请求，不占用思考期。
   *
   * 1.1（N09）：只在最后一题讲述提交后允许收尾。中途收尾时上下文只有部分
   * 问答，模型会产出失真甚至空的清单；状态机层与按钮禁用各把一道闸。
   * `closing_failed` 的重试不受此限（那时本轮已走完）。
   */
  async function requestClosing(): Promise<void> {
    if (status.value !== "awaiting" && status.value !== "closing_failed") {
      return;
    }
    if (status.value === "awaiting" && !isLastTurn.value) {
      return;
    }
    await runTurn("", true);
  }

  /** 收尾解析失败后的重试（D7：禁止静默丢弃，用户可再试一次）。 */
  async function retryClosing(): Promise<void> {
    if (status.value !== "closing_failed") {
      return;
    }
    await runTurn("", true);
  }

  /**
   * 跑**一轮**并结束流（A10 的唯一落点）。
   *
   * 连接层失败静默重试一次（A9：尚未向用户展示任何内容）；业务拒答与流内
   * error 帧是终态，不重试。无论走哪条路径，收尾处一律释放控制器并把
   * `inFlight` 置 false —— 这是「思考期在途数回落到 0」的结构保证。
   *
   * Args:
   *   userText: 本轮用户输入（开轮与收尾为空串）。
   *   closing: 是否请求收尾清单。
   */
  async function runTurn(userText: string, closing: boolean): Promise<void> {
    const slug = spaceSlug.value;
    if (!slug) {
      return;
    }

    status.value = "streaming";
    error.value = null;
    queuePosition.value = null;
    assistantText.value = "";
    closingRawText.value = "";
    inFlight.value = true;

    // K5：弱网下整轮缓冲、一次性上屏（理由同 ai store，见其注释）。
    // A10 不受影响：无论缓冲与否，本轮结束后都释放控制器与在途计数。
    let buffered = isWeakNetwork();
    degradedRender.value = buffered;

    let attempt = 0;
    let terminalError: string | null = null;
    // 终态用局部旗标而非比较 status.value：TS 的控制流分析会把赋值后的读取
    // 收窄成字面量类型，跨 await 边界看不出副作用（quiz store 同款处置）。
    let gotClosing = false;
    let closingBad = false;
    let sawAnyText = false;
    const controller = new AbortController();
    activeController = controller;
    const sentHistory = [...history.value];
    const sentTurn = turnIndex.value;

    while (attempt < 2) {
      let streamError: unknown = null;
      let sawErrorFrame = false;
      let text = "";
      try {
        for await (const event of streamFeynmanTurn({
          slug,
          chapter: chapter.value,
          level: level.value,
          questionCount: questionCount.value,
          turnIndex: sentTurn,
          userText,
          history: sentHistory,
          closing,
          roundId: roundId.value,
          persona: persona.value,
          guide: guide.value,
          mode: mode.value,
          chapters: chapters.value,
          signal: controller.signal,
        })) {
          if (controller.signal.aborted) {
            break;
          }
          if (event.type === "delta") {
            text += event.text;
            if (!buffered) {
              assistantText.value = text;
            }
            sawAnyText = true;
            continue;
          }
          if (event.type === "queued") {
            queuePosition.value = event.position;
            continue;
          }
          if (event.type === "weaknesses") {
            weaknesses.value = event.weaknesses;
            passed.value = event.passed;
            gotClosing = true;
            continue;
          }
          if (event.type === "closing_failed") {
            closingRawText.value = event.text;
            closingBad = true;
            continue;
          }
          if (event.type === "error") {
            sawErrorFrame = true;
            terminalError = event.text;
            break;
          }
          // done：本轮自然结束。既没正文也没清单属异常静默流。
          if (event.type === "done" && !sawAnyText && !gotClosing && !closingBad) {
            terminalError = "本轮没有产出内容，请稍后重试";
            break;
          }
        }
      } catch (err) {
        streamError = err;
      }

      // 缓冲模式：本次尝试读到的正文在此统一落地。放在这里而不是各分支里，
      // 保证「正常结束 / 流内 error / 收尾清单」三条路径都不会丢掉已收到的字。
      if (buffered && text) {
        assistantText.value = text;
      }

      if (controller.signal.aborted) {
        break;
      }
      if (gotClosing || closingBad || sawErrorFrame) {
        break;
      }
      if (streamError !== null) {
        const business = streamError instanceof ApiError && streamError.code !== -1;
        if (business) {
          terminalError = (streamError as ApiError).message;
          break;
        }
        attempt += 1;
        if (attempt < 2) {
          // K5：这条连接已经证明不稳，重发改用缓冲渲染。
          buffered = true;
          degradedRender.value = true;
          continue; // 连接层失败：静默重试一次（A9）。
        }
        terminalError = "本轮中断，请重试";
        break;
      }
      if (sawAnyText) {
        break;
      }
      if (terminalError === null) {
        terminalError = "本轮没有产出内容，请稍后重试";
      }
      break;
    }

    const cancelled = controller.signal.aborted;
    // A10：无论成功失败，本轮的流到此为止 —— 控制器释放、在途归零。
    activeController = null;
    inFlight.value = false;
    queuePosition.value = null;

    if (cancelled) {
      // 用户主动关闭：close() 已复位状态，这里绝不改写成 error。
      return;
    }
    if (gotClosing) {
      status.value = "closed";
      return;
    }
    if (closingBad) {
      status.value = "closing_failed";
      return;
    }
    if (terminalError !== null) {
      status.value = "error";
      error.value = terminalError;
      return;
    }
    // 拿到正文：把助手这一轮也记进 history，然后等用户讲述（A10 的思考期）。
    if (assistantText.value.trim() !== "") {
      history.value = [...history.value, { role: "assistant", content: assistantText.value }];
    }
    // 本轮讲解已成功送达，草稿使命完成。留到下一题会让用户对着上一题的
    // 文字发愣，也违反「草稿是未提交内容」的语义。
    setDraft("");
    status.value = "awaiting";
  }

  /** 关闭面板：真中止在途请求 + 清空本轮（不动 ai store 的输入草稿）。 */
  function close(): void {
    // 1.2.1 任务六：有实质内容的一轮在关闭前留快照（单槽覆盖=仅最近一轮）。
    // 空轮（setup 刚打开就关）不留，避免抽屉里出现空壳。
    const hasContent =
      history.value.length > 0 ||
      assistantText.value.trim() !== "" ||
      weaknesses.value.length > 0;
    if (hasContent && spaceSlug.value) {
      lastRound.value = {
        slug: spaceSlug.value,
        chapter: chapter.value,
        history: [...history.value],
        assistantText: assistantText.value,
        weaknesses: [...weaknesses.value],
        passed: [...passed.value],
        turnIndex: turnIndex.value,
        questionCount: questionCount.value,
      };
    }
    activeController?.abort();
    activeController = null;
    inFlight.value = false;
    clearRound();
    status.value = "idle";
  }

  /** 清空轮次内状态（保留 slug 与参数，供 close 复用）。 */
  function clearRound(): void {
    turnIndex.value = 0;
    roundId.value = "";
    assistantText.value = "";
    history.value = [];
    weaknesses.value = [];
    passed.value = [];
    closingRawText.value = "";
    queuePosition.value = null;
    error.value = null;
    degradedRender.value = false;
  }

  /**
   * 全量复位（D8：模式切换 / 切书时由 ai store 调用）。
   *
   * 连 slug 与参数一起清 —— 换书后旧章节没有意义，留着会串味。
   */
  function reset(): void {
    activeController?.abort();
    activeController = null;
    inFlight.value = false;
    clearRound();
    lastRound.value = null;
    spaceSlug.value = null;
    chapter.value = "";
    level.value = "beginner";
    persona.value = DEFAULT_PERSONA;
    guide.value = DEFAULT_GUIDE;
    mode.value = "single";
    chapters.value = [];
    questionCount.value = DEFAULT_QUESTIONS;
    status.value = "idle";
  }

  return {
    status,
    spaceSlug,
    chapter,
    level,
    persona,
    guide,
    setGuide,
    mode,
    chapters,
    setMode,
    questionCount,
    turnIndex,
    roundId,
    assistantText,
    history,
    weaknesses,
    passed,
    closingRawText,
    queuePosition,
    error,
    inFlight,
    degradedRender,
    draft,
    setDraft,
    lastRound,
    closingFailed,
    progressLabel,
    isLastTurn,
    open,
    setLevel,
    setPersona,
    setQuestionCount,
    setChapter,
    start,
    submitAnswer,
    requestClosing,
    retryClosing,
    close,
    reset,
  };
});
