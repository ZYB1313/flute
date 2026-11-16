/**
 * 费曼面板组件：把 store 状态机接到 DOM 的装配测试。
 *
 * 为什么测「接线」而不是测「渲染好不好看」
 * ------------------------------------
 * 状态转移已由 feynman-store.spec.ts 钉住；这里测的是**组件有没有把那些状态正确
 * 映射到 DOM** —— 正是 typecheck 与 build 看不见的接线类 bug：
 *
 * - setup 态三个参数控件是否真的写回 store（D3：参数由控件注入）；
 * - **思考期不得显示任何「进行中」动效**（A10 的用户可见语义：此刻确实没有请求）；
 * - 收尾失败必须显式告知 + 重试按钮真的调 store（D7 禁止静默丢弃）；
 * - 清单四字段是否都上屏（少一个字段用户就看不到「怎么补」）。
 *
 * naive-ui 逐个 stub，且忠实复刻真实契约（`value` / `update:value`）——写成
 * `modelValue` 会让 `v-model:value` 绑不上，测试对着假 API 通过，那正是要防的。
 */

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/feynman", () => ({
  LEVEL_LABELS: { beginner: "入门", intermediate: "进阶", advanced: "精通" },
  MIN_QUESTIONS: 3,
  MAX_QUESTIONS: 10,
  DEFAULT_QUESTIONS: 6,
  SEVERITY_VALUES: ["错误", "未作答", "含糊", "部分正确"],
  streamFeynmanTurn: vi.fn(),
  fetchDashboard: vi.fn(),
  fetchReviewDue: vi.fn(),
  exportUrl: vi.fn(() => "/api/v1/learning/spaces/book-a/export"),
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
}));

import { streamFeynmanTurn, type FeynmanStreamEvent, type WeaknessItem } from "@/api/feynman";
import FeynmanPanel from "@/components/ai/FeynmanPanel.vue";
import { useFeynmanStore } from "@/stores/feynman";

const mockedStream = vi.mocked(streamFeynmanTurn);

/**
 * 造一个依次吐事件的假流。
 *
 * Args:
 *   events: 事件序列。
 *
 * Returns:
 *   AsyncGenerator<FeynmanStreamEvent>: 假流。
 */
function fakeStream(events: FeynmanStreamEvent[]): AsyncGenerator<FeynmanStreamEvent> {
  return (async function* () {
    for (const item of events) {
      yield item;
    }
  })();
}

const WEAKNESSES: WeaknessItem[] = [
  {
    concept_name: "极限的唯一性",
    severity: "错误",
    evidence: "第 2 题：把「有定义」当成了「有极限」",
    suggestion: "回到「极限定义」一节，重述三个量词顺序",
  },
];

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

describe("FeynmanPanel：setup 态参数控件（D3）", () => {
  it("三个控件都渲染，且默认值来自 store", () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    const wrapper = mount(FeynmanPanel);

    expect(wrapper.find(".feynman__chapter").exists()).toBe(true);
    expect(wrapper.find(".feynman__level").exists()).toBe(true);
    expect(wrapper.find(".feynman__count").exists()).toBe(true);
    expect((wrapper.find(".feynman__count").element as HTMLInputElement).value).toBe("6");
    // 开轮前不发请求。
    expect(mockedStream).not.toHaveBeenCalled();
  });

  it("改题数控件真的写回 store（不是只改了 DOM）", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    const wrapper = mount(FeynmanPanel);

    await wrapper.find(".feynman__count").setValue(8);
    await flushPromises();

    expect(store.questionCount).toBe(8);
  });

  it("章节为空时开始按钮禁用（参数不全不开轮）", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "");
    const wrapper = mount(FeynmanPanel);

    const start = wrapper.find(".feynman__start");
    expect((start.element as HTMLButtonElement).disabled).toBe(true);

    // 章节控件已从自由输入框改为下拉（选项来自当前书的真实文档）。本用例的挂载
    // 环境没有文档树，下拉里没有任何 option 可选，所以直接驱动 store —— 这正是
    // 用户在下拉里选中一项后发生的事，断言意图（参数齐备才可开轮）不变。
    store.setChapter("导数");
    await flushPromises();
    expect((wrapper.find(".feynman__start").element as HTMLButtonElement).disabled).toBe(false);
  });

  it("点开始真的调 store.start（发出第一条流）", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "第 1 题：什么是极限？" },
        { type: "done", turn_index: 0 },
      ]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    const wrapper = mount(FeynmanPanel);

    await wrapper.find(".feynman__start").trigger("click");
    await flushPromises();

    expect(mockedStream).toHaveBeenCalledTimes(1);
    expect(store.status).toBe("awaiting");
  });
});

