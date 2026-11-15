/**
 * 大列表窗口化（K5：大列表虚拟滚动）。
 *
 * 为什么自己算而不是引库
 * --------------------
 * 画线栏、收藏、标签结果都是自定义卡片结构。naive-ui 的 n-virtual-list 要求
 * 把每行改成它的渲染函数，改造面比这个纯函数大得多；而窗口化本身只是
 * 几行整数运算。文件树继续用 n-tree 自带的 virtual-scroll（那是树，不是列表）。
 *
 * 固定行高的取舍
 * ------------
 * 用固定行高 + CSS 强制夹紧（`-webkit-line-clamp`），而不是测量每行真实高度。
 * 动态行高需要在渲染后回填测量值，会引起「滚动位置跳动」与二次布局，
 * 在 2GB 机器的低端手机上正是卡顿来源。列表卡片本来就该等高，
 * 把摘要夹到固定行数是更简单也更稳的做法。
 *
 * 纯函数 + 薄 composable
 * ---------------------
 * :func:`computeWindow` 不碰 DOM，可以穷举边界单测；:func:`useVirtualWindow`
 * 只负责把滚动事件接到它上面。
 */
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import type { ComputedRef, Ref } from "vue";

/** 窗口计算的输入。 */
export interface WindowInput {
  /** 数据总行数。 */
  total: number;
  /** 每行高度（px）。 */
  rowHeight: number;
  /** 可视区高度（px）。 */
  viewport: number;
  /** 当前滚动位置（px）。 */
  scrollTop: number;
  /** 视口上下各多渲染几行，减少快速滚动时的白屏。 */
  overscan: number;
}

/** 窗口计算的结果。 */
export interface VirtualWindow {
  /** 首个渲染行下标（含）。 */
  start: number;
  /** 末个渲染行下标（不含）。 */
  end: number;
  /** 撑开滚动条用的总高度。 */
  totalHeight: number;
  /** 渲染块的 translateY 偏移。 */
  offsetY: number;
}

/** 行高与视口的兜底值：非法输入不能算出 NaN 或负偏移。 */
const MIN_ROW_HEIGHT = 1;
const FALLBACK_ROW_HEIGHT = 48;

/**
 * 计算当前应渲染的行区间。
 *
 * Args:
 *   input: 总数、行高、视口、滚动位置与 overscan。
 *
 * Returns:
 *   VirtualWindow: 行区间、总高度与偏移。任何非法输入都被夹到合法范围，
 *   绝不返回 NaN —— 一个 NaN 的 translateY 会让整个列表消失。
 */
export function computeWindow(input: WindowInput): VirtualWindow {
  const total = Math.max(0, Math.floor(input.total) || 0);
  const rowHeight =
    Number.isFinite(input.rowHeight) && input.rowHeight >= MIN_ROW_HEIGHT
      ? input.rowHeight
      : FALLBACK_ROW_HEIGHT;
  const viewport = Number.isFinite(input.viewport) ? Math.max(0, input.viewport) : 0;
  const scrollTop = Number.isFinite(input.scrollTop) ? Math.max(0, input.scrollTop) : 0;
  const overscan = Number.isFinite(input.overscan) ? Math.max(0, Math.floor(input.overscan)) : 0;

  const totalHeight = total * rowHeight;
  if (total === 0) {
    return { start: 0, end: 0, totalHeight: 0, offsetY: 0 };
  }

  // 把滚动位置夹进新的内容高度。
  //
  // 删条目 / 换筛选后 total 会突然变小，而容器的 scrollTop 还停在旧位置
  // （浏览器要等下一帧布局才会自己夹）。不夹的话这一帧会算出「从第 4750 行
  // 开始渲染」，而数据只剩 10 行 —— 用户看到的是一片空白，直到手动滚一下。
  const maxScroll = Math.max(0, totalHeight - viewport);
  const clampedScroll = Math.min(scrollTop, maxScroll);
  const firstVisible = Math.floor(clampedScroll / rowHeight);
  // 视口为 0（尚未测量）时至少渲染一屏兜底量，避免首帧空白。
  const visibleCount = Math.max(1, Math.ceil((viewport || rowHeight * 10) / rowHeight));

  const start = Math.max(0, Math.min(total - 1, firstVisible - overscan));
  const end = Math.max(start, Math.min(total, firstVisible + visibleCount + overscan));

  return { start, end, totalHeight, offsetY: start * rowHeight };
}

/**
 * 把滚动容器接到窗口计算上。
 *
 * Args:
 *   total: 数据总行数（响应式）。
 *   rowHeight: 行高，可随字号变化。
 *   overscan: 上下多渲染的行数。
 *
 * Returns:
 *   scroller 绑定到滚动容器；window 是当前窗口；visibleRange 供 v-for 切片。
 */
export function useVirtualWindow(
  total: Ref<number> | ComputedRef<number>,
  rowHeight: Ref<number> | ComputedRef<number>,
  overscan = 4,
): {
  scroller: Ref<HTMLElement | null>;
  window: ComputedRef<VirtualWindow>;
  measure: () => void;
} {
  const scroller = ref<HTMLElement | null>(null);
  const scrollTop = ref(0);
  const viewport = ref(0);

  const window = computed(() =>
    computeWindow({
      total: total.value,
      rowHeight: rowHeight.value,
      viewport: viewport.value,
      scrollTop: scrollTop.value,
      overscan,
    }),
  );

  function measure(): void {
    const el = scroller.value;
    if (!el) return;
    scrollTop.value = el.scrollTop;
    viewport.value = el.clientHeight;
  }

  // 滚动事件用 passive：不阻止默认滚动，浏览器可以合成线程直接处理，
  // 低端机上这一点决定了滚动是否跟手。
  function onScroll(): void {
    const el = scroller.value;
    if (el) scrollTop.value = el.scrollTop;
  }

  let observer: ResizeObserver | null = null;

  onMounted(() => {
    measure();
    const el = scroller.value;
    if (!el) return;
    el.addEventListener("scroll", onScroll, { passive: true });
    if (typeof ResizeObserver === "function") {
      observer = new ResizeObserver(() => measure());
      observer.observe(el);
    }
  });

  onBeforeUnmount(() => {
    scroller.value?.removeEventListener("scroll", onScroll);
    observer?.disconnect();
    observer = null;
  });

  return { scroller, window, measure };
}