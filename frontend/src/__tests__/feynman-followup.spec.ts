/**
 * 步4：分叉快照回溯 + 追问态状态机 + 偏航胶囊 + 停止本轮费曼（v1.8）。
 *
 * 规格源：费曼对话树方案_v1.md §4.3/§4.4。核心不变量：
 * - 追问不占主题目额度（turnIndex 不推进、不触发自动收尾）、用户主动追问无限次；
 * - 点 ★ 用分叉时刻的 history 快照重建语境（服务端无状态、前端全量重放，零新表）；
 * - 「停止追问」回主线（该分叉标「已探究」）；「停止本轮费曼」轻确认后终态，
 *   已答数据照常落库（逐轮台账在服务端，前端保留 weaknesses 不丢）；
 * - 偏航胶囊文案逐字照 §4.3，可手动关闭，主线继续；
 * - closed 态拒绝 submitAnswer/requestClosing（防收尾后误推进）。
 *
 * `@/api/feynman` 整体 mock：被测行为是 store 怎么消费事件与驱动状态机，
 * 不是 SSE 字节解析。组件接线用真实 mount（naive-ui 逐个 stub，含 NPopconfirm）。
 */

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { flushPromises, mount } from "@vue/test-utils";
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

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "secondary", "disabled", "quaternary", "tag", "href", "target"],
    emits: ["click"],
    template:
      '<button class="stub-button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  NInput: {
    name: "NInput",
    props: ["value", "type", "placeholder", "disabled", "autosize"],
    emits: ["update:value"],
    template:
      '<textarea class="stub-input" :value="value" :disabled="disabled" @input="$emit(\'update:value\', $event.target.value)"></textarea>',
  },
  NInputNumber: {
    name: "NInputNumber",
    props: ["value", "min", "max"],
    emits: ["update:value"],
    template:
      '<input class="stub-number" type="number" :value="value" @input="$emit(\'update:value\', Number($event.target.value))" />',
  },
  NSelect: {
    name: "NSelect",
    props: ["value", "options", "placeholder"],
    emits: ["update:value"],
    template:
      '<select class="stub-select" :value="value" @change="$emit(\'update:value\', $event.target.value)">' +
      '<option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option>' +
      "</select>",
  },
  // 轻确认桩忠实复刻真实契约：触发器插槽 + positive-click/negative-click。
  NPopconfirm: {
    name: "NPopconfirm",
    props: ["positiveText", "negativeText"],
    emits: ["positive-click", "negative-click"],
    template:
      '<span class="stub-popconfirm"><slot name="trigger" /><slot /><slot name="action">' +
      '<button class="stub-popconfirm-yes" @click="$emit(\'positive-click\')">{{ positiveText }}</button>' +
      '<button class="stub-popconfirm-no" @click="$emit(\'negative-click\')">{{ negativeText }}</button>' +
      "</slot></span>",
  },
}));

import {
  streamFeynmanTurn,
  type FeynmanStreamEvent,
  type FeynmanTurnParams,
  type WeaknessItem,
} from "@/api/feynman";
import FeynmanPanel from "@/components/ai/FeynmanPanel.vue";
import { useFeynmanStore } from "@/stores/feynman";
import type { FeynmanTreeNodeData } from "@/utils/feynmanTree";

const mockedStream = vi.mocked(streamFeynmanTurn);

function src(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf-8");
}

/** 造一个依次吐事件的假流。 */
function fakeStream(events: FeynmanStreamEvent[]): AsyncGenerator<FeynmanStreamEvent> {
  return (async function* () {
    for (const item of events) {
      yield item;
    }
  })();
}

/** 造一个树节点（默认主干、判定正确）。 */
function node(index: number, overrides: Partial<FeynmanTreeNodeData> = {}): FeynmanTreeNodeData {
  return {
    index,
    concept: `概念${index}`,
    verdict: "correct",
    is_followup: false,
    parent_index: null,
    related: [],
    drift: false,
    ...overrides,
  };
}

