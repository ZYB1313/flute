/**
 * 批注药丸浮层定位纯函数（v1.7 需求3）。
 *
 * 三原则：不遮文字（默认 mark 下方间隙→翻转上方→上下都不够取较宽侧隙
 * 垂直居中）、不出屏幕（四边 clamp 8px）、超高内滚（maxHeight 约束）。
 * 纯函数无 DOM 依赖，happy-dom 可单测（几何断言不需要真实布局）。
 */

export interface PopoverRect {
  top: number;
  left: number;
  bottom: number;
  right: number;
  width: number;
  height: number;
}

export interface PopoverPlace {
  top: number;
  left: number;
  maxHeight: number;
}

const EDGE = 8;
const GAP = 8;
/** 上下间隙小于它就不再尝试该侧（浮层至少要有这么高才可用）。 */
const MIN_SIDE_SPACE = 160;

/**
 * 计算浮层位置。
 *
 * @param rect mark 的屏幕矩形。
 * @param size 浮层期望宽高（高为内容自然高，受 maxHeight 约束）。
 * @param viewport 视口宽高。
 * @returns top/left/maxHeight。
 */
export function placePopover(
  rect: PopoverRect,
  size: { w: number; h: number },
  viewport: { w: number; h: number },
): PopoverPlace {
  const left = Math.max(EDGE, Math.min(rect.left, viewport.w - size.w - EDGE));
  const belowSpace = viewport.h - rect.bottom - GAP - EDGE;
  const aboveSpace = rect.top - GAP - EDGE;
  if (belowSpace >= Math.min(size.h, MIN_SIDE_SPACE)) {
    const h = Math.min(size.h, belowSpace);
    return {
      top: Math.max(EDGE, Math.min(rect.bottom + GAP, viewport.h - h - EDGE)),
      left,
      maxHeight: belowSpace,
    };
  }
  if (aboveSpace >= Math.min(size.h, MIN_SIDE_SPACE)) {
    const h = Math.min(size.h, aboveSpace);
    return {
      top: Math.max(EDGE, rect.top - GAP - h),
      left,
      maxHeight: aboveSpace,
    };
  }
  // 上下都不够：取较宽侧隙垂直居中，不盖高亮行。
  const leftSpace = rect.left - GAP - EDGE;
  const rightSpace = viewport.w - rect.right - GAP - EDGE;
  const sideLeft = rightSpace >= leftSpace ? rect.right + GAP : rect.left - GAP - size.w;
  const maxHeight = viewport.h - EDGE * 2;
  const h = Math.min(size.h, maxHeight);
  return {
    top: Math.max(EDGE, Math.min(rect.top + rect.height / 2 - h / 2, viewport.h - h - EDGE)),
    left: Math.max(EDGE, Math.min(sideLeft, viewport.w - size.w - EDGE)),
    maxHeight,
  };
}
