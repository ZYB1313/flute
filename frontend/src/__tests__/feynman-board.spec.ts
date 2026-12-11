/**
 * 看板深化（v1.8 步5）：四新板块 + 掌握度探究深度 + 英文标记中文映射。
 *
 * 钉死三件事：
 * 1. 展示层映射（§5.3）：weak/fair/good/mastered、passed/half、easy/medium/hard
 *    全部中文上屏，未知值原样返回（后端枚举与存量数据不动，硬红线）。
 * 2. related 契约是**节点序号**（后端 TreeNode.related list[int]，asdict 原样下发），
 *    不是概念名——parseTreeNode 保留数字、滤掉字符串；layoutTree 按序号画虚线。
 * 3. 旧后端/旧数据缺新键（feynman_tracks 等）→ 空态兜底不报错；
 *    无轨迹轮显示逐字文案「该轮无轨迹记录」。
 *
 * api 模块用 importOriginal 保留真实解析函数，只 mock 网络调用（全假数据，不烧 token）。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/feynman", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/feynman")>();
  return {
    ...actual,
    fetchDashboard: vi.fn(),
    fetchReviewDue: vi.fn(),
    fetchOverallStats: vi.fn(),
    fetchAnswerHistory: vi.fn(),
    purgeLearningData: vi.fn(),
    signedExportUrl: vi.fn(async (slug: string) => `/api/v1/learning/spaces/${slug}/export`),
  };
});

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "secondary", "disabled", "tag", "href", "target"],
    emits: ["click"],
    template:
      '<button class="stub-button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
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
  fetchDashboard,
  fetchOverallStats,
  fetchReviewDue,
  parseTreeNode,
  type Dashboard,
} from "@/api/feynman";
import { useReaderStore } from "@/stores/reader";
import { layoutTree } from "@/utils/feynmanTree";
import {
  DIFFICULTY_ZH,
  LEVEL_ZH,
  STATUS_ZH,
  zhDifficulty,
  zhLevel,
  zhStatus,
} from "@/utils/zhLabels";
import LearningView from "@/views/LearningView.vue";

const mockedDashboard = vi.mocked(fetchDashboard);
const mockedDue = vi.mocked(fetchReviewDue);
const mockedOverall = vi.mocked(fetchOverallStats);

describe("zhLabels：§5.3 展示层中文映射（后端枚举不动）", () => {
  it("level 四映射钉死，未知值原样返回", () => {
    expect(LEVEL_ZH).toEqual({
      weak: "薄弱",
      fair: "半掌握",
      good: "良好",
      mastered: "已掌握",
    });
    expect(zhLevel("weak")).toBe("薄弱");
    expect(zhLevel("fair")).toBe("半掌握");
    expect(zhLevel("good")).toBe("良好");
    expect(zhLevel("mastered")).toBe("已掌握");
    // 存量中文旧值/未知值不得被改写或吞掉。
    expect(zhLevel("熟悉")).toBe("熟悉");
    expect(zhLevel("unknown")).toBe("unknown");
  });

  it("status 四映射钉死，未知值原样返回", () => {
    expect(STATUS_ZH).toEqual({
      passed: "已通过",
      weak: "薄弱",
      half: "半掌握",
      mastered: "已掌握",
    });
    expect(zhStatus("passed")).toBe("已通过");
    expect(zhStatus("weak")).toBe("薄弱");
    expect(zhStatus("half")).toBe("半掌握");
    expect(zhStatus("mastered")).toBe("已掌握");
    expect(zhStatus("其他")).toBe("其他");
  });

  it("difficulty 三映射钉死，未知值原样返回", () => {
    expect(DIFFICULTY_ZH).toEqual({ easy: "基础", medium: "进阶", hard: "挑战" });
    expect(zhDifficulty("easy")).toBe("基础");
    expect(zhDifficulty("medium")).toBe("进阶");
    expect(zhDifficulty("hard")).toBe("挑战");
    expect(zhDifficulty("expert")).toBe("expert");
  });
});

describe("related 契约：节点序号（int），不是概念名", () => {
  it("parseTreeNode 保留数字序号、滤掉字符串与脏值", () => {
    const node = parseTreeNode({
      index: 2,
      concept: "化合价",
      related: [1, "氧化数", 99, null],
    });
    expect(node).not.toBeNull();
    expect(node!.related).toEqual([1, 99]);
  });

  it("parseTreeNode 缺 related 兜底空数组（旧数据不报错）", () => {
    const node = parseTreeNode({ index: 1, concept: "极限" });
    expect(node!.related).toEqual([]);
  });

  it("layoutTree 按序号命中画虚线关联边；未命中与自环不画", () => {
    const layout = layoutTree([
      {
        index: 1,
        concept: "氧化数",
        verdict: "correct",
        is_followup: false,
        parent_index: null,
        related: [],
        drift: false,
      },
      {
        index: 2,
        concept: "化合价",
        verdict: "correct",
        is_followup: false,
        parent_index: null,
        related: [1, 99, 2],
        drift: false,
      },
    ]);
    const related = layout.edges.filter((e) => e.kind === "related");
    expect(related).toHaveLength(1);
    expect([related[0].from, related[0].to].sort()).toEqual([1, 2]);
  });
});

/** 带 v1.8 新键的看板数据（与后端 _feynman_tree_blocks 输出同构）。 */
function boardV18(): Dashboard {
  return {
    chapters: [
      { chapter: "极限与连续", attempts: 8, correct: 5, accuracy: 63, level: "weak" },
    ],
    concepts: [
      {
        concept_name: "夹逼定理",
        chapter: "极限与连续",
        attempts: 3,
        correct: 2,
        status: "passed",
        last_activity_at: null,
        depth: "一次通过",
      },
      {
        concept_name: "连续",
        chapter: "极限与连续",
        attempts: 2,
        correct: 0,
        status: "weak",
        last_activity_at: null,
        depth: "仍未通过",
      },
      {
        concept_name: "导数",
        chapter: null,
        attempts: 1,
        correct: 1,
        status: "mastered",
        last_activity_at: null,
        depth: null,
      },
    ],
    stats: {
      total_attempts: 8,
      total_correct: 5,
      accuracy_pct: 63,
      weak_concept_count: 1,
      mastered_concept_count: 1,
      weakness_count: 0,
      feynman_rounds: 2,
      weakest_chapter: "极限与连续",
      strongest_chapter: null,
    },
    weaknesses: [],
    review_queue: [],
    feynman_tracks: [
      {
        round_id: "r2",
        chapter: "极限与连续",
        created_at: "2026-12-10T10:00:00Z",
        tree: [],
        has_trace: false,
        passed: [],
      },
      {
        round_id: "r1",
        chapter: "极限与连续",
        created_at: "2026-12-09T10:00:00Z",
        tree: [
          {
            index: 1,
            concept: "极限",
            verdict: "correct",
            is_followup: false,
            parent_index: null,
            related: [2],
            drift: false,
          },
          {
            index: 2,
            concept: "夹逼定理",
            verdict: "wrong",
            is_followup: false,
            parent_index: null,
            related: [],
            drift: false,
          },
          {
            index: 3,
            concept: "连续",
            verdict: null,
            is_followup: false,
            parent_index: null,
            related: [],
            drift: false,
          },
          {
            index: 4,
            concept: "夹逼定理追问",
            verdict: "correct",
            is_followup: true,
            parent_index: 2,
            related: [],
            drift: true,
          },
        ],
        has_trace: true,
        passed: ["夹逼定理"],
      },
    ],
    followup_hotspots: [
      { concept: "夹逼定理", count: 2 },
      { concept: "连续", count: 1 },
    ],
    drift_stats: {
      total_drifts: 3,
      top_concepts: [{ concept: "夹逼定理", count: 1 }],
      per_round: [
        { round_id: "r1", drift_count: 1 },
        { round_id: "r2", drift_count: 2 },
      ],
      mainline_completion_pct: 66.7,
    },
    concept_network: {
      nodes: [
        { concept: "极限", chapter: "第一章" },
        { concept: "夹逼定理", chapter: "第一章" },
        { concept: "导数", chapter: "第二章" },
        { concept: "连续", chapter: "第一章" },
      ],
      edges: [
        { from: "极限", to: "夹逼定理" },
        { from: "导数", to: "连续" },
      ],
    },
  } as Dashboard;
}

