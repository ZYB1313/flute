/**
 * K5 / I5 触屏长按收藏的防误触（P3-4，门禁一）。
 *
 * 「不误触系统菜单」在真机上表现为三件事，这里逐条钉住可在单元测试里验证的部分：
 * 1. 长按触发后 **contextmenu 被阻止** —— 否则 iOS/Android 会弹出系统选择菜单，
 *    盖住我们的收藏提示，用户以为操作失败；
 * 2. 长按期间**手指移动超过阈值就取消** —— 否则滚动页面会误收藏一堆段落；
 * 3. **多指触控不触发** —— 双指缩放不该被当成长按。
 *
 * 真实触摸设备上的系统菜单是否真的没弹出，由 e2e/mobile.spec.ts 在
 * Chromium 移动仿真里验证；这里验证的是导致它弹出的那几个原因已被消除。
 */
import { createPinia, setActivePinia } from "pinia";
import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  create: vi.fn(),
  list: vi.fn(),
  patch: vi.fn(),
  remove: vi.fn(),
  bulkDelete: vi.fn(),
  resolve: vi.fn(),
  counts: vi.fn(),
}));
vi.mock("@/api/highlights", () => api);

/** 造一个带 touches 列表的触摸事件。 */
function touchEvent(
  type: string,
  points: { clientX: number; clientY: number }[],
): Event {
  const event = new Event(type, { bubbles: true, cancelable: true });
  Object.defineProperty(event, "touches", {
    value: points.map((p) => ({ clientX: p.clientX, clientY: p.clientY })),
  });
  Object.defineProperty(event, "changedTouches", {
    value: points.map((p) => ({ clientX: p.clientX, clientY: p.clientY })),
  });
  return event;
}

