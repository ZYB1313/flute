/**
 * V2.0.1 LatexStepEditor × FormulaSuggest 装配测试。
 *
 * 钉住 typecheck 看不见的接线：
 * * 口述输入 → 拉出框实时列候选（KaTeX 渲染，trust:false）；
 * * 点选候选填入编辑器（update:modelValue）；
 * * 键盘 ↑↓ + Enter 选择；无候选时框不渲染；
 * * 既有符号面板与实时预览保留。
 */

import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import LatexStepEditor from "@/components/solve/LatexStepEditor.vue";

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

/** 输入口述串并推进 debounce，让候选落地（受控组件：回写 modelValue）。 */
async function typeAndSettle(
  wrapper: ReturnType<typeof mount>,
  text: string,
): Promise<void> {
  await wrapper.find('[data-test="solve-latex-input"]').setValue(text);
  await wrapper.setProps({ modelValue: text });
  vi.advanceTimersByTime(120);
  await wrapper.vm.$nextTick();
}

describe("LatexStepEditor：口述公式候选拉出框", () => {
  it("口述输入出现候选框，KaTeX 渲染；无候选时不显示", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    expect(wrapper.find('[data-test="formula-suggest"]').exists()).toBe(false);
    await typeAndSettle(wrapper, "括号a方加5减b立方除以3");
    const box = wrapper.find('[data-test="formula-suggest"]');
    expect(box.exists()).toBe(true);
    const items = box.findAll('[role="option"]');
    expect(items.length).toBeGreaterThanOrEqual(3);
    // V2.0.5：候选上限提到 8（函数记法/乘积等歧义给足猜测）。
    expect(items.length).toBeLessThanOrEqual(8);
    expect(items[0]!.element.querySelector(".katex")).not.toBeNull();
    // 认不出的输入：框收起。
    await typeAndSettle(wrapper, "今天天气不错");
    expect(wrapper.find('[data-test="formula-suggest"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("点选候选填入编辑器（update:modelValue 为 LaTeX）", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    await typeAndSettle(wrapper, "括号a方加5减b立方除以3");
    await wrapper.find('[data-test="formula-suggest-item-0"]').trigger("click");
    const emitted = wrapper.emitted("update:modelValue");
    expect(emitted).toBeTruthy();
    expect(emitted!.at(-1)).toEqual(["\\frac{a^{2} + 5 - b^{3}}{3}"]);
    wrapper.unmount();
  });

  it("键盘 ↓↓ + Enter 选中第二候选", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    await typeAndSettle(wrapper, "括号a方加5减b立方除以3");
    const input = wrapper.find('[data-test="solve-latex-input"]');
    await input.trigger("keydown", { key: "ArrowDown" });
    await input.trigger("keydown", { key: "ArrowDown" });
    const active = wrapper.find(".formula-suggest__item--active");
    expect(active.exists()).toBe(true);
    expect(active.attributes("data-test")).toBe("formula-suggest-item-1");
    await input.trigger("keydown", { key: "Enter" });
    const emitted = wrapper.emitted("update:modelValue");
    expect(emitted!.at(-1)).toEqual(["\\left(a^{2} + 5 - \\frac{b^{3}}{3}\\right)"]);
    wrapper.unmount();
  });

  it("既有符号面板与实时预览保留", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "x^2" } });
    expect(wrapper.find('[data-test="solve-latex-preview"]').exists()).toBe(true);
    expect(
      wrapper.find('[data-test="solve-latex-preview"]').element.querySelector(".katex"),
    ).not.toBeNull();
    await wrapper.find('[data-test="solve-symbol-toggle"]').trigger("click");
    expect(wrapper.find('[data-test="solve-symbol-panel"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("disabled 时不显示候选框", async () => {
    const wrapper = mount(LatexStepEditor, {
      props: { modelValue: "括号a方加5减b立方除以3", disabled: true },
    });
    vi.advanceTimersByTime(120);
    await wrapper.vm.$nextTick();
    expect(wrapper.find('[data-test="formula-suggest"]').exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("LatexStepEditor：「/」快捷分数后悔药与化学快捷入口", () => {
  /** 推进挂起的 requestAnimationFrame（fake timers 下与定时器同队列）。 */
  async function flushRaf(wrapper: ReturnType<typeof mount>): Promise<void> {
    vi.advanceTimersByTime(50);
    await wrapper.vm.$nextTick();
  }

  it("空分母骨架 + 回车（无候选选中）→ 完整删除骨架恢复原文本", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "a" } });
    const input = wrapper.find('[data-test="solve-latex-input"]');
    const el = input.element as HTMLTextAreaElement;
    el.setSelectionRange(1, 1);
    await input.trigger("keydown", { key: "/" });
    expect(wrapper.emitted("update:modelValue")!.at(-1)).toEqual(["\\frac{a}{}"]);
    await wrapper.setProps({ modelValue: "\\frac{a}{}" });
    await flushRaf(wrapper);
    // 光标停在空分母位：回车不是提交半成品，而是整体撤销。
    await input.trigger("keydown", { key: "Enter" });
    expect(wrapper.emitted("update:modelValue")!.at(-1)).toEqual(["a"]);
    wrapper.unmount();
  });

  it("分母已有内容时回车不撤销（保持既有语义，不 emit 整体替换）", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "a" } });
    const input = wrapper.find('[data-test="solve-latex-input"]');
    const el = input.element as HTMLTextAreaElement;
    el.setSelectionRange(1, 1);
    await input.trigger("keydown", { key: "/" });
    await wrapper.setProps({ modelValue: "\\frac{a}{}" });
    await flushRaf(wrapper);
    // 学生写入分母 b：值变化后骨架失效。
    await input.setValue("\\frac{a}{b}");
    await wrapper.setProps({ modelValue: "\\frac{a}{b}" });
    vi.advanceTimersByTime(120);
    await wrapper.vm.$nextTick();
    const before = wrapper.emitted("update:modelValue")!.length;
    await input.trigger("keydown", { key: "Enter" });
    const after = wrapper.emitted("update:modelValue")!;
    // 回车没有触发「恢复原文本」的整体替换。
    expect(after.length === before || after.at(-1)![0] !== "a").toBe(true);
    wrapper.unmount();
  });

  it("符号面板含化学分组：% / ↑ / ↓ / 反应箭头 / 条件", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    await wrapper.find('[data-test="solve-symbol-toggle"]').trigger("click");
    const chem = wrapper.find('[data-test="solve-chem-panel"]');
    expect(chem.exists()).toBe(true);
    const labels = chem.findAll("button").map((b) => b.text());
    expect(labels).toContain("%");
    expect(labels).toContain("↑");
    expect(labels).toContain("↓");
    expect(labels).toContain("点燃");
    expect(labels).toContain("加热");
    expect(labels).toContain("催化剂");
    await wrapper.find('[data-test="solve-chem-%"]').trigger("click");
    expect(wrapper.emitted("update:modelValue")!.at(-1)).toEqual(["\\%"]);
    wrapper.unmount();
  });
});