const WEAKNESSES: WeaknessItem[] = [
  {
    concept_name: "极限的唯一性",
    severity: "错误",
    evidence: "第 2 题：把「有定义」当成了「有极限」",
    suggestion: "回到「极限定义」一节，重述三个量词顺序",
  },
];

/**
 * 走到 closed 态：3 题主线，第 2 题（turnIndex=1 的流）判定 wrong 成分叉，
 * 第 3 题判定流跑完自动收尾（v2.1.1 B2：N 题全部作答且判定后才收尾）。
 * 分叉快照=当时 2 段 history；收尾后 history 6 段，快照严格短于收尾后全量
 * ——回溯断言才有区分度。
 */
async function reachClosedWithFork(
  store: ReturnType<typeof useFeynmanStore>,
): Promise<void> {
  mockedStream.mockImplementation((params: FeynmanTurnParams) => {
    if (params.closing) {
      return fakeStream([
        {
          type: "weaknesses",
          round_id: params.roundId,
          weaknesses: WEAKNESSES,
          passed: [],
          tree: [
            node(1, { concept: "极限的定义", verdict: "correct" }),
            node(2, { concept: "极限的唯一性", verdict: "wrong" }),
          ],
        },
        { type: "done", turn_index: params.turnIndex },
      ]);
    }
    if (params.turnIndex === 0) {
      return fakeStream([
        { type: "delta", text: "第 1 题：什么是极限？" },
        { type: "done", turn_index: 0 },
      ]);
    }
    if (params.turnIndex === 1) {
      return fakeStream([
        { type: "delta", text: "第 2 题：极限唯一吗？" },
        {
          type: "node",
          turn_index: 2,
          index: 2,
          concept: "极限的唯一性",
          verdict: "wrong",
          is_followup: false,
          parent_index: 1,
          related: [],
          drift: false,
        },
        { type: "done", turn_index: 1 },
      ]);
    }
    return fakeStream([
      { type: "delta", text: "第 3 题：连续的几个条件？" },
      { type: "done", turn_index: 2 },
    ]);
  });
  store.open("book-a", "极限与连续");
  store.setQuestionCount(3);
  await store.start();
  await store.submitAnswer("第一题的讲述");
  await store.submitAnswer("第二题的讲述");
  // v2.1.1 B2：第 3 题此时已出（awaiting），提交它的讲述并判定完才自动收尾。
  expect(store.status).toBe("awaiting");
  await store.submitAnswer("第三题的讲述");
  expect(store.status).toBe("closed");
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

describe("feynman store：分叉快照回溯与追问态（§4.3/§4.4）", () => {
  it("closed 态点 ★：恢复分叉时刻 history，带 followupConcept 开流，进入追问态", async () => {
    const store = useFeynmanStore();
    await reachClosedWithFork(store);
    const closedHistory = [...store.history];
    const callsBefore = mockedStream.mock.calls.length;

    mockedStream.mockImplementationOnce(() =>
      fakeStream([
        { type: "delta", text: "我们从唯一性这个疑点继续：你觉得反证法怎么用？" },
        {
          type: "node",
          turn_index: 2,
          index: 3,
          concept: "极限的唯一性",
          verdict: null,
          is_followup: true,
          parent_index: 2,
          related: [],
          drift: false,
        },
        { type: "done", turn_index: 1 },
      ]),
    );
    const fork = store.treeNodes.find((n) => n.index === 2)!;
    await store.startFollowup(fork);

    expect(store.followupActive).toBe(true);
    expect(store.followupConcept).toBe("极限的唯一性");
    const params = mockedStream.mock.calls[callsBefore][0];
    expect(params.followupConcept).toBe("极限的唯一性");
    expect(params.closing).toBe(false);
    // 快照回溯：请求语境截到分叉时刻（不含收尾轮），而非收尾后的全量。
    expect(params.history.length).toBeLessThan(closedHistory.length);
    expect(params.history).toEqual(
      closedHistory.slice(0, params.history.length),
    );
    // 追问节点已长到树上，挂在分叉下。
    // v2.1.1 B2：第 3 题先出题再判定——出题流无 node 帧→兜底节点占 index=3，
    // 第 3 题判定流（假流同样无 node 帧）再兜底出 index=4。追问帧复报 3 但
    // 问句已不同（防撞号）→顺延到全树最大号+1=5，各节点问答互不覆写。
    const followupNode = store.treeNodes.find((n) => n.index === 5)!;
    expect(followupNode.is_followup).toBe(true);
    expect(followupNode.parent_index).toBe(2);
    expect(store.treeNodes.find((n) => n.index === 3)!.is_followup).toBe(false);
    expect(store.treeNodes.find((n) => n.index === 4)!.is_followup).toBe(false);
  });

  it("追问轮不占主题额度：turnIndex 不变、不自动收尾；用户可无限次继续追问", async () => {
    const store = useFeynmanStore();
    await reachClosedWithFork(store);
    const turnBefore = store.turnIndex;
    const countBefore = store.questionCount;

    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "追问讲解：唯一性用反证法……再想想？" },
        { type: "done", turn_index: 1 },
      ]),
    );
    const fork = store.treeNodes.find((n) => n.index === 2)!;
    await store.startFollowup(fork);
    const callsAfterFork = mockedStream.mock.calls.length;
    await store.submitAnswer("我对唯一性的理解");
    await store.submitAnswer("再讲一遍");

    expect(store.turnIndex).toBe(turnBefore);
    expect(store.questionCount).toBe(countBefore);
    // 两次追问各一条流，没有夹带 closing 流（不重复生成整轮清单）。
    const newCalls = mockedStream.mock.calls.slice(callsAfterFork);
    expect(newCalls).toHaveLength(2);
    for (const [params] of newCalls) {
      expect(params.closing).toBe(false);
      expect(params.followupConcept).toBe("极限的唯一性");
    }
    expect(store.status).toBe("awaiting");
  });

  it("停止追问：回主线语境，该分叉标已探究，可再点下一个 ★", async () => {
    const store = useFeynmanStore();
    await reachClosedWithFork(store);
    const closedHistory = [...store.history];
    const closedStatus = store.status;

    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "追问讲解……" },
        { type: "done", turn_index: 1 },
      ]),
    );
    const fork = store.treeNodes.find((n) => n.index === 2)!;
    await store.startFollowup(fork);
    await store.submitAnswer("追问中的讲述");
    store.stopFollowup();

    expect(store.followupActive).toBe(false);
    expect(store.followupConcept).toBe("");
    expect(store.status).toBe(closedStatus);
    expect(store.history).toEqual(closedHistory);
    expect(store.treeNodes.find((n) => n.index === 2)!.explored).toBe(true);
    // 收尾清单不丢（停止追问只回树，不清数据）。
    expect(store.weaknesses).toEqual(WEAKNESSES);
  });

  it("停止本轮费曼：终态 closed，已产出的判定与薄弱点保留", async () => {
    const store = useFeynmanStore();
    await reachClosedWithFork(store);
    store.stopRound();
    expect(store.status).toBe("closed");
    expect(store.weaknesses).toEqual(WEAKNESSES);
    expect(store.followupActive).toBe(false);
    expect(store.inFlight).toBe(false);
  });

  it("closed 态拒绝 submitAnswer 与 requestClosing（防收尾后误推进）", async () => {
    const store = useFeynmanStore();
    await reachClosedWithFork(store);
    const callsBefore = mockedStream.mock.calls.length;
    await store.submitAnswer("收尾后误提交");
    await store.requestClosing();
    expect(mockedStream.mock.calls.length).toBe(callsBefore);
    expect(store.status).toBe("closed");
  });

  it("主线偏航 node 帧→胶囊置位；手动关闭；追问态偏航不弹胶囊", async () => {
    const store = useFeynmanStore();
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "第 1 题：什么是极限？" },
        { type: "done", turn_index: 0 },
      ]),
    );
    store.open("book-a", "极限与连续");
    await store.start();

    mockedStream.mockImplementationOnce(() =>
      fakeStream([
        { type: "delta", text: "你提到了导数，先记下来……" },
        {
          type: "node",
          turn_index: 2,
          index: 2,
          concept: "导数的定义",
          verdict: "partial",
          is_followup: false,
          parent_index: 1,
          related: [],
          drift: true,
        },
        { type: "done", turn_index: 1 },
      ]),
    );
    await store.submitAnswer("我觉得极限就是导数");
    expect(store.driftHintVisible).toBe(true);
    store.dismissDriftHint();
    expect(store.driftHintVisible).toBe(false);
    // 主线继续：状态仍是 awaiting，轮次照常推进。
    expect(store.status).toBe("awaiting");
  });
});

