/**
 * SSE 消费层：把 `POST /api/v1/ai/chat` 的 text/event-stream 逐帧解析成事件。
 *
 * 为什么必须绕过既有的 axios 客户端
 * --------------------------------
 * `src/api/client.ts` 的 `apiPost` 返回 `Promise<T>` —— 它要等整个响应体收完才
 * resolve，且带 30s 超时。用它读 SSE 会得到「转圈很久 → 一次性全文」，正是 A1
 * 明令禁止的整段缓冲。所以这里用原生 `fetch` + `res.body.getReader()` 逐块读，
 * 只复用 client 的**约定**（基址、Bearer token、`credentials: "include"`、
 * `ApiError`/`toApiError`），不复用它的传输层。
 *
 * 为什么事件类型与后端分开定义
 * --------------------------
 * 后端 `GatewayEvent` 的字段名是它的私事；这里按**前端要渲染什么**重新定义，两边
 * 靠 wire 上的 JSON 契约对接。这样后端加一个字段不会让前端类型崩，前端也不会被迫
 * import 后端的东西。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { streamChat, type AiStreamEvent } from "@/api/aiStream";
import { setSession } from "@/api/token";

/**
 * 造一个真实的 SSE `Response`（用 ReadableStream 逐块吐字节）。
 *
 * 用真实 `Response` 而不是手写 `{body:{getReader}}` 桩，是为了让测试走生产的
 * `res.body.getReader()` / `TextDecoder` 路径 —— 桩会掩盖「分片重组」「解码」这些
 * 真正容易错的地方。
 *
 * Args:
 *   chunks: 要依次吐出的字符串片段（每片会被 TextEncoder 编码成一个字节块）。
 *   status: HTTP 状态码。
 *   contentType: 响应类型。
 *
 * Returns:
 *   Response: 可被 fetch 桩返回的响应。
 */
function sseResponse(
  chunks: string[],
  status = 200,
  contentType = "text/event-stream",
): Response {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk));
      }
      controller.close();
    },
  });
  return new Response(body, {
    status,
    headers: { "content-type": contentType },
  });
}

/**
 * 收集一个异步生成器的全部产出。
 *
 * Args:
 *   gen: 异步生成器。
 *
 * Returns:
 *   Promise<AiStreamEvent[]>: 全部事件。
 */
async function collect(gen: AsyncGenerator<AiStreamEvent>): Promise<AiStreamEvent[]> {
  const out: AiStreamEvent[] = [];
  for await (const event of gen) {
    out.push(event);
  }
  return out;
}

