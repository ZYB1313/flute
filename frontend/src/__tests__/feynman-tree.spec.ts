/**
 * 费曼霓虹对话树（components/ai/FeynmanTree.vue + utils/feynmanTree.ts）：
 * 确定性树形布局、霓虹连线三态、active/dim 高亮、★分叉可点击、断点适配。
 *
 * happy-dom 不做布局，纯几何由 layoutTree 纯函数钉住；组件测「接线」：
 * 数据→SVG 节点/边→交互 emit。视觉细节（发光、脉冲）用样式源字符串断言
 * （与 ai-rail-layout.spec 同款），真机效果由站主验收。
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import type { TreeNodeData } from "@/api/feynman";
import FeynmanTree, { type FeynmanTreeNodeData } from "@/components/ai/FeynmanTree.vue";
import { layoutTree } from "@/utils/feynmanTree";

function src(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf-8");
}

/** 造一个节点（默认主干、判定正确）。 */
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

describe("layoutTree：确定性树形布局（不用力导）", () => {
  it("空树返回空布局", () => {
    const layout = layoutTree([]);
    expect(layout.nodes).toHaveLength(0);
    expect(layout.edges).toHaveLength(0);
  });

  it("主干节点纵排：x 相同、y 严格递增", () => {
    const layout = layoutTree([node(1), node(2), node(3)]);
    expect(layout.nodes).toHaveLength(3);
    const xs = layout.nodes.map((n) => n.x);
    expect(new Set(xs).size).toBe(1);
    for (let i = 1; i < layout.nodes.length; i += 1) {
      expect(layout.nodes[i].y).toBeGreaterThan(layout.nodes[i - 1].y);
    }
  });

  it("追问枝按 parent_index 缩进横出，位置稳定可复算", () => {
    const nodes = [node(1), node(2, { verdict: "wrong" }), node(3, { is_followup: true, parent_index: 2 })];
    const layout = layoutTree(nodes);
    const trunk = layout.nodes.find((n) => n.data.index === 2)!;
    const fork = layout.nodes.find((n) => n.data.index === 3)!;
    expect(fork.x).toBeGreaterThan(trunk.x);
    expect(fork.y).toBeGreaterThan(trunk.y);
    // 确定性：同输入两次布局完全一致。
    expect(layoutTree(nodes)).toEqual(layout);
  });

  it("边三态：主干实线 main、追问 followup、偏航追问 drift", () => {
    const layout = layoutTree([
      node(1),
      node(2, { verdict: "wrong" }),
      node(3, { is_followup: true, parent_index: 2 }),
      node(4, { is_followup: true, parent_index: 2, drift: true }),
    ]);
    const kinds = new Map(layout.edges.map((e) => [`${e.from}-${e.to}`, e.kind]));
    expect(kinds.get("1-2")).toBe("main");
    expect(kinds.get("2-3")).toBe("followup");
    expect(kinds.get("2-4")).toBe("drift");
  });

  it("related 序号命中已有节点时画虚线关联边，未命中不画", () => {
    const layout = layoutTree([
      node(1, { concept: "氧化数" }),
      node(2, { concept: "化合价", related: [1, 99] }),
    ]);
    const related = layout.edges.filter((e) => e.kind === "related");
    expect(related).toHaveLength(1);
    expect([related[0].from, related[0].to].sort()).toEqual([1, 2]);
  });
});

