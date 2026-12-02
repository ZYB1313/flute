/**
 * AI store 状态机：门禁 6「流式中途断连 → 前端静默重试一次 → 用户无感 → 输入不丢」。
 *
 * 为什么状态机的测试比组件测试更重要
 * --------------------------------
 * 门禁 6 考的三件事全是**时序与状态转移**，不是渲染：断连发生在吐了一半内容之后、
 * 重试要恰好一次、重试期间输入不能被清、二次失败才提示。这些用组件测试去点按钮
 * 很难稳定复现（要模拟「流吐到一半 reject」），而直接驱动 store 的 action 是确定
 * 性的。所以这里 mock 掉 `@/api/aiStream`，用一个可编程的假生成器精确控制「什么时候
 * 吐 delta、什么时候断」。
 *
 * A9「禁止续传」在这里的落地
 * ------------------------
 * 断连后**不**从断点接着要（那会产生重复内容），而是丢弃已累积的半截回答、把整个
 * 请求重发一次。「静默」= 不弹错误、不需要用户操作；「无感」= 用户只看到回答最终
 * 出现，看不到中间断过一次。只有重发**也**失败，才转成 error 态、显示「回答中断，
 * 点击重试」，并且**保留用户输入**（K1 草稿不丢）。
 */

import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import type { AiStreamEvent } from "@/api/aiStream";

// mock 掉 SSE 层：store 测试不该真的发 fetch，而要能精确编排「吐几帧、何时断」。
vi.mock("@/api/aiStream", () => ({
  streamChat: vi.fn(),
}));

import { streamChat } from "@/api/aiStream";
import { useAiStore } from "@/stores/ai";

const mockedStreamChat = vi.mocked(streamChat);

const DRAFT_KEY = "kbsite.ai.draft";

/**
 * 造一个把给定事件依次吐出的假 SSE 生成器。
 *
 * Args:
 *   events: 要产出的事件；若某一项是 Error 实例，则在该处抛它（模拟断连）。
 *
 * Returns:
 *   AsyncGenerator<AiStreamEvent>: 假流。
 */
function fakeStream(events: (AiStreamEvent | Error)[]): AsyncGenerator<AiStreamEvent> {
  return (async function* () {
    for (const item of events) {
      if (item instanceof Error) {
        throw item;
      }
      yield item;
    }
  })();
}

/** 一个「连接层失败」的错误，与 `streamChat` 网络异常归一后的形状一致（code = -1）。 */
function networkError(): ApiError {
  return new ApiError("Failed to fetch", -1, null, null);
}

/**
 * 挂起直到被 abort（健壮版）。
 *
 * 必须先检查 `signal.aborted` 再挂监听器：真实的 `fetch` 对**已经**中止的信号会立即
 * 拒绝，而裸的 `addEventListener("abort", ...)` 对已 aborted 的信号**不会补发**事件
 * —— 那样生成器会永久挂起。store 里「设 status=streaming → 循环」是同步的，而
 * `waitFor` 一看到 streaming 就可能立刻 `cancel()`，恰好落在「已 yield 但还没挂上
 * 监听器」的窗口里。这个助手复刻 fetch 的正确语义，消除该竞态。
 *
 * Args:
 *   signal: 取消信号。
 *
 * Returns:
 *   Promise<void>: abort 时（或已 abort、或无信号时）resolve。
 */
function hangUntilAbort(signal?: AbortSignal): Promise<void> {
  return new Promise<void>((resolve) => {
    if (!signal || signal.aborted) {
      resolve();
      return;
    }
    signal.addEventListener("abort", () => resolve(), { once: true });
  });
}

beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
  mockedStreamChat.mockReset();
  // 发送前提：必须已进入某本书（C4 检索按书过滤，后端 slug 是必填路径参数）。
  // 大多数用例考的是重试/取消状态机，与「在哪本书」无关，所以在这里统一给一个。
  // 少数用例（草稿恢复）会自行 setActivePinia 重建 store，不受这里影响、也不发送。
  useAiStore().setSpace("book-a");
});

describe("ai store 草稿持久化（K1：输入不丢）", () => {
  it("输入即写入 localStorage 草稿", () => {
    const store = useAiStore();
    store.setInput("今天想问的问题");

    expect(localStorage.getItem(DRAFT_KEY)).toBe("今天想问的问题");
    expect(store.input).toBe("今天想问的问题");
  });

  it("新建 store 时从 localStorage 恢复草稿（刷新不丢）", () => {
    localStorage.setItem(DRAFT_KEY, "刷新前打的字");
    // 重新激活一个 pinia，模拟刷新后 store 重建。
    setActivePinia(createPinia());
    const store = useAiStore();

    expect(store.input).toBe("刷新前打的字");
  });

  it("草稿损坏（非法 JSON 之外的脏值）时不崩，回退为空", () => {
    // 草稿存的是纯字符串，这里模拟一个超长/异常值也不会让 store 构造抛错。
    localStorage.setItem(DRAFT_KEY, "x".repeat(100000));
    setActivePinia(createPinia());

    expect(() => useAiStore()).not.toThrow();
  });

  it("localStorage 不可用时 setInput 不抛（隐私模式）", () => {
    const store = useAiStore();
    const spy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("QuotaExceeded");
    });

    expect(() => store.setInput("写不进去也不该崩")).not.toThrow();
    expect(store.input).toBe("写不进去也不该崩");
    spy.mockRestore();
  });
});

