<script setup lang="ts">
/**
 * 费曼霓虹对话树（v1.8）。
 *
 * 形态（站主批复）：电脑/平板常驻可折叠、一键收起（收起入口在 AiDock 的
 * tree-launch 角标）、悬浮笔记区上方不挤压布局、液态玻璃底圆角矩形浮窗。
 * ≤900 抽屉内全屏覆盖（expanded）；≤640 角标 + 44px 命中区。
 *
 * 视觉：确定性树形布局（utils/feynmanTree），双层描边霓虹——主线实线蓝、
 * 追问枝紫、偏航橙、跨概念关联虚线；悬停/点选 active、其余 dim（图谱同款）；
 * ★ 分叉金色脉冲，prefers-reduced-motion 降级为静态。
 *
 * 本组件是纯展示 + 交互 emit：不接 store，数据由父层（AiDock/FeynmanPanel）注入，
 * 点 ★ emit fork(node) 由父层驱动分叉快照回溯（步4）。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import { useViewport } from "@/composables/useViewport";
import {
  isForkNode,
  layoutTree,
  verdictLabel,
  type FeynmanTreeNodeData,
  type LaidOutEdge,
  type LaidOutNode,
} from "@/utils/feynmanTree";

export type { FeynmanTreeNodeData };

const props = withDefaults(
  defineProps<{
    nodes: FeynmanTreeNodeData[];
    chapter: string;
    /** ≤900 抽屉内全屏覆盖态。 */
    expanded?: boolean;
  }>(),
  { expanded: false },
);

const emit = defineEmits<{
  (e: "fork", node: FeynmanTreeNodeData): void;
  (e: "toggle", next: boolean): void;
}>();

const { isCompact, isNarrow } = useViewport();

const layout = computed(() => layoutTree(props.nodes));

const hovered = ref<number | null>(null);
const selected = ref<number | null>(null);

/** 高亮焦点：悬停优先于点选。 */
const focusIndex = computed(() => hovered.value ?? selected.value);

const tipNode = computed<FeynmanTreeNodeData | null>(() => {
  // v2.0.1 需求3：悬停优先；触屏点按（selected）也能看提示。
  const idx = focusIndex.value;
  if (idx === null) {
    return null;
  }
  return props.nodes.find((n) => n.index === idx) ?? null;
});

function nodeClass(p: LaidOutNode): Record<string, boolean> {
  const fork = isForkNode(p.data);
  const focus = focusIndex.value;
  return {
    "feynman-tree__node--fork": fork,
    "feynman-tree__node--drift": p.data.drift,
    "feynman-tree__node--active": focus !== null && p.data.index === focus,
    "feynman-tree__node--dim": focus !== null && p.data.index !== focus,
  };
}

function edgeClass(edge: LaidOutEdge): Record<string, boolean> {
  const focus = focusIndex.value;
  const connected = focus !== null && (edge.from === focus || edge.to === focus);
  return {
    [`feynman-tree__edge--${edge.kind}`]: true,
    "feynman-tree__edge--active": connected,
    "feynman-tree__edge--dim": focus !== null && !connected,
  };
}

const VERDICT_GLYPHS: Record<string, string> = {
  correct: "✔",
  partial: "◐",
  wrong: "✘",
  vague: "…",
  unanswered: "—",
};

function verdictGlyph(verdict: string | null): string {
  if (verdict === null) {
    return "·";
  }
  return VERDICT_GLYPHS[verdict] ?? "·";
}

/** 边路径：结构边走缓弯，关联边走上拱弧避免与主干重叠。 */
function edgePath(edge: LaidOutEdge): string {
  const from = layout.value.nodes.find((p) => p.data.index === edge.from);
  const to = layout.value.nodes.find((p) => p.data.index === edge.to);
  if (from === undefined || to === undefined) {
    return "";
  }
  if (edge.kind === "related") {
    const midX = (from.x + to.x) / 2;
    const midY = Math.min(from.y, to.y) - 40;
    return `M ${from.x} ${from.y} Q ${midX} ${midY} ${to.x} ${to.y}`;
  }
  const midY = (from.y + to.y) / 2;
  return `M ${from.x} ${from.y} C ${from.x} ${midY} ${to.x} ${midY} ${to.x} ${to.y}`;
}

