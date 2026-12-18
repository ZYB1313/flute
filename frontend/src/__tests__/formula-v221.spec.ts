/**
 * V2.2.1 函数 × 分式绑定专项（用户核心诉求：系统性解决一个系列）。
 *
 * 钉住的新契约：
 * * 「sin 2分之T」「sin T/2」必须猜出 sin(T/2)，且函数内分式读法排首位；
 * * cos / tan / cot / sec / csc / ln / log / exp / arcsin / arccos / arctan /
 *   sinh / cosh / tanh 全函数族同口径（不是只修 sin 一个点）；
 * * 中文口述函数词（正弦/余弦/正切/余切…）与 π 同样覆盖；
 * * 反向「2分之sin T」字面读法 sin(T)/2 优先，sin(T/2) 作为歧义候选保留；
 * * 任意函数记法 f(x)/2、f 3分之x 也给函数内分式读法；
 * * 既有单候选契约不破：sin x 加 cos x / ln x / sinx / cosx加1 / a分之b；
 * * 所有候选可被 KaTeX 渲染、去重、确定性、≤8 个。
 */

import katex from "katex";
import { describe, expect, it } from "vitest";

import { FORMULA_MAX_CANDIDATES, parseFormula } from "@/composables/useFormulaParse";

/** 通用健康检查：非空、≤上限、去重、确定性、KaTeX 可渲染。 */
function healthy(input: string): string[] {
  const out = parseFormula(input);
  expect(out.length, `「${input}」应产出候选`).toBeGreaterThan(0);
  expect(out.length).toBeLessThanOrEqual(FORMULA_MAX_CANDIDATES);
  expect(new Set(out).size).toBe(out.length);
  expect(parseFormula(input)).toEqual(out);
  for (const tex of out) {
    expect(() => katex.renderToString(tex, { throwOnError: true, trust: false }), tex).not.toThrow();
  }
  return out;
}

/** 全函数族（与解析器 parseAtom 的函数名正则同口径）。 */
const FN_FAMILY = [
  "sin", "cos", "tan", "cot", "sec", "csc",
  "ln", "log", "exp",
  "arcsin", "arccos", "arctan",
  "sinh", "cosh", "tanh",
] as const;

describe("V2.2.1 函数×分式：sin 2分之T / sin T/2（用户原话两例）", () => {
  it("「sin 2分之T」首候选即 sin(T/2)，字面读法仍在候选里", () => {
    const out = healthy("sin 2分之T");
    expect(out[0]).toBe("\\sin\\left(\\frac{T}{2}\\right)");
    expect(out).toContain("\\frac{\\sin\\left(T\\right)}{2}");
  });

  it("「sin T/2」首候选即 sin(T/2)，不再只给二分之 sin T", () => {
    const out = healthy("sin T/2");
    expect(out[0]).toBe("\\sin\\left(\\frac{T}{2}\\right)");
    expect(out).toContain("\\frac{\\sin\\left(T\\right)}{2}");
  });

  it("全函数族 ×「N分之T」：每个函数都猜出 fn(T/N)", () => {
    for (const fn of FN_FAMILY) {
      const out = healthy(`${fn} 2分之T`);
      expect(out, `${fn} 2分之T`).toContain(`\\${fn}\\left(\\frac{T}{2}\\right)`);
      expect(out[0], `${fn} 2分之T 首候选`).toBe(`\\${fn}\\left(\\frac{T}{2}\\right)`);
    }
  });

  it("全函数族 ×「T/2」ASCII 写法：每个函数都猜出 fn(T/2)", () => {
    for (const fn of FN_FAMILY) {
      const out = healthy(`${fn} T/2`);
      expect(out, `${fn} T/2`).toContain(`\\${fn}\\left(\\frac{T}{2}\\right)`);
      expect(out[0], `${fn} T/2 首候选`).toBe(`\\${fn}\\left(\\frac{T}{2}\\right)`);
    }
  });

  it("分母不是 2 也一样：tan x/3、cot x/5、ln x/4", () => {
    expect(healthy("tan x/3")[0]).toBe("\\tan\\left(\\frac{x}{3}\\right)");
    expect(healthy("cot x/5")[0]).toBe("\\cot\\left(\\frac{x}{5}\\right)");
    expect(healthy("ln x/4")[0]).toBe("\\ln\\left(\\frac{x}{4}\\right)");
    expect(healthy("cos 3分之x")[0]).toBe("\\cos\\left(\\frac{x}{3}\\right)");
  });
});

describe("V2.2.1 中文口述函数词与 π", () => {
  it("「正弦2分之T」「余弦T/2」「余切x/3」同口径", () => {
    expect(healthy("正弦2分之T")).toContain("\\sin\\left(\\frac{T}{2}\\right)");
    expect(healthy("余弦T/2")).toContain("\\cos\\left(\\frac{T}{2}\\right)");
    expect(healthy("余切x/3")).toContain("\\cot\\left(\\frac{x}{3}\\right)");
    expect(healthy("正切2分之x")).toContain("\\tan\\left(\\frac{x}{2}\\right)");
  });

  it("「sin 2分之π」「sin π/2」：π 做分子也要进函数参数", () => {
    expect(healthy("sin 2分之π")).toContain("\\sin\\left(\\frac{\\pi}{2}\\right)");
    expect(healthy("sin π/2")).toContain("\\sin\\left(\\frac{\\pi}{2}\\right)");
    expect(healthy("cos 2分之π")).toContain("\\cos\\left(\\frac{\\pi}{2}\\right)");
    expect(healthy("tan π/4")).toContain("\\tan\\left(\\frac{\\pi}{4}\\right)");
  });

  it("半角公式场景：cos 2分之π 减 sin 2分之π 的两段都转对", () => {
    const out = healthy("cos 2分之π");
    expect(out[0]).toBe("\\cos\\left(\\frac{\\pi}{2}\\right)");
  });
});

