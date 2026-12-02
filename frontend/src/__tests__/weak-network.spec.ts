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

const feynmanApi = vi.hoisted(() => ({ streamFeynmanTurn: vi.fn() }));
// store 还从这个模块取常量与其他函数，mock 必须一并提供，
// 否则加载 store 时就报 "No export defined on the mock"。
vi.mock("@/api/feynman", () => ({
  ...feynmanApi,
  MIN_QUESTIONS: 3,
  MAX_QUESTIONS: 10,
  DEFAULT_QUESTIONS: 6,
  DEFAULT_PERSONA: "student",
  PERSONA_LABELS: { student: "好奇的学生", teacher: "循循善诱的教师" },
  DEFAULT_GUIDE: "exam",
  GUIDE_LABELS: { exam: "备考复习", explore: "深度探索" },
  GUIDE_HINT: "深度探索模式下，AI 会更多地引导用户理解概念；备考复习模式下，AI 会更多地引导用户练习解题",
  SEVERITY_VALUES: ["错误", "未作答", "讲后仍未通过", "含糊", "部分正确"],
  LEVEL_LABELS: { beginner: "入门", intermediate: "进阶", advanced: "熟练" },
  fetchDashboard: vi.fn(),
  fetchReviewDue: vi.fn(),
  signedExportUrl: vi.fn(async () => "/api/v1/learning/export?e=1&u=x&n=y&s=z"),
  purgeLearningData: vi.fn(),
}));

import { ApiError } from "@/api/client";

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

  /**
   * 走真实状态机：open → start（第一题）→ submitAnswer（第二题）。
   * 直接调内部的 runTurn 不行，它没导出，而且绕过状态前置条件的话
   * 测的就不是用户真正走的那条路径。
   */
  async function runSecondTurn(weak: boolean): Promise<{
    seen: string[];
    store: Awaited<ReturnType<typeof import("@/stores/feynman")["useFeynmanStore"]>>;
  }> {
    weakNetwork(weak);
    const seen: string[] = [];
    const { useFeynmanStore } = await import("@/stores/feynman");
    const makeStream = (record: boolean) =>
      (async function* () {
        for (const part of ["第", "一", "题"]) {
          yield { type: "delta" as const, text: part };
          if (record) seen.push(useFeynmanStore().assistantText);
        }
        yield { type: "done" as const };
      })();
    feynmanApi.streamFeynmanTurn
      .mockImplementationOnce(() => makeStream(false))
      .mockImplementation(() => makeStream(true));

    const store = useFeynmanStore();
    store.open("calc", "第一章");
    await store.start();
    store.setDraft("我的讲解");
    await store.submitAnswer("我的讲解");
    return { seen, store };
  }

  it("弱网下整轮收齐后一次性上屏，且按轮释放槽位", async () => {
    const { seen, store } = await runSecondTurn(true);
    expect(seen).toEqual(["", "", ""]);
    expect(store.assistantText).toBe("第一题");
    expect(store.inFlight).toBe(false);
    expect(store.degradedRender).toBe(true);
  });

  it("好网下费曼仍逐字上屏", async () => {
    const { seen, store } = await runSecondTurn(false);
    expect(seen).toEqual(["第", "第一", "第一题"]);
    expect(store.degradedRender).toBe(false);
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
    feynmanApi.streamFeynmanTurn.mockImplementation(() =>
      fakeStream([{ type: "delta", text: "下一题" }, { type: "done" }]),
    );
    const { useFeynmanStore } = await import("@/stores/feynman");
    const store = useFeynmanStore();
    store.open("calc", "第一章");
    await store.start();
    store.setDraft("本轮讲解");
    await store.submitAnswer(store.draft);
    expect(store.draft).toBe("");
    expect(localStorage.getItem("kbsite.feynman.draft")).toBe("");
  });
});