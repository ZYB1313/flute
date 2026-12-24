/**
 * AI 问答状态机：门禁 6「流式中途断连 → 静默重试一次 → 用户无感 → 输入不丢」。
 *
 * 五个状态（setup store，与 reader/ui 同一形状）
 * ----------------------------------------
 * `idle`（可输入）→ `queued`（排队，K2 显示位次）→ `streaming`（逐字出）→ 回 `idle`；
 * 任何终态失败 → `error`。`status` 是 UI 唯一该看的开关：输入框禁用、打字光标、排队
 * 动效、错误条都由它驱动。
 *
 * A9「禁止续传」在本 store 的落地（门禁 6 的核心）
 * --------------------------------------------
 * 断连后**不**从断点接着要（那会产生重复内容），而是丢弃半截回答、把整个请求重发
 * 一次。「静默」= 不弹错误、不要用户操作；「无感」= 用户只看到回答最终出现。只有
 * 重发**也**失败，才转 `error`、显示「回答中断，点击重试」，并**保留输入**（K1）。
 *
 * 哪些错误重试、哪些不重试（关键区分）
 * --------------------------------
 * - **连接层失败**（网络 reject，`ApiError.code === -1`；或流中途 read 抛出的原始
 *   异常）→ 可重试。这类是「话没说完线断了」，重发同一请求有机会成功。
 * - **业务拒答**（`ApiError` 且 code 是真实业务码，如 A11 的 50300）→ **不**重试。
 *   拒答是「没有可用通道」，重发不会凭空变出通道，只会白等一轮、还多烧一次配额。
 *   直接显示后端的人话消息。
 * - **流内 error 帧**（后端已吐过内容后主动说「答不完」）→ **不**重试。后端已经
 *   明确表态，重发同一请求是同样结果。转 error 态、保留已展示的部分内容。
 *
 * 输入何时清空、何时恢复
 * --------------------
 * 发送即乐观清空输入框与草稿（K1：用户消息即时上屏，不等后端）。但：
 * - 成功 → 保持清空；
 * - 取消 / 终态失败 → **恢复**输入与草稿，用户不必重打一遍（K1「取消排队后不丢」、
 *   门禁 6「输入不丢」）。
 */

import { defineStore } from "pinia";
import { ref } from "vue";

import { ApiError } from "@/api/client";
import { isWeakNetwork } from "@/composables/useNetworkQuality";
import { streamChat, type AiMessage, type AiMode } from "@/api/aiStream";
import { readSources, type AiSource } from "@/utils/sources";
import { useFeynmanStore } from "@/stores/feynman";
import { useQuizStore } from "@/stores/quiz";

/** 一条对话消息（前端展示用）。 */
export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  /** 这条回答用到的笔记（V3.6.0）；旧记录没有。 */
  sources?: AiSource[];
}

/**
 * v2.0.2 需求2（上下文防溢出）：单条输入的字符硬顶。
 *
 * 后端请求体上限 8000 字符，但发往模型的 query 会被裁到 400 token（中文≈400
 * 字）——前端先裁到同一安全线，用户看到的与模型拿到的一致，不会「发了八千字
 * 却只答了开头」。输入框 maxlength 与发送前截断共用此值。
 */
export const AI_INPUT_MAX_CHARS = 400;

/**
 * v2.0.2 需求2：请求体消息条数硬顶（后端 ChatRequest.messages max_length=40）。
 *
 * 本地历史持久化上限 60 条，长对话全量重放会超 40 被后端 422 整单拒掉。发送前
 * 只带最近 39 条历史 + 本轮提问，恒 ≤40；后端组装器本来就只保留最近 6 轮，
 * 多带的历史只是白占请求体。
 */
const REQUEST_MESSAGES_MAX = 40;

/** 状态机的五个状态。 */
export type AiStatus = "idle" | "queued" | "streaming" | "error";

/** 草稿持久化键，沿用项目 `kbsite.*` 命名（见 ui.ts / CommandPalette.vue）。 */
const DRAFT_KEY = "kbsite.ai.draft";

/**
 * 读回持久化的草稿。
 *
 * Returns:
 *   string: 草稿；无或存储不可用时为空串。隐私模式下 localStorage 会抛，静默降级。
 */
function readDraft(): string {
  try {
    return localStorage.getItem(DRAFT_KEY) ?? "";
  } catch {
    return "";
  }
}

/**
 * 写入草稿，失败静默。
 *
 * Args:
 *   value: 草稿内容。
 */
function persistDraft(value: string): void {
  try {
    localStorage.setItem(DRAFT_KEY, value);
  } catch {
    // 配额满或隐私模式：内存里的 input 仍在，本 tab 照常工作，只是刷新后丢草稿。
  }
}