describe("FeynmanTree：渲染与交互", () => {
  const NODES: FeynmanTreeNodeData[] = [
    node(1, { concept: "氧化数", question: "氧化数是什么？", answer: "就是化合价" }),
    node(2, { concept: "正负极", verdict: "wrong" }),
    node(3, { concept: "电子流向", is_followup: true, parent_index: 2 }),
  ];

  it("每个节点渲染概念名，顶部操作提示行就位", () => {
    const wrapper = mount(FeynmanTree, { props: { nodes: NODES, chapter: "原电池" } });
    const text = wrapper.text();
    expect(text).toContain("氧化数");
    expect(text).toContain("正负极");
    expect(text).toContain("点 ★ 分叉继续追问");
    wrapper.unmount();
  });

  it("非正确判定的主干节点带 ★ 分叉标记与金色脉冲类，点击 emit fork", async () => {
    const wrapper = mount(FeynmanTree, { props: { nodes: NODES, chapter: "原电池" } });
    const forks = wrapper.findAll(".feynman-tree__fork");
    expect(forks.length).toBeGreaterThan(0);
    const wrongFork = wrapper.find("[data-test='tree-node-2']");
    expect(wrongFork.classes()).toContain("feynman-tree__node--fork");
    await wrongFork.trigger("click");
    const emitted = wrapper.emitted("fork");
    expect(emitted).toBeTruthy();
    expect((emitted![0][0] as FeynmanTreeNodeData).index).toBe(2);
    wrapper.unmount();
  });

  it("正确判定的主干节点不是分叉，点击只高亮不 emit fork", async () => {
    const wrapper = mount(FeynmanTree, { props: { nodes: NODES, chapter: "原电池" } });
    const good = wrapper.find("[data-test='tree-node-1']");
    expect(good.classes()).not.toContain("feynman-tree__node--fork");
    await good.trigger("click");
    expect(wrapper.emitted("fork")).toBeFalsy();
    // 选中后其余节点变暗（active/dim 图谱同款机制）。
    expect(wrapper.find("[data-test='tree-node-2']").classes()).toContain("feynman-tree__node--dim");
    wrapper.unmount();
  });

  it("偏航节点带橙色警示类；追问枝与关联边有对应类", () => {
    const nodes = [
      ...NODES,
      node(4, { concept: "跑题概念", is_followup: true, parent_index: 2, drift: true, related: [1] }),
    ];
    const wrapper = mount(FeynmanTree, { props: { nodes, chapter: "原电池" } });
    expect(wrapper.find("[data-test='tree-node-4']").classes()).toContain("feynman-tree__node--drift");
    expect(wrapper.find(".feynman-tree__edge--drift").exists()).toBe(true);
    expect(wrapper.find(".feynman-tree__edge--related").exists()).toBe(true);
    expect(wrapper.find(".feynman-tree__edge--main").exists()).toBe(true);
    wrapper.unmount();
  });

  it("悬停节点显示当时问答摘要", async () => {
    const wrapper = mount(FeynmanTree, { props: { nodes: NODES, chapter: "原电池" } });
    await wrapper.find("[data-test='tree-node-1']").trigger("mouseenter");
    const tip = wrapper.find(".feynman-tree__tip");
    expect(tip.exists()).toBe(true);
    expect(tip.text()).toContain("氧化数是什么");
    expect(tip.text()).toContain("就是化合价");
    wrapper.unmount();
  });

  it("一键收起 emit toggle(false)；收起态由父层控制", async () => {
    const wrapper = mount(FeynmanTree, { props: { nodes: NODES, chapter: "原电池" } });
    await wrapper.find("[data-test='tree-collapse']").trigger("click");
    expect(wrapper.emitted("toggle")![0]).toEqual([false]);
    wrapper.unmount();
  });
});

describe("FeynmanTree：霓虹视觉与断点（样式源契约）", () => {
  it("液态玻璃底 + 圆角矩形浮窗 + 悬浮不挤压布局", () => {
    const css = src("../components/ai/FeynmanTree.vue");
    expect(css).toContain("backdrop-filter");
    expect(css).toContain("saturate");
    expect(css).toContain("border-radius");
    expect(css).toContain("position: fixed");
  });

  it("双层描边霓虹：站内冷色先例蓝/紫，偏航橙", () => {
    const css = src("../components/ai/FeynmanTree.vue");
    expect(css).toContain("91, 140, 255");
    expect(css).toContain("155, 107, 255");
    expect(css).toContain("feynman-tree__edge-halo");
  });

  it("金色脉冲尊重 prefers-reduced-motion 降级", () => {
    const css = src("../components/ai/FeynmanTree.vue");
    expect(css).toContain("@keyframes");
    expect(css).toContain("prefers-reduced-motion");
  });

  it("≤900 抽屉内全屏树、≤640 角标+44px 命中区（接统一断点）", () => {
    const css = src("../components/ai/FeynmanTree.vue");
    expect(css).toContain("useViewport");
    expect(css).toContain("isCompact");
    expect(css).toContain("isNarrow");
    expect(css).toContain("44px");
  });

  it("AiDock 挂载树面板：宽屏悬浮右栏左侧、收起留明显入口带分叉数徽标", () => {
    const dock = src("../components/ai/AiDock.vue");
    expect(dock).toContain("FeynmanTree");
    expect(dock).toContain("tree-launch");
  });
});

describe("TreeNodeData 类型契约", () => {
  it("node 帧字段齐备（编译期契约，运行期冒烟）", () => {
    const data: TreeNodeData = {
      index: 1,
      concept: "氧化数",
      verdict: null,
      is_followup: false,
      parent_index: null,
      related: [],
      drift: false,
    };
    expect(data.index).toBe(1);
  });
});