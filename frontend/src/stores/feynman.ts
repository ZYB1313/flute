/**
 * 费曼学习的前端状态（v3.3.0）。
 *
 * 服务端是唯一事实来源：本 store 只保存当前会话的一份镜像、用户正在看哪个节点，以及
 * 正在流式到达的文字。流中断后重新拉一次会话即可对齐，不靠本地猜。
 *
 * A10 不变量：一次 `run` = 一条 SSE = 一轮，流结束 `inFlight` 必为 false。
 */
import { defineStore } from "pinia";
import { computed, ref } from "vue";

import { toApiError } from "@/api/client";
import {
  DEFAULT_GUIDE,
  DEFAULT_PERSONA,
  fetchFeynmanSession,
  listFeynmanSessions,
  openFeynmanBranch,
  planFeynman,
  startFeynmanSession,
  stopFeynmanSession,
  streamFeynman,
  type FeynmanGuide,
  type FeynmanLevel,
  type FeynmanNode,
  type FeynmanPersona,
  type FeynmanPlan,
  type FeynmanSession,
  type FeynmanSummary,
} from "@/api/feynman";
import { isWeakNetwork } from "@/composables/useNetworkQuality";
import { isExercisePage, isMetaPage } from "@/utils/metaPage";

/** 单次讲述的字数上限（后端同为 2000）。 */
export const FEYNMAN_TEXT_MAX_CHARS = 2000;

/** 草稿键（K1：刷新、断连后不丢）。 */
const DRAFT_KEY = "kbsite.feynman.draft";

export type FeynmanStatus = "idle" | "setup" | "streaming" | "awaiting" | "closed";

function readDraft(): string {
  try {
    return localStorage.getItem(DRAFT_KEY) ?? "";
  } catch {
    return "";
  }
}