function onNodeClick(node: FeynmanTreeNodeData): void {
  // v2.0.1 需求3：点按切换提示（触屏没有悬停）；再点同一节点收起。
  selected.value = selected.value === node.index ? null : node.index;
  if (isForkNode(node)) {
    emit("fork", node);
  }
}

/** 节点下方短标签：只显示「第x题」（1-based，与面板题号一致），分叉加 ★。 */
function nodeLabel(node: FeynmanTreeNodeData): string {
  return `第${node.index}题${isForkNode(node) ? " ★" : ""}`;
}

// ---- 缩放/平移（GraphView 同款交互，确定性布局下仅作视图变换） ----
const svgRef = ref<SVGSVGElement | null>(null);
// v2.0.1 需求3：默认倍率 0.75（原 1 太大）；滚轮范围 0.5–2.5 保留。
const zoom = ref(0.75);
const pan = ref({ x: 0, y: 0 });
let dragging = false;
let dragStart = { x: 0, y: 0, panX: 0, panY: 0 };

// ---- v2.0.1 需求3：浮窗标题栏拖动（整个浮窗随标题栏移动） ----
// 位置只记在本次会话（组件实例 ref，不持久化）。拖动只发生在标题栏；
// 画布内 pointerdown 仍走 onPanStart 平移，两者互不冲突。
const rootRef = ref<HTMLElement | null>(null);
const winPos = ref<{ x: number; y: number } | null>(null);
const winDragging = ref(false);
let winDragStart = { x: 0, y: 0, winX: 0, winY: 0 };

/** 视口边距：浮窗任何时刻至少留 8px。 */
const WIN_MARGIN = 8;

/** 把浮窗位置夹在视口内（宽高未知时按 0 处理，happy-dom 不布局）。 */
function clampWinPos(x: number, y: number): { x: number; y: number } {
  const el = rootRef.value;
  const w = el?.offsetWidth ?? 0;
  const h = el?.offsetHeight ?? 0;
  const maxX = Math.max(WIN_MARGIN, window.innerWidth - w - WIN_MARGIN);
  const maxY = Math.max(WIN_MARGIN, window.innerHeight - h - WIN_MARGIN);
  return {
    x: Math.min(Math.max(x, WIN_MARGIN), maxX),
    y: Math.min(Math.max(y, WIN_MARGIN), maxY),
  };
}

/** 全屏覆盖态（≤900 抽屉）不拖窗：inset:0 铺满，没有可移动语义。 */
const isFullCover = computed(() => props.expanded || isCompact.value);

const winStyle = computed((): Record<string, string> => {
  if (winPos.value === null || isFullCover.value) {
    return {};
  }
  return {
    left: `${winPos.value.x}px`,
    top: `${winPos.value.y}px`,
    right: "auto",
  };
});

function onWinDragStart(event: PointerEvent): void {
  if (isFullCover.value) {
    return;
  }
  // 收起按钮等控件不触发拖窗（否则点收起会先拖一下）。
  const target = event.target as HTMLElement | null;
  if (target !== null && typeof target.closest === "function" && target.closest("button") !== null) {
    return;
  }
  const el = rootRef.value;
  if (el === null) {
    return;
  }
  const rect = el.getBoundingClientRect();
  const base = winPos.value ?? { x: rect.left, y: rect.top };
  winDragging.value = true;
  winDragStart = { x: event.clientX, y: event.clientY, winX: base.x, winY: base.y };
  if (typeof el.setPointerCapture === "function") {
    el.setPointerCapture(event.pointerId);
  }
  event.preventDefault();
}