describe("FeynmanPanel：胶囊、停止按钮与追问态接线（§4.3/§4.4）", () => {
  it("偏航胶囊文案逐字照 §4.3，可手动关闭", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.status = "awaiting";
    store.driftHintVisible = true;
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    const pill = wrapper.find("[data-test='drift-pill']");
    expect(pill.exists()).toBe(true);
    expect(pill.text()).toContain(
      "这个问题有点偏离主线了——先走完原定主线，结束后点树上的 ★ 分叉继续追问它",
    );
    await wrapper.find("[data-test='drift-pill-close']").trigger("click");
    expect(store.driftHintVisible).toBe(false);
    wrapper.unmount();
  });

  it("追问态显示概念横幅与「停止追问」，点击回主线", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.status = "awaiting";
    store.followupActive = true;
    store.followupConcept = "极限的唯一性";
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    const banner = wrapper.find("[data-test='followup-banner']");
    expect(banner.exists()).toBe(true);
    expect(banner.text()).toContain("极限的唯一性");
    await wrapper.find("[data-test='stop-followup']").trigger("click");
    expect(store.followupActive).toBe(false);
    wrapper.unmount();
  });

  it("「停止本轮费曼」走轻确认：确认才终止，取消不终止", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.status = "awaiting";
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    const stop = wrapper.find("[data-test='stop-round']");
    expect(stop.exists()).toBe(true);
    // 点按钮本身只弹确认，不直接终止。
    await stop.trigger("click");
    expect(store.status).toBe("awaiting");
    // 取消：状态不变。
    await wrapper.find(".stub-popconfirm-no").trigger("click");
    expect(store.status).toBe("awaiting");
    // 确认：终态。
    await wrapper.find(".stub-popconfirm-yes").trigger("click");
    expect(store.status).toBe("closed");
    wrapper.unmount();
  });

  it("setup/idle 态不显示停止按钮；收尾完成态仍可停止（任意态可停）", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    const wrapper = mount(FeynmanPanel);
    expect(wrapper.find("[data-test='stop-round']").exists()).toBe(false);
    store.status = "closed";
    await flushPromises();
    expect(wrapper.find("[data-test='stop-round']").exists()).toBe(true);
    wrapper.unmount();
  });
});

describe("源码接线：坞站分叉与 API 透传", () => {
  it("AiDock 的 onTreeFork 实装为 startFollowup（不再是桩）", () => {
    const dock = src("../components/ai/AiDock.vue");
    expect(dock).toContain("feynman.startFollowup(node)");
    expect(dock).not.toContain("步4：startFollowup(node)");
  });

  it("api 层把 followupConcept 透传为后端 followup_concept 字段", () => {
    const api = src("../api/feynman.ts");
    expect(api).toContain("followupConcept?: string");
    expect(api).toContain("followup_concept: params.followupConcept ?? \"\"");
  });

  it("树组件给已探究分叉渲染「已探究」标记", () => {
    const tree = src("../components/ai/FeynmanTree.vue");
    expect(tree).toContain("已探究");
    expect(tree).toContain("explored");
  });
});