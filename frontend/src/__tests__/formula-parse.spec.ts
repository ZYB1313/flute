/**
 * V2.0.1 自然语言公式解析器（useFormulaParse）单测。
 *
 * 钉住的核心契约：
 * * 歧义候选顺序：括号语义读法优先（「括号a方加5减b立方除以3」第一候选
 *   必须是整括号除以 3），其余读法依次给出，≤5 个；
 * * 化学式（H2SO4 / Ca(OH)2）数字转下标，不被当乘法；
 * * 失败兜底：认不出的输入返回空数组，绝不抛异常；
 * * debounce ≤120ms、零网络：useFormulaParse 不发任何请求；
 * * 候选可被 KaTeX renderToString 渲染（trust:false）。
 */

import katex from "katex";
import { describe, expect, it, vi } from "vitest";
import { effectScope, ref, nextTick } from "vue";

import {
  FORMULA_DEBOUNCE_MS,
  FORMULA_MAX_CANDIDATES,
  parseFormula,
  useFormulaParse,
} from "@/composables/useFormulaParse";

describe("parseFormula：歧义候选与顺序", () => {
  it("「括号a方加5减b立方除以3」：括号语义优先，多候选 ≤5", () => {
    const out = parseFormula("括号a方加5减b立方除以3");
    expect(out.length).toBeGreaterThanOrEqual(3);
    expect(out.length).toBeLessThanOrEqual(FORMULA_MAX_CANDIDATES);
    // 第一候选：整个括号除以 3。
    expect(out[0]).toBe("\\frac{a^{2} + 5 - b^{3}}{3}");
    // 字面读法（除法只管最后一项）也在候选里。
    expect(out).toContain("\\left(a^{2} + 5 - \\frac{b^{3}}{3}\\right)");
    // 提前闭括号读法：(a^2+5) - b^3/3。
    expect(out).toContain("\\left(a^{2} + 5\\right) - \\frac{b^{3}}{3}");
    // 平铺读法兜底。
    expect(out).toContain("a^{2} + 5 - \\frac{b^{3}}{3}");
    // 无重复候选。
    expect(new Set(out).size).toBe(out.length);
  });

  it("显式括号无歧义：单候选", () => {
    expect(parseFormula("(a^2+5-b^3)/3")).toEqual(["\\frac{a^{2} + 5 - b^{3}}{3}"]);
  });

  it("「根号x加1」给两种辖域读法，根号整体优先", () => {
    const out = parseFormula("根号x加1");
    expect(out[0]).toBe("\\sqrt{x + 1}");
    expect(out).toContain("\\sqrt{x} + 1");
  });

  it("同一输入永远同一候选序列（确定性）", () => {
    const a = parseFormula("括号x加y除以2");
    const b = parseFormula("括号x加y除以2");
    expect(a).toEqual(b);
    expect(a[0]).toBe("\\frac{x + y}{2}");
  });
});

describe("parseFormula：化学式下标", () => {
  it("H2SO4 → 数字下标，不当乘法", () => {
    expect(parseFormula("H2SO4")).toEqual(["H_{2}SO_{4}"]);
  });

  it("Ca(OH)2 → 括号后计数下标", () => {
    expect(parseFormula("Ca(OH)2")).toEqual(["Ca\\left(OH\\right)_{2}"]);
  });

  it("CO2 / NaCl 类：有计数才走化学式，纯元素缩写不误伤", () => {
    expect(parseFormula("CO2")).toEqual(["CO_{2}"]);
    // NaCl 无计数：不是化学式读法，按数学乘积解析（不崩即可）。
    expect(() => parseFormula("NaCl")).not.toThrow();
  });
});

