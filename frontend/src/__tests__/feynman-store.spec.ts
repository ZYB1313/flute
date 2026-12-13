/**
 * 费曼状态机（stores/feynman.ts）：按轮开关流（A10）、四档判定上屏、收尾清单、
 * D8 模式切换清空。组件接线在 feynman-panel.spec.ts。
 *
 * 为什么这些断言值得存在
 * --------------------
 * A10 是本阶段最容易被写坏的一条：一旦 store 里出现「一条流跑完整轮」的写法，
 * 用户思考的几十秒里通道槽就被占着，1 并发通道直接卡死全站。所以这里不只断言
 * 「状态对了」，而是断言 **每次 runTurn 恰好开一条流、流结束后没有残留控制器**，
 * 并且 **思考期（awaiting 态）没有任何在途请求**。
 *
 * `@/api/feynman` 整体 mock：store 的被测行为是「怎么消费事件、怎么推进轮次、
 * 怎么清理上下文」，不是 SSE 字节解析（那是 api/feynman.ts 的职责）。
 */

import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/feynman", () => ({
  LEVEL_LABELS: { beginner: "入门", intermediate: "进阶", advanced: "精通" },
  PERSONA_LABELS: { student: "好奇的学生", teacher: "循循善诱的教师" },
  DEFAULT_PERSONA: "student",
  GUIDE_LABELS: { exam: "备考复习", explore: "深度探索" },
  DEFAULT_GUIDE: "exam",
  GUIDE_HINT:
    "深度探索模式下，AI 会更多地引导用户理解概念；备考复习模式下，AI 会更多地引导用户练习解题",
  MIN_QUESTIONS: 3,
  MAX_QUESTIONS: 10,
  DEFAULT_QUESTIONS: 6,
  SEVERITY_VALUES: ["错误", "未作答", "讲后仍未通过", "含糊", "部分正确"],
  streamFeynmanTurn: vi.fn(),
  fetchDashboard: vi.fn(),
  fetchReviewDue: vi.fn(),
  signedExportUrl: vi.fn(async () => "/api/v1/learning/spaces/book-a/export?e=1&u=x&n=y&s=z"),
  purgeLearningData: vi.fn(),
}));

import { ApiError } from "@/api/client";
import {
  streamFeynmanTurn,
  type FeynmanStreamEvent,
  type FeynmanTurnParams,
  type TreeNodeData,
  type WeaknessItem,
} from "@/api/feynman";
import { useAiStore } from "@/stores/ai";
import { useFeynmanStore } from "@/stores/feynman";

const mockedStream = vi.mocked(streamFeynmanTurn);

/**
 * 造一个依次吐事件的假流。
 *
 * Args:
 *   events: 事件序列；Error 实例则在该处抛出。
 *
 * Returns:
 *   AsyncGenerator<FeynmanStreamEvent>: 假流。
 */
function fakeStream(
  events: (FeynmanStreamEvent | Error)[],
): AsyncGenerator<FeynmanStreamEvent> {
  return (async function* () {
    for (const item of events) {
      if (item instanceof Error) {
        throw item;
      }
      yield item;
    }
  })();
}

/** 一条收尾清单（D7 四字段）。 */
const WEAKNESSES: WeaknessItem[] = [
  {
    concept_name: "极限的唯一性",
    severity: "错误",
    evidence: "第 2 题：把「有定义」当成了「有极限」",
    suggestion: "回到「极限定义」一节，重述 epsilon-delta 的三个量词顺序",
  },
  {
    concept_name: "连续的三个条件",
    severity: "部分正确",
    evidence: "第 4 题：漏了「极限值等于函数值」",
    suggestion: "不看笔记默写连续的三个条件并各举一个反例",
  },
];

/** 参数齐备并进入 awaiting（第一题已出）的快捷方式。 */
async function reachAwaiting(
  store: ReturnType<typeof useFeynmanStore>,
): Promise<void> {
  mockedStream.mockImplementation(() =>
    fakeStream([
      { type: "delta", text: "第 1 题：什么是极限？" },
      { type: "done", turn_index: 0 },
    ]),
  );
  store.open("book-a", "极限与连续");
  await store.start();
}

