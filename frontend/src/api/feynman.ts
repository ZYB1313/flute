/**
 * 费曼模式（D 组）的 API 层：**每轮一条 SSE**（A10）+ 学习数据面。
 *
 * 与命题 API 的根本差别：一个请求 = 一轮
 * ------------------------------------
 * `streamFeynmanTurn` 每次调用只跑**一轮**（提一题，或判定+讲解），流结束即返回。
 * 用户思考、打字的几十秒里**没有任何请求开着**，通道槽已释放（A10）。这不是靠
 * 前端「记得关流」，而是契约本身不存在「跨轮长连接」这种调用方式——想霸槽也写不出来。
 *
 * 状态在客户端，靠 history 重放
 * ----------------------------
 * 服务端不保存轮次会话对象，所以每次请求把此前对话作为 `history` 带上（C5 只留最近
 * 6 轮，多余的会被裁掉）。这也让 D8 的「切换模式清空上下文」变成一次本地 reset。
 *
 * 传输层与 quiz.ts 同款（原生 fetch + getReader），理由见那边的 docstring：
 * SSE 不能走 axios 的整段缓冲。两个模块各自解析自己的事件类型，互不牵动。
 */

import { apiDelete, apiGet, apiPost, ApiError, BASE_URL } from "./client";
import { fetchSseWithRefresh } from "./aiStream";

/** 熟练度三档（F23：入门/进阶/精通）。 */
export type FeynmanLevel = "beginner" | "intermediate" | "advanced";

/** 熟练度展示名。 */
export const LEVEL_LABELS: Record<FeynmanLevel, string> = {
  beginner: "入门",
  intermediate: "进阶",
  advanced: "精通",
};

/** 题数范围（假设④：低于 3 无法覆盖四类，高于 10 在 1 并发通道上排队过久）。 */
export const MIN_QUESTIONS = 3;
export const MAX_QUESTIONS = 10;
export const DEFAULT_QUESTIONS = 6;

/**
 * 1.2（F63）：AI 性格两档，由调用前窗口的下拉注入，全程保持。
 * `student` = 好奇的学生；`teacher` = 循循善诱的教师。
 */
export type FeynmanPersona = "student" | "teacher";

/** 性格展示名（与后端 PERSONA_LABELS 一致）。 */
export const PERSONA_LABELS: Record<FeynmanPersona, string> = {
  student: "好奇的学生",
  teacher: "循循善诱的教师",
};

/** 默认性格：好奇的学生（费曼学习法的本意是「教别人」，学生角色更贴合）。 */
export const DEFAULT_PERSONA: FeynmanPersona = "student";

/**
 * 1.2.1 任务四：双档引导。`exam` = 备考复习（默认，应试练习导向）；
 * `explore` = 深度探索（概念理解导向，沿用现有 Skill）。
 */
export type FeynmanGuide = "exam" | "explore";

/** 档位展示名（与后端 GUIDE_LABELS 一致）。 */
export const GUIDE_LABELS: Record<FeynmanGuide, string> = {
  exam: "备考复习",
  explore: "深度探索",
};

/** 默认档位：备考复习（需求明确的默认值）。 */
export const DEFAULT_GUIDE: FeynmanGuide = "exam";

/** 两档差异的小字说明（需求逐字文案）。 */
export const GUIDE_HINT =
  "深度探索模式下，AI 会更多地引导用户理解概念；备考复习模式下，AI 会更多地引导用户练习解题";

/** D7 的五档严重度，顺序即严重程度排序（1.2 技能：错误/未作答/讲后仍未通过 > 含糊 > 部分正确）。 */
export const SEVERITY_VALUES = ["错误", "未作答", "讲后仍未通过", "含糊", "部分正确"] as const;
export type Severity = (typeof SEVERITY_VALUES)[number];

/** 一条薄弱点（D7 契约四字段）。 */
export interface WeaknessItem {
  concept_name: string;
  severity: Severity;
  evidence: string;
  suggestion: string;
}

