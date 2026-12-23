/** V3.5.0 纸张动效：几何不漏缝、下落符合重力、减少动态效果时直接给结果。 */
import { mount } from "@vue/test-utils";
import { nextTick } from "vue";
import { describe, expect, it } from "vitest";

import ErrorSlip from "@/components/solve/fx/ErrorSlip.vue";
import { fallFrames, seeded, tearPaper } from "@/components/solve/fx/paperPhysics";

const corners = (outline: string): number[][] =>
  [...outline.matchAll(/(-?[\d.]+)% (-?[\d.]+)%/g)].map((m) => [Number(m[1]), Number(m[2])]);
const area = (p: number[][]): number =>
  Math.abs(p.reduce((s, a, i) => s + a[0]! * p[(i + 1) % p.length]![1]! - p[(i + 1) % p.length]![0]! * a[1]!, 0)) / 2;

describe("撕纸", () => {
  it("碎片共用锯齿边：面积加起来正好是一整张纸", () => {
    for (const seed of [1, 7, 42]) {
      const shards = tearPaper(6, 3, seeded(seed));
      expect(shards).toHaveLength(18);
      expect(shards.reduce((sum, s) => sum + area(corners(s.outline)), 0)).toBeCloseTo(10000, -1);
    }
  });

  it("下落先慢后快、最终掉出指定距离，并在有限时间内淡出", () => {
    const { frames, duration } = fallFrames({ vx: 0, vy: 0, distance: 600 }, seeded(3));
    const ys = frames.map((f) => Number(/translate3d\([^,]+,(-?[\d.]+)px/.exec(String(f.transform))![1]));
    expect(ys[2]! - ys[1]!).toBeGreaterThan(ys[1]! - ys[0]!);
    expect(ys.at(-1)!).toBeGreaterThan(520);
    expect(frames.at(-1)!.opacity).toBe(0);
    expect(duration).toBeLessThan(2700);
  });
});

describe("ErrorSlip", () => {
  const props = { html: "x", ordinal: 2, torn: false };
  it("改对后纸条消失并通知外层；环境不支持动画也不会卡住", async () => {
    const w = mount(ErrorSlip, { props });
    expect(w.find('[data-test="error-slip"]').exists()).toBe(true);
    await w.setProps({ torn: true });
    await nextTick();
    expect(w.find('[data-test="error-slip"]').exists()).toBe(false);
    if (typeof Element.prototype.animate !== "function") expect(w.emitted("torn")).toHaveLength(1);
    await w.setProps({ torn: false }); // 再做一遍：纸条回来
    expect(w.find('[data-test="error-slip"]').exists()).toBe(true);
  });
  it("重新打开已订正的题不重演撕纸", () => {
    const w = mount(ErrorSlip, { props: { ...props, torn: true } });
    expect(w.find('[data-test="error-slip"]').exists()).toBe(false);
    expect(w.emitted("torn")).toBeUndefined();
  });
});
