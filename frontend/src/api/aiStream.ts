/**
 * SSE consumption for the AI gateway: `POST /api/v1/ai/spaces/{slug}/chat` → an event stream.
 *
 * 为什么绕过既有的 axios 客户端
 * --------------------------
 * `client.ts` 的 `apiPost` 返回 `Promise<T>`：它等整个响应体收完才 resolve，还带
 * 30s 超时。用它读 SSE 就得到「转圈很久 → 一次性全文」，正是 A1 禁止的整段缓冲。
 * 所以这里用原生 `fetch` + `res.body.getReader()` 逐块读，只复用 client 的**约定**
 * （基址、Bearer、`credentials: "include"`、`ApiError`/`toApiError`），不复用它的
 * 传输层。
 *
 * 事件类型与后端分开定义
 * --------------------
 * 后端 `GatewayEvent` 的字段名是它的私事。这里按**前端要渲染什么**重新定义，两边靠
 * wire 上的 JSON 契约对接 —— 后端加字段不会让前端类型崩，前端也不 import 后端代码。
 *
 * 三类失败的区分（决定 store 怎么处置）
 * --------------------------------
 * 1. **非 200**（如 A11 拒答的 503 JSON）：SSE 还没开始，是一个正常的 JSON 错误体，
 *    抛 `ApiError`。store 据此显示人话拒答。
 * 2. **网络层 reject**（fetch 本身失败，弱网）：归一成 `ApiError`（code = -1），store
 *    据此判定「这是连接问题」，可静默重试（K5 / 门禁 6）。
 * 3. **流中途的 error 帧**（已吐过内容后失败，A9）：这是流**内部**的一帧，如实产出，
 *    不抛 —— 因为状态码已是 200，前端要保留已展示的内容并提示「点击重试」。
 *
 * 三者的处置不同，所以必须在类型上可区分，不能都变成「抛异常」。
 */

import { ApiError, BASE_URL, friendlyHttpMessage, toApiError, tryRefresh } from "./client";
import { getAccessToken } from "./token";
import { readSources, type AiSource } from "@/utils/sources";

/**
 * 带「401 静默刷新 + 重放一次」的 SSE fetch（三个 AI 通道共用）。
 *
 * SSE 用原生 fetch 绕过了 axios 拦截器，但登录态的处理必须与 client.ts 同一
 * 纪律：访问令牌过期（401）时先走同一条静默刷新（tryRefresh，并发合并），
 * 成功后用新令牌把该请求重放**一次**；刷新失败（或重放仍 401）才把 401 交给
 * 调用方走现有失效流程。瞬时无结论（超时/5xx）不重放也不登出，原样上抛，
 * store 按连接层失败处置。
 *
 * Args:
 *   url: 完整的 SSE 端点 URL。
 *   init: fetch 初始化参数（不含 Authorization 头，由本函数按当前令牌注入）。
 *
 * Returns:
 *   Promise<Response>: 首个非 401 响应，或重放后的响应。
 *
 * Throws:
 *   ApiError: 网络层失败（code=-1）。
 */
export async function fetchSseWithRefresh(url: string, init: RequestInit): Promise<Response> {
  const send = (): Promise<Response> =>
    fetch(url, {
      ...init,
      headers: {
        ...(init.headers as Record<string, string> | undefined),
        ...bearerHeader(),
      },
    });
  let response: Response;
  try {
    response = await send();
  } catch (err) {
    throw toApiError(err);
  }
  if (response.status !== 401) {
    return response;
  }
  const outcome = await tryRefresh();
  if (outcome !== "ok") {
    // failed：会话被拒，交回 401 走现有失效流程；
    // transient：无结论，同样上抛（store 按连接问题处置，不误登出）。
    return response;
  }
  try {
    return await send(); // 只重放一次；仍 401 则如实交回。
  } catch (err) {
    throw toApiError(err);
  }
}

/** 路由模式，与后端 `RoutingMode` 的 wire 值一致（A11）。 */
export type AiMode = "chat" | "feynman" | "quiz";

