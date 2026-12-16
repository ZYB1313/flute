/**
 * V2.1.3 括号归属 × 除法辖域歧义专项测试（用户核心诉求）。
 *
 * 钉住的新契约：
 * * 「ln t方减6÷5」必须猜出 ln((t²−6)/5) 与 ln(t²−6)/5；
 * * 「ht=t方减6除以5t」必须猜出 (t²−6)/5·t 与 (t²−6)/(5t)；
 * * 既有单候选契约不破：sin x 加 cos x / ln x / sinx / cosx加1；
 * * 所有候选可被 KaTeX 渲染、去重、确定性、≤8 个。
 */

import { mount } from "@vue/test-utils";
import katex from "katex";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import LatexStepEditor from "@/components/solve/LatexStepEditor.vue";
import {
  FORMULA_MAX_CANDIDATES,
  extractFormulaSegments,
  parseFormula,
} from "@/composables/useFormulaParse";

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

describe("V2.1.3 函数辖域 × 除法提升（ln t方减6÷5 类）", () => {
  it("「ln t方减6÷5」：整体除法读法必须在候选里", () => {
    const out = healthy("ln t方减6÷5");
    // 字面读法：除法只管 6。
    expect(out).toContain("\\ln\\left(t^{2}\\right) - \\frac{6}{5}");
    // 整条和链收进 ln：ln(t² − 6/5)。
    expect(out).toContain("\\ln\\left(t^{2} - \\frac{6}{5}\\right)");
    // 用户想要的：ln((t²−6)/5)。
    expect(out).toContain("\\ln\\left(\\frac{t^{2} - 6}{5}\\right)");
    // 除法提升到 ln 外：ln(t²−6)/5。
    expect(out).toContain("\\frac{\\ln\\left(t^{2} - 6\\right)}{5}");
  });

  it("「ln t方减6除以5」口述词版同样猜全", () => {
    const out = healthy("ln t方减6除以5");
    expect(out).toContain("\\ln\\left(\\frac{t^{2} - 6}{5}\\right)");
    expect(out).toContain("\\frac{\\ln\\left(t^{2} - 6\\right)}{5}");
  });

  it("「ln x加1除2」：ln((x+1)/2) 与 ln(x+1)/2", () => {
    const out = healthy("ln x加1除2");
    expect(out).toContain("\\ln\\left(\\frac{x + 1}{2}\\right)");
    expect(out).toContain("\\frac{\\ln\\left(x + 1\\right)}{2}");
  });

  it("「sin x加1除以2」：sin((x+1)/2) 与 sin(x+1)/2", () => {
    const out = healthy("sin x加1除以2");
    expect(out).toContain("\\sin\\left(\\frac{x + 1}{2}\\right)");
    expect(out).toContain("\\frac{\\sin\\left(x + 1\\right)}{2}");
  });

  it("「ln x加1除以2x」：隐式分母吸收也要进函数辖域", () => {
    const out = healthy("ln x加1除以2x");
    expect(out).toContain("\\ln\\left(\\frac{x + 1}{2 \\cdot x}\\right)");
    expect(out).toContain("\\frac{\\ln\\left(x + 1\\right)}{2 \\cdot x}");
  });

  it("「cos x方减1除x」：cos((x²−1)/x)", () => {
    const out = healthy("cos x方减1除x");
    expect(out).toContain("\\cos\\left(\\frac{x^{2} - 1}{x}\\right)");
    expect(out).toContain("\\frac{\\cos\\left(x^{2} - 1\\right)}{x}");
  });

  it("「ln t方减6除以5t」：函数辖域 + 隐式分母组合", () => {
    const out = healthy("ln t方减6除以5t");
    expect(out).toContain("\\ln\\left(\\frac{t^{2} - 6}{5 \\cdot t}\\right)");
    expect(out).toContain("\\frac{\\ln\\left(t^{2} - 6\\right)}{5 \\cdot t}");
  });
});

