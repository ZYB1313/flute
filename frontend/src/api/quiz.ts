/**
 * 命题模式（E 组）的 API 层：出题 SSE + 作答提交 + 复习队列 + 掌握度看板。
 *
 * 传输层为什么和 `aiStream.ts` 同款（原生 fetch + getReader）
 * --------------------------------------------------------
 * 出题也是 A1 的 AI 入口：SSE 流式透传。axios 的整段缓冲会让「浮窗 loading」
 * 退化成一次性 JSON，还会撞 30s 超时。这里复用 aiStream 的**约定**（BASE_URL、
 * Bearer、`credentials: "include"`、ApiError/toApiError），不复用它的传输层——
 * 那一层为 chat 的事件类型写死了解析，抽出公共生成器会让两个契约互相牵动。
 *
 * 防泄题的边界在这里写清楚（E3）
 * ----------------------------
 * `correct_index` / `explain` **必须**到达前端内存：E4 要求零 token 本地判分，
 * 讲解又是「提交后才渲染」。所以网络层如实携带，防泄题的第二层（不进 DOM）
 * 是组件的纪律、第三层（提交后才展示）是 store 的状态机——这一层只保证
 * 「契约字段如实转交」，不做任何"加密"（总纲明说防误看不防审查元素）。
 */

import { apiGet, apiPost, ApiError, BASE_URL, friendlyHttpMessage } from "./client";
import { fetchSseWithRefresh } from "./aiStream";

/** 会话类型（D3：前端控件注入，模型不得追问）。 */
export type QuizSessionType = "diagnostic" | "specialized" | "review";

/** 会话类型的展示名（与压缩提示里的映射一致）。 */
export const SESSION_TYPE_LABELS: Record<QuizSessionType, string> = {
  diagnostic: "诊断测验",
  specialized: "专项训练",
  review: "复习回顾",
};

/** 测试模式（v1.7 需求6：综合测试多选章节）。 */
export type QuizMode = "single" | "comprehensive";

/** 一道题（wire 契约，E2 的六字段 + 综合模式章节）。 */
export interface QuizQuestion {
  stem: string;
  options: string[];
  correct_index: number;
  explain: string;
  concept_name: string;
  difficulty: "easy" | "medium" | "hard";
  /** v1.7 需求6：综合测试时题目归属章节；单章模式缺省。 */
  chapter?: string;
  /** V2.3.0：考察层次（概念辨析 / 知识应用 / 综合运用）。 */
  level?: QuizLevel;
  /** V2.3.0：组卷时本题分值，整卷 100 分。 */
  score?: number;
}

/** 考察层次。 */
export type QuizLevel = "understand" | "apply" | "integrate";

/** 考察层次的展示名（与后端 `quiz_paper.LEVEL_LABELS` 一致）。 */
export const QUIZ_LEVEL_LABELS: Record<QuizLevel, string> = {
  understand: "概念辨析",
  apply: "知识应用",
  integrate: "综合运用",
};

/** 试卷的一个分区。 */
export interface QuizSection {
  level: QuizLevel;
  label: string;
  count: number;
  score: number;
}

/** 组卷说明：选定笔记 → 重点知识点 → 题量（零模型调用，可随勾选实时重算）。 */
export interface QuizBlueprint {
  /** 本卷题数。 */
  count: number;
  /** 正文里一共识别到的重点数。 */
  found: number;
  /** 实际进入本卷的重点数。 */
  used: number;
  min: number;
  max: number;
  /** 题量规则原文。 */
  rule: string;
  sections: QuizSection[];
  chapters: { title: string; points: string[]; questions: number; missing: boolean }[];
}

/** 一条作答（提交落库；`is_correct` 不在契约里——服务端重算）。 */
export interface QuizAnswerPayload {
  question_index: number;
  stem: string;
  concept_name: string;
  difficulty: "easy" | "medium" | "hard";
  selected_index: number | null;
  correct_index: number;
  /** v1.7 需求6：综合测试按题章节落库。 */
  chapter?: string;
}

/** 章节掌握度（T34 的五档阈值在服务端算好）。 */
export interface MasteryChapter {
  chapter: string;
  attempts: number;
  correct: number;
  accuracy: number;
  level: "weak" | "fair" | "good" | "mastered";
}

/** 概念级状态（T33 的 🟢/🔴；1.2 T43 增 🟡 半掌握）。 */
export interface MasteryConcept {
  concept_name: string;
  chapter: string | null;
  attempts: number;
  correct: number;
  status: "mastered" | "half" | "weak";
  last_activity_at: string | null;
}

/** 看板聚合（C8 的数据形状）。 */
export interface MasterySummary {
  chapters: MasteryChapter[];
  concepts: MasteryConcept[];
  stats: {
    total_attempts: number;
    total_correct: number;
    accuracy: number | null;
    weak_concept_count: number;
    /** 1.2（T47）：半掌握概念数（🟡）。 */
    half_concept_count?: number;
    mastered_concept_count: number;
    weakest_chapter: string | null;
    strongest_chapter: string | null;
  };
  review_queue: Array<{
    concept_name: string;
    chapter: string | null;
    last_activity_at: string | null;
  }>;
}