/**
 * 走到「最后一题已讲完」的 awaiting 态（1.1 N09 收尾门控的前置条件）。
 *
 * Args:
 *   store: 费曼状态机。
 */
async function reachLastAwaiting(
  store: ReturnType<typeof useFeynmanStore>,
): Promise<void> {
  await reachAwaiting(store);
  store.turnIndex = store.questionCount - 1;
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

describe("feynman store：参数注入与开轮", () => {
  it("open 后进入 setup，参数取默认值（章节=当前阅读章节、入门、6 题）", () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");

    expect(store.status).toBe("setup");
    expect(store.chapter).toBe("极限与连续");
    expect(store.level).toBe("beginner");
    expect(store.questionCount).toBe(6);
    // D3：参数由控件注入，模型不追问 —— 开轮前不发任何请求。
    expect(mockedStream).not.toHaveBeenCalled();
  });

  it("题数被夹在 3–10（假设④），非法值不进入请求", () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");

    store.setQuestionCount(1);
    expect(store.questionCount).toBe(3);
    store.setQuestionCount(99);
    expect(store.questionCount).toBe(10);
    store.setQuestionCount(6);
    expect(store.questionCount).toBe(6);
  });

  it("未选章节时 start 不发请求（参数不全不开轮）", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "");
    await store.start();

    expect(mockedStream).not.toHaveBeenCalled();
    expect(store.status).toBe("setup");
  });

  it("性格默认好奇的学生，setPersona 后随每轮请求发出（1.2 F63）", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    expect(store.persona).toBe("student");

    store.setPersona("teacher");
    await reachAwaiting(store);
    // reachAwaiting 内部 open 会把性格复位为默认，这里重新设置再开一轮验证传递。
    store.setPersona("teacher");
    mockedStream.mockImplementation(() =>
      fakeStream([{ type: "delta", text: "第 2 题" }, { type: "done", turn_index: 1 }]),
    );
    await store.submitAnswer("我的回答");
    const second = mockedStream.mock.calls[1][0] as FeynmanTurnParams;
    expect(second.persona).toBe("teacher");
  });

  it("reset 把性格复位为默认（换书/切模式不串性格）", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.setPersona("teacher");
    expect(store.persona).toBe("teacher");

    store.reset();
    expect(store.persona).toBe("student");
  });
});