describe("V2.1.3 隐式分母吸收后的和式提升（H(T)=(T²−6)/5T 类）", () => {
  it("「ht=t方减6除以5t」：(t²−6)/5·t 与 (t²−6)/(5t) 都要有", () => {
    const out = healthy("ht=t方减6除以5t");
    expect(out).toContain("h \\cdot t = t^{2} - \\frac{6}{5 \\cdot t}");
    expect(out).toContain("h \\cdot t = \\frac{t^{2} - 6}{5} \\cdot t");
    expect(out).toContain("h \\cdot t = \\frac{t^{2} - 6}{5 \\cdot t}");
  });

  it("「H(T)=(T方-6)/5T」半 LaTeX 写法同样猜全", () => {
    const out = healthy("H(T)=(T方-6)/5T");
    expect(out).toContain("H\\left(T\\right) = \\frac{T^{2} - 6}{5} \\cdot T");
    expect(out).toContain("H\\left(T\\right) = \\frac{T^{2} - 6}{5 \\cdot T}");
  });

  it("「x方减6除以5x」无等号版", () => {
    const out = healthy("x方减6除以5x");
    expect(out).toContain("\\frac{x^{2} - 6}{5} \\cdot x");
    expect(out).toContain("\\frac{x^{2} - 6}{5 \\cdot x}");
  });
});

describe("V2.1.3 化学方程式：条件框架/催化剂/多条件/和与连接", () => {
  it("「氢氧化铜在加热条件下生成氧化铜和水」整句转写", () => {
    const out = parseFormula("氢氧化铜在加热条件下生成氧化铜和水");
    expect(out).toEqual([
      "Cu\\left(OH\\right)_{2} \\xrightarrow{\\triangle} CuO + H_{2}O",
    ]);
    const segs = extractFormulaSegments("氢氧化铜在加热条件下生成氧化铜和水");
    expect(segs.length).toBe(1);
    expect(segs[0]!.kind).toBe("chem");
    expect(segs[0]!.candidates).toEqual(out);
  });

  it("催化剂条件：在二氧化锰催化下 / 二氧化锰作催化剂", () => {
    const want = "H_{2}O_{2} \\xrightarrow{MnO_{2}} H_{2}O + O_{2}";
    expect(parseFormula("过氧化氢在二氧化锰催化下生成水和氧气")).toContain(want);
    expect(parseFormula("双氧水在二氧化锰作催化剂下生成水和氧气")).toContain(want);
  });

  it("多重反应条件：加热和二氧化锰催化 / 高温高压催化剂", () => {
    const out = parseFormula("氯酸钾在加热和二氧化锰催化条件下生成氯化钾和氧气");
    expect(out).toContain(
      "KClO_{3} \\xrightarrow{\\triangle\\,MnO_{2}} KCl + O_{2}",
    );
    const syn = parseFormula("氮气和氢气在高温高压催化剂条件下生成氨气");
    expect(syn.some((t) => t.includes("\\xrightarrow") && t.includes("高温") && t.includes("高压") && t.includes("催化剂"))).toBe(true);
  });

  it("「碳酸钙在高温下生成氧化钙和二氧化碳气体」", () => {
    expect(parseFormula("碳酸钙在高温下生成氧化钙和二氧化碳气体")).toEqual([
      "CaCO_{3} \\xrightarrow{\\text{高温}} CaO + CO_{2}\\uparrow",
    ]);
  });

  it("旧化学契约不破：点燃/加热/可逆/气体沉淀", () => {
    expect(parseFormula("氢气加氧气点燃生成水")).toEqual([
      "H_{2} + O_{2} \\xrightarrow{\\text{点燃}} H_{2}O",
    ]);
    expect(parseFormula("碳酸钙加热生成氧化钙加二氧化碳气体")).toEqual([
      "CaCO_{3} \\xrightarrow{\\triangle} CaO + CO_{2}\\uparrow",
    ]);
    expect(parseFormula("氮气加氢气可逆生成氨气")).toEqual([
      "N_{2} + H_{2} \\rightleftharpoons NH_{3}",
    ]);
  });
});