/** 旧后端看板：完全没有 v1.8 新键（硬红线：不报错、空态兜底）。 */
function boardOld(): Dashboard {
  return {
    chapters: [
      { chapter: "极限与连续", attempts: 8, correct: 5, accuracy: 63, level: "熟悉" },
    ],
    concepts: [],
    stats: {
      total_attempts: 8,
      total_correct: 5,
      accuracy_pct: 63,
      weak_concept_count: 0,
      mastered_concept_count: 0,
      weakness_count: 0,
      feynman_rounds: 0,
      weakest_chapter: null,
      strongest_chapter: null,
    },
    weaknesses: [],
    review_queue: [],
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  mockedDashboard.mockResolvedValue(boardV18());
  mockedDue.mockResolvedValue({ count: 0, items: [] });
  mockedOverall.mockResolvedValue({ answered: 0, correct: 0, wrong: 0, accuracy: 0 });
  const reader = useReaderStore();
  reader.spaces = [{ id: "s1", slug: "book-a", name: "数学分析" }] as never;
  reader.currentSpaceSlug = "book-a";
});

describe("LearningView：v1.8 四新板块 + 概念掌握", () => {
  it("探究轨迹/追问热点/偏航统计/概念网络/概念掌握五区上屏", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();

    for (const key of [
      "board-trails",
      "board-hotspots",
      "board-drift",
      "board-network",
      "board-concepts",
    ]) {
      expect(wrapper.find(`[data-test='${key}']`).exists()).toBe(true);
    }
    const text = wrapper.text();
    expect(text).toContain("探究轨迹");
    expect(text).toContain("追问热点");
    expect(text).toContain("偏航统计");
    expect(text).toContain("概念网络");
    expect(text).toContain("概念掌握");
  });

  it("探究轨迹：每轮一个入口；点无轨迹轮显示逐字文案「该轮无轨迹记录」", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();

    const items = wrapper.findAll(".learning__track-item");
    expect(items).toHaveLength(2);
    expect(items[0].text()).toContain("极限与连续");
    expect(items[0].text()).toContain("2026-12-10");
    await items[0].trigger("click");
    await flushPromises();

    expect(wrapper.find("[data-test='board-trails']").text()).toContain("该轮无轨迹记录");
    expect(wrapper.find(".learning__track-tree").exists()).toBe(false);
  });

  it("探究轨迹：点有轨迹轮渲染全树 SVG（节点/判定中文/★分叉）", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();

    const items = wrapper.findAll(".learning__track-item");
    await items[1].trigger("click");
    await flushPromises();

    const tree = wrapper.find(".learning__track-tree");
    expect(tree.exists()).toBe(true);
    expect(tree.findAll("circle")).toHaveLength(4);
    expect(tree.text()).toContain("夹逼定理追问");
    expect(tree.text()).toContain("错误");
    expect(tree.text()).toContain("待判定");
    expect(tree.text()).toContain("★");
    // 关联虚线（related 序号 1→2）也要画出来。
    expect(tree.find(".learning__track-edge--related").exists()).toBe(true);
  });

  it("追问热点：概念×次数排行上屏", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();

    const rows = wrapper.findAll(".learning__hotspot");
    expect(rows).toHaveLength(2);
    expect(rows[0].text()).toContain("夹逼定理");
    expect(rows[0].text()).toContain("2");
    expect(rows[1].text()).toContain("连续");
  });

  it("偏航统计：总次数、主线完成率、Top 概念与逐轮明细", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();

    const block = wrapper.find("[data-test='board-drift']");
    expect(block.text()).toContain("3");
    expect(block.text()).toContain("66.7%");
    expect(block.text()).toContain("夹逼定理");
    expect(wrapper.findAll(".learning__drift-round")).toHaveLength(2);
  });

  it("概念网络：节点与跨章虚线边按确定性网格渲染", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();

    const block = wrapper.find("[data-test='board-network']");
    expect(block.find("svg").exists()).toBe(true);
    expect(block.findAll(".learning__network-node")).toHaveLength(4);
    expect(block.findAll(".learning__network-edge")).toHaveLength(2);
    expect(block.text()).toContain("极限");
    expect(block.text()).toContain("导数");
  });

  it("概念掌握表：状态中文映射 + 探究深度列（null 显 —）", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();

    const rows = wrapper.findAll(".learning__concept-row");
    expect(rows).toHaveLength(3);
    expect(rows[0].text()).toContain("已通过");
    expect(rows[0].text()).toContain("一次通过");
    expect(rows[1].text()).toContain("薄弱");
    expect(rows[1].text()).toContain("仍未通过");
    expect(rows[2].text()).toContain("已掌握");
    expect(rows[2].text()).toContain("—");
    expect(wrapper.find("[data-test='board-concepts']").text()).not.toContain("passed");
  });

  it("章节掌握度英文标记中文上屏（weak→薄弱，不再直显英文）", async () => {
    const wrapper = mount(LearningView);
    await flushPromises();

    const table = wrapper.find(".learning__table");
    expect(table.text()).toContain("薄弱");
    expect(table.text()).not.toContain("weak");
  });

  it("旧后端缺新键：四板块空态兜底，不报错不白屏", async () => {
    mockedDashboard.mockResolvedValue(boardOld());
    const wrapper = mount(LearningView);
    await flushPromises();

    expect(wrapper.find(".learning__error").exists()).toBe(false);
    for (const key of [
      "board-trails",
      "board-hotspots",
      "board-drift",
      "board-network",
      "board-concepts",
    ]) {
      expect(wrapper.find(`[data-test='${key}']`).exists()).toBe(true);
    }
    expect(wrapper.findAll(".learning__track-item")).toHaveLength(0);
    expect(wrapper.findAll(".learning__hotspot")).toHaveLength(0);
    expect(wrapper.findAll(".learning__network-node")).toHaveLength(0);
    // 存量中文旧值原样保留（未知映射不改写）。
    expect(wrapper.find(".learning__table").text()).toContain("熟悉");
  });
});
