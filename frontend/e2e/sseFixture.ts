/**
 * 可控 SSE 装置（仅测试用）。
 *
 * 为什么不能用 page.route().fulfill()
 * ----------------------------------
 * `fulfill` 一次性写完响应体就**关闭连接**。而排队态的语义是「连接保持打开、
 * 服务端还没开始出字」——用 fulfill 发一个 queued 帧，浏览器读完就 EOF，
 * store 立刻走到终态，排队 UI 只存在一个 microtask，截图必然拍不到。
 *
 * 真实的排队/中断需要一个**能保持打开、由测试决定何时写下一帧或断开**的连接。
 * 这里用 Playwright 的 route.fetch 无法做到，所以起一个真实的 Node HTTP 服务，
 * 让页面直接请求它；测试通过句柄逐帧写入或主动断开。
 *
 * 这不是"伪造 UI"：页面、组件、store 全是真的，只有上游被替换成可控服务，
 * 与真实网关在弱网/排队下的行为一致。
 */
import { createServer, type Server, type ServerResponse } from "node:http";
import { AddressInfo } from "node:net";

/** 一条被测试接管的 SSE 连接。 */
export interface SseHandle {
  /** 写一帧（自动补 data: 前缀与空行）。 */
  send: (payload: Record<string, unknown>) => void;
  /** 写多帧。 */
  sendMany: (payloads: Record<string, unknown>[]) => void;
  /** 正常结束（写 done 后关闭）。 */
  finish: () => void;
  /** 模拟连接中断：不写 done 直接销毁 socket。 */
  abort: () => void;
  /** 什么都不做，保持连接打开（排队态用）。 */
  hold: () => void;
}

/** 每条连接到来时的处置策略。 */
export type SseScript = (handle: SseHandle, attempt: number) => void;

export interface SseFixture {
  /** 形如 http://127.0.0.1:PORT 的根地址。 */
  origin: string;
  /** 已接受的连接数（用于断言重试次数）。 */
  attempts: () => number;
  close: () => Promise<void>;
}

/**
 * 启动一个只服务 SSE 的本地服务器。
 *
 * Args:
 *   script: 每条连接到来时执行的动作。
 *
 * Returns:
 *   SseFixture: 地址、连接计数与关闭方法。
 */
export async function startSseFixture(script: SseScript): Promise<SseFixture> {
  let count = 0;
  const sockets = new Set<ServerResponse>();

  const server: Server = createServer((req, res) => {
    count += 1;
    const attempt = count;
    sockets.add(res);

    res.writeHead(200, {
      "Content-Type": "text/event-stream; charset=utf-8",
      "Cache-Control": "no-cache, no-transform",
      Connection: "keep-alive",
      // 页面在 5173，这里在随机端口，必须放行跨域。
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Headers": "*",
      "Access-Control-Allow-Methods": "POST, OPTIONS",
      "X-Accel-Buffering": "no",
    });
    // 立刻 flush 头部，让 fetch 拿到 response 并开始读 body。
    res.flushHeaders();

    const handle: SseHandle = {
      send: (payload) => {
        if (!res.writableEnded) res.write(`data: ${JSON.stringify(payload)}\n\n`);
      },
      sendMany: (payloads) => payloads.forEach((p) => handle.send(p)),
      finish: () => {
        handle.send({ type: "done" });
        if (!res.writableEnded) res.end();
      },
      abort: () => {
        // destroy 而不是 end：end 是正常 EOF，前端会当成"流自然结束"；
        // destroy 才制造真正的连接层错误，触发 A9 的重试路径。
        res.destroy();
      },
      hold: () => {
        /* 故意什么都不做：连接保持打开，前端停在排队/等待态。 */
      },
    };

    // 让脚本在下一个 tick 跑，确保头部已经发出去。
    setImmediate(() => script(handle, attempt));

    req.on("close", () => sockets.delete(res));
  });

  // OPTIONS 预检：fetch 带 content-type: application/json 会先发预检。
  server.on("request", (req, res) => {
    if (req.method === "OPTIONS") {
      res.writeHead(204, {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Headers": "*",
        "Access-Control-Allow-Methods": "POST, OPTIONS",
      });
      res.end();
    }
  });

  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;

  return {
    origin: `http://127.0.0.1:${port}`,
    attempts: () => count,
    close: () =>
      new Promise<void>((resolve) => {
        sockets.forEach((s) => s.destroy());
        sockets.clear();
        server.close(() => resolve());
      }),
  };
}