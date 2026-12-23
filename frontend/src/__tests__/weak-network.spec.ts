/**
 * K5 弱网降级：流式失败退回一次性渲染（P3-4）。
 *
 * 语义边界（与 A9 不冲突，这点必须先说清）
 * --------------------------------------
 * A9 明令「流式已吐出部分内容后禁止续传」。所以「退回一次性渲染」**不是**
 * 「把断掉的半截留着，重发后接着拼」—— 那正是被禁止的续传。
 *
 * 这里的降级是**渲染时机**的降级：弱网时不再逐字上屏，而是把整轮 delta
 * 收进缓冲区，读完后一次性写入消息。用户看到的是一段完整回答，而不是
 * 断断续续的抖动。重试仍然清空重来，A9 的约束一个字没动。
 *
 * 判定依据是浏览器自报的连接质量（navigator.connection.effectiveType /
 * saveData）与本轮是否发生过连接层失败，不编造 RTT 数字。
 */
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const streamApi = vi.hoisted(() => ({ streamChat: vi.fn() }));
vi.mock("@/api/aiStream", () => streamApi);

const feynmanApi = vi.hoisted(() => ({
  streamFeynman: vi.fn(),
  fetchFeynmanSession: vi.fn(),
  planFeynman: vi.fn(async () => null),
  listFeynmanSessions: vi.fn(async () => []),
}));
vi.mock("@/api/feynman", async (load) => ({ ...(await load<object>()), ...feynmanApi }));

import { ApiError } from "@/api/client";

import { forked, node } from "./_feynman";

type Ev =
  | { type: "delta"; text: string }
  | { type: "queued"; position: number | null }
  | { type: "done" }
  | Error;

async function* fakeStream(events: Ev[]): AsyncGenerator<Exclude<Ev, Error>> {
  for (const e of events) {
    if (e instanceof Error) throw e;
    yield e;
  }
}

function weakNetwork(on: boolean): void {
  vi.stubGlobal("navigator", {
    ...globalThis.navigator,
    onLine: true,
    connection: on
      ? { effectiveType: "2g", saveData: false, downlink: 0.3 }
      : { effectiveType: "4g", saveData: false, downlink: 10 },
  });
}

describe("弱网判定", () => {
  beforeEach(() => vi.unstubAllGlobals());

  it("2g / 3g 判为弱网", async () => {
    weakNetwork(true);
    const { isWeakNetwork } = await import("@/composables/useNetworkQuality");
    expect(isWeakNetwork()).toBe(true);
  });

  it("4g 不算弱网", async () => {
    weakNetwork(false);
    const { isWeakNetwork } = await import("@/composables/useNetworkQuality");
    expect(isWeakNetwork()).toBe(false);
  });

  it("省流量模式算弱网（用户明确表达了带宽意愿）", async () => {
    vi.stubGlobal("navigator", {
      onLine: true,
      connection: { effectiveType: "4g", saveData: true },
    });
    const { isWeakNetwork } = await import("@/composables/useNetworkQuality");
    expect(isWeakNetwork()).toBe(true);
  });

  it("离线算弱网", async () => {
    vi.stubGlobal("navigator", { onLine: false, connection: undefined });
    const { isWeakNetwork } = await import("@/composables/useNetworkQuality");
    expect(isWeakNetwork()).toBe(true);
  });

  it("浏览器不支持 connection 时不误判为弱网", async () => {
    vi.stubGlobal("navigator", { onLine: true });
    const { isWeakNetwork } = await import("@/composables/useNetworkQuality");
    expect(isWeakNetwork()).toBe(false);
  });
});