function onWinDragMove(event: PointerEvent): void {
  if (!winDragging.value) {
    return;
  }
  winPos.value = clampWinPos(
    winDragStart.winX + (event.clientX - winDragStart.x),
    winDragStart.winY + (event.clientY - winDragStart.y),
  );
}

function onWinDragEnd(): void {
  winDragging.value = false;
}

// ---- v2.0.5 需求4：浮窗可任意拖移——边缘带即拖 + 触屏长按标题栏拖 ----
/** 边缘带宽度：距浮窗四边 ≤16px 按下即拖（画布中心仍是平移/点选）。 */
const EDGE_BAND = 16;

function onRootPointerDown(event: PointerEvent): void {
  if (isFullCover.value || winDragging.value) {
    return;
  }
  const el = rootRef.value;
  if (el === null) {
    return;
  }
  const rect = el.getBoundingClientRect();
  // happy-dom / 未布局：rect 全 0，不进入边缘拖动（画布平移测试不受影响）。
  if (rect.width === 0 && rect.height === 0) {
    return;
  }
  const nearEdge =
    event.clientX - rect.left <= EDGE_BAND ||
    rect.right - event.clientX <= EDGE_BAND ||
    event.clientY - rect.top <= EDGE_BAND ||
    rect.bottom - event.clientY <= EDGE_BAND;
  if (!nearEdge) {
    return;
  }
  // 画布中心保留给平移/点选；边缘带即使落在 svg 上也拖窗。
  event.stopPropagation();
  if (event.pointerType === "touch") {
    // 触屏边缘带：长按拖（与标题栏一致），不抢点按/滚动。
    startLongPress(event);
    return;
  }
  onWinDragStart(event);
}

/** 触屏长按标题栏/提示行 400ms 启动拖窗；移动 >10px 或抬手即取消。 */
const LONG_PRESS_MS = 400;
let longPressTimer: ReturnType<typeof setTimeout> | null = null;
let longPressOrigin: { x: number; y: number } | null = null;

function cancelLongPress(): void {
  if (longPressTimer !== null) {
    clearTimeout(longPressTimer);
    longPressTimer = null;
  }
  longPressOrigin = null;
}

/** 启动长按计时（标题栏/提示行/边缘带共用；已有计时不重复启动）。 */
function startLongPress(event: PointerEvent): void {
  if (isFullCover.value || longPressTimer !== null) {
    return;
  }
  longPressOrigin = { x: event.clientX, y: event.clientY };
  longPressTimer = setTimeout(() => {
    longPressTimer = null;
    if (longPressOrigin === null || isFullCover.value) {
      return;
    }
    const el = rootRef.value;
    if (el === null) {
      return;
    }
    const rect = el.getBoundingClientRect();
    const base = winPos.value ?? { x: rect.left, y: rect.top };
    // 长按落在画布上时可能已启动平移：停掉，避免窗与画布双重移动。
    dragging = false;
    winDragging.value = true;
    winDragStart = { x: longPressOrigin.x, y: longPressOrigin.y, winX: base.x, winY: base.y };
    if (typeof el.setPointerCapture === "function") {
      el.setPointerCapture(event.pointerId);
    }
  }, LONG_PRESS_MS);
}

function onHeadPointerDown(event: PointerEvent): void {
  if (event.pointerType === "touch") {
    // 触屏：不立即拖（点按/滚动优先），长按 400ms 才启动拖窗。
    startLongPress(event);
    return;
  }
  onWinDragStart(event);
}

function onHeadPointerMove(event: PointerEvent): void {
  if (
    longPressOrigin !== null &&
    Math.hypot(event.clientX - longPressOrigin.x, event.clientY - longPressOrigin.y) > 10
  ) {
    cancelLongPress();
  }
  onWinDragMove(event);
}

function onHeadPointerEnd(): void {
  cancelLongPress();
  onWinDragEnd();
}

