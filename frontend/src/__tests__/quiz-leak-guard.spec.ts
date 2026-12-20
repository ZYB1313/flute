/**
 * 门禁二 / E3 第二层：DOM 内不得出现 `correct_index` 与 `explain`。
 *
 * 金丝雀法（为什么它有检测力，不是恒真断言）
 * --------------------------------------
 * 给题目的 `explain` / `concept_name` 塞入独特金丝雀文本（EXPLAIN_CANARY /
 * CONCEPT_CANARY），然后：
 *
 * 1. **提交前**断言整个渲染 DOM（`wrapper.html()`）里找不到任何金丝雀，也找不到
 *    `correct_index` / `explain` / `concept_name` 这三个契约字段名 —— 泄了任何一个
 *    都会红；
 * 2. **同时**断言金丝雀确实在 store 内存里 —— 证明「没渲染」不是「数据没有」；
 * 3. **提交后**断言金丝雀**出现在** DOM 里（讲解/考点此时才允许渲染）—— 证明
 *    断言机制本身能抓住「字段进了 DOM」这件事。
 *
 * 「答案位置」的泄漏没有金丝雀可埋（它只是个 0-3 的下标），改用**形状断言**：
 * 每个选项按钮的类名只允许是「裸选项」或「被用户选中」两种形态，任何编码
 * 正确性的类/属性出现即泄题。选项文本本身**是**考卷的一部分，四个选项当然
 * 都在 DOM 里 —— E3 要防的是「哪一个是正确的」被标出来，不是选项文字本身。
 *
 * 防的是「误看」不是「审查元素」（总纲 E3 原话）：store 内存里本来就有答案，
 * 这里的义务只是不把它写进 DOM。
 */

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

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
  newSubmissionId: vi.fn(() => "test-submission-id"),
}));

import {
  addToReviewQueue,
  streamQuiz,
  submitQuizAttempt,
  type MasterySummary,
  type QuizQuestion,
  type QuizStreamEvent,
} from "@/api/quiz";
import QuizModal from "@/components/ai/QuizModal.vue";
import { __resetQuizSessionCacheForTests, useQuizStore } from "@/stores/quiz";

const mockedStreamQuiz = vi.mocked(streamQuiz);
const mockedSubmit = vi.mocked(submitQuizAttempt);
const mockedReview = vi.mocked(addToReviewQueue);

/** 讲解与考点名的金丝雀（全仓唯一，提交前出现在 DOM 即泄题）。 */
const EXPLAIN_CANARY = "EXPLAIN_CANARY_7f3a";
const CONCEPT_CANARY = "CONCEPT_CANARY_5b8e";

/** 四道题：正确项都是第 0 个选项（讲解里埋讲解金丝雀、考点名里埋考点金丝雀）。 */
function canaryQuestions(): QuizQuestion[] {
  return [1, 2, 3, 4].map((index) => ({
    stem: `第 ${index} 题：数列极限的定义要求什么？`,
    options: [`选项甲${index}`, `选项乙${index}`, `选项丙${index}`, `选项丁${index}`],
    correct_index: 0,
    explain: `${EXPLAIN_CANARY}：因为定义要求任意性。`,
    concept_name: `${CONCEPT_CANARY}_概念${index}`,
    difficulty: "easy",
  }));
}

const MASTERY: MasterySummary = {
  chapters: [],
  concepts: [],
  stats: {
    total_attempts: 4,
    total_correct: 1,
    accuracy: 25,
    weak_concept_count: 3,
    mastered_concept_count: 1,
    weakest_chapter: null,
    strongest_chapter: null,
  },
  review_queue: [],
};

/**
 * 造一个依次吐事件的假流。
 *
 * Args:
 *   events: 事件序列。
 *
 * Returns:
 *   AsyncGenerator<QuizStreamEvent>: 假流。
 */
function fakeStream(events: QuizStreamEvent[]): AsyncGenerator<QuizStreamEvent> {
  return (async function* () {
    for (const item of events) {
      yield item;
    }
  })();
}

/** 打开浮窗并拿到带金丝雀的题目（active 态）。 */
async function reachActive(): Promise<ReturnType<typeof useQuizStore>> {
  const store = useQuizStore();
  mockedStreamQuiz.mockImplementation(() =>
    fakeStream([{ type: "questions", questions: canaryQuestions() }, { type: "done" }]),
  );
  store.open("book-a", "极限与连续");
  store.choose("diagnostic");
  await store.start();
  return store;
}

