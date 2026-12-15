/**
 * V2.0.5 LatexStepEditor 长文本分段高亮测试。
 *
 * 钉住 typecheck 看不见的接线：
 * * 整句推理 → 提取可转写段并渲染高亮块（数学/化学分类）；
 * * 点击高亮块 → 候选框切换为该段候选；再点一次取消；
 * * 选中高亮块后点候选 → 只替换该段原文，其余文字保留；
 * * 无数学含义的纯文字不出现高亮块；disabled 不渲染。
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

async function typeAndSettle(wrapper: ReturnType<typeof mount>, text: string): Promise<void> {
  await wrapper.find('[data-test="solve-latex-input"]').setValue(text);
  await wrapper.setProps({ modelValue: text });
  vi.advanceTimersByTime(160);
  await wrapper.vm.$nextTick();
}

describe("LatexStepEditor：可转写段高亮与分段切换", () => {
  it("整句推理出现多个高亮块，化学段带 chem 标记", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    await typeAndSettle(wrapper, "设硫酸铜的摩尔质量为M，则x平方加y平方等于r平方");
    const row = wrapper.find('[data-test="solve-formula-segments"]');
    expect(row.exists()).toBe(true);
    const chips = row.findAll("button");
    expect(chips.length).toBeGreaterThanOrEqual(2);
    expect(chips.some((c) => c.classes().includes("solve-editor__seg--chem"))).toBe(true);
    wrapper.unmount();
  });

  it("点击高亮块切换候选，点候选只替换该段原文", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    const sentence = "由题意可得硫酸铜，其中x平方加1等于2";
    await typeAndSettle(wrapper, sentence);
    const chips = wrapper.findAll('[data-test="solve-formula-segments"] button');
    expect(chips.length).toBeGreaterThanOrEqual(2);
    // 选中化学段（硫酸铜）。
    const chemIdx = chips.findIndex((c) => c.text().includes("硫酸铜"));
    expect(chemIdx).toBeGreaterThanOrEqual(0);
    await chips[chemIdx]!.trigger("click");
    const box = wrapper.find('[data-test="formula-suggest"]');
    expect(box.exists()).toBe(true);
    await wrapper.find('[data-test="formula-suggest-item-0"]').trigger("click");
    const emitted = wrapper.emitted("update:modelValue");
    expect(emitted).toBeTruthy();
    const next = emitted!.at(-1)![0] as string;
    // 只替换了「硫酸铜」段：其余推理文字原样保留，且不再含中文校名。
    expect(next).toContain("由题意可得");
    expect(next).toContain("，其中x平方加1等于2");
    expect(next).not.toContain("硫酸铜");
    expect(next).toContain("CuSO");
    wrapper.unmount();
  });

  it("再点同一高亮块取消选中，回到整串候选", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    await typeAndSettle(wrapper, "设x平方加1等于2，则y等于3");
    const chip = wrapper.find('[data-test="solve-formula-seg-0"]');
    expect(chip.exists()).toBe(true);
    await chip.trigger("click");
    expect(chip.classes()).toContain("solve-editor__seg--active");
    await chip.trigger("click");
    expect(chip.classes()).not.toContain("solve-editor__seg--active");
    wrapper.unmount();
  });

  it("无数学含义的纯文字不出现高亮块；disabled 不渲染", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    await typeAndSettle(wrapper, "综上所述，由题意可得结论成立");
    expect(wrapper.find('[data-test="solve-formula-segments"]').exists()).toBe(false);
    wrapper.unmount();
    const disabled = mount(LatexStepEditor, {
      props: { modelValue: "设x平方加1等于2，则y等于3", disabled: true },
    });
    vi.advanceTimersByTime(160);
    await disabled.vm.$nextTick();
    expect(disabled.find('[data-test="solve-formula-segments"]').exists()).toBe(false);
    disabled.unmount();
  });
});

describe("V2.1.1 LatexStepEditor：撤销/恢复与新符号面板", () => {
  async function flushRaf(wrapper: ReturnType<typeof mount>): Promise<void> {
    vi.advanceTimersByTime(50);
    await wrapper.vm.$nextTick();
  }

  it("工具栏有撤销/恢复按钮，初始禁用；输入后撤销可用", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    const undoBtn = wrapper.find('[data-test="solve-undo"]');
    const redoBtn = wrapper.find('[data-test="solve-redo"]');
    expect(undoBtn.exists()).toBe(true);
    expect(redoBtn.exists()).toBe(true);
    expect(undoBtn.attributes("disabled")).toBeDefined();
    expect(redoBtn.attributes("disabled")).toBeDefined();
    await typeAndSettle(wrapper, "x+1");
    expect(wrapper.find('[data-test="solve-undo"]').attributes("disabled")).toBeUndefined();
    wrapper.unmount();
  });

  it("手动输入后点撤销回到上一值，点恢复回到新值", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "a" } });
    await typeAndSettle(wrapper, "a+b");
    await wrapper.find('[data-test="solve-undo"]').trigger("click");
    expect(wrapper.emitted("update:modelValue")!.at(-1)).toEqual(["a"]);
    await wrapper.setProps({ modelValue: "a" });
    await wrapper.find('[data-test="solve-redo"]').trigger("click");
    expect(wrapper.emitted("update:modelValue")!.at(-1)).toEqual(["a+b"]);
    wrapper.unmount();
  });

  it("ctrl+z / ctrl+y 与按钮同效", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "a" } });
    await typeAndSettle(wrapper, "a+b");
    const input = wrapper.find('[data-test="solve-latex-input"]');
    await input.trigger("keydown", { key: "z", ctrlKey: true });
    expect(wrapper.emitted("update:modelValue")!.at(-1)).toEqual(["a"]);
    await wrapper.setProps({ modelValue: "a" });
    await input.trigger("keydown", { key: "y", ctrlKey: true });
    expect(wrapper.emitted("update:modelValue")!.at(-1)).toEqual(["a+b"]);
    wrapper.unmount();
  });

  it("符号面板插入后可撤销；候选点选后可撤销", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "x" } });
    await wrapper.find('[data-test="solve-symbol-toggle"]').trigger("click");
    await wrapper.find('[data-test="solve-set-∈"]').trigger("click");
    const afterInsert = wrapper.emitted("update:modelValue")!.at(-1)![0] as string;
    expect(afterInsert).toContain("\\in");
    await wrapper.setProps({ modelValue: afterInsert });
    await flushRaf(wrapper);
    await wrapper.find('[data-test="solve-undo"]').trigger("click");
    expect(wrapper.emitted("update:modelValue")!.at(-1)).toEqual(["x"]);
    wrapper.unmount();
  });

  it("新面板分组齐全：集合/逻辑/导数/区间/希腊/单质", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "" } });
    await wrapper.find('[data-test="solve-symbol-toggle"]').trigger("click");
    for (const test of [
      "solve-set-panel",
      "solve-logic-panel",
      "solve-deriv-panel",
      "solve-interval-panel",
      "solve-greek-panel",
      "solve-element-panel",
    ]) {
      expect(wrapper.find(`[data-test="${test}"]`).exists(), test).toBe(true);
    }
    // 集合组含 ∪∩⊆⊂∅∈∉∀∃。
    const setLabels = wrapper.find('[data-test="solve-set-panel"]').findAll("button").map((b) => b.text());
    for (const s of ["∪", "∩", "⊆", "⊂", "∅", "∈", "∉", "∀", "∃"]) {
      expect(setLabels).toContain(s);
    }
    // 希腊组全 24 小写 + 常用大写。
    const greekLabels = wrapper.find('[data-test="solve-greek-panel"]').findAll("button").map((b) => b.text());
    expect(greekLabels.length).toBeGreaterThanOrEqual(35);
    for (const s of ["α", "ω", "Δ", "Ω"]) expect(greekLabels).toContain(s);
    // 单质按钮插入元素符号。
    await wrapper.find('[data-test="solve-element-S"]').trigger("click");
    expect(wrapper.emitted("update:modelValue")!.at(-1)).toEqual(["S"]);
    wrapper.unmount();
  });

  it("既有 fracSkeleton 与符号模块退格行为不被撤销功能破坏", async () => {
    const wrapper = mount(LatexStepEditor, { props: { modelValue: "a" } });
    const input = wrapper.find('[data-test="solve-latex-input"]');
    const el = input.element as HTMLTextAreaElement;
    el.setSelectionRange(1, 1);
    await input.trigger("keydown", { key: "/" });
    expect(wrapper.emitted("update:modelValue")!.at(-1)).toEqual(["\\frac{a}{}"]);
    await wrapper.setProps({ modelValue: "\\frac{a}{}" });
    await flushRaf(wrapper);
    await input.trigger("keydown", { key: "Enter" });
    expect(wrapper.emitted("update:modelValue")!.at(-1)).toEqual(["a"]);
    wrapper.unmount();
  });
});