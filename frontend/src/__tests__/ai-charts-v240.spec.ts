// @vitest-environment jsdom
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ChartMeta } from "@/api/charts";
import { ApiError } from "@/api/client";
import { proposeChart, recommendChartKinds } from "@/utils/chartSuggestion";

const api = vi.hoisted(() => ({
  fetchChartMeta: vi.fn(),
  streamCreateChart: vi.fn(),
}));

vi.mock("@/api/charts", async (importOriginal) => {
  const original = await importOriginal<typeof import("@/api/charts")>();
  return {
    ...original,
    fetchChartMeta: api.fetchChartMeta,
    streamCreateChart: api.streamCreateChart,
  };
});

import { chartSourceKey, useChartStore } from "@/stores/charts";
import AiChartLauncher from "@/components/ai/charts/AiChartLauncher.vue";

const META: ChartMeta = {
  enabled: true,
  price: 70,
  kinds: [
    { value: "concept_map", label: "概念关系图" },
    { value: "comparison_table", label: "对比表" },
    { value: "flowchart", label: "分步流程图" },
    { value: "function_plot", label: "参数 / 函数图像" },
    { value: "geometry", label: "几何探索" },
  ],
  trial: { limit: 3, used: 0, remaining: 3 },
};

function metaWithTrial(remaining: number): ChartMeta {
  return {
    ...META,
    trial: { limit: 3, used: 3 - remaining, remaining },
  };
}

const ANSWER = "导数是函数在某一点的瞬时变化率，可以从平均变化率取极限得到。".repeat(4);

function doneChart(title = "导数怎么来的") {
  return {
    id: "chart-1",
    kind: "flowchart" as const,
    kind_label: "分步流程图",
    title,
    status: "ready" as const,
    credits_cost: 70,
    created_at: "2026-12-20T10:00:00Z",
    completed_at: "2026-12-20T10:00:05Z",
    question: "导数怎么来的？",
    answer_markdown: ANSWER,
    spec: { title, summary: "", steps: [] },
  };
}

function freshPinia() {
  const pinia = createPinia();
  setActivePinia(pinia);
  return pinia;
}

function resetApi() {
  api.fetchChartMeta.mockReset().mockResolvedValue(META);
  api.streamCreateChart.mockReset();
}

