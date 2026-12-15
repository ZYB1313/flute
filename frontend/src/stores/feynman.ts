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
import { isForkNode, type FeynmanTreeNodeData } from "@/utils/feynmanTree";
import { isExercisePage } from "@/utils/metaPage";
import {
  DEFAULT_GUIDE,
  DEFAULT_PERSONA,
  DEFAULT_QUESTIONS,
  MAX_QUESTIONS,
  MIN_QUESTIONS,
  streamFeynmanTurn,
  type FeynmanCoverage,
  type FeynmanGuide,
  type FeynmanLevel,
  type FeynmanPersona,
  type FeynmanRoundNodeRecord,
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
 * v2.0.2 需求2（上下文防溢出）：单轮讲述的字符硬顶。
 *
 * 后端请求体允许 8000 字符，但拼进轮指令的讲述会被裁到 600 token（中文≈600
 * 字）—— 超长讲述会把问答记录（收尾判定的直接依据）整块挤光。前端先裁到同一
 * 安全线，输入框 maxlength 与提交前截断共用此值。
 */
export const FEYNMAN_TEXT_MAX_CHARS = 600;

/**
 * v2.0.2 需求2：重放历史条数硬顶（后端 FeynmanTurnRequest.history max_length=24）。
 *
 * 追问不占题数额度、可无限次，长轮次历史会超 24 被 400 整单拒掉。发送前只带
 * 最近 24 条；组装器本来就按轮丢最旧，多带的只是白占请求体。
 */
const FEYNMAN_HISTORY_MAX = 24;

/**
 * 1.2.1 任务六：关闭边栏时保留的「最近一轮」快照。
 *
 * v2.0.1 需求10：语义升级为「仅本轮、可恢复」——close 保留**当前轮**的完整
 * 上下文（history/turnIndex/roundId/待答状态），resumeRound 原样恢复继续作答；
 * 更早轮次一律丢弃（单槽覆盖）。开新轮（start）/停止本轮（stopRound）/reset
 * 即清。旧快照缺新键→按默认值兜底，不报错（硬红线）。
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
  /** v1.8：本轮对话树轨迹。旧快照无此键→按空树处理，不报错（硬红线）。 */
  tree?: FeynmanTreeNodeData[];
  /** v2.0.1 需求10：本轮会话 id（恢复后落库/追溯仍挂同一轮）。 */
  roundId?: string;
  /** v2.0.1 需求10：关闭时的状态；streaming 恢复时降为 awaiting（流已中止）。 */
  status?: FeynmanStatus;
  /** v2.0.1 需求10：整轮参数（恢复后继续用同一套参数发请求）。 */
  level?: FeynmanLevel;
  persona?: FeynmanPersona;
  guide?: FeynmanGuide;
  mode?: "single" | "comprehensive";
  chapters?: string[];
  /** v2.0.1 需求10：待答状态（复测待答/待回填回答的节点号）。 */
  retestPending?: boolean;
  pendingAnswerIndex?: number | null;
  coverage?: FeynmanCoverage | null;
  /** v2.0.1 需求10：分叉快照序列化（恢复后点 ★ 仍能回溯分叉时刻语境）。 */
  forks?: { index: number; history: FeynmanMessage[]; turnIndex: number; roundId: string }[];
  /** v2.0.1 需求10：追问态（关闭时正在追问则原样恢复）。 */
  followupActive?: boolean;
  followupConcept?: string;
  followupParentIndex?: number | null;
  mainlineBackup?: {
    history: FeynmanMessage[];
    turnIndex: number;
    status: FeynmanStatus;
    assistantText: string;
    pendingAnswerIndex: number | null;
  } | null;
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

  /** v1.8：本轮对话树轨迹（node 帧逐轮长出，收尾 tree 数组权威覆盖）。 */
  const treeNodes = ref<FeynmanTreeNodeData[]>([]);
  /** v1.8：树浮窗展开态（常驻可折叠；收起入口在 AiDock 角标）。 */
  const treeVisible = ref<boolean>(true);
  /**
   * v2.0.0：知识点覆盖统计（coverage 帧逐轮更新，done 帧兜底）。
   * 旧后端无此事件时保持 null——面板不渲染覆盖进度（硬红线）。
   */
  const coverage = ref<FeynmanCoverage | null>(null);

  /**
   * v1.8（§4.3/§4.4）：分叉快照——每个主线 node 帧到达时，把**分叉时刻**的
   * 完整重放语境存档。点 ★ 回溯=用快照重建 history；服务端无状态，零新表。
   * 非响应式：只在 startFollowup 时读取，不需要驱动视图。
   */
  const forkSnapshots = new Map<
    number,
    { history: FeynmanMessage[]; turnIndex: number; roundId: string }
  >();
  /** v1.8：追问态（收尾完成/等答时点 ★ 进入；不占主题额度）。 */
  const followupActive = ref<boolean>(false);
  /** v1.8：当前追问的概念名（随请求发 followup_concept）。 */
  const followupConcept = ref<string>("");
  /** v1.8：追问分叉的父节点下标（追问轮 node 帧挂树用）。 */
  const followupParentIndex = ref<number | null>(null);
  /** v1.9：模型主动复测待答——复测不占题数额度（回答它不推进 turnIndex）。 */
  const retestPending = ref<boolean>(false);
  /**
   * v2.0.0：最新提问节点的 index——下一次提交的回答回填到这个节点。
   * 节点帧在提问流末尾到达，此刻还没有回答；回答在下一轮提交时才产生，
   * 若直接在帧上挂 userText 会把「上一题的回答」错配给新问（错位根因）。
   */
  let pendingAnswerIndex: number | null = null;
  /** v1.8：主线偏航胶囊可见性（可手动关闭；追问态偏航不弹）。 */
  const driftHintVisible = ref<boolean>(false);
  /** v1.8：进入追问前的主线语境备份（停止追问时恢复）。 */
  let mainlineBackup: {
    history: FeynmanMessage[];
    turnIndex: number;
    status: FeynmanStatus;
    assistantText: string;
    /** v2.0.0：主线待回填回答的节点号（回主线时原样恢复）。 */
    pendingAnswerIndex: number | null;
  } | null = null;

  /** v1.8：任意进行态都可「停止本轮费曼」（setup/idle 无轮可停）。 */
  const canStopRound = computed(
    () => status.value !== "idle" && status.value !== "setup",
  );

  /**
   * v2.0.1 需求10：是否存在可恢复的本轮上下文（A 组胶囊入口消费，名字是契约）。
   * close 保留本轮时为 true；resumeRound/start/stopRound/reset 后为 false。
   */
  const hasResumableRound = computed(() => lastRound.value !== null);

  /** 可点 ★ 分叉数（AiDock 收起态角标徽标）。 */
  const forkCount = computed(() => treeNodes.value.filter(isForkNode).length);

  /** 一键收起/展开树浮窗。 */
  function toggleTree(next?: boolean): void {
    treeVisible.value = next ?? !treeVisible.value;
  }

  /**
   * 从一段助手正文里提取真正的问句（树节点悬停提示用）。
   *
   * v2.0.0 修复：旧实现取「最近一条助手消息的首行」——那是对上一次回答的
   * 点评，不是问句，导致每个节点的问答错位一轮。现在改为在本轮正文里找
   * 带问号的句子（从后往前，点评里的反问不会盖过真正的新问题）；整段无
   * 问号时退回首个非空行（兼容不带问号的提问措辞）。
   *
   * Args:
   *   text: 助手正文（node 帧到达时的当轮累计文本或历史消息）。
   *
   * Returns:
   *   string | undefined: 完整问句（v2.0.1：不再截 80 字，提示限宽+滚动兜底）；
   *   无正文时 undefined。
   */
  function extractQuestion(text: string): string | undefined {
    const lines = text
      .split("\n")
      .map((l) => l.trim())
      .filter((l) => l !== "");
    for (let i = lines.length - 1; i >= 0; i -= 1) {
      const line = lines[i];
      if (/[？?]/.test(line)) {
        const at = Math.max(line.lastIndexOf("？"), line.lastIndexOf("?"));
        return line.slice(0, at + 1);
      }
    }
    return lines[0];
  }

  /** upsert 一个树节点（按 index 去重，保留已有问答上下文）。 */
  function upsertTreeNode(node: FeynmanTreeNodeData): void {
    const idx = treeNodes.value.findIndex((n) => n.index === node.index);
    if (idx === -1) {
      treeNodes.value = [...treeNodes.value, node];
    } else {
      const prev = treeNodes.value[idx];
      const merged = { ...prev, ...node };
      treeNodes.value = treeNodes.value.map((n, i) => (i === idx ? merged : n));
    }
  }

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

  /** 进度文案（K3 的「第 N/M 题」；1 起，越界夹住）。
   * v2.1.1 B2：turnIndex 是已提交作答数——开轮展示第 1 题（0+1），提交第 k 题
   * 后判定流处理第 k 题（夹住值不变），第 N 题判定完 turnIndex=N 时夹到 N，
   * 不再出现「第 N-1 题提交后进度跳到 N 但第 N 题从未出过」的错位。 */
  const progressLabel = computed(
    () => `第 ${Math.min(turnIndex.value + 1, questionCount.value)}/${questionCount.value} 题`,
  );

  /** v2.0.0：覆盖进度文案「重点 x/y」；无覆盖数据时为空串（面板不渲染）。 */
  const coverageLabel = computed(() =>
    coverage.value === null ? "" : `重点 ${coverage.value.covered}/${coverage.value.total}`,
  );

  /**
   * 本轮 N 题是否已全部作答完毕（收尾闸门）。
   *
   * v2.1.1 B2 修复：turnIndex 是「已提交的作答数」——提交第 k 题的回答时才 +1。
   * 旧阈值 `>= questionCount - 1` 在第 N-1 次提交后就成立，把「第 N 题的出题流」
   * 误当「第 N 题已讲完」直接自动收尾：第 N 题没出、最后一答无人判定，正是
   * 「第 5 题提交后不出第 6 题、直接生成收尾清单」与「提交讲解却收到收尾清单」
   * 的共同根因。改为 `>= questionCount`：第 N 次提交触发的判定流跑完才收尾。
   */
  const isLastTurn = computed(() => turnIndex.value >= questionCount.value);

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
    // v2.0.1 需求10：开新轮即清旧可恢复态（可恢复上下文只属于被保留的那一轮）。
    lastRound.value = null;
    await runTurn("", false);
  }

  /**
   * 提交本轮讲述：重新抢槽跑下一轮（A10）。
   *
   * Args:
   *   text: 用户用自己的话给出的回答。
   */
  async function submitAnswer(rawText: string): Promise<void> {
    // v2.0.2 需求2：超长讲述截到安全线（与后端指令硬顶同口径），上屏与发往
    // 模型的都是截断后的文本。
    const text =
      rawText.length > FEYNMAN_TEXT_MAX_CHARS
        ? `${rawText.slice(0, FEYNMAN_TEXT_MAX_CHARS)}…`
        : rawText;
    // v1.8：closed（含停止本轮）拒绝提交——防收尾后误推进；awaiting 之外的
    // 状态本就被这道闸挡住。
    if (status.value !== "awaiting" || text.trim() === "") {
      return;
    }
    // v2.0.0：这次提交回答的是「最新提问节点」上的问题——把回答回填到该
    // 节点（含复测节点），树悬停提示从此问与答一一对应。
    if (pendingAnswerIndex !== null) {
      const target = treeNodes.value.find((n) => n.index === pendingAnswerIndex);
      if (target !== undefined) {
        upsertTreeNode({ ...target, answer: text });
      }
      pendingAnswerIndex = null;
    }
    history.value = [...history.value, { role: "user", content: text }];
    // v1.8（§4.3）：追问态的讲述不占主题额度——turnIndex 不推进、不触发
    // 自动收尾；用户主动追问可无限次。
    if (followupActive.value && followupParentIndex.value !== null) {
      await runTurn(text, false, {
        concept: followupConcept.value,
        parentIndex: followupParentIndex.value,
      });
      return;
    }
    // v1.9：模型主动复测不占题数额度——回答复测时 turnIndex 不推进。
    if (retestPending.value) {
      retestPending.value = false;
      await runTurn(text, false);
      return;
    }
    turnIndex.value += 1;
    await runTurn(text, false);
  }

  /**
   * 请求收尾清单（D7）。仍是独立一轮请求，不占用思考期。
   *
   * 1.1（N09）：只在最后一题讲述提交**且判定流已跑完**后允许收尾
   * （v2.1.1 B2：isLastTurn 阈值改为 turnIndex>=questionCount）。中途收尾时
   * 上下文只有部分问答，模型会产出失真甚至空的清单；状态机层把一道闸。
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
   *   followup: v1.8 分叉追问轮参数（概念+父节点）；不占额度、不自动收尾。
   */
  async function runTurn(
    userText: string,
    closing: boolean,
    followup?: { concept: string; parentIndex: number },
  ): Promise<void> {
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
    let sawNodeFrame = false;
    let retestThisTurn = false;
    const controller = new AbortController();
    activeController = controller;
    // v2.0.2 需求2：条数硬顶 —— 追问可无限次，历史超 24 条会被后端 400 整单
    // 拒掉。只带最近 24 条（组装器本来也按轮丢最旧）。
    const sentHistory = history.value.slice(-FEYNMAN_HISTORY_MAX);
    const sentTurn = turnIndex.value;
    // v1.10.0 判定守卫：收尾轮把逐轮判定记录（含回填的回答）上传供后端对账。
    // 快照在发请求前取——流中 treeNodes 还会被收尾 tree 权威覆盖，上传的必须
    // 是「本轮逐轮 node 帧 + 已回填回答」这份判定权威。
    // v2.1.1 B3：普通轮也上传（截到最近 24 条与后端 max_length 对齐）。
    // history 里的助手正文已剥离 @@NODE@@ 标记，后端只读 history 推不出
    // 已考概念——覆盖引擎每轮都从空清单起步，判重/补漏失效正是跑偏根因。
    const sentRoundNodes: FeynmanRoundNodeRecord[] = treeNodes.value
      .slice(-FEYNMAN_HISTORY_MAX)
      .map((n) => ({
        index: n.index,
        concept: n.concept,
        verdict: n.verdict,
        is_followup: n.is_followup,
        parent_index: n.parent_index,
        related: n.related,
        drift: n.drift,
        user_answer: n.answer ?? "",
        ...(n.question !== undefined ? { question: n.question } : {}),
      }));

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
          followupConcept: followup?.concept ?? "",
          roundNodes: sentRoundNodes,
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
          if (event.type === "node") {
            // v1.8：逐轮长树。附上当轮问答上下文供悬停提示与分叉回溯。
            sawNodeFrame = true;
            // v1.9：模型主动复测（is_retest）不占题数额度，节点挂追问标记。
            if (!followup && event.is_retest === true) {
              retestThisTurn = true;
            }
            // v2.0.0 问答对齐：问句取**本轮正文**（node 帧在流末尾到达，
            // text 已累计完整；弱网缓冲时 assistantText 尚未落地，用 text），
            // 回答属于下一轮提交——先挂问、等回填，不再错配上一轮的问答。
            const frameText = buffered ? text : assistantText.value;
            const frameQuestion = extractQuestion(frameText);
            // 同号防覆盖：模型复报同一 index 但问句已不同（复测轮回退题号时
            // 易发）——另起新号，保住各节点各自的问答，不互相覆写。
            const clash = treeNodes.value.find((n) => n.index === event.index);
            const frameIndex =
              clash !== undefined &&
              frameQuestion !== undefined &&
              clash.question !== undefined &&
              clash.question !== frameQuestion
                ? Math.max(...treeNodes.value.map((n) => n.index), 0) + 1
                : event.index;
            // v1.8（§4.3）：主线 node 帧到达即存分叉快照——语境截到分叉时刻
            // （本轮判定前 history + 本轮助手正文），点 ★ 可原样回溯。
            // 快照键用防撞号后的 frameIndex，与树上节点号一致。
            if (!followup) {
              forkSnapshots.set(frameIndex, {
                history: [
                  ...sentHistory,
                  ...(frameText.trim() !== ""
                    ? [{ role: "assistant", content: frameText }]
                    : []),
                ],
                turnIndex: sentTurn,
                roundId: roundId.value,
              });
              // 偏航胶囊：只在主线弹（追问态的偏航是用户主动行为，不打扰）。
              if (event.drift) {
                driftHintVisible.value = true;
              }
            }
            // 问答字段只在有值时写入：upsert 是浅合并，显式 undefined 会把
            // 已回填的回答抹掉。answer 一律留给下一次提交回填。
            const frameNode: FeynmanTreeNodeData = {
              index: frameIndex,
              concept: event.concept,
              verdict: event.verdict,
              is_followup: followup ? true : event.is_followup || retestThisTurn,
              parent_index: followup
                ? (event.parent_index ?? followup.parentIndex)
                : event.parent_index,
              related: event.related,
              drift: event.drift,
            };
            if (frameQuestion !== undefined) {
              frameNode.question = frameQuestion;
            }
            upsertTreeNode(frameNode);
            pendingAnswerIndex = frameIndex;
            continue;
          }
          if (event.type === "coverage") {
            // v2.0.0：逐轮覆盖统计（后端每轮判定后下发）。
            coverage.value = {
              total: event.total,
              covered: event.covered,
              uncovered: event.uncovered,
              remaining_questions: event.remaining_questions,
            };
            continue;
          }
          if (event.type === "weaknesses") {
            weaknesses.value = event.weaknesses;
            passed.value = event.passed;
            // v1.8：收尾轨迹树权威覆盖同 index（缺字段→[]，不判失败）。
            for (const treeNode of event.tree ?? []) {
              upsertTreeNode(treeNode);
            }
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
          if (event.type === "done") {
            // v2.0.0：done 帧兜底覆盖统计（收尾轮只有 done 带 coverage）。
            if (event.coverage !== undefined) {
              coverage.value = event.coverage;
            }
            // 本轮自然结束。既没正文也没清单属异常静默流。
            if (!sawAnyText && !gotClosing && !closingBad) {
              terminalError = "本轮没有产出内容，请稍后重试";
              break;
            }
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
    // v1.9：模型主动复测轮不占题数额度——题号回退到提问时，下一次回答
    // 复测也不推进；复测未答完不触发自动收尾。
    if (!closing && !followup) {
      retestPending.value = retestThisTurn;
      if (retestThisTurn) {
        turnIndex.value = Math.max(0, sentTurn - 1);
      }
    }
    // v1.8：旧后端/模型漏发 node 帧时兜底长树（不判失败，硬红线）。
    // v2.0.0：兜底节点同样只挂本轮问句，回答等下一次提交回填。
    if (!closing && !sawNodeFrame) {
      const fallbackIndex = Math.max(...treeNodes.value.map((n) => n.index), 0) + 1;
      const fallbackQuestion = extractQuestion(assistantText.value);
      if (followup) {
        // 追问轮兜底节点挂在父分叉下，index 取全树最大值+1（不撞主线下标）。
        upsertTreeNode({
          index: fallbackIndex,
          concept: followup.concept,
          verdict: null,
          is_followup: true,
          parent_index: followup.parentIndex,
          related: [],
          drift: false,
          ...(fallbackQuestion !== undefined ? { question: fallbackQuestion } : {}),
        });
      } else {
        upsertTreeNode({
          index: fallbackIndex,
          concept: assistantText.value.trim().split("\n")[0]?.slice(0, 24) || `第 ${sentTurn + 1} 轮`,
          verdict: null,
          is_followup: false,
          parent_index: sentTurn > 0 ? sentTurn : null,
          related: [],
          drift: false,
          ...(fallbackQuestion !== undefined ? { question: fallbackQuestion } : {}),
        });
      }
      pendingAnswerIndex = fallbackIndex;
    }
    // v1.8：主干最后一题判定完自动收尾（手动按钮已删；失败走 closing_failed
    // 的重试兜底）。closing=true 防递归；追问轮永不触发自动收尾。
    if (!closing && !followup && !retestPending.value && isLastTurn.value) {
      await runTurn("", true);
    }
  }

  /**
   * v1.8（§4.3/§4.4）：点 ★ 分叉——恢复分叉时刻语境，进入追问态。
   *
   * 快照命中用快照 history 回溯；未命中（旧数据/兜底节点）用当前 history。
   * 追问不占主题额度：turnIndex 不动；主线语境先备份，停止追问时原样恢复。
   *
   * Args:
   *   node: 被点击的分叉节点。
   */
  async function startFollowup(node: FeynmanTreeNodeData): Promise<void> {
    if (
      inFlight.value ||
      status.value === "idle" ||
      status.value === "setup" ||
      followupActive.value
    ) {
      return;
    }
    mainlineBackup = {
      history: [...history.value],
      turnIndex: turnIndex.value,
      status: status.value,
      assistantText: assistantText.value,
      pendingAnswerIndex,
    };
    const snapshot = forkSnapshots.get(node.index);
    history.value = snapshot ? [...snapshot.history] : [...history.value];
    followupActive.value = true;
    followupConcept.value = node.concept;
    followupParentIndex.value = node.index;
    driftHintVisible.value = false;
    await runTurn("", false, { concept: node.concept, parentIndex: node.index });
  }

  /**
   * v1.8（§4.4）：停止追问——回主线语境，该分叉标「已探究」。
   *
   * 树与薄弱点保留；用户可再点下一个 ★（收线后再点属主动行为，不受限）。
   */
  function stopFollowup(): void {
    if (!followupActive.value) {
      return;
    }
    const parentIndex = followupParentIndex.value;
    followupActive.value = false;
    followupConcept.value = "";
    followupParentIndex.value = null;
    if (mainlineBackup) {
      history.value = [...mainlineBackup.history];
      turnIndex.value = mainlineBackup.turnIndex;
      status.value = mainlineBackup.status;
      assistantText.value = mainlineBackup.assistantText;
      pendingAnswerIndex = mainlineBackup.pendingAnswerIndex;
      mainlineBackup = null;
    }
    if (parentIndex !== null) {
      const parentNode = treeNodes.value.find((n) => n.index === parentIndex);
      if (parentNode) {
        upsertTreeNode({ ...parentNode, explored: true });
      }
    }
  }

  /**
   * v1.8（§4.4）：停止本轮费曼（轻确认由面板 NPopconfirm 把门）。
   *
   * 终态 closed：已答数据每轮已在服务端台账落库，前端只中止在途流并保留
   * 已产出的判定/薄弱点/树；不清空、不补发收尾流。
   */
  function stopRound(): void {
    activeController?.abort();
    activeController = null;
    inFlight.value = false;
    queuePosition.value = null;
    // v2.0.0：停止后本轮覆盖统计作废（此路径保留已答数据，不走 clearRound）。
    coverage.value = null;
    // v2.0.1 需求10：停止=结束本轮，可恢复态一并清除（与 close 的保留语义相反）。
    lastRound.value = null;
    if (followupActive.value) {
      followupActive.value = false;
      followupConcept.value = "";
      followupParentIndex.value = null;
      if (mainlineBackup) {
        history.value = [...mainlineBackup.history];
        turnIndex.value = mainlineBackup.turnIndex;
        assistantText.value = mainlineBackup.assistantText;
        pendingAnswerIndex = mainlineBackup.pendingAnswerIndex;
        mainlineBackup = null;
      }
    }
    status.value = "closed";
  }

  /** v1.8：手动关闭偏航胶囊（主线继续，不打断）。 */
  function dismissDriftHint(): void {
    driftHintVisible.value = false;
  }

  /**
   * 关闭面板：真中止在途请求 + **保留本轮为可恢复上下文**（v2.0.1 需求10）。
   *
   * 单槽覆盖=仅本轮：更早轮次的旧快照直接被丢弃。resumeRound 可原样恢复继续
   * 作答；stopRound/start/reset 才清可恢复态。不动 ai store 的输入草稿。
   */
  function close(): void {
    // 有实质内容的一轮在关闭前留快照。空轮（setup 刚打开就关）不留，
    // 避免抽屉里出现空壳。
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
        tree: [...treeNodes.value],
        roundId: roundId.value,
        status: status.value,
        level: level.value,
        persona: persona.value,
        guide: guide.value,
        mode: mode.value,
        chapters: [...chapters.value],
        retestPending: retestPending.value,
        pendingAnswerIndex,
        coverage: coverage.value,
        forks: [...forkSnapshots.entries()].map(([index, snap]) => ({
          index,
          history: [...snap.history],
          turnIndex: snap.turnIndex,
          roundId: snap.roundId,
        })),
        followupActive: followupActive.value,
        followupConcept: followupConcept.value,
        followupParentIndex: followupParentIndex.value,
        mainlineBackup: mainlineBackup
          ? { ...mainlineBackup, history: [...mainlineBackup.history] }
          : null,
      };
    }
    activeController?.abort();
    activeController = null;
    inFlight.value = false;
    clearRound();
    status.value = "idle";
  }

  /**
   * v2.0.1 需求10：恢复被保留的本轮上下文并重新打开边栏（A 组契约名）。
   *
   * awaiting 原样恢复可继续作答；关闭时流还在跑（streaming）则降为 awaiting
   * ——流已中止，本轮问题已完整送达，等用户讲述即可。恢复即消费快照（清
   * 可恢复态），继续作答后再次 close 会重新保留。更早轮次不存在（单槽）。
   */
  function resumeRound(): void {
    const snap = lastRound.value;
    if (snap === null) {
      return;
    }
    lastRound.value = null;
    spaceSlug.value = snap.slug;
    chapter.value = snap.chapter;
    history.value = [...snap.history];
    assistantText.value = snap.assistantText;
    weaknesses.value = [...snap.weaknesses];
    passed.value = [...snap.passed];
    turnIndex.value = snap.turnIndex;
    questionCount.value = snap.questionCount;
    treeNodes.value = [...(snap.tree ?? [])];
    roundId.value = snap.roundId ?? "";
    level.value = snap.level ?? "beginner";
    persona.value = snap.persona ?? DEFAULT_PERSONA;
    guide.value = snap.guide ?? DEFAULT_GUIDE;
    mode.value = snap.mode ?? "single";
    chapters.value = [...(snap.chapters ?? [])];
    retestPending.value = snap.retestPending ?? false;
    pendingAnswerIndex = snap.pendingAnswerIndex ?? null;
    coverage.value = snap.coverage ?? null;
    forkSnapshots.clear();
    for (const fork of snap.forks ?? []) {
      forkSnapshots.set(fork.index, {
        history: [...fork.history],
        turnIndex: fork.turnIndex,
        roundId: fork.roundId,
      });
    }
    followupActive.value = snap.followupActive ?? false;
    followupConcept.value = snap.followupConcept ?? "";
    followupParentIndex.value = snap.followupParentIndex ?? null;
    mainlineBackup = snap.mainlineBackup
      ? { ...snap.mainlineBackup, history: [...snap.mainlineBackup.history] }
      : null;
    error.value = null;
    queuePosition.value = null;
    inFlight.value = false;
    treeVisible.value = true;
    status.value = snap.status === "streaming" ? "awaiting" : (snap.status ?? "awaiting");
    // 重新打开边栏：沿用胶囊→DocView→AiDock 的既有开面板通路（不改坞站文件）。
    if (typeof window !== "undefined") {
      window.dispatchEvent(
        new CustomEvent("kbsite:capsule-open-panel", { detail: { tab: "feynman" } }),
      );
    }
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
    treeNodes.value = [];
    coverage.value = null;
    // v1.8：追问态/快照/胶囊随轮次一起清。
    followupActive.value = false;
    followupConcept.value = "";
    followupParentIndex.value = null;
    retestPending.value = false;
    driftHintVisible.value = false;
    forkSnapshots.clear();
    mainlineBackup = null;
    pendingAnswerIndex = null;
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
    treeVisible.value = true;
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
    hasResumableRound,
    resumeRound,
    treeNodes,
    treeVisible,
    coverage,
    coverageLabel,
    forkCount,
    toggleTree,
    followupActive,
    followupConcept,
    driftHintVisible,
    canStopRound,
    startFollowup,
    stopFollowup,
    stopRound,
    dismissDriftHint,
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