describe("feynman store：A10 按轮开关流（本阶段核心门禁）", () => {
  it("start 恰好开一条流，流结束后进入 awaiting 且无在途控制器", async () => {
    const store = useFeynmanStore();
    await reachAwaiting(store);

    expect(mockedStream).toHaveBeenCalledTimes(1);
    expect(store.status).toBe("awaiting");
    expect(store.assistantText).toContain("什么是极限");
    // 思考期：没有任何请求开着 —— 这是「在途数回落到 0」在前端的对应物。
    expect(store.inFlight).toBe(false);
  });

  it("提交讲解重新抢槽：第二条独立流，且带上此前对话作为 history", async () => {
    const store = useFeynmanStore();
    await reachAwaiting(store);

    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "你说的对了一半。第 2 题：……" },
        { type: "done", turn_index: 1 },
      ]),
    );
    await store.submitAnswer("极限就是无限接近");

    expect(mockedStream).toHaveBeenCalledTimes(2);
    const second = mockedStream.mock.calls[1][0] as FeynmanTurnParams;
    expect(second.turnIndex).toBe(1);
    expect(second.userText).toBe("极限就是无限接近");
    // 服务端不存会话，靠 history 重放（C5 只留最近 6 轮由后端裁剪）。
    expect(second.history.length).toBeGreaterThan(0);
    expect(second.history.some((m) => m.content.includes("什么是极限"))).toBe(true);
    expect(store.inFlight).toBe(false);
  });

  it("每轮的 roundId 一致、turnIndex 递增（同一轮会话可追溯）", async () => {
    const store = useFeynmanStore();
    await reachAwaiting(store);
    const firstRound = (mockedStream.mock.calls[0][0] as FeynmanTurnParams).roundId;

    mockedStream.mockImplementation(() =>
      fakeStream([{ type: "done", turn_index: 1 }]),
    );
    await store.submitAnswer("我的回答");
    const second = mockedStream.mock.calls[1][0] as FeynmanTurnParams;

    expect(firstRound).toBeTruthy();
    expect(second.roundId).toBe(firstRound);
    expect(second.turnIndex).toBe(1);
  });

  it("1.2.1 任务四：开轮默认带备考复习档，切换后整轮携带", async () => {
    const store = useFeynmanStore();
    await reachAwaiting(store);
    const first = mockedStream.mock.calls[0][0] as FeynmanTurnParams;
    expect(first.guide).toBe("exam");

    // 重开一轮切深度探索。
    store.open("book-a", "极限与连续");
    expect(store.guide).toBe("exam"); // open 重置回默认
    store.setGuide("explore");
    await store.start();
    const second = mockedStream.mock.calls[1][0] as FeynmanTurnParams;
    expect(second.guide).toBe("explore");
  });

  it("1.2.1 任务二：习题章节开轮被拦截，不发请求", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "05-不定积分练习");
    await store.start();
    expect(store.status).toBe("setup");
    expect(store.error).toContain("习题章节");
    expect(mockedStream).not.toHaveBeenCalled();

    // 正对照：数字前缀的正文章节不受影响。
    store.open("book-a", "05-不定积分");
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "第 1 题" },
        { type: "done", turn_index: 0 },
      ]),
    );
    await store.start();
    expect(store.status).toBe("awaiting");
    expect(mockedStream).toHaveBeenCalledTimes(1);
  });

  it("1.2.1 任务六：关闭保留最近一轮快照，重开可见，开新轮清除", async () => {
    const store = useFeynmanStore();
    await reachAwaiting(store);
    await store.submitAnswer("我用自己的话讲了一遍");
    expect(store.history.length).toBeGreaterThanOrEqual(3);

    store.close();
    expect(store.status).toBe("idle");
    // 快照完整：问答记录 + 章节 + 进度。
    expect(store.lastRound).not.toBeNull();
    expect(store.lastRound!.slug).toBe("book-a");
    expect(store.lastRound!.chapter).toBe("极限与连续");
    expect(store.lastRound!.history.some((m) => m.content.includes("我用自己的话讲了一遍"))).toBe(true);

    // 重开（open 不清快照）→ 抽屉数据仍在。
    store.open("book-a", "极限与连续");
    expect(store.lastRound).not.toBeNull();

    // 仅保留最近一轮：再跑一轮再关，快照被覆盖为新的一轮。
    await store.start();
    expect(store.lastRound).toBeNull(); // 开新轮即清
    await store.submitAnswer("第二轮的回答");
    store.close();
    expect(store.lastRound!.history.some((m) => m.content.includes("第二轮的回答"))).toBe(true);
    expect(store.lastRound!.history.some((m) => m.content.includes("我用自己的话讲了一遍"))).toBe(false);
  });

  it("1.2.1 任务六：空轮关闭不留空壳快照", () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.close();
    expect(store.lastRound).toBeNull();
  });

  it("思考期 close 不会留下在途请求（没有流可中断也不报错）", async () => {
    const store = useFeynmanStore();
    await reachAwaiting(store);
    expect(store.inFlight).toBe(false);

    store.close();
    expect(store.status).toBe("idle");
    expect(store.inFlight).toBe(false);
  });

  it("流进行中 close 会真中止（不烧通道槽）", async () => {
    const store = useFeynmanStore();
    let seenSignal: AbortSignal | undefined;
    mockedStream.mockImplementation((params: FeynmanTurnParams) => {
      seenSignal = params.signal;
      return (async function* () {
        yield { type: "delta", text: "第 1 题" } as FeynmanStreamEvent;
        // 挂住，模拟用户中途关闭浮窗。
        await new Promise((resolve) => setTimeout(resolve, 50));
      })();
    });
    store.open("book-a", "极限与连续");
    const running = store.start();
    await Promise.resolve();

    store.close();
    await running;

    expect(seenSignal?.aborted).toBe(true);
    // 取消不能被改写成 error（与 ai/quiz store 同一纪律）。
    expect(store.status).toBe("idle");
    expect(store.error).toBeNull();
  });
});

