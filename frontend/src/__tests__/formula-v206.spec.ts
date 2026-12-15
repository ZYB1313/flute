/**
 * V2.0.6 公式输入系统性修复回归测试。
 *
 * 钉住本批修复（用户截图证据 + 极端情景自测）：
 * * 10-Y÷4Y：除法×隐式乘积给多种辖域猜测，而不是只给「Y分之四再乘Y」；
 * * 字母/括号指数：「令a=h的t次幂」→ a = h^{t}；
 * * 动词前缀：「生成硫酸铜」给保留动词与纯化学式两种读法；
 * * 物种前缀物化术语：「碳的标准吉布斯自由能」含 \mathrm{C}；
 * * 混合 LaTeX+中文：\longrightarrow \xrightarrow{…} 混写不再红色报错；
 * * 符号面板模块退格整块删除；编辑过内部则回到逐字删除；
 * * 全部候选 KaTeX 可渲染（throwOnError:true, trust:false）。
 */

import katex from "katex";
import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import LatexStepEditor from "@/components/solve/LatexStepEditor.vue";
import { FORMULA_MAX_CANDIDATES, parseFormula } from "@/composables/useFormulaParse";

function renderable(tex: string): boolean {
  try {
    katex.renderToString(tex, { throwOnError: true, trust: false, strict: false });
    return true;
  } catch {
    return false;
  }
}

describe("V2.0.6 除法×隐式乘积全辖域歧义", () => {
  it("10-Y÷4Y：至少四种合理读法，字面读法仍在首位", () => {
    const out = parseFormula("10-Y÷4Y");
    expect(out.length).toBeGreaterThanOrEqual(4);
    expect(out.length).toBeLessThanOrEqual(FORMULA_MAX_CANDIDATES);
    // 字面读法：10 - (Y/4)·Y（除法只管 Y，再隐式乘 Y）。
    expect(out[0]).toBe("10 - \\frac{Y}{4} \\cdot Y");
    // 分母吃整条隐式乘积链：10 - Y/(4Y)。
    expect(out).toContain("10 - \\frac{Y}{4 \\cdot Y}");
    // 除法提升到整个和式：(10-Y)/(4Y)。
    expect(out).toContain("\\frac{10 - Y}{4 \\cdot Y}");
    // 分母只吃首因子、余因子外乘后再提升：(10-Y)/4·Y。
    expect(out).toContain("\\frac{10 - Y}{4} \\cdot Y");
    expect(new Set(out).size).toBe(out.length);
    for (const tex of out) expect(renderable(tex)).toBe(true);
  });

  it("数字×字母链才造辖域歧义；显式乘号不造歧义", () => {
    // a÷bc：bc 连写按 (b·c) 整体做分母的字面读法优先，同时给拆链读法。
    const out = parseFormula("a÷2b");
    expect(out).toContain("\\frac{a}{2 \\cdot b}");
    expect(out).toContain("\\frac{a}{2} \\cdot b");
    // 显式 × 不是隐式乘积链：只给字面读法（无额外辖域候选）。
    const explicit = parseFormula("a÷b×c");
    expect(explicit[0]).toBe("\\frac{a}{b} \\cdot c");
  });

  it("口述「除以」同等待遇：10减Y除以4Y 也给多候选", () => {
    const out = parseFormula("10减Y除以4Y");
    expect(out).toContain("\\frac{10 - Y}{4 \\cdot Y}");
    expect(out).toContain("10 - \\frac{Y}{4 \\cdot Y}");
  });
});

describe("V2.0.6 字母/括号指数与动词前缀", () => {
  it("「令a=h的t次幂」→ a = h^{t}（填充词剥掉、字母指数转写）", () => {
    const out = parseFormula("令a=h的t次幂");
    expect(out[0]).toBe("a = h^{t}");
    expect(parseFormula("h的t次幂")).toEqual(["h^{t}"]);
    expect(parseFormula("2的(n+1)次幂")).toEqual(["2^{n + 1}"]);
    // 数字指数旧契约不变。
    expect(parseFormula("x的3次方")).toEqual(["x^{3}"]);
  });

  it("「生成硫酸铜」：保留动词读法 + 纯化学式读法", () => {
    const out = parseFormula("生成硫酸铜");
    expect(out[0]).toBe("\\text{生成}CuSO_{4}");
    expect(out).toContain("CuSO_{4}");
    for (const tex of out) expect(renderable(tex)).toBe(true);
    // 纯化学名契约不变。
    expect(parseFormula("硫酸铜")).toEqual(["CuSO_{4}"]);
  });

  it("「碳的标准吉布斯自由能」→ 物种符号入候选", () => {
    const out = parseFormula("碳的标准吉布斯自由能");
    expect(out.length).toBeGreaterThan(0);
    expect(out[0]).toContain("\\mathrm{C}");
    expect(out[0]).toContain("\\Delta_{r}G_{m}^{\\ominus}");
    for (const tex of out) expect(renderable(tex)).toBe(true);
  });
});

