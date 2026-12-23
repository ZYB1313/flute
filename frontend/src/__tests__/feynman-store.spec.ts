/**
 * 费曼 store（v3.3.0）：服务端镜像、焦点与断流恢复。
 */
import { flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  planFeynman: vi.fn(),
  listFeynmanSessions: vi.fn(),
  startFeynmanSession: vi.fn(),
  fetchFeynmanSession: vi.fn(),
  stopFeynmanSession: vi.fn(),
  openFeynmanBranch: vi.fn(),
  streamFeynman: vi.fn(),
}));
vi.mock("@/api/feynman", async (load) => ({ ...(await load<object>()), ...api }));

import { ApiError } from "@/api/client";
import { useFeynmanStore } from "@/stores/feynman";

import { done, emit, forked, node, round } from "./_feynman";

const PLAN = {
  question_count: 3,
  point_count: 3,
  slots: [{ points: ["夹逼准则"], chapter: "函数极限" }],
  skipped: [],
};

beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
  for (const fn of Object.values(api)) fn.mockReset();
  api.planFeynman.mockResolvedValue(PLAN);
  api.listFeynmanSessions.mockResolvedValue([]);
});

async function opened(session = forked()) {
  const store = useFeynmanStore();
  api.fetchFeynmanSession.mockResolvedValue(session);
  await store.openSession("book-a", session.id);
  return store;
}

describe("开轮", () => {
  it("选章节只预告题数，不建会话；开始后立刻出第一题", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "函数极限");
    await flushPromises();
    expect(store.plan?.question_count).toBe(3);
    expect(api.startFeynmanSession).not.toHaveBeenCalled();

    api.startFeynmanSession.mockResolvedValue(round());
    api.streamFeynman.mockImplementation(() =>
      emit(
        { type: "delta", node_id: "m1", part: "question", text: "第一题？" },
        { type: "node", node: node("m1", { status: "asked", question: "第一题？" }) },
        done,
      ),
    );
    await store.start();
    expect(api.startFeynmanSession.mock.calls[0]?.[1]).toEqual({
      chapters: ["函数极限"],
      level: "beginner",
      persona: "student",
      guide: "exam",
    });
    expect(api.streamFeynman.mock.calls[0]?.slice(0, 4)).toEqual(["book-a", "s1", "question", null]);
    expect(store.currentMain?.question).toBe("第一题？");
    expect(store.progressLabel).toBe("第 1/3 题");
    expect(store.inFlight).toBe(false);
  });

  it("正在看习题页时不预选它；换章节时迟到的旧预告不覆盖新的", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "02-极限练习");
    expect(store.chapters).toEqual([]);

    let late: (v: unknown) => void = () => undefined;
    api.planFeynman.mockReturnValueOnce(new Promise((r) => (late = r)));
    const first = store.setChapters(["甲"]);
    await store.setChapters(["乙"]);
    late({ ...PLAN, question_count: 9 });
    await first;
    expect(store.plan?.question_count).toBe(3);
  });

  it("设置页提示上次没学完的一轮", async () => {
    api.listFeynmanSessions.mockResolvedValue([
      round({ id: "old", status: "completed" }),
      round({ id: "half" }),
    ]);
    const store = useFeynmanStore();
    store.open("book-a");
    await flushPromises();
    expect(store.unfinished?.id).toBe("half");
  });
});

describe("主线", () => {
  it("回答提交到当前题；判定、分叉、下一题逐帧落到各自节点", async () => {
    const start = round();
    start.nodes[0] = node("m1", { status: "asked", question: "第一题？" });
    const store = await opened(start);
    store.setDraft("我的讲解");
    const seen: string[] = [];
    api.streamFeynman.mockImplementation(async function* () {
      seen.push(store.pendingText);
      yield {
        type: "node",
        node: node("m1", { status: "judged", verdict: "wrong", answer: "我的讲解" }),
      };
      yield {
        type: "node",
        node: node("b1", { kind: "branch", parent_id: "m1", status: "open", ordinal: 4 }),
      };
      seen.push(store.forkChoice?.id ?? "none", store.pendingText);
      yield { type: "delta", node_id: "m1", part: "feedback", text: "说反了" };
      yield { type: "delta", node_id: "m2", part: "question", text: "第二题？" };
      seen.push(store.lastJudged?.feedback ?? "", store.currentMain?.question ?? "");
      yield done;
    });
    await store.submit("  我的讲解 ");
    expect(api.streamFeynman.mock.calls[0]?.slice(2, 4)).toEqual(["nodes/m1/answer", "我的讲解"]);
    // 分叉在点评到达前就能看到；原话被服务端节点接管后不再重复显示。
    expect(seen).toEqual(["我的讲解", "b1", "", "说反了", "第二题？"]);
    expect(store.draft).toBe("");
    expect(store.currentMain?.id).toBe("m2");
  });

  it("选「继续主线」后不再追着问，分叉仍留在树上", async () => {
    const store = await opened();
    expect(store.forkChoice?.id).toBe("b1");
    store.deferFork("b1");
    expect(store.forkChoice).toBeNull();
    expect(store.openBranches.map((n) => n.id)).toEqual(["b1"]);
  });

  it("额度用完等服务端拒绝：提示原话，草稿不丢", async () => {
    const store = await opened();
    store.setDraft("写了很久");
    api.streamFeynman.mockImplementation(async function* () {
      throw new ApiError("今日试用额度已用完", 42901, null, 429);
    });
    await store.submit("写了很久");
    expect(store.error).toBe("今日试用额度已用完");
    expect(store.draft).toBe("写了很久");
    expect(store.inFlight).toBe(false);
  });
});

