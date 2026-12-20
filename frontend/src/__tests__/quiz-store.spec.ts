/**
 * 命题模式状态机（stores/quiz.ts）：七个状态、本地判分、降级、关闭中断、
 * D8 模式切换清空。组件接线（含 DOM 防泄题金丝雀）在 quiz-leak-guard.spec.ts。
 *
 * 为什么测 store 而不测页面
 * ------------------------
 * 与 ai-store.spec.ts 同一策略：状态转移的全部规则在这里（组件只做接线）。
 * `@/api/quiz` 整体 mock——store 的被测行为是「怎么消费事件、怎么判分、怎么提交」，
 * 不是 SSE 的字节解析（那是 api/quiz.ts 自己的职责，由 typecheck 与后端契约测试兜底）。
 */

import { flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/quiz", () => ({
  QUIZ_LEVEL_LABELS: { understand: "概念辨析", apply: "知识应用", integrate: "综合运用" },
  fetchQuizBlueprint: vi.fn(() => Promise.resolve(null)),
  SESSION_TYPE_LABELS: {
    diagnostic: "诊断测验",
    specialized: "专项训练",
    review: "复习回顾",
  },
  streamQuiz: vi.fn(),
  submitQuizAttempt: vi.fn(),
  addToReviewQueue: vi.fn(),
  fetchMastery: vi.fn(),
  // 幂等键生成器。返回固定值即可：本文件断言的是「有没有带上标识」，
  // 不是随机性；固定值反而让「重试复用同一个」可断言。
  newSubmissionId: vi.fn(() => "test-submission-id"),
}));

import { ApiError } from "@/api/client";
import {
  addToReviewQueue,
  streamQuiz,
  submitQuizAttempt,
  type MasterySummary,
  type QuizQuestion,
  type QuizStreamEvent,
  type StreamQuizParams,
} from "@/api/quiz";
import { useAiStore } from "@/stores/ai";
import { __resetQuizSessionCacheForTests, useQuizStore } from "@/stores/quiz";

const mockedStreamQuiz = vi.mocked(streamQuiz);
const mockedSubmit = vi.mocked(submitQuizAttempt);
const mockedReview = vi.mocked(addToReviewQueue);

/** 一道带可断言字段的题。 */
function question(index: number, correct: number): QuizQuestion {
  return {
    stem: `第 ${index} 题题干`,
    options: ["选项甲", "选项乙", "选项丙", "选项丁"],
    correct_index: correct,
    explain: `第 ${index} 题讲解`,
    concept_name: `概念${index}`,
    difficulty: "easy",
  };
}

const FOUR = [question(1, 0), question(2, 1), question(3, 2), question(4, 3)];

const MASTERY: MasterySummary = {
  chapters: [],
  concepts: [],
  stats: {
    total_attempts: 4,
    total_correct: 2,
    accuracy: 50,
    weak_concept_count: 2,
    mastered_concept_count: 2,
    weakest_chapter: null,
    strongest_chapter: null,
  },
  review_queue: [],
};

/**
 * 造一个依次吐事件的假流。
 *
 * Args:
 *   events: 事件序列；Error 实例则在该处抛出。
 *
 * Returns:
 *   AsyncGenerator<QuizStreamEvent>: 假流。
 */
function fakeStream(events: (QuizStreamEvent | Error)[]): AsyncGenerator<QuizStreamEvent> {
  return (async function* () {
    for (const item of events) {
      if (item instanceof Error) {
        throw item;
      }
      yield item;
    }
  })();
}

/** 走完整前置条并拿到题目（active 态的快捷方式）。 */
async function reachActive(store: ReturnType<typeof useQuizStore>): Promise<void> {
  mockedStreamQuiz.mockImplementation(() =>
    fakeStream([{ type: "questions", questions: FOUR }, { type: "done" }]),
  );
  store.open("book-a", "极限与连续");
  store.choose("diagnostic");
  await store.start();
}

