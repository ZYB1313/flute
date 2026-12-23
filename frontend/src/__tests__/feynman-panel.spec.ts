/**
 * 费曼面板与对话区（v3.3.0）：store 状态有没有正确映射到 DOM。
 *
 * naive-ui 逐个 stub，但忠实复刻 `value` / `update:value` 契约。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  planFeynman: vi.fn(),
  listFeynmanSessions: vi.fn(),
  startFeynmanSession: vi.fn(),
  fetchFeynmanSession: vi.fn(),
  stopFeynmanSession: vi.fn(),
  openFeynmanBranch: vi.fn(),
  streamFeynman: vi.fn(),
}));
vi.mock("@/api/feynman", async (load) => ({ ...(await load<object>()), ...api }));
vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "disabled", "loading", "quaternary"],
    template: '<button :disabled="disabled"><slot /></button>',
  },
  NInput: {
    name: "NInput",
    props: ["value", "type", "maxlength", "autosize", "placeholder"],
    emits: ["update:value"],
    template:
      '<textarea :value="value" :placeholder="placeholder" @input="$emit(\'update:value\', $event.target.value)" />',
  },
  NPopconfirm: {
    name: "NPopconfirm",
    props: ["positiveText", "negativeText"],
    emits: ["positive-click"],
    template: '<span><slot name="trigger" /><slot /></span>',
  },
  NSelect: {
    name: "NSelect",
    props: ["value", "options", "multiple", "filterable", "maxTagCount", "placeholder"],
    emits: ["update:value"],
    template: "<div />",
  },
}));

import FeynmanPanel from "@/components/ai/FeynmanPanel.vue";
import { useFeynmanStore } from "@/stores/feynman";
import { useReaderStore } from "@/stores/reader";

import { done, emit, forked, node, round } from "./_feynman";

beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
  for (const fn of Object.values(api)) fn.mockReset();
  api.listFeynmanSessions.mockResolvedValue([]);
  api.streamFeynman.mockImplementation(() => emit(done));
});

async function panel(session = forked()) {
  const store = useFeynmanStore();
  api.fetchFeynmanSession.mockResolvedValue(session);
  await store.openSession("book-a", session.id);
  return { store, wrapper: mount(FeynmanPanel) };
}

describe("设置页", () => {
  async function setup(plan: unknown) {
    useReaderStore().flatNodes = [
      { kind: "md", title: "函数极限", path: "c/1.md" },
      { kind: "md", title: "02-极限练习", path: "c/2.md" },
      { kind: "md", title: "学习路径图", path: "00-Dashboard/x.md" },
    ] as never;
    api.planFeynman.mockResolvedValue(plan);
    const store = useFeynmanStore();
    store.open("book-a", "函数极限");
    const wrapper = mount(FeynmanPanel);
    await flushPromises();
    return { store, wrapper };
  }
  const plan = {
    question_count: 2,
    point_count: 2,
    slots: [
      { points: ["夹逼准则"], chapter: "函数极限" },
      { points: ["两个重要极限"], chapter: "函数极限" },
    ],
    skipped: [],
  };

  it("开始前写明会考哪些知识点、几道题，没有题数输入框", async () => {
    const { wrapper } = await setup(plan);
    const text = wrapper.find("[data-test='feynman-plan']").text();
    expect(text).toContain("2 个知识点，共 2 道题");
    expect(text).toContain("夹逼准则、两个重要极限");
    expect(wrapper.text()).not.toContain("题数");
  });

  it("只列正文笔记；放不下的知识点明说", async () => {
    const { wrapper } = await setup({ ...plan, skipped: ["归结原则"] });
    const options = wrapper.findComponent({ name: "NSelect" }).props("options") as {
      value: string;
    }[];
    expect(options.map((o) => o.value)).toEqual(["函数极限"]);
    expect(wrapper.find("[data-test='feynman-skipped']").text()).toContain("归结原则");
  });

  it("两种性格、两种模式都直接可选，选了就随开轮发出去", async () => {
    const { store, wrapper } = await setup(plan);
    expect(wrapper.find("[data-test='persona-student']").attributes("aria-checked")).toBe("true");
    expect(wrapper.find("[data-test='guide-exam']").attributes("aria-checked")).toBe("true");
    await wrapper.find("[data-test='persona-teacher']").trigger("click");
    await wrapper.find("[data-test='guide-explore']").trigger("click");
    api.startFeynmanSession.mockResolvedValue(round());
    await store.start();
    expect(api.startFeynmanSession.mock.calls[0]?.[1]).toMatchObject({
      persona: "teacher",
      guide: "explore",
    });
  });

  it("没有知识点清单时不能开始", async () => {
    const { wrapper } = await setup({ ...plan, question_count: 0, slots: [] });
    expect(wrapper.find(".feynman__start").attributes("disabled")).toBeDefined();
  });

  it("有没学完的一轮时可以接着学", async () => {
    api.listFeynmanSessions.mockResolvedValue([round({ id: "half", answered: 1 })]);
    api.fetchFeynmanSession.mockResolvedValue(forked({ id: "half" }));
    const { store, wrapper } = await setup(plan);
    await wrapper.find("[data-test='feynman-resume']").trigger("click");
    await flushPromises();
    expect(store.session?.id).toBe("half");
    expect(wrapper.find("[data-test='talk-question']").text()).toContain("第二题？");
  });
});

describe("主线", () => {
  it("上一题点评、分叉选择、当前题依次出现；推荐继续主线", async () => {
    const { wrapper } = await panel();
    expect(wrapper.find("[data-test='feynman-progress']").text()).toBe("第 2/3 题");
    expect(wrapper.find("[data-test='talk-review']").text()).toContain("部分正确");
    expect(wrapper.find("[data-test='fork-choice']").text()).toContain("两边相等");
    expect(wrapper.find("[data-test='fork-later']").text()).toContain("推荐");
    await wrapper.find("[data-test='fork-later']").trigger("click");
    expect(wrapper.find("[data-test='fork-choice']").exists()).toBe(false);
    expect(wrapper.find("[data-test='talk-question']").text()).toContain("第二题？");
  });

  it("思考期没有进行中的提示（A10）；回车提交，输入法选词的回车不提交", async () => {
    const { wrapper } = await panel();
    expect(wrapper.find("[data-test='talk-waiting']").exists()).toBe(false);
    const input = wrapper.find("textarea");
    await input.setValue("我的讲解");
    input.element.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Enter", isComposing: true, bubbles: true }),
    );
    expect(api.streamFeynman).not.toHaveBeenCalled();
    await input.trigger("keydown", { key: "Enter" });
    await flushPromises();
    expect(api.streamFeynman.mock.calls[0]?.slice(2, 4)).toEqual(["nodes/m2/answer", "我的讲解"]);
  });

  it("出错给人话和重试按钮，重试真的重跑", async () => {
    const { store, wrapper } = await panel(
      forked({ nodes: forked().nodes.map((n) => (n.id === "m2" ? node("m2", { ordinal: 2 }) : n)) }),
    );
    store.error = "回答中断，点击重试";
    await flushPromises();
    await wrapper.find("[data-test='talk-retry']").trigger("click");
    await flushPromises();
    expect(api.streamFeynman.mock.calls[0]?.[2]).toBe("question");
  });
});

describe("分叉", () => {
  it("进去显示所在位置和来回对话，能一步回主线", async () => {
    const session = forked();
    session.nodes[3] = {
      ...session.nodes[3]!,
      status: "learning",
      messages: [
        { role: "assistant", content: "两边要趋向同一个数" },
        { role: "user", content: "为什么？" },
      ],
    };
    session.nodes.push(node("b2", { kind: "branch", parent_id: "b1", ordinal: 5, concept: "趋向" }));
    const { store, wrapper } = await panel(session);
    await store.focusOn("b1");
    await flushPromises();
    expect(wrapper.find("[data-test='talk-path']").text()).toContain("夹逼准则");
    expect(wrapper.text()).toContain("两边要趋向同一个数");
    expect(wrapper.text()).toContain("为什么？");
    // 分叉里再长出的分叉也能直接进去。
    expect(wrapper.find("[data-test='talk-children']").text()).toContain("趋向");
    await wrapper.find("[data-test='back-to-main']").trigger("click");
    expect(wrapper.find("[data-test='talk-question']").text()).toContain("第二题？");
  });

  it("回看答过的题时，可以带着问题从那里开分叉", async () => {
    const { store, wrapper } = await panel();
    api.openFeynmanBranch.mockResolvedValue(node("b9", { kind: "branch", parent_id: "m1" }));
    await store.focusOn("m1");
    await flushPromises();
    await wrapper.find("textarea").setValue("举个例子");
    await wrapper.find("[data-test='talk-send']").trigger("click");
    await flushPromises();
    expect(api.openFeynmanBranch).toHaveBeenCalledWith("book-a", "s1", "m1", "举个例子");
  });
});

describe("小结", () => {
  it("主线走完展示整棵树与成果，点分叉继续追问", async () => {
    const session = forked({ status: "completed", mastered: 2, current_node_id: null });
    session.nodes = session.nodes.map((n) =>
      n.kind === "main" ? { ...n, status: "judged", verdict: n.verdict ?? "correct" } : n,
    );
    const { store, wrapper } = await panel(session);
    const summary = wrapper.find("[data-test='feynman-summary']");
    expect(summary.text()).toContain("3 个知识点里，2 个讲清楚了");
    expect(wrapper.find("textarea").exists()).toBe(false);
    await summary.find("[data-test='tree-node-b1']").trigger("click");
    await flushPromises();
    expect(store.focusId).toBe("b1");
    expect(api.streamFeynman.mock.calls[0]?.[2]).toBe("nodes/b1/turn");
  });
});