describe("AI 生图 store（v2.4.0）", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    resetApi();
  });

  it("加载的是后端实时价格，生成中常驻气泡，完成后才变为可点击成功态并刷新额度", async () => {
    const refreshed = metaWithTrial(2);
    api.fetchChartMeta.mockReset().mockResolvedValueOnce(META).mockResolvedValueOnce(refreshed);
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    api.streamCreateChart.mockImplementation(async function* () {
      yield { type: "status", chartId: "chart-1", status: "generating", price: 70, kind: "flowchart" };
      yield { type: "progress", text: "正在整理图解结构…" };
      await gate;
      yield { type: "done", chart: doneChart() };
    });
    const store = useChartStore();
    await store.loadMeta();
    expect(store.price).toBe(70);
    expect(store.enabled).toBe(true);
    expect(store.meta?.trial?.remaining).toBe(3);

    const run = store.generate({ kind: "flowchart", question: "导数怎么来的？", answer: ANSWER });
    await vi.waitFor(() => expect(api.streamCreateChart).toHaveBeenCalledTimes(1));
    expect(store.notices[0]?.status).toBe("generating");
    expect(store.notices[0]?.message).toBe("正在整理图解结构…");
    expect(store.isGenerating(chartSourceKey("flowchart", "导数怎么来的？", ANSWER))).toBe(true);

    // 双击同一回答的同一种图不会发起第二次调用或重复扣费。
    await store.generate({ kind: "flowchart", question: "导数怎么来的？", answer: ANSWER });
    expect(api.streamCreateChart).toHaveBeenCalledTimes(1);

    release();
    await run;
    expect(store.notices[0]?.status).toBe("success");
    expect(store.notices[0]?.chartId).toBe("chart-1");
    expect(store.notices[0]?.title).toBe("导数怎么来的");
    expect(store.notices[0]?.message).toContain("生图完成");
    expect(api.fetchChartMeta).toHaveBeenCalledTimes(2);
    expect(store.meta?.trial).toEqual({ limit: 3, used: 1, remaining: 2 });
  });

  it("服务端失败帧显示退回说明且不重复拼接，失败后刷新额度但不自行扣次数", async () => {
    const before = metaWithTrial(2);
    const after = metaWithTrial(2);
    api.fetchChartMeta.mockReset().mockResolvedValueOnce(before).mockResolvedValueOnce(after);
    api.streamCreateChart.mockImplementation(async function* () {
      yield { type: "status", chartId: "chart-2", status: "generating", price: 70, kind: "function_plot" };
      yield { type: "error", text: "图解没有通过结构校验，Credits 已退回", refunded: true };
    });
    const store = useChartStore();
    await store.generate({ kind: "function_plot", question: "画个图", answer: ANSWER });
    expect(store.notices).toHaveLength(1);
    expect(store.notices[0]?.status).toBe("error");
    expect(store.notices[0]?.message).toBe("图解没有通过结构校验，Credits 已退回");
    expect(api.fetchChartMeta).toHaveBeenCalledTimes(2);
    expect(store.meta?.trial).toEqual({ limit: 3, used: 1, remaining: 2 });
    const key = store.notices[0]!.key;
    store.dismissNotice(key);
    expect(store.notices).toHaveLength(0);
  });

  it("后端文案已含「已退回」时不再追加 Credits 退回后缀", async () => {
    api.streamCreateChart.mockImplementation(async function* () {
      yield { type: "error", text: "生成超时，本次消耗已退回", refunded: true };
    });
    const store = useChartStore();
    await store.generate({ kind: "flowchart", question: "q", answer: ANSWER });
    expect(store.notices[0]?.status).toBe("error");
    expect(store.notices[0]?.message).toBe("生成超时，本次消耗已退回");
  });

  it("403 试用次数用完时保留服务端说明，并在失败后刷新为 0", async () => {
    api.fetchChartMeta
      .mockReset()
      .mockResolvedValueOnce(metaWithTrial(1))
      .mockResolvedValueOnce(metaWithTrial(0));
    api.streamCreateChart.mockImplementation(async function* () {
      throw new ApiError("试用期内 AI 生图可用 3 次，已全部用完。激活账号后可继续使用", 40315, null, 403);
    });
    const store = useChartStore();
    await store.generate({ kind: "geometry", question: "三角形内角和", answer: ANSWER });
    expect(store.notices[0]?.status).toBe("error");
    expect(store.notices[0]?.message).toBe(
      "试用期内 AI 生图可用 3 次，已全部用完。激活账号后可继续使用",
    );
    expect(api.fetchChartMeta).toHaveBeenCalledTimes(2);
    expect(store.meta?.trial).toEqual({ limit: 3, used: 3, remaining: 0 });
  });

  it("loadMeta(force) 合并进行中的刷新请求，结束后才发起下一次强制刷新", async () => {
    let release!: (meta: ChartMeta) => void;
    const pending = new Promise<ChartMeta>((resolve) => {
      release = resolve;
    });
    api.fetchChartMeta.mockReset().mockReturnValueOnce(pending).mockResolvedValue(metaWithTrial(1));
    const store = useChartStore();
    const first = store.loadMeta(true);
    const second = store.loadMeta(true);
    const third = store.loadMeta();
    expect(api.fetchChartMeta).toHaveBeenCalledTimes(1);
    release(META);
    await Promise.all([first, second, third]);
    expect(store.meta?.trial?.remaining).toBe(3);

    await store.loadMeta();
    expect(api.fetchChartMeta).toHaveBeenCalledTimes(1);
    await store.loadMeta(true);
    expect(api.fetchChartMeta).toHaveBeenCalledTimes(2);
    expect(store.meta?.trial?.remaining).toBe(1);
  });

  it("提示语不承诺保证成功；关闭气泡会尝试中止仍在进行的流", async () => {
    let signal: AbortSignal | undefined;
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    api.streamCreateChart.mockImplementation(async function* (params: { signal?: AbortSignal }) {
      signal = params.signal;
      await gate;
      yield { type: "done", chart: doneChart() };
    });
    const store = useChartStore();
    const run = store.generate({ kind: "flowchart", question: "导数", answer: ANSWER });
    await vi.waitFor(() => expect(store.notices[0]?.status).toBe("generating"));
    const key = store.notices[0]!.key;
    store.dismissNotice(key);
    expect(signal?.aborted).toBe(true);
    release();
    await run;
    expect(store.notices).toHaveLength(0);
  });
});