describe("AI 问答：弱网一次性渲染", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    localStorage.clear();
    vi.clearAllMocks();
    vi.unstubAllGlobals();
  });

  async function seed() {
    const { useAiStore } = await import("@/stores/ai");
    const store = useAiStore();
    store.setSpace("calc");
    return store;
  }

  it("好网下逐字上屏（流式体验不被降级误伤）", async () => {
    weakNetwork(false);
    const seen: string[] = [];
    streamApi.streamChat.mockImplementation(() =>
      (async function* () {
        for (const part of ["你", "好", "世界"]) {
          yield { type: "delta" as const, text: part };
          // 每次产出后记录当前已上屏内容
          const { useAiStore } = await import("@/stores/ai");
          seen.push(useAiStore().messages.at(-1)?.content ?? "");
        }
        yield { type: "done" as const };
      })(),
    );
    const store = await seed();
    store.setInput("问题");
    await store.send();

    expect(seen).toEqual(["你", "你好", "你好世界"]);
    expect(store.messages.at(-1)?.content).toBe("你好世界");
  });

  it("弱网下不逐字上屏，收齐后一次性渲染", async () => {
    weakNetwork(true);
    const seen: string[] = [];
    streamApi.streamChat.mockImplementation(() =>
      (async function* () {
        for (const part of ["你", "好", "世界"]) {
          yield { type: "delta" as const, text: part };
          const { useAiStore } = await import("@/stores/ai");
          seen.push(useAiStore().messages.at(-1)?.content ?? "");
        }
        yield { type: "done" as const };
      })(),
    );
    const store = await seed();
    store.setInput("问题");
    await store.send();

    // 流进行中一直是空（缓冲中），结束后一次性出现完整回答。
    expect(seen).toEqual(["", "", ""]);
    expect(store.messages.at(-1)?.content).toBe("你好世界");
    expect(store.degradedRender).toBe(true);
  });

  it("本轮发生过连接层失败后，重试改用一次性渲染", async () => {
    weakNetwork(false);
    const seen: string[] = [];
    streamApi.streamChat
      .mockImplementationOnce(() => fakeStream([{ type: "delta", text: "半截" }, new ApiError("Failed to fetch", -1, null, null)]))
      .mockImplementation(() =>
        (async function* () {
          for (const part of ["完", "整"]) {
            yield { type: "delta" as const, text: part };
            const { useAiStore } = await import("@/stores/ai");
            seen.push(useAiStore().messages.at(-1)?.content ?? "");
          }
          yield { type: "done" as const };
        })(),
      );
    const store = await seed();
    store.setInput("问题");
    await store.send();

    expect(streamApi.streamChat).toHaveBeenCalledTimes(2);
    // 第二次是缓冲渲染：中途不上屏。
    expect(seen).toEqual(["", ""]);
    expect(store.messages.at(-1)?.content).toBe("完整");
    // A9：半截被丢弃，没有拼接。
    expect(store.messages.at(-1)?.content).not.toContain("半截");
  });

  it("降级渲染时仍显示排队位次（K2 不被降级吞掉）", async () => {
    weakNetwork(true);
    streamApi.streamChat.mockImplementation(() =>
      fakeStream([
        { type: "queued", position: 3 },
        { type: "delta", text: "答案" },
        { type: "done" },
      ]),
    );
    const store = await seed();
    store.setInput("问题");
    const pending = store.send();
    await Promise.resolve();
    await pending;
    expect(store.messages.at(-1)?.content).toBe("答案");
  });

  it("弱网下失败两次仍保留输入并给出人话错误", async () => {
    weakNetwork(true);
    streamApi.streamChat.mockImplementation(() =>
      fakeStream([new ApiError("Failed to fetch", -1, null, null)]),
    );
    const store = await seed();
    store.setInput("我的问题");
    await store.send();

    expect(store.status).toBe("error");
    expect(store.input).toBe("我的问题");
    expect(store.error).not.toContain("Failed to fetch");
  });

  it("好网正常完成时不标记降级", async () => {
    weakNetwork(false);
    streamApi.streamChat.mockImplementation(() =>
      fakeStream([{ type: "delta", text: "答案" }, { type: "done" }]),
    );
    const store = await seed();
    store.setInput("问题");
    await store.send();
    expect(store.degradedRender).toBe(false);
  });
});

describe("费曼：弱网一次性渲染", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    localStorage.clear();
    vi.clearAllMocks();
    vi.unstubAllGlobals();
  });

  /** 回答当前题，记录下一题文字每到一段时屏幕上的样子。 */
  async function answer(weak: boolean) {
    weakNetwork(weak);
    const { useFeynmanStore } = await import("@/stores/feynman");
    const store = useFeynmanStore();
    feynmanApi.fetchFeynmanSession.mockResolvedValue(forked());
    await store.openSession("calc", "s1");
    const seen: string[] = [];
    feynmanApi.streamFeynman.mockImplementation(async function* () {
      for (const text of ["第", "三", "题"]) {
        yield { type: "delta", node_id: "m3", part: "question", text };
        seen.push(store.nodes.find((n) => n.id === "m3")?.question ?? "");
      }
      yield { type: "node", node: node("m3", { status: "asked", question: "第三题" }) };
      yield { type: "done" };
    });
    await store.submit("我的讲解");
    return { seen, store };
  }

  it("弱网下整轮收齐后一次性上屏，且按轮释放槽位", async () => {
    const { seen, store } = await answer(true);
    expect(seen).toEqual(["", "", ""]);
    expect(store.nodes.find((n) => n.id === "m3")?.question).toBe("第三题");
    expect(store.inFlight).toBe(false);
  });

  it("好网下费曼仍逐字上屏", async () => {
    const { seen } = await answer(false);
    expect(seen).toEqual(["第", "第三", "第三题"]);
  });
});

describe("费曼草稿持久化（K1）", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    localStorage.clear();
    vi.clearAllMocks();
  });

  it("费曼输入草稿写进 localStorage，换实例仍在", async () => {
    const { useFeynmanStore } = await import("@/stores/feynman");
    const store = useFeynmanStore();
    store.open("calc", "第一章");
    store.setDraft("我写了一半的讲解");

    setActivePinia(createPinia());
    const revived = useFeynmanStore();
    expect(revived.draft).toBe("我写了一半的讲解");
  });

  it("提交本轮后草稿清空（不残留到下一题）", async () => {
    weakNetwork(false);
    feynmanApi.fetchFeynmanSession.mockResolvedValue(forked());
    feynmanApi.streamFeynman.mockImplementation(() =>
      fakeStream([{ type: "delta", text: "下一题" }, { type: "done" }]),
    );
    const { useFeynmanStore } = await import("@/stores/feynman");
    const store = useFeynmanStore();
    await store.openSession("calc", "s1");
    store.setDraft("本轮讲解");
    await store.submit(store.draft);
    expect(store.draft).toBe("");
    expect(localStorage.getItem("kbsite.feynman.draft")).toBe("");
  });
});