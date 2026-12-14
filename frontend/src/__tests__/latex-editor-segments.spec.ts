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