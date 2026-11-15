/**
 * K5 响应式外壳：断点判定、底部抽屉、安全区（P3-4）。
 *
 * 这一层只测**行为与契约**：抽屉开合、焦点、滚动锁、安全区变量是否被用上。
 * 「触控区不小于 44px」不在这里测 —— happy-dom 不做布局，
 * getBoundingClientRect 恒为 0，在这里断言尺寸等于自欺。那条门禁由
 * `e2e/mobile.spec.ts` 在真实 Chromium 里量真实盒子。
 */
import { createPinia, setActivePinia } from "pinia";
import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

/** 可控的 matchMedia：记录订阅者，便于模拟断点切换。 */
type Listener = (e: { matches: boolean }) => void;
const mediaState = { queries: new Map<string, boolean>(), listeners: new Map<string, Set<Listener>>() };

function installMatchMedia(): void {
  vi.stubGlobal("matchMedia", (query: string) => {
    const listeners = mediaState.listeners.get(query) ?? new Set<Listener>();
    mediaState.listeners.set(query, listeners);
    return {
      get matches() {
        return mediaState.queries.get(query) ?? false;
      },
      media: query,
      addEventListener: (_: string, fn: Listener) => listeners.add(fn),
      removeEventListener: (_: string, fn: Listener) => listeners.delete(fn),
      addListener: (fn: Listener) => listeners.add(fn),
      removeListener: (fn: Listener) => listeners.delete(fn),
      dispatchEvent: () => true,
      onchange: null,
    };
  });
}

/** 把某个媒体查询置为命中并通知订阅者。 */
function setMedia(query: string, matches: boolean): void {
  mediaState.queries.set(query, matches);
  mediaState.listeners.get(query)?.forEach((fn) => fn({ matches }));
}

describe("useViewport", () => {
  beforeEach(async () => {
    mediaState.queries.clear();
    mediaState.listeners.clear();
    installMatchMedia();
    setActivePinia(createPinia());
    // 视口是模块级单例，不重置的话上一个用例的订阅会带过来，
    // 断言就变成在验「上次的状态」而不是本次的 matchMedia。
    const { __resetViewportForTests } = await import("@/composables/useViewport");
    __resetViewportForTests();
  });
  afterEach(() => vi.unstubAllGlobals());

  it("小屏与触屏是两个独立判定，不互相冒充", async () => {
    setMedia("(max-width: 900px)", true);
    setMedia("(pointer: coarse)", false);
    const { useViewport } = await import("@/composables/useViewport");
    const vp = useViewport();
    expect(vp.isCompact.value).toBe(true);
    expect(vp.isTouch.value).toBe(false);
  });

  it("宽屏触屏设备（触屏笔记本）不算小屏", async () => {
    setMedia("(max-width: 900px)", false);
    setMedia("(pointer: coarse)", true);
    const { useViewport } = await import("@/composables/useViewport");
    const vp = useViewport();
    expect(vp.isCompact.value).toBe(false);
    expect(vp.isTouch.value).toBe(true);
  });

  it("断点变化时响应式更新，不需要刷新", async () => {
    setMedia("(max-width: 900px)", false);
    const { useViewport } = await import("@/composables/useViewport");
    const vp = useViewport();
    expect(vp.isCompact.value).toBe(false);
    setMedia("(max-width: 900px)", true);
    expect(vp.isCompact.value).toBe(true);
  });

  it("断点常量集中导出，避免各组件各写一个数字", async () => {
    const { BREAKPOINTS } = await import("@/composables/useViewport");
    expect(BREAKPOINTS.compact).toBe(900);
    expect(typeof BREAKPOINTS.narrow).toBe("number");
  });
});