describe("feynman store：收尾清单与解析失败", () => {
  it("weaknesses 事件进入 closed 态并保存清单", async () => {
    const store = useFeynmanStore();
    await reachLastAwaiting(store);

    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "weaknesses", round_id: "r1", weaknesses: WEAKNESSES, passed: [] },
        { type: "done", turn_index: 6 },
      ]),
    );
    await store.requestClosing();

    expect(store.status).toBe("closed");
    expect(store.weaknesses).toHaveLength(2);
    expect(store.weaknesses[0].severity).toBe("错误");
    expect(store.closingFailed).toBe(false);
  });

  it("v1.10.0 判定守卫：收尾请求携带逐轮判定记录（含回填的回答）", async () => {
    const store = useFeynmanStore();
    mockedStream.mockImplementation((params: FeynmanTurnParams) => {
      if (params.closing) {
        return fakeStream([
          { type: "weaknesses", round_id: params.roundId, weaknesses: [], passed: ["极限的定义"] },
          { type: "done", turn_index: params.turnIndex },
        ]);
      }
      if (params.turnIndex === 0) {
        return fakeStream([
          { type: "delta", text: "第 1 题：什么是极限？" },
          nodeFrame(1, { concept: "极限的定义" }),
          { type: "done", turn_index: 0 },
        ]);
      }
      return fakeStream([
        { type: "delta", text: "你说对了一半。\n第 2 题：极限唯一吗？" },
        nodeFrame(2, { concept: "极限的唯一性", verdict: "partial" }),
        { type: "done", turn_index: 1 },
      ]);
    });
    store.open("book-a", "极限与连续");
    await store.start();
    await store.submitAnswer("无限接近但不到达");
    store.turnIndex = store.questionCount - 1;
    await store.requestClosing();

    const closingCall = mockedStream.mock.calls.find(([p]) => p.closing);
    expect(closingCall).toBeDefined();
    const records = closingCall![0].roundNodes;
    expect(records).toBeDefined();
    expect(records).toHaveLength(2);
    // 回答回填到被回答的节点：第 1 节点带回答，第 2 节点尚未回答。
    expect(records![0]).toMatchObject({
      index: 1,
      concept: "极限的定义",
      user_answer: "无限接近但不到达",
    });
    expect(records![1]).toMatchObject({
      index: 2,
      concept: "极限的唯一性",
      verdict: "partial",
      user_answer: "",
    });
    expect(records![0].question).toBe("第 1 题：什么是极限？");
  });

  it("v1.10.0 判定守卫：普通轮不携带判定记录（旧契约不变）", async () => {
    const store = useFeynmanStore();
    await reachAwaiting(store);
    mockedStream.mockImplementation(() =>
      fakeStream([{ type: "delta", text: "第 2 题" }, { type: "done", turn_index: 1 }]),
    );
    await store.submitAnswer("我的回答");
    for (const [params] of mockedStream.mock.calls) {
      expect(params.roundNodes).toBeUndefined();
    }
  });

  it("closing_failed 不静默丢弃：进 closing_failed 态并保留原文供重试", async () => {
    const store = useFeynmanStore();
    await reachLastAwaiting(store);

    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "closing_failed", round_id: "r1", text: "这不是 JSON" },
        { type: "done", turn_index: 6 },
      ]),
    );
    await store.requestClosing();

    expect(store.status).toBe("closing_failed");
    expect(store.closingFailed).toBe(true);
    expect(store.closingRawText).toContain("这不是 JSON");
    // D7：禁止静默丢弃 —— 用户必须看得到失败，且能重试。
    expect(store.weaknesses).toHaveLength(0);
  });

  it("收尾失败后可重试（再开一条流，仍是按轮开关流）", async () => {
    const store = useFeynmanStore();
    await reachLastAwaiting(store);
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "closing_failed", round_id: "r1", text: "坏输出" },
        { type: "done", turn_index: 6 },
      ]),
    );
    await store.requestClosing();
    const before = mockedStream.mock.calls.length;

    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "weaknesses", round_id: "r1", weaknesses: WEAKNESSES, passed: [] },
        { type: "done", turn_index: 6 },
      ]),
    );
    await store.retryClosing();

    expect(mockedStream.mock.calls.length).toBe(before + 1);
    expect(store.status).toBe("closed");
    expect(store.weaknesses).toHaveLength(2);
  });

  it("收尾事件里的 passed 概念被保存（1.2 F73）", async () => {
    const store = useFeynmanStore();
    await reachLastAwaiting(store);
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "weaknesses", round_id: "r1", weaknesses: [], passed: ["极限的唯一性"] },
        { type: "done", turn_index: 6 },
      ]),
    );
    await store.requestClosing();

    expect(store.status).toBe("closed");
    expect(store.weaknesses).toHaveLength(0);
    expect(store.passed).toEqual(["极限的唯一性"]);
  });
});