export const useFeynmanStore = defineStore("feynman", () => {
  const spaceSlug = ref<string | null>(null);
  const view = ref<"idle" | "setup" | "round">("idle");

  // ---- 开轮前 ----
  const chapters = ref<string[]>([]);
  const level = ref<FeynmanLevel>("beginner");
  const persona = ref<FeynmanPersona>(DEFAULT_PERSONA);
  const guide = ref<FeynmanGuide>(DEFAULT_GUIDE);
  const plan = ref<FeynmanPlan | null>(null);
  const planning = ref(false);
  /** 上次没走完的一轮，设置页提示「接着学」。 */
  const unfinished = ref<FeynmanSummary | null>(null);

  // ---- 会话 ----
  const session = ref<FeynmanSession | null>(null);
  /** 正在看的节点；null = 跟随主线。 */
  const focusId = ref<string | null>(null);
  /** 用户已选「继续主线」的分叉，不再重复询问。 */
  const deferred = ref<Set<string>>(new Set());
  const treeVisible = ref(true);

  // ---- 进行中的一轮 ----
  const inFlight = ref(false);
  const queuePosition = ref<number | null>(null);
  const error = ref<string | null>(null);
  /** 已发出、还没被服务端节点数据覆盖的用户原话。 */
  const pendingText = ref("");
  /** 分叉里正在到达的回复。 */
  const liveReply = ref("");
  const draft = ref(readDraft());
  let controller: AbortController | null = null;
  /** 换会话、关面板时自增，让迟到的响应作废。 */
  let epoch = 0;

  const nodes = computed<FeynmanNode[]>(() => session.value?.nodes ?? []);
  const mains = computed(() => nodes.value.filter((n) => n.kind === "main"));
  /** 主线上等着问或等着答的那道题。 */
  const currentMain = computed(() =>
    session.value?.status === "active"
      ? (mains.value.find((n) => n.status !== "judged") ?? null)
      : null,
  );
  const lastJudged = computed(
    () => [...mains.value].reverse().find((n) => n.status === "judged") ?? null,
  );
  const focusNode = computed(() => nodes.value.find((n) => n.id === focusId.value) ?? null);
  const openBranches = computed(() =>
    nodes.value.filter((n) => n.kind === "branch" && n.status !== "resolved"),
  );
  /** 刚长出来、等用户决定去不去的分叉。 */
  const forkChoice = computed(() => {
    const parent = lastJudged.value;
    if (parent === null || focusId.value !== null || currentMain.value === null) return null;
    return (
      openBranches.value.find(
        (n) => n.parent_id === parent.id && n.status === "open" && !deferred.value.has(n.id),
      ) ?? null
    );
  });

  const status = computed<FeynmanStatus>(() => {
    if (view.value !== "round") return view.value;
    if (inFlight.value) return "streaming";
    return focusNode.value?.kind === "branch" || currentMain.value !== null ? "awaiting" : "closed";
  });

  /** 面板关了但会话还在：胶囊据此显示「回到费曼模式」。 */
  const hasResumableRound = computed(() => view.value === "idle" && session.value !== null);

  const progressLabel = computed(() => {
    const s = session.value;
    if (s === null) return "";
    const total = mains.value.length;
    if (currentMain.value === null) {
      const done = mains.value.filter((n) => n.status === "judged").length;
      return `已答 ${done}/${total} 题`;
    }
    return `第 ${currentMain.value.ordinal}/${total} 题`;
  });

  function setDraft(value: string): void {
    draft.value = value;
    try {
      localStorage.setItem(DRAFT_KEY, value);
    } catch {
      // 存储不可用时内存值仍生效。
    }
  }

  function abort(): void {
    epoch += 1;
    controller?.abort();
    controller = null;
    inFlight.value = false;
    queuePosition.value = null;
    pendingText.value = "";
    liveReply.value = "";
  }

  function leaveSession(): void {
    abort();
    session.value = null;
    focusId.value = null;
    deferred.value = new Set();
    error.value = null;
  }

  // ---- 设置 ----

  /** 打开设置页。不发 AI 请求，只查有没有没走完的一轮。 */
  function open(slug: string, currentChapter = ""): void {
    leaveSession();
    spaceSlug.value = slug;
    view.value = "setup";
    unfinished.value = null;
    // 正在看的若是习题页或看板页，就不预选，让用户自己挑。
    const usable =
      currentChapter !== "" && !isExercisePage(currentChapter, "") && !isMetaPage(currentChapter, "");
    void setChapters(usable ? [currentChapter] : []);
    void listFeynmanSessions(slug)
      .then((items) => {
        if (spaceSlug.value === slug) {
          unfinished.value = items.find((s) => s.status === "active") ?? null;
        }
      })
      .catch(() => undefined);
  }

  /** 选章节，并预告会考几个知识点。 */
  async function setChapters(next: string[]): Promise<void> {
    chapters.value = next;
    plan.value = null;
    error.value = null;
    const slug = spaceSlug.value;
    if (slug === null || next.length === 0) {
      planning.value = false;
      return;
    }
    planning.value = true;
    try {
      const out = await planFeynman(slug, next);
      if (chapters.value === next || chapters.value.join() === next.join()) plan.value = out;
    } catch (err) {
      if (chapters.value.join() === next.join()) error.value = toApiError(err).message;
    } finally {
      if (chapters.value.join() === next.join()) planning.value = false;
    }
  }

  async function start(): Promise<void> {
    const slug = spaceSlug.value;
    if (view.value !== "setup" || slug === null || chapters.value.length === 0 || inFlight.value) {
      return;
    }
    const mine = ++epoch;
    inFlight.value = true;
    error.value = null;
    try {
      const created = await startFeynmanSession(slug, {
        chapters: chapters.value,
        level: level.value,
        persona: persona.value,
        guide: guide.value,
      });
      if (mine !== epoch) return;
      session.value = created;
      focusId.value = null;
      treeVisible.value = true;
      view.value = "round";
    } catch (err) {
      if (mine === epoch) error.value = toApiError(err).message;
      return;
    } finally {
      if (mine === epoch) inFlight.value = false;
    }
    await run("question", null);
  }

  /** 打开一棵已有的树（接着学 / 看板里点开）。 */
  async function openSession(slug: string, id: string, nodeId: string | null = null): Promise<void> {
    leaveSession();
    const mine = epoch;
    spaceSlug.value = slug;
    try {
      const loaded = await fetchFeynmanSession(slug, id);
      if (mine !== epoch) return;
      session.value = loaded;
      focusId.value = loaded.nodes.some((n) => n.id === nodeId) ? nodeId : null;
      view.value = "round";
    } catch (err) {
      if (mine === epoch) error.value = toApiError(err).message;
    }
  }

  /** 以服务端为准重新对齐（断流、恢复面板后）。 */
  async function refresh(): Promise<void> {
    const slug = spaceSlug.value;
    const id = session.value?.id;
    const mine = epoch;
    if (slug === null || id === undefined) return;
    try {
      const loaded = await fetchFeynmanSession(slug, id);
      if (mine === epoch) session.value = loaded;
    } catch {
      // 拉不到就保留本地镜像，用户仍可重试。
    }
  }

  // ---- 一轮 ----

  function upsert(node: FeynmanNode): void {
    const s = session.value;
    if (s === null) return;
    const at = s.nodes.findIndex((n) => n.id === node.id);
    if (at === -1) s.nodes.push(node);
    else s.nodes[at] = node;
  }

  function append(nodeId: string, part: string, text: string): void {
    if (part === "reply") {
      liveReply.value += text;
      return;
    }
    const node = nodes.value.find((n) => n.id === nodeId);
    if (node === undefined) return;
    if (part === "feedback") node.feedback += text;
    else node.question += text;
  }

  async function run(action: string, text: string | null): Promise<void> {
    const slug = spaceSlug.value;
    const id = session.value?.id;
    if (slug === null || id === undefined || inFlight.value) return;
    const mine = ++epoch;
    const own = new AbortController();
    controller = own;
    inFlight.value = true;
    error.value = null;
    queuePosition.value = null;
    liveReply.value = "";
    pendingText.value = text ?? "";

    // K5：弱网下正文攒到最后一次上屏，避免一顿一顿地蹦字。
    const held: [string, string, string][] | null = isWeakNetwork() ? [] : null;
    let accepted = false;
    let finished = false;
    let message: string | null = null;
    try {
      for await (const event of streamFeynman(slug, id, action, text, own.signal)) {
        if (mine !== epoch) return;
        if (event.type === "queued") {
          queuePosition.value = event.position;
          continue;
        }
        if (event.type === "error") {
          message = event.text;
          break;
        }
        if (!accepted) {
          accepted = true;
          queuePosition.value = null;
          if (text) setDraft("");
        }
        if (event.type === "delta") {
          if (held !== null) held.push([event.node_id, event.part, event.text]);
          else append(event.node_id, event.part, event.text);
        } else if (event.type === "node") {
          upsert(event.node);
          pendingText.value = "";
          if (event.node.kind === "branch" && event.node.id === focusId.value) liveReply.value = "";
        } else if (event.type === "session" && session.value !== null) {
          Object.assign(session.value, event.session);
        } else if (event.type === "done") {
          finished = true;
        }
      }
      if (!finished && message === null) message = "连接中断，点击重试";
    } catch (err) {
      if (mine !== epoch || own.signal.aborted) return;
      message = toApiError(err).message;
    }
    if (mine !== epoch) return;
    controller = null;
    queuePosition.value = null;
    if (message !== null) {
      // 判定可能已经落库：以服务端为准，再决定能重试什么。
      await refresh();
      if (mine !== epoch) return;
      error.value = message;
    } else if (held !== null) {
      // 收尾的 node 帧已带全文；这里只兜底没有收到 node 帧的情况。
      for (const [nodeId, part, chunk] of held) {
        const node = nodes.value.find((n) => n.id === nodeId);
        if (part !== "reply" && node !== undefined && !node.feedback && !node.question) {
          append(nodeId, part, chunk);
        }
      }
    }
    pendingText.value = "";
    liveReply.value = "";
    inFlight.value = false;
  }

  /** 提交输入框里的话：在分叉里就是追问或讲解，在主线上就是回答当前题。 */
  async function submit(raw: string): Promise<void> {
    const text = raw.trim().slice(0, FEYNMAN_TEXT_MAX_CHARS);
    if (text === "" || inFlight.value) return;
    const focus = focusNode.value;
    if (focus?.kind === "branch") {
      await run(`nodes/${focus.id}/turn`, text);
      return;
    }
    const current = currentMain.value;
    if (current === null || current.question === "") return;
    focusId.value = null;
    await run(`nodes/${current.id}/answer`, text);
  }

  /** 失败后接着做没做完的那一步，用户不用重新输入。 */
  async function retry(): Promise<void> {
    const focus = focusNode.value;
    if (focus?.kind === "branch") {
      const last = focus.messages[focus.messages.length - 1];
      if (last === undefined || last.role === "user") await run(`nodes/${focus.id}/turn`, "");
      else error.value = null;
      return;
    }
    const current = currentMain.value;
    if (current === null) {
      error.value = null;
    } else if (current.question === "") {
      await run("question", null);
    } else if (current.answer !== "") {
      await run(`nodes/${current.id}/answer`, current.answer);
    } else {
      error.value = null;
    }
  }

  // ---- 走动 ----

  /** 看某个节点；没聊过的分叉由导师先开口。传 null 回到主线。 */
  async function focusOn(id: string | null): Promise<void> {
    if (inFlight.value) return;
    error.value = null;
    const node = nodes.value.find((n) => n.id === id);
    // 点到主线当前题 = 回到主线。
    focusId.value = node === undefined || node.id === currentMain.value?.id ? null : node.id;
    if (node?.kind === "branch" && node.messages.length === 0) {
      await run(`nodes/${node.id}/turn`, "");
    } else if (focusId.value === null && currentMain.value?.question === "") {
      await run("question", null);
    }
  }

  /** 分叉处选「继续主线」：分叉留在树上，之后随时可去。 */
  function deferFork(id: string): void {
    deferred.value = new Set([...deferred.value, id]);
  }

  /** 从当前节点自己开一条分叉，带着问题进去。 */
  async function branchFrom(nodeId: string, question: string): Promise<void> {
    const slug = spaceSlug.value;
    const id = session.value?.id;
    const text = question.trim();
    if (slug === null || id === undefined || inFlight.value || text === "") return;
    try {
      const name = text.length > 16 ? `${text.slice(0, 15)}…` : text;
      const node = await openFeynmanBranch(slug, id, nodeId, name);
      upsert(node);
      focusId.value = node.id;
      await run(`nodes/${node.id}/turn`, text);
    } catch (err) {
      error.value = toApiError(err).message;
    }
  }

  /** 提前结束主线。 */
  async function stopRound(): Promise<void> {
    const slug = spaceSlug.value;
    const id = session.value?.id;
    if (slug === null || id === undefined) return;
    abort();
    try {
      session.value = await stopFeynmanSession(slug, id);
      focusId.value = null;
      error.value = null;
    } catch (err) {
      error.value = toApiError(err).message;
    }
  }

  /** 关面板：真中止在途请求；会话已在服务端，随时能回来。 */
  function close(): void {
    abort();
    view.value = "idle";
  }

  /** 回到关掉的那一轮，并重新打开边栏。 */
  function resumeRound(): void {
    if (session.value === null) return;
    view.value = "round";
    treeVisible.value = true;
    void refresh();
    window.dispatchEvent(
      new CustomEvent("kbsite:capsule-open-panel", { detail: { tab: "feynman" } }),
    );
  }

  function toggleTree(next?: boolean): void {
    treeVisible.value = next ?? !treeVisible.value;
  }

  /** 全量复位（D8：切模式 / 切书）。 */
  function reset(): void {
    leaveSession();
    spaceSlug.value = null;
    view.value = "idle";
    chapters.value = [];
    plan.value = null;
    planning.value = false;
    unfinished.value = null;
    level.value = "beginner";
    persona.value = DEFAULT_PERSONA;
    guide.value = DEFAULT_GUIDE;
    treeVisible.value = true;
  }

  return {
    spaceSlug,
    status,
    chapters,
    level,
    persona,
    guide,
    plan,
    planning,
    unfinished,
    session,
    nodes,
    mains,
    currentMain,
    lastJudged,
    focusId,
    focusNode,
    openBranches,
    forkChoice,
    treeVisible,
    inFlight,
    queuePosition,
    error,
    pendingText,
    liveReply,
    draft,
    hasResumableRound,
    progressLabel,
    setDraft,
    open,
    setChapters,
    start,
    openSession,
    refresh,
    submit,
    retry,
    focusOn,
    deferFork,
    branchFrom,
    stopRound,
    close,
    resumeRound,
    toggleTree,
    reset,
  };
});
