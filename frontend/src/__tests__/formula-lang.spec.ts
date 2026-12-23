/**
 * V2.0.5 自然语言 → LaTeX 转写引擎·数学语言层单测。
 *
 * 钉住的核心契约：
 * * 微积分口述：定积分上下限（三种语序）、导数/偏导/微分、极限、求和上下限；
 * * 函数记法：f(x,y) 显式调用、Y=HT 同时给 Y=H(T) 候选（用户核心诉求）；
 * * 填充词过滤与长文本分段：整句推理提取可转写段，保留原文索引；
 * * 全部候选 KaTeX 可渲染（throwOnError:true）、确定性、认不出返回 []。
 */

import katex from "katex";
import { describe, expect, it } from "vitest";

import {
  extractFormulaSegments,
  FORMULA_MAX_CANDIDATES,
  parseFormula,
} from "@/composables/useFormulaParse";
import { splitMathSegments, stripMathFillers } from "@/composables/formulaLang";

function renderable(tex: string): boolean {
  try {
    katex.renderToString(tex, { throwOnError: true, trust: false, strict: false });
    return true;
  } catch {
    return false;
  }
}

describe("微积分口述转写", () => {
  it("「sin(x)的不定积分」与「积分sin(x)」同候选", () => {
    const a = parseFormula("sin(x)的不定积分");
    const b = parseFormula("积分sin(x)dx"); // V3.5.0 口述的积分一律补全 dx，否则无法判定
    expect(a.length).toBeGreaterThan(0);
    expect(a[0]).toBe(b[0]);
    expect(a[0]).toContain("\\int");
    expect(a[0]).toContain("\\sin");
  });

  it("「从0到1的定积分x平方」→ 带上下限的积分", () => {
    const out = parseFormula("从0到1的定积分x平方");
    expect(out.length).toBeGreaterThan(0);
    expect(out[0]).toBe("\\int_{0}^{1} x^{2}");
  });

  it("「积分从0到π」与「上限π下限0的积分」同上下限", () => {
    const a = parseFormula("积分从0到π sin(x)dx");
    const b = parseFormula("上限π下限0的积分sin(x)dx");
    expect(a.length).toBeGreaterThan(0);
    expect(a[0]).toBe(b[0]);
    expect(a[0]).toContain("\\int_{0}^{\\pi}");
  });

  it("「y对x的导数」「dz/dt」→ 分式导数", () => {
    expect(parseFormula("y对x的导数")).toEqual(["\\frac{\\mathrm{d}y}{\\mathrm{d}x}"]);
    expect(parseFormula("dz/dt")).toEqual(["\\frac{\\mathrm{d}z}{\\mathrm{d}t}"]);
  });

  it("「y对x的二阶导数」→ 二阶记号", () => {
    const out = parseFormula("y对x的二阶导数");
    expect(out[0]).toBe("\\frac{\\mathrm{d}^{2}y}{\\mathrm{d}x^{2}}");
  });

  it("「z对x的偏导数」「∂z/∂x」→ 偏导记号", () => {
    expect(parseFormula("z对x的偏导数")).toEqual(["\\frac{\\partial z}{\\partial x}"]);
    expect(parseFormula("∂z/∂x")).toEqual(["\\frac{\\partial z}{\\partial x}"]);
  });

  it("「y的微分」→ d y", () => {
    expect(parseFormula("y的微分")).toEqual(["\\mathrm{d}y"]);
  });

  it("「x趋于0时sin(x)/x的极限」→ 带趋向的极限", () => {
    const out = parseFormula("x趋于0时sin(x)/x的极限");
    expect(out.length).toBeGreaterThan(0);
    expect(out[0]).toContain("\\lim_{x \\to 0}");
    expect(out[0]).toContain("\\frac{\\sin\\left(x\\right)}{x}");
  });

  it("「从n=1到无穷的求和」→ 带上下限的求和", () => {
    const out = parseFormula("从n=1到无穷的求和1/n平方");
    expect(out.length).toBeGreaterThan(0);
    expect(out[0]).toContain("\\sum_{n=1}^{\\infty}");
  });
});

describe("函数记法与更多候选", () => {
  it("「Y=HT」同时给乘积读法与函数记法 Y=H(T)", () => {
    const out = parseFormula("Y=HT");
    expect(out).toContain("Y = H \\cdot T");
    expect(out).toContain("Y = H\\left(T\\right)");
    expect(out.length).toBeLessThanOrEqual(FORMULA_MAX_CANDIDATES);
  });

  it("「z=f(x,y)」多实参函数调用不被逗号截断", () => {
    const out = parseFormula("z=f(x,y)");
    expect(out[0]).toBe("z = f\\left(x, y\\right)");
  });

  it("「h(t)」显式括号 → 函数调用", () => {
    expect(parseFormula("h(t)")).toEqual(["h\\left(t\\right)"]);
  });

  it("反三角/双曲/余切全函数族可转写", () => {
    expect(parseFormula("反正弦x")[0]).toBe("\\arcsin\\left(x\\right)");
    expect(parseFormula("双曲正弦x")[0]).toBe("\\sinh\\left(x\\right)");
    expect(parseFormula("余切x")[0]).toBe("\\cot\\left(x\\right)");
  });

  it("n次根号/绝对值/阶乘/组合/对数底", () => {
    expect(parseFormula("三次根号下x")[0]).toBe("\\sqrt[3]{x}");
    expect(parseFormula("x的绝对值")[0]).toBe("\\left|x\\right|");
    expect(parseFormula("n的阶乘")[0]).toBe("n!");
    expect(parseFormula("C(5,2)")[0]).toBe("\\binom{5}{2}");
    expect(parseFormula("以2为底x的对数")[0]).toBe("\\log_2\\left(x\\right)");
  });

  it("撇号导数 f'(x)", () => {
    expect(parseFormula("f'(x)")[0]).toBe("f^{\\prime}\\left(x\\right)");
  });
});

