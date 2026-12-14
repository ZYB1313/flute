/**
 * V2.0.5 化学命名 → 化学式/结构简式推算单测。
 *
 * 钉住的核心契约：
 * * 无机组合生成：价态交叉配平（硫酸铁 Fe2(SO4)3）、结晶水、氢氧化物、氧化物；
 * * 有机系统命名法：位次+取代基+碳数前缀 → 结构简式＋分子式双候选；
 * * 俗名小词表：苯酚/丙酮/异丙醇等；
 * * 物理化学术语：标准吉布斯自由能/标准电极电势（含反应序号下标）；
 * * 全部输出 KaTeX 可渲染、认不出返回 []（交回兜底）。
 */

import katex from "katex";
import { describe, expect, it } from "vitest";

import { namedChemTex, inorganicFormula, formulaToTex } from "@/composables/chemNomenclature";
import { parseFormula } from "@/composables/useFormulaParse";

function renderable(tex: string): boolean {
  try {
    katex.renderToString(tex, { throwOnError: true, trust: false, strict: false });
    return true;
  } catch {
    return false;
  }
}

describe("无机：价态交叉配平（不再靠穷举词表）", () => {
  it("硫酸铜 → CuSO4", () => {
    expect(parseFormula("硫酸铜")).toEqual(["CuSO_{4}"]);
  });

  it("硫酸铁 → Fe2(SO4)3（铁三价交叉配平）", () => {
    expect(inorganicFormula("硫酸铁")).toBe("Fe2(SO4)3");
    expect(parseFormula("硫酸铁")).toEqual(["Fe_{2}\\left(SO_{4}\\right)_{3}"]);
  });

  it("硫酸亚铁 → FeSO4（亚=低价）", () => {
    expect(inorganicFormula("硫酸亚铁")).toBe("FeSO4");
  });

  it("磷酸钙 → Ca3(PO4)2", () => {
    expect(inorganicFormula("磷酸钙")).toBe("Ca3(PO4)2");
  });

  it("氢氧化铝 → Al(OH)3", () => {
    expect(inorganicFormula("氢氧化铝")).toBe("Al(OH)3");
    expect(parseFormula("氢氧化铝")).toEqual(["Al\\left(OH\\right)_{3}"]);
  });

  it("五水硫酸铜 → CuSO4·5H2O", () => {
    expect(inorganicFormula("五水硫酸铜")).toBe("CuSO4·5H2O");
    expect(parseFormula("五水硫酸铜")).toEqual(["CuSO_{4} \\cdot 5H_{2}O"]);
  });

  it("氧化铁/四氧化三铁/过氧化氢", () => {
    expect(inorganicFormula("氧化铁")).toBe("Fe2O3");
    expect(inorganicFormula("四氧化三铁")).toBe("Fe3O4");
    expect(inorganicFormula("过氧化氢")).toBe("H2O2");
  });

  it("碳酸氢钠/高锰酸钾/氯化铵", () => {
    expect(inorganicFormula("碳酸氢钠")).toBe("NaHCO3");
    expect(inorganicFormula("高锰酸钾")).toBe("KMnO4");
    expect(inorganicFormula("氯化铵")).toBe("NH4Cl");
  });
});

describe("有机：系统命名法解析", () => {
  it("2-甲基丁烷 → 结构简式＋分子式双候选", () => {
    const out = parseFormula("2-甲基丁烷");
    expect(out.length).toBe(2);
    expect(out[0]).toContain("\\mathrm{");
    expect(out[0]).toContain("CH_{3}");
    expect(out[1]).toBe("C_{5}H_{12}");
  });

  it("2-丁烯 → 双键结构简式", () => {
    const out = parseFormula("2-丁烯");
    expect(out[0]).toContain("=");
    expect(out[1]).toBe("C_{4}H_{8}");
  });

  it("1-丙醇 → 末端羟基", () => {
    const out = parseFormula("1-丙醇");
    expect(out[0]).toContain("OH");
    expect(out[1]).toBe("C_{3}H_{8}O");
  });

  it("2,2-二甲基丙烷 → 新戊烷骨架", () => {
    const out = parseFormula("2,2-二甲基丙烷");
    expect(out.length).toBe(2);
    expect(out[1]).toBe("C_{5}H_{12}");
  });

  it("位次越界/氢数算负 → 拒绝（不产出错误结构）", () => {
    expect(namedChemTex("9-甲基丁烷")).toEqual([]);
    // 2 号碳接三个甲基＋主链两键＝5 键，超碳四价、氢数算负 → 拒绝。
    expect(namedChemTex("2,2,2-三甲基丁烷")).toEqual([]);
  });
});

describe("有机：俗名与结构式显示", () => {
  it("苯酚 → C6H5OH（既有契约不回归）", () => {
    expect(parseFormula("苯酚")).toEqual(["C_{6}H_{5}OH"]);
  });

  it("丙酮/异丙醇/氯仿/乙酸乙酯可转写且可渲染", () => {
    for (const name of ["丙酮", "异丙醇", "氯仿", "乙酸乙酯", "苯乙烯", "尿素"]) {
      const out = parseFormula(name);
      expect(out.length).toBeGreaterThan(0);
      for (const tex of out) expect(renderable(tex)).toBe(true);
    }
  });

  it("formulaToTex 认 CH3COOH 类原子团记法", () => {
    expect(formulaToTex("CH3COOH")).toBe("CH_{3}COOH");
    expect(formulaToTex("CH2=CHCl")).toBe("\\mathrm{CH_{2}=CHCl}");
    expect(formulaToTex("(C6H10O5)n")).toBe("\\left(C_{6}H_{10}O_{5}\\right)_{n}");
  });
});

describe("物理化学术语", () => {
  it("反应1的标准吉布斯自由能 → ΔrGm,1⊖", () => {
    expect(parseFormula("反应1的标准吉布斯自由能")).toEqual([
      "\\Delta_{r}G_{m,1}^{\\ominus}",
    ]);
  });

  it("标准电极电势 → E⊖；带反应序号拼下标", () => {
    expect(parseFormula("标准电极电势")).toEqual(["E^{\\ominus}"]);
    expect(parseFormula("反应2的标准电极电势")).toEqual(["E_{2}^{\\ominus}"]);
  });

  it("标准平衡常数/活化能/半衰期", () => {
    expect(parseFormula("标准平衡常数")).toEqual(["K^{\\ominus}"]);
    expect(parseFormula("活化能")).toEqual(["E_{a}"]);
    expect(parseFormula("半衰期")).toEqual(["t_{1/2}"]);
  });
});

describe("质量门禁", () => {
  const names = [
    "硫酸铜", "硫酸铁", "磷酸钙", "氢氧化铝", "五水硫酸铜", "碳酸氢钠",
    "2-甲基丁烷", "2-丁烯", "1-丙醇", "2,2-二甲基丙烷",
    "苯酚", "丙酮", "异丙醇", "乙酸乙酯", "苯乙烯",
    "反应1的标准吉布斯自由能", "标准电极电势", "活化能",
  ];

  it("全部输出 KaTeX 可渲染、确定性", () => {
    for (const name of names) {
      const out = parseFormula(name);
      expect(out.length).toBeGreaterThan(0);
      expect(parseFormula(name)).toEqual(out);
      for (const tex of out) expect(renderable(tex)).toBe(true);
    }
  });

  it("认不出的名字返回空（交回兜底），绝不抛异常", () => {
    expect(namedChemTex("随便什么名字")).toEqual([]);
    expect(namedChemTex("")).toEqual([]);
  });
});