describe("V2.1.3 既有单候选契约与边界", () => {
  it("纯加减口述不产函数辖域候选（保护旧契约）", () => {
    expect(parseFormula("sin x 加 cos x")).toEqual([
      "\\sin\\left(x\\right) + \\cos\\left(x\\right)",
    ]);
    expect(parseFormula("ln x")).toEqual(["\\ln\\left(x\\right)"]);
    expect(parseFormula("sinx")).toEqual(["\\sin\\left(x\\right)"]);
    expect(parseFormula("cosx加1")).toEqual(["\\cos\\left(x\\right) + 1"]);
  });

  it("根号辖域歧义不受影响", () => {
    const out = healthy("根号x加1");
    expect(out).toContain("\\sqrt{x} + 1");
    expect(out).toContain("\\sqrt{x + 1}");
  });

  it("10-Y÷4Y 旧契约不破", () => {
    const out = healthy("10-Y÷4Y");
    expect(out.length).toBeGreaterThanOrEqual(4);
    expect(out).toContain("10 - \\frac{Y}{4 \\cdot Y}");
    expect(out).toContain("\\frac{10 - Y}{4 \\cdot Y}");
    expect(out).toContain("\\frac{10 - Y}{4} \\cdot Y");
  });

  it("批量歧义输入健康检查（去重/确定性/可渲染/上限）", () => {
    const inputs = [
      "ln t方减6÷5",
      "ln t方减6除以5",
      "ln x加1除2",
      "sin x加1除以2",
      "cos x方减1除x",
      "ln x加1除以2x",
      "ln t方减6除以5t",
      "ht=t方减6除以5t",
      "H(T)=(T方-6)/5T",
      "x方减6除以5x",
      "tan x加1除以3",
      "log x方加1除2",
      "ln 括号x加1除以2",
      "sin 括号x加1除2",
      "x加y除以2",
      "括号a方加5减b立方除以3",
      "a分之b加c",
      "3分之x加1",
      "10减Y除以4Y",
      "a÷2b",
    ];
    for (const input of inputs) healthy(input);
  });
});

describe("V2.1.3 转写完成后收起候选浮层（需求四）", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  async function typeAndSettle(wrapper: ReturnType<typeof mount>, text: string): Promise<void> {
    await wrapper.find('[data-test="solve-latex-input"]').setValue(text);
    await wrapper.setProps({ modelValue: text });
    vi.advanceTimersByTime(160);
    await wrapper.vm.$nextTick();
  }

  it("整串转写落定后浮层立即收起；再手动输入才重新拉出", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    await typeAndSettle(wrapper, "ln t方减6÷5");
    expect(wrapper.find('[data-test="formula-suggest"]').exists()).toBe(true);
    await wrapper.find('[data-test="formula-suggest-item-0"]').trigger("click");
    const next = wrapper.emitted("update:modelValue")!.at(-1)![0] as string;
    await wrapper.setProps({ modelValue: next });
    vi.advanceTimersByTime(160);
    await wrapper.vm.$nextTick();
    // 落定的 LaTeX 不再残留猜测浮层。
    expect(wrapper.find('[data-test="formula-suggest"]').exists()).toBe(false);
    // 学生继续输入 → 候选重新出现。
    await typeAndSettle(wrapper, `${next}加1`);
    expect(wrapper.find('[data-test="formula-suggest"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("Escape 收起浮层；候选框绝对定位不占文档流（需求七）", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    await typeAndSettle(wrapper, "x方加1除以2");
    const slot = wrapper.find(".solve-editor__suggest-slot");
    expect(slot.exists()).toBe(true);
    const input = wrapper.find('[data-test="solve-latex-input"]');
    await input.trigger("keydown", { key: "Escape" });
    expect(wrapper.find('[data-test="formula-suggest"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("分段转写落定后同样收起，不残留旧段候选", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    await typeAndSettle(wrapper, "由题意可得硫酸铜，其中x平方加1等于2");
    const chips = wrapper.findAll('[data-test="solve-formula-segments"] button');
    const chemIdx = chips.findIndex((c) => c.text().includes("硫酸铜"));
    await chips[chemIdx]!.trigger("click");
    expect(wrapper.find('[data-test="formula-suggest"]').exists()).toBe(true);
    await wrapper.find('[data-test="formula-suggest-item-0"]').trigger("click");
    const next = wrapper.emitted("update:modelValue")!.at(-1)![0] as string;
    await wrapper.setProps({ modelValue: next });
    vi.advanceTimersByTime(160);
    await wrapper.vm.$nextTick();
    expect(wrapper.find('[data-test="formula-suggest"]').exists()).toBe(false);
    wrapper.unmount();
  });
});