describe("FeynmanPanel：A10 思考期不显示进行中动效", () => {
  it("awaiting 态没有 spinner、没有打字光标，且有讲述输入区", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "第 1 题：什么是极限？" },
        { type: "done", turn_index: 0 },
      ]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    await store.start();
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    expect(store.inFlight).toBe(false);
    expect(wrapper.find(".feynman__spinner").exists()).toBe(false);
    expect(wrapper.find(".feynman__cursor").exists()).toBe(false);
    expect(wrapper.find(".feynman__input").exists()).toBe(true);
    // 明确告诉用户此刻不占通道。
    expect(wrapper.find(".feynman__hint").text()).toContain("不占用");
  });

  it("提交讲解按钮把输入交给 store 并清空草稿", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "第 1 题" },
        { type: "done", turn_index: 0 },
      ]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    await store.start();
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    await wrapper.find(".feynman__input").setValue("极限就是无限接近");
    await wrapper.find(".feynman__submit").trigger("click");
    await flushPromises();

    expect(mockedStream).toHaveBeenCalledTimes(2);
    expect(store.history.some((m) => m.content === "极限就是无限接近")).toBe(true);
    expect((wrapper.find(".feynman__input").element as HTMLTextAreaElement).value).toBe("");
  });

  it("进度显示「第 N/M 题」（K3）", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([{ type: "delta", text: "第 1 题" }, { type: "done", turn_index: 0 }]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    await store.start();
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    expect(wrapper.find(".feynman__progress").text()).toBe("第 1/6 题");
  });
});

describe("FeynmanPanel：D7 收尾清单与失败重试", () => {
  it("清单四字段全部上屏", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "weaknesses", round_id: "r1", weaknesses: WEAKNESSES },
        { type: "done", turn_index: 6 },
      ]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.status = "awaiting";
    await store.requestClosing();
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    const item = wrapper.find(".feynman__weak");
    expect(item.find(".feynman__concept").text()).toBe("极限的唯一性");
    expect(item.find(".feynman__severity").text()).toBe("错误");
    expect(item.find(".feynman__evidence").text()).toContain("第 2 题");
    expect(item.find(".feynman__suggestion").text()).toContain("量词顺序");
  });

  it("解析失败显式告知并给重试按钮，绝不显示成「没有薄弱点」", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "closing_failed", round_id: "r1", text: "坏输出" },
        { type: "done", turn_index: 6 },
      ]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.status = "awaiting";
    await store.requestClosing();
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    expect(wrapper.find(".feynman__closing-failed").exists()).toBe(true);
    expect(wrapper.find(".feynman__retry").exists()).toBe(true);
    // 关键：不能出现「本轮没有发现薄弱点」那种把失败洗成成功的文案。
    expect(wrapper.find(".feynman__empty").exists()).toBe(false);
  });

  it("重试按钮真的调 store.retryClosing（再开一条流）", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "closing_failed", round_id: "r1", text: "坏输出" },
        { type: "done", turn_index: 6 },
      ]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.status = "awaiting";
    await store.requestClosing();
    const wrapper = mount(FeynmanPanel);
    await flushPromises();
    const before = mockedStream.mock.calls.length;

    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "weaknesses", round_id: "r1", weaknesses: WEAKNESSES },
        { type: "done", turn_index: 6 },
      ]),
    );
    await wrapper.find(".feynman__retry").trigger("click");
    await flushPromises();

    expect(mockedStream.mock.calls.length).toBe(before + 1);
    expect(store.status).toBe("closed");
  });

  it("空清单是真实结果，显示「没有发现薄弱点」而非失败态", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "weaknesses", round_id: "r1", weaknesses: [] },
        { type: "done", turn_index: 6 },
      ]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.status = "awaiting";
    await store.requestClosing();
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    expect(wrapper.find(".feynman__empty").exists()).toBe(true);
    expect(wrapper.find(".feynman__closing-failed").exists()).toBe(false);
  });
});