/**
 * 1.2.1 任务七：问答历史按书持久化（关闭重开/刷新后多轮仍在）。
 *
 * 键含 slug：换书不串味（H3 精神）。只存完整轮次（过滤空 assistant 占位），
 * 上限 60 条防长对话撑爆配额；读写失败一律静默降级（与草稿同一纪律）。
 */
const HISTORY_KEY_PREFIX = "kbsite.ai.history.";
const HISTORY_MAX = 60;

function historyKey(slug: string): string {
  return `${HISTORY_KEY_PREFIX}${slug}`;
}

function readHistory(slug: string): ChatMessage[] {
  try {
    const raw = localStorage.getItem(historyKey(slug));
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter(
        (m): m is ChatMessage =>
          typeof m === "object" &&
          m !== null &&
          ((m as ChatMessage).role === "user" || (m as ChatMessage).role === "assistant") &&
          typeof (m as ChatMessage).content === "string" &&
          (m as ChatMessage).content.trim() !== "",
      )
      .map((m) => {
        const sources = readSources(m.sources);
        return { role: m.role, content: m.content, ...(sources.length ? { sources } : {}) };
      })
      .slice(-HISTORY_MAX);
  } catch {
    return [];
  }
}

function persistHistory(slug: string | null, messages: ChatMessage[]): void {
  if (!slug) return;
  try {
    const complete = messages.filter((m) => m.content.trim() !== "").slice(-HISTORY_MAX);
    if (complete.length === 0) {
      localStorage.removeItem(historyKey(slug));
    } else {
      localStorage.setItem(historyKey(slug), JSON.stringify(complete));
    }
  } catch {
    // 配额满或隐私模式：内存历史仍在，本 tab 照常工作。
  }
}

