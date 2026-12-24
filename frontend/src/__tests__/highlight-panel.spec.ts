/**
 * I4 画线栏页面：两级分组、筛选、批量勾选、导出（P3-2）。
 *
 * 导出这一条的关键断言是「**不**用 axios 把文件拉成 blob」——那样会把整份
 * 读进内存，正好破坏 J1 的流式约束。页面必须交给浏览器去下载。
 */
import { createPinia, setActivePinia } from "pinia";
import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { HighlightItem } from "@/api/types";

const api = vi.hoisted(() => ({
  create: vi.fn(),
  list: vi.fn(),
  patch: vi.fn(),
  remove: vi.fn(),
  bulkDelete: vi.fn(),
  resolve: vi.fn(),
  counts: vi.fn(),
  signedExportUrl: vi.fn(async (p: { book?: string; q?: string; ids?: string[] }) => {
    const query = new URLSearchParams();
    if (p.book) query.set("book", p.book);
    if (p.q) query.set("q", p.q);
    if (p.ids?.length) query.set("ids", p.ids.join(","));
    const suffix = query.toString();
    return `/api/v1/highlights/export${suffix ? `?${suffix}&` : "?"}e=1&u=x&n=y&s=z`;
  }),
}));
vi.mock("@/api/highlights", () => api);

// reader store 的 loadSpaces 会打真实 HTTP。页面在 spaces 为空时会调它，
// 不 mock 就会 ECONNREFUSED，测试变成「因为网络失败而失败」，掩盖真实断言。
const contentApi = vi.hoisted(() => ({
  listSpaces: vi.fn(),
  getTree: vi.fn(),
  getNode: vi.fn(),
}));
vi.mock("@/api/content", () => contentApi);

const message = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}));

vi.mock("naive-ui", () => ({
  // 必须渲染默认插槽：NSpin 包着整个列表，桩件不输出 <slot/> 会把内容整个吞掉，
  // 表现为「一条都渲染不出来」，而真实原因与业务逻辑无关。
  NSpin: { name: "NSpin", props: ["show"], template: '<div class="stub-spin"><slot /></div>' },
  NButton: {
    name: "NButton",
    props: ["size", "type", "secondary", "disabled", "loading"],
    emits: ["click"],
    template:
      '<button class="stub-button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  useMessage: () => message,
}));

function item(over: Partial<HighlightItem> = {}): HighlightItem {
  return {
    id: "h1",
    node_id: "n1",
    space_id: "s1",
    book_slug: "calc",
    book_name: "微积分",
    chapter_path: "第一章/导数",
    anchor_text: "导数刻画变化率",
    context_before: "",
    context_after: "",
    highlighted_text: "导数刻画变化率",
    annotation: "要背",
    status: "active",
    created_at: "2026-11-14T10:00:00+00:00",
    ...over,
  };
}

const SPACES = [
  { id: "s1", slug: "calc", name: "微积分", description: null, visibility: "licensed", node_count: 3 },
  { id: "s2", slug: "la", name: "线性代数", description: null, visibility: "licensed", node_count: 2 },
];

/**
 * 用**真实** vue-router：页面调 `useRouter()`，只 mock `$router` 是不够的 ——
 * 组合式 API 走的是 inject(Symbol(router))，拿不到实例会返回 undefined，
 * 组件在 onMounted 里抛错，整个列表渲染不出来（表现为 0 条，掩盖真实断言）。
 */
async function makeRouter() {
  const { createRouter, createMemoryHistory } = await import("vue-router");
  const blank = { template: "<div />" };
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", component: blank },
      { path: "/highlights", name: "highlights", component: blank },
      { path: "/s/:slug/n/:nodeId", name: "doc", component: blank },
    ],
  });
  await router.push("/highlights");
  await router.isReady();
  return router;
}

async function mountPanel(items: HighlightItem[]) {
  api.list.mockResolvedValue({ items, total: items.length });
  const pinia = createPinia();
  setActivePinia(pinia);
  const { useReaderStore } = await import("@/stores/reader");
  const reader = useReaderStore();
  reader.spaces = SPACES as never;
  const router = await makeRouter();

  const View = (await import("@/views/HighlightsView.vue")).default;
  const wrapper = mount(View, {
    global: { plugins: [pinia, router] },
    attachTo: document.body,
  });
  // 首次挂载要动态 import 视图 + 建路由 + 装虚拟滚动的观察器，
  // happy-dom 冷启动时默认 1s 的 waitFor 上限不够用。
  await vi.waitFor(
    () => expect(wrapper.findAll("[data-test='hl-row']").length).toBe(items.length),
    { timeout: 10_000, interval: 50 },
  );
  return wrapper;
}

