/**
 * v1.8 四项需求的接线契约：
 *
 * 1. 导出签名化：画线/学习导出先经 axios 签发短期签名 URL，再交浏览器下载
 *    （<a download> 带不了 Authorization 头，裸连只会 401「需要授权」）。
 * 2. 章节选择弹窗化：页面中部、放大入场；「一键选择」；满 20 章未选灰化但已选可取消。
 * 3. 动效：目录侧栏宽度连续过渡、AI 右栏滑入、消息气泡进入动画（含 reduced-motion 降级）。
 * 4. 标签词云：单一云面、字号/字重/色档映射热度，保留 button 可点击性。
 *
 * 纯布局事实（弹窗是否真的居中、按钮是否真的可见）由 e2e 与真实浏览器验证；
 * 这里钉住「类名/属性/调用链」这些 happy-dom 能看见的接线面。
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const hlApi = vi.hoisted(() => ({
  signedExportUrl: vi.fn(async () => "/api/v1/highlights/export?book=demo&e=1&u=x&n=y&s=z"),
}));
vi.mock("@/api/highlights", () => hlApi);

const fyApi = vi.hoisted(() => ({
  signedExportUrl: vi.fn(async () => "/api/v1/learning/spaces/book-a/export?e=1&u=x&n=y&s=z"),
  // v1.2.4：学习页挂载即拉跨书统计；历史层只在点击时拉，给空默认即可。
  fetchOverallStats: vi.fn(async () => ({ answered: 0, correct: 0, wrong: 0, accuracy: 0 })),
  fetchAnswerHistory: vi.fn(async () => ({ items: [], total: 0 })),
  listFeynmanSessions: vi.fn(async () => []),
  fetchDashboard: vi.fn(async () => null),
}));
vi.mock("@/api/feynman", async (load) => ({ ...(await load<object>()), ...fyApi }));

const contentApi = vi.hoisted(() => ({
  listSpaces: vi.fn(async () => []),
  getTree: vi.fn(async () => ({ space: {}, nodes: [] })),
  getNode: vi.fn(),
  listTags: vi.fn(async () => []),
}));
vi.mock("@/api/content", () => contentApi);

const message = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}));

vi.mock("naive-ui", () => ({
  NSpin: { name: "NSpin", props: ["show"], template: '<div class="stub-spin"><slot /></div>' },
  NButton: {
    name: "NButton",
    props: ["size", "type", "secondary", "disabled", "loading", "tag", "href", "target", "quaternary"],
    emits: ["click"],
    template:
      '<button class="stub-button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  NInput: {
    name: "NInput",
    props: ["value", "type", "placeholder", "disabled", "autosize"],
    emits: ["update:value"],
    template: '<textarea class="stub-input" :value="value"></textarea>',
  },
  NInputNumber: {
    name: "NInputNumber",
    props: ["value", "min", "max"],
    emits: ["update:value"],
    template: '<input class="stub-number" type="number" :value="value" />',
  },
  NSelect: {
    name: "NSelect",
    props: ["value", "options", "placeholder"],
    emits: ["update:value"],
    template: '<select class="stub-select" :value="value"></select>',
  },
  useMessage: () => message,
}));

function src(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf8");
}

/** 记录 <a download> 的点击 href。 */
function spyAnchorClicks(): string[] {
  const clicks: string[] = [];
  const originalCreate = document.createElement.bind(document);
  vi.spyOn(document, "createElement").mockImplementation((tag: string) => {
    const el = originalCreate(tag);
    if (tag === "a") el.click = () => clicks.push(el.getAttribute("href") ?? "");
    return el;
  });
  return clicks;
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  vi.restoreAllMocks();
});

describe("画线导出签名化（图4）", () => {
  it("导出先签发签名 URL 再交浏览器下载", async () => {
    const { useHighlightStore } = await import("@/stores/highlight");
    const store = useHighlightStore();
    store.items = [
      {
        id: "h1",
        node_id: "n1",
        space_id: "s1",
        book_slug: "demo",
        book_name: "演示",
        chapter_path: "第一章",
        anchor_text: "句子",
        context_before: "",
        context_after: "",
        highlighted_text: "句子",
        annotation: null,
        color: "yellow",
        status: "active",
        created_at: "2026-11-01T00:00:00Z",
      } as never,
    ];
    const View = (await import("@/views/HighlightsView.vue")).default;
    const wrapper = mount(View);
    await flushPromises();
    const clicks = spyAnchorClicks();

    await wrapper.find("[data-test='hl-export']").trigger("click");
    await flushPromises();

    expect(hlApi.signedExportUrl).toHaveBeenCalledTimes(1);
    expect(clicks).toHaveLength(1);
    expect(clicks[0]).toContain("s=z");
    wrapper.unmount();
  });
});

