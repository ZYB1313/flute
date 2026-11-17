/**
 * 欢迎界面的呈现约束（站主第三次调整后的形态）。
 *
 * 要守住的性质：
 * 1. 两句话**都**用笔画描边动画（StrokeText）呈现，而不是第二行淡入的普通文字。
 *    第二行在第一行写完后才挂载（串行叙事），所以测试要推进动画时序再断言。
 * 2. 第二行文案是站主改定的「Flute，探索AI时代新的学习」，旧长句不再出现
 *    （长句在窄屏一行放不下）。
 * 3. 字号比上一版（88）小，保证窄屏不溢出。
 */
import { createPinia, setActivePinia } from "pinia";
import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import StrokeText from "@/components/common/StrokeText.vue";
import WelcomeOverlay from "@/components/common/WelcomeOverlay.vue";

describe("欢迎界面呈现", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.useFakeTimers();
    // jsdom 自带一个恒返回 0 的 getBBox（自有属性，遮蔽原型补丁），
    // 用 defineProperty 强制覆盖，让描边组件测出非零字形盒。
    Object.defineProperty(SVGElement.prototype, "getBBox", {
      configurable: true,
      writable: true,
      value: () => ({ x: 0, y: -60, width: 600, height: 80 }),
    });
    // jsdom 也没有 Web Animations API；补一个最小桩（浏览器原生提供）。
    (Element.prototype as unknown as { animate?: () => { cancel: () => void } }).animate =
      () => ({ cancel: () => undefined });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  /** 推进到第一行写完、第二行挂载之后。 */
  async function mountAfterFirstLine() {
    const wrapper = mount(WelcomeOverlay, { attachTo: document.body });
    // jsdom 的 getBBox 恒返回 0（原型补丁无效），直接在实例上覆盖，
    // 并推进一个宏任务让描边组件的 fonts.ready 重测生效。
    for (const t of wrapper.element.querySelectorAll("text")) {
      (t as unknown as { getBBox: () => object }).getBBox = () => ({
        x: 0,
        y: -60,
        width: 600,
        height: 80,
      });
    }
    await vi.advanceTimersByTimeAsync(100);
    // 第一行总时长约 5.5s（描边+错峰+填充），留余量推到 8s。
    await vi.advanceTimersByTimeAsync(8000);
    await flushPromises();
    return wrapper;
  }

  it("两句话都以笔画动画呈现", async () => {
    const wrapper = await mountAfterFirstLine();
    const strokes = wrapper.findAllComponents(StrokeText);
    expect(strokes.length).toBe(2);
    wrapper.unmount();
  });

  it("第二行使用站主改定的短文案", async () => {
    const wrapper = await mountAfterFirstLine();
    const texts = wrapper.findAllComponents(StrokeText).map((s) => s.props("text"));
    expect(texts).toContain("欢迎来到Flute，");
    expect(texts).toContain("Flute，探索AI时代新的学习");
    expect(wrapper.text()).not.toContain("我们一起探索");
    wrapper.unmount();
  });

  it("字号比上一版小", async () => {
    const wrapper = await mountAfterFirstLine();
    for (const s of wrapper.findAllComponents(StrokeText)) {
      expect(Number(s.props("fontSize"))).toBeLessThan(88);
    }
    wrapper.unmount();
  });
});
