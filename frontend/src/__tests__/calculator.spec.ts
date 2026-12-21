// @vitest-environment jsdom
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import ScientificCalculator from "@/components/common/ScientificCalculator.vue";
import FloatingPanel from "@/components/pbl/FloatingPanel.vue";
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

  function dispatchKey(target: EventTarget, init: KeyboardEventInit): KeyboardEvent {
    const event = new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
    target.dispatchEvent(event);
    return event;
  }

  async function press(...keys: KeyboardEventInit[]): Promise<void> {
    for (const init of keys) {
      dispatchKey(document.body, init);
      await nextTick();
    }
  }

  function expressionText(wrapper: Awaited<ReturnType<typeof openCalculator>>): string {
    return wrapper.find('[data-test="calc-expression"]').text();
  }

  function resultText(wrapper: Awaited<ReturnType<typeof openCalculator>>): string {
    return wrapper.find('[data-test="calc-result"]').text();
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

  it("实体键盘复用输入语义：数字、运算符、括号、百分号、Enter、Backspace，结果后继续算", async () => {
    const wrapper = await openCalculator();
    await press(
      { key: "1" },
      { key: "+" },
      { key: "2" },
      { key: "*" },
      { key: "3" },
      { key: "Enter" },
    );
    expect(expressionText(wrapper)).toBe("1+2×3");
    expect(resultText(wrapper)).toBe("7");

    // 结果之后输入运算符沿用上次结果
    await press({ key: "*" }, { key: "2" }, { key: "Enter" });
    expect(expressionText(wrapper)).toBe("7×2");
    expect(resultText(wrapper)).toBe("14");

    // Backspace 复用 ⌫ 的退格语义
    await press({ key: "Backspace" }, { key: "Backspace" }, { key: "Backspace" });
    expect(expressionText(wrapper)).toBe("0");

    await press(
      { key: "(", code: "Digit9", shiftKey: true },
      { key: "2" },
      { key: "-" },
      { key: "1" },
      { key: ")", code: "Digit0", shiftKey: true },
      { key: "^" },
      { key: "2" },
      { key: "=" },
    );
    expect(expressionText(wrapper)).toBe("(2−1)^2");
    expect(resultText(wrapper)).toBe("1");

    await press({ key: "5" }, { key: "%" }, { key: "=" });
    expect(expressionText(wrapper)).toBe("5%");
    expect(resultText(wrapper)).toBe("0.05");
    wrapper.unmount();
  });

  it("小键盘按物理 code 映射，NumLock 关闭时也能输入", async () => {
    const wrapper = await openCalculator();
    await press(
      { key: "7", code: "Numpad7" },
      { key: "*", code: "NumpadMultiply" },
      { key: "8", code: "Numpad8" },
      { key: "Enter", code: "NumpadEnter" },
    );
    expect(expressionText(wrapper)).toBe("7×8");
    expect(resultText(wrapper)).toBe("56");

    await press(
      { key: "/", code: "NumpadDivide" },
      { key: "ArrowDown", code: "Numpad2" },
      { key: "Enter", code: "NumpadEnter" },
    );
    expect(expressionText(wrapper)).toBe("56÷2");
    expect(resultText(wrapper)).toBe("28");

    await press(
      { key: "Delete", code: "NumpadDecimal" },
      { key: "Clear", code: "Numpad5" },
      { key: "-", code: "NumpadSubtract" },
      { key: "2", code: "Numpad2" },
      { key: "=", code: "NumpadEqual" },
    );
    expect(expressionText(wrapper)).toBe(".5−2");
    expect(resultText(wrapper)).toBe("-1.5");
    wrapper.unmount();
  });

  it("裸 / 被消费为除号并阻止到达全局搜索监听", async () => {
    const wrapper = await openCalculator();
    const windowBubble = vi.fn();
    const documentBubble = vi.fn();
    window.addEventListener("keydown", windowBubble);
    document.addEventListener("keydown", documentBubble);
    try {
      const event = dispatchKey(document.body, { key: "/", code: "Slash" });
      await nextTick();
      expect(event.defaultPrevented).toBe(true);
      expect(expressionText(wrapper)).toBe("÷");
      expect(windowBubble).not.toHaveBeenCalled();
      expect(documentBubble).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener("keydown", windowBubble);
      document.removeEventListener("keydown", documentBubble);
    }
    wrapper.unmount();
  });

  it("焦点在输入控件、可编辑区域或滑杆时完全不接管按键", async () => {
    const wrapper = await openCalculator();
    const cases: Array<{ label: string; root: HTMLElement; target: HTMLElement }> = [];

    const input = document.createElement("input");
    input.type = "text";
    cases.push({ label: "input", root: input, target: input });

    const textarea = document.createElement("textarea");
    cases.push({ label: "textarea", root: textarea, target: textarea });

    const select = document.createElement("select");
    cases.push({ label: "select", root: select, target: select });

    const editable = document.createElement("div");
    editable.setAttribute("contenteditable", "true");
    editable.tabIndex = 0;
    const editableChild = document.createElement("span");
    editable.appendChild(editableChild);
    cases.push({ label: "contenteditable 子节点", root: editable, target: editableChild });

    const slider = document.createElement("div");
    slider.setAttribute("role", "slider");
    slider.tabIndex = 0;
    cases.push({ label: "role=slider", root: slider, target: slider });

    try {
      for (const { label, root, target } of cases) {
        document.body.appendChild(root);
        root.focus();
        for (const keyInit of [
          { key: "1" },
          { key: "/" },
          { key: "Enter" },
          { key: "Backspace" },
        ]) {
          const event = dispatchKey(target, keyInit);
          expect(event.defaultPrevented, `${label} + ${keyInit.key}`).toBe(false);
        }
        // Even an event dispatched at body must respect the still-focused editor.
        const bubbled = dispatchKey(document.body, { key: "1" });
        expect(bubbled.defaultPrevented, `${label} activeElement`).toBe(false);
        await nextTick();
        expect(expressionText(wrapper), label).toBe("0");
        root.remove();
      }

      // 控件移除并失焦后恢复接管
      (document.activeElement as HTMLElement | null)?.blur();
      await press({ key: "7" });
      expect(expressionText(wrapper)).toBe("7");
    } finally {
      for (const { root } of cases) root.remove();
    }
    wrapper.unmount();
  });

  it("aria-modal / dialog[open] 打开时不抢键，隐藏或关闭的模态不阻止", async () => {
    const wrapper = await openCalculator();
    try {
      const ariaModal = document.createElement("div");
      ariaModal.setAttribute("aria-modal", "true");
      ariaModal.setAttribute("role", "dialog");
      document.body.appendChild(ariaModal);
      expect(dispatchKey(document.body, { key: "1" }).defaultPrevented).toBe(false);
      await nextTick();
      expect(expressionText(wrapper)).toBe("0");
      ariaModal.remove();

      const openDialog = document.createElement("dialog");
      openDialog.setAttribute("open", "");
      document.body.appendChild(openDialog);
      expect(dispatchKey(document.body, { key: "2" }).defaultPrevented).toBe(false);
      await nextTick();
      expect(expressionText(wrapper)).toBe("0");
      openDialog.remove();

      // Closed native dialogs do not block the calculator.
      const closedDialog = document.createElement("dialog");
      document.body.appendChild(closedDialog);
      expect(dispatchKey(document.body, { key: "3" }).defaultPrevented).toBe(true);
      await nextTick();
      expect(expressionText(wrapper)).toBe("3");
      closedDialog.remove();

      // A hidden modal left in the DOM does not block either.
      const hiddenModal = document.createElement("div");
      hiddenModal.setAttribute("aria-modal", "true");
      hiddenModal.style.display = "none";
      document.body.appendChild(hiddenModal);
      expect(dispatchKey(document.body, { key: "4" }).defaultPrevented).toBe(true);
      await nextTick();
      expect(expressionText(wrapper)).toBe("34");
      hiddenModal.remove();
    } finally {
      document
        .querySelectorAll('[aria-modal="true"], dialog')
        .forEach((el) => el.remove());
    }
    wrapper.unmount();
  });

  it("Ctrl/Cmd/Alt、IME 组合与重复事件不误触", async () => {
    const wrapper = await openCalculator();
    for (const init of [
      { key: "1", ctrlKey: true },
      { key: "1", metaKey: true },
      { key: "1", altKey: true },
      { key: "k", ctrlKey: true },
    ]) {
      expect(dispatchKey(document.body, init).defaultPrevented).toBe(false);
    }

    const composing = dispatchKey(document.body, { key: "1", isComposing: true });
    expect(composing.defaultPrevented).toBe(false);
    const imeKey = dispatchKey(document.body, { key: "1", keyCode: 229 });
    expect(imeKey.defaultPrevented).toBe(false);
    await nextTick();
    expect(expressionText(wrapper)).toBe("0");

    // Repeats are swallowed (so Enter cannot click a focused button) but do not act.
    const repeated = dispatchKey(document.body, { key: "5", repeat: true });
    expect(repeated.defaultPrevented).toBe(true);
    await nextTick();
    expect(expressionText(wrapper)).toBe("0");

    await press({ key: "5" });
    expect(expressionText(wrapper)).toBe("5");
    wrapper.unmount();
  });

  it("Enter 只求值，不会同时激活当前聚焦的计算器按钮", async () => {
    const wrapper = await openCalculator();
    await press({ key: "6" }, { key: "+" }, { key: "1" });
    const seven = key(wrapper, "7");
    const clickSpy = vi.fn();
    seven.element.addEventListener("click", clickSpy);
    (seven.element as HTMLElement).focus();

    const enter = dispatchKey(seven.element, { key: "Enter" });
    await nextTick();
    expect(enter.defaultPrevented).toBe(true);
    expect(clickSpy).not.toHaveBeenCalled();
    expect(expressionText(wrapper)).toBe("6+1");
    expect(resultText(wrapper)).toBe("7");
    wrapper.unmount();
  });

  it("切换模式保留表达式、结果与 DOM 节点，面板宽度随模式变化", async () => {
    // Real Teleport here: VTU's Teleport stub re-creates stubbed slot elements
    // whenever the child re-renders, which would mask a real remount.
    const wrapper = mount(ScientificCalculator, { attachTo: document.body });
    const q = (selector: string) => document.querySelector(selector) as HTMLElement;
    const panel = () => q('[data-test="scientific-calculator"]');
    const expr = () => q('[data-test="calc-expression"]').textContent?.trim() ?? "";
    const res = () => q('[data-test="calc-result"]').textContent?.trim() ?? "";
    await wrapper.find('[data-test="calc-trigger"]').trigger("click");
    await nextTick();
    const root = q('[data-test="calculator"]');
    const expressionEl = q('[data-test="calc-expression"]');

    await press({ key: "2" }, { key: "^" }, { key: "5" }, { key: "Enter" });
    expect(expr()).toBe("2^5");
    expect(res()).toBe("32");
    expect(panel().getAttribute("style")).toContain("width: 400px");

    q('[data-test="calc-mode-scientific"]').click();
    await nextTick();
    expect(panel().getAttribute("style")).toContain("width: 680px");
    expect(panel().getAttribute("style")).toContain("transition");
    expect(q('[data-test="calculator"]')).toBe(root);
    expect(q('[data-test="calc-expression"]')).toBe(expressionEl);
    expect(expr()).toBe("2^5");
    expect(res()).toBe("32");
    const sciKeys = q('[data-test="calc-scientific-keys"]');
    expect(sciKeys.getAttribute("aria-hidden")).toBe("false");
    expect(sciKeys.hasAttribute("inert")).toBe(false);

    // 科学模式下实体键盘继续沿用上次结果
    await press({ key: "+" }, { key: "2" }, { key: "Enter" });
    expect(expr()).toBe("32+2");
    expect(res()).toBe("34");

    q('[data-test="calc-mode-basic"]').click();
    await nextTick();
    expect(q('[data-test="calculator"]')).toBe(root);
    expect(expr()).toBe("32+2");
    expect(res()).toBe("34");
    expect(panel().getAttribute("style")).toContain("width: 400px");
    expect(q('[data-test="calc-scientific-keys"]').getAttribute("aria-hidden")).toBe("true");
    expect(q('[data-test="calc-scientific-keys"]').hasAttribute("inert")).toBe(true);
    wrapper.unmount();
  });

  it("prefers-reduced-motion 时切换模式不添加宽度过渡", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query.includes("prefers-reduced-motion"),
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: () => true,
      onchange: null,
    }));
    const wrapper = await openCalculator();
    await wrapper.find('[data-test="calc-mode-scientific"]').trigger("click");
    await nextTick();
    const style = wrapper.find('[data-test="scientific-calculator"]').attributes("style") ?? "";
    expect(style).toContain("width: 680px");
    expect(style).not.toContain("transition");
    wrapper.unmount();
  });

  it("关闭与卸载后移除键盘监听，重新打开恢复；关闭后 / 不再被消费", async () => {
    const wrapper = await openCalculator();
    await press({ key: "4" });
    expect(expressionText(wrapper)).toBe("4");

    await wrapper.find('[data-test="scientific-calculator-close"]').trigger("click");
    await nextTick();
    expect(wrapper.find('[data-test="calculator"]').exists()).toBe(false);
    const afterClose = dispatchKey(document.body, { key: "/", code: "Slash" });
    expect(afterClose.defaultPrevented).toBe(false);

    await wrapper.find('[data-test="calc-trigger"]').trigger("click");
    await nextTick();
    const reopened = dispatchKey(document.body, { key: "5" });
    await nextTick();
    expect(reopened.defaultPrevented).toBe(true);
    expect(expressionText(wrapper)).toBe("45");

    wrapper.unmount();
    const afterUnmount = dispatchKey(document.body, { key: "/", code: "Slash" });
    expect(afterUnmount.defaultPrevented).toBe(false);
  });
});