describe("学习导出签名化（同病同修）", () => {
  it("导出按钮点击后签发签名 URL 并触发浏览器下载", async () => {
    const { useReaderStore } = await import("@/stores/reader");
    const reader = useReaderStore();
    reader.spaces = [{ slug: "book-a", name: "书A" } as never];
    const View = (await import("@/views/LearningView.vue")).default;
    const wrapper = mount(View);
    await flushPromises();
    // 选书（store 直设，避免 NSelect 桩件契约差异）。
    const sel = wrapper.find(".learning__space");
    if (sel.exists()) await sel.setValue("book-a");
    await flushPromises();
    const clicks = spyAnchorClicks();

    await wrapper.find(".learning__export").trigger("click");
    await flushPromises();

    expect(fyApi.signedExportUrl).toHaveBeenCalledWith("book-a");
    expect(clicks[0]).toContain("/learning/spaces/book-a/export");
    expect(clicks[0]).toContain("s=z");
    wrapper.unmount();
  });
});

describe("章节选择弹窗（图5a）", () => {
  async function mountMulti(selected: string[]) {
    const { useReaderStore } = await import("@/stores/reader");
    const reader = useReaderStore();
    reader.flatNodes = Array.from({ length: 25 }, (_, i) => ({
      kind: "md",
      title: `章${i + 1}`,
      path: `数学/章${i + 1}.md`,
    })) as never;
    const Comp = (await import("@/components/ai/ChapterMultiSelect.vue")).default;
    const wrapper = mount(Comp, { props: { modelValue: selected } });
    return wrapper;
  }

  it("触发器文案为「一键选择」而非「一键全选正文」", async () => {
    const wrapper = await mountMulti([]);
    expect(wrapper.find("[data-test='chapter-select-all']").text()).toBe("一键选择");
    expect(wrapper.text()).not.toContain("一键全选正文");
    wrapper.unmount();
  });

  it("点击触发器打开页面中部弹窗（Teleport + 放大入场类）", async () => {
    const wrapper = await mountMulti([]);
    await wrapper.find("[data-test='chapter-multi-open']").trigger("click");
    await flushPromises();
    const dialog = document.querySelector("[data-test='chapter-dialog']");
    expect(dialog).not.toBeNull();
    expect(dialog?.className).toContain("chapter-dialog");
    const css = src("../components/ai/ChapterMultiSelect.vue");
    expect(css).toContain("chapter-dialog-pop");
    expect(css).toContain("scale(0.92)");
    expect(css).toContain("prefers-reduced-motion");
    wrapper.unmount();
  });

  it("满 20 章后未选章节灰化禁用，已选章节仍可取消", async () => {
    const selected = Array.from({ length: 20 }, (_, i) => `章${i + 1}`);
    const wrapper = await mountMulti(selected);
    await wrapper.find("[data-test='chapter-multi-open']").trigger("click");
    await flushPromises();
    const boxes = document.querySelectorAll<HTMLInputElement>(
      "[data-test='chapter-dialog'] input[type='checkbox']",
    );
    expect(boxes.length).toBe(25);
    const disabled = [...boxes].filter((b) => b.disabled);
    expect(disabled.length).toBe(5);
    expect([...boxes].filter((b) => b.checked).length).toBe(20);
    // 已选章节取消不受上限限制。
    const first = [...boxes].find((b) => b.checked)!;
    first.click();
    await flushPromises();
    expect(wrapper.emitted("update:modelValue")?.at(-1)?.[0]).toHaveLength(19);
    wrapper.unmount();
  });

  it("未满 20 章时所有未选章节仍可勾选", async () => {
    const wrapper = await mountMulti(["章1", "章2"]);
    await wrapper.find("[data-test='chapter-multi-open']").trigger("click");
    await flushPromises();
    const boxes = document.querySelectorAll<HTMLInputElement>(
      "[data-test='chapter-dialog'] input[type='checkbox']",
    );
    expect([...boxes].filter((b) => b.disabled).length).toBe(0);
    wrapper.unmount();
  });
});

