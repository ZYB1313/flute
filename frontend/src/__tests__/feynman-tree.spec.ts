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
import { afterEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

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

/** v2.0.5：提示 Teleport 到 body，wrapper.find 找不到——统一查 document。 */
function tipEl(): HTMLElement | null {
  return document.body.querySelector<HTMLElement>("[data-test='tree-tip']");
}

afterEach(() => {
  // 传送内容随卸载移除；兜底清残留，避免用例间串扰。
  document.body.querySelectorAll("[data-test='tree-tip']").forEach((n) => n.remove());
});

describe("FeynmanTree：渲染与交互", () => {
  const NODES: FeynmanTreeNodeData[] = [
    node(1, { concept: "氧化数", question: "氧化数是什么？", answer: "就是化合价" }),
    node(2, { concept: "正负极", verdict: "wrong" }),
    node(3, { concept: "电子流向", is_followup: true, parent_index: 2 }),
  ];

  it("v2.0.1：节点标签只显示「第x题」（1-based），不再显示概念长文本", () => {
    const wrapper = mount(FeynmanTree, { props: { nodes: NODES, chapter: "原电池" } });
    const labels = wrapper.findAll(".feynman-tree__label").map((n) => n.text());
    // node2 判定 wrong → 分叉节点，标签可加 ★。
    expect(labels).toEqual(["第1题", "第2题 ★", "第3题"]);
    // 概念长文本不再上屏（悬停提示未开时全组件无概念名）。
    expect(wrapper.text()).not.toContain("氧化数");
    expect(wrapper.text()).not.toContain("正负极");
    expect(wrapper.text()).toContain("点 ★ 分叉继续追问");
    wrapper.unmount();
  });

  it("v2.0.1：默认缩放 0.75，滚轮范围 0.5–2.5 保留", () => {
    const wrapper = mount(FeynmanTree, { props: { nodes: NODES, chapter: "原电池" } });
    const g = wrapper.find("svg > g");
    expect(g.attributes("transform")).toContain("scale(0.75)");
    const source = src("../components/ai/FeynmanTree.vue");
    expect(source).toContain("Math.min(2.5, Math.max(0.5");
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

  it("悬停节点显示完整问答，且走 markdown/KaTeX 渲染（不是裸文本）", async () => {
    const nodes = [
      node(1, {
        concept: "氧化数",
        question: "**氧化数**是什么？$x^2$ 怎么算？",
        answer: "就是化合价，例如 $H_2O$ 中氧为 -2",
      }),
      ...NODES.slice(1),
    ];
    const wrapper = mount(FeynmanTree, {
      props: { nodes, chapter: "原电池" },
      attachTo: document.body,
    });
    await wrapper.find("[data-test='tree-node-1']").trigger("mouseenter");
    await nextTick();
    const tip = tipEl();
    expect(tip).not.toBeNull();
    // v2.0.5：提示必须挂在 body（脱离 backdrop-filter containing block 与
    // stage overflow:hidden），不得留在浮窗/裁剪容器内。
    expect(tip!.parentElement).toBe(document.body);
    expect(tip!.closest(".feynman-tree__stage")).toBeNull();
    // v-html 内容不在 wrapper.text()，断言 element.textContent。
    const text = tip!.textContent ?? "";
    expect(text).toContain("氧化数");
    expect(text).toContain("就是化合价");
    // markdown 加粗真的渲染成 <strong>，公式真的渲染成 katex。
    expect(tip!.querySelector(".feynman-tree__tip-q strong")).not.toBeNull();
    expect(tip!.querySelector(".feynman-tree__tip-q .katex")).not.toBeNull();
    expect(tip!.querySelector(".feynman-tree__tip-a .katex")).not.toBeNull();
    // 裸 markdown 源码不得原样上屏。
    expect(text).not.toContain("**");
    expect(text).not.toContain("$x^2$");
    wrapper.unmount();
  });

  it("触屏点按节点切换提示：点开出问答，再点收起", async () => {
    const wrapper = mount(FeynmanTree, {
      props: { nodes: NODES, chapter: "原电池" },
      attachTo: document.body,
    });
    expect(tipEl()).toBeNull();
    await wrapper.find("[data-test='tree-node-1']").trigger("click");
    await nextTick();
    const tip = tipEl();
    expect(tip).not.toBeNull();
    expect(tip!.textContent).toContain("氧化数是什么");
    // 再点同一节点收起。
    await wrapper.find("[data-test='tree-node-1']").trigger("click");
    await nextTick();
    expect(tipEl()).toBeNull();
    wrapper.unmount();
  });

  it("提示限宽+限高滚动（样式源契约），触屏可滚动看全", () => {
    const css = src("../components/ai/FeynmanTree.vue");
    expect(css).toContain("max-width: min(340px");
    expect(css).toContain("max-height:");
    expect(css).toContain("overflow-y: auto");
  });

  it("一键收起 emit toggle(false)；收起态由父层控制", async () => {
    const wrapper = mount(FeynmanTree, { props: { nodes: NODES, chapter: "原电池" } });
    await wrapper.find("[data-test='tree-collapse']").trigger("click");
    expect(wrapper.emitted("toggle")![0]).toEqual([false]);
    wrapper.unmount();
  });
});

describe("FeynmanTree：浮窗标题栏拖动（v2.0.1 需求3）", () => {
  const NODES: FeynmanTreeNodeData[] = [node(1), node(2)];

  /** 造带 clientX/clientY 的 pointer 事件（happy-dom 不布局，只验状态/样式）。
      显式 pointerType:"mouse"——合成 PointerEvent 缺省可能落 "touch"。 */
  function pointerInit(x: number, y: number): Record<string, unknown> {
    return { clientX: x, clientY: y, pointerId: 1, pointerType: "mouse" };
  }

  /** v2.0.5：给浮窗 stub 一个真实矩形（happy-dom 不布局，默认全 0）。 */
  function stubRootRect(wrapper: ReturnType<typeof mount>): void {
    const el = wrapper.find(".feynman-tree").element as HTMLElement;
    el.getBoundingClientRect = () =>
      ({ left: 100, top: 100, right: 500, bottom: 400, width: 400, height: 300, x: 100, y: 100 }) as DOMRect;
  }

  it("标题栏 pointerdown→move 拖动整个浮窗：left/top 随位移更新", async () => {
    const wrapper = mount(FeynmanTree, {
      props: { nodes: NODES, chapter: "原电池" },
      attachTo: document.body,
    });
    const root = wrapper.find(".feynman-tree");
    // 未拖动时不写行内定位（保持 CSS 默认锚点）。
    expect(root.attributes("style") ?? "").not.toContain("left:");

    const head = wrapper.find("[data-test='tree-head']");
    await head.trigger("pointerdown", pointerInit(500, 100));
    expect(root.classes()).toContain("feynman-tree--dragging");
    await head.trigger("pointermove", pointerInit(420, 160));
    const style = root.attributes("style") ?? "";
    // 位移 (-80, +60)：从 rect(0,0) 起算 → left=-80 被 clamp 到 8；top=60。
    expect(style).toContain("left: 8px");
    expect(style).toContain("top: 60px");
    expect(style).toContain("right: auto");

    await head.trigger("pointerup", pointerInit(420, 160));
    expect(root.classes()).not.toContain("feynman-tree--dragging");
    // 松手后再 move 不再移动。
    await head.trigger("pointermove", pointerInit(100, 100));
    expect(root.attributes("style")).toContain("top: 60px");
    wrapper.unmount();
  });

  it("拖动位置 clamp 在视口内（≥8px 边距）", async () => {
    const wrapper = mount(FeynmanTree, {
      props: { nodes: NODES, chapter: "原电池" },
      attachTo: document.body,
    });
    const head = wrapper.find("[data-test='tree-head']");
    // 往左上拖出视口 → 夹到 8px。
    await head.trigger("pointerdown", pointerInit(500, 300));
    await head.trigger("pointermove", pointerInit(-3000, -3000));
    let style = wrapper.find(".feynman-tree").attributes("style") ?? "";
    expect(style).toContain("left: 8px");
    expect(style).toContain("top: 8px");
    await head.trigger("pointerup", pointerInit(-3000, -3000));
    // 往右下拖出视口 → 夹到视口内（happy-dom 元素宽高为 0，右/下界=视口-8）。
    await head.trigger("pointerdown", pointerInit(0, 0));
    await head.trigger("pointermove", pointerInit(99999, 99999));
    style = wrapper.find(".feynman-tree").attributes("style") ?? "";
    expect(style).toContain(`left: ${Math.max(8, window.innerWidth - 8)}px`);
    expect(style).toContain(`top: ${Math.max(8, window.innerHeight - 8)}px`);
    wrapper.unmount();
  });

  it("收起按钮不触发拖窗；画布内拖动只平移不动浮窗", async () => {
    const wrapper = mount(FeynmanTree, {
      props: { nodes: NODES, chapter: "原电池" },
      attachTo: document.body,
    });
    const root = wrapper.find(".feynman-tree");
    // 从收起按钮上按下：不进入拖动态。
    await wrapper.find("[data-test='tree-collapse']").trigger("pointerdown", pointerInit(500, 100));
    expect(root.classes()).not.toContain("feynman-tree--dragging");

    // 画布内 pointerdown/move：SVG 平移变换更新，浮窗行内定位不出现。
    const svg = wrapper.find(".feynman-tree__svg");
    await svg.trigger("pointerdown", pointerInit(200, 200));
    await svg.trigger("pointermove", pointerInit(240, 230));
    const g = wrapper.find("svg > g");
    expect(g.attributes("transform")).not.toBe("translate(0 0) scale(0.75)");
    expect(root.attributes("style") ?? "").not.toContain("left:");
    await svg.trigger("pointerup", pointerInit(240, 230));
    wrapper.unmount();
  });

  it("v2.0.5：边缘带（≤16px）按下即拖窗，画布中心仍归平移", async () => {
    const wrapper = mount(FeynmanTree, {
      props: { nodes: NODES, chapter: "原电池" },
      attachTo: document.body,
    });
    const root = wrapper.find(".feynman-tree");
    stubRootRect(wrapper);
    // 左边缘带内按下（距左边 6px）→ 进入拖窗，位移生效。
    await root.trigger("pointerdown", pointerInit(106, 250));
    expect(root.classes()).toContain("feynman-tree--dragging");
    await root.trigger("pointermove", pointerInit(166, 310));
    const style = root.attributes("style") ?? "";
    expect(style).toContain("left: 160px");
    expect(style).toContain("top: 160px");
    await root.trigger("pointerup", pointerInit(166, 310));
    expect(root.classes()).not.toContain("feynman-tree--dragging");
    // 画布中心（距四边 >16px）按下：不进入拖窗，仍归平移/点选。
    await root.trigger("pointerdown", pointerInit(300, 250));
    expect(root.classes()).not.toContain("feynman-tree--dragging");
    await root.trigger("pointerup", pointerInit(300, 250));
    wrapper.unmount();
  });

  it("v2.0.5：触屏长按标题栏 400ms 启动拖窗；快速抬手/大位移取消", async () => {
    vi.useFakeTimers();
    try {
      const wrapper = mount(FeynmanTree, {
        props: { nodes: NODES, chapter: "原电池" },
        attachTo: document.body,
      });
      const root = wrapper.find(".feynman-tree");
      stubRootRect(wrapper);
      const head = wrapper.find("[data-test='tree-head']");
      const touch = (x: number, y: number) => ({ clientX: x, clientY: y, pointerId: 1, pointerType: "touch" });
      await head.trigger("pointerdown", touch(500, 100));
      // 未满 400ms：不进入长按拖窗（鼠标式即时拖动已由 pointerType 区分）。
      vi.advanceTimersByTime(300);
      await nextTick();
      expect(root.classes()).not.toContain("feynman-tree--dragging");
      vi.advanceTimersByTime(150);
      await nextTick();
      expect(root.classes()).toContain("feynman-tree--dragging");
      await head.trigger("pointermove", touch(450, 160));
      // 起点为 stub 矩形 (100,100)，位移 (-50,+60) → (50,160)。
      const style = root.attributes("style") ?? "";
      expect(style).toContain("left: 50px");
      expect(style).toContain("top: 160px");
      await head.trigger("pointerup", touch(450, 160));
      expect(root.classes()).not.toContain("feynman-tree--dragging");

      // 快速抬手：计时器取消，不进入拖窗。
      await head.trigger("pointerdown", touch(500, 100));
      await head.trigger("pointerup", touch(500, 100));
      vi.advanceTimersByTime(600);
      await nextTick();
      expect(root.classes()).not.toContain("feynman-tree--dragging");

      // 按住即大幅移动（>10px）：视为滑动，取消长按。
      await head.trigger("pointerdown", touch(500, 100));
      await head.trigger("pointermove", touch(540, 100));
      vi.advanceTimersByTime(600);
      await nextTick();
      expect(root.classes()).not.toContain("feynman-tree--dragging");
      await head.trigger("pointerup", touch(540, 100));
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("全屏覆盖态（expanded/≤900）不拖窗", async () => {
    const wrapper = mount(FeynmanTree, {
      props: { nodes: NODES, chapter: "原电池", expanded: true },
      attachTo: document.body,
    });
    const head = wrapper.find("[data-test='tree-head']");
    await head.trigger("pointerdown", pointerInit(500, 100));
    await head.trigger("pointermove", pointerInit(400, 200));
    expect(wrapper.find(".feynman-tree").classes()).not.toContain("feynman-tree--dragging");
    expect(wrapper.find(".feynman-tree").attributes("style") ?? "").not.toContain("left:");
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

  it("v2.0.5：收起角标默认浅色（站点默认态），深色值走 data-theme 覆盖块", () => {
    const dock = src("../components/ai/AiDock.vue");
    // 默认块：浅底深字（此前硬编码深底导致浅色模式角标异常深）。
    expect(dock).toContain("background: rgb(255 255 255 / 78%)");
    expect(dock).toContain("color: var(--c-text, #1f2328)");
    // 深色覆盖块保留原深底观感。
    expect(dock).toContain('html[data-theme="dark"] .ai-dock__tree-launch');
    expect(dock).toContain("background: rgb(15 19 33 / 55%)");
    // 徽标浅色深金、深色亮金。
    expect(dock).toContain("color: #b8860b");
    expect(dock).toContain('html[data-theme="dark"] .ai-dock__tree-badge');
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