// ---- v2.0.1 需求3：提示跟随节点 + clamp 视口 ----
const TIP_WIDTH = 340;
const tipPos = ref<{ x: number; y: number } | null>(null);

/** 按焦点节点的屏幕位置更新提示坐标（无布局环境退回浮窗左下角兜底样式）。 */
function updateTipPos(): void {
  const idx = focusIndex.value;
  const svg = svgRef.value;
  if (idx === null || svg === null) {
    tipPos.value = null;
    return;
  }
  const p = layout.value.nodes.find((n) => n.data.index === idx);
  if (p === undefined) {
    tipPos.value = null;
    return;
  }
  const rect = svg.getBoundingClientRect();
  if (rect.width === 0 || rect.height === 0) {
    // happy-dom / 未布局：不产出坐标，CSS 兜底位置生效。
    tipPos.value = null;
    return;
  }
  const ux = pan.value.x + zoom.value * p.x;
  const uy = pan.value.y + zoom.value * p.y;
  let nodeX: number;
  let nodeY: number;
  // v2.0.5：优先走 SVG 屏幕矩阵（含 preserveAspectRatio letterbox 与 viewBox
  // 映射）；原 sx/sy 线性换算在非等比容器下把提示推偏。无 CTM 环境回退线性式。
  const ctm = typeof svg.getScreenCTM === "function" ? svg.getScreenCTM() : null;
  if (ctm !== null && typeof svg.createSVGPoint === "function") {
    const pt = svg.createSVGPoint();
    pt.x = ux;
    pt.y = uy;
    const sp = pt.matrixTransform(ctm);
    nodeX = sp.x;
    nodeY = sp.y;
  } else {
    const vb = svg.viewBox.baseVal;
    const sx = rect.width / Math.max(vb.width, 1);
    const sy = rect.height / Math.max(vb.height, 1);
    nodeX = rect.left + ux * sx;
    nodeY = rect.top + uy * sy;
  }
  const maxX = Math.max(WIN_MARGIN, window.innerWidth - TIP_WIDTH - WIN_MARGIN);
  const maxY = Math.max(WIN_MARGIN, window.innerHeight - 120 - WIN_MARGIN);
  tipPos.value = {
    x: Math.min(Math.max(nodeX + 14, WIN_MARGIN), maxX),
    y: Math.min(Math.max(nodeY + 14, WIN_MARGIN), maxY),
  };
}

const tipStyle = computed((): Record<string, string> => {
  if (tipPos.value === null) {
    return {};
  }
  return {
    position: "fixed",
    left: `${tipPos.value.x}px`,
    top: `${tipPos.value.y}px`,
    right: "auto",
    bottom: "auto",
  };
});

function onWheel(event: WheelEvent): void {
  event.preventDefault();
  const svg = svgRef.value;
  if (svg === null) {
    return;
  }
  const rect = svg.getBoundingClientRect();
  const vb = svg.viewBox.baseVal;
  const px = ((event.clientX - rect.left) / Math.max(rect.width, 1)) * vb.width;
  const py = ((event.clientY - rect.top) / Math.max(rect.height, 1)) * vb.height;
  const old = zoom.value;
  const next = Math.min(2.5, Math.max(0.5, old * (event.deltaY < 0 ? 1.12 : 0.89)));
  // 锚点公式：t' = p - (s'/s)(p - t)，鼠标下的图内容不动。
  pan.value = {
    x: px - (next / old) * (px - pan.value.x),
    y: py - (next / old) * (py - pan.value.y),
  };
  zoom.value = next;
  updateTipPos();
}

function onPanStart(event: PointerEvent): void {
  dragging = true;
  dragStart = { x: event.clientX, y: event.clientY, panX: pan.value.x, panY: pan.value.y };
  const svg = svgRef.value;
  if (svg !== null && typeof svg.setPointerCapture === "function") {
    svg.setPointerCapture(event.pointerId);
  }
}