describe("开始按钮不再被裁（图5b）", () => {
  it("费曼 setup 区自身可滚动", () => {
    const css = src("../components/ai/FeynmanPanel.vue");
    const block = css.slice(css.indexOf(".feynman__setup {"), css.indexOf(".feynman__lead"));
    expect(block).toContain("overflow-y: auto");
  });

  it("命题前置条的开始按钮吸底可见", () => {
    const css = src("../components/ai/QuizModal.vue");
    const block = css.slice(css.indexOf(".quiz-modal__primary {"));
    expect(block.slice(0, 400)).toContain("position: sticky");
  });

  it("命题弹窗宽屏入场有过渡、切题有方向滑动（1.2.1 需求5）", () => {
    const dock = src("../components/ai/AiDock.vue");
    expect(dock).toContain('name="quiz-pop"');
    expect(dock).toContain("quiz-pop-enter-active");
    expect(dock).toContain("prefers-reduced-motion");
    const quiz = src("../components/ai/QuizModal.vue");
    expect(quiz).toContain("quiz-slide-left-enter-active");
    expect(quiz).toContain("quiz-slide-right-enter-active");
    expect(quiz).toContain(":key=\"store.currentIndex\"");
    expect(quiz).toContain("prefers-reduced-motion");
  });
});

describe("边栏与消息动效（图5c）", () => {
  it("目录侧栏收起改为宽度连续过渡而非 display:none 硬切", () => {
    const css = src("../components/layout/AppSidebar.vue");
    const collapsed = css.slice(css.indexOf(".sidebar--collapsed"));
    expect(collapsed.slice(0, 200)).not.toContain("display: none");
    expect(collapsed.slice(0, 200)).toContain("width: 0");
    expect(css).toContain("transition:");
    expect(css).toContain("prefers-reduced-motion");
  });

  it("AI 右栏带滑入过渡", () => {
    const tpl = src("../components/ai/AiDock.vue");
    expect(tpl).toContain('name="dock-rail"');
    expect(tpl).toContain("dock-rail-enter-active");
    expect(tpl).toContain("prefers-reduced-motion");
  });

  it("问答消息气泡带进入动画", () => {
    const tpl = src("../components/ai/AiPanel.vue");
    expect(tpl).toContain("TransitionGroup");
    expect(tpl).toContain("ai-msg-enter-active");
    expect(tpl).toContain("prefers-reduced-motion");
  });
});

describe("标签词云（需求4）", () => {
  it("单一云面渲染，字号/字重/色档随热度变化且保持按钮可点击", async () => {
    const tags = [
      { name: "重点", node_count: 12 },
      { name: "数学/分析", node_count: 3 },
      { name: "冷门", node_count: 1 },
      // 1.2.1 需求4：水标签（笔记类型/学科大类）不进云面。
      { name: "概念笔记", node_count: 27 },
      { name: "高等数学", node_count: 20 },
    ];
    contentApi.listTags.mockResolvedValue(tags as never);
    const View = (await import("@/views/TagsView.vue")).default;
    const wrapper = mount(View);
    await vi.waitFor(() => expect(wrapper.findAll("button.tag-chip").length).toBe(3));

    expect(wrapper.find("[data-test='tag-cloud']").exists()).toBe(true);
    const chips = wrapper.findAll("button.tag-chip");
    const styleOf = (name: string): string =>
      chips.find((c) => c.text().startsWith(name))?.attributes("style") ?? "";
    const sizeOf = (name: string): number =>
      parseFloat(styleOf(name).replace(/.*font-size:\s*([\d.]+)px.*/s, "$1"));
    const weightOf = (name: string): number =>
      Number(styleOf(name).match(/font-weight:\s*(\d+)/)?.[1] ?? 0);
    expect(sizeOf("重点")).toBeGreaterThan(sizeOf("冷门"));
    expect(weightOf("重点")).toBeGreaterThan(weightOf("冷门"));
    // 对数映射：中频与低频之间也要有明显梯度（旧线性分桶二者同档）。
    expect(sizeOf("数学/分析")).toBeGreaterThan(sizeOf("冷门"));
    const levels = chips.map((c) => c.attributes("data-level"));
    expect(new Set(levels).size).toBeGreaterThan(1);
    // 1.2.1 需求4：水标签不进云面。
    const cloudText = wrapper.find("[data-test='tag-cloud']").text();
    expect(cloudText).not.toContain("概念笔记");
    expect(cloudText).not.toContain("高等数学");
    wrapper.unmount();
  });
});