/**
 * 断言提交前的 DOM 是「干净的」：无金丝雀、无契约字段名、无答案位置编码。
 *
 * Args:
 *   wrapper: 已挂载的浮窗。
 */
function assertDomClean(wrapper: ReturnType<typeof mount>): void {
  const html = wrapper.html();
  // 1) 两个金丝雀不得出现。
  expect(html).not.toContain(EXPLAIN_CANARY);
  expect(html).not.toContain(CONCEPT_CANARY);
  // 2) 契约字段名不得出现（属性名 / JSON 键都可能泄题）。
  expect(html).not.toContain("correct_index");
  expect(html).not.toContain("explain");
  expect(html).not.toContain("concept_name");
  // 3) 答案位置不得被编码：每个选项按钮的类只允许裸选项或用户选中两种形态。
  const options = wrapper.findAll("button.quiz-modal__option");
  expect(options.length).toBe(4);
  for (const button of options) {
    const classes = button.classes().filter((c) => c !== "quiz-modal__option");
    for (const cls of classes) {
      expect(cls).toBe("quiz-modal__option--selected");
    }
    expect(button.html()).not.toContain("correct");
  }
}

beforeEach(() => {
  __resetQuizSessionCacheForTests(); // 模块级缓存跨用例隔离
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

describe("门禁二：提交前的 DOM 不含 correct_index 与 explain（E3 第二层）", () => {
  it("active 态渲染的 DOM 里找不到任何金丝雀与契约字段名", async () => {
    const store = await reachActive();
    const wrapper = mount(QuizModal);
    assertDomClean(wrapper);
    // 检测力证明：金丝雀此刻就在内存里 —— 若组件把内存渲染出去，上面的断言必红。
    // 「没渲染」不是「数据没有」。
    expect(store.questions[0].explain).toContain(EXPLAIN_CANARY);
    expect(store.questions[0].concept_name).toContain(CONCEPT_CANARY);
    // UI 形状：题号进度（E5）在，提交按钮因未答完而禁用（E1）。
    expect(wrapper.text()).toContain("第 1/4 题");
    const submit = wrapper.findAll("button").find((b) => b.text() === "提交批改");
    expect(submit).toBeUndefined(); // 第 1 屏是「下一题」，没有提交按钮
  });

  it("逐题作答直到最后一题，提交按钮解锁；全程 DOM 仍无金丝雀", async () => {
    const store = await reachActive();
    const wrapper = mount(QuizModal);
    for (let index = 0; index < 4; index += 1) {
      store.select(0);
      if (index < 3) {
        store.next();
      }
    }
    await flushPromises();
    expect(store.allAnswered).toBe(true);
    assertDomClean(wrapper);
    const submit = wrapper.findAll("button").find((b) => b.text() === "提交批改");
    expect(submit).toBeDefined();
    expect(submit?.attributes("disabled")).toBeUndefined();
  });
});

describe("逐题上屏：收到第 1 题即渲染，不等收齐（边收边答）", () => {
  it("第 1 题帧到达后题干立即可见，DOM 仍无金丝雀，且提示后续命制中", async () => {
    const store = useQuizStore();
    const questions = canaryQuestions();
    // 受控假流：先吐第 1 题，然后停在门后，模拟「其余题目还在命制」。
    const gate: { release: () => void } = { release: () => {} };
    const opened = new Promise<void>((resolve) => {
      gate.release = resolve;
    });
    mockedStreamQuiz.mockImplementation(() =>
      (async function* () {
        yield { type: "question", index: 1, question: questions[0] } as QuizStreamEvent;
        await opened;
        yield { type: "questions", questions } as QuizStreamEvent;
        yield { type: "done" } as QuizStreamEvent;
      })(),
    );
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();

    const wrapper = mount(QuizModal);
    // 第 1 题已上屏、可点选（不再等 4 题收齐才进入作答态）。
    expect(wrapper.text()).toContain("第 1 题：数列极限的定义要求什么？");
    expect(wrapper.findAll("button.quiz-modal__option").length).toBe(4);
    assertDomClean(wrapper);
    // 仍在命制其余题目：给出真实进度提示而不是假装出完。
    expect(wrapper.find("[data-test='quiz-more-coming']").text()).toContain("1/4");

    gate.release();
    await running;
    await flushPromises();
    expect(wrapper.find("[data-test='quiz-more-coming']").exists()).toBe(false);
    assertDomClean(wrapper);
    wrapper.unmount();
  });
});

describe("门禁二对照面：提交后讲解/正确答案才渲染（E3 第三层）", () => {
  it("submit 后金丝雀出现在 DOM（证明断言有检测力），错题有复习队列按钮（E5）", async () => {
    const store = await reachActive();
    mockedSubmit.mockResolvedValue({ entry_ids: ["1"], mastery: MASTERY });
    const wrapper = mount(QuizModal);
    // 第 1 题选正确项（0），其余三题选错误项（1）→ 1 对 3 错。
    store.select(0);
    for (let index = 1; index < 4; index += 1) {
      store.next();
      store.select(1);
    }
    await store.submit();
    await flushPromises();
    expect(store.status).toBe("submitted");

    const html = wrapper.html();
    // 金丝雀现在**应该**出现：讲解与考点是提交后才能看的内容 —— 证明 assertDomClean
    // 的断言机制真的能抓住「字段进了 DOM」。
    expect(html).toContain(EXPLAIN_CANARY);
    expect(html).toContain(CONCEPT_CANARY);
    // v1.7 需求4：答案行内联渲染块混排会引入空白，去空白后断言（检测力不变）。
    expect((wrapper.element.textContent ?? "").replace(/\s+/g, "")).toContain(
      "正确答案：选项甲2",
    ); // 答错题显示正确答案
    // 每道错题一个可点的「加入复习队列」按钮；点它真的会调用 API 并置灰。
    const reviewButtons = wrapper
      .findAll("button.quiz-modal__review")
      .filter((b) => !b.attributes("disabled"));
    expect(reviewButtons.length).toBe(3);
    mockedReview.mockResolvedValue({ entry_id: "w1", mastery: MASTERY });
    await reviewButtons[0].trigger("click");
    await flushPromises();
    expect(mockedReview).toHaveBeenCalledTimes(1);
    expect(mockedReview.mock.calls[0][0]).toBe("book-a");
    expect(mockedReview.mock.calls[0][1].concept_name).toContain(CONCEPT_CANARY);
  });

  it("降级态不渲染任何题目内容；关闭浮窗把通知转给对话面板并隐藏（E6 + v2.0.1 需求7a）", async () => {
    const store = useQuizStore();
    mockedStreamQuiz.mockImplementation(() =>
      fakeStream([
        { type: "degraded", text: "已切换为普通对话" },
        { type: "delta", text: "先帮你梳理要点" },
        { type: "done" },
      ]),
    );
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    await store.start();
    const wrapper = mount(QuizModal);
    const html = wrapper.html();
    expect(html).not.toContain("correct_index");
    expect(html).not.toContain("explain");
    expect(wrapper.text()).toContain("已切换为普通对话");
    expect(wrapper.text()).toContain("先帮你梳理要点");
    const { useAiStore } = await import("@/stores/ai");
    const ai = useAiStore();
    const close = wrapper.findAll("button").find((b) => b.text() === "回到对话");
    await close?.trigger("click");
    expect(ai.messages).toHaveLength(1);
    expect(ai.messages[0].content).toContain("已切换为普通对话");
    // v2.0.1 需求7a：关闭只隐藏——会话保留（degraded），不再复位 idle。
    expect(store.visible).toBe(false);
    expect(store.status).toBe("degraded");
    expect(wrapper.emitted("close")).toHaveLength(1);
  });
});

describe("v2.0.1 需求7b/8：占位题与行内 spinner 的组件接线", () => {
  it("只收到第 1 题：下一题可进占位题位，占位显示「第 x 题命制中…」与小 spinner", async () => {
    const store = useQuizStore();
    const questions = canaryQuestions();
    const gate: { release: () => void } = { release: () => {} };
    const opened = new Promise<void>((resolve) => {
      gate.release = resolve;
    });
    mockedStreamQuiz.mockImplementation(() =>
      (async function* () {
        yield { type: "question", index: 1, question: questions[0] } as QuizStreamEvent;
        await opened;
        yield { type: "question", index: 2, question: questions[1] } as QuizStreamEvent;
        yield { type: "question", index: 3, question: questions[2] } as QuizStreamEvent;
        yield { type: "question", index: 4, question: questions[3] } as QuizStreamEvent;
        yield { type: "questions", questions } as QuizStreamEvent;
        yield { type: "done" } as QuizStreamEvent;
      })(),
    );
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();
    const wrapper = mount(QuizModal);
    // 答完第 1 题即可点「下一题」（上限按总题数常量 4）。
    store.select(0);
    const nextBtn = wrapper.findAll("button").find((b) => b.text() === "下一题");
    expect(nextBtn).toBeDefined();
    await nextBtn?.trigger("click");
    expect(store.currentIndex).toBe(1);
    const placeholder = wrapper.find("[data-test='quiz-pending-placeholder']");
    expect(placeholder.exists()).toBe(true);
    expect(placeholder.text()).toContain("第 2 题命制中");
    expect(placeholder.find(".quiz-modal__spinner").exists()).toBe(true);
    // 占位题位没有选项按钮（不可作答），DOM 仍无金丝雀。
    expect(wrapper.findAll("button.quiz-modal__option").length).toBe(0);
    expect(wrapper.html()).not.toContain(EXPLAIN_CANARY);
    expect(wrapper.html()).not.toContain(CONCEPT_CANARY);
    // 圆点按总题数渲染 4 个（含未命制到的题位）。
    expect(wrapper.findAll(".quiz-modal__dot").length).toBe(4);
    // 提交禁用原因文案：还有 3 题命制中。
    expect(wrapper.find("[data-test='quiz-submit-hint']").text()).toContain("还有 3 题命制中");

    gate.release();
    await running;
    await flushPromises();
    await nextTick();
    await flushPromises();
    // 第 2 题到达后占位自动消失、题目可答。happy-dom 不跑真实过渡计时，
    // 切题 transition 的离场节点可能滞留 DOM——排除离场克隆后断言。
    const livePlaceholders = wrapper
      .findAll("[data-test='quiz-pending-placeholder']")
      .filter((el) => !el.classes().some((c) => c.endsWith("-leave-active") || c.endsWith("-leave-to")));
    expect(livePlaceholders.length).toBe(0);
    expect(wrapper.findAll("button.quiz-modal__option").length).toBe(4);
    wrapper.unmount();
  });

  it("generating 态：spinner 与命制文案同一行内排列（inline-flex，不再 margin:0 auto 居中）", async () => {
    const store = useQuizStore();
    const gate: { release: () => void } = { release: () => {} };
    const opened = new Promise<void>((resolve) => {
      gate.release = resolve;
    });
    mockedStreamQuiz.mockImplementation(() =>
      (async function* () {
        await opened;
        yield { type: "questions", questions: canaryQuestions() } as QuizStreamEvent;
        yield { type: "done" } as QuizStreamEvent;
      })(),
    );
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();
    const wrapper = mount(QuizModal);
    // happy-dom 不布局：断言 DOM 结构（同一行容器）而非坐标。
    const row = wrapper.find(".quiz-modal__generating-row");
    expect(row.exists()).toBe(true);
    expect(row.find("[data-test='quiz-generating-label']").exists()).toBe(true);
    expect(row.find(".quiz-modal__spinner").exists()).toBe(true);
    // 文案在 spinner 之前（spinner 在文字右边）。
    const children = row.element.children;
    expect(children[0].getAttribute("data-test")).toBe("quiz-generating-label");
    expect(children[1].classList.contains("quiz-modal__spinner")).toBe(true);
    // 4 圆点进度保留。
    expect(wrapper.findAll(".quiz-modal__dot").length).toBe(4);
    gate.release();
    await running;
    wrapper.unmount();
  });

  it("关闭按钮只隐藏：generating 会话保留，重开（showWindow）恢复 generating", async () => {
    const store = useQuizStore();
    const gate: { release: () => void } = { release: () => {} };
    const opened = new Promise<void>((resolve) => {
      gate.release = resolve;
    });
    let capturedSignal: AbortSignal | undefined;
    mockedStreamQuiz.mockImplementation((params) =>
      (async function* () {
        capturedSignal = params.signal;
        await opened;
        yield { type: "questions", questions: canaryQuestions() } as QuizStreamEvent;
        yield { type: "done" } as QuizStreamEvent;
      })(),
    );
    store.open("book-a", "极限与连续");
    store.choose("diagnostic");
    const running = store.start();
    await flushPromises();
    const wrapper = mount(QuizModal);
    const closeBtn = wrapper.find("button.quiz-modal__close");
    await closeBtn.trigger("click");
    expect(store.visible).toBe(false);
    expect(capturedSignal?.aborted).toBe(false);
    expect(store.status).toBe("generating");
    expect(wrapper.emitted("close")).toHaveLength(1);
    store.showWindow();
    expect(store.visible).toBe(true);
    expect(store.status).toBe("generating");
    expect(mockedStreamQuiz).toHaveBeenCalledTimes(1);
    gate.release();
    await running;
    await flushPromises();
    expect(store.status).toBe("active");
    expect(wrapper.text()).toContain("第 1 题：数列极限的定义要求什么？");
    wrapper.unmount();
  });
});