describe("推图解类型（v2.4.0）", () => {
  it("根据问题与完整回答推荐，不会把短错误消息变成生图入口", () => {
    const kinds = recommendChartKinds(
      "导数和平均变化率有什么区别？",
      `${ANSWER} 比较这两个概念时先看取值范围，再看几何意义，函数图像上就是切线斜率。`,
    );
    expect(kinds).toContain("comparison_table");
    expect(kinds).toContain("function_plot");
    expect(kinds).toContain("concept_map");
    expect(recommendChartKinds("不会", "本书未收录相关内容，无法回答。".repeat(8))).toEqual([]);
    expect(recommendChartKinds("q", "太短")).toEqual([]);
  });

  const CASES: {
    question: string;
    answer: string;
    kind: string;
    label: string;
    approach: string;
  }[] = [
    {
      question: "导数和平均变化率有什么区别？",
      answer: `${ANSWER} 比较这两个概念时，要看取值范围和几何意义，再对照变化率与切线斜率。`,
      kind: "comparison_table",
      label: "对比表",
      approach: "并排对照",
    },
    {
      question: "对比正弦函数和余弦函数的图像与性质",
      answer: `${ANSWER} 比较时可以从函数图像出发，对照两者的单调区间、最值和周期，再用性质解释差异。`,
      kind: "comparison_table",
      label: "对比表",
      approach: "并排对照",
    },
    {
      question: "请用流程图梳理求导数的步骤",
      answer: `${ANSWER} 求导的步骤是：先看函数类型，再套用求导法则，最后化简并检查定义域。`,
      kind: "flowchart",
      label: "分步流程图",
      approach: "箭头",
    },
    {
      question: "函数 y=sin x 的图像有什么特点？",
      answer: `${ANSWER} 从图像看，曲线在定义域内连续，参数变化时单调区间和最值也会变化，可以借助导数判断斜率。`,
      kind: "function_plot",
      label: "参数 / 函数图像",
      approach: "拖动参数",
    },
    {
      question: "三角形内角和为什么等于 180 度？",
      answer: `${ANSWER} 可以过顶点作平行线，利用内错角把三角形的三个内角拼成平角，再结合平行线的性质完成证明。`,
      kind: "geometry",
      label: "几何探索",
      approach: "辅助线",
    },
    {
      question: "请用概念图梳理这些定义之间的关系",
      answer: `${ANSWER} 这几个概念层层包含：定义给出本质含义，性质说明成立条件，分类让概念之间的从属关系更清楚。`,
      kind: "concept_map",
      label: "概念关系图",
      approach: "节点",
    },
  ];

  it("proposeChart 确定性地选出最合适的一类，并给出具体的图解与推理方式说明", () => {
    for (const item of CASES) {
      const proposal = proposeChart(item.question, item.answer);
      expect(proposal, item.question).not.toBeNull();
      expect(proposal?.kind, item.question).toBe(item.kind);
      expect(proposal?.label, item.question).toBe(item.label);
      expect(proposal?.reason.length, item.question).toBeGreaterThan(20);
      expect(proposal?.reason, item.question).toContain(item.approach);
      expect(proposeChart(item.question, item.answer), item.question).toEqual(proposal);
    }
  });

  it("proposeChart 对短回答、拒答和错误文本返回 null", () => {
    expect(proposeChart("q", "太短")).toBeNull();
    expect(proposeChart("不会", "本书未收录相关内容，无法回答。".repeat(8))).toBeNull();
    expect(proposeChart("函数图像", `${ANSWER} 生图失败，请稍后重试。`)).toBeNull();
  });

  it("v3.2.0：降低 70 字门槛；无关键词的实质回答回退到概念关系图", () => {
    const shortAnswer = "导数是瞬时变化率，描述函数值变化的快慢。";
    expect(shortAnswer.length).toBeLessThan(70);
    expect(shortAnswer.length).toBeGreaterThanOrEqual(12);
    expect(recommendChartKinds("导数是什么？", shortAnswer)).toContain("function_plot");
    expect(proposeChart("导数是什么？", shortAnswer)).not.toBeNull();

    const noCue = "水受热后会变成水蒸气，遇冷又会凝结成小水滴。";
    expect(recommendChartKinds("水发生了什么变化", noCue)).toEqual(["concept_map"]);
    expect(proposeChart("水发生了什么变化", noCue)?.kind).toBe("concept_map");
  });
});

