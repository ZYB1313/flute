/**
 * v1.7 需求6：综合测试模式前端门禁。
 *
 * 钉死：模式/章节传参、<2 章不开流、按题章节提交、乱序多选命中同一缓存会话、
 * 一键全选正文排除元信息页（与后端 is_meta_page 同口径）。
 */
import { flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/quiz", () => ({
  QUIZ_LEVEL_LABELS: { understand: "概念辨析", apply: "知识应用", integrate: "综合运用" },
  fetchQuizBlueprint: vi.fn(() => Promise.resolve(null)),
  SESSION_TYPE_LABELS: { diagnostic: "诊断测验", specialized: "专项训练", review: "复习回顾" },
  streamQuiz: vi.fn(),
  submitQuizAttempt: vi.fn(),
  addToReviewQueue: vi.fn(),
  fetchMastery: vi.fn(),
  newSubmissionId: vi.fn(() => "test-submission-id"),
}));

import {
  streamQuiz,
  submitQuizAttempt,
  type QuizQuestion,
  type QuizStreamEvent,
} from "@/api/quiz";
import { __resetQuizSessionCacheForTests, useQuizStore } from "@/stores/quiz";
import { bodyChapters, isMetaPage } from "@/utils/metaPage";

const mockedStreamQuiz = vi.mocked(streamQuiz);
const mockedSubmit = vi.mocked(submitQuizAttempt);

function compQuestion(index: number, chapter: string): QuizQuestion {
  return {
    stem: `第 ${index} 题题干`,
    options: ["甲", "乙", "丙", "丁"],
    correct_index: index % 4,
    explain: "讲解",
    concept_name: `概念${index}`,
    difficulty: "easy",
    chapter,
  };
}

const COMP_FOUR = [
  compQuestion(1, "极限"),
  compQuestion(2, "导数"),
  compQuestion(3, "极限"),
  compQuestion(4, "导数"),
];

function fakeStream(events: QuizStreamEvent[]): AsyncGenerator<QuizStreamEvent> {
  return (async function* () {
    for (const e of events) yield e;
  })();
}

beforeEach(() => {
  __resetQuizSessionCacheForTests(); // 模块级缓存跨用例隔离
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

describe("综合测试 store", () => {
  it("模式与章节传给出题请求", async () => {
    mockedStreamQuiz.mockImplementation(() =>
      fakeStream([{ type: "questions", questions: COMP_FOUR }, { type: "done" }]),
    );
    const store = useQuizStore();
    store.open("book-a", "极限", undefined, "comprehensive", ["极限", "导数"]);
    store.choose("diagnostic");
    await store.start();
    const params = mockedStreamQuiz.mock.calls[0][0];
    expect(params.mode).toBe("comprehensive");
    expect(params.chapters).toEqual(["极限", "导数"]);
    expect(store.status).toBe("active");
  });

  it("少于 2 章不开流", async () => {
    const store = useQuizStore();
    store.open("book-a", "极限", undefined, "comprehensive", ["极限"]);
    store.choose("diagnostic");
    await store.start();
    expect(mockedStreamQuiz).not.toHaveBeenCalled();
    expect(store.error).toContain("2 个章节");
  });

  it("提交按题携带章节", async () => {
    mockedStreamQuiz.mockImplementation(() =>
      fakeStream([{ type: "questions", questions: COMP_FOUR }, { type: "done" }]),
    );
    mockedSubmit.mockResolvedValue({ entry_ids: ["1", "2", "3", "4"], mastery: null as never });
    const store = useQuizStore();
    store.open("book-a", "极限", undefined, "comprehensive", ["极限", "导数"]);
    store.choose("diagnostic");
    await store.start();
    for (let i = 0; i < 4; i += 1) {
      store.select(COMP_FOUR[i].correct_index);
      if (i < 3) store.next();
    }
    await store.submit();
    await flushPromises();
    const body = mockedSubmit.mock.calls[0][1];
    expect(body.answers.map((a) => a.chapter)).toEqual(["极限", "导数", "极限", "导数"]);
  });

  it("乱序多选命中同一缓存会话（关闭重开不重新命题）", async () => {
    mockedStreamQuiz.mockImplementation(() =>
      fakeStream([{ type: "questions", questions: COMP_FOUR }, { type: "done" }]),
    );
    const store = useQuizStore();
    store.open("book-a", "极限", undefined, "comprehensive", ["极限", "导数"]);
    store.choose("diagnostic");
    await store.start();
    store.close(); // v2.0.1：只隐藏，active 会话写缓存且状态保留
    expect(store.visible).toBe(false);
    expect(store.status).toBe("active");
    expect(mockedStreamQuiz).toHaveBeenCalledTimes(1);

    // 乱序重开同模式 → 恢复缓存，不再出题。
    store.open("book-a", "极限", "diagnostic", "comprehensive", ["导数", "极限"]);
    expect(store.status).toBe("active");
    expect(mockedStreamQuiz).toHaveBeenCalledTimes(1);
  });
});

describe("全选正文口径（与后端 is_meta_page 一致）", () => {
  it("排除元信息页与文件夹，去重保序", () => {
    const nodes = [
      { kind: "md", title: "极限", path: "数学/极限.md" },
      { kind: "md", title: "学习地图", path: "数学/学习地图.md" },
      { kind: "md", title: "00-Dashboard", path: "00-Dashboard/x.md" },
      { kind: "md", title: "组卷一", path: "数学/组卷一.md" },
      { kind: "folder", title: "数学", path: "数学" },
      { kind: "md", title: "导数", path: "数学/导数.md" },
      { kind: "md", title: "极限", path: "数学/极限.md" },
    ];
    expect(bodyChapters(nodes)).toEqual(["极限", "导数"]);
    expect(isMetaPage("看板", "")).toBe(true);
    expect(isMetaPage("极限", "数学/极限.md")).toBe(false);
  });

  it("1.2.1 任务二：习题章节不可选，数字前缀正文不误伤", async () => {
    const { isExercisePage } = await import("@/utils/metaPage");
    const nodes = [
      { kind: "md", title: "05-不定积分", path: "concepts/05-不定积分.md" },
      { kind: "md", title: "05-不定积分练习", path: "微积分上/05-不定积分/05-不定积分练习.md" },
      { kind: "md", title: "习题册", path: "习题册.md" },
      { kind: "md", title: "换元积分法", path: "微积分上/05-不定积分/换元积分法.md" },
    ];
    expect(bodyChapters(nodes)).toEqual(["05-不定积分", "换元积分法"]);
    expect(isExercisePage("05-不定积分练习", "")).toBe(true);
    expect(isExercisePage("第一章", "习题/第一章.md")).toBe(true);
    // 正对照：数字前缀本身不是习题特征。
    expect(isExercisePage("05-不定积分", "concepts/05-不定积分.md")).toBe(false);
  });
});