describe("feynman store：D8 切换模式清空上下文", () => {
  it("reset 清空对话、清单、轮次与参数上下文", async () => {
    const store = useFeynmanStore();
    await reachLastAwaiting(store);
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "weaknesses", round_id: "r1", weaknesses: WEAKNESSES, passed: [] },
        { type: "done", turn_index: 6 },
      ]),
    );
    await store.requestClosing();
    expect(store.weaknesses).toHaveLength(2);

    store.reset();

    expect(store.status).toBe("idle");
    expect(store.history).toHaveLength(0);
    expect(store.weaknesses).toHaveLength(0);
    expect(store.assistantText).toBe("");
    expect(store.turnIndex).toBe(0);
    expect(store.spaceSlug).toBeNull();
    expect(store.inFlight).toBe(false);
  });

  it("ai store 切到别的模式时，费曼状态机被一起清空（门禁：切换模式清空上下文）", async () => {
    const ai = useAiStore();
    const store = useFeynmanStore();
    ai.setSpace("book-a");
    ai.setMode("feynman");
    await reachAwaiting(store);
    expect(store.history.length).toBeGreaterThan(0);

    ai.setMode("chat");

    expect(store.status).toBe("idle");
    expect(store.history).toHaveLength(0);
    expect(store.assistantText).toBe("");
  });

  it("切书也清空费曼上下文（上一本书的轮次对新书无意义）", async () => {
    const ai = useAiStore();
    const store = useFeynmanStore();
    ai.setSpace("book-a");
    await reachAwaiting(store);

    ai.setSpace("book-b");

    expect(store.status).toBe("idle");
    expect(store.history).toHaveLength(0);
    expect(store.spaceSlug).toBeNull();
  });
});

describe("feynman store：错误处理", () => {
  it("业务错误（ApiError code≠-1）转 error 态且不重试", async () => {
    const store = useFeynmanStore();
    mockedStream.mockImplementation(() =>
      fakeStream([new ApiError("本书未收录相关内容", 40401, null, 404)]),
    );
    store.open("book-a", "极限与连续");
    await store.start();

    expect(mockedStream).toHaveBeenCalledTimes(1);
    expect(store.status).toBe("error");
    expect(store.error).toContain("本书未收录");
  });

  it("流内 error 帧是终态，不重试", async () => {
    const store = useFeynmanStore();
    mockedStream.mockImplementation(() =>
      fakeStream([{ type: "error", text: "上游繁忙，请稍后重试" }]),
    );
    store.open("book-a", "极限与连续");
    await store.start();

    expect(mockedStream).toHaveBeenCalledTimes(1);
    expect(store.status).toBe("error");
    expect(store.error).toContain("上游繁忙");
  });

  it("queued 事件记录位次（A5：算不出时只显示正在排队）", async () => {
    const store = useFeynmanStore();
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "queued", position: null },
        { type: "delta", text: "第 1 题" },
        { type: "done", turn_index: 0 },
      ]),
    );
    store.open("book-a", "极限与连续");
    await store.start();

    expect(store.status).toBe("awaiting");
    // 流结束后位次必须清掉，否则思考期还挂着「排队中」。
    expect(store.queuePosition).toBeNull();
  });
});

