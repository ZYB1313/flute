/**
 * 「我的学习」页接线测试（C8）。
 *
 * 重点在**一键清空的两道闸**：这是全站唯一不可逆的用户数据操作，误删代价最高。
 * 所以断言的不只是「点了会删」，而是：
 *
 * - 点「一键清空」**只弹确认**，绝不直接发删除请求；
 * - 确认框说清了删什么、不删什么（账号与激活码不动）；
 * - 取消后**没有**任何删除请求发出；
 * - 只有点「确认清空」才真的调 API，且完成后重新聚合（看板应立刻反映结果）。
 *
 * 另外钉住看板是**每次进入实时聚合**：组件不得缓存跨会话统计值，否则刚做完一轮
 * 费曼的用户会看到旧数字（C2/C8：不落文件，也就没有可失效的缓存）。
 */

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/feynman", async (load) => ({
  ...(await load<object>()),
  planFeynman: vi.fn(async () => null),
  listFeynmanSessions: vi.fn(async () => []),
  startFeynmanSession: vi.fn(),
  fetchFeynmanSession: vi.fn(),
  stopFeynmanSession: vi.fn(),
  openFeynmanBranch: vi.fn(),
  streamFeynman: vi.fn(),
  fetchDashboard: vi.fn(),
  signedExportUrl: vi.fn(async (slug: string) => `/api/v1/learning/spaces/${slug}/export?e=1&u=x&n=y&s=z`),
  purgeLearningData: vi.fn(),
  fetchOverallStats: vi.fn(),
  fetchAnswerHistory: vi.fn(),
}));

// v4.7.0：「未归属学习数据」面板挂载即拉列表；不 mock 会打真实 HTTP。
vi.mock("@/api/content", async (load) => ({
  ...(await load<object>()),
  listDetachedSpaces: vi.fn(async () => []),
  assignDetachedSpace: vi.fn(),
}));

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "secondary", "disabled", "tag", "href", "target"],
    emits: ["click"],
    template:
      '<button class="stub-button" :disabled="disabled" :data-href="href" @click="$emit(\'click\')"><slot /></button>',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
  NInput: { name: "NInput", props: ["value", "autosize"], template: "<textarea />" },
  NSelect: {
    name: "NSelect",
    props: ["value", "options", "placeholder"],
    emits: ["update:value"],
    template:
      '<select class="stub-select" :value="value" @change="$emit(\'update:value\', $event.target.value)">' +
      '<option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option>' +
      "</select>",
  },
}));

import {
  fetchAnswerHistory,
  fetchDashboard,
  fetchOverallStats,
  fetchFeynmanSession,
  listFeynmanSessions,
  purgeLearningData,
  type Dashboard,
} from "@/api/feynman";
import { useReaderStore } from "@/stores/reader";
import LearningView from "@/views/LearningView.vue";

import { forked } from "./_feynman";

const mockedDashboard = vi.mocked(fetchDashboard);
const mockedTrees = vi.mocked(listFeynmanSessions);
const mockedTree = vi.mocked(fetchFeynmanSession);
const mockedPurge = vi.mocked(purgeLearningData);
const mockedOverall = vi.mocked(fetchOverallStats);
const mockedHistory = vi.mocked(fetchAnswerHistory);

function concept(name: string, status: string): Dashboard["concepts"][number] {
  return {
    concept_name: name,
    chapter: "极限与连续",
    attempts: 1,
    correct: 0,
    status,
    last_activity_at: null,
  };
}