function onPanMove(event: PointerEvent): void {
  if (!dragging) {
    return;
  }
  const svg = svgRef.value;
  if (svg === null) {
    return;
  }
  const rect = svg.getBoundingClientRect();
  const vb = svg.viewBox.baseVal;
  const sx = vb.width / Math.max(rect.width, 1);
  const sy = vb.height / Math.max(rect.height, 1);
  pan.value = {
    x: dragStart.panX + (event.clientX - dragStart.x) * sx,
    y: dragStart.panY + (event.clientY - dragStart.y) * sy,
  };
  updateTipPos();
}

function onPanEnd(): void {
  dragging = false;
}

watch([focusIndex, () => props.nodes], () => {
  updateTipPos();
});

onMounted(() => {
  svgRef.value?.addEventListener("wheel", onWheel, { passive: false });
});

onBeforeUnmount(() => {
  svgRef.value?.removeEventListener("wheel", onWheel);
  cancelLongPress();
});

const viewWidth = computed(() => Math.max(layout.value.width, 260));
const viewHeight = computed(() => Math.max(layout.value.height, 180));
</script>

<template>
  <section
    ref="rootRef"
    class="feynman-tree"
    :class="{
      'feynman-tree--expanded': expanded || isCompact,
      'feynman-tree--narrow': isNarrow,
      'feynman-tree--dragging': winDragging,
    }"
    :style="winStyle"
    role="complementary"
    aria-label="费曼对话树"
    @pointerdown="onRootPointerDown"
    @pointermove="onWinDragMove"
    @pointerup="onWinDragEnd"
    @pointercancel="onWinDragEnd"
  >
    <header
      class="feynman-tree__head"
      data-test="tree-head"
      @pointerdown="onHeadPointerDown"
      @pointermove="onHeadPointerMove"
      @pointerup="onHeadPointerEnd"
      @pointercancel="onHeadPointerEnd"
    >
      <span class="feynman-tree__title">对话树 · {{ chapter }}</span>
      <button
        type="button"
        class="feynman-tree__collapse"
        data-test="tree-collapse"
        aria-label="收起对话树"
        @click="emit('toggle', false)"
      >
        收起 ✕
      </button>
    </header>
    <p
      class="feynman-tree__hint"
      @pointerdown="onHeadPointerDown"
      @pointermove="onHeadPointerMove"
      @pointerup="onHeadPointerEnd"
      @pointercancel="onHeadPointerEnd"
    >点 ★ 分叉继续追问 · 悬停/点按看当时问答 · 滚轮缩放 · 拖标题栏/边缘移动（触屏长按标题栏）</p>
    <div class="feynman-tree__stage">
      <p v-if="layout.nodes.length === 0" class="feynman-tree__empty">
        本轮还没有轨迹，答题后这里会长出对话树。
      </p>
      <svg
        v-else
        ref="svgRef"
        class="feynman-tree__svg"
        :viewBox="`0 0 ${viewWidth} ${viewHeight}`"
        @pointerdown="onPanStart"
        @pointermove="onPanMove"
        @pointerup="onPanEnd"
        @pointercancel="onPanEnd"
      >
        <g :transform="`translate(${pan.x} ${pan.y}) scale(${zoom})`">
          <g v-for="edge in layout.edges" :key="`${edge.from}-${edge.to}-${edge.kind}`">
            <path
              class="feynman-tree__edge-halo"
              :class="edgeClass(edge)"
              :d="edgePath(edge)"
              fill="none"
            />
            <path
              class="feynman-tree__edge"
              :class="edgeClass(edge)"
              :d="edgePath(edge)"
              fill="none"
            />
          </g>
          <g
            v-for="p in layout.nodes"
            :key="p.data.index"
            class="feynman-tree__node"
            :class="nodeClass(p)"
            :data-test="`tree-node-${p.data.index}`"
            :transform="`translate(${p.x} ${p.y})`"
            tabindex="0"
            role="button"
            :aria-label="`${p.data.concept}（${verdictLabel(p.data.verdict)}）`"
            @click.stop="onNodeClick(p.data)"
            @keydown.enter.stop="onNodeClick(p.data)"
            @mouseenter="hovered = p.data.index"
            @mouseleave="hovered = null"
          >
            <circle class="feynman-tree__hit" r="13" />
            <circle class="feynman-tree__disc" r="8" />
            <text class="feynman-tree__glyph" text-anchor="middle" dy="3">
              {{ verdictGlyph(p.data.verdict) }}
            </text>
            <!-- v2.0.1 需求3：只显示「第x题」（与面板题号一致），不再显示概念长文本。 -->
            <text class="feynman-tree__label" text-anchor="middle" y="21">
              {{ nodeLabel(p.data) }}
            </text>
            <text
              v-if="isForkNode(p.data)"
              class="feynman-tree__fork feynman-tree__fork--pulse"
              x="10"
              y="-10"
            >
              ★
            </text>
            <!-- v1.8（§4.4）：停止追问后该分叉标「已探究」，仍可再点继续。 -->
            <text
              v-if="p.data.explored"
              class="feynman-tree__explored"
              text-anchor="middle"
              y="-18"
            >
              已探究
            </text>
          </g>
        </g>
      </svg>
    </div>
    <!-- v2.0.1 需求3：完整问答走 markdown/KaTeX 渲染；限宽+限高滚动；
         位置跟随节点并 clamp 视口（无布局环境退回浮窗左下角兜底）。
         v2.0.5 需求4：Teleport 到 body——根元素 backdrop-filter 会成为 fixed
         后代的 containing block，且 stage overflow:hidden 裁剪提示，导致悬停
         文字偏进右侧边栏。挂 body 后 position:fixed 真正相对视口。 -->
    <Teleport to="body">
      <div
        v-if="tipNode !== null"
        class="feynman-tree__tip"
        :style="tipStyle"
        role="tooltip"
        data-test="tree-tip"
      >
        <p class="feynman-tree__tip-concept">
          {{ tipNode.concept }} · {{ verdictLabel(tipNode.verdict) }}
        </p>
        <div v-if="tipNode.question" class="feynman-tree__tip-q">
          <span class="feynman-tree__tip-tag">问：</span>
          <AiMarkdown :text="tipNode.question" />
        </div>
        <div v-if="tipNode.answer" class="feynman-tree__tip-a">
          <span class="feynman-tree__tip-tag">答：</span>
          <AiMarkdown :text="tipNode.answer" />
        </div>
        <p v-if="tipNode.drift" class="feynman-tree__tip-drift">这一问偏出了本章范围</p>
      </div>
    </Teleport>
  </section>
