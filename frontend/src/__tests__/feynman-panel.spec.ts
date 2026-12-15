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
  NPopconfirm: {
    name: "NPopconfirm",
    props: ["positiveText", "negativeText"],
    emits: ["positive-click", "negative-click"],
    template:
      '<span class="stub-popconfirm"><slot name="trigger" /><slot />' +
      '<button class="stub-popconfirm-yes" @click="$emit(\'positive-click\')">确认</button>' +
      '<button class="stub-popconfirm-no" @click="$emit(\'negative-click\')">取消</button></span>',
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

  it("1.2.1 任务六：关闭重开后最近一轮以可展开抽屉呈现，内容完整", async () => {
    const store = useFeynmanStore();
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "第 1 题：什么是极限？" },
        { type: "done", turn_index: 0 },
      ]),
    );
    store.open("book-a", "极限与连续");
    await store.start();
    await store.submitAnswer("极限就是无限接近");
    store.close();

    // 重开面板：setup 态下方出现折叠抽屉。
    store.open("book-a", "极限与连续");
    const wrapper = mount(FeynmanPanel);
    const drawer = wrapper.find("[data-test='feynman-last-round']");
    expect(drawer.exists()).toBe(true);
    expect(drawer.element.tagName).toBe("DETAILS");
    // 默认折叠。
    expect((drawer.element as HTMLDetailsElement).open).toBe(false);
    expect(wrapper.find("[data-test='feynman-last-round-toggle']").text()).toContain("上一轮对话");

    // 展开后内容完整：我的回答 + AI 提问都在。
    (drawer.element as HTMLDetailsElement).open = true;
    await flushPromises();
    const text = drawer.element.textContent ?? "";
    expect(text).toContain("极限就是无限接近");
    expect(text).toContain("什么是极限");
    wrapper.unmount();
  });

  it("1.2.1 任务四：档位默认备考复习、可切换、小字说明就位", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    const wrapper = mount(FeynmanPanel);

    // 默认落在备考复习。
    expect(store.guide).toBe("exam");
    const examBtn = wrapper.find("[data-test='feynman-guide-exam']");
    const exploreBtn = wrapper.find("[data-test='feynman-guide-explore']");
    expect(examBtn.exists()).toBe(true);
    expect(examBtn.classes()).toContain("feynman__guide-btn--active");

    // 需求逐字小字说明。
    expect(wrapper.find("[data-test='feynman-guide-hint']").text()).toBe(
      "深度探索模式下，AI 会更多地引导用户理解概念；备考复习模式下，AI 会更多地引导用户练习解题",
    );

    // 切换到深度探索真的写回 store。
    await exploreBtn.trigger("click");
    expect(store.guide).toBe("explore");
    expect(exploreBtn.classes()).toContain("feynman__guide-btn--active");

    // 切回备考复习。
    await examBtn.trigger("click");
    expect(store.guide).toBe("exam");
  });

  it("v1.2.6：习题篇目在章节下拉里完全不出现（不是灰化禁选）", async () => {
    const { useReaderStore } = await import("@/stores/reader");
    const reader = useReaderStore();
    reader.flatNodes = [
      { id: "n1", kind: "md", title: "05-不定积分", path: "concepts/05-不定积分.md" },
      { id: "n2", kind: "md", title: "05-不定积分练习", path: "concepts/05-不定积分练习.md" },
      { id: "n3", kind: "md", title: "习题册", path: "exercises/习题册.md" },
      { id: "n4", kind: "md", title: "学习地图", path: "00-Dashboard/学习地图.md" },
    ] as never;
    const store = useFeynmanStore();
    store.open("book-a", "");
    const wrapper = mount(FeynmanPanel);

    const labels = wrapper.find(".feynman__chapter").findAll("option").map((o) => o.text());
    expect(labels).toEqual(["05-不定积分"]);
    const html = wrapper.find(".feynman__chapter").html();
    expect(html).not.toContain("练习");
    expect(html).not.toContain("习题");
    expect(html).not.toContain("不可讲解");
  });

  it("改题数控件真的写回 store（不是只改了 DOM）", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    const wrapper = mount(FeynmanPanel);

    await wrapper.find(".feynman__count").setValue(8);
    await flushPromises();

    expect(store.questionCount).toBe(8);
  });

  it("v1.2.4：章节为空时点开始不发流，提示「请选择章节」且选择框红框", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "第 1 题" },
        { type: "done", turn_index: 0 },
      ]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "");
    const wrapper = mount(FeynmanPanel);

    const start = wrapper.find(".feynman__start");
    // 按钮不再静默禁用：可点击，但点击被拦截。
    expect((start.element as HTMLButtonElement).disabled).toBe(false);
    await start.trigger("click");
    await flushPromises();

    expect(mockedStream).not.toHaveBeenCalled();
    const alert = wrapper.find("[data-test='feynman-chapter-error']");
    expect(alert.exists()).toBe(true);
    expect(alert.text()).toContain("请选择章节");
    expect(wrapper.find(".feynman__chapter").classes()).toContain("feynman__chapter--error");

    // 章节控件已从自由输入框改为下拉（选项来自当前书的真实文档）。本用例的挂载
    // 环境没有文档树，下拉里没有任何 option 可选，所以直接驱动 store —— 这正是
    // 用户在下拉里选中一项后发生的事，断言意图（参数齐备才可开轮）不变。
    store.setChapter("导数");
    await flushPromises();
    await wrapper.find(".feynman__start").trigger("click");
    await flushPromises();
    expect(mockedStream).toHaveBeenCalledTimes(1);
    expect(wrapper.find("[data-test='feynman-chapter-error']").exists()).toBe(false);
    // 开轮成功后 setup 配置区整体卸载（进入答题态），章节选择框不复存在；
    // 红框类自然随之消失。若配置区仍在（异常路径），则断言红框已清除。
    const chapterAfter = wrapper.find(".feynman__chapter");
    if (chapterAfter.exists()) {
      expect(chapterAfter.classes()).not.toContain("feynman__chapter--error");
    }
  });

  it("v1.2.4：综合模式不足 2 章时点开始给出对应提示且不发流", async () => {
    const store = useFeynmanStore();
    store.open("book-a", "");
    store.setMode("comprehensive", ["极限与连续"]);
    const wrapper = mount(FeynmanPanel);

    await wrapper.find(".feynman__start").trigger("click");
    await flushPromises();

    expect(mockedStream).not.toHaveBeenCalled();
    const alert = wrapper.find("[data-test='feynman-chapter-error']");
    expect(alert.exists()).toBe(true);
    expect(alert.text()).toContain("至少选择 2 个章节");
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

  it("AI 性格下拉渲染两档，默认好奇的学生（1.2 F63）", () => {
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    const wrapper = mount(FeynmanPanel);

    const persona = wrapper.find(".feynman__persona");
    expect(persona.exists()).toBe(true);
    expect((persona.element as HTMLSelectElement).value).toBe("student");
    const labels = persona.findAll("option").map((o) => o.text());
    expect(labels).toEqual(["好奇的学生", "循循善诱的教师"]);
  });

  it("改性格控件真的写回 store，并随开轮请求发出", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "第 1 题" },
        { type: "done", turn_index: 0 },
      ]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    const wrapper = mount(FeynmanPanel);

    await wrapper.find(".feynman__persona").setValue("teacher");
    await flushPromises();
    expect(store.persona).toBe("teacher");

    await wrapper.find(".feynman__start").trigger("click");
    await flushPromises();
    expect(mockedStream.mock.calls[0][0].persona).toBe("teacher");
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

describe("FeynmanPanel：v2.0.1 需求10/14 关闭保留本轮与 markdown 核对", () => {
  it("关闭按钮走 close：本轮成为可恢复上下文（hasResumableRound=true）", async () => {
    const store = useFeynmanStore();
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "delta", text: "第 1 题：什么是极限？" },
        { type: "done", turn_index: 0 },
      ]),
    );
    store.open("book-a", "极限与连续");
    await store.start();
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    await wrapper.find(".feynman__close").trigger("click");
    expect(store.status).toBe("idle");
    expect(store.hasResumableRound).toBe(true);
    expect(store.lastRound!.history.some((m) => m.content.includes("什么是极限"))).toBe(true);
    wrapper.unmount();
  });

  it("清单证据/建议里的 markdown 与公式真的渲染（不再是裸文本）", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([
        {
          type: "weaknesses",
          round_id: "r1",
          weaknesses: [
            {
              concept_name: "极限的唯一性",
              severity: "错误",
              evidence: "第 2 题：**唯一性**判断错误，$\\varepsilon$ 取值不当",
              suggestion: "重述 $\\varepsilon$-$\\delta$ 定义",
            },
          ],
          passed: [],
        },
        { type: "done", turn_index: 6 },
      ]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.status = "awaiting";
    store.turnIndex = store.questionCount;
    await store.requestClosing();
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    const evidence = wrapper.find(".feynman__evidence");
    expect(evidence.find("strong").exists()).toBe(true);
    expect(evidence.find(".katex").exists()).toBe(true);
    expect(evidence.element.textContent).not.toContain("**");
    expect(wrapper.find(".feynman__suggestion .katex").exists()).toBe(true);
    wrapper.unmount();
  });
});

