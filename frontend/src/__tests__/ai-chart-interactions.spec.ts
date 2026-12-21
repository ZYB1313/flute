// @vitest-environment happy-dom
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import type {
  ConceptMapSpec,
  FlowchartSpec,
  FunctionPlotSpec,
  GeometrySpec,
} from "@/api/charts";
import ConceptMapChart from "@/components/ai/charts/ConceptMapChart.vue";
import FlowchartChart from "@/components/ai/charts/FlowchartChart.vue";
import FunctionPlotChart from "@/components/ai/charts/FunctionPlotChart.vue";
import GeometryChart from "@/components/ai/charts/GeometryChart.vue";

const CONCEPT: ConceptMapSpec = {
  title: "导数从哪里来",
  summary: "从平均变化率到瞬时变化率",
  nodes: [
    { id: "n1", label: "函数", detail: "描述输入与输出" },
    { id: "n2", label: "平均变化率", detail: "区间上的差商" },
    { id: "n3", label: "导数", detail: "一点的瞬时变化率" },
  ],
  edges: [
    { from: "n1", to: "n2", label: "取区间" },
    { from: "n2", to: "n3", label: "取极限" },
    { from: "n3", to: "n1", label: "刻画" },
  ],
};

const FLOW: FlowchartSpec = {
  title: "求导数",
  summary: "三步求导",
  steps: [
    { title: "写差商", detail: "构造平均变化率", tip: "注意增量不为零" },
    { title: "取极限", detail: "让增量趋于零", tip: "" },
    { title: "读意义", detail: "说明切线斜率", tip: "联系图像" },
  ],
};

const PLOT: FunctionPlotSpec = {
  title: "抛物线探针",
  summary: "没有参数时也能读函数值",
  expression: "x**2",
  formula: "y = x^2",
  x_label: "x",
  y_label: "y",
  x_min: -2,
  x_max: 2,
  y_min: -1,
  y_max: 5,
  parameter: null,
  frames: [
    {
      value: null,
      segments: [
        [
          [-2, 4],
          [-1, 1],
          [0, 0],
          [1, 1],
          [2, 4],
        ],
      ],
    },
  ],
  marks: [],
};

const GEOMETRY: GeometrySpec = {
  title: "三角形内角",
  summary: "点、边与角",
  elements: [
    { id: "A", type: "point", x: 10, y: 80, label: "A", detail: "顶点 A" },
    { id: "B", type: "point", x: 80, y: 80, label: "B", detail: "顶点 B" },
    { id: "C", type: "point", x: 30, y: 20, label: "C", detail: "顶点 C" },
    {
      id: "tri",
      type: "polygon",
      points: ["A", "B", "C"],
      label: "三角形",
      detail: "三条边围成三角形",
    },
    {
      id: "ang",
      type: "angle",
      vertex: "A",
      from: "B",
      to: "C",
      label: "∠A",
      detail: "顶点 A 处的角",
    },
  ],
  steps: [
    { title: "看整体", text: "先看三角形", element_ids: ["tri"] },
    { title: "看内角", text: "关注顶点 A", element_ids: ["ang"] },
  ],
};

describe("AI 图表交互（对比表除外，每类至少一个）", () => {
  it("概念关系图：点击节点显示解释与关系，可返回全部", async () => {
    const wrapper = mount(ConceptMapChart, { props: { spec: CONCEPT } });
    const nodes = wrapper.findAll('[data-test="cm-node"]');
    expect(nodes).toHaveLength(3);
    await nodes[1]!.trigger("click");
    const detail = wrapper.find('[data-test="cm-detail"]');
    expect(detail.text()).toContain("平均变化率");
    expect(detail.text()).toContain("区间上的差商");
    expect(detail.text()).toContain("取极限");
    expect(wrapper.find('[data-test="cm-clear"]').exists()).toBe(true);
    await wrapper.find('[data-test="cm-clear"]').trigger("click");
    expect(detail.text()).toContain("点一个概念");
  });

  it("分步流程图：可点任一步，也可用上一步/下一步切换详情", async () => {
    const wrapper = mount(FlowchartChart, { props: { spec: FLOW } });
    const steps = wrapper.findAll('[data-test="fc-step"]');
    expect(steps).toHaveLength(3);
    expect(wrapper.find('[data-test="fc-panel"]').text()).toContain("写差商");
    await steps[1]!.trigger("click");
    expect(wrapper.find('[data-test="fc-panel"]').text()).toContain("取极限");
    await wrapper.find('[data-test="fc-next"]').trigger("click");
    expect(wrapper.find('[data-test="fc-panel"]').text()).toContain("读意义");
    await wrapper.find('[data-test="fc-prev"]').trigger("click");
    expect(wrapper.find('[data-test="fc-panel"]').text()).toContain("取极限");
  });

  it("函数图像：没有参数滑块时仍有 x 探针，可调出对应函数值", async () => {
    const wrapper = mount(FunctionPlotChart, { props: { spec: PLOT } });
    const probe = wrapper.find('[data-test="fp-probe"]');
    expect(probe.exists()).toBe(true);
    expect(wrapper.find('[data-test="fp-probe-dot"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="fp-probe-readout"]').text()).toContain("x = 0 · y = 0");
    await probe.setValue("1000");
    expect(wrapper.find('[data-test="fp-probe-readout"]').text()).toContain("x = 2 · y = 4");
    await probe.setValue("0");
    expect(wrapper.find('[data-test="fp-probe-readout"]').text()).toContain("x = -2 · y = 4");
  });

  it("几何探索：点击图元看说明，也可切换探索步骤", async () => {
    const wrapper = mount(GeometryChart, { props: { spec: GEOMETRY } });
    const steps = wrapper.findAll('[data-test="geo-step"]');
    expect(steps).toHaveLength(2);
    expect(wrapper.find('[data-test="geo-panel"]').text()).toContain("先看三角形");
    await steps[1]!.trigger("click");
    expect(wrapper.find('[data-test="geo-panel"]').text()).toContain("关注顶点 A");
    const elements = wrapper.findAll('[data-test="geo-element"]');
    const pointA = elements.find((item) => item.attributes("aria-label")?.startsWith("点 A"));
    expect(pointA).toBeTruthy();
    await pointA!.trigger("click");
    expect(wrapper.find('[data-test="geo-panel"]').text()).toContain("顶点 A");
    expect(wrapper.find('[data-test="geo-clear"]').exists()).toBe(true);
  });
});