/** 出题流事件（与后端 `api/v1/quiz.py` 的帧形状对应）。 */
export type QuizStreamEvent =
  | { type: "queued"; position: number | null }
  | { type: "question"; index: number; question: QuizQuestion }
  | { type: "plan"; total: number; sections: QuizSection[] }
  | { type: "notice"; text: string }
  | { type: "reset" }
  | { type: "questions"; questions: QuizQuestion[] }
  | { type: "degraded"; text: string }
  | { type: "delta"; text: string }
  | { type: "error"; text: string }
  | { type: "done" };

/** `streamQuiz` 的参数。 */
export interface StreamQuizParams {
  /** 当前这本书的 slug（走路径，H1）。 */
  slug: string;
  sessionType: QuizSessionType;
  /** 当前阅读章节（标题或路径；服务端从库里取该章正文）。 */
  chapter: string;
  /** v1.7 需求6：测试模式，默认 single。 */
  mode?: QuizMode;
  /** v1.7 需求6：综合测试多选章节（>=2）。 */
  chapters?: string[];
  /** V2.3.0：单章速测题量（1-12）；综合组卷的题量由重点数决定，不传。 */
  count?: number;
  /** V2.3.0：笔记路径，同名笔记时用它认准是哪一篇。 */
  chapterPath?: string;
  /** 取消信号：关闭浮窗即中断本次会话（E5）。 */
  signal?: AbortSignal;
}

/** 提交作答的响应：落库的记录 id + 刷新后的看板。 */
export interface SubmitResult {
  entry_ids: string[];
  mastery: MasterySummary;
}

/** SSE 帧分隔符。 */
const FRAME_DELIMITER = "\n\n";

/**
 * 发起一次出题请求，逐帧产出事件。
 *
 * 与 `streamChat` 一样不做重试——重试与否是 store 的职责。`questions` / `degraded`
 * 是本契约独有的事件；未知的 type 前向兼容地跳过。
 *
 * Args:
 *   params: slug、会话类型、章节与可选取消信号。
 *
 * Yields:
 *   AsyncGenerator<QuizStreamEvent>: 事件流。
 *
 * Throws:
 *   ApiError: 非 200 响应（如 A11 拒答的 503）或网络层失败。流内 error 帧不抛。
 */
export async function* streamQuiz(
  params: StreamQuizParams,
): AsyncGenerator<QuizStreamEvent> {
  // 401 先静默刷新并重放一次（与 chat/feynman 同一条链路）；网络失败归一 ApiError。
  const response = await fetchSseWithRefresh(
    `${BASE_URL}/ai/spaces/${encodeURIComponent(params.slug)}/quiz`,
    {
      method: "POST",
      credentials: "include",
      signal: params.signal,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_type: params.sessionType,
        chapter: params.chapter,
        mode: params.mode ?? "single",
        chapters: params.chapters ?? [],
        ...(params.count ? { count: params.count } : {}),
        ...(params.chapterPath ? { chapter_path: params.chapterPath } : {}),
      }),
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
      if (done) {
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      let index: number;
      while ((index = buffer.indexOf(FRAME_DELIMITER)) !== -1) {
        const frame = buffer.slice(0, index);
        buffer = buffer.slice(index + FRAME_DELIMITER.length);
        const event = parseFrame(frame);
        if (event !== null) {
          yield event;
        }
      }
    }
    buffer += decoder.decode();
    if (buffer.trim().length > 0) {
      const event = parseFrame(buffer);
      if (event !== null) {
        yield event;
      }
    }
  } finally {
    reader.releaseLock();
  }
}

/**
 * 解析一帧 SSE 文本。心跳、空行、坏 JSON、未知 type 一律返回 null。
 *
 * Args:
 *   frame: 一帧原文。
 *
 * Returns:
 *   QuizStreamEvent | null: 事件，或 null 表示忽略。
 */