describe("回答旁的「生图演示」入口（v2.4.0 issues 6 & 8）", () => {
  const QUESTION = "请用流程图梳理求导数的步骤";
  const CHART_ANSWER = `${ANSWER} 求导的步骤是：先看函数类型，再套用求导法则，最后化简并检查定义域。`;

  async function mountLauncher(meta: ChartMeta = META) {
    const pinia = freshPinia();
    resetApi();
    api.fetchChartMeta.mockResolvedValue(meta);
    const wrapper = mount(AiChartLauncher, {
      props: { question: QUESTION, answer: CHART_ANSWER },
      global: { plugins: [pinia] },
    });
    await flushPromises();
    return wrapper;
  }

  it("点击入口只打开一张确认卡，显示推断类型、理由、价格和体验剩余；确认前不生成", async () => {
    const wrapper = await mountLauncher();
    api.streamCreateChart.mockImplementation(async function* () {
      yield { type: "status", chartId: "chart-1", status: "generating", price: 70, kind: "flowchart" };
      yield { type: "done", chart: doneChart() };
    });
    const proposal = proposeChart(QUESTION, CHART_ANSWER);
    expect(proposal?.kind).toBe("flowchart");

    const trigger = wrapper.find('[data-test="ai-chart-open"]');
    expect(trigger.exists()).toBe(true);
    expect(trigger.text()).toContain("生图演示");
    expect(trigger.text()).toContain("70 Credits / 次");

    await trigger.trigger("click");
    await flushPromises();
    const card = wrapper.find('[role="dialog"]');
    expect(card.exists()).toBe(true);
    expect(wrapper.findAll('[role="menu"]')).toHaveLength(0);
    expect(wrapper.findAll('[role="menuitem"]')).toHaveLength(0);
    expect(wrapper.find('[data-test^="ai-chart-kind-"]').exists()).toBe(false);
    expect(card.text()).toContain(proposal!.label);
    expect(card.text()).toContain(proposal!.reason);
    expect(card.text()).toContain("70 Credits / 次");
    expect(card.text()).toContain("试用体验剩余 3/3 次");
    expect(card.text()).toContain("生成失败自动退回");
    expect(card.text()).toContain("不占体验次数");

    // 打开卡片本身不会触发生成，只有确认按钮才会。
    expect(api.streamCreateChart).not.toHaveBeenCalled();
    expect(useChartStore().notices).toHaveLength(0);

    await wrapper.find('[data-test="ai-chart-confirm"]').trigger("click");
    await flushPromises();
    await vi.waitFor(() => expect(useChartStore().notices[0]?.status).toBe("success"));
    expect(api.streamCreateChart).toHaveBeenCalledTimes(1);
    expect(api.streamCreateChart.mock.calls[0]?.[0]).toMatchObject({
      kind: "flowchart",
      question: QUESTION,
      answer_markdown: CHART_ANSWER,
    });
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("取消、Escape 和外部点击都只关闭确认卡，不触发生成", async () => {
    const wrapper = await mountLauncher();
    const trigger = wrapper.find('[data-test="ai-chart-open"]');

    await trigger.trigger("click");
    await flushPromises();
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true);
    await wrapper.find('[data-test="ai-chart-cancel"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false);

    await trigger.trigger("click");
    await flushPromises();
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true);
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await flushPromises();
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false);

    await trigger.trigger("click");
    await flushPromises();
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true);
    document.body.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    await flushPromises();
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false);

    expect(api.streamCreateChart).not.toHaveBeenCalled();
    expect(useChartStore().notices).toHaveLength(0);
    wrapper.unmount();
  });

  it("仍在流式生成的回答不显示生图入口，流式开始也会关闭已打开的确认卡", async () => {
    const pinia = freshPinia();
    resetApi();
    const wrapper = mount(AiChartLauncher, {
      props: { question: QUESTION, answer: CHART_ANSWER, streaming: true },
      global: { plugins: [pinia] },
    });
    await flushPromises();
    expect(wrapper.find('[data-test="ai-chart-open"]').exists()).toBe(false);

    await wrapper.setProps({ streaming: false });
    await flushPromises();
    const trigger = wrapper.find('[data-test="ai-chart-open"]');
    expect(trigger.exists()).toBe(true);
    await trigger.trigger("click");
    await flushPromises();
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true);

    await wrapper.setProps({ streaming: true });
    await flushPromises();
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="ai-chart-open"]').exists()).toBe(false);

    await wrapper.setProps({ streaming: false });
    await flushPromises();
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false);
    expect(api.streamCreateChart).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("试用次数为 0 时禁用确认，并说明激活后可解锁更多生图次数", async () => {
    const wrapper = await mountLauncher(metaWithTrial(0));
    await wrapper.find('[data-test="ai-chart-open"]').trigger("click");
    await flushPromises();
    const card = wrapper.find('[role="dialog"]');
    expect(card.exists()).toBe(true);
    expect(card.text()).toContain("试用体验剩余 0/3 次");
    expect(card.text()).toContain("激活后可解锁更多生图次数");

    const confirm = wrapper.find('[data-test="ai-chart-confirm"]');
    expect(confirm.attributes("disabled")).toBeDefined();
    await confirm.trigger("click");
    await flushPromises();
    expect(api.streamCreateChart).not.toHaveBeenCalled();
    expect(useChartStore().notices).toHaveLength(0);
    wrapper.unmount();
  });

  it("生成结束后强制刷新 meta，再次打开确认卡显示服务端最新剩余次数", async () => {
    const pinia = freshPinia();
    resetApi();
    api.fetchChartMeta
      .mockReset()
      .mockResolvedValueOnce(metaWithTrial(2))
      .mockResolvedValueOnce(metaWithTrial(2))
      .mockResolvedValue(metaWithTrial(1));
    api.streamCreateChart.mockImplementation(async function* () {
      yield { type: "done", chart: doneChart() };
    });
    const wrapper = mount(AiChartLauncher, {
      props: { question: QUESTION, answer: CHART_ANSWER },
      global: { plugins: [pinia] },
    });
    await flushPromises();
    const trigger = wrapper.find('[data-test="ai-chart-open"]');
    await trigger.trigger("click");
    await flushPromises();
    expect(wrapper.find('[role="dialog"]').text()).toContain("试用体验剩余 2/3 次");

    await wrapper.find('[data-test="ai-chart-confirm"]').trigger("click");
    await flushPromises();
    const store = useChartStore();
    await vi.waitFor(() => expect(store.meta?.trial?.remaining).toBe(1));
    await vi.waitFor(() => expect(store.notices[0]?.status).toBe("success"));
    expect(api.fetchChartMeta).toHaveBeenCalledTimes(3);
    expect(store.meta?.trial).toEqual({ limit: 3, used: 2, remaining: 1 });

    await trigger.trigger("click");
    await flushPromises();
    expect(wrapper.find('[role="dialog"]').text()).toContain("试用体验剩余 1/3 次");
    wrapper.unmount();
  });

  it("非试用账号（trial 为 null）不显示体验次数，确认仍可用", async () => {
    const wrapper = await mountLauncher({ ...META, trial: null });
    await wrapper.find('[data-test="ai-chart-open"]').trigger("click");
    await flushPromises();
    const card = wrapper.find('[role="dialog"]');
    expect(card.exists()).toBe(true);
    expect(card.text()).not.toContain("试用体验剩余");
    expect(wrapper.find('[data-test="ai-chart-confirm"]').attributes("disabled")).toBeUndefined();
    wrapper.unmount();
  });
});
