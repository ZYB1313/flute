/**
 * SSE 三通道的登录失效回归：401 先静默刷新并重放一次，刷新失败才终态报错。
 *
 * 根因：aiStream / quiz / feynman 的 SSE 用原生 fetch，绕过了 client.ts 的
 * axios 拦截器（静默刷新 + 重放）。访问令牌 15 分钟过期后，一次正常的问答
 * 会被直接判成「登录状态已失效」。本文件对三个通道各钉两条：
 *
 * - 401 → 刷新成功 → 用新令牌重放**一次**，流正常产出；
 * - 401 → 刷新被拒 → 不重放，抛人话 ApiError（现有失效流程）。
 *
 * 刷新链路走**真实**的 client.ts（doRefresh/tryRefresh），网络由 axios 适配器
 * 桩接管（与 session-refresh.spec 同款）；SSE 的 fetch 由全局桩接管。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AxiosRequestConfig } from "axios";

import { streamChat } from "@/api/aiStream";
import { http } from "@/api/client";
import { streamFeynmanTurn } from "@/api/feynman";
import { streamQuiz } from "@/api/quiz";
import { clearTokens, getAccessToken, setSession } from "@/api/token";

const STORED = {
  id: "u1",
  email: "reader@example.com",
  role: "user",
  license_status: "active",
  license_expire_at: null,
};

const REFRESH_OK = {
  code: 0,
  data: { access_token: "fresh-access", expires_in: 900, user: STORED },
};

/** 一个最小的 SSE 响应（一帧 delta + done）。 */
function sseOk(): Response {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(encoder.encode('data: {"type":"delta","text":"好"}\n\n'));
      controller.enqueue(encoder.encode('data: {"type":"done"}\n\n'));
      controller.close();
    },
  });
  return new Response(body, {
    status: 200,
    headers: { "content-type": "text/event-stream" },
  });
}

/** 401 的 JSON 错误体（SSE 开始前的未授权响应）。 */
function unauthorized(): Response {
  return new Response(JSON.stringify({ code: 40101, msg: "登录状态已失效：请重新登录" }), {
    status: 401,
    headers: { "content-type": "application/json" },
  });
}

/** 刷新端点的路由结果："ok" 签发新令牌；"refused" 服务端拒绝会话。 */
function stubRefresh(verdict: "ok" | "refused"): string[] {
  const calls: string[] = [];
  http.defaults.adapter = async (config) => {
    calls.push(config.url ?? "");
    const response = {
      data: verdict === "ok" ? REFRESH_OK : { code: 40103, msg: "会话已撤销" },
      status: verdict === "ok" ? 200 : 401,
      statusText: "",
      headers: {},
      config,
    };
    if (response.status >= 400) {
      const err = new Error("HTTP 401") as Error & {
        isAxiosError: boolean;
        response: typeof response;
        config: AxiosRequestConfig;
      };
      err.isAxiosError = true;
      err.response = response;
      err.config = config;
      throw err;
    }
    return response;
  };
  return calls;
}

/** 收集生成器全部产出。 */
async function collect<T>(gen: AsyncGenerator<T>): Promise<T[]> {
  const out: T[] = [];
  for await (const item of gen) out.push(item);
  return out;
}

/** 三个通道的最小调用参数（各自的生成器入口）。 */
const CHANNELS: Array<{ name: string; open: () => AsyncGenerator<unknown> }> = [
  {
    name: "AI 问答 streamChat",
    open: () =>
      streamChat({ mode: "chat", slug: "book-a", messages: [{ role: "user", content: "hi" }] }),
  },
  {
    name: "命题 streamQuiz",
    open: () => streamQuiz({ slug: "book-a", sessionType: "diagnostic", chapter: "极限" }),
  },
  {
    name: "费曼 streamFeynmanTurn",
    open: () =>
      streamFeynmanTurn({
        slug: "book-a",
        chapter: "极限",
        level: "beginner",
        questionCount: 6,
        turnIndex: 0,
        userText: "",
        history: [],
        closing: false,
        roundId: "r1",
        persona: "student",
      }),
  },
];

beforeEach(() => {
  localStorage.clear();
  clearTokens();
  setSession("stale-access", STORED);
  vi.clearAllMocks();
});

afterEach(() => {
  vi.unstubAllGlobals();
  clearTokens();
  localStorage.clear();
});

describe.each(CHANNELS)("SSE 401 静默刷新：$name", ({ open }) => {
  it("401 后刷新成功：带新令牌重放一次，流正常产出", async () => {
    const refreshCalls = stubRefresh("ok");
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(unauthorized())
      .mockResolvedValueOnce(sseOk());
    vi.stubGlobal("fetch", fetchMock);

    const events = await collect(open());

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(refreshCalls.filter((u) => u === "/auth/refresh").length).toBe(1);
    // 重放必须带刷新后的新令牌，而不是复用过期令牌。
    const replayInit = fetchMock.mock.calls[1][1] as RequestInit;
    expect((replayInit.headers as Record<string, string>).Authorization).toBe(
      "Bearer fresh-access",
    );
    expect(getAccessToken()).toBe("fresh-access");
    expect(events.some((e) => (e as { type: string }).type === "delta")).toBe(true);
  });

  it("刷新被服务端拒绝：不重放，抛人话 ApiError（现有失效流程）", async () => {
    stubRefresh("refused");
    const fetchMock = vi.fn().mockResolvedValue(unauthorized());
    vi.stubGlobal("fetch", fetchMock);

    await expect(collect(open())).rejects.toMatchObject({
      name: "ApiError",
      httpStatus: 401,
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("重放后仍 401：只重放一次，不死循环", async () => {
    stubRefresh("ok");
    const fetchMock = vi.fn().mockResolvedValue(unauthorized());
    vi.stubGlobal("fetch", fetchMock);

    await expect(collect(open())).rejects.toMatchObject({ name: "ApiError" });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});