// 本文件混用假计时器与真实计时器：涉及长按回调里 await 建条请求的用例必须用
// 真实计时器（假计时器推进与 microtask 交错会挂住）。真实等待 750ms 起步，
// 叠加 happy-dom 冷启动，默认 5s 上限不够，整文件放宽到 30s。
describe("长按收藏防误触", { timeout: 30_000 }, () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.clearAllMocks();
    vi.useFakeTimers();
    document.body.replaceChildren();
    api.create.mockResolvedValue({
      id: "fav-1",
      node_id: "n1",
      space_id: "s1",
      book_slug: "calc",
      book_name: "微积分",
      chapter_path: "第一章/导数",
      anchor_text: "整段文字。",
      context_before: "",
      context_after: "",
      highlighted_text: "整段文字。",
      annotation: null,
      status: "active",
      created_at: null,
    });
    api.list.mockResolvedValue({ items: [], total: 0 });
    api.counts.mockResolvedValue({});
  });

  afterEach(() => vi.useRealTimers());

  async function mountToolbar(html = "<p>整段文字。</p>") {
    const host = document.createElement("div");
    host.className = "prose";
    host.innerHTML = html;
    document.body.append(host);
    const Toolbar = (await import("@/components/doc/HighlightToolbar.vue")).default;
    const wrapper = mount(Toolbar, {
      props: { root: host, slug: "calc", nodeId: "n1" },
      global: { plugins: [createPinia()] },
      attachTo: document.body,
    });
    return { host, wrapper };
  }

  it("答案框长按收藏后系统右键菜单被阻止（门禁一的直接原因）", async () => {
    const { host, wrapper } = await mountToolbar(
      '<div class="callout" data-callout-type="answer"><details open><summary>答案</summary>' +
        '<div class="callout__body"><p>整段文字。</p></div></details></div>',
    );
    const p = host.querySelector(".callout__body p") as HTMLElement;

    // 本例用真实计时器：长按回调里会 await 建条请求，假计时器推进与
    // 真实 microtask 交错时 advanceTimersByTimeAsync 会挂住（实测超时），
    // 那是测试驱动方式的问题，不是产品逻辑的问题。
    // 真实等待 750ms + 组件挂载开销会超过默认 5s 上限，故放宽到 20s。
    vi.useRealTimers();
    p.dispatchEvent(touchEvent("touchstart", [{ clientX: 10, clientY: 10 }]));
    await new Promise((r) => setTimeout(r, 750));
    expect(api.create).toHaveBeenCalledTimes(1);

    // 长按已触发收藏后，紧随而来的 contextmenu 必须被吃掉。
    const menu = new MouseEvent("contextmenu", { bubbles: true, cancelable: true });
    p.dispatchEvent(menu);
    expect(menu.defaultPrevented).toBe(true);
    wrapper.unmount();
  }, 20_000);

  it("长按未触发时不吞掉正常右键（桌面不受影响）", async () => {
    const { host, wrapper } = await mountToolbar();
    const p = host.querySelector("p") as HTMLElement;
    const menu = new MouseEvent("contextmenu", { bubbles: true, cancelable: true });
    p.dispatchEvent(menu);
    expect(menu.defaultPrevented).toBe(false);
    wrapper.unmount();
  });

  it("手指移动超过阈值即取消（滚动不误收藏）", async () => {
    const { host, wrapper } = await mountToolbar();
    const p = host.querySelector("p") as HTMLElement;

    // 同上：用真实计时器，避免假计时器与长按回调里的 await 交错。
    vi.useRealTimers();
    p.dispatchEvent(touchEvent("touchstart", [{ clientX: 10, clientY: 10 }]));
    await new Promise((r) => setTimeout(r, 200));
    // 往下滑 40px —— 这是滚动，不是长按。
    p.dispatchEvent(touchEvent("touchmove", [{ clientX: 12, clientY: 50 }]));
    await new Promise((r) => setTimeout(r, 800));

    expect(api.create).not.toHaveBeenCalled();
    wrapper.unmount();
  }, 20_000);

  it("小幅抖动不取消（手指不可能绝对静止）", async () => {
    const { host, wrapper } = await mountToolbar(
      '<div class="callout" data-callout-type="answer"><details open><summary>答案</summary>' +
        '<div class="callout__body"><p>整段文字。</p></div></details></div>',
    );
    const p = host.querySelector(".callout__body p") as HTMLElement;

    p.dispatchEvent(touchEvent("touchstart", [{ clientX: 10, clientY: 10 }]));
    await vi.advanceTimersByTimeAsync(200);
    p.dispatchEvent(touchEvent("touchmove", [{ clientX: 13, clientY: 14 }]));
    await vi.advanceTimersByTimeAsync(500);

    expect(api.create).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it("双指缩放不触发收藏", async () => {
    const { host, wrapper } = await mountToolbar();
    const p = host.querySelector("p") as HTMLElement;

    p.dispatchEvent(
      touchEvent("touchstart", [
        { clientX: 10, clientY: 10 },
        { clientX: 80, clientY: 80 },
      ]),
    );
    await vi.advanceTimersByTimeAsync(900);

    expect(api.create).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("长按中途抬起手指即取消", async () => {
    const { host, wrapper } = await mountToolbar();
    const p = host.querySelector("p") as HTMLElement;

    p.dispatchEvent(touchEvent("touchstart", [{ clientX: 10, clientY: 10 }]));
    await vi.advanceTimersByTimeAsync(300);
    p.dispatchEvent(touchEvent("touchend", [{ clientX: 10, clientY: 10 }]));
    await vi.advanceTimersByTimeAsync(600);

    expect(api.create).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("链接与按钮上的长按不触发收藏（那是点击目标）", async () => {
    const { host, wrapper } = await mountToolbar(
      '<p><a href="#x">这是个链接</a> 与普通文字。</p>',
    );
    const link = host.querySelector("a") as HTMLElement;

    link.dispatchEvent(touchEvent("touchstart", [{ clientX: 10, clientY: 10 }]));
    await vi.advanceTimersByTimeAsync(900);

    expect(api.create).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("非答案 callout 内长按不触发（手势属于展开）", async () => {
    const { host, wrapper } = await mountToolbar(
      '<div class="callout" data-callout-type="hint"><details open><summary>提示</summary>' +
        '<div class="callout__body"><p>框内文字</p></div></details></div>',
    );
    const p = host.querySelector(".callout__body p") as HTMLElement;

    p.dispatchEvent(touchEvent("touchstart", [{ clientX: 10, clientY: 10 }]));
    await vi.advanceTimersByTimeAsync(900);

    expect(api.create).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("答案类 callout 内长按可整段收藏（I3 例外）", async () => {
    const { host, wrapper } = await mountToolbar(
      '<div class="callout" data-callout-type="answer"><details open><summary>答案</summary>' +
        '<div class="callout__body"><p>答案正文。</p></div></details></div>',
    );
    const p = host.querySelector(".callout__body p") as HTMLElement;

    p.dispatchEvent(touchEvent("touchstart", [{ clientX: 10, clientY: 10 }]));
    await vi.advanceTimersByTimeAsync(700);

    expect(api.create).toHaveBeenCalledTimes(1);
    expect(api.create.mock.calls[0][2].annotation).toBeNull();
    wrapper.unmount();
  });

  it("正文容器带触屏防选择标记，避免长按选中整页文字", async () => {
    const { host, wrapper } = await mountToolbar();
    // 组件在挂载时给容器打标记，CSS 据此关掉 callout 外的原生长按选择。
    expect(host.getAttribute("data-touch-favourite")).toBe("on");
    wrapper.unmount();
  });
});