describe("V2.0.6 混合 LaTeX+中文净化", () => {
  it("符号面板箭头 + 中文混写：单候选透传且可渲染", () => {
    const mixed = "碳的标准吉布斯自由能\\longrightarrow \\xrightarrow{\\text{催化剂}}";
    const out = parseFormula(mixed);
    expect(out.length).toBe(1);
    expect(out[0]).toContain("\\text{碳的标准吉布斯自由能}");
    expect(out[0]).toContain("\\xrightarrow{\\text{催化剂}}");
    expect(renderable(out[0]!)).toBe(true);
  });

  it("纯中文口述仍走解析；认不出的纯中文不抛异常", () => {
    expect(parseFormula("x平方加1")).toEqual(["x^{2} + 1"]);
    expect(() => parseFormula("今天天气不错")).not.toThrow();
  });
});

describe("V2.0.6 符号模块退格整块删除", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  async function insertSymbol(
    wrapper: ReturnType<typeof mount>,
    selector: string,
  ): Promise<string> {
    await wrapper.find('[data-test="solve-symbol-toggle"]').trigger("click");
    await wrapper.find(selector).trigger("click");
    const emitted = wrapper.emitted("update:modelValue");
    expect(emitted).toBeTruthy();
    const next = emitted!.at(-1)![0] as string;
    await wrapper.setProps({ modelValue: next });
    return next;
  }

  it("插入反应箭头后退格 → 整块删除，不留半截命令", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "x+1" } });
    const next = await insertSymbol(wrapper, '[data-test="solve-chem-反应→"]');
    expect(next).toBe("x+1\\longrightarrow ");
    const ta = wrapper.find('[data-test="solve-latex-input"]').element as HTMLTextAreaElement;
    ta.setSelectionRange(next.length, next.length);
    await wrapper.find('[data-test="solve-latex-input"]').trigger("keydown", { key: "Backspace" });
    const emitted = wrapper.emitted("update:modelValue");
    expect(emitted!.at(-1)![0]).toBe("x+1");
    wrapper.unmount();
  });

  it("插入分数骨架后退格 → 整个 \\frac{}{} 消失", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    const next = await insertSymbol(wrapper, ".solve-editor__symbol");
    expect(next).toBe("\\frac{}{}");
    const ta = wrapper.find('[data-test="solve-latex-input"]').element as HTMLTextAreaElement;
    ta.setSelectionRange(next.length, next.length);
    await wrapper.find('[data-test="solve-latex-input"]').trigger("keydown", { key: "Backspace" });
    expect(wrapper.emitted("update:modelValue")!.at(-1)![0]).toBe("");
    wrapper.unmount();
  });

  it("编辑过模块内部后再退格 → 回到逐字删除，不误整删", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    await insertSymbol(wrapper, ".solve-editor__symbol");
    // 学生在分子位填了数字（手动输入 → 模块登记作废）。
    await wrapper.find('[data-test="solve-latex-input"]').setValue("\\frac{1}{}");
    await wrapper.setProps({ modelValue: "\\frac{1}{}" });
    const ta = wrapper.find('[data-test="solve-latex-input"]').element as HTMLTextAreaElement;
    ta.setSelectionRange("\\frac{1}{}".length, "\\frac{1}{}".length);
    await wrapper.find('[data-test="solve-latex-input"]').trigger("keydown", { key: "Backspace" });
    // 未拦截整删：最后一次 update 仍是手动输入那次（退格交给浏览器默认逐字删除）。
    const emitted = wrapper.emitted("update:modelValue")!;
    expect(emitted.at(-1)![0]).toBe("\\frac{1}{}");
    wrapper.unmount();
  });
});