describe("FeynmanPanel：D7 收尾清单与失败重试", () => {
  it("清单四字段全部上屏", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "weaknesses", round_id: "r1", weaknesses: WEAKNESSES, passed: [] },
        { type: "done", turn_index: 6 },
      ]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.status = "awaiting";
    // 1.1（N09）：收尾只在最后一题后允许，先把进度推到末题。
    store.turnIndex = store.questionCount;
    await store.requestClosing();
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    const item = wrapper.find(".feynman__weak");
    expect(item.find(".feynman__concept").text()).toBe("极限的唯一性");
    expect(item.find(".feynman__severity").text()).toBe("错误");
    // v2.0.1 需求14：证据/建议走 AiMarkdown（v-html 内容不在 wrapper.text()）。
    expect(item.find(".feynman__evidence").element.textContent).toContain("第 2 题");
    expect(item.find(".feynman__suggestion").element.textContent).toContain("量词顺序");
    expect(item.find(".feynman__evidence").classes()).toContain("ai-md");
    expect(item.find(".feynman__suggestion").classes()).toContain("ai-md");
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
    store.turnIndex = store.questionCount;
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
    store.turnIndex = store.questionCount;
    await store.requestClosing();
    const wrapper = mount(FeynmanPanel);
    await flushPromises();
    const before = mockedStream.mock.calls.length;

    mockedStream.mockImplementation(() =>
      fakeStream([
        { type: "weaknesses", round_id: "r1", weaknesses: WEAKNESSES, passed: [] },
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
        { type: "weaknesses", round_id: "r1", weaknesses: [], passed: [] },
        { type: "done", turn_index: 6 },
      ]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.status = "awaiting";
    store.turnIndex = store.questionCount;
    await store.requestClosing();
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    expect(wrapper.find(".feynman__empty").exists()).toBe(true);
    expect(wrapper.find(".feynman__closing-failed").exists()).toBe(false);
  });

  it("全对时展示已掌握概念（1.2 F73）", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([
        {
          type: "weaknesses",
          round_id: "r1",
          weaknesses: [],
          passed: ["极限的唯一性", "ε-δ 定义"],
        },
        { type: "done", turn_index: 6 },
      ]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.status = "awaiting";
    store.turnIndex = store.questionCount;
    await store.requestClosing();
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    expect(wrapper.find(".feynman__empty").exists()).toBe(true);
    const passed = wrapper.findAll(".feynman__passed-item").map((n) => n.text());
    expect(passed).toEqual(["极限的唯一性", "ε-δ 定义"]);
  });
});

