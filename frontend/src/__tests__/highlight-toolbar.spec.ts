/**
 * I1 划词工具条与红点交互（P3-2）。
 *
 * 覆盖三件容易做歪的事：
 * 1. 工具条只在**划词结束**后浮出，且 callout 内不浮出（I3）。
 * 2. 点红点滚动定位并闪烁 2 秒 —— 时长必须是 2000ms，不是「一会儿」。
 * 3. 触屏长按整段收藏，不做划词（I5）。
 */
import { createPinia, setActivePinia } from "pinia";
import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { __resetViewportForTests } from "@/composables/useViewport";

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

function selectText(node: Text, start: number, end: number): void {
  const range = document.createRange();
  range.setStart(node, start);
  range.setEnd(node, end);
  const selection = window.getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
}

describe("HighlightToolbar", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.clearAllMocks();
    vi.useFakeTimers();
    document.body.replaceChildren();
    api.create.mockResolvedValue({
      id: "server-1",
      node_id: "n1",
      space_id: "s1",
      book_slug: "calc",
      book_name: "微积分",
      chapter_path: "第一章/导数",
      anchor_text: "被划中的句子",
      context_before: "",
      context_after: "",
      highlighted_text: "被划中的句子",
      annotation: null,
      status: "active",
      created_at: "2026-11-14T10:00:00+00:00",
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  async function makeHost(html: string) {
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

  it("划词结束后浮出工具条，带高亮与加批注两个按钮", async () => {
    const { host, wrapper } = await makeHost("<p>前文。被划中的句子。后文。</p>");
    const text = host.querySelector("p")!.firstChild as Text;
    selectText(text, 3, 3 + "被划中的句子".length);

    host.dispatchEvent(new Event("mouseup", { bubbles: true }));
    await vi.waitFor(() => expect(wrapper.find('[data-test="hl-toolbar"]').exists()).toBe(true));

    expect(wrapper.find('[data-test="hl-highlight"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="hl-annotate"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("callout 内划词不浮出工具条（I3）", async () => {
    const { host, wrapper } = await makeHost(
      '<div class="callout" data-callout-type="hint"><details open><summary>提示</summary>' +
        '<div class="callout__body"><p>框内文字</p></div></details></div>',
    );
    const text = host.querySelector(".callout__body p")!.firstChild as Text;
    selectText(text, 0, 4);

    host.dispatchEvent(new Event("mouseup", { bubbles: true }));
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(50);

    expect(wrapper.find('[data-test="hl-toolbar"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("点高亮立即建条（乐观），无需等后端", async () => {
    const { host, wrapper } = await makeHost("<p>前文。被划中的句子。后文。</p>");
    const text = host.querySelector("p")!.firstChild as Text;
    selectText(text, 3, 3 + "被划中的句子".length);
    host.dispatchEvent(new Event("mouseup", { bubbles: true }));
    await vi.waitFor(() => expect(wrapper.find('[data-test="hl-toolbar"]').exists()).toBe(true));

    await wrapper.find('[data-test="hl-highlight"]').trigger("click");

    expect(api.create).toHaveBeenCalledTimes(1);
    const payload = api.create.mock.calls[0][2];
    expect(payload.anchor_text).toBe("被划中的句子");
    expect(payload.annotation).toBeNull();
    wrapper.unmount();
  });

  it("点加批注先出输入框，提交后才带批注落库", async () => {
    const { host, wrapper } = await makeHost("<p>前文。被划中的句子。后文。</p>");
    const text = host.querySelector("p")!.firstChild as Text;
    selectText(text, 3, 3 + "被划中的句子".length);
    host.dispatchEvent(new Event("mouseup", { bubbles: true }));
    await vi.waitFor(() => expect(wrapper.find('[data-test="hl-toolbar"]').exists()).toBe(true));

    await wrapper.find('[data-test="hl-annotate"]').trigger("click");
    expect(api.create).not.toHaveBeenCalled();

    const input = wrapper.find('[data-test="hl-annotation-input"]');
    expect(input.exists()).toBe(true);
    await input.setValue("这句话要背");
    await wrapper.find('[data-test="hl-annotation-save"]').trigger("click");

    expect(api.create).toHaveBeenCalledTimes(1);
    expect(api.create.mock.calls[0][2].annotation).toBe("这句话要背");
    wrapper.unmount();
  });

  it("空选区不浮出工具条", async () => {
    const { host, wrapper } = await makeHost("<p>正文</p>");
    window.getSelection()?.removeAllRanges();
    host.dispatchEvent(new Event("mouseup", { bubbles: true }));
    await vi.advanceTimersByTimeAsync(50);

    expect(wrapper.find('[data-test="hl-toolbar"]').exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("红点定位与闪烁（I1）", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    document.body.replaceChildren();
  });
  afterEach(() => vi.useRealTimers());

  it("点击红点滚动到第一条批注并闪烁恰好 2 秒", async () => {
    const { flashHighlight } = await import("@/composables/useHighlightLayer");
    const host = document.createElement("div");
    host.innerHTML = '<p><mark data-highlight-id="h1" class="hl-mark">句子</mark></p>';
    document.body.append(host);
    const mark = host.querySelector("mark") as HTMLElement;
    const scrollSpy = vi.fn();
    mark.scrollIntoView = scrollSpy;

    flashHighlight(host, "h1");

    expect(scrollSpy).toHaveBeenCalled();
    expect(mark.classList.contains("hl-flash")).toBe(true);

    await vi.advanceTimersByTimeAsync(1999);
    expect(mark.classList.contains("hl-flash")).toBe(true);

    await vi.advanceTimersByTimeAsync(2);
    expect(mark.classList.contains("hl-flash")).toBe(false);
  });

  it("目标不存在时不抛异常（原文已变动的条目点了也不该崩）", async () => {
    const { flashHighlight } = await import("@/composables/useHighlightLayer");
    const host = document.createElement("div");
    host.innerHTML = "<p>正文</p>";
    expect(() => flashHighlight(host, "not-there")).not.toThrow();
  });
});

describe("I5 触屏长按整段收藏", () => {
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
      anchor_text: "整段文字",
      context_before: "",
      context_after: "",
      highlighted_text: "整段文字",
      annotation: null,
      status: "active",
      created_at: null,
    });
  });
  afterEach(() => vi.useRealTimers());

  async function mountToolbar(html: string) {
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

  it("长按整段触发收藏，annotation 为空", async () => {
    const { host, wrapper } = await makeLongPressHost();
    const p = host.querySelector("p") as HTMLElement;

    p.dispatchEvent(new Event("touchstart", { bubbles: true }));
    await vi.advanceTimersByTimeAsync(600);

    expect(api.create).toHaveBeenCalledTimes(1);
    expect(api.create.mock.calls[0][2].annotation).toBeNull();
    expect(api.create.mock.calls[0][2].anchor_text).toBe("整段文字。第二句。");
    wrapper.unmount();
  });

  it("短按不触发收藏（避免误触）", async () => {
    const { host, wrapper } = await makeLongPressHost();
    const p = host.querySelector("p") as HTMLElement;

    p.dispatchEvent(new Event("touchstart", { bubbles: true }));
    await vi.advanceTimersByTimeAsync(100);
    p.dispatchEvent(new Event("touchend", { bubbles: true }));
    await vi.advanceTimersByTimeAsync(1000);

    expect(api.create).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  async function makeLongPressHost() {
    // v1.6：正文长按改为原生划词+工具条；整段收藏保留在答案类 callout（I3 例外）。
    return mountToolbar(
      '<div class="callout" data-callout-type="answer"><details open><summary>答案</summary>' +
        '<div class="callout__body"><p>整段文字。第二句。</p></div></details></div>',
    );
  }

  it("v1.6：正文长按不再直接收藏（交给原生划词+工具条）", async () => {
    const { host, wrapper } = await mountToolbar("<p>整段文字。第二句。</p>");
    const p = host.querySelector("p") as HTMLElement;
    p.dispatchEvent(new Event("touchstart", { bubbles: true }));
    await vi.advanceTimersByTimeAsync(900);
    expect(api.create).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});

describe("v1.7 需求3：点击高亮弹批注药丸", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.clearAllMocks();
    document.body.replaceChildren();
    setNarrow(false);
  });

  async function makeMarkHost() {
    const host = document.createElement("div");
    host.className = "prose";
    host.innerHTML =
      '<p>前文。<mark class="hl-mark" data-highlight-id="h1" data-status="active" data-color="yellow">被划中的句子</mark>。后文。</p>';
    document.body.append(host);
    const Toolbar = (await import("@/components/doc/HighlightToolbar.vue")).default;
    const wrapper = mount(Toolbar, {
      props: { root: host, slug: "calc", nodeId: "n1" },
      global: { plugins: [createPinia()] },
      attachTo: document.body,
    });
    return { host, wrapper };
  }

  it("宽屏点击高亮本体 emit annotate，带 id 与矩形", async () => {
    const { host, wrapper } = await makeMarkHost();
    const mark = host.querySelector("mark") as HTMLElement;
    mark.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await Promise.resolve();

    const events = wrapper.emitted("annotate") as unknown as Array<[{ id: string; rect: DOMRect }]>;
    expect(events).toHaveLength(1);
    expect(events[0][0].id).toBe("h1");
    expect(events[0][0].rect).toBeTruthy();
    wrapper.unmount();
  });

  it("手机窄屏（≤640）点击高亮不弹药丸（保持现状）", async () => {
    setNarrow(true);
    const { host, wrapper } = await makeMarkHost();
    const mark = host.querySelector("mark") as HTMLElement;
    mark.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await Promise.resolve();

    expect(wrapper.emitted("annotate")).toBeUndefined();
    wrapper.unmount();
    setNarrow(false);
  });

  it("乐观项（tmp- 前缀）点击不弹药丸（未落库无可 PATCH）", async () => {
    const { host, wrapper } = await makeMarkHost();
    const mark = host.querySelector("mark") as HTMLElement;
    mark.setAttribute("data-highlight-id", "tmp-1");
    mark.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await Promise.resolve();

    expect(wrapper.emitted("annotate")).toBeUndefined();
    wrapper.unmount();
  });
});

/** 覆盖视口单例的窄屏判定（matchMedia 桩），模拟手机/宽屏。 */
function setNarrow(narrow: boolean): void {
  __resetViewportForTests();
  window.matchMedia = ((query: string) => ({
    matches: query.includes("640") ? narrow : false,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    onchange: null,
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}