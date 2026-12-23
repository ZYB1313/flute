/** V3.5.0 点选编辑组件：选中、边改边生效、撤销、删除与外部改动。 */
import { mount, type VueWrapper } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import LatexStepEditor from "@/components/solve/LatexStepEditor.vue";
import TapFormulaEditor from "@/components/solve/TapFormulaEditor.vue";

function editor(modelValue: string): VueWrapper {
  const wrapper: VueWrapper = mount(TapFormulaEditor, {
    props: {
      modelValue,
      "onUpdate:modelValue": (v: string) => wrapper.setProps({ modelValue: v }),
    },
  });
  return wrapper;
}
/** happy-dom 没有布局，键盘触发的 click（detail=0）走元素本身。 */
async function tap(w: VueWrapper, text: string): Promise<void> {
  const hit = w.findAll('[data-test="tap-stage"] [data-n]')
    .filter((e) => e.text() === text && !e.find("[data-n]").exists())
    // 编号按源码顺序递增；KaTeX 的 DOM 里分母排在分子前。
    .sort((a, b) => Number(a.attributes("data-n")) - Number(b.attributes("data-n")))[0]!;
  await hit.trigger("click");
}
const value = (w: VueWrapper): unknown => (w.props() as { modelValue: string }).modelValue;
const input = (w: VueWrapper) => w.find('[data-test="tap-input"]');

describe("TapFormulaEditor", () => {
  it("点分子 → 改分子 → 边打边生效，写到一半保持原样", async () => {
    const w = editor("y=\\frac{x+1}{x-1}");
    await tap(w, "x");
    expect(w.find('[data-test="tap-label"]').text()).toContain("分子");
    await input(w).setValue("2x");
    expect(value(w)).toBe("y=\\frac{2x}{x-1}");
    await input(w).setValue("2x^");
    expect(value(w)).toBe("y=\\frac{x+1}{x-1}");
    expect(w.find('[data-test="tap-incomplete"]').exists()).toBe(true);
    await input(w).setValue("2x^3");
    expect(value(w)).toBe("y=\\frac{2x^3}{x-1}");
  });

  it("可以用中文说要改成什么", async () => {
    const w = editor("\\frac{1}{y}");
    await tap(w, "1");
    await input(w).setValue("x平方加1");
    expect(String(value(w)).replace(/\s/g, "")).toBe("\\frac{x^{2}+1}{y}");
  });

  it("变号、上下颠倒、删指数", async () => {
    const w = editor("\\frac{a+b}{c}");
    await tap(w, "a");
    await w.find('[data-test="tap-sign"]').trigger("click");
    expect(value(w)).toBe("\\frac{-\\left(a+b\\right)}{c}");
    await w.find('[data-test="tap-sign"]').trigger("click");
    expect(value(w)).toBe("\\frac{a+b}{c}");
    await w.find('[data-test="tap-wider"]').trigger("click");
    await w.find('[data-test="tap-swap"]').trigger("click");
    expect(value(w)).toBe("\\frac{c}{a+b}");

    for (const [source, hit, out] of [["x^{2}+1", "2", "x+1"], ["x^2+1", "2", "x+1"], ["a_{n}^{2}", "n", "a^{2}"]] as const) {
      const p = editor(source);
      await tap(p, hit);
      await p.find('[data-test="tap-remove"]').trigger("click");
      expect(value(p)).toBe(out);
    }
  });

  it("撤销逐次回退；AI 填写等外部改动会清空选择与历史", async () => {
    const w = editor("x+1");
    await tap(w, "1");
    await input(w).setValue("2");
    await w.find('[data-test="tap-done"]').trigger("click");
    await tap(w, "x");
    await input(w).setValue("y");
    await w.find('[data-test="tap-undo"]').trigger("click");
    expect(value(w)).toBe("x+2");
    await w.find('[data-test="tap-undo"]').trigger("click");
    expect(value(w)).toBe("x+1");
    await tap(w, "x");
    await w.setProps({ modelValue: "z" });
    expect(w.find('[data-test="tap-panel"]').exists()).toBe(false);
  });

  it("锁定时不可选；写不成式子的内容不渲染", async () => {
    const w = editor("x");
    await w.setProps({ disabled: true });
    await tap(w, "x");
    expect(w.find('[data-test="tap-panel"]').exists()).toBe(false);
    expect(editor("\\frac{1}{").find('[data-test="tap-formula"]').exists()).toBe(false);
  });
});

describe("整行输入：「/」快捷分数", () => {
  async function slash(source: string, caret = source.length): Promise<unknown> {
    const w: VueWrapper = mount(LatexStepEditor, {
      props: { modelValue: source, "onUpdate:modelValue": (v: string) => w.setProps({ modelValue: v }) },
    });
    const el = w.find("textarea").element as HTMLTextAreaElement;
    el.setSelectionRange(caret, caret);
    await w.find("textarea").trigger("keydown", { key: "/" });
    return value(w);
  }
  it.each([
    ["(x+1)", "\\frac{x+1}{}"],
    ["2(x+1)", "\\frac{2(x+1)}{}"],
    ["1+f(x)", "1+\\frac{f(x)}{}"],
    ["x^2", "\\frac{x^2}{}"],
    ["y=\\pi", "y=\\frac{\\pi}{}"],
  ])("%s 后按 / → %s", async (source, out) => {
    expect(await slash(source)).toBe(out);
  });
  it("光标后面的内容留在分数外", async () => {
    expect(await slash("a+b", 1)).toBe("\\frac{a}{}+b");
  });
});