describe("FloatingPanel 计算器变体", () => {
  beforeEach(() => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: false,
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: () => true,
      onchange: null,
    }));
  });
  afterEach(() => vi.unstubAllGlobals());

  async function mountPanel(variant: "default" | "calculator", width: number, testId: string) {
    const wrapper = mount(FloatingPanel, {
      attachTo: document.body,
      props: { open: true, title: "科学计算器", width, testId, variant },
      global: { stubs: { Teleport: true } },
    });
    await nextTick();
    await nextTick();
    return wrapper;
  }

  it("宽度变化后重新夹回视口并加过渡；默认变体行为不变", async () => {
    // jsdom the window is 1024px wide: 1024 - 400 - 24 = 600.
    const wrapper = await mountPanel("calculator", 400, "calc-panel");
    const panel = () => wrapper.find('[data-test="calc-panel"]');
    expect(panel().classes()).toContain("pbl-float--calculator");
    expect(panel().attributes("style")).toContain("left: 600px");
    expect(panel().attributes("style")).toContain("width: 400px");

    await wrapper.setProps({ width: 680 });
    await nextTick();
    await nextTick();
    const style = panel().attributes("style") ?? "";
    expect(style).toContain("width: 680px");
    // 1024 - 680 - 8 = 336: the widened panel is pulled back inside the viewport.
    expect(style).toContain("left: 336px");
    expect(style).toContain("transition");
    wrapper.unmount();

    const plain = await mountPanel("default", 400, "plain-panel");
    const plainPanel = plain.find('[data-test="plain-panel"]');
    expect(plainPanel.classes()).not.toContain("pbl-float--calculator");
    expect(plainPanel.attributes("data-variant")).toBe("default");
    expect(plainPanel.attributes("style")).toContain("left: 600px");
    expect(plainPanel.attributes("style")).not.toContain("transition");
    plain.unmount();
  });

  it("拖动期间去掉 left 过渡，松开后可正常移动", async () => {
    const wrapper = await mountPanel("calculator", 400, "calc-panel");
    await wrapper.setProps({ width: 680 });
    await nextTick();
    await nextTick();
    const panel = () => wrapper.find('[data-test="calc-panel"]');
    expect(panel().attributes("style")).toContain("transition");

    const head = wrapper.find(".pbl-float__head");
    head.element.dispatchEvent(
      new MouseEvent("pointerdown", {
        bubbles: true,
        cancelable: true,
        button: 0,
        clientX: 700,
        clientY: 120,
      }),
    );
    await nextTick();
    expect(panel().classes()).toContain("pbl-float--dragging");
    expect(panel().attributes("style")).not.toContain("transition");

    window.dispatchEvent(
      new MouseEvent("pointermove", { bubbles: true, clientX: 500, clientY: 150 }),
    );
    await nextTick();
    expect(panel().attributes("style")).toContain("left: 8px");
    expect(panel().attributes("style")).not.toContain("transition");

    window.dispatchEvent(new MouseEvent("pointerup", { bubbles: true }));
    await nextTick();
    expect(panel().classes()).not.toContain("pbl-float--dragging");
    expect(panel().attributes("style")).not.toContain("transition");
    wrapper.unmount();
  });
});