beforeEach(() => {
  __resetQuizSessionCacheForTests(); // 模块级缓存跨用例隔离
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

describe("quiz store：前置条 → 出题 → 作答", () => {
  it("open/choose/start 后进入 active，题目只进内存，作答数组初始化为未答", async () => {
    const store = useQuizStore();
    await reachActive(store);
    expect(store.status).toBe("active");
    expect(store.questions).toHaveLength(4);
    expect(store.answers).toEqual([null, null, null, null]);
    expect(store.progressLabel).toBe("第 1/4 题");
  });

  it("select 点选即生效，next/prev 推进题号进度（E5），全部作答才 allAnswered", async () => {
    const store = useQuizStore();
    await reachActive(store);
    expect(store.allAnswered).toBe(false);
    store.select(2);
    expect(store.answers[0]).toBe(2);
    store.next();
    expect(store.progressLabel).toBe("第 2/4 题");
    store.prev();
    expect(store.progressLabel).toBe("第 1/4 题");
    // 前三题作答、最后一题留空：仍然不可提交（E1 全部作答后才可提交）。
    for (let index = 1; index < 4; index += 1) {
      store.next();
      store.select(1);
    }
    store.answers[3] = null;
    expect(store.allAnswered).toBe(false);
    store.select(3);
    expect(store.allAnswered).toBe(true);
  });
});

describe("quiz store：本地判分与提交落库（E4）", () => {
  it("submit 在前端判分并把四条作答 POST 给后端，看板随响应刷新", async () => {
    const store = useQuizStore();
    mockedSubmit.mockResolvedValue({ entry_ids: ["a", "b", "c", "d"], mastery: MASTERY });
    await reachActive(store);
    store.select(0); // 对（正确 0）
    store.next();
    store.select(2); // 错（正确 1）
    store.next();
    store.select(2); // 对（正确 2）
    store.next();
    store.select(0); // 错（正确 3）
    await store.submit();
    expect(store.status).toBe("submitted");
    expect(store.mastery).toStrictEqual(MASTERY);
    expect(store.results).toHaveLength(4);
    expect(store.results?.map((item) => item.correct)).toEqual([true, false, true, false]);
    expect(mockedSubmit).toHaveBeenCalledTimes(1);
    const [slug, body] = mockedSubmit.mock.calls[0];
    expect(slug).toBe("book-a");
    expect(body.chapter).toBe("极限与连续");
    expect(body.session_type).toBe("diagnostic");
    expect(body.answers).toHaveLength(4);
    // 契约里没有 is_correct：对错由服务端重算（前端无法伪造）。
    expect(body.answers[0]).toMatchObject({
      question_index: 1,
      concept_name: "概念1",
      selected_index: 0,
      correct_index: 0,
    });
    expect(JSON.stringify(body)).not.toContain("is_correct");
  });

  it("未全部作答时 submit 不发请求", async () => {
    const store = useQuizStore();
    await reachActive(store);
    await store.submit();
    expect(mockedSubmit).not.toHaveBeenCalled();
    expect(store.status).toBe("active");
  });

  it("提交失败转 error 并保留判分结果（K4 人话）", async () => {
    const store = useQuizStore();
    mockedSubmit.mockRejectedValue(new ApiError("网络不给力", -1, null, 0));
    await reachActive(store);
    for (let index = 0; index < 4; index += 1) {
      store.select(0);
      store.next();
    }
    await store.submit();
    expect(store.status).toBe("error");
    expect(store.error).toBe("网络不给力");
    expect(store.results).toHaveLength(4); // 判分结果保留，可重试提交
  });
});

describe("quiz store：降级与错误路径（E6 / A9）", () => {
  it("degraded 帧 → 状态机转 degraded，通知与对话正文分开存", async () => {
    const store = useQuizStore();
    mockedStreamQuiz.mockImplementation(() =>
      fakeStream([
        { type: "degraded", text: "已切换为普通对话" },
        { type: "delta", text: "这一章" },
        { type: "delta", text: "的核心是极限" },
        { type: "done" },
      ]),
    );
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    await store.start();
    expect(store.status).toBe("degraded");
    expect(store.notice).toBe("已切换为普通对话");
    expect(store.degradedReply).toBe("这一章的核心是极限");
    expect(store.questions).toHaveLength(0);
  });

  it("连接层失败静默重试一次（A9），第二次拿到题目即成功", async () => {
    const store = useQuizStore();
    let call = 0;
    mockedStreamQuiz.mockImplementation(() => {
      call += 1;
      if (call === 1) {
        return fakeStream([new ApiError("连接中断", -1, null, 0)]);
      }
      return fakeStream([{ type: "questions", questions: FOUR }, { type: "done" }]);
    });
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    await store.start();
    expect(mockedStreamQuiz).toHaveBeenCalledTimes(2);
    expect(store.status).toBe("active");
  });

  it("业务拒答不重试（与 ai store 同一区分）", async () => {
    const store = useQuizStore();
    mockedStreamQuiz.mockImplementation(() =>
      fakeStream([new ApiError("AI 服务不可用", 50300, null, 503)]),
    );
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    await store.start();
    expect(mockedStreamQuiz).toHaveBeenCalledTimes(1);
    expect(store.status).toBe("error");
    expect(store.error).toBe("AI 服务不可用");
  });
});

describe("quiz store：关闭浮窗只隐藏（v2.0.1 需求7a）", () => {
  it("generating 中 close()/hideWindow()：不 abort、SSE 继续生成、不动 ai store 的输入", async () => {
    const ai = useAiStore();
    ai.setInput("我的草稿不能丢");
    const store = useQuizStore();
    // 门后流：关闭浮窗后放行，验证生成在隐藏期间继续跑完。
    const gate: { release: () => void } = { release: () => {} };
    const opened = new Promise<void>((resolve) => {
      gate.release = resolve;
    });
    let capturedSignal: AbortSignal | undefined;
    mockedStreamQuiz.mockImplementation((params: StreamQuizParams) =>
      (async function* () {
        capturedSignal = params.signal;
        await opened;
        if (params.signal?.aborted) {
          return;
        }
        yield { type: "questions", questions: FOUR } as QuizStreamEvent;
        yield { type: "done" } as QuizStreamEvent;
      })(),
    );
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();
    expect(store.status).toBe("generating");
    expect(store.visible).toBe(true);
    store.close(); // 兼容别名：语义 = hideWindow
    expect(store.visible).toBe(false);
    expect(capturedSignal?.aborted).toBe(false); // 隐藏 ≠ 放弃命题
    expect(store.status).toBe("generating"); // 会话保留，不复位
    gate.release();
    await running;
    // 隐藏期间流继续跑完：题目照常收齐。
    expect(store.status).toBe("active");
    expect(store.questions).toHaveLength(4);
    expect(store.chapter).toBe("极限与连续");
    expect(ai.input).toBe("我的草稿不能丢"); // 输入与草稿不受浮窗关闭影响（E5/K1）
    expect(mockedStreamQuiz).toHaveBeenCalledTimes(1);
  });

  it("D8：aiStore.setMode 清空命题状态机与对话上下文", async () => {
    const ai = useAiStore();
    const store = useQuizStore();
    await reachActive(store);
    expect(store.status).toBe("active");
    ai.setInput("一点输入");
    ai.messages.push({ role: "user", content: "历史消息" });
    ai.setMode("feynman");
    expect(store.status).toBe("idle");
    expect(store.questions).toHaveLength(0);
    expect(store.chapter).toBeNull(); // 全量复位：章节一并清（换模式即清上下文）
    expect(ai.messages).toHaveLength(0); // 对话上下文清空（D8）
    // 草稿**不**清：K1 把输入草稿的保护范围写死为「刷新、断连、取消排队后不丢」，
    // 模式切换不属于清空对象 —— 草稿是用户没说完的话，不是模式上下文。
    expect(ai.input).toBe("一点输入");
  });

  it("D8：aiStore.setSpace（切书）同样清空命题状态机", async () => {
    const ai = useAiStore();
    const store = useQuizStore();
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    ai.setSpace("book-b");
    expect(store.status).toBe("idle");
    expect(store.spaceSlug).toBeNull();
  });

  it("需求9：切书（setSpace→reset）真 abort 在途 generating 流并隐藏浮窗", async () => {
    const ai = useAiStore();
    const store = useQuizStore();
    const gate: { release: () => void } = { release: () => {} };
    const opened = new Promise<void>((resolve) => {
      gate.release = resolve;
    });
    let capturedSignal: AbortSignal | undefined;
    mockedStreamQuiz.mockImplementation((params: StreamQuizParams) =>
      (async function* () {
        capturedSignal = params.signal;
        await opened;
        yield { type: "done" } as QuizStreamEvent;
      })(),
    );
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();
    expect(store.status).toBe("generating");
    ai.setSpace("book-b");
    expect(capturedSignal?.aborted).toBe(true); // 被放弃的工作及时叫停
    expect(store.status).toBe("idle");
    expect(store.visible).toBe(false);
    gate.release();
    await running;
    expect(store.status).toBe("idle"); // 取消收尾不得改写成 error
  });

  it("需求9：切模式（setMode→reset）同样 abort 在途流", async () => {
    const ai = useAiStore();
    const store = useQuizStore();
    const gate: { release: () => void } = { release: () => {} };
    const opened = new Promise<void>((resolve) => {
      gate.release = resolve;
    });
    let capturedSignal: AbortSignal | undefined;
    mockedStreamQuiz.mockImplementation((params: StreamQuizParams) =>
      (async function* () {
        capturedSignal = params.signal;
        await opened;
        yield { type: "done" } as QuizStreamEvent;
      })(),
    );
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();
    ai.setMode("feynman");
    expect(capturedSignal?.aborted).toBe(true);
    expect(store.status).toBe("idle");
    gate.release();
    await running;
    expect(store.status).toBe("idle");
  });
});

describe("quiz store：v1.6 关闭重开恢复与命制进度（v2.0.1 只隐藏）", () => {
  it("active 态 close 后重开同章节同模式：恢复题目与作答，不重新请求", async () => {
    const store = useQuizStore();
    await reachActive(store);
    store.select(2);
    store.next();
    store.select(1);
    store.close();
    // v2.0.1 需求7a：关闭只隐藏——会话状态保留，不再复位 idle。
    expect(store.visible).toBe(false);
    expect(store.status).toBe("active");
    expect(mockedStreamQuiz).toHaveBeenCalledTimes(1);

    store.open("book-a", "极限与连续");
    expect(store.visible).toBe(true);
    expect(store.status).toBe("active");
    expect(store.questions).toHaveLength(4);
    expect(store.answers).toEqual([2, 1, null, null]);
    expect(store.currentIndex).toBe(1);
    expect(store.sessionType).toBe("diagnostic");
    expect(mockedStreamQuiz).toHaveBeenCalledTimes(1); // 没有第二次出题请求
  });

  it("前置条点选已有缓存的模式直接恢复；restart 清缓存回到前置条", async () => {
    const store = useQuizStore();
    await reachActive(store);
    store.close();

    // 换章节打开 → 前置条；点选有缓存的模式应恢复而不是重新出题。
    store.open("book-a", "另一个章节");
    expect(store.status).toBe("choosing");
    store.open("book-a", "另一个章节", "diagnostic");
    expect(store.status).toBe("choosing"); // 该章节无缓存
    store.open("book-a", "极限与连续", "diagnostic");
    expect(store.status).toBe("active");

    store.restart();
    expect(store.status).toBe("choosing");
    expect(store.questions).toHaveLength(0);
    store.open("book-a", "极限与连续", "diagnostic");
    expect(store.status).toBe("choosing"); // 缓存已清，不再恢复
  });

  it("question 帧驱动命制进度，reset 帧清零", async () => {
    const store = useQuizStore();
    mockedStreamQuiz.mockImplementation(() =>
      fakeStream([
        { type: "question", index: 1, question: FOUR[0] },
        { type: "question", index: 2, question: FOUR[1] },
        { type: "reset" },
        { type: "question", index: 1, question: FOUR[0] },
        { type: "question", index: 2, question: FOUR[1] },
        { type: "question", index: 3, question: FOUR[2] },
        { type: "question", index: 4, question: FOUR[3] },
        { type: "questions", questions: FOUR },
        { type: "done" },
      ]),
    );
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();
    await running;
    expect(store.status).toBe("active");
    expect(store.generatedCount).toBe(4);
  });
});

describe("quiz store：逐题展示（边收边答）", () => {
  /** 造一个逐帧受控释放的假流：测试可以一帧一帧地放行并断言中间状态。 */
  function gatedStream(events: QuizStreamEvent[]) {
    const gates: Array<() => void> = [];
    const gen = (async function* () {
      for (const event of events) {
        yield event;
        // 每帧之后停一下，等测试放行——这样才能断言「收到第 1 题时」的中间态。
        await new Promise<void>((resolve) => gates.push(resolve));
      }
    })();
    /** 放行下一帧（等生成器把该帧吐给 store）。 */
    async function release(): Promise<void> {
      gates.shift()?.();
      await flushPromises();
    }
    return { gen, release };
  }

  it("收到第 1 题立即进入 active 并展示该题，后续帧逐题追加", async () => {
    const store = useQuizStore();
    const { gen, release } = gatedStream([
      { type: "question", index: 1, question: FOUR[0] },
      { type: "question", index: 2, question: FOUR[1] },
      { type: "question", index: 3, question: FOUR[2] },
      { type: "question", index: 4, question: FOUR[3] },
      { type: "questions", questions: FOUR },
      { type: "done" },
    ]);
    mockedStreamQuiz.mockImplementation(() => gen);
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();

    // 第 1 帧到达：立即可作答，不等收齐 4 题。
    expect(store.status).toBe("active");
    expect(store.questions).toHaveLength(1);
    expect(store.questions[0].stem).toBe(FOUR[0].stem);
    expect(store.generatedCount).toBe(1);
    expect(store.isGenerating).toBe(true); // 仍在命制后续题目
    // 只有 1 题时可作答但不可提交（总题数逻辑不变：仍是 4 题全答才解锁）。
    store.select(2);
    expect(store.answers[0]).toBe(2);
    expect(store.allAnswered).toBe(false);

    await release(); // 第 2 题
    expect(store.questions).toHaveLength(2);
    expect(store.generatedCount).toBe(2);
    expect(store.answers).toEqual([2, null]); // 已作答保留
    store.next();
    expect(store.currentIndex).toBe(1);

    await release(); // 第 3 题
    await release(); // 第 4 题
    expect(store.questions).toHaveLength(4);
    expect(store.isGenerating).toBe(true); // questions 终帧还没到
    await release(); // questions 终帧
    await release(); // done
    await running;
    expect(store.status).toBe("active");
    expect(store.isGenerating).toBe(false);
    expect(store.questions).toHaveLength(4);
    expect(store.answers).toEqual([2, null, null, null]);
  });

  it("逐题追加后可正常判分提交（判分与正确率逻辑兼容）", async () => {
    const store = useQuizStore();
    mockedStreamQuiz.mockImplementation(() =>
      fakeStream([
        { type: "question", index: 1, question: FOUR[0] },
        { type: "question", index: 2, question: FOUR[1] },
        { type: "question", index: 3, question: FOUR[2] },
        { type: "question", index: 4, question: FOUR[3] },
        { type: "questions", questions: FOUR },
        { type: "done" },
      ]),
    );
    mockedSubmit.mockResolvedValue({ entry_ids: ["a"], mastery: MASTERY });
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    await store.start();
    expect(store.status).toBe("active");
    for (let index = 0; index < 4; index += 1) {
      store.select(index); // 全对
      if (index < 3) store.next();
    }
    await store.submit();
    expect(store.status).toBe("submitted");
    expect(store.results?.map((r) => r.correct)).toEqual([true, true, true, true]);
  });

  it("reset 帧清掉已收到的题目回到 generating，重新逐题追加", async () => {
    const store = useQuizStore();
    const { gen, release } = gatedStream([
      { type: "question", index: 1, question: FOUR[0] },
      { type: "reset" },
      { type: "question", index: 1, question: FOUR[1] },
      { type: "questions", questions: [FOUR[1]] },
      { type: "done" },
    ]);
    mockedStreamQuiz.mockImplementation(() => gen);
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();
    expect(store.status).toBe("active");
    expect(store.questions).toHaveLength(1);
    await release(); // reset
    expect(store.status).toBe("generating");
    expect(store.questions).toHaveLength(0);
    expect(store.generatedCount).toBe(0);
    await release(); // 重新命制的第 1 题
    expect(store.status).toBe("active");
    expect(store.questions[0].stem).toBe(FOUR[1].stem);
    await release();
    await release();
    await running;
    expect(store.status).toBe("active");
  });

  it("已展示部分题目后断流：不再静默重试（A9），转人话错误", async () => {
    const store = useQuizStore();
    mockedStreamQuiz.mockImplementation(() =>
      fakeStream([
        { type: "question", index: 1, question: FOUR[0] },
        { type: "question", index: 2, question: FOUR[1] },
        new ApiError("连接中断", -1, null, 0),
      ]),
    );
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    await store.start();
    // 已经向用户展示过题目，连接层失败不得再静默重发（会重复/替换已见内容）。
    expect(mockedStreamQuiz).toHaveBeenCalledTimes(1);
    expect(store.status).toBe("error");
    expect(store.error).toBe("出题中断，请重试");
  });
});

describe("quiz store：v2.0.1 需求7a——关闭不中断，generating 活会话可恢复", () => {
  /** 受控门流：测试逐段放行，signal 供断言 abort。 */
  function gatedQuizStream() {
    const gates: Array<() => void> = [];
    const state: { signal: AbortSignal | undefined } = { signal: undefined };
    const gen = (async function* () {
      yield { type: "queued", position: 2 } as QuizStreamEvent;
      await new Promise<void>((resolve) => gates.push(resolve));
      yield { type: "question", index: 1, question: FOUR[0] } as QuizStreamEvent;
      await new Promise<void>((resolve) => gates.push(resolve));
      yield { type: "question", index: 2, question: FOUR[1] } as QuizStreamEvent;
      await new Promise<void>((resolve) => gates.push(resolve));
      yield { type: "questions", questions: FOUR.slice(0, 2) } as QuizStreamEvent;
      yield { type: "done" } as QuizStreamEvent;
    })();
    async function release(): Promise<void> {
      gates.shift()?.();
      await flushPromises();
    }
    return { gen, release, state };
  }

  it("generating 中隐藏后重开：恢复 generating 状态与排队位次，controller 不 abort、流不重建", async () => {
    const store = useQuizStore();
    const { gen, release, state } = gatedQuizStream();
    mockedStreamQuiz.mockImplementation((params: StreamQuizParams) => {
      state.signal = params.signal;
      return gen;
    });
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();
    expect(store.status).toBe("generating");
    expect(store.queuePosition).toBe(2);

    store.hideWindow();
    expect(store.visible).toBe(false);
    expect(state.signal?.aborted).toBe(false);
    expect(store.status).toBe("generating");

    store.showWindow();
    expect(store.visible).toBe(true);
    expect(store.status).toBe("generating");
    expect(store.queuePosition).toBe(2);
    expect(mockedStreamQuiz).toHaveBeenCalledTimes(1); // 不重建流

    await release(); // 第 1 题在显示状态下到达
    expect(store.status).toBe("active");
    expect(store.questions).toHaveLength(1);
    await release();
    await release();
    await running;
    expect(store.questions).toHaveLength(2);
    expect(store.isGenerating).toBe(false);
  });

  it("隐藏期间生成继续：重开时已收题目与 active 状态原样恢复", async () => {
    const store = useQuizStore();
    const { gen, release } = gatedQuizStream();
    mockedStreamQuiz.mockImplementation(() => gen);
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();
    store.hideWindow();
    await release(); // 隐藏中收到第 1 题
    await release(); // 隐藏中收到第 2 题
    expect(store.questions).toHaveLength(2); // SSE 没有被叫停
    store.showWindow();
    expect(store.status).toBe("active");
    expect(store.questions).toHaveLength(2);
    expect(store.generatedCount).toBe(2);
    expect(mockedStreamQuiz).toHaveBeenCalledTimes(1);
    await release();
    await running;
    expect(store.isGenerating).toBe(false);
  });

  it("restart 是唯一主动中断入口：generating 中 restart 真 abort 并回前置条", async () => {
    const store = useQuizStore();
    const gate: { release: () => void } = { release: () => {} };
    const opened = new Promise<void>((resolve) => {
      gate.release = resolve;
    });
    let capturedSignal: AbortSignal | undefined;
    mockedStreamQuiz.mockImplementation((params: StreamQuizParams) =>
      (async function* () {
        capturedSignal = params.signal;
        await opened;
        yield { type: "done" } as QuizStreamEvent;
      })(),
    );
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();
    store.restart();
    expect(capturedSignal?.aborted).toBe(true);
    expect(store.status).toBe("choosing");
    expect(store.visible).toBe(true);
    gate.release();
    await running;
    expect(store.status).toBe("choosing"); // 取消收尾不改写状态
    // 缓存已清：重开同模式不再恢复旧会话。
    store.open("book-a", "极限与连续", "diagnostic");
    expect(store.status).toBe("choosing");
  });

  it("换章节开新会话：旧 generating 流脱离后继续写缓存，切回原章节恢复活会话", async () => {
    const store = useQuizStore();
    const { gen, release, state } = gatedQuizStream();
    mockedStreamQuiz.mockImplementation((params: StreamQuizParams) => {
      state.signal = params.signal;
      return gen;
    });
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();
    expect(store.status).toBe("generating");

    // 切到另一章节：旧流不 abort，继续跑。
    store.open("book-a", "导数与微分");
    expect(store.status).toBe("choosing");
    expect(state.signal?.aborted).toBe(false);
    await release(); // 旧章节第 1 题在脱离状态下到达
    expect(store.questions).toHaveLength(0); // 不污染新章节会话

    // 切回原章节：恢复活会话（含已收题目），controller 随会话接回。
    store.open("book-a", "极限与连续");
    expect(store.status).toBe("active");
    expect(store.questions).toHaveLength(1);
    expect(mockedStreamQuiz).toHaveBeenCalledTimes(1);
    await release(); // 第 2 题：恢复后应实时上屏
    expect(store.questions).toHaveLength(2);
    await release();
    await running;
    expect(store.isGenerating).toBe(false);
  });
});

describe("quiz store：v2.0.1 需求7b——占位题导航与提交闸", () => {
  it("只收到第 1 题：答完可 next 到占位题位；占位不可作答；收齐并全答才可提交", async () => {
    const store = useQuizStore();
    const gates: Array<() => void> = [];
    mockedStreamQuiz.mockImplementation(() =>
      (async function* () {
        yield { type: "question", index: 1, question: FOUR[0] } as QuizStreamEvent;
        await new Promise<void>((resolve) => gates.push(resolve));
        yield { type: "question", index: 2, question: FOUR[1] } as QuizStreamEvent;
        await new Promise<void>((resolve) => gates.push(resolve));
        yield { type: "question", index: 3, question: FOUR[2] } as QuizStreamEvent;
        await new Promise<void>((resolve) => gates.push(resolve));
        yield { type: "question", index: 4, question: FOUR[3] } as QuizStreamEvent;
        yield { type: "questions", questions: FOUR } as QuizStreamEvent;
        yield { type: "done" } as QuizStreamEvent;
      })(),
    );
    const release = async (): Promise<void> => {
      gates.shift()?.();
      await flushPromises();
    };
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();
    expect(store.total).toBe(4);
    expect(store.questions).toHaveLength(1);
    expect(store.pendingCount).toBe(3);

    store.select(2); // 答完第 1 题
    store.next(); // 上限按常量 4，而不是 questions.length
    expect(store.currentIndex).toBe(1);
    expect(store.progressLabel).toBe("第 2/4 题");
    store.select(0); // 占位题位不可作答（不写出 answers 空洞）
    expect(store.answers).toEqual([2]);
    store.next();
    store.next();
    expect(store.currentIndex).toBe(3);
    store.next(); // 越界即停
    expect(store.currentIndex).toBe(3);
    expect(store.allAnswered).toBe(false);
    await store.submit(); // 未收齐：不发请求
    expect(mockedSubmit).not.toHaveBeenCalled();

    await release(); // 第 2 题到达：占位自动变可答
    store.prev();
    store.prev();
    expect(store.currentIndex).toBe(1);
    store.select(1);
    expect(store.answers[1]).toBe(1);
    await release(); // 第 3 题
    await release(); // 第 4 题 + 终帧
    await running;
    expect(store.pendingCount).toBe(0);
    store.next();
    store.select(2);
    store.next();
    store.select(3);
    expect(store.allAnswered).toBe(true);
    mockedSubmit.mockResolvedValue({ entry_ids: ["a"], mastery: MASTERY });
    await store.submit();
    expect(store.status).toBe("submitted");
  });

  it("收齐 4 题但有未作答：allAnswered 仍为 false（提交闸不放松）", async () => {
    const store = useQuizStore();
    await reachActive(store);
    store.select(0);
    store.next();
    store.select(1);
    store.next();
    store.select(2);
    // 第 4 题留空
    expect(store.pendingCount).toBe(0);
    expect(store.allAnswered).toBe(false);
  });
});

describe("quiz store：v2.0.1 需求7d——visible/showWindow/hideWindow 跨组契约", () => {
  it("open 显示并进入前置条；hideWindow 只藏不清；showWindow 原样恢复", async () => {
    const store = useQuizStore();
    expect(store.visible).toBe(false);
    store.open("book-a", "极限与连续");
    expect(store.visible).toBe(true);
    expect(store.status).toBe("choosing");
    store.choose("diagnostic");
    store.hideWindow();
    expect(store.visible).toBe(false);
    expect(store.status).toBe("choosing");
    expect(store.sessionType).toBe("diagnostic");
    store.showWindow();
    expect(store.visible).toBe(true);
    expect(store.status).toBe("choosing");
    expect(store.sessionType).toBe("diagnostic");
    expect(mockedStreamQuiz).not.toHaveBeenCalled();
  });

  it("showWindow 无会话时走 open 流程（用当前上下文），无上下文则不显示空窗", async () => {
    const store = useQuizStore();
    store.showWindow(); // 无会话无上下文
    expect(store.visible).toBe(false);
    expect(store.status).toBe("idle");
    store.open("book-a", "极限与连续");
    store.hideWindow();
    store.showWindow();
    expect(store.visible).toBe(true);
    expect(store.status).toBe("choosing");
    expect(store.spaceSlug).toBe("book-a");
    expect(store.chapter).toBe("极限与连续");
  });

  it("reset 隐藏浮窗并清空 visible 相关状态", async () => {
    const store = useQuizStore();
    await reachActive(store);
    expect(store.visible).toBe(true);
    store.reset();
    expect(store.visible).toBe(false);
    expect(store.status).toBe("idle");
  });
});

describe("quiz store：复习队列（E5）", () => {
  it("答错题一键加入复习队列：POST 一次并刷新看板；重复点击不再 POST", async () => {
    const store = useQuizStore();
    mockedSubmit.mockResolvedValue({ entry_ids: [], mastery: MASTERY });
    mockedReview.mockResolvedValue({ entry_id: "w1", mastery: MASTERY });
    await reachActive(store);
    store.select(1); // 错（正确 0）
    store.next();
    store.select(1); // 对（正确 1）
    store.next();
    store.select(1); // 错（正确 2）
    store.next();
    store.select(1); // 错（正确 3）
    await store.submit();
    expect(store.status).toBe("submitted");
    await store.addReview(0);
    expect(mockedReview).toHaveBeenCalledTimes(1);
    const [slug, body] = mockedReview.mock.calls[0];
    expect(slug).toBe("book-a");
    expect(body.concept_name).toBe("概念1");
    expect(store.reviewAdded).toEqual([0]);
    await store.addReview(0); // 已加过：不再发请求
    expect(mockedReview).toHaveBeenCalledTimes(1);
  });
});