/** 一条对话消息。 */
export interface AiMessage {
  role: "system" | "user" | "assistant";
  content: string;
}

/**
 * 网关事件（前端视角）。
 *
 * - `delta`：一段增量文本，追加到回答。
 * - `queued`：排队位次。`position` 为 `null` 表示后端算不出（A5：只显示「正在排队」，
 *   禁止编造数字），为数字时显示「前面约 N 个请求」。
 * - `error`：流中途的人话错误（K4），前端显示「回答中断，点击重试」并保留输入。
 * - `done`：流正常结束。
 * - `usage`：token 用量（C7，来自响应体）。前端一般不展示，但保留以便将来显示。
 */
export type AiStreamEvent =
  | { type: "delta"; text: string }
  | { type: "queued"; position: number | null }
  | { type: "error"; text: string }
  | { type: "usage"; tokens: number }
  | { type: "sources"; items: AiSource[] }
  | { type: "done" };

/** `streamChat` 的参数。 */
export interface StreamChatParams {
  mode: AiMode;
  /**
   * 当前这本书的 slug。**必填**，与后端 `scoped_search(space_id=...)` 的
   * keyword-only 参数对称：让「忘了指定书」在类型层就不可能发生。
   *
   * 它走**路径**而不是请求体 —— C4/H1 要求 space_id 只能由服务端从路径注入，
   * 请求体夹带 `space_id` 会被后端拒成 400。
   */
  slug: string;
  messages: AiMessage[];
  /** 取消信号：切页或用户点「取消排队」时中止连接（否则底层连接仍在烧通道槽）。 */
  signal?: AbortSignal;
}

/** SSE 事件分隔符：一个空行。 */
const FRAME_DELIMITER = "\n\n";

/**
 * 发起一次流式问答，逐帧产出事件。
 *
 * 这是一个 async generator：调用方 `for await` 消费。它**不**做任何重试 —— 重试是
 * store 的职责（门禁 6 的「静默重试一次」需要在 store 层保留输入与已产出内容），
 * 这一层只负责「把一次连接的帧如实吐出来」。
 *
 * Args:
 *   params: 模式、消息与可选的取消信号。
 *
 * Yields:
 *   AsyncGenerator<AiStreamEvent>: delta / queued / usage / error / done 事件。
 *
 * Throws:
 *   ApiError: 非 200 响应，或网络层失败。流**内部**的 error 帧不抛，而是产出。
 */
export async function* streamChat(
  params: StreamChatParams,
): AsyncGenerator<AiStreamEvent> {
  // 401 时先静默刷新并重放一次（fetchSseWithRefresh）；网络层失败在其中归一成
  // ApiError（code=-1），store 据此识别「连接问题」并决定是否静默重试（K5）。
  const response = await fetchSseWithRefresh(
    `${BASE_URL}/ai/spaces/${encodeURIComponent(params.slug)}/chat`,
    {
      method: "POST",
      credentials: "include",
      signal: params.signal,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: params.mode, messages: params.messages }),
    },
  );

  if (!response.ok) {
    // A11 拒答等非流式错误：此时 body 是 JSON `{code,msg,trace_id}`，不是 SSE。
    // 必须在读流之前拦下，否则会把 JSON 当 SSE 解析、什么也解析不出、静默产空流。
    throw await errorFromResponse(response);
  }

  // 有些部署（或测试）可能在 200 上返回非 SSE 的 JSON 业务错误体。content-type 不含
  // event-stream 时，按错误体解析而不是当流读，避免静默产出空流让用户以为「没回答」。
  const contentType = response.headers.get("content-type") || "";
  if (!contentType.includes("text/event-stream")) {
    throw await errorFromResponse(response);
  }

  if (!response.body) {
    // 理论上 200 + event-stream 一定有 body；真没有就当网络失败处理，别静默返回。
    throw new ApiError("连接中断，请重试", -1, null, response.status);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  // 跨块缓冲：ReadableStream 的分片边界与 SSE 事件边界毫无关系，一个 `data: {...}`
  // 可能被切成两半，一块里也可能有好几帧。必须攒到遇到 `\n\n` 才解析一帧。
  let buffer = "";

  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      // stream: true 让多字节字符被切在块边界时不会解码成乱码（等下一块拼齐）。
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
    // 冲刷解码器尾部（可能还有半个多字节字符的残留）。
    buffer += decoder.decode();
    if (buffer.trim().length > 0) {
      const event = parseFrame(buffer);
      if (event !== null) {
        yield event;
      }
    }
  } finally {
    // 无论正常结束、抛错还是被 abort，都释放 reader —— 否则底层连接不关，后端那边
    // 的通道槽要等租约到期才释放（A5/A10）。
    reader.releaseLock();
  }
}