/** 看板里的一条薄弱点：契约四字段 + 原文两列（冲突②：进 payload）。 */
export interface DashboardWeakness extends WeaknessItem {
  chapter: string | null;
  question_type: string | null;
  ref_node_title: string | null;
  /** 1.1（N08）：产生这条薄弱点的模式。feynman / quiz_review_queue；旧记录可能无此键。 */
  source?: string | null;
  created_at: string | null;
}

/**
 * v1.8：对话树节点（后端 node 帧与收尾 tree 数组共用契约）。
 * 缺字段一律宽容兜底——旧后端/旧数据无轨迹不报错（硬红线）。
 */
export interface TreeNodeData {
  index: number;
  concept: string;
  verdict: string | null;
  is_followup: boolean;
  parent_index: number | null;
  /** 跨章关联的**节点序号**（后端 TreeNode.related list[int]，asdict 原样下发）。 */
  related: number[];
  drift: boolean;
}

/**
 * 宽容解析一个树节点；非法输入返回 null（调用方过滤）。
 *
 * 导出仅为单测钉死 related 的序号契约；运行时消费方走 SSE 事件，不直接调用。
 */
export function parseTreeNode(raw: unknown): TreeNodeData | null {
  if (typeof raw !== "object" || raw === null) {
    return null;
  }
  const r = raw as Record<string, unknown>;
  if (typeof r.index !== "number") {
    return null;
  }
  return {
    index: r.index,
    concept: typeof r.concept === "string" ? r.concept : "",
    verdict: typeof r.verdict === "string" ? r.verdict : null,
    is_followup: r.is_followup === true,
    parent_index: typeof r.parent_index === "number" ? r.parent_index : null,
    related: Array.isArray(r.related)
      ? (r.related as unknown[]).filter((x): x is number => typeof x === "number")
      : [],
    drift: r.drift === true,
  };
}

/**
 * v2.0.0 知识点覆盖统计（后端 feynman_coverage.CoverageState.as_payload）。
 *
 * total/covered 为重点总数/已考数；uncovered 为未考重点原文；
 * remaining_questions 为剩余出题额度。旧后端缺此结构时前端不渲染进度（硬红线）。
 */
export interface FeynmanCoverage {
  total: number;
  covered: number;
  uncovered: string[];
  remaining_questions: number;
}

/**
 * 宽容解析覆盖统计；非法输入返回 null（调用方忽略）。
 *
 * Args:
 *   raw: 帧内 coverage 载荷。
 *
 * Returns:
 *   FeynmanCoverage | null: 解析结果。
 */
export function parseCoverage(raw: unknown): FeynmanCoverage | null {
  if (typeof raw !== "object" || raw === null) {
    return null;
  }
  const r = raw as Record<string, unknown>;
  if (typeof r.total !== "number" || typeof r.covered !== "number") {
    return null;
  }
  return {
    total: r.total,
    covered: r.covered,
    uncovered: Array.isArray(r.uncovered)
      ? (r.uncovered as unknown[]).filter((x): x is string => typeof x === "string")
      : [],
    remaining_questions: typeof r.remaining_questions === "number" ? r.remaining_questions : 0,
  };
}

/** 费曼一轮的 SSE 事件。 */
export type FeynmanStreamEvent =
  | { type: "delta"; text: string }
  | { type: "queued"; position: number | null }
  | ({ type: "node"; turn_index: number; is_retest?: boolean } & TreeNodeData)
  | {
      type: "weaknesses";
      round_id: string;
      weaknesses: WeaknessItem[];
      /** 1.2（F73）：本轮判正确且复测守住的概念名。 */
      passed: string[];
      /** v1.8：收尾轨迹树。旧后端/旧事件缺此键→按空树处理，不判失败（硬红线）。 */
      tree?: TreeNodeData[];
    }
  | ({ type: "coverage"; turn_index: number } & FeynmanCoverage)
  | { type: "closing_failed"; round_id: string; text: string }
  | { type: "error"; text: string }
  | { type: "done"; turn_index: number; coverage?: FeynmanCoverage };