</template>

<style scoped>
/* 液态玻璃底圆角矩形浮窗：悬浮笔记区上方，不挤压布局（站主批复）。
   v2.0.0：默认按浅色主题上色（浅色是站点默认态）；深色值整体挪到
   文末 html[data-theme="dark"] 覆盖块——此前硬编码深底，浅色模式下
   深底深字不可读（站主反馈的颜色异常）。 */
.feynman-tree {
  position: fixed;
  top: 84px;
  right: calc(var(--w-ai-rail, 480px) + 12px);
  z-index: var(--z-drawer, 40);
  width: min(560px, 46vw);
  max-height: 72vh;
  display: flex;
  flex-direction: column;
  padding: 12px 14px;
  border-radius: 18px;
  border: 1px solid rgba(15, 19, 33, 0.12);
  background: rgba(255, 255, 255, 0.78);
  backdrop-filter: blur(28px) saturate(1.6);
  -webkit-backdrop-filter: blur(28px) saturate(1.6);
  box-shadow: 0 12px 40px rgba(16, 22, 26, 0.14);
  color: var(--c-text, #1f2328);
}

/* ≤900：抽屉内全屏覆盖层（父层 AiDock 传入 expanded）。 */
.feynman-tree--expanded {
  position: absolute;
  inset: 0;
  width: auto;
  max-height: none;
  border-radius: 0;
  z-index: calc(var(--z-drawer, 40) + 1);
}

.feynman-tree__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  /* v2.0.1 需求3：标题栏是拖窗把手（touch-action:none 让平板 pointer 事件不被滚动吃掉）。 */
  cursor: grab;
  touch-action: none;
  user-select: none;
}