describe("断流恢复：以服务端为准", () => {
  it("判定前断：重试重交同一份回答", async () => {
    const lost = forked();
    lost.nodes[1] = node("m2", { ordinal: 2, status: "asked", question: "第二题？", answer: "答过" });
    const store = await opened(lost);
    api.streamFeynman.mockImplementationOnce(() => emit({ type: "error", text: "回答中断" }));
    await store.submit("答过");
    expect(store.error).toBe("回答中断");
    api.streamFeynman.mockImplementation(() => emit(done));
    await store.retry();
    expect(api.streamFeynman.mock.calls[1]?.slice(2, 4)).toEqual(["nodes/m2/answer", "答过"]);
  });

  it("判定后断：重试只补下一题", async () => {
    const half = forked();
    half.nodes[1] = node("m2", { ordinal: 2 });
    const store = await opened(half);
    api.streamFeynman.mockImplementation(() => emit(done));
    await store.retry();
    expect(api.streamFeynman.mock.calls[0]?.[2]).toBe("question");
  });

  it("流没有正常收尾也算中断，不假装成功", async () => {
    const store = await opened();
    api.streamFeynman.mockImplementation(() => emit());
    await store.submit("讲解");
    expect(store.error).toContain("中断");
  });
});

describe("分叉", () => {
  it("进入没聊过的分叉由导师先开口；之后发言走分叉，回主线原题还在", async () => {
    const store = await opened();
    api.streamFeynman.mockImplementation(() => emit(done));
    await store.focusOn("b1");
    expect(api.streamFeynman.mock.calls[0]?.slice(2, 4)).toEqual(["nodes/b1/turn", ""]);
    await store.submit("为什么要相等？");
    expect(api.streamFeynman.mock.calls[1]?.slice(2, 4)).toEqual(["nodes/b1/turn", "为什么要相等？"]);
    await store.focusOn(null);
    expect(store.currentMain?.question).toBe("第二题？");
    expect(api.streamFeynman).toHaveBeenCalledTimes(2);
  });

  it("从任意节点带着问题自己开分叉", async () => {
    const store = await opened();
    api.openFeynmanBranch.mockResolvedValue(node("b2", { kind: "branch", parent_id: "m1" }));
    api.streamFeynman.mockImplementation(() => emit(done));
    await store.branchFrom("m1", "这个准则在生活里有没有什么直观的例子");
    expect(api.openFeynmanBranch.mock.calls[0]?.[2]).toBe("m1");
    expect((api.openFeynmanBranch.mock.calls[0]?.[3] as string).length).toBeLessThanOrEqual(16);
    expect(store.focusId).toBe("b2");
    expect(api.streamFeynman.mock.calls[0]?.[3]).toBe("这个准则在生活里有没有什么直观的例子");
  });

  it("本轮结束后分叉仍可继续，状态不是 closed", async () => {
    const over = forked({ status: "completed", current_node_id: null });
    over.nodes[3] = { ...over.nodes[3]!, messages: [{ role: "assistant", content: "先看这个" }] };
    const store = await opened(over);
    expect(store.status).toBe("closed");
    await store.focusOn("b1");
    expect(store.status).toBe("awaiting");
  });
});

describe("开关与隔离", () => {
  it("关面板真中止在途请求，会话可恢复并重新对齐", async () => {
    const store = await opened();
    let signal: AbortSignal | undefined;
    api.streamFeynman.mockImplementation(async function* (...args: unknown[]) {
      signal = args[4] as AbortSignal;
      await new Promise(() => undefined);
    });
    void store.submit("讲解");
    await flushPromises();
    expect(store.inFlight).toBe(true);
    store.close();
    expect(signal?.aborted).toBe(true);
    expect([store.inFlight, store.status, store.hasResumableRound]).toEqual([false, "idle", true]);

    const heard = vi.fn();
    window.addEventListener("kbsite:capsule-open-panel", heard, { once: true });
    store.resumeRound();
    expect(heard).toHaveBeenCalled();
    expect(store.hasResumableRound).toBe(false);
    expect(api.fetchFeynmanSession).toHaveBeenCalledTimes(2);
  });

  it("reset 清空会话，迟到的旧响应不会复活它", async () => {
    const store = useFeynmanStore();
    let late: (v: unknown) => void = () => undefined;
    api.fetchFeynmanSession.mockReturnValue(new Promise((r) => (late = r)));
    const loading = store.openSession("book-a", "s1");
    store.reset();
    late(round());
    await loading;
    expect(store.session).toBeNull();
    expect(store.status).toBe("idle");
  });

  it("提前结束保留已答内容", async () => {
    const store = await opened();
    api.stopFeynmanSession.mockResolvedValue(forked({ status: "stopped", current_node_id: null }));
    await store.stopRound();
    expect(store.currentMain).toBeNull();
    expect(store.nodes[0]?.answer).toBe("用两边夹住");
  });
});
