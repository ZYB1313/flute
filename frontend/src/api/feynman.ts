/**
 * 费曼对话树（v3.3.0）的 API 层，以及「我的学习」数据面。
 *
 * 会话存在服务端：考哪个知识点、考到第几题、长出哪些分叉都以数据库为准，前端不重放
 * 历史。每次 `streamFeynman` 只跑一轮就结束（A10），用户思考时没有请求开着。
 *
 * 传输层用原生 fetch + getReader：SSE 不能走 axios 的整段缓冲。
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

/** 选中后显示的一句话说明。 */
export const PERSONA_HINTS: Record<FeynmanPersona, string> = {
  student: "向你请教，你来当老师；讲不清的地方再帮你补上",
  teacher: "一步步给提示，引导你自己说出来",
};
export const GUIDE_HINTS: Record<FeynmanGuide, string> = {
  exam: "多问怎么用、怎么解题、哪里容易丢分",
  explore: "多问为什么、去掉条件会怎样、和相近概念的区别",
};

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
  /** v3.3.0：对应的对话树与节点；旧记录为 null。 */
  session_id?: string | null;
  node_id?: string | null;
  created_at: string | null;
}

/** 改版前轨迹里的节点；缺字段一律宽容兜底。 */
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

/** 判定五档；null = 还没判定。 */
export type FeynmanVerdict = "correct" | "partial" | "wrong" | "vague" | "unanswered";

/** 分叉里的一条消息。 */
export interface FeynmanMessage {
  role: "user" | "assistant";
  content: string;
}

/** 对话树的一个节点：主线题（main）或分叉（branch）。 */
export interface FeynmanNode {
  id: string;
  parent_id: string | null;
  kind: "main" | "branch";
  ordinal: number;
  concept: string;
  chapter: string;
  /** main: pending / asked / judged；branch: open / learning / resolved。 */
  status: string;
  verdict: FeynmanVerdict | null;
  confused: boolean;
  by_user: boolean;
  gap: string;
  question: string;
  answer: string;
  feedback: string;
  messages: FeynmanMessage[];
}

/** 一次费曼学习（列表项不含 nodes）。 */
export interface FeynmanSummary {
  id: string;
  title: string;
  chapters: string[];
  level: FeynmanLevel;
  persona: FeynmanPersona;
  guide: FeynmanGuide;
  status: "active" | "completed" | "stopped";
  skipped_points: string[];
  current_node_id: string | null;
  created_at: string | null;
  finished_at: string | null;
  total: number;
  answered: number;
  mastered: number;
  branches: number;
  branches_open: number;
}

export interface FeynmanSession extends FeynmanSummary {
  nodes: FeynmanNode[];
}

/** 开轮前的预告：题数由知识点数决定。 */
export interface FeynmanPlan {
  question_count: number;
  point_count: number;
  slots: { points: string[]; chapter: string }[];
  skipped: string[];
}

export interface FeynmanSetup {
  chapters: string[];
  level: FeynmanLevel;
  persona: FeynmanPersona;
  guide: FeynmanGuide;
}

/** 一轮的 SSE 事件。 */
export type FeynmanStreamEvent =
  | { type: "queued"; position: number | null }
  | { type: "delta"; node_id: string; part: "feedback" | "question" | "reply"; text: string }
  | { type: "node"; node: FeynmanNode }
  | { type: "session"; session: FeynmanSummary }
  | { type: "error"; text: string }
  | { type: "done" };

/** 改版前（v3.3.0 之前）的一轮，只读。 */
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
  /** 改版前的费曼轮次（只读）。 */
  feynman_tracks?: FeynmanTrack[];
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

function base(slug: string): string {
  return `/ai/spaces/${encodeURIComponent(slug)}/feynman`;
}

/** 所选章节会考几个知识点（不耗额度）。 */
export async function planFeynman(slug: string, chapters: string[]): Promise<FeynmanPlan> {
  return apiPost<FeynmanPlan>(`${base(slug)}/plan`, { chapters });
}

/** 我在这本书里的费曼学习，最新在前。 */
export async function listFeynmanSessions(slug: string): Promise<FeynmanSummary[]> {
  const out = await apiGet<{ items: FeynmanSummary[] }>(`${base(slug)}/sessions`);
  return Array.isArray(out?.items) ? out.items : [];
}

export async function startFeynmanSession(
  slug: string,
  setup: FeynmanSetup,
): Promise<FeynmanSession> {
  return apiPost<FeynmanSession>(`${base(slug)}/sessions`, { ...setup });
}

export async function fetchFeynmanSession(slug: string, id: string): Promise<FeynmanSession> {
  return apiGet<FeynmanSession>(`${base(slug)}/sessions/${id}`);
}

/** 提前结束主线；已答的保留，分叉仍可继续。 */
export async function stopFeynmanSession(slug: string, id: string): Promise<FeynmanSession> {
  return apiPost<FeynmanSession>(`${base(slug)}/sessions/${id}/stop`);
}

/** 从任意讨论过的节点自己开一条分叉。 */
export async function openFeynmanBranch(
  slug: string,
  id: string,
  nodeId: string,
  concept: string,
): Promise<FeynmanNode> {
  return apiPost<FeynmanNode>(`${base(slug)}/sessions/${id}/nodes/${nodeId}/branch`, { concept });
}

/**
 * 跑一轮并结束流。
 *
 * Args:
 *   slug: 书。
 *   id: 会话。
 *   action: `question`、`nodes/<id>/answer` 或 `nodes/<id>/turn`。
 *   text: 用户的话；`question` 不需要。
 *   signal: 中止信号。
 */
export async function* streamFeynman(
  slug: string,
  id: string,
  action: string,
  text: string | null,
  signal?: AbortSignal,
): AsyncGenerator<FeynmanStreamEvent> {
  // 401 先静默刷新并重放一次（与 chat/quiz 同一条链路）；网络失败归一 ApiError。
  const response = await fetchSseWithRefresh(`${BASE_URL}${base(slug)}/sessions/${id}/${action}`, {
    method: "POST",
    credentials: "include",
    signal,
    headers: { "Content-Type": "application/json" },
    body: text === null ? "{}" : JSON.stringify({ text }),
  });
  const contentType = response.headers.get("content-type") || "";
  if (!response.ok || !contentType.includes("text/event-stream")) {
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
      buffer += done ? decoder.decode() + FRAME_DELIMITER : decoder.decode(value, { stream: true });
      let index: number;
      while ((index = buffer.indexOf(FRAME_DELIMITER)) !== -1) {
        const event = parseFrame(buffer.slice(0, index));
        buffer = buffer.slice(index + FRAME_DELIMITER.length);
        if (event !== null) {
          yield event;
        }
      }
      if (done) {
        break;
      }
    }
  } finally {
    reader.releaseLock();
  }
}

const EVENT_TYPES = new Set(["queued", "delta", "node", "session", "error", "done"]);

/** 解析一帧；心跳、空行、坏 JSON、未知类型一律忽略。 */
function parseFrame(frame: string): FeynmanStreamEvent | null {
  const data = frame
    .split("\n")
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice("data:".length).trim())
    .join("\n");
  if (data === "") {
    return null;
  }
  try {
    const parsed = JSON.parse(data) as { type?: unknown };
    return typeof parsed?.type === "string" && EVENT_TYPES.has(parsed.type)
      ? (parsed as FeynmanStreamEvent)
      : null;
  } catch {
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