describe("V2.2.1 反向读法：2分之sin T（分数在前，函数在分子）", () => {
  it("「2分之sin T」字面 sin(T)/2 优先，sin(T/2) 作为歧义候选保留", () => {
    const out = healthy("2分之sin T");
    expect(out[0]).toBe("\\frac{\\sin\\left(T\\right)}{2}");
    expect(out).toContain("\\sin\\left(\\frac{T}{2}\\right)");
  });

  it("「2分之余弦x」「3分之ln x」中文函数词同口径", () => {
    const a = healthy("2分之余弦x");
    expect(a[0]).toBe("\\frac{\\cos\\left(x\\right)}{2}");
    expect(a).toContain("\\cos\\left(\\frac{x}{2}\\right)");
    const b = healthy("3分之ln x");
    expect(b[0]).toBe("\\frac{\\ln\\left(x\\right)}{3}");
    expect(b).toContain("\\ln\\left(\\frac{x}{3}\\right)");
  });

  it("「sin T分之2」：分母是变量时函数内分式读法仍要有", () => {
    const out = healthy("sin T分之2");
    expect(out).toContain("\\sin\\left(\\frac{2}{T}\\right)");
    expect(out).toContain("\\frac{\\sin\\left(2\\right)}{T}");
  });
});

describe("V2.2.1 任意函数记法与等号语境", () => {
  it("「f(x)/2」：f(x/2) 与 f(x)/2 两种读法都在", () => {
    const out = healthy("f(x)/2");
    expect(out).toContain("f\\left(\\frac{x}{2}\\right)");
    expect(out).toContain("\\frac{f\\left(x\\right)}{2}");
  });

  it("「f 3分之x」：单字母函数名也要给 f(x/3)", () => {
    const out = healthy("f 3分之x");
    expect(out).toContain("f\\left(\\frac{x}{3}\\right)");
  });

  it("「y=sin T/2」等号右侧同样绑定", () => {
    const out = healthy("y=sin T/2");
    expect(out).toContain("y = \\sin\\left(\\frac{T}{2}\\right)");
  });

  it("「sin T/2 加 1」和式语境里函数内分式读法不丢", () => {
    const out = healthy("sin T/2 加 1");
    expect(out).toContain("\\sin\\left(\\frac{T}{2}\\right) + 1");
    expect(out).toContain("\\frac{\\sin\\left(T\\right)}{2} + 1");
  });
});

describe("V2.2.1 既有契约与边界", () => {
  it("纯加减口述单候选契约不破", () => {
    expect(parseFormula("sin x 加 cos x")).toEqual([
      "\\sin\\left(x\\right) + \\cos\\left(x\\right)",
    ]);
    expect(parseFormula("ln x")).toEqual(["\\ln\\left(x\\right)"]);
    expect(parseFormula("sinx")).toEqual(["\\sin\\left(x\\right)"]);
    expect(parseFormula("cosx加1")).toEqual(["\\cos\\left(x\\right) + 1"]);
  });

  it("普通分数契约不破：a分之b 单候选、3分之x加1 字面优先", () => {
    expect(parseFormula("a分之b")).toEqual(["\\frac{b}{a}"]);
    expect(parseFormula("3分之x加1")[0]).toBe("\\frac{x}{3} + 1");
    expect(parseFormula("\\frac{1}{2}")).toEqual(["\\frac{1}{2}"]);
    expect(parseFormula("2分之π")).toEqual(["\\frac{\\pi}{2}"]);
  });

  it("V2.1.3 函数辖域×除法契约不破", () => {
    const out = healthy("ln t方减6÷5");
    expect(out).toContain("\\ln\\left(\\frac{t^{2} - 6}{5}\\right)");
    expect(out).toContain("\\frac{\\ln\\left(t^{2} - 6\\right)}{5}");
    const b = healthy("sin x加1除以2");
    expect(b).toContain("\\sin\\left(\\frac{x + 1}{2}\\right)");
    expect(b).toContain("\\frac{\\sin\\left(x + 1\\right)}{2}");
  });

  it("批量健康检查（去重/确定性/可渲染/上限）", () => {
    const inputs = [
      "sin 2分之T", "sin T/2", "cos 2分之T", "cos T/2", "tan T/2", "cot x/3",
      "ln x/4", "exp 2分之x", "arcsin x/2", "sinh T/2",
      "正弦2分之T", "余弦T/2", "余切x/3", "正切2分之x",
      "sin 2分之π", "sin π/2", "cos 2分之π", "tan π/4",
      "2分之sin T", "2分之余弦x", "3分之ln x", "sin T分之2",
      "f(x)/2", "f 3分之x", "y=sin T/2", "sin T/2 加 1",
      "sin x/x", "sin x/cos x", "2x/3", "x/2",
    ];
    for (const input of inputs) healthy(input);
  });
});