/**
 * K5 大列表虚拟滚动（P3-4）。
 *
 * 为什么不用现成库
 * --------------
 * 项目已有 naive-ui 的 n-tree virtual-scroll（文件树在用），但画线栏、收藏、
 * 标签结果这些是**自定义卡片结构**，套 n-virtual-list 需要把每张卡片改成它
 * 要求的渲染函数，反而更重。这里做一个固定行高的窗口化 composable：
 * 只渲染视口内的行 + 上下 overscan，DOM 节点数与数据量无关。
 *
 * 关键不变量（本文件逐条钉住）
 * --------------------------
 * 1. DOM 行数有上界，不随数据量线性增长（这才叫虚拟滚动）；
 * 2. 窗口滑动后**总高度不变**，否则滚动条会跳；
 * 3. 数据变短后窗口自动夹紧，不会渲染出空白行；
 * 4. 行高变化（字号切换）后重算，不会错位。
 */
import { describe, expect, it } from "vitest";

import { computeWindow } from "@/composables/useVirtualWindow";

describe("computeWindow", () => {
  it("空数据返回空窗口且总高为 0", () => {
    const w = computeWindow({ total: 0, rowHeight: 40, viewport: 600, scrollTop: 0, overscan: 3 });
    expect(w.start).toBe(0);
    expect(w.end).toBe(0);
    expect(w.totalHeight).toBe(0);
    expect(w.offsetY).toBe(0);
  });

  it("数据少于一屏时全部渲染", () => {
    const w = computeWindow({ total: 5, rowHeight: 40, viewport: 600, scrollTop: 0, overscan: 3 });
    expect(w.start).toBe(0);
    expect(w.end).toBe(5);
  });

  it("DOM 行数有上界，不随数据量增长（虚拟滚动的本质）", () => {
    const small = computeWindow({ total: 100, rowHeight: 40, viewport: 600, scrollTop: 0, overscan: 3 });
    const huge = computeWindow({ total: 100000, rowHeight: 40, viewport: 600, scrollTop: 0, overscan: 3 });
    expect(huge.end - huge.start).toBe(small.end - small.start);
    expect(huge.end - huge.start).toBeLessThanOrEqual(20);
  });

  it("总高度等于全部行数乘行高，与窗口位置无关", () => {
    const a = computeWindow({ total: 5000, rowHeight: 48, viewport: 600, scrollTop: 0, overscan: 3 });
    const b = computeWindow({ total: 5000, rowHeight: 48, viewport: 600, scrollTop: 96000, overscan: 3 });
    expect(a.totalHeight).toBe(5000 * 48);
    expect(b.totalHeight).toBe(a.totalHeight);
  });

  it("滚动后窗口跟着走，偏移量等于起始行乘行高", () => {
    const w = computeWindow({ total: 5000, rowHeight: 40, viewport: 600, scrollTop: 4000, overscan: 3 });
    // scrollTop 4000 / 40 = 第 100 行，减去 overscan 3 → 97
    expect(w.start).toBe(97);
    expect(w.offsetY).toBe(97 * 40);
  });

  it("滚到底部时窗口夹在末尾，不越界", () => {
    const w = computeWindow({ total: 120, rowHeight: 40, viewport: 600, scrollTop: 999999, overscan: 3 });
    expect(w.end).toBe(120);
    expect(w.start).toBeLessThan(w.end);
    expect(w.start).toBeGreaterThanOrEqual(0);
  });

  it("数据变短后窗口自动夹紧（删条目后不出现空白行）", () => {
    const before = computeWindow({ total: 5000, rowHeight: 40, viewport: 600, scrollTop: 190000, overscan: 3 });
    expect(before.end).toBeGreaterThan(4700);
    const after = computeWindow({ total: 10, rowHeight: 40, viewport: 600, scrollTop: 190000, overscan: 3 });
    expect(after.end).toBe(10);
    expect(after.start).toBe(0);
  });

  it("行高变大后窗口重算，渲染行数相应变少", () => {
    const small = computeWindow({ total: 5000, rowHeight: 40, viewport: 600, scrollTop: 0, overscan: 0 });
    const large = computeWindow({ total: 5000, rowHeight: 120, viewport: 600, scrollTop: 0, overscan: 0 });
    expect(large.end - large.start).toBeLessThan(small.end - small.start);
    expect(large.totalHeight).toBe(5000 * 120);
  });

  it("非法行高与视口不会算出负数或 NaN", () => {
    for (const bad of [0, -10, Number.NaN]) {
      const w = computeWindow({ total: 100, rowHeight: bad, viewport: 600, scrollTop: 0, overscan: 3 });
      expect(Number.isFinite(w.start)).toBe(true);
      expect(Number.isFinite(w.end)).toBe(true);
      expect(w.start).toBeGreaterThanOrEqual(0);
      expect(w.end).toBeLessThanOrEqual(100);
    }
    const v = computeWindow({ total: 100, rowHeight: 40, viewport: 0, scrollTop: 0, overscan: 3 });
    expect(v.end).toBeGreaterThanOrEqual(v.start);
  });

  it("负 scrollTop 夹到 0（弹性回弹时不渲染负偏移）", () => {
    const w = computeWindow({ total: 100, rowHeight: 40, viewport: 600, scrollTop: -200, overscan: 3 });
    expect(w.start).toBe(0);
    expect(w.offsetY).toBe(0);
  });
});