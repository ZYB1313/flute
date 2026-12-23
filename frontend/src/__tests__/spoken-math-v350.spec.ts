/** V3.5.0 高数口述：范围规则与「不许悄悄丢半句」。完整题库见 scripts/eval_spoken_formula.py。 */
import { describe, expect, it } from "vitest";

import { parseFormula } from "@/composables/useFormulaParse";

const first = (s: string): string => (parseFormula(s)[0] ?? "").replace(/\\left|\\right|\\,|\s|\\cdot/g, "");

describe("谁除以谁", () => {
  it.each([
    ["x分之一加y分之一", "\\frac{1}{x}+\\frac{1}{y}"],
    ["x加1分之x减1", "\\frac{x-1}{x+1}"],
    ["1加x分之一", "1+\\frac{1}{x}"],
    ["2a分之负b加减根号下b平方减4ac", "\\frac{-b\\pm\\sqrt{b^{2}-4ac}}{2a}"],
    ["f(b)减f(a)除以b减a", "\\frac{f(b)-f(a)}{b-a}"],
    ["根号下1减x平方分之1", "\\frac{1}{\\sqrt{1-x^{2}}}"],
    ["根号x分之一", "\\frac{1}{\\sqrt{x}}"],
    ["三分之x三次方加C", "\\frac{x^{3}}{3}+C"],
  ])("%s", (said, want) => expect(first(said)).toBe(want));
});

describe("高数句式", () => {
  it.each([
    ["从0到1对x平方积分", "\\int_{0}^{1}x^{2}\\mathrm{d}x"],
    ["从0到t平方xdx的积分", "\\int_{0}^{t^{2}}x\\mathrm{d}x"],
    ["x趋于0正时xlnx的极限", "\\lim_{x\\to0^{+}}x\\lnx"],
    ["n从1到无穷n平方分之1求和", "\\sum_{n=1}^{\\infty}\\frac{1}{n^{2}}"],
    ["f(x)在x0处的导数等于0", "f'(x_{0})=0"],
    ["sinx的平方", "\\sin^{2}x"],
    ["sin3x", "\\sin3x"],
    ["x大于0且小于等于2", "0<x\\leq2"],
  ])("%s", (said, want) => expect(first(said)).toBe(want));
});

it("有歧义时两种读法都给", () => {
  const all = parseFormula("二分之一减cos2x").map((t) => t.replace(/\s/g, ""));
  expect(all[0]).toBe("\\frac{1}{2}-\\cos2x");
  expect(all).toContain("\\frac{1-\\cos2x}{2}");
});

it("读不懂积分范围时不会丢掉它只写后半句", () => {
  for (const tex of parseFormula("定积分从甲到乙，x分之1dx等于ln2")) expect(tex).toContain("\\int");
});
