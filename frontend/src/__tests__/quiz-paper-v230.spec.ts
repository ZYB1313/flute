/**
 * V2.3.0 命题改造门禁：任选一篇、自定题量到 12、组卷题量说明、少题也能交卷。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/quiz", () => ({
  QUIZ_LEVEL_LABELS: { understand: "概念辨析", apply: "知识应用", integrate: "综合运用" },
  SESSION_TYPE_LABELS: { diagnostic: "诊断测验", specialized: "专项训练", review: "复习回顾" },
  streamQuiz: vi.fn(),
  submitQuizAttempt: vi.fn(),
  addToReviewQueue: vi.fn(),
  fetchMastery: vi.fn(),
  fetchQuizBlueprint: vi.fn(),
  newSubmissionId: vi.fn(() => "test-submission-id"),
}));

import {
  fetchQuizBlueprint,
  streamQuiz,
  submitQuizAttempt,
  type QuizQuestion,
  type QuizStreamEvent,
} from "@/api/quiz";
import QuizModal from "@/components/ai/QuizModal.vue";
import { __resetQuizSessionCacheForTests, useQuizStore } from "@/stores/quiz";
import { useReaderStore } from "@/stores/reader";

const stream = vi.mocked(streamQuiz);
const blueprint = vi.mocked(fetchQuizBlueprint);
const submit = vi.mocked(submitQuizAttempt);

function question(index: number, over: Partial<QuizQuestion> = {}): QuizQuestion {
  return {
    stem: `第 ${index} 题题干`,
    options: ["甲", "乙", "丙", "丁"],
    correct_index: 0,
    explain: `机密讲解${index}`,
    concept_name: `机密概念${index}`,
    difficulty: "easy",
    level: "apply",
    ...over,
  };
}

function play(events: QuizStreamEvent[]): void {
  stream.mockImplementation(() =>
    (async function* () {
      for (const e of events) yield e;
    })(),
  );
}

const NODES = [
  { kind: "md", title: "导数", path: "第三章/导数.md" },
  { kind: "md", title: "小结", path: "第二章/小结.md" },
  { kind: "md", title: "小结", path: "第三章/小结.md" },
  { kind: "md", title: "导数练习", path: "第三章/导数练习.md" },
  { kind: "md", title: "学习地图", path: "学习地图.md" },
];

function open(): { store: ReturnType<typeof useQuizStore>; wrapper: ReturnType<typeof mount> } {
  useReaderStore().flatNodes = NODES as never;
  const store = useQuizStore();
  store.open("book-a", "导数");
  return { store, wrapper: mount(QuizModal) };
}

beforeEach(() => {
  __resetQuizSessionCacheForTests();
  setActivePinia(createPinia());
  vi.clearAllMocks();
  blueprint.mockResolvedValue({
    count: 7,
    found: 9,
    used: 7,
    min: 4,
    max: 20,
    rule: "每个重点知识点命一题",
    sections: [{ level: "apply", label: "知识应用", count: 7, score: 100 }],
    chapters: [
      { title: "导数", points: ["切线", "瞬时速度"], questions: 4, missing: false },
      { title: "小结", points: ["极值"], questions: 3, missing: false },
    ],
  });
});

describe("单章速测", () => {
  it("列出全部正文笔记（同名各一条），不列习题与导引页", async () => {
    const { wrapper } = open();
    await wrapper.find('[data-test="quiz-note-current"]').trigger("click");
    const rows = wrapper.findAll(".note-picker__item").map((r) => r.text());
    expect(rows).toHaveLength(3);
    expect(rows.some((r) => r.includes("第二章"))).toBe(true);
    expect(rows.join()).not.toContain("练习");
    expect(rows.join()).not.toContain("学习地图");
  });

  it("选另一篇 + 12 题，请求带标题、路径与题量；题量不越界", async () => {
    play([{ type: "questions", questions: [question(1)] }, { type: "done" }]);
    const { store, wrapper } = open();
    await wrapper.find('[data-test="quiz-note-current"]').trigger("click");
    await wrapper.find('[data-test="quiz-note-第三章/小结.md"]').trigger("click");
    await wrapper.find('[data-test="quiz-count-12"]').trigger("click");
    expect(wrapper.find('[data-test="quiz-count-plus"]').attributes("disabled")).toBeDefined();
    store.setCount(99);
    expect(store.count).toBe(12);
    store.setCount(0);
    expect(store.count).toBe(1);
    store.setCount(12);
    await wrapper.findAll(".quiz-modal__choice")[0].trigger("click");
    await wrapper.find(".quiz-modal__primary").trigger("click");
    await flushPromises();
    expect(stream.mock.calls[0][0]).toMatchObject({
      chapter: "小结",
      chapterPath: "第三章/小结.md",
      count: 12,
      mode: "single",
    });
  });

  it("换篇后的会话不覆盖原篇，重开能各自恢复", async () => {
    play([{ type: "questions", questions: [question(1)] }, { type: "done" }]);
    const { store } = open();
    store.choose("diagnostic");
    await store.start();
    store.select(2);
    store.hideWindow();
    store.open("book-a", "别的章", "diagnostic");
    store.open("book-a", "导数");
    expect(store.answers).toEqual([2]);
    expect(store.total).toBe(1);
  });
});

describe("综合组卷", () => {
  it("开始前说明题量从哪来，按钮写明题数", async () => {
    const { store, wrapper } = open();
    await wrapper.find('[data-test="quiz-mode-comp"]').trigger("click");
    expect(wrapper.find('[data-test="quiz-blueprint"]').text()).toContain("由所选笔记的重点知识点决定");
    store.setMode("comprehensive", ["导数", "小结"]);
    await flushPromises();
    const text = wrapper.find('[data-test="quiz-blueprint"]').text();
    expect(text).toContain("识别到 9 个重点知识点");
    expect(text).toContain("本卷 7 题");
    expect(text).toContain("每个重点知识点命一题");
    expect(wrapper.find(".quiz-modal__primary").text()).toContain("7 题");
    expect(wrapper.find('[data-test="quiz-count"]').exists()).toBe(false);
  });

  it("某篇没有正文时指名，并且不能开始", async () => {
    blueprint.mockResolvedValue({
      count: 4, found: 1, used: 1, min: 4, max: 20, rule: "", sections: [],
      chapters: [
        { title: "导数", points: ["切线"], questions: 4, missing: false },
        { title: "空篇", points: [], questions: 0, missing: true },
      ],
    });
    const { store, wrapper } = open();
    store.setMode("comprehensive", ["导数", "空篇"]);
    store.choose("diagnostic");
    await flushPromises();
    expect(wrapper.find('[data-test="quiz-blueprint"]').text()).toContain("《空篇》没有可用的正文");
    expect(wrapper.find(".quiz-modal__primary").attributes("disabled")).toBeDefined();
  });

  it("连点两次勾选，只认最后一次的题量", async () => {
    const { store } = open();
    let release: (value: never) => void = () => undefined;
    blueprint.mockReturnValueOnce(new Promise((resolve) => { release = resolve as never; }));
    store.setMode("comprehensive", ["导数", "小结"]);
    const first = store.loadBlueprint();
    await store.loadBlueprint();
    release({ count: 99 } as never);
    await first;
    expect(store.blueprint?.count).toBe(7);
  });
});

describe("作答与交卷", () => {
  it("服务端少出了题：说明原因、收缩题号、仍能交卷并按分值计分", async () => {
    const list = [
      question(1, { score: 60, chapter: "导数" }),
      question(2, { score: 30, chapter: "小结", level: "integrate" }),
    ];
    play([
      { type: "plan", total: 3, sections: [] },
      { type: "question", index: 1, question: list[0] },
      { type: "question", index: 2, question: list[1] },
      { type: "notice", text: "原定 3 题，其中 1 题没有通过查重" },
      { type: "questions", questions: list },
      { type: "done" },
    ]);
    submit.mockResolvedValue({ entry_ids: ["1", "2"], mastery: null as never });
    const { store, wrapper } = open();
    store.setMode("comprehensive", ["导数", "小结"]);
    store.choose("review");
    await store.start();
    await flushPromises();
    expect(store.total).toBe(2);
    expect(wrapper.find('[data-test="quiz-shortfall"]').text()).toContain("没有通过查重");
    expect(wrapper.findAll(".quiz-modal__dot")).toHaveLength(2);
    // 层次与分值可以露出，考点名与讲解不行。
    expect(wrapper.text()).toContain("知识应用 · 60 分");
    expect(wrapper.html()).not.toContain("机密");
    store.select(0);
    await wrapper.findAll(".quiz-modal__dot")[1].trigger("click");
    expect(store.currentIndex).toBe(1);
    store.select(3);
    await store.submit();
    await flushPromises();
    expect(submit.mock.calls[0][1].answers.map((a) => a.question_index)).toEqual([1, 2]);
    const score = wrapper.find('[data-test="quiz-round-score"]').text();
    expect(score).toContain("67 / 100");
    expect(score).toContain("综合运用 0/1");
  });
});