describe("FeynmanPanel：收尾门控（v1.8 自动化，取代 1.1 N09 手动按钮）", () => {
  it("手动收尾按钮已删除；store 仍拒绝未到最后一题的提前收尾", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([{ type: "delta", text: "第 1 题" }, { type: "done", turn_index: 0 }]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    await store.start(); // turnIndex=0，共 6 题
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    // v1.8：收尾自动化后手动按钮不复存在。
    expect(wrapper.find(".feynman__closing-btn").exists()).toBe(false);

    // 状态机层闸门保留：绕过界面直接调 requestClosing 也不发流。
    const before = mockedStream.mock.calls.length;
    await store.requestClosing();
    expect(mockedStream.mock.calls.length).toBe(before);
    expect(store.status).toBe("awaiting");
    wrapper.unmount();
  });

  it("最后一题判定完自动收尾：不再需要手动按钮，自动开收尾流", async () => {
    // 第一条流：最后一题的判定正文；第二条流：自动触发的收尾清单。
    mockedStream
      .mockImplementationOnce(() =>
        fakeStream([{ type: "delta", text: "第 6 题判定" }, { type: "done", turn_index: 5 }]),
      )
      .mockImplementationOnce(() =>
        fakeStream([
          {
            type: "weaknesses",
            round_id: "r-auto",
            weaknesses: [],
            passed: ["极限的唯一性"],
          },
          { type: "done", turn_index: 5 },
        ]),
      );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    store.status = "awaiting";
    // v2.1.1 B2：已答完 N-1 题，此刻 awaiting 的是第 N 题；提交它的讲述
    // 触发判定流，判定完（turnIndex=N）才自动收尾。
    store.turnIndex = store.questionCount - 1;
    const wrapper = mount(FeynmanPanel);
    await flushPromises();

    expect(wrapper.find(".feynman__closing-btn").exists()).toBe(false);
    const before = mockedStream.mock.calls.length;
    await store.submitAnswer("最后一题的讲述");
    await flushPromises();

    // 判定流 + 自动收尾流，共两条；终态 closed。
    expect(mockedStream.mock.calls.length).toBe(before + 2);
    expect(mockedStream.mock.calls[before + 1][0].closing).toBe(true);
    expect(store.status).toBe("closed");
    wrapper.unmount();
  });

  it("v2.1.1 B2 回归：第 N-1 题提交后必须出第 N 题，不得提前收尾", async () => {
    // 6 题轮：答完第 5 题（turnIndex 到 5）后，第 6 题的出题/判定流必须先跑，
    // 用户提交第 6 题讲述并判定完才自动收尾——旧阈值 >=N-1 在第 5 次提交后
    // 就收尾，第 6 题从未出过（站主反馈的根因）。
    mockedStream.mockImplementation((params) => {
      if (params.closing) {
        return fakeStream([
          { type: "weaknesses", round_id: params.roundId, weaknesses: [], passed: [] },
          { type: "done", turn_index: params.turnIndex },
        ]);
      }
      return fakeStream([
        { type: "delta", text: `第 ${params.turnIndex + 1} 题：接着讲。` },
        { type: "done", turn_index: params.turnIndex },
      ]);
    });
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续"); // 默认 6 题
    await store.start();
    for (let i = 1; i <= 5; i += 1) {
      await store.submitAnswer(`第 ${i} 题的讲述`);
      // 第 5 次提交后：仍在 awaiting（第 6 题已出），没有任何 closing 流。
      expect(store.status).toBe("awaiting");
      expect(store.turnIndex).toBe(i);
      expect(mockedStream.mock.calls.some(([p]) => p.closing)).toBe(false);
    }
    expect(store.assistantText).toContain("第 6 题");

    await store.submitAnswer("第 6 题的讲述");
    const closingCalls = mockedStream.mock.calls.filter(([p]) => p.closing);
    expect(closingCalls).toHaveLength(1);
    expect(store.status).toBe("closed");
  });
});

describe("FeynmanPanel：知识点覆盖进度（v2.0.0）", () => {
  it("收到 coverage 事件后进度行显示「重点 x/y」", async () => {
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
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    const wrapper = mount(FeynmanPanel);
    await flushPromises();
    await store.start();
    await flushPromises();

    const progress = wrapper.find('[data-test="coverage-progress"]');
    expect(progress.exists()).toBe(true);
    expect(progress.text()).toBe("重点 1/4");
    wrapper.unmount();
  });

  it("无 coverage 事件（旧后端）不渲染覆盖进度", async () => {
    mockedStream.mockImplementation(() =>
      fakeStream([{ type: "delta", text: "第 1 题。" }, { type: "done", turn_index: 0 }]),
    );
    const store = useFeynmanStore();
    store.open("book-a", "极限与连续");
    const wrapper = mount(FeynmanPanel);
    await flushPromises();
    await store.start();
    await flushPromises();

    expect(wrapper.find('[data-test="coverage-progress"]').exists()).toBe(false);
    wrapper.unmount();
  });
});