/** 造一个主干节点帧（v2.0.0 问答对齐用例共用）。 */
function nodeFrame(
  index: number,
  overrides: Partial<TreeNodeData> & { is_retest?: boolean } = {},
): FeynmanStreamEvent {
  return {
    type: "node",
    turn_index: index - 1,
    index,
    concept: `概念${index}`,
    verdict: null,
    is_followup: false,
    parent_index: null,
    related: [],
    drift: false,
    ...overrides,
  };
}

describe("feynman store：v2.0.0 树节点问答对齐（站主反馈修复）", () => {
  it("节点问句取本轮新问而非上轮点评首行；回答回填到被回答的节点", async () => {
    const store = useFeynmanStore();
    mockedStream.mockImplementation((params: FeynmanTurnParams) => {
      if (params.turnIndex === 0) {
        return fakeStream([
          { type: "delta", text: "第 1 题：什么是极限？" },
          nodeFrame(1, { concept: "极限的定义" }),
          { type: "done", turn_index: 0 },
        ]);
      }
      return fakeStream([
        { type: "delta", text: "你说对了一半。\n第 2 题：极限唯一吗？" },
        nodeFrame(2, { concept: "极限的唯一性", verdict: "partial", parent_index: 1 }),
        { type: "done", turn_index: 1 },
      ]);
    });
    store.open("book-a", "极限与连续");
    await store.start();

    // 开轮节点：问句=本轮问句；此刻还没有回答。
    const first = store.treeNodes.find((n) => n.index === 1)!;
    expect(first.question).toBe("第 1 题：什么是极限？");
    expect(first.answer).toBeUndefined();

    await store.submitAnswer("无限接近但不到达");

    // 回答回填到第 1 个节点——它问的正是这次回答的内容。
    expect(store.treeNodes.find((n) => n.index === 1)!.answer).toBe("无限接近但不到达");
    // 第 2 个节点：问句是本轮新问（不是点评首行「你说对了一半。」），
    // 回答尚未提交，不能把第 1 题的回答错挂过来。
    const second = store.treeNodes.find((n) => n.index === 2)!;
    expect(second.question).toBe("第 2 题：极限唯一吗？");
    expect(second.answer).toBeUndefined();

    await store.submitAnswer("唯一，反证法可证");
    expect(store.treeNodes.find((n) => n.index === 2)!.answer).toBe("唯一，反证法可证");
    // 各节点问答一一对应，不再全树同组问答。
    expect(store.treeNodes.find((n) => n.index === 1)!.answer).toBe("无限接近但不到达");
  });

  it("模型复报同一序号但问句不同：另起新号，不覆写已有节点的问答", async () => {
    const store = useFeynmanStore();
    mockedStream.mockImplementation((params: FeynmanTurnParams) => {
      if (params.turnIndex === 0) {
        return fakeStream([
          { type: "delta", text: "第 1 题：什么是极限？" },
          nodeFrame(1, { concept: "极限的定义" }),
          { type: "done", turn_index: 0 },
        ]);
      }
      // 模型错报 index=1（复测/回退题号时易发），但问句已是新的。
      return fakeStream([
        { type: "delta", text: "再想想：极限唯一吗？" },
        nodeFrame(1, { concept: "极限的唯一性", is_retest: true, is_followup: true }),
        { type: "done", turn_index: 1 },
      ]);
    });
    store.open("book-a", "极限与连续");
    await store.start();
    await store.submitAnswer("无限接近");

    // 两个节点并存：老节点问答原样保留，新问句拿到新号。
    expect(store.treeNodes).toHaveLength(2);
    const kept = store.treeNodes.find((n) => n.index === 1)!;
    expect(kept.question).toBe("第 1 题：什么是极限？");
    expect(kept.answer).toBe("无限接近");
    const fresh = store.treeNodes.find((n) => n.index === 2)!;
    expect(fresh.question).toBe("再想想：极限唯一吗？");
    expect(fresh.answer).toBeUndefined();
    expect(fresh.is_followup).toBe(true);
  });

  it("弱网缓冲渲染：node 帧问句仍取当轮完整正文", async () => {
    vi.stubGlobal("navigator", {
      ...globalThis.navigator,
      onLine: true,
      connection: { effectiveType: "2g", saveData: false, downlink: 0.3 },
    });
    try {
      const store = useFeynmanStore();
      mockedStream.mockImplementation(() =>
        fakeStream([
          { type: "delta", text: "第 1 题：什么是极限？" },
          nodeFrame(1, { concept: "极限的定义" }),
          { type: "done", turn_index: 0 },
        ]),
      );
      store.open("book-a", "极限与连续");
      await store.start();

      expect(store.degradedRender).toBe(true);
      expect(store.treeNodes.find((n) => n.index === 1)!.question).toBe(
        "第 1 题：什么是极限？",
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("收尾权威覆盖同序号节点时，已挂的问答不丢", async () => {
    const store = useFeynmanStore();
    mockedStream.mockImplementation((params: FeynmanTurnParams) => {
      if (params.closing) {
        return fakeStream([
          {
            type: "weaknesses",
            round_id: params.roundId,
            weaknesses: [],
            passed: ["极限的定义"],
            tree: [
              {
                index: 1,
                concept: "极限的定义",
                verdict: "correct",
                is_followup: false,
                parent_index: null,
                related: [],
                drift: false,
              },
            ],
          },
          { type: "done", turn_index: params.turnIndex },
        ]);
      }
      return fakeStream([
        { type: "delta", text: "第 1 题：什么是极限？" },
        nodeFrame(1, { concept: "极限的定义" }),
        { type: "done", turn_index: 0 },
      ]);
    });
    store.open("book-a", "极限与连续");
    await store.start();
    await store.submitAnswer("无限接近");
    store.turnIndex = store.questionCount - 1;
    await store.requestClosing();

    const node = store.treeNodes.find((n) => n.index === 1)!;
    expect(store.status).toBe("closed");
    expect(node.verdict).toBe("correct");
    expect(node.question).toBe("第 1 题：什么是极限？");
    expect(node.answer).toBe("无限接近");
  });
});

describe("feynman store：v2.0.0 知识点覆盖进度", () => {
  it("coverage 帧实时更新覆盖统计，done 帧兜底同步", async () => {
    const store = useFeynmanStore();
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "第 1 题：什么是极限的唯一性？" },
        {
          type: "coverage",
          turn_index: 1,
          total: 4,
          covered: 1,
          uncovered: ["介值定理", "夹逼准则", "连续三条件"],
          remaining_questions: 5,
        },
        { type: "done", turn_index: 0 },
      ]),
    );
    store.open("book-a", "极限与连续");
    await store.start();

    expect(store.coverage).toEqual({
      total: 4,
      covered: 1,
      uncovered: ["介值定理", "夹逼准则", "连续三条件"],
      remaining_questions: 5,
    });
    expect(store.coverageLabel).toBe("重点 1/4");
  });

  it("旧后端只有 done 带 coverage 时也能同步（缺帧不判失败）", async () => {
    const store = useFeynmanStore();
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "第 1 题。" },
        {
          type: "done",
          turn_index: 0,
          coverage: { total: 3, covered: 0, uncovered: ["甲", "乙", "丙"], remaining_questions: 5 },
        },
      ]),
    );
    store.open("book-a", "极限与连续");
    await store.start();

    expect(store.coverage?.total).toBe(3);
    expect(store.coverageLabel).toBe("重点 0/3");
  });

  it("无 coverage 事件（旧后端）：coverage 为 null、不渲染进度", async () => {
    const store = useFeynmanStore();
    await reachAwaiting(store);
    expect(store.coverage).toBeNull();
    expect(store.coverageLabel).toBe("");
  });

  it("停止本轮后覆盖统计随轮次清空", async () => {
    const store = useFeynmanStore();
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "第 1 题。" },
        {
          type: "coverage",
          turn_index: 1,
          total: 4,
          covered: 1,
          uncovered: ["乙", "丙", "丁"],
          remaining_questions: 5,
        },
        { type: "done", turn_index: 0 },
      ]),
    );
    store.open("book-a", "极限与连续");
    await store.start();
    expect(store.coverage).not.toBeNull();

    store.stopRound();
    expect(store.coverage).toBeNull();
    expect(store.coverageLabel).toBe("");
  });
});