describe("ai store 多轮历史保留（1.2.1 任务七）", () => {
  it("关闭重开（同书 setSpace 同值）历史轮次不丢", async () => {
    const store = useAiStore();
    mockedStreamChat.mockReturnValue(
      fakeStream([
        { type: "delta", text: "第一轮回答" },
        { type: "done" },
      ]),
    );
    store.setInput("第一轮问题");
    await store.send();
    expect(store.messages).toHaveLength(2);

    // 关闭边栏不清 ai.messages（AiDock 只关容器）；重开 setSpace 同值直接 return。
    store.setSpace("book-a");
    expect(store.messages).toHaveLength(2);
    expect(store.messages[0].content).toBe("第一轮问题");
  });

  it("刷新（store 重建）后按书恢复多轮历史", async () => {
    const store = useAiStore();
    mockedStreamChat.mockReturnValue(
      fakeStream([
        { type: "delta", text: "回答甲" },
        { type: "done" },
      ]),
    );
    store.setInput("问题甲");
    await store.send();
    mockedStreamChat.mockReturnValue(
      fakeStream([
        { type: "delta", text: "回答乙" },
        { type: "done" },
      ]),
    );
    store.setInput("问题乙");
    await store.send();
    expect(store.messages).toHaveLength(4);

    // 模拟刷新：重建 pinia，再进同一本书。
    setActivePinia(createPinia());
    const fresh = useAiStore();
    fresh.setSpace("book-a");
    expect(fresh.messages).toHaveLength(4);
    expect(fresh.messages.map((m) => m.content)).toEqual([
      "问题甲",
      "回答甲",
      "问题乙",
      "回答乙",
    ]);
  });

  it("换书不串味：新书历史独立，切回旧书恢复", async () => {
    const store = useAiStore();
    mockedStreamChat.mockReturnValue(
      fakeStream([
        { type: "delta", text: "A书回答" },
        { type: "done" },
      ]),
    );
    store.setInput("A书问题");
    await store.send();

    store.setSpace("book-b");
    expect(store.messages).toHaveLength(0);

    store.setSpace("book-a");
    expect(store.messages).toHaveLength(2);
    expect(store.messages[0].content).toBe("A书问题");
  });

  it("显式 reset（新对话）清历史且不被持久化复活", async () => {
    const store = useAiStore();
    mockedStreamChat.mockReturnValue(
      fakeStream([
        { type: "delta", text: "旧回答" },
        { type: "done" },
      ]),
    );
    store.setInput("旧问题");
    await store.send();
    store.reset(true); // 显式「新对话」：连持久化一起清
    expect(store.messages).toHaveLength(0);

    setActivePinia(createPinia());
    const fresh = useAiStore();
    fresh.setSpace("book-a");
    expect(fresh.messages).toHaveLength(0);
  });
});