/** 一份可信的看板数据（非空，便于断言真的渲染了内容）。 */
function board(): Dashboard {
  return {
    chapters: [
      { chapter: "极限与连续", attempts: 8, correct: 5, accuracy: 63, level: "熟悉" },
    ],
    concepts: [
      concept("极限的唯一性", "weak"),
      concept("夹逼准则", "half"),
      concept("连续", "mastered"),
    ],
    stats: {
      total_attempts: 8,
      total_correct: 5,
      accuracy_pct: 63,
      weak_concept_count: 2,
      mastered_concept_count: 3,
      weakness_count: 2,
      feynman_rounds: 1,
      weakest_chapter: "极限与连续",
      strongest_chapter: null,
    },
    weaknesses: [
      {
        concept_name: "极限的唯一性",
        severity: "错误",
        evidence: "第 2 题：把「有定义」当成了「有极限」",
        suggestion: "重述三个量词顺序",
        chapter: "极限与连续",
        question_type: "概念理解",
        ref_node_title: "极限定义",
        created_at: "2026-11-13T12:00:00Z",
      },
    ],
    review_queue: [],
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  mockedDashboard.mockResolvedValue(board());
  mockedTrees.mockResolvedValue([]);
  mockedPurge.mockResolvedValue({ learning_entries: 9, highlights: 4 });
  mockedOverall.mockResolvedValue({ answered: 30, correct: 24, wrong: 6, accuracy: 80 });
  mockedHistory.mockResolvedValue({ items: [], total: 0 });
  const reader = useReaderStore();
  reader.spaces = [
    { id: "s1", slug: "book-a", name: "数学分析" },
    { id: "s2", slug: "book-b", name: "线性代数" },
  ] as never;
  reader.currentSpaceSlug = "book-a";
});

describe("LearningView：看板实时聚合（C2/C8）", () => {
  it("挂载即拉取看板与费曼树，统计值来自后端不重算", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();

    expect(mockedDashboard).toHaveBeenCalledWith("book-a");
    expect(mockedTrees).toHaveBeenCalledWith("book-a");
    const stats = wrapper.findAll(".learning__stat").map((s) => s.text());
    expect(stats[0]).toContain("1");
    expect(stats[0]).toContain("费曼轮次");
    expect(stats[4]).toContain("63%");
    expect(stats[4]).toContain("8 次作答");
  });

  it("今日待复习只列没掌握的知识点，带上问题所在；已掌握的收进折叠区", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();

    expect(wrapper.find(".learning__badge").text()).toBe("2");
    const items = wrapper.findAll(".learning__review");
    expect(items.map((i) => i.find(".learning__concept").text())).toEqual([
      "极限的唯一性",
      "夹逼准则",
    ]);
    expect(items[0].find(".learning__severity").text()).toBe("错误");
    expect(items[0].find(".learning__evidence").text()).toContain("第 2 题");
    expect(items[0].find(".learning__suggestion").text()).toContain("量词顺序");
    // 没有明细的概念退回状态文案，不留空。
    expect(items[1].find(".learning__severity").text()).toBe("半掌握");
    expect(wrapper.find("[data-test='board-mastered']").text()).toContain("连续");
  });

  it("切书重新聚合（不沿用上一本书的数字）", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();
    mockedDashboard.mockClear();

    await wrapper.find(".learning__space").setValue("book-b");
    await flushPromises();

    expect(mockedDashboard).toHaveBeenCalledWith("book-b");
  });

  it("导出点击后签发签名 URL 交浏览器下载（不在前端造 blob）", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();
    const clicks: string[] = [];
    const originalCreate = document.createElement.bind(document);
    vi.spyOn(document, "createElement").mockImplementation((tag: string) => {
      const el = originalCreate(tag);
      if (tag === "a") el.click = () => clicks.push(el.getAttribute("href") ?? "");
      return el;
    });

    await wrapper.find(".learning__export").trigger("click");
    await flushPromises();

    expect(clicks).toHaveLength(1);
    expect(clicks[0]).toContain("/api/v1/learning/spaces/book-a/export");
    expect(clicks[0]).toContain("s=z");
    vi.restoreAllMocks();
  });
});