describe("streamChat", () => {
  /** 每个用例前给内存态塞一个访问令牌，并把 fetch 桩掉。 */
  beforeEach(() => {
    setSession("test-access-token", null);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("逐帧产出 delta 并以 done 收尾，不缓冲整段", async () => {
    // A1 的核心：每收到一帧就 yield 一帧。若实现先把流读完再逐个 yield，事件顺序
    // 仍然一样、这条也会过 —— 所以「不缓冲」由下面的分片用例与 store 的时序用例
    // 共同保证；这里先钉住最基本的「顺序与种类正确」。
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse([
          'data: {"type":"delta","text":"你"}\n\n',
          'data: {"type":"delta","text":"好"}\n\n',
          'data: {"type":"done"}\n\n',
        ]),
      ),
    );

    const events = await collect(
      streamChat({ mode: "chat", slug: "book-a", messages: [{ role: "user", content: "hi" }] }),
    );

    expect(events).toEqual([
      { type: "delta", text: "你" },
      { type: "delta", text: "好" },
      { type: "done" },
    ]);
  });

  it("以 Bearer 令牌、credentials 与正确的 body 发起 POST", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      sseResponse(['data: {"type":"done"}\n\n']),
    );
    vi.stubGlobal("fetch", fetchMock);

    await collect(
      streamChat({
        mode: "feynman",
        slug: "book-a",
        messages: [{ role: "user", content: "讲讲动量" }],
      }),
    );

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    // C4/H1：书（slug）在**路径**里，不在 body 里 —— 后端据此服务端注入 space_id，
    // body 夹带 space_id 会被拒成 400。
    expect(url).toBe("/api/v1/ai/spaces/book-a/chat");
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("include");
    expect((init.headers as Record<string, string>).Authorization).toBe(
      "Bearer test-access-token",
    );
    const body = JSON.parse(String(init.body));
    expect(body.mode).toBe("feynman");
    expect(body.messages).toEqual([{ role: "user", content: "讲讲动量" }]);
    // slug 只走路径，不得同时出现在 body 里（否则后端会 400）。
    expect(body).not.toHaveProperty("slug");
    expect(body).not.toHaveProperty("space_id");
  });

  it("slug 里的特殊字符被转义，不会截断路径", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      sseResponse(['data: {"type":"done"}\n\n']),
    );
    vi.stubGlobal("fetch", fetchMock);

    await collect(
      streamChat({
        mode: "chat",
        slug: "a/b c",
        messages: [{ role: "user", content: "hi" }],
      }),
    );

    const [url] = fetchMock.mock.calls[0] as [string];
    // 未转义的话 `a/b c` 会多出一层路径段，请求打到错误的书（或 404）。
    expect(url).toBe("/api/v1/ai/spaces/a%2Fb%20c/chat");
  });

  it("把被 TCP 切成两半的帧重组后再解析", async () => {
    // 这是流式解析最容易错的地方：ReadableStream 的分片边界与 SSE 事件边界毫无
    // 关系。若按块直接 JSON.parse，长回答里必然出现半个 JSON。
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse([
          'data: {"type":"delta","te',
          'xt":"完整的一段话"}\n\n',
          'data: {"type":"done"}\n\n',
        ]),
      ),
    );

    const events = await collect(
      streamChat({ mode: "chat", slug: "book-a", messages: [{ role: "user", content: "hi" }] }),
    );

    expect(events).toEqual([
      { type: "delta", text: "完整的一段话" },
      { type: "done" },
    ]);
  });

  it("一个字节块里含多帧时，逐帧产出而不是只取第一帧", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse([
          'data: {"type":"delta","text":"甲"}\n\ndata: {"type":"delta","text":"乙"}\n\ndata: {"type":"done"}\n\n',
        ]),
      ),
    );

    const events = await collect(
      streamChat({ mode: "chat", slug: "book-a", messages: [{ role: "user", content: "hi" }] }),
    );

    expect(events.map((e) => e.type)).toEqual(["delta", "delta", "done"]);
  });

  it("跳过心跳与坏帧，不因为一行解析失败就中断整流", async () => {
    // 真实上游会发心跳行（`: ping`）、空行，偶尔还有半个 JSON。把这些当致命错误
    // 会让用户在一次完全正常的回答里看到「中断」。
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse([
          ": keep-alive\n\n",
          "data: {坏掉的 json}\n\n",
          'data: {"type":"delta","text":"仍在工作"}\n\n',
          'data: {"type":"done"}\n\n',
        ]),
      ),
    );

    const events = await collect(
      streamChat({ mode: "chat", slug: "book-a", messages: [{ role: "user", content: "hi" }] }),
    );

    expect(events).toEqual([
      { type: "delta", text: "仍在工作" },
      { type: "done" },
    ]);
  });

  it("queued 事件的 position 为 null 时如实透传，不编造成 0", async () => {
    // A5：算不出位次时后端发 null，前端只显示「正在排队」。若这里把 null 变成
    // undefined 或 0，前端就无法区分「没有位次」和「排第一」。
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse(['data: {"type":"queued","position":null}\n\n', 'data: {"type":"done"}\n\n']),
      ),
    );

    const events = await collect(
      streamChat({ mode: "chat", slug: "book-a", messages: [{ role: "user", content: "hi" }] }),
    );

    expect(events[0]).toEqual({ type: "queued", position: null });
  });

  it("queued 事件带真实位次时透传该数字", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse(['data: {"type":"queued","position":3}\n\n', 'data: {"type":"done"}\n\n']),
      ),
    );

    const events = await collect(
      streamChat({ mode: "chat", slug: "book-a", messages: [{ role: "user", content: "hi" }] }),
    );

    expect(events[0]).toEqual({ type: "queued", position: 3 });
  });

  it("流中途的 error 事件被如实产出（K4：人话消息）", async () => {
    // A9 + K4：已经吐过内容后失败，后端在流里发一帧 error（状态码已定，改不了）。
    // 前端据此显示「回答中断，点击重试」并保留输入。
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse([
          'data: {"type":"delta","text":"前半"}\n\n',
          'data: {"type":"error","text":"回答中断，请点击重试"}\n\n',
        ]),
      ),
    );

    const events = await collect(
      streamChat({ mode: "chat", slug: "book-a", messages: [{ role: "user", content: "hi" }] }),
    );

    expect(events).toEqual([
      { type: "delta", text: "前半" },
      { type: "error", text: "回答中断，请点击重试" },
    ]);
  });

  it("非 200 响应抛出 ApiError，带上 code 与 trace_id（拒答路径）", async () => {
    // A11 拒答发生在 SSE 开始之前，所以是一个正常的 503 JSON，不是断流。前端要能
    // 把它和「流中途断了」区分开：前者显示人话拒答，后者触发静默重试。
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            code: 50300,
            msg: "AI 服务暂时不可用，请稍后重试",
            trace_id: "trace-abc",
          }),
          { status: 503, headers: { "content-type": "application/json" } },
        ),
      ),
    );

    const gen = streamChat({ mode: "chat", slug: "book-a", messages: [{ role: "user", content: "hi" }] });

    await expect(collect(gen)).rejects.toMatchObject({
      name: "ApiError",
      code: 50300,
      message: "AI 服务暂时不可用，请稍后重试",
      traceId: "trace-abc",
    });
  });

  it("网络层异常（fetch reject）也归一成 ApiError", async () => {
    // 弱网下 fetch 本身可能 reject（连接被重置）。K5 要求弱网退回一次性渲染，前提
    // 是能识别「这是网络问题」而不是「服务器拒答」。
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

    const gen = streamChat({ mode: "chat", slug: "book-a", messages: [{ role: "user", content: "hi" }] });

    await expect(collect(gen)).rejects.toMatchObject({ name: "ApiError" });
  });

  it("把 AbortSignal 透传给 fetch，以便切页/取消时真正停流", async () => {
    // 不透传 signal 的话，用户关了面板或点了「取消排队」，底层连接仍在跑、仍在烧
    // 通道槽（A5/A10 的槽位释放依赖连接关闭）。
    const fetchMock = vi.fn().mockResolvedValue(
      sseResponse(['data: {"type":"done"}\n\n']),
    );
    vi.stubGlobal("fetch", fetchMock);

    const controller = new AbortController();
    await collect(
      streamChat({
        mode: "chat",
        slug: "book-a",
        messages: [{ role: "user", content: "hi" }],
        signal: controller.signal,
      }),
    );

    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(init.signal).toBe(controller.signal);
  });

  it("delta 文本原样透传，含中文、换行与尖括号都不被再转义", async () => {
    // 后端已确保不泄 HTML；前端只负责原样显示（渲染层的转义是 MarkdownRenderer 的
    // 事）。这里若自作主张地转义，代码块里的 `<div>` 会变成 `&lt;div&gt;`。
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse([
          'data: {"type":"delta","text":"公式 $a<b$\\n换行 <div>"}\n\n',
          'data: {"type":"done"}\n\n',
        ]),
      ),
    );

    const events = await collect(
      streamChat({ mode: "chat", slug: "book-a", messages: [{ role: "user", content: "hi" }] }),
    );

    expect(events[0]).toEqual({ type: "delta", text: "公式 $a<b$\n换行 <div>" });
  });
});