describe("ai store 正常流（idle → streaming → done）", () => {
  it("发送后进入 streaming，delta 累积进当前回答，done 后转 idle", async () => {
    mockedStreamChat.mockReturnValue(
      fakeStream([
        { type: "delta", text: "你" },
        { type: "delta", text: "好" },
        { type: "done" },
      ]),
    );
    const store = useAiStore();
    store.setInput("hi");

    await store.send();

    // 最后一条 assistant 回答是两段 delta 的拼接。
    const last = store.messages[store.messages.length - 1];
    expect(last.role).toBe("assistant");
    expect(last.content).toBe("你好");
    expect(store.status).toBe("idle");
    expect(store.error).toBeNull();
  });

  it("发送成功后清空输入框与草稿，但用户消息进入历史", async () => {
    mockedStreamChat.mockReturnValue(fakeStream([{ type: "delta", text: "答" }, { type: "done" }]));
    const store = useAiStore();
    store.setInput("问题");

    await store.send();

    expect(store.input).toBe("");
    expect(localStorage.getItem(DRAFT_KEY)).toBe("");
    expect(store.messages.some((m) => m.role === "user" && m.content === "问题")).toBe(true);
  });

  it("空输入不发送、不发请求", async () => {
    const store = useAiStore();
    store.setInput("   ");

    await store.send();

    expect(mockedStreamChat).not.toHaveBeenCalled();
    expect(store.status).toBe("idle");
  });

  it("queued 事件更新位次（K2：排队显示），排到后位次清空", async () => {
    // 先吐 queued(3)，然后挂起，直到测试 abort —— 否则流会立刻 done，status 在
    // waitFor 观察到 queued 之前就翻回 idle，测试变成赌时序（flaky）。挂起让「排队
    // 中」这个状态可被确定性地观察。
    //
    // `let release!:` 的定值断言是必需的：Promise executor 同步执行，所以 release 在
    // Promise 构造返回时一定已赋值。写成 `let release: (() => void) | null = null`
    // 会让 TS 把 release 收窄成 null，`release?.()` 变成对 never 调用而报 TS2349。
    let release!: () => void;
    const hang = new Promise<void>((resolve) => {
      release = resolve;
    });
    mockedStreamChat.mockReturnValue(
      (async function* () {
        yield { type: "queued", position: 3 } as AiStreamEvent;
        await hang;
      })(),
    );
    const store = useAiStore();
    store.setInput("hi");

    const pending = store.send();
    await vi.waitFor(() => expect(store.queuePosition).toBe(3));
    expect(store.status).toBe("queued");

    release();
    await pending;
  });

  it("queued 的 position 为 null 时，状态是排队但位次未知（A5：不编数字）", async () => {
    let release!: () => void;
    const hang = new Promise<void>((resolve) => {
      release = resolve;
    });
    mockedStreamChat.mockReturnValue(
      (async function* () {
        yield { type: "queued", position: null } as AiStreamEvent;
        await hang;
      })(),
    );
    const store = useAiStore();
    store.setInput("hi");

    const pending = store.send();
    await vi.waitFor(() => expect(store.status).toBe("queued"));
    expect(store.queuePosition).toBeNull();

    release();
    await pending;
  });
});

describe("ai store 门禁 6：中途断连静默重试一次", () => {
  it("吐了一半内容后断连，自动重发一次且不弹错误（用户无感）", async () => {
    // 第一次：吐「前半」后网络断。第二次：完整成功。
    mockedStreamChat
      .mockReturnValueOnce(fakeStream([{ type: "delta", text: "前半" }, networkError()]))
      .mockReturnValueOnce(fakeStream([{ type: "delta", text: "完整回答" }, { type: "done" }]));
    const store = useAiStore();
    store.setInput("问题");

    await store.send();

    expect(mockedStreamChat).toHaveBeenCalledTimes(2);
    // 重试成功：半截的「前半」被丢弃，最终回答是重试那次的完整内容。
    const last = store.messages[store.messages.length - 1];
    expect(last.content).toBe("完整回答");
    expect(store.error).toBeNull();
    expect(store.status).toBe("idle");
  });

  it("重试时重发的是同一份用户输入（输入不丢）", async () => {
    mockedStreamChat
      .mockReturnValueOnce(fakeStream([networkError()]))
      .mockReturnValueOnce(fakeStream([{ type: "delta", text: "答" }, { type: "done" }]));
    const store = useAiStore();
    store.setInput("原始问题");

    await store.send();

    // 两次调用携带的 messages 里，用户内容都是「原始问题」。
    const firstCall = mockedStreamChat.mock.calls[0][0];
    const secondCall = mockedStreamChat.mock.calls[1][0];
    expect(firstCall.messages.at(-1)?.content).toBe("原始问题");
    expect(secondCall.messages.at(-1)?.content).toBe("原始问题");
  });

  it("只重试一次：两次都断连就停，不再无限重发", async () => {
    mockedStreamChat
      .mockReturnValueOnce(fakeStream([{ type: "delta", text: "半截" }, networkError()]))
      .mockReturnValueOnce(fakeStream([networkError()]));
    const store = useAiStore();
    store.setInput("问题");

    await store.send();

    expect(mockedStreamChat).toHaveBeenCalledTimes(2);
  });

  it("两次都失败后提示「回答中断，点击重试」，且输入被保留（K1）", async () => {
    mockedStreamChat
      .mockReturnValueOnce(fakeStream([networkError()]))
      .mockReturnValueOnce(fakeStream([networkError()]));
    const store = useAiStore();
    store.setInput("不能丢的问题");

    await store.send();

    expect(store.status).toBe("error");
    expect(store.error).toContain("回答中断");
    // 关键：失败后输入回到输入框，草稿也在 —— 用户不必重打一遍。
    expect(store.input).toBe("不能丢的问题");
    expect(localStorage.getItem(DRAFT_KEY)).toBe("不能丢的问题");
  });

  it("流内 error 帧（已展示内容后失败）直接转 error 态，不触发静默重试", async () => {
    // A9 区分两种失败：连接层断了 → 可静默重试；流里发来 error 帧 → 后端已经明确
    // 说「这次答不完」，重试同一请求也是同样结果，所以不重试，直接提示。
    mockedStreamChat.mockReturnValueOnce(
      fakeStream([{ type: "delta", text: "前半" }, { type: "error", text: "回答中断，请点击重试" }]),
    );
    const store = useAiStore();
    store.setInput("问题");

    await store.send();

    expect(mockedStreamChat).toHaveBeenCalledTimes(1);
    expect(store.status).toBe("error");
    expect(store.error).toContain("回答中断");
  });

  it("A11 拒答（非流式的 503 ApiError）不静默重试，直接显示人话拒答", async () => {
    // 拒答是「没有可用通道」，重试同一请求不会凭空变出通道，所以不重试；而它是个
    // 正常的业务错误（code=50300），要原样显示后端的人话消息，不是「回答中断」。
    //
    // 用 fakeStream 抛 ApiError，而不是 mockRejectedValueOnce：真实的 streamChat 是
    // async generator，错误在**迭代时**抛出，不是调用时。若 mock 成一个 rejected
    // promise，它根本不是 async-iterable，for-await 会抛 TypeError 被误判成网络错误
    // 而去重试 —— 那就测不到「拒答不重试」了。
    mockedStreamChat.mockReturnValueOnce(
      fakeStream([new ApiError("AI 服务暂时不可用，请稍后重试", 50300, "trace-1", 503)]),
    );
    const store = useAiStore();
    store.setInput("问题");

    await store.send();

    expect(mockedStreamChat).toHaveBeenCalledTimes(1);
    expect(store.status).toBe("error");
    expect(store.error).toBe("AI 服务暂时不可用，请稍后重试");
  });
});