describe("BottomSheet", () => {
  beforeEach(() => {
    document.body.replaceChildren();
    document.documentElement.removeAttribute("style");
    setActivePinia(createPinia());
    installMatchMedia();
  });
  afterEach(() => vi.unstubAllGlobals());

  async function makeSheet(props: Record<string, unknown> = {}) {
    const Sheet = (await import("@/components/common/BottomSheet.vue")).default;
    return mount(Sheet, {
      props: { open: true, title: "测试抽屉", ...props },
      slots: { default: '<button data-test="inner">内容按钮</button>' },
      attachTo: document.body,
    });
  }

  /**
   * 抽屉用 Teleport 挂到 body，内容**不在 wrapper 的根树里**，
   * 所以断言必须查 document。用 wrapper.find 会恒为 false，
   * 那是测试写法的错，不是组件没渲染。
   */
  function q(selector: string): HTMLElement | null {
    return document.body.querySelector(selector);
  }

  it("打开时渲染内容与标题", async () => {
    const wrapper = await makeSheet();
    await Promise.resolve();
    expect(q("[data-test='bottom-sheet']")).not.toBeNull();
    expect(q("[data-test='bottom-sheet']")?.textContent).toContain("测试抽屉");
    expect(q("[data-test='inner']")).not.toBeNull();
    wrapper.unmount();
  });

  it("关闭时不渲染内容（不留在 DOM 里挡点击）", async () => {
    const wrapper = await makeSheet({ open: false });
    await Promise.resolve();
    expect(q("[data-test='bottom-sheet']")).toBeNull();
    wrapper.unmount();
  });

  it("点遮罩发出关闭事件", async () => {
    const wrapper = await makeSheet();
    await Promise.resolve();
    q("[data-test='sheet-backdrop']")?.click();
    await Promise.resolve();
    expect(wrapper.emitted("update:open")).toBeTruthy();
    expect(wrapper.emitted("update:open")?.[0]).toEqual([false]);
    wrapper.unmount();
  });

  it("点关闭按钮发出关闭事件", async () => {
    const wrapper = await makeSheet();
    await Promise.resolve();
    q("[data-test='sheet-close']")?.click();
    await Promise.resolve();
    expect(wrapper.emitted("update:open")?.[0]).toEqual([false]);
    wrapper.unmount();
  });

  it("Esc 关闭（键盘可达）", async () => {
    const wrapper = await makeSheet();
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await Promise.resolve();
    expect(wrapper.emitted("update:open")?.[0]).toEqual([false]);
    wrapper.unmount();
  });

  it("打开时锁背景滚动，关闭后恢复原值", async () => {
    document.documentElement.style.setProperty("--sheet-test", "1");
    const wrapper = await makeSheet();
    expect(document.body.classList.contains("sheet-open")).toBe(true);
    await wrapper.setProps({ open: false });
    expect(document.body.classList.contains("sheet-open")).toBe(false);
    wrapper.unmount();
  });

  it("卸载时必定解锁滚动（否则页面永久卡死）", async () => {
    const wrapper = await makeSheet();
    expect(document.body.classList.contains("sheet-open")).toBe(true);
    wrapper.unmount();
    expect(document.body.classList.contains("sheet-open")).toBe(false);
  });

  it("全屏模式带 full 标记，供小屏命题浮窗使用", async () => {
    const wrapper = await makeSheet({ fullscreen: true });
    await Promise.resolve();
    expect(q("[data-test='bottom-sheet']")?.getAttribute("data-fullscreen")).toBe("true");
    wrapper.unmount();
  });

  it("非全屏模式不带 full 标记", async () => {
    const wrapper = await makeSheet();
    await Promise.resolve();
    expect(q("[data-test='bottom-sheet']")?.getAttribute("data-fullscreen")).toBe("false");
    wrapper.unmount();
  });

  it("有两个抽屉先后打开时，滚动锁不被先关的那个提前解掉", async () => {
    const a = await makeSheet();
    const b = await makeSheet();
    expect(document.body.classList.contains("sheet-open")).toBe(true);
    await a.setProps({ open: false });
    // b 还开着，锁必须还在。计数式锁而不是布尔锁。
    expect(document.body.classList.contains("sheet-open")).toBe(true);
    await b.setProps({ open: false });
    expect(document.body.classList.contains("sheet-open")).toBe(false);
    a.unmount();
    b.unmount();
  });
});

describe("安全区前提", () => {
  it("index.html 声明 viewport-fit=cover，否则 env(safe-area-*) 恒为 0", async () => {
    const { readFileSync } = await import("node:fs");
    const html = readFileSync("index.html", "utf8");
    expect(html).toContain("viewport-fit=cover");
  });
});