describe("parseFormula：记号覆盖", () => {
  it("a分之b → 分数（分子分母方向正确）", () => {
    expect(parseFormula("a分之b")).toEqual(["\\frac{b}{a}"]);
    expect(parseFormula("3分之x加1")).toEqual(["\\frac{x}{3} + 1"]);
  });

  it("平方/立方/N次方", () => {
    expect(parseFormula("x平方加y立方")).toEqual(["x^{2} + y^{3}"]);
    expect(parseFormula("x的3次方")).toEqual(["x^{3}"]);
    expect(parseFormula("2的10次幂")).toEqual(["2^{10}"]);
  });

  it("三角/对数函数", () => {
    expect(parseFormula("sin x 加 cos x")).toEqual([
      "\\sin\\left(x\\right) + \\cos\\left(x\\right)",
    ]);
    expect(parseFormula("ln x")).toEqual(["\\ln\\left(x\\right)"]);
  });

  it("pi/π 与希腊字母", () => {
    expect(parseFormula("pi r平方")).toEqual(["\\pi \\cdot r^{2}"]);
    expect(parseFormula("π")).toEqual(["\\pi"]);
    expect(parseFormula("阿尔法加贝塔")).toEqual(["\\alpha + \\beta"]);
    expect(parseFormula("西塔")).toEqual(["\\theta"]);
  });

  it("下标 a_n 与多字符下标", () => {
    expect(parseFormula("a_n 加 a_1")).toEqual(["a_n + a_1"]);
    expect(parseFormula("a下标max")).toEqual(["a_{max}"]);
  });

  it("等于/不等号", () => {
    expect(parseFormula("x大于等于0")).toEqual(["x \\geq 0"]);
    expect(parseFormula("a不等于b")).toEqual(["a \\neq b"]);
    expect(parseFormula("x等于1")).toEqual(["x = 1"]);
  });

  it("无穷/积分/求和简单式", () => {
    expect(parseFormula("x趋于无穷")).toEqual(["x \\to \\infty"]);
    expect(parseFormula("积分x")).toEqual(["\\int x"]);
    expect(parseFormula("求和n")).toEqual(["\\sum n"]);
  });

  it("已是 LaTeX 的输入原样透传（符号面板混写不破坏）", () => {
    expect(parseFormula("\\frac{1}{2}")).toEqual(["\\frac{1}{2}"]);
    expect(parseFormula("x^2+1")).toEqual(["x^{2} + 1"]);
  });
});

describe("parseFormula：失败兜底", () => {
  it("认不出的中文返回空数组，不抛异常", () => {
    expect(parseFormula("今天天气不错")).toEqual([]);
    expect(parseFormula("")).toEqual([]);
    expect(parseFormula("   ")).toEqual([]);
  });

  it("畸形输入不抛异常（兜底为空或候选）", () => {
    for (const bad of ["括号(", "((((", "分之", "^^^", "√", "1++2", "\\frac{}"]) {
      expect(() => parseFormula(bad)).not.toThrow();
    }
  });

  it("所有产出的候选都能被 KaTeX 渲染（trust:false 不抛）", () => {
    const inputs = [
      "括号a方加5减b立方除以3",
      "H2SO4",
      "Ca(OH)2",
      "根号x加1",
      "a分之b",
      "sin x 加 cos x",
      "x等于负b加根号b方减4ac除以2a",
      "阿尔法加贝塔",
      "积分x",
      "求和n",
    ];
    for (const input of inputs) {
      for (const tex of parseFormula(input)) {
        expect(() =>
          katex.renderToString(tex, { throwOnError: true, trust: false }),
        ).not.toThrow();
      }
    }
  });
});

describe("useFormulaParse：debounce 与零网络", () => {
  it("debounce ≤120ms；输入变化后候选落地", async () => {
    vi.useFakeTimers();
    try {
      const scope = effectScope();
      const source = ref("");
      let candidates!: ReturnType<typeof useFormulaParse>["candidates"];
      scope.run(() => {
        candidates = useFormulaParse(source).candidates;
      });
      source.value = "x平方";
      await nextTick();
      // debounce 未到：候选还没落地。
      expect(candidates.value).toEqual([]);
      vi.advanceTimersByTime(FORMULA_DEBOUNCE_MS);
      expect(candidates.value).toEqual(["x^{2}"]);
      // 连续输入只触发最后一次解析（trailing debounce）。
      source.value = "y平方";
      await nextTick();
      source.value = "y立方";
      await nextTick();
      vi.advanceTimersByTime(FORMULA_DEBOUNCE_MS);
      expect(candidates.value).toEqual(["y^{3}"]);
      // 清空输入立即清候选。
      source.value = "";
      await nextTick();
      expect(candidates.value).toEqual([]);
      scope.stop();
    } finally {
      vi.useRealTimers();
    }
  });

  it("零网络：解析全程不触碰 fetch/XHR", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    parseFormula("括号a方加5减b立方除以3");
    parseFormula("H2SO4");
    parseFormula("根号x加1");
    expect(fetchSpy).not.toHaveBeenCalled();
    fetchSpy.mockRestore();
  });
});