describe("ai store 取消与重置", () => {
  it("cancel 中止当前流并回到 idle", async () => {
    // 一个永不结束的流：cancel 通过 AbortController 让它停下。
    let capturedSignal: AbortSignal | undefined;
    mockedStreamChat.mockImplementation((params) => {
      capturedSignal = params.signal;
      return (async function* () {
        yield { type: "delta", text: "开" } as AiStreamEvent;
        await hangUntilAbort(params.signal);
      })();
    });
    const store = useAiStore();
    store.setInput("hi");

    const pending = store.send();
    await vi.waitFor(() => expect(store.status).toBe("streaming"));
    store.cancel();
    await pending;

    expect(capturedSignal?.aborted).toBe(true);
    expect(store.status).toBe("idle");
  });

  it("cancel 后输入不丢（K2：取消排队不丢草稿）", async () => {
    mockedStreamChat.mockImplementation((params) => {
      return (async function* () {
        await hangUntilAbort(params.signal);
      })();
    });
    const store = useAiStore();
    store.setInput("排队中的问题");

    const pending = store.send();
    await vi.waitFor(() => expect(store.status).toBe("streaming"));
    store.cancel();
    await pending;

    expect(store.input).toBe("排队中的问题");
  });

  it("reset 清空对话与错误，回到初始态", async () => {
    mockedStreamChat.mockReturnValue(fakeStream([{ type: "delta", text: "答" }, { type: "done" }]));
    const store = useAiStore();
    store.setInput("hi");
    await store.send();
    expect(store.messages.length).toBeGreaterThan(0);

    store.reset();

    expect(store.messages).toEqual([]);
    expect(store.error).toBeNull();
    expect(store.status).toBe("idle");
  });
});

describe("ai store 按书检索（C4）", () => {
  it("未进入任何书时不发送请求（slug 是后端必填路径参数）", async () => {
    const store = useAiStore();
    store.setSpace(null); // 覆盖 beforeEach 里设的 book-a
    store.setInput("问题");

    await store.send();

    expect(mockedStreamChat).not.toHaveBeenCalled();
    expect(store.status).toBe("idle");
  });

  it("发送时把当前书的 slug 传给 streamChat", async () => {
    mockedStreamChat.mockReturnValue(fakeStream([{ type: "delta", text: "答" }, { type: "done" }]));
    const store = useAiStore();
    store.setSpace("book-z");
    store.setInput("问题");

    await store.send();

    expect(mockedStreamChat).toHaveBeenCalledTimes(1);
    expect(mockedStreamChat.mock.calls[0][0].slug).toBe("book-z");
  });

  it("切换书籍即清空对话（上一本书的检索段/画像不能串到这本书）", async () => {
    mockedStreamChat.mockReturnValue(fakeStream([{ type: "delta", text: "答" }, { type: "done" }]));
    const store = useAiStore();
    store.setSpace("book-a");
    store.setInput("问题");
    await store.send();
    expect(store.messages.length).toBeGreaterThan(0);

    store.setSpace("book-b");

    expect(store.spaceSlug).toBe("book-b");
    expect(store.messages).toEqual([]);
    expect(store.status).toBe("idle");
  });
});
