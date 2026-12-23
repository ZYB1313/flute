/** 对话树的排布、状态文案与渲染（v3.3.0）。 */
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import FeynmanTree from "@/components/ai/FeynmanTree.vue";
import { legacyNodes, nodeState, pathTo, treeRows } from "@/utils/feynmanTree";

import { forked, node } from "./_feynman";

describe("treeRows", () => {
  it("分叉紧跟它来自的那道题，可以一层层往下长", () => {
    const nodes = [
      ...forked().nodes,
      node("b2", { kind: "branch", parent_id: "b1", ordinal: 5 }),
      node("b3", { kind: "branch", parent_id: "m1", ordinal: 6 }),
    ];
    expect(treeRows(nodes).map((r) => [r.node.id, r.depth])).toEqual([
      ["m1", 0],
      ["b1", 1],
      ["b2", 2],
      ["b3", 1],
      ["m2", 0],
      ["m3", 0],
    ]);
    expect(pathTo(nodes, "b2").map((n) => n.id)).toEqual(["m1", "b1", "b2"]);
  });

  it("父节点缺失或成环也不丢节点、不死循环", () => {
    const nodes = [
      node("a", { parent_id: "ghost" }),
      node("x", { parent_id: "y" }),
      node("y", { parent_id: "x" }),
    ];
    expect(treeRows(nodes).map((r) => r.node.id).sort()).toEqual(["a", "x", "y"]);
    expect(pathTo(nodes, "x").length).toBe(2);
  });
});

describe("nodeState", () => {
  it("每种状态都有文字，不只靠颜色", () => {
    expect(nodeState(node("a")).label).toBe("还没问到");
    expect(nodeState(node("a", { status: "asked" })).label).toBe("等你回答");
    expect(nodeState(node("a", { status: "judged" })).label).toBe("未判定");
    expect(nodeState(node("a", { status: "judged", verdict: "vague" }))).toEqual({
      label: "含糊",
      tone: "half",
    });
    const branch = { kind: "branch" as const };
    expect(nodeState(node("b", { ...branch, status: "open" })).label).toBe("待弄懂");
    // 分叉没弄懂之前，中途讲对一句不算掌握。
    expect(nodeState(node("b", { ...branch, status: "learning", verdict: "correct" })).label).toBe(
      "学习中",
    );
    expect(nodeState(node("b", { ...branch, status: "resolved" })).label).toBe("已弄懂");
  });
});

describe("FeynmanTree", () => {
  it("节点直接写知识点与状态；没问到的题不可点", async () => {
    const wrapper = mount(FeynmanTree, { props: { nodes: forked().nodes, activeId: "m2" } });
    expect(wrapper.text()).toContain("夹逼准则");
    expect(wrapper.text()).toContain("部分正确");
    expect(wrapper.find("[data-test='tree-node-m2']").attributes("aria-current")).toBe("true");
    await wrapper.find("[data-test='tree-node-b1']").trigger("click");
    await wrapper.find("[data-test='tree-node-m3']").trigger("click");
    expect(wrapper.emitted("select")).toEqual([["b1"]]);
  });

  it("改版前的记录只读展示，脏判定不报错", () => {
    const nodes = legacyNodes({
      round_id: "r",
      chapter: "旧章",
      created_at: null,
      has_trace: true,
      tree: [
        { index: 1, concept: "极限", verdict: "wrong", is_followup: false, parent_index: null, related: [], drift: false },
        { index: 2, concept: "左右极限", verdict: "怪值", is_followup: true, parent_index: 1, related: [], drift: false },
      ],
    });
    expect(treeRows(nodes).map((r) => r.depth)).toEqual([0, 1]);
    const wrapper = mount(FeynmanTree, { props: { nodes, readonly: true } });
    expect(wrapper.findAll("button")).toHaveLength(0);
    expect(wrapper.text()).toContain("理解有误");
  });
});
