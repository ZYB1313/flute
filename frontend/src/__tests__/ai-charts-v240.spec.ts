// @vitest-environment jsdom
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ChartMeta } from "@/api/charts";
import { recommendChartKinds } from "@/utils/chartSuggestion";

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
};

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

describe("AI 生图 store（v2.4.0）", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    api.fetchChartMeta.mockReset().mockResolvedValue(META);
    api.streamCreateChart.mockReset();
  });

  it("加载的是后端实时价格，生成中常驻气泡，完成后才变为可点击成功态", async () => {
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
  });

  it("服务端失败帧显示退回说明，气泡保留直到手动关闭", async () => {
    api.streamCreateChart.mockImplementation(async function* () {
      yield { type: "status", chartId: "chart-2", status: "generating", price: 70, kind: "function_plot" };
      yield { type: "error", text: "图解没有通过结构校验，Credits 已退回", refunded: true };
    });
    const store = useChartStore();
    await store.generate({ kind: "function_plot", question: "画个图", answer: ANSWER });
    expect(store.notices).toHaveLength(1);
    expect(store.notices[0]?.status).toBe("error");
    expect(store.notices[0]?.message).toContain("Credits 已退回");
    const key = store.notices[0]!.key;
    store.dismissNotice(key);
    expect(store.notices).toHaveLength(0);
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
});

describe("回答旁的「生图演示」入口（v2.4.0）", () => {
  it("显示实时价格与五类可选图解，选择后进入常驻生成气泡", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    api.fetchChartMeta.mockResolvedValue(META);
    api.streamCreateChart.mockImplementation(async function* () {
      yield { type: "status", chartId: "chart-1", status: "generating", price: 70, kind: "flowchart" };
      yield { type: "done", chart: doneChart() };
    });
    const answer = `${ANSWER} 步骤清晰，可以用流程图整理，两个概念之间的关系也能画出来。`;
    const wrapper = mount(AiChartLauncher, {
      props: { question: "导数是什么？", answer },
      global: { plugins: [pinia] },
    });
    await flushPromises();
    const trigger = wrapper.find('[data-test="ai-chart-open"]');
    expect(trigger.exists()).toBe(true);
    expect(trigger.text()).toContain("生图演示");
    expect(trigger.text()).toContain("70 Credits / 次");
    await trigger.trigger("click");
    await flushPromises();
    expect(wrapper.find('[role="menu"]').exists()).toBe(true);
    expect(wrapper.findAll('[role="menuitem"]')).toHaveLength(5);
    expect(wrapper.text()).toContain("生成失败自动退回");
    await wrapper.find('[data-test="ai-chart-kind-flowchart"]').trigger("click");
    await flushPromises();
    const store = useChartStore();
    expect(api.streamCreateChart).toHaveBeenCalledTimes(1);
    expect(store.notices[0]?.status).toBe("success");
    expect(store.notices[0]?.title).toBe("导数怎么来的");
    wrapper.unmount();
  });
});