export const useAiStore = defineStore("ai", () => {
  const messages = ref<ChatMessage[]>([]);
  const input = ref<string>(readDraft());
  const status = ref<AiStatus>("idle");
  const error = ref<string | null>(null);
  /** 排队位次；null 表示后端算不出（A5：只显示「正在排队」，不编数字）。 */
  const queuePosition = ref<number | null>(null);
  /** 路由模式（A11）。默认普通问答；费曼/命题由各自的 UI 切换（D8）。 */
  const mode = ref<AiMode>("chat");
  /**
   * 当前这本书的 slug（C4：检索强制按书过滤）。
   *
   * 由阅读页在进入/切换文档时通过 `setSpace` 注入。`null` 表示还没进任何一本书 ——
   * 此时 `send()` 直接不发请求：没有 slug 就无法按书检索，而后端的路由参数是必填的，
   * 硬发过去只会拿到 404，那对用户是一个无法理解的错误（K4）。
   */
  const spaceSlug = ref<string | null>(null);
  /**
   * 本轮是否走了一次性渲染（K5 弱网降级）。
   *
   * 面板据此显示「弱网模式：整段一次显示」而不是打字光标 —— 缓冲期间光标
   * 一直闪却不出字，用户会以为卡死了。
   */
  const degradedRender = ref(false);
  /** 当前请求的取消控制器；null 表示没有在跑的请求。 */
  let activeController: AbortController | null = null;

  /**
   * 更新输入框并持久化草稿。
   *
   * Args:
   *   value: 新内容。
   */
  function setInput(value: string): void {
    input.value = value;
    persistDraft(value);
  }

  /**
   * 切换路由模式（A11）。切换即清空对话与状态机（D8：模式切换清空上下文）——
   * 包括命题与费曼各自的状态机（quiz / feynman store），三套状态机互不残留
   * （D8 的「不同的前端 UI 与对话状态机」）。
   *
   * Args:
   *   next: 目标模式。
   */
  function setMode(next: AiMode): void {
    if (next === mode.value) {
      return;
    }
    mode.value = next;
    reset();
    useQuizStore().reset();
    useFeynmanStore().reset();
  }

  /**
   * 接收一条系统通知并以 assistant 气泡上屏。
   *
   * 命题浮窗降级（E6）时由 QuizModal 调用：通知与对话正文进对话面板，会话在
   * 普通对话里延续。刻意不走 `send()`——那是「用户发言」的入口；这里是后端
   * 主动通知，不该触发检索与新请求。
   *
   * Args:
   *   text: 通知文本（含降级后的对话正文）。
   */
  function receiveNotice(text: string): void {
    if (text.trim().length === 0) {
      return;
    }
    messages.value.push({ role: "assistant", content: text });
    persistHistory(spaceSlug.value, messages.value);
  }

  /**
   * 设置当前这本书（C4 的检索范围）。切换书籍即清空对话、命题与费曼状态机：
   * 上一本书的检索段、画像、命题会话与费曼轮次对这本书无意义，留着会串味
   * （H3 的精神）。
   *
   * Args:
   *   slug: 书的路由标识；`null` 表示离开阅读页。
   */
  function setSpace(slug: string | null): void {
    if (slug === spaceSlug.value) {
      return;
    }
    // 1.2.1 任务七：先清旧书会话再换 slug——reset 会按 spaceSlug 清持久化，
    // 顺序颠倒会把旧书历史写进新书的键（换书串味的根因形状）。
    reset();
    spaceSlug.value = slug;
    useQuizStore().reset();
    useFeynmanStore().reset();
    // 恢复这本书此前的多轮问答（关闭重开/刷新不丢）。
    if (slug) {
      messages.value = readHistory(slug);
    }
  }

  /**
   * 发送当前输入，流式接收回答。门禁 6 的全部逻辑在这里。
   *
   * 不抛异常：所有失败都落到 `status`/`error`（与 reader store 一致，action 内部
   * 消化异常，调用方只看状态）。
   *
   * Returns:
   *   Promise<void>: 流结束（成功、失败或取消）后 resolve。
   */
  async function send(): Promise<void> {
    // v2.0.2 需求2：超长输入截到安全线（与后端 query 硬顶同口径），上屏与
    // 发往模型的都是截断后的文本，用户不会误以为八千字全被读过。
    const raw = input.value.trim();
    const text = raw.length > AI_INPUT_MAX_CHARS ? `${raw.slice(0, AI_INPUT_MAX_CHARS)}…` : raw;
    // 空输入不发（否则会白占一个通道槽，A5）。
    if (!text) {
      return;
    }
    // 没进任何一本书时不发：C4 的检索必须按书过滤，而后端 slug 是路径参数、必填。
    const slug = spaceSlug.value;
    if (!slug) {
      return;
    }
    // 重入保护：已有请求在跑时忽略新的 send，避免两个流同时写同一个 assistant 占位。
    if (status.value === "streaming" || status.value === "queued") {
      return;
    }

    // 乐观上屏（K1）：用户消息立即进历史，输入框与草稿立即清空。
    messages.value.push({ role: "user", content: text });
    const assistantIndex = messages.value.length; // 占位即将插入的位置
    messages.value.push({ role: "assistant", content: "" });
    setInput("");
    error.value = null;
    queuePosition.value = null;
    status.value = "streaming";

    const controller = new AbortController();
    activeController = controller;

    // 请求载荷 = 历史 + 刚推入的用户消息，**不含** assistant 占位。整个重试期间不变
    // （门禁 6：重发的是同一份输入）。
    // v2.0.2 需求2：条数硬顶 —— 本地历史最多 60 条，全量重放会超后端 40 上限
    // 被 422 整单拒掉。只带最近 39 条 + 本轮提问（slice 负索引从尾部取），
    // 后端组装器本来也只保留最近 6 轮，多带的只是白占请求体。
    const payload: AiMessage[] = messages.value
      .slice(0, assistantIndex)
      .slice(-(REQUEST_MESSAGES_MAX - 1))
      .map((m) => ({ role: m.role, content: m.content }));

    let attempt = 0;
    let terminalError: string | null = null;
    let cancelled = false;

    // K5 弱网降级：**渲染时机**降级，不是协议降级。
    //
    // 弱网下逐字上屏会让每个 delta 触发一次重渲染，在 2g 上表现为文字一顿一顿
    // 地跳；改成先缓冲、读完整轮再一次性写入，用户看到的是一段完整回答。
    //
    // 这与 A9「禁止续传」不冲突：重试仍然把内容清空重来，缓冲区也一起清，
    // 绝不把上一轮的半截拼到下一轮前面。后端也无需改动（三个端点都只有 SSE，
    // 请求体 extra=forbid，加 stream:false 会被拒）。
    let buffered = isWeakNetwork();
    degradedRender.value = buffered;

    // 最多 2 次尝试（首发 + 静默重试 1 次，A9）。
    while (attempt < 2) {
      // 每次尝试都把半截回答清空重来（A9 禁止续传 → 不能把上次的「前半」留着拼接）。
      messages.value[assistantIndex].content = "";
      delete messages.value[assistantIndex].sources;
      let buffer = "";
      let sawErrorFrame = false;
      let streamError: unknown = null;

      try {
        const stream = streamChat({
          mode: mode.value,
          slug,
          messages: payload,
          signal: controller.signal,
        });
        for await (const event of stream) {
          switch (event.type) {
            case "delta":
              if (buffered) {
                buffer += event.text;
              } else {
                messages.value[assistantIndex].content += event.text;
              }
              // 从排队转到出字：状态回到 streaming。
              if (status.value === "queued") {
                status.value = "streaming";
              }
              break;
            case "queued":
              status.value = "queued";
              queuePosition.value = event.position;
              break;
            case "error":
              // 后端在流里明确说「答不完」：记下人话消息，停止消费，不重试。
              sawErrorFrame = true;
              terminalError = event.text;
              break;
            case "sources":
              messages.value[assistantIndex].sources = event.items;
              break;
            case "usage":
            case "done":
              // usage 暂不展示（C7 的 token 统计在后端落库）；done 让流自然结束。
              break;
          }
          if (sawErrorFrame) {
            break;
          }
        }
      } catch (err) {
        streamError = err;
      }

      // 取消优先于一切：用户点了取消/切了页，无论流以何种方式结束都按取消处理。
      if (controller.signal.aborted) {
        cancelled = true;
        break;
      }

      if (sawErrorFrame) {
        // 流内 error 帧：终态，不重试。已缓冲的部分要落地，
        // 否则后端「说了一半再说答不完」时用户什么都看不到。
        if (buffered && buffer) {
          messages.value[assistantIndex].content = buffer;
        }
        break;
      }

      if (streamError !== null) {
        const isBusinessRefusal =
          streamError instanceof ApiError && streamError.code !== -1;
        if (isBusinessRefusal) {
          // A11 拒答等业务错误：原样显示后端人话消息，不重试。
          terminalError = (streamError as ApiError).message;
          break;
        }
        // 连接层失败：还有重试额度就重发，否则转终态。
        attempt += 1;
        if (attempt < 2) {
          // K5：本轮已经证明这条连接不稳，重发改用缓冲渲染。
          // 这条兜底与浏览器是否支持 Network Information API 无关，
          // 所以 Safari 上读不到 effectiveType 也能降级。
          buffered = true;
          degradedRender.value = true;
          continue;
        }
        terminalError = "回答中断，请点击重试";
        break;
      }

      // 正常读完（done 或流自然结束）：缓冲模式下一次性写入。
      if (buffered) {
        messages.value[assistantIndex].content = buffer;
      }
      break;
    }

    activeController = null;
    queuePosition.value = null;

    // 空的 assistant 占位要清掉，否则历史里会留一条空气泡。
    if (messages.value[assistantIndex] && messages.value[assistantIndex].content === "") {
      messages.value.splice(assistantIndex, 1);
    }

    // 1.2.1 任务七：每轮落定即持久化（含取消/失败路径，已上屏的轮次不丢）。
    persistHistory(slug, messages.value);

    if (cancelled) {
      status.value = "idle";
      // 取消不丢输入（K2）：把原文放回输入框与草稿，用户可改了再发。
      setInput(text);
      return;
    }

    if (terminalError !== null) {
      status.value = "error";
      error.value = terminalError;
      // 失败保留输入（K1 / 门禁 6）：用户不必重打一遍。
      setInput(text);
      return;
    }

    status.value = "idle";
  }

  /**
   * 取消当前请求（K2 的「可取消按钮」）。
   *
   * 通过 AbortController 真正中止底层 fetch —— 不只是改状态。否则连接仍在跑、仍在
   * 烧后端通道槽（A5/A10 的槽位释放依赖连接关闭）。
   */
  function cancel(): void {
    activeController?.abort();
  }

  /**
   * 清空对话与错误，回到初始态（模式切换或用户点「新对话」时用）。
   *
   * 1.2.1 任务七：默认只清内存——setSpace/setMode 内部也走 reset，若连持久化
   * 一起清，切书瞬间就会把旧书历史删掉（切回无法恢复）。显式「新对话」传
   * clearPersisted=true 才连本书的持久化一起清。
   *
   * Args:
   *   clearPersisted: 是否同时清除本书的持久化历史。
   */
  function reset(clearPersisted = false): void {
    activeController?.abort();
    activeController = null;
    if (clearPersisted) {
      persistHistory(spaceSlug.value, []);
    }
    messages.value = [];
    error.value = null;
    queuePosition.value = null;
    degradedRender.value = false;
    status.value = "idle";
  }

  return {
    messages,
    input,
    status,
    error,
    queuePosition,
    degradedRender,
    mode,
    spaceSlug,
    setInput,
    setMode,
    setSpace,
    send,
    cancel,
    reset,
    receiveNotice,
  };
});