describe("填充词过滤与长文本分段", () => {
  it("stripMathFillers 剥引导词但保留数学术语", () => {
    expect(stripMathFillers("设函数z=f(x,y)")).toBe("z=f(x,y)");
    expect(stripMathFillers("求dz/dt")).toBe("dz/dt");
    expect(stripMathFillers("当t=π/2时的值")).toBe("t=π/2");
    expect(stripMathFillers("求和")).toBe("求和");
    expect(stripMathFillers("求导")).toBe("求导");
  });

  it("整句推理提取可转写段（用户图1原句）", () => {
    const raw = "设函数z=f(x,y)，其中x=tcost，y=sint，求dz/dt，当t=π/2时的值";
    const segs = extractFormulaSegments(raw);
    const texts = segs.map((s) => s.text);
    expect(texts).toContain("z=f(x,y)");
    expect(texts).toContain("x=tcost");
    expect(texts).toContain("y=sint");
    expect(texts).toContain("dz/dt");
    expect(texts).toContain("t=π/2");
    // 原文索引可回查。
    for (const s of segs) {
      expect(raw.slice(s.start, s.end)).toBe(s.text);
      expect(s.candidates.length).toBeGreaterThan(0);
      expect(s.kind).toBe("math");
    }
  });

  it("splitMathSegments 不拆散括号内的逗号", () => {
    const segs = splitMathSegments("f(x,y)=x+y");
    expect(segs.map((s) => s.text)).toEqual(["f(x,y)=x+y"]);
  });

  it("V2.2.0（需求⑩）：「解得」整体剥离/切分，绝不残留单字「得」并入公式", () => {
    expect(stripMathFillers("解得x=2")).toBe("x=2");
    expect(stripMathFillers("解得 x=2")).toBe("x=2");
    // 段间连接词：「解得」切开，前后各成一段，「得」不进任何公式段。
    const segs = splitMathSegments("由题意x+1=3解得x=2");
    const texts = segs.map((s) => s.text);
    expect(texts).toContain("x=2");
    expect(texts.some((t) => t.includes("得"))).toBe(false);
    // 整句提取同样干净。
    const extracted = extractFormulaSegments("两边平方解得x=2").map((s) => s.text);
    expect(extracted).toContain("x=2");
    expect(extracted.some((t) => t.includes("得"))).toBe(false);
  });

  it("无数学含义的纯文字段被丢弃", () => {
    const segs = extractFormulaSegments("综上所述，由题意可得结论成立");
    expect(segs).toEqual([]);
  });

  it("化学段与数学段混排时各自标类", () => {
    const segs = extractFormulaSegments("硫酸铜溶于水，其中x=2");
    const chem = segs.find((s) => s.text.includes("硫酸铜"));
    const math = segs.find((s) => s.text === "x=2");
    expect(chem?.kind).toBe("chem");
    expect(math?.kind).toBe("math");
  });
});

describe("转写质量门禁", () => {
  const inputs = [
    "从0到1的定积分x平方",
    "y对x的二阶导数",
    "x趋于0时sin(x)/x的极限",
    "从n=1到无穷的求和1/n平方",
    "Y=HT",
    "z=f(x,y)",
    "三次根号下x",
    "x的绝对值",
    "C(5,2)",
    "以2为底x的对数",
    "设函数z=f(x,y)，其中x=tcost，y=sint，求dz/dt，当t=π/2时的值",
  ];

  it("全部候选 KaTeX 可渲染、无重复、≤8", () => {
    for (const input of inputs) {
      const out = parseFormula(input);
      expect(new Set(out).size).toBe(out.length);
      expect(out.length).toBeLessThanOrEqual(FORMULA_MAX_CANDIDATES);
      for (const tex of out) expect(renderable(tex)).toBe(true);
    }
  });

  it("同一输入永远同一候选序列（确定性）", () => {
    for (const input of inputs) {
      expect(parseFormula(input)).toEqual(parseFormula(input));
    }
  });

  it("认不出的输入返回空数组，绝不抛异常", () => {
    expect(parseFormula("今天天气不错")).toEqual([]);
    expect(parseFormula("")).toEqual([]);
  });
});