.feynman-tree--dragging .feynman-tree__head {
  cursor: grabbing;
}

.feynman-tree__title {
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.feynman-tree__collapse {
  border: 1px solid rgba(15, 19, 33, 0.16);
  background: rgba(15, 19, 33, 0.05);
  color: inherit;
  border-radius: 10px;
  padding: 4px 10px;
  font-size: 12px;
  cursor: pointer;
}

.feynman-tree__hint {
  margin: 6px 0 4px;
  font-size: 11px;
  opacity: 0.65;
  /* v2.0.5：提示行也是拖窗把手（触屏长按）。 */
  cursor: grab;
  touch-action: none;
  user-select: none;
}

.feynman-tree__stage {
  position: relative;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

.feynman-tree__empty {
  font-size: 12px;
  opacity: 0.6;
  padding: 16px 4px;
}

.feynman-tree__svg {
  width: 100%;
  height: 100%;
  min-height: 220px;
  touch-action: none;
  cursor: grab;
}

/* ---- 霓虹连线：双层描边（halo 宽晕 + 细亮线），站内冷色先例 ---- */
.feynman-tree__edge-halo {
  stroke-width: 5;
  opacity: 0.28;
  filter: blur(3px);
}

.feynman-tree__edge {
  stroke-width: 1.4;
  opacity: 0.9;
}

.feynman-tree__edge--main {
  stroke: rgba(91, 140, 255, 0.9);
}

.feynman-tree__edge--followup {
  stroke: rgba(155, 107, 255, 0.9);
}

.feynman-tree__edge--drift {
  stroke: rgba(255, 159, 67, 0.95);
}

.feynman-tree__edge--related {
  stroke: rgba(155, 107, 255, 0.6);
  stroke-dasharray: 5 5;
}

.feynman-tree__edge--active {
  opacity: 1;
  stroke-width: 2;
}

.feynman-tree__edge-halo.feynman-tree__edge--active {
  stroke-width: 7;
}

.feynman-tree__edge--dim {
  opacity: 0.15;
}

/* ---- 节点 ---- */
.feynman-tree__node {
  cursor: pointer;
  transition: opacity 0.18s ease;
}

.feynman-tree__hit {
  fill: transparent;
}

.feynman-tree__disc {
  fill: rgba(255, 255, 255, 0.95);
  stroke: rgba(91, 140, 255, 0.85);
  stroke-width: 1.6;
}

.feynman-tree__node--fork .feynman-tree__disc {
  stroke: rgba(155, 107, 255, 0.95);
}

.feynman-tree__node--drift .feynman-tree__disc {
  stroke: rgba(255, 159, 67, 0.95);
}

.feynman-tree__node--active .feynman-tree__disc {
  stroke-width: 2.6;
  filter: drop-shadow(0 0 6px rgba(91, 140, 255, 0.8));
}

.feynman-tree__node--dim {
  opacity: 0.2;
}

.feynman-tree__glyph {
  font-size: 8px;
  fill: currentColor;
  pointer-events: none;
}

.feynman-tree__label {
  font-size: 9px;
  fill: currentColor;
  opacity: 0.85;
  pointer-events: none;
}

/* ★ 分叉金色脉冲（浅色用深金保证对比度；深色亮金见文末覆盖块）。 */
.feynman-tree__fork {
  font-size: 11px;
  fill: #b8860b;
  pointer-events: none;
}

.feynman-tree__fork--pulse {
  animation: feynman-fork-pulse 1.6s ease-in-out infinite;
  transform-origin: center;
}

/* 已探究分叉：金色小字标记（停止追问后仍可再点）。 */
.feynman-tree__explored {
  font-size: 9px;
  fill: #b8860b;
  opacity: 0.9;
  pointer-events: none;
}

@keyframes feynman-fork-pulse {
  0%,
  100% {
    opacity: 0.75;
    filter: drop-shadow(0 0 2px rgba(255, 215, 106, 0.5));
  }
  50% {
    opacity: 1;
    filter: drop-shadow(0 0 8px rgba(255, 215, 106, 0.95));
  }
}

@media (prefers-reduced-motion: reduce) {
  .feynman-tree__fork--pulse {
    animation: none;
    opacity: 1;
  }
  .feynman-tree__node {
    transition: none;
  }
}

/* ---- 悬停问答提示（v2.0.1：限宽 340px + 限高滚动，完整问答可看全） ----
   v2.0.5：Teleport 到 body 后兜底位置为视口左下角（无布局环境/未定位时）；
   有坐标时由 tipStyle 切 position:fixed 跟随节点。允许指针事件：长内容可滚动。 */
.feynman-tree__tip {
  position: absolute;
  left: 8px;
  bottom: 8px;
  width: max-content;
  max-width: min(340px, calc(100vw - 16px));
  max-height: min(320px, 55vh);
  overflow-y: auto;
  padding: 8px 10px;
  border-radius: 12px;
  border: 1px solid rgba(15, 19, 33, 0.12);
  background: rgba(255, 255, 255, 0.92);
  backdrop-filter: blur(12px);
  font-size: 12px;
  z-index: calc(var(--z-drawer, 40) + 2);
}

.feynman-tree__tip p {
  margin: 2px 0;
}

.feynman-tree__tip-q,
.feynman-tree__tip-a {
  margin: 4px 0;
}

.feynman-tree__tip-tag {
  font-weight: 600;
}

.feynman-tree__tip-concept {
  font-weight: 600;
}

.feynman-tree__tip-drift {
  color: rgba(255, 159, 67, 0.95);
}

/* ≤640：角标态由父层控制，这里保证 44px 命中区（触控可达性）。 */
.feynman-tree--narrow .feynman-tree__collapse {
  min-width: 44px;
  min-height: 44px;
}

.feynman-tree--narrow .feynman-tree__hit {
  r: 22;
}

.feynman-tree--narrow .feynman-tree__node {
  min-width: 44px;
  min-height: 44px;
}

/* ---- 深色主题覆盖（v2.0.0）----
   站点深色由 html[data-theme="dark"] 驱动（stores/ui.ts 唯一写入者）。
   scoped 样式里祖先选择器不带 scope 属性也能命中：编译后形如
   html[data-theme="dark"] .feynman-tree[data-v-x]。霓虹线色两套主题
   通用，不在此重复。 */
html[data-theme="dark"] .feynman-tree {
  border-color: rgba(255, 255, 255, 0.14);
  background: rgba(15, 19, 33, 0.55);
  box-shadow: 0 12px 40px rgba(0, 0, 0, 0.35);
  color: var(--c-text, #e8ecf6);
}

html[data-theme="dark"] .feynman-tree__collapse {
  border-color: rgba(255, 255, 255, 0.18);
  background: rgba(255, 255, 255, 0.06);
}

html[data-theme="dark"] .feynman-tree__disc {
  fill: rgba(20, 26, 44, 0.92);
}

html[data-theme="dark"] .feynman-tree__fork,
html[data-theme="dark"] .feynman-tree__explored {
  fill: #ffd76a;
}

html[data-theme="dark"] .feynman-tree__tip {
  border-color: rgba(255, 255, 255, 0.14);
  background: rgba(12, 15, 27, 0.88);
}
</style>