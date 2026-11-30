/**
 * v1.7 需求3：批注药丸定位纯函数门禁。
 *
 * 不遮文字（下方→上方→侧隙）、不出屏幕（四边 clamp）、超高内滚。
 * 纯函数无 DOM 依赖，几何断言在 happy-dom 下成立。
 */
import { describe, expect, it } from "vitest";

import { placePopover } from "@/composables/usePopoverPlace";

const VP = { w: 1024, h: 768 };
const SIZE = { w: 320, h: 180 };

function rect(over: Partial<{ top: number; left: number; bottom: number; right: number; width: number; height: number }> = {}) {
  const top = over.top ?? 300;
  const height = over.height ?? 20;
  const left = over.left ?? 100;
  const width = over.width ?? 200;
  return { top, left, bottom: over.bottom ?? top + height, right: over.right ?? left + width, width, height };
}

describe("placePopover", () => {
  it("默认浮在 mark 下方间隙，不盖高亮行", () => {
    const p = placePopover(rect(), SIZE, VP);
    expect(p.top).toBeGreaterThanOrEqual(rect().bottom + 8);
    expect(p.left).toBe(100);
  });

  it("下方空间不足翻转上方，仍不盖高亮行", () => {
    const r = rect({ top: 700, bottom: 720 });
    const p = placePopover(r, SIZE, VP);
    expect(p.top + Math.min(SIZE.h, p.maxHeight)).toBeLessThanOrEqual(r.top - 8);
    expect(p.top).toBeGreaterThanOrEqual(8);
  });

  it("上下都不够时取侧隙，水平避开高亮行", () => {
    // 矮视口：mark 居中，上下间隙都 < 160，只能走侧隙。
    const r = rect({ top: 140, bottom: 160, left: 400, right: 600, width: 200 });
    const p = placePopover(r, SIZE, { w: 1024, h: 300 });
    // 侧隙：右侧空间 1024-600-16=408 ≥ 320，应放右侧
    expect(p.left).toBeGreaterThanOrEqual(r.right + 8);
    expect(p.left + SIZE.w).toBeLessThanOrEqual(1024 - 8);
  });

  it("四边 clamp：mark 贴右缘时浮层不跑出去", () => {
    const p = placePopover(rect({ left: 1000, right: 1024 }), SIZE, VP);
    expect(p.left + SIZE.w).toBeLessThanOrEqual(VP.w - 8);
    expect(p.left).toBeGreaterThanOrEqual(8);
  });

  it("mark 贴左缘时 left 不小于 8", () => {
    const p = placePopover(rect({ left: 0 }), SIZE, VP);
    expect(p.left).toBeGreaterThanOrEqual(8);
  });

  it("视口极矮时 maxHeight 约束内滚且 top 不越界", () => {
    const p = placePopover(rect({ top: 100, bottom: 120 }), SIZE, { w: 1024, h: 200 });
    expect(p.maxHeight).toBeLessThanOrEqual(200 - 16);
    expect(p.top).toBeGreaterThanOrEqual(8);
    expect(p.top + Math.min(SIZE.h, p.maxHeight)).toBeLessThanOrEqual(200 - 8);
  });
});
