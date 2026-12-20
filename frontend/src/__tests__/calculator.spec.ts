// @vitest-environment jsdom
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import ScientificCalculator from "@/components/common/ScientificCalculator.vue";
import {
  CalculatorError,
  calculate,
  evaluateExpression,
  formatCalculatorResult,
} from "@/utils/calculator";

describe("科学计算器表达式求值", () => {
  it("四则、括号、隐式乘法、幂与百分比按优先级计算", () => {
    expect(evaluateExpression("1+2×3")).toBe(7);
    expect(evaluateExpression("(1+2)×3")).toBe(9);
    expect(evaluateExpression("2−3−4")).toBe(-5);
    expect(evaluateExpression("2(3+4)")).toBe(14);
    expect(evaluateExpression("2^3^2")).toBe(512);
    expect(evaluateExpression("−2^2")).toBe(-4);
    expect(evaluateExpression("50%")).toBe(0.5);
    expect(evaluateExpression("5!")).toBe(120);
    expect(evaluateExpression("2π")).toBeCloseTo(Math.PI * 2, 10);
  });

  it("科学函数遵守 DEG / RAD 模式", () => {
    expect(evaluateExpression("sin(30)", "deg")).toBeCloseTo(0.5, 10);
    expect(evaluateExpression("cos(60)", "deg")).toBeCloseTo(0.5, 10);
    expect(evaluateExpression("sin(π÷2)", "rad")).toBeCloseTo(1, 10);
    expect(evaluateExpression("asin(1)", "deg")).toBeCloseTo(90, 10);
    expect(evaluateExpression("ln(e)")).toBeCloseTo(1, 10);
    expect(evaluateExpression("log(1000)")).toBeCloseTo(3, 10);
    expect(evaluateExpression("√(9)")).toBe(3);
    expect(evaluateExpression("abs(−3)")).toBe(3);
  });

  it("除以零、非法阶乘、域外输入和残缺表达式给出中文错误", () => {
    expect(() => evaluateExpression("1÷0")).toThrow("不能除以 0");
    expect(() => evaluateExpression("(−1)!")).toThrow(CalculatorError);
    expect(() => evaluateExpression("asin(2)")).toThrow("-1 到 1");
    expect(() => evaluateExpression("ln(0)")).toThrow("正数");
    expect(() => evaluateExpression("2+")).toThrow("不完整");
    expect(() => evaluateExpression("")).toThrow("请先输入");
    expect(() => evaluateExpression("2^2000")).toThrow("超出可计算范围");
  });

  it("结果去掉浮点噪声且不制造超长尾数", () => {
    expect(formatCalculatorResult(0.1 + 0.2)).toBe("0.3");
    expect(formatCalculatorResult(1 / 3)).toBe("0.333333333333");
    expect(formatCalculatorResult(1e21)).toBe("1e+21");
    expect(calculate("1+2×3")).toEqual({ ok: true, value: 7, display: "7" });
    expect(calculate("1÷0").ok).toBe(false);
  });
});

describe("ScientificCalculator 组件", () => {
  beforeEach(() => {
    vi.stubGlobal("matchMedia", () => ({
      matches: false,
      media: "",
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: () => true,
      onchange: null,
    }));
    setActivePinia(createPinia());
  });
  afterEach(() => vi.unstubAllGlobals());

  async function openCalculator() {
    const wrapper = mount(ScientificCalculator, {
      attachTo: document.body,
      global: { stubs: { Teleport: true } },
    });
    await wrapper.find('[data-test="calc-trigger"]').trigger("click");
    await nextTick();
    return wrapper;
  }

  function key(wrapper: Awaited<ReturnType<typeof openCalculator>>, label: string) {
    return wrapper.find(`[data-key="${label}"]`);
  }

  it("普通模式计算 1+2×3，结果出现后继续运算沿用上次结果", async () => {
    const wrapper = await openCalculator();
    expect(wrapper.find('[data-test="calculator"]').exists()).toBe(true);
    for (const label of ["1", "+", "2", "×", "3", "="]) {
      await key(wrapper, label).trigger("click");
    }
    expect(wrapper.find('[data-test="calc-result"]').text()).toBe("7");
    await key(wrapper, "+").trigger("click");
    await key(wrapper, "1").trigger("click");
    await key(wrapper, "=").trigger("click");
    expect(wrapper.find('[data-test="calc-result"]').text()).toBe("8");
    wrapper.unmount();
  });

  it("切换到科学模式可用三角函数、括号并在 DEG/RAD 间切换", async () => {
    const wrapper = await openCalculator();
    await wrapper.find('[data-test="calc-mode-scientific"]').trigger("click");
    expect(wrapper.find('[data-test="calc-scientific-keys"]').exists()).toBe(true);
    for (const label of ["sin", "3", "0", ")", "="]) {
      await key(wrapper, label).trigger("click");
    }
    expect(wrapper.find('[data-test="calc-result"]').text()).toBe("0.5");
    await key(wrapper, "C").trigger("click");
    await key(wrapper, "DEG").trigger("click");
    expect(key(wrapper, "RAD").exists()).toBe(true);
    wrapper.unmount();
  });

  it("错误显示在屏幕上且清除后恢复", async () => {
    const wrapper = await openCalculator();
    await key(wrapper, "1").trigger("click");
    await key(wrapper, "÷").trigger("click");
    await key(wrapper, "0").trigger("click");
    await key(wrapper, "=").trigger("click");
    expect(wrapper.find('[data-test="calc-result"]').text()).toContain("不能除以 0");
    await key(wrapper, "C").trigger("click");
    expect(wrapper.find('[data-test="calc-result"]').text()).toBe("");
    wrapper.unmount();
  });

  it("不调用全局 eval 或 Function", async () => {
    const source = await import("@/utils/calculator.ts?raw");
    expect(source.default).not.toMatch(/\beval\s*\(|new\s+Function/);
  });
});