describe("LearningView：一键清空的两道闸（不可逆操作）", () => {
  it("点「一键清空」只弹确认，绝不直接发删除请求", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();

    await wrapper.find(".learning__purge").trigger("click");
    await flushPromises();

    expect(wrapper.find(".learning__confirm").exists()).toBe(true);
    expect(mockedPurge).not.toHaveBeenCalled();
  });

  it("确认框说清删什么、不删什么", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();
    await wrapper.find(".learning__purge").trigger("click");
    await flushPromises();

    const text = wrapper.find(".learning__confirm-text").text();
    expect(text).toContain("无法恢复");
    expect(text).toContain("账号");
    expect(text).toContain("激活码");
  });

  it("取消后没有任何删除请求发出", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();
    await wrapper.find(".learning__purge").trigger("click");
    await flushPromises();

    const buttons = wrapper.find(".learning__confirm-actions").findAll(".stub-button");
    await buttons[0].trigger("click"); // 取消
    await flushPromises();

    expect(mockedPurge).not.toHaveBeenCalled();
    expect(wrapper.find(".learning__confirm").exists()).toBe(false);
  });

  it("确认才真的删，且完成后重新聚合看板", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();
    mockedDashboard.mockClear();

    await wrapper.find(".learning__purge").trigger("click");
    await flushPromises();
    // V2.0.1 需求12：确认框必须如实告知划线保留（后端 purge 不再删 Highlight）。
    expect(wrapper.find(".learning__confirm-text").text()).toContain("划线保留");
    const buttons = wrapper.find(".learning__confirm-actions").findAll(".stub-button");
    await buttons[1].trigger("click"); // 确认清空
    await flushPromises();

    expect(mockedPurge).toHaveBeenCalledWith("book-a");
    // 清完必须重新聚合，否则用户还看着旧数字。
    expect(mockedDashboard).toHaveBeenCalledWith("book-a");
    // V2.0.1 需求12：不再显示「已清空 X 条、画线 X 条」通知。
    expect(wrapper.find(".learning__notice").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("已清空");
    // 顺序钉住：先按书聚合（load），再刷新跨书总数（loadOverall）。
    const dashboardOrder = mockedDashboard.mock.invocationCallOrder.at(-1)!;
    const overallOrder = mockedOverall.mock.invocationCallOrder.at(-1)!;
    expect(overallOrder).toBeGreaterThan(dashboardOrder);
  });

  it("清空失败显示人话错误，不静默吞掉", async () => {
    mockedPurge.mockRejectedValue(new Error("网络请求失败"));
    const wrapper = mount(LearningView);
    await flushPromises();

    await wrapper.find(".learning__purge").trigger("click");
    await flushPromises();
    const buttons = wrapper.find(".learning__confirm-actions").findAll(".stub-button");
    await buttons[1].trigger("click");
    await flushPromises();

    expect(wrapper.find(".learning__error").exists()).toBe(true);
    expect(wrapper.find(".learning__notice").exists()).toBe(false);
  });
});

describe("LearningView：1.1 来源标注与滚动结构", () => {
  it("薄弱点按来源标注：费曼讲解 / 命题测验；无来源不显示", async () => {
    const data = board();
    data.concepts = ["费曼概念", "命题概念", "旧记录概念"].map((n) => concept(n, "weak"));
    data.weaknesses = [
      { ...data.weaknesses[0], concept_name: "费曼概念", source: "feynman" },
      {
        ...data.weaknesses[0],
        concept_name: "命题概念",
        source: "quiz_review_queue",
      },
      { ...data.weaknesses[0], concept_name: "旧记录概念", source: null },
    ];
    mockedDashboard.mockResolvedValue(data);
    const wrapper = mount(LearningView);
    await flushPromises();

    const items = wrapper.findAll(".learning__review");
    expect(items.length).toBe(3);
    expect(items[0].find(".learning__source").text()).toBe("费曼讲解");
    expect(items[1].find(".learning__source").text()).toBe("命题测验");
    expect(items[2].find(".learning__source").exists()).toBe(false);
  });

  it("外层是全高滚动容器，内层负责居中排版（不可下滑的根因修复）", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();

    // 双层结构：.learning 承接布局高度并内滚，.learning__inner 才是内容列。
    // 合在一层时内容按自身长高、被外层 overflow:hidden 裁掉，正是原缺陷。
    const outer = wrapper.find(".learning");
    const inner = wrapper.find(".learning__inner");
    expect(outer.exists()).toBe(true);
    expect(inner.exists()).toBe(true);
    expect(inner.element.parentElement).toBe(outer.element);
    // 统计条、清单等内容都在内层里。
    expect(inner.find(".learning__stats").exists()).toBe(true);
    expect(inner.find(".learning__review-list").exists()).toBe(true);
  });
});