/**
 * 解析一帧 SSE 文本，产出一个事件或 null（跳过）。
 *
 * 心跳行（`: ping`）、空行、坏 JSON、以及无法识别的 type 一律返回 null 而不是抛错：
 * 把任何一种当致命错误，都会让用户在一次完全正常的回答里看到「中断」。
 *
 * Args:
 *   frame: 一帧的原文（不含结尾的 `\n\n`）。
 *
 * Returns:
 *   AiStreamEvent | null: 事件，或 null 表示这一帧应当忽略。
 */
export function parseFrame(frame: string): AiStreamEvent | null {
  const dataLines: string[] = [];
  for (const rawLine of frame.split("\n")) {
    const line = rawLine.trim();
    // 空行或以冒号开头的是 SSE 注释/心跳，忽略。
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

  const payload = dataLines.join("\n");
  let parsed: unknown;
  try {
    parsed = JSON.parse(payload);
  } catch {
    // 坏帧（例如上游把半个 JSON 发过来了）：跳过，不中断整流。
    return null;
  }
  if (typeof parsed !== "object" || parsed === null) {
    return null;
  }

  const obj = parsed as Record<string, unknown>;
  switch (obj.type) {
    case "delta":
      return { type: "delta", text: typeof obj.text === "string" ? obj.text : "" };
    case "error":
      return { type: "error", text: typeof obj.text === "string" ? obj.text : "回答中断，请重试" };
    case "queued":
      // position 可能是数字或 null。A5 禁止编造数字，所以 null 如实透传。
      return {
        type: "queued",
        position: typeof obj.position === "number" ? obj.position : null,
      };
    case "usage":
      return { type: "usage", tokens: typeof obj.tokens === "number" ? obj.tokens : 0 };
    case "sources":
      return { type: "sources", items: readSources(obj.items) };
    case "done":
      return { type: "done" };
    default:
      // 未知类型：前向兼容，后端将来加一种事件不会让前端崩，忽略即可。
      return null;
  }
}

/**
 * 构造 Authorization 头（有令牌才加）。
 *
 * 访问令牌在内存态（`token.ts`），刷新后可能为 null。不加一个 `Bearer null` 的头 ——
 * 那会让后端返回一个误导性的 401，看起来像「令牌过期」而其实是「压根没带上」。
 *
 * Returns:
 *   Record<string, string>: 含或不含 Authorization 的头对象。
 */
function bearerHeader(): Record<string, string> {
  const token = getAccessToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

/**
 * 从一个非 SSE 的响应体构造 ApiError（复用后端的 `{code,msg,trace_id}` 契约）。
 *
 * Args:
 *   response: 一个非 2xx（或 content-type 不是 event-stream）的响应。
 *
 * Returns:
 *   Promise<ApiError>: 带 code、message、traceId 的错误。body 解析失败时退回到用
 *   HTTP 状态码兜底，绝不抛「解析错误」把真正的失败原因盖掉。
 */
export async function errorFromResponse(response: Response): Promise<ApiError> {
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
    // body 不是 JSON（例如网关直接返回了 HTML 错误页）：用状态码兜底，保留 trace 头。
    traceId = response.headers.get("x-request-id");
  }
  return new ApiError(msg, code, traceId, response.status);
}
