/**
 * V2.1.2 公式转写修复＋真实场景回归。
 *
 * 钉住本批修复：
 * * 化合价口述「二价铁离子/三价铁离子/2价铁离子/一价铜离子/二价铁」→ 电荷上标；
 * * 阴离子口述「二价硫离子」→ S^{2-}（非金属默认负价）；
 * * 既有整词通路（亚铁离子/铁离子/硫酸根离子）不回归；
 * * 数学/物理真实场景输入：候选非空、≤8、全部 KaTeX 可渲染、确定性。
 */

import katex from "katex";
import { describe, expect, it } from "vitest";

import {
  FORMULA_MAX_CANDIDATES,
  parseFormula,
} from "@/composables/useFormulaParse";

function renderable(tex: string): boolean {
  try {
    katex.renderToString(tex, { throwOnError: true, trust: false, strict: false });
    return true;
  } catch {
    return false;
  }
}

function smoke(input: string): string[] {
  const out = parseFormula(input);
  expect(out.length, `「${input}」应产出候选`).toBeGreaterThan(0);
  expect(out.length).toBeLessThanOrEqual(FORMULA_MAX_CANDIDATES);
  for (const tex of out) {
    expect(renderable(tex), `「${input}」候选不可渲染：${tex}`).toBe(true);
  }
  expect(parseFormula(input)).toEqual(out);
  expect(new Set(out).size).toBe(out.length);
  return out;
}

describe("V2.1.2 化合价口述（二价铁离子等）", () => {
  it("中文价数＋金属离子 → 正电荷上标", () => {
    expect(parseFormula("二价铁离子")).toContain("\\mathrm{Fe}^{2+}");
    expect(parseFormula("三价铁离子")).toContain("\\mathrm{Fe}^{3+}");
    expect(parseFormula("一价铜离子")).toContain("\\mathrm{Cu}^{+}");
    expect(parseFormula("二价铜离子")).toContain("\\mathrm{Cu}^{2+}");
    expect(parseFormula("三价铝离子")).toContain("\\mathrm{Al}^{3+}");
  });

  it("阿拉伯数字价数同口径", () => {
    expect(parseFormula("2价铁离子")).toContain("\\mathrm{Fe}^{2+}");
    expect(parseFormula("3价铁离子")).toContain("\\mathrm{Fe}^{3+}");
  });

  it("省略「离子」二字也认（二价铁）", () => {
    expect(parseFormula("二价铁")).toContain("\\mathrm{Fe}^{2+}");
    expect(parseFormula("三价铁")).toContain("\\mathrm{Fe}^{3+}");
  });

  it("非金属默认负价（二价硫离子）", () => {
    expect(parseFormula("二价硫离子")).toContain("\\mathrm{S}^{2-}");
    expect(parseFormula("一价氯离子")).toContain("\\mathrm{Cl}^{-}");
  });

  it("既有整词通路不回归", () => {
    expect(parseFormula("亚铁离子")).toEqual(["\\mathrm{Fe}^{2+}"]);
    expect(parseFormula("铁离子")).toEqual(["\\mathrm{Fe}^{3+}"]);
    expect(parseFormula("亚铜离子")).toEqual(["\\mathrm{Cu}^{+}"]);
    expect(parseFormula("硫酸根离子")).toEqual(["\\mathrm{SO_{4}}^{2-}"]);
  });

  it("全部价数候选可渲染且确定", () => {
    for (const input of [
      "二价铁离子",
      "三价铁离子",
      "2价铁离子",
      "一价铜离子",
      "二价铁",
      "二价硫离子",
    ]) {
      smoke(input);
    }
  });
});

describe("V2.1.2 数学真实场景", () => {
  it("函数/对数/三角/根式/区间/因式分解", () => {
    const cases = [
      "f(x)=x^2+2x+1",
      "y=ln x",
      "sin x/x",
      "√(a^2+b^2)",
      "x∈[0,1)",
      "(1-t)/(1+t)",
      "a^2-b^2=(a+b)(a-b)",
    ];
    for (const input of cases) smoke(input);
    expect(parseFormula("sin x/x").some((t) => t.includes("\\sin"))).toBe(true);
    expect(parseFormula("√(a^2+b^2)").some((t) => t.includes("\\sqrt"))).toBe(true);
    expect(parseFormula("(1-t)/(1+t)")).toContain("\\frac{1 - t}{1 + t}");
  });

  it("中文口述极限与导数不回归", () => {
    smoke("y的导数");
    smoke("对x求导");
    expect(parseFormula("1−t比上1+t")).toContain("\\frac{1 - t}{1 + t}");
  });
});

describe("V2.1.2 物理真实场景", () => {
  it("力学/电学/热学/质能方程", () => {
    const cases = [
      "F=ma",
      "U=IR",
      "P=UI",
      "E=mc^2",
      "ρ=m/V",
      "v=s/t",
      "Q=cmΔT",
      "E=1.1V",
    ];
    for (const input of cases) smoke(input);
    expect(parseFormula("ρ=m/V").some((t) => t.includes("\\rho"))).toBe(true);
    expect(parseFormula("Q=cmΔT").some((t) => t.includes("\\Delta"))).toBe(true);
  });
});