describe("LearningView：跨书统计与答题历史（v1.2.4）", () => {
  /** 两本书各一条作答记录：历史层必须能看出跨书来源。 */
  function historyPage(page: number) {
    if (page === 1) {
      return {
        // 总数须超过一页（20 条），否则「下一页」按产品逻辑就该禁用。
        total: 21,
        items: [
          {
            id: "h1",
            space_name: "数学分析",
            question: "极限的定义是什么？",
            user_answer: "ε-δ 语言",
            correct: true,
            created_at: "2026-12-10T10:00:00Z",
          },
          {
            id: "h2",
            space_name: "线性代数",
            question: "矩阵的秩怎么求？",
            user_answer: "不知道",
            correct: false,
            created_at: "2026-12-09T09:00:00Z",
          },
        ],
      };
    }
    return {
      total: 21,
      items: [
        {
          id: "h3",
          space_name: "数学分析",
          question: "第二页题目",
          user_answer: "第二页答案",
          correct: true,
          created_at: "2026-12-08T08:00:00Z",
        },
      ],
    };
  }

  it("跨书统计与按书统计同在一行，切书时不变", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();
    const cell = () => wrapper.find("[data-test='open-history']").text();
    expect(cell()).toContain("30");
    expect(cell()).toContain("80%");
    mockedOverall.mockClear();
    await wrapper.find(".learning__space").setValue("book-b");
    await flushPromises();
    expect(mockedOverall).not.toHaveBeenCalled();
    expect(cell()).toContain("30");
  });

  it("从统计行打开历史层：题目、用户答案、对错、书名都上屏", async () => {
    mockedHistory.mockImplementation(async (page: number) => historyPage(page));
    const wrapper = mount(LearningView);
    await flushPromises();

    await wrapper.find("[data-test='open-history']").trigger("click");
    await flushPromises();

    expect(mockedHistory).toHaveBeenCalledWith(1);
    const layer = wrapper.find(".learning__history");
    expect(layer.exists()).toBe(true);
    const rows = layer.findAll(".learning__history-item");
    expect(rows.length).toBe(2);
    expect(rows[0].text()).toContain("极限的定义是什么？");
    expect(rows[0].text()).toContain("ε-δ 语言");
    expect(rows[0].text()).toContain("数学分析");
    expect(rows[0].find(".learning__history-verdict").text()).toContain("答对");
    expect(rows[1].text()).toContain("线性代数");
    expect(rows[1].find(".learning__history-verdict").text()).toContain("答错");
  });

  it("切到「答错」只展示答错记录，并注明按当前页过滤的口径", async () => {
    mockedHistory.mockImplementation(async (page: number) => historyPage(page));
    const wrapper = mount(LearningView);
    await flushPromises();

    await wrapper.find("[data-test='open-history']").trigger("click");
    await flushPromises();
    await wrapper.find("[data-test='history-wrong']").trigger("click");

    const rows = wrapper.findAll(".learning__history-item");
    expect(rows.length).toBe(1);
    expect(rows[0].text()).toContain("矩阵的秩怎么求？");
    expect(wrapper.find(".learning__history-filter-note").text()).toContain("当前页");
  });

  it("历史层翻页调 page=2；关闭后层消失", async () => {
    mockedHistory.mockImplementation(async (page: number) => historyPage(page));
    const wrapper = mount(LearningView);
    await flushPromises();

    await wrapper.find("[data-test='open-history']").trigger("click");
    await flushPromises();
    await wrapper.find(".learning__history-next").trigger("click");
    await flushPromises();

    expect(mockedHistory).toHaveBeenCalledWith(2);
    const rows = wrapper.findAll(".learning__history-item");
    expect(rows.length).toBe(1);
    expect(rows[0].text()).toContain("第二页题目");

    await wrapper.find(".learning__history-close").trigger("click");
    await flushPromises();
    expect(wrapper.find(".learning__history").exists()).toBe(false);
  });

  it("清空成功后同时刷新跨书统计（否则用户还看着旧总数）", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();
    mockedOverall.mockClear();

    await wrapper.find(".learning__purge").trigger("click");
    await flushPromises();
    const buttons = wrapper.find(".learning__confirm-actions").findAll(".stub-button");
    await buttons[1].trigger("click"); // 确认清空
    await flushPromises();

    expect(mockedOverall).toHaveBeenCalled();
  });
});