/** 一轮请求的参数（全部由前端控件注入，D3）。 */
export interface FeynmanTurnParams {
  slug: string;
  chapter: string;
  level: FeynmanLevel;
  questionCount: number;
  turnIndex: number;
  userText: string;
  history: { role: string; content: string }[];
  closing: boolean;
  roundId: string;
  /** 1.2（F63）：AI 性格，setup 下拉选定后整轮不变。 */
  persona: FeynmanPersona;
  /** 1.2.1 任务四：引导档位，setup 选定后整轮不变；缺省备考复习。 */
  guide?: FeynmanGuide;
  /** v1.7 需求6：测试模式，默认 single。 */
  mode?: "single" | "comprehensive";
  /** v1.7 需求6：综合测试多选章节（>=2）。 */
  chapters?: string[];
  /** v1.8（§4.3）：分叉追问概念。非空即追问轮——不占主题额度，后端走专用指令分支。 */
  followupConcept?: string;
  /**
   * v1.10.0 判定守卫：随请求上传的逐轮判定记录（treeNodes 派生，含回填
   * 的回答）。收尾轮后端用它对账清单——模型漏判/解析失败时确定性补齐，绝不把
   * 有实质解释的回答冤枉成未作答。v2.1.1 B3：普通轮也发送，供后端覆盖引擎
   * 得知已考概念（history 已剥离节点标记）；旧后端忽略该字段。
   */
  roundNodes?: FeynmanRoundNodeRecord[];
  signal?: AbortSignal;
}

/**
 * v1.10.0：上传给后端对账的逐轮判定记录（FeynmanTreeNodeData 的发送子集）。
 * user_answer 是回填到该节点的回答；question 是该节点的问句（证据用）。
 */
export interface FeynmanRoundNodeRecord {
  index: number;
  concept: string;
  verdict: string | null;
  is_followup: boolean;
  parent_index: number | null;
  related: number[];
  drift: boolean;
  user_answer: string;
  question?: string;
}

/** v1.8：探究轨迹的一轮（后端 _feynman_tree_blocks 输出，最新在前）。 */
export interface FeynmanTrack {
  round_id: string;
  chapter: string | null;
  created_at: string | null;
  tree: TreeNodeData[];
  /** false=旧数据无轨迹，看板显示「该轮无轨迹记录」不报错（硬红线）。 */
  has_trace: boolean;
  passed?: string[];
}

/** 看板汇总（C8）。 */
export interface Dashboard {
  chapters: {
    chapter: string;
    attempts: number;
    correct: number;
    accuracy: number;
    level: string;
  }[];
  concepts: {
    concept_name: string;
    chapter: string | null;
    attempts: number;
    correct: number;
    status: string;
    last_activity_at: string | null;
    /** v1.8 探究深度：一次通过/追问后通过/讲解后通过/仍未通过；无轨迹 null。 */
    depth?: string | null;
  }[];
  stats: {
    total_attempts: number;
    total_correct: number;
    accuracy_pct: number;
    weak_concept_count: number;
    /** 1.2（T47）：半掌握概念数（🟡）。旧后端可能无此键，渲染处兜底 0。 */
    half_concept_count?: number;
    mastered_concept_count: number;
    weakness_count: number;
    feynman_rounds: number;
    weakest_chapter: string | null;
    strongest_chapter: string | null;
  };
  weaknesses: DashboardWeakness[];
  review_queue: { concept_name: string; chapter: string | null }[];
  /** v1.8 四新板块：旧后端可能整体缺键，渲染处一律 ?? 兜底（硬红线）。 */
  feynman_tracks?: FeynmanTrack[];
  followup_hotspots?: { concept: string; count: number }[];
  drift_stats?: {
    total_drifts: number;
    top_concepts: { concept: string; count: number }[];
    per_round: { round_id: string; drift_count: number }[];
    mainline_completion_pct: number;
  };
  concept_network?: {
    nodes: { concept: string; chapter: string | null }[];
    edges: { from: string; to: string }[];
  };
}