function parseFrame(frame: string): QuizStreamEvent | null {
  const dataLines: string[] = [];
  for (const rawLine of frame.split("\n")) {
    const line = rawLine.trim();
    if (line === "" || line.startsWith(":")) {
      continue;
    }
    if (line.startsWith("data:")) {
      dataLines.push(line.slice("data:".length).trim());
    }
  }
  if (dataLines.length === 0) {
    return null;
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(dataLines.join("\n"));
  } catch {
    return null;
  }
  if (typeof parsed !== "object" || parsed === null) {
    return null;
  }
  const obj = parsed as Record<string, unknown>;
  switch (obj.type) {
    case "queued":
      return {
        type: "queued",
        position: typeof obj.position === "number" ? obj.position : null,
      };
    case "question":
      return {
        type: "question",
        index: typeof obj.index === "number" ? obj.index : 0,
        question: obj.question as QuizQuestion,
      };
    case "plan":
      return {
        type: "plan",
        total: typeof obj.total === "number" ? obj.total : 0,
        sections: Array.isArray(obj.sections) ? (obj.sections as QuizSection[]) : [],
      };
    case "notice":
      return { type: "notice", text: typeof obj.text === "string" ? obj.text : "" };
    case "reset":
      return { type: "reset" };
    case "questions":
      return {
        type: "questions",
        questions: Array.isArray(obj.questions) ? (obj.questions as QuizQuestion[]) : [],
      };
    case "degraded":
      return { type: "degraded", text: typeof obj.text === "string" ? obj.text : "" };
    case "delta":
      return { type: "delta", text: typeof obj.text === "string" ? obj.text : "" };
    case "error":
      return { type: "error", text: typeof obj.text === "string" ? obj.text : "出题中断，请重试" };
    case "done":
      return { type: "done" };
    default:
      return null;
  }
}

/**
 * 取组卷说明：选定笔记会出几题、为什么。不调模型、不计 AI 次数。
 *
 * Args:
 *   slug: 书的 slug。
 *   body: 选定笔记、会话类型与可选的路径（单篇消歧）。
 *
 * Returns:
 *   Promise<QuizBlueprint>: 题量、重点清单、分区与规则。
 */
export function fetchQuizBlueprint(
  slug: string,
  body: { chapters: string[]; session_type?: QuizSessionType; chapter_path?: string },
): Promise<QuizBlueprint> {
  return apiPost<QuizBlueprint>(`/ai/spaces/${encodeURIComponent(slug)}/quiz/blueprint`, body);
}

/**
 * 为一轮作答生成提交标识。
 *
 * **一轮一个，重试复用同一个**——这是幂等生效的前提。每次重试都新生成一个，
 * 等于没有标识：后端会认为是新的一轮，照样重复落库。
 *
 * Returns:
 *   string: 随机标识；crypto 不可用时退回时间戳+随机数（仍然唯一，只是不保证密码学强度，
 *   而这里要的是唯一性不是不可预测性）。
 */
export function newSubmissionId(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === "function") return c.randomUUID();
  return `q-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

/**
 * 提交一轮作答（E4）。后端会重算对错并返回刷新后的看板。
 *
 * Args:
 *   slug: 书的 slug。
 *   body: 章节、会话类型与本轮全部作答；`submission_id` 由 {@link newSubmissionId} 生成，
 *     **重试时必须原样复用**，后端据此去重，不会把同一轮写两遍。
 *
 * Returns:
 *   Promise<SubmitResult>: entry ids + 看板。
 */
export function submitQuizAttempt(
  slug: string,
  body: {
    chapter: string;
    session_type: QuizSessionType;
    answers: QuizAnswerPayload[];
    submission_id?: string;
  },
): Promise<SubmitResult> {
  return apiPost<SubmitResult>(`/learning/spaces/${encodeURIComponent(slug)}/quiz/submit`, body);
}

/**
 * 答错题一键加入复习队列（E5）：写一条 weakness 记录。
 *
 * Args:
 *   slug: 书的 slug。
 *   body: 概念名与可空章节。
 *
 * Returns:
 *   Promise<{ entry_id: string; mastery: MasterySummary }>: 新记录 id + 看板。
 */
export function addToReviewQueue(
  slug: string,
  body: { concept_name: string; chapter?: string | null },
): Promise<{ entry_id: string; mastery: MasterySummary }> {
  return apiPost(`/learning/spaces/${encodeURIComponent(slug)}/review-queue`, body);
}

/**
 * 拉取当前掌握度看板（C8）。
 *
 * Args:
 *   slug: 书的 slug。
 *
 * Returns:
 *   Promise<MasterySummary>: 聚合结果。
 */
export function fetchMastery(slug: string): Promise<MasterySummary> {
  return apiGet<MasterySummary>(`/learning/spaces/${encodeURIComponent(slug)}/mastery`);
}

/**
 * 从非 SSE 响应体构造 ApiError（复用 aiStream 的容错顺序）。
 *
 * Args:
 *   response: 非 2xx 或 content-type 不是 event-stream 的响应。
 *
 * Returns:
 *   Promise<ApiError>: 带 code、message、traceId 的错误。
 */
async function errorFromResponse(response: Response): Promise<ApiError> {
  let code = response.status * 100;
  let msg = friendlyHttpMessage(response.status);
  let traceId: string | null = null;
  try {
    const body = (await response.json()) as {
      code?: number;
      msg?: string;
      trace_id?: string;
    };
    if (typeof body.code === "number") {
      code = body.code;
    }
    if (typeof body.msg === "string" && body.msg) {
      msg = body.msg;
    }
    if (typeof body.trace_id === "string") {
      traceId = body.trace_id;
    }
  } catch {
    traceId = response.headers.get("x-request-id");
  }
  return new ApiError(msg, code, traceId, response.status);
}