// 视图动态 import + 路由装配 + 虚拟滚动观察器，happy-dom 冷启动较慢，
// 默认 5s 上限会让首个用例超时（单跑可过、与其他文件同跑就红）。
describe("HighlightsView", { timeout: 30_000 }, () => {
  beforeEach(() => {
    vi.clearAllMocks();
    document.body.replaceChildren();
    api.counts.mockResolvedValue({});
    api.bulkDelete.mockResolvedValue({ removed: 1 });
    contentApi.listSpaces.mockResolvedValue(SPACES);
  });

  it("笔记里的画线不导出：全是笔记时说明原因，不发请求", async () => {
    const slug = `notes-${"a".repeat(32)}`;
    const wrapper = await mountPanel([item({ id: "n1", book_slug: slug, book_name: "我的笔记" })]);
    await wrapper.find("[data-test='hl-export']").trigger("click");
    expect(api.signedExportUrl).not.toHaveBeenCalled();
    expect(message.info).toHaveBeenCalledWith("笔记里的画线不支持导出");
    wrapper.unmount();
  });

  it("按书 → 章节两级分组渲染", async () => {
    const wrapper = await mountPanel([
      item({ id: "a", chapter_path: "第一章/导数" }),
      item({ id: "b", chapter_path: "第二章/积分" }),
      item({ id: "c", book_slug: "la", book_name: "线性代数", chapter_path: "第一章/矩阵" }),
    ]);

    const books = wrapper.findAll("[data-test='hl-book']");
    expect(books).toHaveLength(2);
    expect(books[0].text()).toContain("微积分");
    expect(wrapper.findAll("[data-test='hl-chapter']")).toHaveLength(3);
    wrapper.unmount();
  });

  it("关键词过滤同时命中语句与批注", async () => {
    const wrapper = await mountPanel([
      item({ id: "a", highlighted_text: "导数刻画变化率", annotation: "随便" }),
      item({ id: "b", highlighted_text: "别的句子", annotation: "注意变化率" }),
      item({ id: "c", highlighted_text: "无关", annotation: "也无关" }),
    ]);

    await wrapper.find("[data-test='hl-search']").setValue("变化率");
    await vi.waitFor(() => expect(wrapper.findAll("[data-test='hl-row']")).toHaveLength(2));
    wrapper.unmount();
  });

  it("按书筛选后只剩该书的条目", async () => {
    const wrapper = await mountPanel([
      item({ id: "a" }),
      item({ id: "b", book_slug: "la", book_name: "线性代数" }),
    ]);

    await wrapper.find("[data-test='hl-book-filter']").setValue("la");
    await vi.waitFor(() => expect(wrapper.findAll("[data-test='hl-row']")).toHaveLength(1));
    expect(wrapper.text()).toContain("线性代数");
    wrapper.unmount();
  });

  it("失配条目标灰并显示「原文已变动」，数据仍在", async () => {
    const wrapper = await mountPanel([item({ status: "mismatch" })]);

    const row = wrapper.find("[data-test='hl-row']");
    expect(row.text()).toContain("原文已变动");
    expect(row.text()).toContain("导数刻画变化率");
    expect(row.text()).toContain("要背");
    expect(row.classes().join(" ")).toContain("mismatch");
    wrapper.unmount();
  });

  it("全选只勾中当前筛选结果", async () => {
    const wrapper = await mountPanel([
      item({ id: "a" }),
      item({ id: "b", book_slug: "la", book_name: "线性代数" }),
    ]);
    await wrapper.find("[data-test='hl-book-filter']").setValue("calc");
    await vi.waitFor(() => expect(wrapper.findAll("[data-test='hl-row']")).toHaveLength(1));

    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    await wrapper.find("[data-test='hl-select-all']").trigger("click");
    await wrapper.find("[data-test='hl-bulk-delete']").trigger("click");
    await vi.waitFor(() => expect(api.bulkDelete).toHaveBeenCalledWith(["a"]));
    confirmSpy.mockRestore();
    wrapper.unmount();
  });

  it("批量删除前有二次确认，取消则不发请求", async () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(false);
    const wrapper = await mountPanel([item({ id: "a" })]);

    await wrapper.find("[data-test='hl-row-check']").setValue(true);
    await wrapper.find("[data-test='hl-bulk-delete']").trigger("click");

    expect(api.bulkDelete).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
    wrapper.unmount();
  });

  it("导出走浏览器下载，不用 axios 拉 blob（J1 流式）", async () => {
    const wrapper = await mountPanel([item()]);
    const clicks: string[] = [];
    const originalCreate = document.createElement.bind(document);
    vi.spyOn(document, "createElement").mockImplementation((tag: string) => {
      const el = originalCreate(tag);
      if (tag === "a") {
        el.click = () => clicks.push(el.getAttribute("href") ?? "");
      }
      return el;
    });

    await wrapper.find("[data-test='hl-export']").trigger("click");
    await vi.waitFor(() => expect(clicks).toHaveLength(1));
    expect(clicks[0]).toContain("/highlights/export");
    expect(api.list).toHaveBeenCalledTimes(1); // 没有为了导出再拉一次全量
    wrapper.unmount();
  });

  it("勾选后导出只带勾选 id", async () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    const wrapper = await mountPanel([item({ id: "a" }), item({ id: "b" })]);
    const hrefs: string[] = [];
    const originalCreate = document.createElement.bind(document);
    vi.spyOn(document, "createElement").mockImplementation((tag: string) => {
      const el = originalCreate(tag);
      if (tag === "a") el.click = () => hrefs.push(el.getAttribute("href") ?? "");
      return el;
    });

    await wrapper.findAll("[data-test='hl-row-check']")[0].setValue(true);
    await wrapper.find("[data-test='hl-export']").trigger("click");
    await vi.waitFor(() => expect(hrefs).toHaveLength(1));

    expect(hrefs[0]).toContain("ids=a");
    expect(hrefs[0]).not.toContain("ids=a%2Cb");
    confirmSpy.mockRestore();
    wrapper.unmount();
  });

  it("空态给出可操作的提示而不是空白页", async () => {
    api.list.mockResolvedValue({ items: [], total: 0 });
    const pinia = createPinia();
    setActivePinia(pinia);
    const router = await makeRouter();
    const View = (await import("@/views/HighlightsView.vue")).default;
    const wrapper = mount(View, { global: { plugins: [pinia, router] } });
    await vi.waitFor(() => expect(wrapper.find("[data-test='hl-empty']").exists()).toBe(true));
    expect(wrapper.find("[data-test='hl-empty']").text()).toContain("划词");
    wrapper.unmount();
  });
});