/** 「今日待复习」卡片数据（C8）。 */
export interface ReviewDue {
  count: number;
  items: { concept_name: string; chapter: string | null }[];
}

const FRAME_DELIMITER = "\n\n";

/** 从非 2xx 响应构造 ApiError。 */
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
    // 响应体不是 JSON（网关 502 之类）：保留人话默认值，不把原文抛给用户（K4）。
  }
  return new ApiError(message, code, null, response.status);
}

/**
 * 跑**一轮**费曼并结束流（A10）。
 *
 * 生成器在 `done` 后自然结束，fetch 的 body 随之关闭——这就是「答完一题即关闭该条
 * SSE」在客户端的落点。调用方不需要（也没有办法）让它跨轮存活。
 *
 * Args:
 *   params: 本轮参数与重放历史。
 *
 * Yields:
 *   FeynmanStreamEvent: 本轮事件。
 */
export async function* streamFeynmanTurn(
  params: FeynmanTurnParams,
): AsyncGenerator<FeynmanStreamEvent> {
  // 401 先静默刷新并重放一次（与 chat/quiz 同一条链路）；网络失败归一 ApiError。
  const response = await fetchSseWithRefresh(
    `${BASE_URL}/ai/spaces/${encodeURIComponent(params.slug)}/feynman/turn`,
    {
      method: "POST",
      credentials: "include",
      signal: params.signal,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chapter: params.chapter,
        level: params.level,
        question_count: params.questionCount,
        // 后端契约是 1-based（`turn_index: Field(ge=1)`，且开场判定依赖
        // `turn_index == 1`），而 store 内部用 0-based 计数。换算放在**发送
        // 边界**这一处：store 的 isLastTurn / progressLabel 仍按 0-based 算，
        // 两边各自自洽，不必把整个状态机改成 1-based。
        //
        // 之前直接透传 0，首轮即被 Pydantic 拒绝，界面显示英文校验错误。
        turn_index: params.turnIndex + 1,
        user_text: params.userText,
        history: params.history,
        closing: params.closing,
        round_id: params.roundId,
        persona: params.persona,
        guide: params.guide ?? "exam",
        mode: params.mode ?? "single",
        chapters: params.chapters ?? [],
        followup_concept: params.followupConcept ?? "",
        // v1.10.0 判定守卫：收尾轮上传逐轮判定记录供后端对账。
        // v2.1.1 B3：普通轮也上传——history 已剥离 @@NODE@@ 标记，后端
        // 覆盖引擎靠这份记录得知已考概念，否则每轮判重/补漏都从空清单起步。
        ...(params.roundNodes && params.roundNodes.length > 0
          ? { round_nodes: params.roundNodes }
          : {}),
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
 * 解析一帧 SSE。心跳、空行、坏 JSON、未知 type 一律忽略。
 *
 * Args:
 *   frame: 一帧原文。
 *
 * Returns:
 *   FeynmanStreamEvent | null: 事件，或 null 表示忽略。
 */
function parseFrame(frame: string): FeynmanStreamEvent | null {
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
  const record = parsed as Record<string, unknown>;
  switch (record.type) {
    case "delta":
      return { type: "delta", text: String(record.text ?? "") };
    case "queued":
      return {
        type: "queued",
        position: typeof record.position === "number" ? record.position : null,
      };
    case "node": {
      const treeNode = parseTreeNode(record);
      if (treeNode === null) {
        return null;
      }
      return {
        type: "node",
        turn_index: typeof record.turn_index === "number" ? record.turn_index : treeNode.index,
        is_retest: record.is_retest === true,
        ...treeNode,
      };
    }
    case "weaknesses":
      return {
        type: "weaknesses",
        round_id: String(record.round_id ?? ""),
        weaknesses: Array.isArray(record.weaknesses)
          ? (record.weaknesses as WeaknessItem[])
          : [],
        passed: Array.isArray(record.passed)
          ? (record.passed as unknown[]).filter((p): p is string => typeof p === "string")
          : [],
        tree: Array.isArray(record.tree)
          ? (record.tree as unknown[])
              .map(parseTreeNode)
              .filter((n): n is TreeNodeData => n !== null)
          : [],
      };
    case "closing_failed":
      return {
        type: "closing_failed",
        round_id: String(record.round_id ?? ""),
        text: String(record.text ?? ""),
      };
    case "coverage": {
      const coverage = parseCoverage(record);
      if (coverage === null) {
        return null;
      }
      return {
        type: "coverage",
        turn_index: typeof record.turn_index === "number" ? record.turn_index : 0,
        ...coverage,
      };
    }
    case "error":
      return { type: "error", text: String(record.text ?? "回答中断，点击重试") };
    case "done": {
      const coverage = parseCoverage(record.coverage);
      return {
        type: "done",
        turn_index: typeof record.turn_index === "number" ? record.turn_index : 0,
        ...(coverage !== null ? { coverage } : {}),
      };
    }
    default:
      return null;
  }
}

/** 看板（C8：每次调用实时聚合）。 */
export async function fetchDashboard(slug: string): Promise<Dashboard> {
  return apiGet<Dashboard>(`/learning/spaces/${encodeURIComponent(slug)}/dashboard`);
}

/** 「今日待复习 N 条」。 */
export async function fetchReviewDue(slug: string): Promise<ReviewDue> {
  return apiGet<ReviewDue>(`/learning/spaces/${encodeURIComponent(slug)}/review-due`);
}

/** 跨书总统计（v1.2.4）：与选哪本书无关，accuracy 为后端算好的百分数。 */
export interface OverallStats {
  answered: number;
  correct: number;
  wrong: number;
  accuracy: number;
}

/** 历史层里的一条作答记录（跨书，带书名）。 */
export interface AnswerHistoryItem {
  id: string;
  space_name: string;
  question: string;
  user_answer: string;
  correct: boolean;
  created_at: string | null;
}

/** 跨书总统计：累计作答/答对/答错/正确率，全部来自后端聚合。 */
export async function fetchOverallStats(): Promise<OverallStats> {
  return apiGet<OverallStats>("/learning/stats/overall");
}

/** 跨书答题历史（created_at 倒序分页）：点统计数字弹层查看。 */
export async function fetchAnswerHistory(
  page: number,
  pageSize = 20,
): Promise<{ items: AnswerHistoryItem[]; total: number }> {
  return apiGet<{ items: AnswerHistoryItem[]; total: number }>(
    `/learning/history?page=${page}&page_size=${pageSize}`,
  );
}

/**
 * 签发学习数据的签名下载地址（C8 / 假设⑨ / v1.8）。
 *
 * 让浏览器直接下载，前端内存里不留整份数据（J1）；服务端流式产出、不落文件。
 * 浏览器直连带不了 Authorization 头，故先经 axios 签发短期单次签名 URL。
 */
export async function signedExportUrl(slug: string): Promise<string> {
  const out = await apiPost<{ url: string; expires_at: number }>(
    `/learning/spaces/${encodeURIComponent(slug)}/export/sign`,
  );
  return out.url;
}

/**
 * 一键清空个人学习数据（C8 / 假设⑧）。
 *
 * `confirm=true` 是服务端硬要求，调用前 UI 必须已二次确认。
 */
export async function purgeLearningData(
  slug: string,
): Promise<{ learning_entries: number; highlights: number }> {
  return apiDelete<{ learning_entries: number; highlights: number }>(
    `/learning/spaces/${encodeURIComponent(slug)}/data?confirm=true`,
  );
}