describe("LearningView：费曼学习树（v3.3.0）", () => {
  it("默认展开最近一棵；点节点就在本页看当时的问答", async () => {
    mockedTrees.mockResolvedValue([forked()]);
    mockedTree.mockResolvedValue(forked());
    const wrapper = mount(LearningView);
    await flushPromises();

    expect(mockedTree).toHaveBeenCalledWith("book-a", "s1");
    expect(wrapper.find("[data-test='tree-tab-s1']").attributes("aria-selected")).toBe("true");
    await wrapper.find("[data-test='tree-node-m1']").trigger("click");
    const review = wrapper.find("[data-test='talk-review']");
    expect(review.text()).toContain("用两边夹住");
    expect(review.text()).toContain("漏了一个条件");
  });

  it("待复习的知识点一键跳到对应分叉", async () => {
    const data = board();
    data.weaknesses = [{ ...data.weaknesses[0], session_id: "s1", node_id: "b1" }];
    mockedDashboard.mockResolvedValue(data);
    mockedTrees.mockResolvedValue([forked()]);
    const tree = forked();
    tree.nodes[3] = { ...tree.nodes[3]!, messages: [{ role: "assistant", content: "先看这个" }] };
    mockedTree.mockResolvedValue(tree);
    const wrapper = mount(LearningView);
    await flushPromises();

    await wrapper.find("[data-test='go-fork']").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test='tree-node-b1']").attributes("aria-current")).toBe("true");
    expect(wrapper.find("[data-test='open-tree']").text()).toContain("先看这个");
  });

  it("下线的板块不再出现；改版前的记录只读保留", async () => {
    const data = board();
    data.feynman_tracks = [
      {
        round_id: "old",
        chapter: "旧章",
        created_at: "2026-11-01T00:00:00Z",
        has_trace: true,
        tree: [
          {
            index: 1,
            concept: "旧概念",
            verdict: "wrong",
            is_followup: false,
            parent_index: null,
            related: [],
            drift: false,
          },
        ],
      },
    ];
    mockedDashboard.mockResolvedValue(data);
    const wrapper = mount(LearningView);
    await flushPromises();
    for (const gone of ["追问热点", "偏航统计", "概念网络", "探究轨迹"]) {
      expect(wrapper.text()).not.toContain(gone);
    }
    const legacy = wrapper.find("[data-test='board-legacy']");
    expect(legacy.text()).toContain("旧概念");
    expect(legacy.findAll("button")).toHaveLength(0);
  });

  it("清空后手里的树一并丢掉", async () => {
    mockedTrees.mockResolvedValueOnce([forked()]).mockResolvedValue([]);
    mockedTree.mockResolvedValue(forked());
    const wrapper = mount(LearningView);
    await flushPromises();
    await wrapper.find(".learning__purge").trigger("click");
    await wrapper.find(".learning__confirm-actions").findAll(".stub-button")[1].trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test='open-tree']").exists()).toBe(false);
  });
});
