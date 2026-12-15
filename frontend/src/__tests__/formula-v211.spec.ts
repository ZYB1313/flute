/**
 * V2.1.1 公式管线回归测试（契约13）。
 *
 * 钉住本批修复：
 * * 整句混写「令 t= √x∈[0,1)，则y=ln （1−t/1+t）」必须产出候选，含
 *   \frac{1-t}{1+t}（或等价分数结构）、\in、\left[0,1\right)、\sqrt{x}，
 *   「令/则」以 \text{} 包裹，「等于/比上」不残留为 \text；
 * * 半开区间 [a,b)、(a,b] 按实际定界符渲染；
 * * 逻辑/集合口述（因为/所以/推出/故/欲证/只需证/并/交/任意/存在）与裸符号；
 * * 化学单质（硫 S…）与「固态的硫/硫固态/固态硫」双序物态；
 * * 导数口述「y的导数」「对x求导」；希腊英文口述与大写口述；
 * * 全部候选 KaTeX 可渲染、确定性、≤8。
 */

import katex from "katex";
import { describe, expect, it } from "vitest";

import {
  FORMULA_MAX_CANDIDATES,
  normalizeFormulaInput,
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

describe("V2.1.1 整句混写回归（用户原句）", () => {
  const sentence = "令 t= √x∈[0,1)，则y=ln （1−t/1+t）";

  it("整句产出候选，含分数/属于/半开区间/根号，引导词包 \\text", () => {
    const out = parseFormula(sentence);
    expect(out.length).toBeGreaterThan(0);
    expect(out.length).toBeLessThanOrEqual(FORMULA_MAX_CANDIDATES);
    // 至少一个候选含全部目标结构。
    const full = out.find(
      (tex) =>
        tex.includes("\\frac{1 - t}{1 + t}") &&
        tex.includes("\\in") &&
        tex.includes("\\left[0, 1\\right)") &&
        tex.includes("\\sqrt{x}"),
    );
    expect(full, `候选缺目标结构：${JSON.stringify(out)}`).toBeTruthy();
    // 「令/则」以 \text{} 包裹。
    expect(full).toContain("\\text{令}");
    expect(full).toContain("则");
    expect(full).toMatch(/\\text\{[^{}]*则[^{}]*\}/);
    // 「等于/比上」不残留为 \text（已转成 = 与分数）。
    expect(full).not.toContain("\\text{等于}");
    expect(full).not.toContain("\\text{比上}");
    expect(full).not.toContain("等于");
    expect(full).not.toContain("比上");
    for (const tex of out) expect(renderable(tex)).toBe(true);
    expect(new Set(out).size).toBe(out.length);
  });

  it("分段各自仍能转（不回归）", () => {
    expect(parseFormula("x∈[0,1)")).toEqual(["x \\in \\left[0, 1\\right)"]);
    expect(parseFormula("(1-t)/(1+t)")).toEqual(["\\frac{1 - t}{1 + t}"]);
    expect(parseFormula("t=√x")).toEqual(["t = \\sqrt{x}"]);
    const ln = parseFormula("ln （1−t/1+t）");
    expect(ln).toContain("\\ln\\left(\\frac{1 - t}{1 + t}\\right)");
  });

  it("同一整句永远同一候选序列（确定性）", () => {
    expect(parseFormula(sentence)).toEqual(parseFormula(sentence));
  });

  it("「比上」口述分数：1−t 比上 1+t 给整段分数候选", () => {
    const out = parseFormula("1−t比上1+t");
    expect(out.length).toBeGreaterThan(0);
    expect(out).toContain("\\frac{1 - t}{1 + t}");
    for (const tex of out) expect(renderable(tex)).toBe(true);
  });
});

describe("V2.1.1 半开区间与定界符", () => {
  it("[a,b)、(a,b]、[a,b]、(a,b) 按实际定界符渲染", () => {
    expect(parseFormula("[0,1)")).toEqual(["\\left[0, 1\\right)"]);
    expect(parseFormula("(0,1]")).toEqual(["\\left(0, 1\\right]"]);
    expect(parseFormula("[0,1]")).toEqual(["\\left[0, 1\\right]"]);
    expect(parseFormula("(0,1)")).toEqual(["\\left(0, 1\\right)"]);
    expect(parseFormula("x∈[0,1)")[0]).toBe("x \\in \\left[0, 1\\right)");
  });

  it("带 LaTeX 命令的区间也进解析器渲染定界符", () => {
    const out = parseFormula("t\\in[0,1)");
    expect(out[0]).toContain("\\left[0, 1\\right)");
    expect(renderable(out[0]!)).toBe(true);
  });
});

describe("V2.1.1 逻辑/集合口述与裸符号", () => {
  it("因为/所以/推出/故 → 符号", () => {
    expect(parseFormula("因为x等于1所以y等于2")[0]).toBe(
      "\\because x = 1 \\therefore y = 2",
    );
    expect(parseFormula("x大于0推出y大于0")[0]).toBe("x > 0 \\Rightarrow y > 0");
    expect(parseFormula("x等于1故y等于2")[0]).toBe("x = 1 \\Rightarrow y = 2");
  });

  it("欲证/只需证 保留口述感（\\text 包裹）", () => {
    const a = parseFormula("欲证x等于1");
    expect(a[0]).toContain("\\text{欲证}");
    expect(a[0]).toContain("x = 1");
    const b = parseFormula("只需证明x大于0");
    expect(b[0]).toContain("\\text{只需证}");
    for (const tex of [...a, ...b]) expect(renderable(tex)).toBe(true);
  });

  it("并/交/任意/存在 → 集合量词符号", () => {
    expect(parseFormula("A并B")[0]).toBe("A \\cup B");
    expect(parseFormula("A交B")[0]).toBe("A \\cap B");
    expect(parseFormula("A并集B")[0]).toBe("A \\cup B");
    expect(parseFormula("A交集B")[0]).toBe("A \\cap B");
    expect(parseFormula("任意x")[0]).toBe("\\forall x");
    expect(parseFormula("对所有x")[0]).toBe("\\forall x");
    expect(parseFormula("存在x")[0]).toBe("\\exists x");
  });

  it("裸 Unicode 符号归一：∈∉∪∩∅∀∃∵∴⇒⊆⊂", () => {
    expect(parseFormula("x∈A")[0]).toBe("x \\in A");
    expect(parseFormula("x∉A")[0]).toBe("x \\notin A");
    expect(parseFormula("A∪B")[0]).toBe("A \\cup B");
    expect(parseFormula("A∩B")[0]).toBe("A \\cap B");
    expect(parseFormula("∅")[0]).toBe("\\emptyset");
    expect(parseFormula("∀x")[0]).toBe("\\forall x");
    expect(parseFormula("∃x")[0]).toBe("\\exists x");
    expect(parseFormula("∵x等于1")[0]).toBe("\\because x = 1");
    expect(parseFormula("∴y等于2")[0]).toBe("\\therefore y = 2");
    expect(parseFormula("x等于1⇒y等于2")[0]).toBe("x = 1 \\Rightarrow y = 2");
    expect(parseFormula("A⊆B")[0]).toBe("A \\subseteq B");
    expect(parseFormula("A⊂B")[0]).toBe("A \\subset B");
  });

  it("−(U+2212) 归一为减号", () => {
    expect(parseFormula("1−t")[0]).toBe("1 - t");
    expect(normalizeFormulaInput("1−t")).toContain("1-t");
  });
});

describe("V2.1.1 化学单质与双序物态", () => {
  it("中文元素名 → 符号", () => {
    expect(parseFormula("硫")).toEqual(["S"]);
    expect(parseFormula("铁")).toEqual(["Fe"]);
    expect(parseFormula("铜")).toEqual(["Cu"]);
    expect(parseFormula("碳")).toEqual(["C"]);
    expect(parseFormula("磷")).toEqual(["P"]);
    expect(parseFormula("钠")).toEqual(["Na"]);
    expect(parseFormula("镁")).toEqual(["Mg"]);
    expect(parseFormula("铝")).toEqual(["Al"]);
    expect(parseFormula("硅")).toEqual(["Si"]);
  });

  it("双原子气体单质", () => {
    expect(parseFormula("氧气")).toEqual(["O_{2}"]);
    expect(parseFormula("氢气")).toEqual(["H_{2}"]);
    expect(parseFormula("氮气")).toEqual(["N_{2}"]);
    expect(parseFormula("氯气")).toEqual(["Cl_{2}"]);
  });

  it("「固态的硫/硫固态/固态硫」双序 → S_(s)", () => {
    for (const name of ["固态的硫", "硫固态", "固态硫"]) {
      const out = parseFormula(name);
      expect(out.length, name).toBeGreaterThan(0);
      expect(out[0], name).toBe("S_{\\mathrm{(s)}}");
      expect(renderable(out[0]!)).toBe(true);
    }
  });

  it("液态/气态前缀同口径", () => {
    expect(parseFormula("液态的水")[0]).toContain("\\mathrm{(l)}");
    expect(parseFormula("气态的氧气")[0]).toContain("\\mathrm{(g)}");
  });

  it("化合物名不被单质键误切（硫酸铜仍是 CuSO4）", () => {
    expect(parseFormula("硫酸铜")).toEqual(["CuSO_{4}"]);
    expect(parseFormula("碳酸钙")).toEqual(["CaCO_{3}"]);
  });
});

describe("V2.1.1 导数口述与希腊扩展", () => {
  it("「y的导数」默认对 x；「y的二阶导数」带阶数", () => {
    expect(parseFormula("y的导数")).toEqual(["\\frac{\\mathrm{d}y}{\\mathrm{d}x}"]);
    expect(parseFormula("y的二阶导数")[0]).toBe(
      "\\frac{\\mathrm{d}^{2}y}{\\mathrm{d}x^{2}}",
    );
  });

  it("「对x求导」算子形式；既有「y对x的导数」不回归", () => {
    expect(parseFormula("对x求导")[0]).toBe("\\frac{\\mathrm{d}}{\\mathrm{d}x}");
    expect(parseFormula("y对x的导数")).toEqual(["\\frac{\\mathrm{d}y}{\\mathrm{d}x}"]);
  });

  it("希腊英文口述 alpha…omega", () => {
    expect(parseFormula("alpha加beta")[0]).toBe("\\alpha + \\beta");
    expect(parseFormula("lambda")[0]).toBe("\\lambda");
    expect(parseFormula("omega")[0]).toBe("\\omega");
    // 已是 \beta 命令不被二次展开。
    expect(parseFormula("\\beta")[0]).toBe("\\beta");
  });

  it("大写口述：大写德尔塔 → \\Delta", () => {
    expect(parseFormula("大写德尔塔")[0]).toBe("\\Delta");
    expect(parseFormula("大写欧米伽")[0]).toBe("\\Omega");
    expect(parseFormula("大写西格马")[0]).toBe("\\Sigma");
  });
});

describe("V2.1.1 命名定律/定理/方程直接转写（C1）", () => {
  it("整串命名公式 → 对应公式（物理/数学/化学）", () => {
    expect(parseFormula("牛顿第二定律")).toEqual(["F = ma"]);
    expect(parseFormula("能斯特方程")).toEqual([
      "E = E^{\\ominus} - \\frac{RT}{nF}\\ln Q",
    ]);
    expect(parseFormula("拉格朗日中值定理")).toEqual([
      "f(b) - f(a) = f^{\\prime}(\\xi)(b - a)",
    ]);
    expect(parseFormula("勾股定理")).toEqual(["a^{2} + b^{2} = c^{2}"]);
    expect(parseFormula("欧姆定律")).toEqual(["I = \\frac{U}{R}"]);
    expect(parseFormula("质能方程")).toEqual(["E = mc^{2}"]);
    expect(parseFormula("理想气体状态方程")).toEqual(["pV = nRT"]);
    expect(parseFormula("求根公式")).toEqual([
      "x = \\frac{-b \\pm \\sqrt{b^{2} - 4ac}}{2a}",
    ]);
    expect(parseFormula("韦达定理")[0]).toContain("x_1 + x_2");
    expect(parseFormula("盖斯定律")).toEqual(["\\Delta H = \\Delta H_1 + \\Delta H_2"]);
    expect(parseFormula("稀释定律")).toEqual(["c_1 V_1 = c_2 V_2"]);
    expect(parseFormula("罗尔定理")).toEqual(["f^{\\prime}(\\xi) = 0"]);
  });

  it("口述别名与后缀变体同口径", () => {
    expect(parseFormula("牛二")).toEqual(["F = ma"]);
    expect(parseFormula("泰勒展开")).toEqual(parseFormula("泰勒公式"));
    expect(parseFormula("毕达哥拉斯定理")).toEqual(parseFormula("勾股定理"));
    expect(parseFormula("浮力公式")).toEqual(parseFormula("阿基米德原理"));
    // 空白不影响整串命中。
    expect(parseFormula(" 牛顿第二定律 ")).toEqual(["F = ma"]);
  });

  it("句内命名词条替换成公式，剩余口述中文包 \\text", () => {
    const out = parseFormula("由动能定理得W等于10");
    expect(out.length).toBeGreaterThan(0);
    const hit = out.find(
      (tex) => tex.includes("\\frac{1}{2} mv_2^{2}") && tex.includes("\\text{由}"),
    );
    expect(hit, `候选缺命名公式：${JSON.stringify(out)}`).toBeTruthy();
    for (const tex of out) expect(renderable(tex)).toBe(true);
  });

  it("全部命名公式候选 KaTeX 可渲染", () => {
    for (const name of [
      "牛顿第二定律", "能斯特方程", "拉格朗日中值定理", "泰勒公式",
      "柯西不等式", "二项式定理", "等差数列求和公式", "球的体积公式",
      "阿伦尼乌斯方程", "水的离子积", "溶度积表达式",
    ]) {
      const out = parseFormula(name);
      expect(out.length, name).toBeGreaterThan(0);
      for (const tex of out) expect(renderable(tex), `${name} → ${tex}`).toBe(true);
    }
  });
});

describe("V2.1.1 化学整句与物态箭头", () => {
  it("口述整句反应式：条件/气体/沉淀齐全", () => {
    expect(parseFormula("碳酸钙高温生成氧化钙加二氧化碳气体")).toEqual([
      "CaCO_{3} \\xrightarrow{\\text{高温}} CaO + CO_{2}\\uparrow",
    ]);
    expect(parseFormula("氯化钠加硝酸银生成氯化银沉淀加硝酸钠")).toEqual([
      "NaCl + AgNO_{3} \\longrightarrow AgCl\\downarrow + NaNO_{3}",
    ]);
  });

  it("物态后缀：气体↑/沉淀↓/水溶液(aq)", () => {
    expect(parseFormula("二氧化碳气体")).toEqual(["CO_{2}\\uparrow"]);
    expect(parseFormula("氯化银沉淀")).toEqual(["AgCl\\downarrow"]);
    expect(parseFormula("氯化钠水溶液")).toEqual(["NaCl_{\\mathrm{(aq)}}"]);
  });

  it("可逆反应：⇌ 与口述「可逆生成」", () => {
    expect(parseFormula("氮气加氢气可逆生成氨气")).toEqual([
      "N_{2} + H_{2} \\rightleftharpoons NH_{3}",
    ]);
    expect(parseFormula("N2+H2⇌NH3")).toEqual([
      "N_{2} + H_{2} \\rightleftharpoons NH_{3}",
    ]);
    // 面板插入的可逆箭头原样透传。
    const out = parseFormula("N_{2} + H_{2} \\rightleftharpoons NH_{3}");
    expect(out[0]).toContain("\\rightleftharpoons");
    for (const tex of out) expect(renderable(tex)).toBe(true);
  });

  it("结晶水与离子口述不回归", () => {
    expect(parseFormula("CuSO4·5H2O")[0]).toContain("\\cdot 5H_{2}O");
    expect(parseFormula("硫酸根离子")).toEqual(["\\mathrm{SO_{4}}^{2-}"]);
    expect(parseFormula("铁离子")).toEqual(["\\mathrm{Fe}^{3+}"]);
  });
});

describe("V2.1.1b 裸希腊字符与下标猜测", () => {
  it("希腊字母紧跟数字 → 猜下标（ξ1 → \\xi_1）", () => {
    expect(parseFormula("ξ1")).toEqual(["\\xi_{1}"]);
    expect(parseFormula("α2")).toEqual(["\\alpha_{2}"]);
    expect(parseFormula("θ12")).toEqual(["\\theta_{12}"]);
    expect(parseFormula("ξ1加ξ2")).toEqual(["\\xi_{1} + \\xi_{2}"]);
    expect(parseFormula("ξ1大于0")).toEqual(["\\xi_{1} > 0"]);
  });

  it("裸希腊字母 → LaTeX 命令（面板外手输同口径）", () => {
    expect(parseFormula("ξ")).toEqual(["\\xi"]);
    expect(parseFormula("α加β")).toEqual(["\\alpha + \\beta"]);
    expect(parseFormula("ΔH")).toEqual(["\\Delta H"]);
    expect(parseFormula("ξ属于R")).toEqual(["\\xi \\in R"]);
  });
});

describe("V2.1.1 质量门禁", () => {
  const inputs = [
    "令 t= √x∈[0,1)，则y=ln （1−t/1+t）",
    "x∈[0,1)",
    "[0,1)",
    "(0,1]",
    "1−t比上1+t",
    "因为x等于1所以y等于2",
    "欲证x等于1",
    "只需证明x大于0",
    "A并B",
    "任意x",
    "存在x",
    "固态的硫",
    "硫固态",
    "固态硫",
    "y的导数",
    "对x求导",
    "alpha加beta",
    "大写德尔塔",
    "牛顿第二定律",
    "能斯特方程",
    "拉格朗日中值定理",
    "由动能定理得W等于10",
    "碳酸钙高温生成氧化钙加二氧化碳气体",
    "氮气加氢气可逆生成氨气",
    "ξ1",
    "ξ1加ξ2",
    "α加β",
  ];

  it("全部候选 KaTeX 可渲染、无重复、≤8、确定性", () => {
    for (const input of inputs) {
      const out = parseFormula(input);
      expect(out.length, input).toBeGreaterThan(0);
      expect(out.length).toBeLessThanOrEqual(FORMULA_MAX_CANDIDATES);
      expect(new Set(out).size).toBe(out.length);
      expect(parseFormula(input)).toEqual(out);
      for (const tex of out) expect(renderable(tex), `${input} → ${tex}`).toBe(true);
    }
  });
});