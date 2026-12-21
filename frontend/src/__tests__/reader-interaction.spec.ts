/**
 * Interaction regressions for the reader surfaces rebuilt in this pass.
 *
 * These mount the real components and drive them with real events. That matters
 * more than it sounds: every bug fixed here was a WIRING bug, and wiring is
 * exactly what a type check and a successful build cannot see.
 *
 * The cases below each pin one reported defect, and each is written so that
 * reverting the fix makes it fail:
 *
 * * tag chips navigate, and a HIERARCHICAL tag survives the round trip (a path
 *   param would have split `数学/分析` on its slash and resolved to nothing);
 * * a note opened from the tag or starred list uses ITS OWN library slug, not the
 *   one that happens to be open -- the wrong slug renders fine and then 404s on
 *   reload, which no amount of clicking in one session reveals;
 * * graph nodes carry no `tabindex`, which was the source of the black box (a
 *   mouse-focused SVG group gets the user agent's default outline, and base.css
 *   only styles `:focus-visible`);
 * * arrows point from the cited note to the citing one;
 * * the wheel listener is actually attached, and the zoom buttons change scale --
 *   both were dead, for two unrelated reasons;
 * * single click opens a note while a double click drills in instead;
 * * the note's floating star appears only when the in-flow one has scrolled out
 *   ABOVE, not merely out of view.
 *
 * naive-ui is stubbed as in the other spec files: the real library costs seconds
 * per mount and these tests assert behaviour, not paint.
 */

import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia, type Pinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { createMemoryHistory, createRouter, type Router } from "vue-router";

import * as contentApi from "@/api/content";
import type { GraphOut, NodeOut, SpaceOut, TagOut } from "@/api/types";

vi.mock("naive-ui", () => ({
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
  // 1.1: the graph page's book picker. The stub emits update:value on change so
  // tests can drive a book switch without the real (slow) select.
  NSelect: {
    name: "NSelect",
    props: ["value", "options"],
    emits: ["update:value"],
    template:
      '<select class="stub-select" :value="value" @change="$emit(\'update:value\', $event.target.value)">' +
      '<option v-for="opt in options ?? []" :key="opt.value" :value="opt.value">{{ opt.label }}</option>' +
      "</select>",
  },
  NButton: {
    name: "NButton",
    props: ["secondary", "size", "type"],
    emits: ["click"],
    template: '<button class="stub-button" @click="$emit(\'click\')"><slot /></button>',
  },
  // The header mounts these three unconditionally. `stubs` cannot rescue them:
  // once a module is replaced by a factory, anything the factory omits does not
  // exist, so an import of it throws during setup rather than rendering a stub.
  NDropdown: {
    name: "NDropdown",
    template: '<div class="stub-dropdown"><slot /></div>',
  },
  NAvatar: { name: "NAvatar", template: '<div class="stub-avatar" />' },
  NTag: {
    name: "NTag",
    template: '<span class="stub-tag"><slot /></span>',
  },
  // 顶栏现在无条件挂载「问题反馈」弹窗，它用到 NModal。与上面三个同理：
  // 工厂替换整个模块后，漏掉的组件不是渲染成占位，而是在 setup 阶段直接抛错。
  NModal: {
    name: "NModal",
    props: ["show"],
    template: '<div class="stub-modal"><slot /></div>',
  },
  useMessage: () => ({
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  }),
}));

// The markdown renderer pulls in markdown-it and DOMPurify and does real parsing;
// none of that is under test here, and stubbing it keeps the note test focused on
// scroll and star behaviour.
vi.mock("@/components/doc/MarkdownRenderer.vue", () => ({
  default: {
    name: "MarkdownRenderer",
    props: ["body", "sha256", "truncated"],
    template: '<div class="stub-markdown" />',
  },
}));

// 画线（I 组）接进了 DocView：换文档时会拉本篇画线与批注计数。本文件测的是
// 滚动与收藏，不测画线，但**必须**把这两个端点 mock 掉 —— 否则它们会打真实
// HTTP，在测试进程里留下 ECONNREFUSED 的 unhandled rejection。
vi.mock("@/api/highlights", () => ({
  create: vi.fn().mockResolvedValue({}),
  list: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  patch: vi.fn().mockResolvedValue({}),
  remove: vi.fn().mockResolvedValue({ removed: 1 }),
  bulkDelete: vi.fn().mockResolvedValue({ removed: 0 }),
  resolve: vi.fn().mockResolvedValue({ changed: 0 }),
  counts: vi.fn().mockResolvedValue({}),
  signedExportUrl: vi.fn(async () => "/api/v1/highlights/export?e=1&u=x&n=y&s=z"),
}));

vi.mock("@/api/content", () => ({
  listSpaces: vi.fn(),
  getSpaceTree: vi.fn(),
  getNode: vi.fn(),
  getBacklinks: vi.fn(),
  getNodeTags: vi.fn(),
  setStar: vi.fn(),
  search: vi.fn(),
  listTags: vi.fn(),
  getTagNodes: vi.fn(),
  listStarred: vi.fn(),
  getGraph: vi.fn(),
}));

// 顶栏的积分余额徽标在 auth.user 存在时立刻拉商店概览（AppHeader 的
// immediate watch）。不 mock 就会打真实 HTTP，在测试进程里留下
// ECONNREFUSED 的 unhandled rejection——与上面 highlights 同理。
vi.mock("@/api/shop", () => ({
  fetchShopOverview: vi.fn().mockResolvedValue({ wallet: { balance: 0 } }),
}));

// V2.0.0：顶栏挂载时拉公共站点配置（solve 入口显隐）。与 shop 同理，
// 不 mock 就会打真实 HTTP。solve_enabled=true 让两个新导航项可见。
vi.mock("@/api/siteApi", () => ({
  getSiteConfig: vi.fn().mockResolvedValue({ site_name: "Flute", solve_enabled: true }),
}));

/** Two libraries, so "uses its own slug" is distinguishable from "uses the open one". */
const SPACES: SpaceOut[] = [
  {
    id: "space-a",
    slug: "math",
    name: "数学库",
    description: "",
    visibility: "licensed",
    node_count: 3,
    sort_order: 0,
  },
  {
    id: "space-b",
    slug: "physics",
    name: "物理库",
    description: "",
    visibility: "licensed",
    node_count: 1,
    sort_order: 1,
  },
] as unknown as SpaceOut[];

function node(overrides: Partial<NodeOut> & { id: string; title: string }): NodeOut {
  return {
    space_id: "space-a",
    parent_id: null,
    path: `${overrides.title}.md`,
    kind: "md",
    published_status: "published",
    visible_scope: "all",
    sort_order: 0,
    is_starred: false,
    backlink_count: 0,
    updated_at: null,
    properties: {},
    ...overrides,
  } as unknown as NodeOut;
}

function tag(name: string, count: number): TagOut {
  return {
    name,
    slug: name,
    parent_name: name.includes("/") ? name.split("/")[0] : null,
    depth: name.split("/").length - 1,
    node_count: count,
  } as TagOut;
}

/** A router with every route these views can navigate to, on memory history. */
function makeRouter(): Router {
  const blank = { template: "<div />" };
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", name: "home", component: blank },
      { path: "/tags", name: "tags", component: blank },
      { path: "/tags/detail", name: "tag-detail", component: blank },
      { path: "/starred", name: "starred", component: blank },
      { path: "/graph", name: "graph", component: blank },
      { path: "/learning", name: "learning", component: blank },
      { path: "/highlights", name: "highlights", component: blank },
      { path: "/s/:slug", name: "space", component: blank },
      { path: "/s/:slug/n/:nodeId", name: "doc", component: blank },
    ],
  });
}

/**
 * happy-dom 的 history.go() 是空操作：既不恢复目标条目的 state，也不派发
 * popstate（探针实测），于是 vue-router 的 back() 在测试里退不动。这是平台
 * 缺口而非产品缺陷——真实浏览器里 go() 会触发 popstate，vue-router 靠它完成
 * 后退导航。
 *
 * 按 FakeIntersectionObserver 的先例补一个最小历史栈：pushState/replaceState
 * 记录每个条目的 state 与 URL，go(delta) 恢复目标条目并派发真实 popstate，
 * 让 vue-router 自己走完后退流程。返回恢复函数，afterEach 里调用。
 */
function installHistoryStack(): () => void {
  const originalPush = window.history.pushState.bind(window.history);
  const originalReplace = window.history.replaceState.bind(window.history);
  const originalGo = window.history.go.bind(window.history);
  const entries: { state: unknown; url: string }[] = [];
  let index = -1;

  const hrefOf = (url?: string | URL | null): string =>
    url == null ? window.location.pathname + window.location.search : String(url);

  window.history.pushState = (state: unknown, _unused: string, url?: string | URL | null): void => {
    entries.splice(index + 1);
    entries.push({ state, url: hrefOf(url) });
    index = entries.length - 1;
    originalPush(state, "", url);
  };
  window.history.replaceState = (state: unknown, _unused: string, url?: string | URL | null): void => {
    // vue-router 初始化时用 replaceState 写第一条记录，把它记为栈底。
    if (index < 0) {
      entries.push({ state, url: hrefOf(url) });
      index = 0;
    } else {
      entries[index] = { state, url: hrefOf(url) };
    }
    originalReplace(state, "", url);
  };
  window.history.go = (delta?: number): void => {
    const step = delta ?? 0;
    if (step === 0) return;
    const target = index + step;
    if (target < 0 || target >= entries.length) return;
    index = target;
    const entry = entries[index]!;
    originalReplace(entry.state, "", entry.url);
    window.dispatchEvent(new PopStateEvent("popstate", { state: entry.state }));
  };

  return () => {
    window.history.pushState = originalPush;
    window.history.replaceState = originalReplace;
    window.history.go = originalGo;
  };
}

let pinia: Pinia;
let router: Router;
let restoreHistory: (() => void) | null = null;

beforeEach(async () => {
  localStorage.clear();
  // web history 用例会在 window.history.state 留下 back!=null 的脏状态，
  // 让下一个用例的 goBack 误判「有上一页」。先清干净，再补历史栈。
  window.history.replaceState(null, "", "/");
  restoreHistory = installHistoryStack();
  pinia = createPinia();
  setActivePinia(pinia);
  router = makeRouter();

  // Every mocked endpoint needs a RESOLVED default. A bare `vi.fn()` resolves to
  // undefined, and the stores assign that straight into `spaces` / `tags` /
  // `flatNodes` -- after which the first render throws on `.length` or on iterating
  // a non-array. The resulting failure looks like a component bug but is a harness
  // bug, and it hides whatever the test actually meant to assert. Individual tests
  // override the ones they care about.
  vi.mocked(contentApi.listSpaces).mockResolvedValue(SPACES);
  vi.mocked(contentApi.listTags).mockResolvedValue([]);
  vi.mocked(contentApi.listStarred).mockResolvedValue([]);
  vi.mocked(contentApi.getTagNodes).mockResolvedValue({ tag: "", nodes: [] });
  vi.mocked(contentApi.getGraph).mockResolvedValue({ nodes: [], edges: [] });
  vi.mocked(contentApi.getBacklinks).mockResolvedValue([]);
  vi.mocked(contentApi.getNodeTags).mockResolvedValue([]);
  vi.mocked(contentApi.getSpaceTree).mockResolvedValue({
    space: SPACES[0],
    nodes: [],
  } as never);

  await router.push("/");
  await router.isReady();
});

afterEach(() => {
  vi.useRealTimers();
  vi.clearAllMocks();
  localStorage.clear();
  restoreHistory?.();
  restoreHistory = null;
});

// ---------------------------------------------------------------------------
// Bug 7 -- the tag cloud is clickable and reaches a real list
// ---------------------------------------------------------------------------

describe("标签云点击（Bug 7）", () => {
  /**
   * Mount the tag cloud with its data coming from the endpoint stub.
   *
   * Assigning `store.tags` before mounting does not work: `onMounted` calls
   * `loadTags()`, which overwrites whatever was pre-set with the stub's return
   * value. Feeding the stub is the only way to control what the cloud renders.
   *
   * Args:
   *   tags: the tags the endpoint should report.
   *
   * Returns:
   *   The mounted TagsView wrapper.
   */
  async function mountTags(tags: TagOut[]): Promise<VueWrapper> {
    vi.mocked(contentApi.listTags).mockResolvedValue(tags);
    const TagsView = (await import("@/views/TagsView.vue")).default;
    const wrapper: VueWrapper = mount(TagsView, {
      global: { plugins: [pinia, router] },
    });
    await vi.waitFor(() => {
      expect(wrapper.findAll("button.tag-chip").length).toBe(tags.length);
    });
    return wrapper;
  }

  it("标签渲染为可点击按钮而非无行为的 span", async () => {
    const wrapper = await mountTags([tag("重点", 4), tag("数学/分析", 3)]);

    const chips = wrapper.findAll("button.tag-chip");
    // The reported defect was a span with a pointer cursor and no handler, so the
    // element type is the assertion: a span would render nothing clickable here.
    expect(chips.length).toBe(2);
    expect(wrapper.findAll("span.tag-chip").length).toBe(0);
    wrapper.unmount();
  });

  it("点击层级标签跳转时完整保留斜杠", async () => {
    const wrapper = await mountTags([tag("数学/分析", 3)]);

    await wrapper.find("button.tag-chip").trigger("click");
    await vi.waitFor(() => {
      expect(router.currentRoute.value.name).toBe("tag-detail");
    });

    // A `:tag` path param would have made this route unresolvable, because the
    // slash splits into an extra segment. The query carries it verbatim.
    expect(router.currentRoute.value.query.tag).toBe("数学/分析");
    expect(router.currentRoute.value.path).toBe("/tags/detail");
    wrapper.unmount();
  });

  it("v2.0.6：切换书籍后按该书重查词云，计数来自服务端", async () => {
    const { useReaderStore } = await import("@/stores/reader");
    const store = useReaderStore();
    store.spaces = SPACES;
    vi.mocked(contentApi.listTags).mockResolvedValue([tag("重点", 4)]);
    const TagsView = (await import("@/views/TagsView.vue")).default;
    const wrapper: VueWrapper = mount(TagsView, {
      global: { plugins: [pinia, router] },
    });
    await vi.waitFor(() => {
      expect(wrapper.findAll("button.tag-chip").length).toBe(1);
    });
    // 默认全部书籍：不带 space 参数（旧行为不变）。
    expect(contentApi.listTags).toHaveBeenCalledWith(undefined);

    vi.mocked(contentApi.listTags).mockResolvedValue([tag("力学专题", 2)]);
    const select = wrapper.find("select.stub-select");
    expect(select.exists()).toBe(true);
    await select.setValue("physics");
    await vi.waitFor(() => {
      expect(contentApi.listTags).toHaveBeenCalledWith("physics");
    });
    await vi.waitFor(() => {
      expect(wrapper.find("button.tag-chip").text()).toContain("力学专题");
    });
    wrapper.unmount();
  });

  it("v2.0.6：选书后点标签，详情页链接带上该书 slug", async () => {
    const { useReaderStore } = await import("@/stores/reader");
    useReaderStore().spaces = SPACES;
    const wrapper = await mountTags([tag("数学/分析", 3)]);
    await wrapper.find("select.stub-select").setValue("math");
    await vi.waitFor(() => {
      expect(contentApi.listTags).toHaveBeenCalledWith("math");
    });
    // 切书会短暂进入加载态（云面换成 spinner），等词重新渲染出来再点。
    await vi.waitFor(() => {
      expect(wrapper.findAll("button.tag-chip").length).toBe(1);
    });
    await wrapper.find("button.tag-chip").trigger("click");
    await vi.waitFor(() => {
      expect(router.currentRoute.value.name).toBe("tag-detail");
    });
    expect(router.currentRoute.value.query.tag).toBe("数学/分析");
    expect(router.currentRoute.value.query.space).toBe("math");
    wrapper.unmount();
  });
});

describe("标签详情页（Bug 7）", () => {
  it("从查询参数取标签并向服务端请求该标签的笔记", async () => {
    vi.mocked(contentApi.getTagNodes).mockResolvedValue({
      tag: "数学/分析",
      nodes: [node({ id: "n1", title: "极限与连续" })],
    });

    const TagDetailView = (await import("@/views/TagDetailView.vue")).default;
    await router.push({ name: "tag-detail", query: { tag: "数学/分析" } });
    const wrapper: VueWrapper = mount(TagDetailView, {
      global: { plugins: [pinia, router] },
    });

    await vi.waitFor(() => {
      expect(contentApi.getTagNodes).toHaveBeenCalled();
    });
    // The exact-name contract: 数学 must not also pull in 数学/分析.
    expect(contentApi.getTagNodes).toHaveBeenCalledWith("数学/分析");
    await nextTick();
    expect(wrapper.findAll(".tag-row").length).toBe(1);
    expect(wrapper.text()).toContain("极限与连续");
    wrapper.unmount();
  });

  it("v2.0.6：查询参数带 space 时详情页只向服务端要该书的笔记", async () => {
    vi.mocked(contentApi.getTagNodes).mockResolvedValue({
      tag: "数学/分析",
      nodes: [node({ id: "n1", title: "极限与连续" })],
    });

    const TagDetailView = (await import("@/views/TagDetailView.vue")).default;
    await router.push({ name: "tag-detail", query: { tag: "数学/分析", space: "math" } });
    const wrapper: VueWrapper = mount(TagDetailView, {
      global: { plugins: [pinia, router] },
    });
    await vi.waitFor(() => {
      expect(contentApi.getTagNodes).toHaveBeenCalledWith("数学/分析", "math");
    });
    wrapper.unmount();
  });

  it("点击列表中的笔记进入其所属知识库的详情页", async () => {
    vi.mocked(contentApi.getTagNodes).mockResolvedValue({
      tag: "物理",
      // Deliberately in the OTHER library, not the one that is "current".
      nodes: [node({ id: "n9", title: "力学", space_id: "space-b" })],
    });

    const { useReaderStore } = await import("@/stores/reader");
    const store = useReaderStore();
    store.spaces = SPACES;
    store.currentSpaceSlug = "math";

    const TagDetailView = (await import("@/views/TagDetailView.vue")).default;
    await router.push({ name: "tag-detail", query: { tag: "物理" } });
    const wrapper: VueWrapper = mount(TagDetailView, {
      global: { plugins: [pinia, router] },
    });
    await vi.waitFor(() => expect(wrapper.findAll(".tag-row").length).toBe(1));

    await wrapper.find(".tag-row").trigger("click");
    await vi.waitFor(() => {
      expect(router.currentRoute.value.name).toBe("doc");
    });

    // Resolved from the note's own space_id. Using currentSpaceSlug would give
    // `/s/math/n/n9`, which renders and then 404s on reload.
    expect(router.currentRoute.value.params).toEqual({ slug: "physics", nodeId: "n9" });
    wrapper.unmount();
  });

  it("列表为空时给出可行动的提示而不是空白", async () => {
    vi.mocked(contentApi.getTagNodes).mockResolvedValue({ tag: "不存在", nodes: [] });

    const TagDetailView = (await import("@/views/TagDetailView.vue")).default;
    await router.push({ name: "tag-detail", query: { tag: "不存在" } });
    const wrapper: VueWrapper = mount(TagDetailView, {
      global: { plugins: [pinia, router] },
    });
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain("没有笔记使用");
    });
    wrapper.unmount();
  });
});

// ---------------------------------------------------------------------------
// Bug 8 -- the collection lives in the navigation and spans libraries
// ---------------------------------------------------------------------------

describe("收藏夹（Bug 8）", () => {
  it("收藏夹作为独立路由存在，与标签、图谱同级", async () => {
    const names = router.getRoutes().map((r) => r.name);
    expect(names).toContain("starred");
    expect(names).toContain("tags");
    expect(names).toContain("graph");
  });

  it("「学习」折叠按钮展开后含收藏夹入口", async () => {
    const { useAuthStore } = await import("@/stores/auth");
    const auth = useAuthStore();
    auth.user = {
      id: "u1",
      email: "demo@example.com",
      role: "user",
      license_status: "active",
      license_expire_at: null,
    };

    const AppHeader = (await import("@/components/layout/AppHeader.vue")).default;
    const wrapper: VueWrapper = mount(AppHeader, {
      global: { plugins: [pinia, router] },
      stubs: { NAvatar: true, NTag: true, NDropdown: true },
    });
    await nextTick();

    const currentGroup = () =>
      wrapper.findAll(".app-header__nav-cluster.is-current .app-header__nav-item").map((n) => n.text());
    const folded = currentGroup();
    expect(wrapper.find('[data-test="header-nav-read"]').text()).toBe("阅读");
    expect(folded).toContain("学习");
    expect(folded).toContain("图谱和标签");
    expect(folded).not.toContain("收藏");

    await wrapper.find('[data-test="header-nav-learn"]').trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.name).toBe("learning");
    const labels = currentGroup();
    expect(wrapper.find('[data-test="header-nav-read"]').text()).toBe("阅读");
    expect(labels).toEqual(expect.arrayContaining(["我的学习", "收藏", "划线", "我的图表"]));
    await wrapper.find('[data-test="header-nav-starred"]').trigger("click");
    await vi.waitFor(() => {
      expect(router.currentRoute.value.name).toBe("starred");
    });
    wrapper.unmount();
  });

  it("学组随路由在折叠、学习子项、图谱标签三套按钮间切换", async () => {
    const router = makeRouter();
    await router.push("/");
    await router.isReady();
    const pinia = createPinia();
    setActivePinia(pinia);
    const AppHeader = (await import("@/components/layout/AppHeader.vue")).default;
    const wrapper: VueWrapper = mount(AppHeader, {
      global: { plugins: [pinia, router] },
      stubs: { NAvatar: true, NTag: true, NDropdown: true },
    });
    const labels = () =>
      wrapper.findAll(".app-header__nav-cluster.is-current .app-header__nav-item").map((n) => n.text());
    await nextTick();
    expect(labels()).toEqual(expect.arrayContaining(["学习", "图谱和标签"]));
    expect(wrapper.find('[data-test="header-nav-read"]').text()).toBe("阅读");
    expect(labels()).not.toContain("我的学习");

    await wrapper.find('[data-test="header-nav-graph-tags"]').trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.name).toBe("graph");
    expect(labels()).toEqual(expect.arrayContaining(["图谱", "标签"]));
    expect(wrapper.find('[data-test="header-nav-read"]').text()).toBe("阅读");
    await router.push("/");
    await flushPromises();

    await router.push({ name: "learning" });
    await flushPromises();
    expect(labels()).toEqual(expect.arrayContaining(["我的学习", "收藏", "划线", "我的图表"]));
    expect(wrapper.find('[data-test="header-nav-read"]').text()).toBe("阅读");
    expect(labels()).not.toContain("图谱和标签");

    await router.push({ name: "graph" });
    await flushPromises();
    expect(labels()).toEqual(expect.arrayContaining(["图谱", "标签"]));
    expect(labels()).not.toContain("图谱和标签");

    await router.push({ name: "tag-detail", query: { tag: "数学" } });
    await flushPromises();
    expect(wrapper.find('[data-test="header-nav-tags"]').attributes("data-active")).toBe("true");

    await router.push({ name: "doc", params: { slug: "math", nodeId: "n1" } });
    await flushPromises();
    expect(labels()).toEqual(expect.arrayContaining(["学习", "图谱和标签"]));
    expect(labels()).not.toContain("我的学习");
    expect(wrapper.find('[data-test="header-nav-read"]').attributes("data-active")).toBe("true");
    wrapper.unmount();
  });

  it("返回按钮严格返回上一页（router.back）：标签页进的文档回到标签页，首页置灰", async () => {
    const { useAuthStore } = await import("@/stores/auth");
    const auth = useAuthStore();
    auth.user = {
      id: "u1",
      email: "demo@example.com",
      role: "user",
      license_status: "active",
      license_expire_at: null,
    };

    const AppHeader = (await import("@/components/layout/AppHeader.vue")).default;
    const wrapper: VueWrapper = mount(AppHeader, {
      global: { plugins: [pinia, router] },
      stubs: { NAvatar: true, NTag: true, NDropdown: true },
    });
    await nextTick();

    const back = wrapper.find("[data-test='header-back']");
    expect(back.exists()).toBe(true);
    // 按钮在导航（首页标签）左侧。
    const nav = wrapper.find(".app-header__nav");
    expect(back.element.compareDocumentPosition(nav.element) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    // 真实浏览路径：首页 → 标签页 → 文档。返回应回到**标签页**（上一页），
    // 而不是按路由名硬跳该书目录。
    // goBack 读 window.history.state.back，这只有 web history 会维护；
    // memory history 不写浏览器历史，测不出「严格上一页」语义。
    const vr = await import("vue-router");
    const webRouter = vr.createRouter({
      history: vr.createWebHistory(),
      routes: [
        { path: "/", name: "home", component: { template: "<div />" } },
        { path: "/tags", name: "tags", component: { template: "<div />" } },
        { path: "/s/:slug/n/:nodeId", name: "doc", component: { template: "<div />" } },
      ],
    });
    await webRouter.push("/");
    await webRouter.isReady();
    await webRouter.push({ name: "tags" });
    await webRouter.push({ name: "doc", params: { slug: "math", nodeId: "n1" } });
    const webWrapper = mount(AppHeader, {
      global: { plugins: [pinia, webRouter] },
      stubs: { NAvatar: true, NTag: true, NDropdown: true },
    });
    await nextTick();
    const webBack = webWrapper.find("[data-test='header-back']");
    expect((webBack.element as HTMLButtonElement).disabled).toBe(false);
    await webBack.trigger("click");
    await vi.waitFor(() => expect(webRouter.currentRoute.value.name).toBe("tags"));

    await webBack.trigger("click");
    await vi.waitFor(() => expect(webRouter.currentRoute.value.name).toBe("home"));
    await nextTick();
    expect((webBack.element as HTMLButtonElement).disabled).toBe(true);
    webWrapper.unmount();
    wrapper.unmount();
  });

  it("返回按钮无浏览历史（直链进入）时兜底回首页", async () => {
    // 全新 router：第一条历史记录就是文档页，没有“上一页”可退。
    const fresh = makeRouter();
    await fresh.push({ name: "doc", params: { slug: "math", nodeId: "n1" } });
    await fresh.isReady();

    const AppHeader = (await import("@/components/layout/AppHeader.vue")).default;
    const wrapper: VueWrapper = mount(AppHeader, {
      global: { plugins: [pinia, fresh] },
      stubs: { NAvatar: true, NTag: true, NDropdown: true },
    });
    await nextTick();

    const back = wrapper.find("[data-test='header-back']");
    expect((back.element as HTMLButtonElement).disabled).toBe(false);
    await back.trigger("click");
    await vi.waitFor(() => expect(fresh.currentRoute.value.name).toBe("home"));
    wrapper.unmount();
  });

  it("展示跨知识库的收藏并按笔记自身所属库跳转", async () => {
    vi.mocked(contentApi.listStarred).mockResolvedValue([
      node({ id: "s1", title: "数学笔记", space_id: "space-a" }),
      node({ id: "s2", title: "物理笔记", space_id: "space-b" }),
    ]);

    const { useReaderStore } = await import("@/stores/reader");
    const store = useReaderStore();
    store.spaces = SPACES;
    store.currentSpaceSlug = "math";

    const StarredView = (await import("@/views/StarredView.vue")).default;
    const wrapper: VueWrapper = mount(StarredView, {
      global: { plugins: [pinia, router] },
    });
    await vi.waitFor(() => expect(wrapper.findAll(".star-row__main").length).toBe(2));

    // Both libraries appear, which is the whole point of a separate view: the
    // sidebar's starred section can only show the open library.
    expect(wrapper.text()).toContain("数学笔记");
    expect(wrapper.text()).toContain("物理笔记");

    await wrapper.findAll(".star-row__main")[1]!.trigger("click");
    await vi.waitFor(() => {
      expect(router.currentRoute.value.name).toBe("doc");
    });
    expect(router.currentRoute.value.params).toEqual({ slug: "physics", nodeId: "s2" });
    wrapper.unmount();
  });

  it("取消收藏会把该笔记从列表移除并调用服务端", async () => {
    vi.mocked(contentApi.listStarred).mockResolvedValue([
      node({ id: "s1", title: "数学笔记" }),
    ]);
    vi.mocked(contentApi.setStar).mockResolvedValue({ node_id: "s1", starred: false });

    const StarredView = (await import("@/views/StarredView.vue")).default;
    const wrapper: VueWrapper = mount(StarredView, {
      global: { plugins: [pinia, router] },
    });
    await vi.waitFor(() => expect(wrapper.findAll(".star-row__main").length).toBe(1));

    // Separate control, not nested in the row button: a button inside a button is
    // invalid HTML and browsers resolve the click ambiguously.
    const unstar = wrapper.find(".star-row__unstar");
    expect(unstar.exists()).toBe(true);
    expect(unstar.element.closest(".star-row__main")).toBeNull();

    await unstar.trigger("click");
    await vi.waitFor(() => {
      expect(contentApi.setStar).toHaveBeenCalledWith("s1", false);
    });
    await nextTick();
    expect(wrapper.findAll(".star-row__main").length).toBe(0);
    wrapper.unmount();
  });
});

// ---------------------------------------------------------------------------
// Bug 3 / 5 / 6 -- the graph
// ---------------------------------------------------------------------------

/** Two nodes and one edge: `甲` cites `乙`, so the arrow must run 乙 → 甲. */
const GRAPH: GraphOut = {
  nodes: [
    { id: "a", title: "甲", kind: "md", degree: 1 },
    { id: "b", title: "乙", kind: "md", degree: 1 },
    { id: "c", title: "丙", kind: "md", degree: 1 },
  ],
  edges: [
    { source: "a", target: "b" },
    { source: "c", target: "b" },
  ],
} as unknown as GraphOut;

/**
 * happy-dom has no SVG geometry, so the CTM lookup the pan/zoom maths depends on
 * returns nothing and every coordinate transform would bail out early. Installing
 * an identity CTM keeps that code path live instead of silently no-op'ing.
 *
 * Args:
 *   wrapper: a mounted GraphView.
 */
function stubSvgGeometry(wrapper: VueWrapper): void {
  const svg = wrapper.find("svg.graph").element as unknown as Record<string, unknown>;
  svg.getScreenCTM = () => ({
    a: 1,
    inverse: () => ({ a: 1, d: 1, e: 0, f: 0 }),
  });
  // Pointer capture is what broke the zoom buttons in the first place; the calls
  // are stubbed so the tests exercise the handlers rather than the DOM API.
  svg.setPointerCapture = () => undefined;
  svg.releasePointerCapture = () => undefined;
  svg.hasPointerCapture = () => true;
  class FakePoint {
    x: number;
    y: number;
    constructor(x: number, y: number) {
      this.x = x;
      this.y = y;
    }
    matrixTransform(): { x: number; y: number } {
      return { x: this.x, y: this.y };
    }
  }
  vi.stubGlobal("DOMPoint", FakePoint);
}

async function mountGraph(): Promise<VueWrapper> {
  vi.mocked(contentApi.getGraph).mockResolvedValue(GRAPH);
  const { useReaderStore } = await import("@/stores/reader");
  const store = useReaderStore();
  store.spaces = SPACES;
  store.currentSpaceSlug = "math";

  const GraphView = (await import("@/views/GraphView.vue")).default;
  const wrapper: VueWrapper = mount(GraphView, {
    global: { plugins: [pinia, router] },
    attachTo: document.body,
  });
  await vi.waitFor(() => {
    expect(wrapper.findAll("g.graph__node").length).toBe(3);
  });
  stubSvgGeometry(wrapper);
  return wrapper;
}

/** Read the rendered centre of each node, keyed by its title. */
function nodeCentres(wrapper: VueWrapper): Map<string, { x: number; y: number }> {
  const out = new Map<string, { x: number; y: number }>();
  for (const g of wrapper.findAll("g.graph__node")) {
    const label = g.attributes("aria-label") ?? "";
    const title = label.split("，")[0] ?? "";
    const circle = g.find("circle.graph__dot");
    out.set(title, {
      x: Number(circle.attributes("cx")),
      y: Number(circle.attributes("cy")),
    });
  }
  return out;
}

describe("图谱渲染与箭头（Bug 3）", () => {
  it("节点不带 tabindex —— 黑色边框的根因", async () => {
    const wrapper = await mountGraph();
    for (const g of wrapper.findAll("g.graph__node")) {
      // `tabindex="0"` made a mouse click focus the group, and base.css only styles
      // `:focus-visible`, so the focus ring fell through to the UA default: a black
      // box around the dot AND its label.
      expect(g.attributes("tabindex")).toBeUndefined();
    }
    wrapper.unmount();
  });

  /**
   * The two edges and which node each end must sit on.
   *
   * Both edges point AT 乙 (it is the cited note in each), but they come from
   * different citing notes -- 甲 and 丙. Hard-coding one head for every line, which
   * is what this test first did, makes the second edge's assertion impossible to
   * satisfy no matter how correct the component is.
   */
  const EXPECTED_EDGES: { tail: string; head: string }[] = [
    { tail: "乙", head: "甲" },
    { tail: "乙", head: "丙" },
  ];

  it("连线带箭头，且方向为被引用笔记指向引用它的笔记", async () => {
    const wrapper = await mountGraph();
    const lines = wrapper.findAll("line.graph__edge");
    expect(lines.length).toBe(EXPECTED_EDGES.length);
    for (const line of lines) {
      // The reported defect was lines with no direction indicator at all.
      expect(String(line.attributes("marker-end"))).toContain("graph-arrow");
    }

    const centres = nodeCentres(wrapper);
    const dist = (x: number, y: number, p: { x: number; y: number }): number =>
      Math.hypot(x - p.x, y - p.y);

    // The server edge is {source: citing, target: cited}; the brief asks for the
    // arrow to run the other way, so each line's START must sit on the CITED note
    // and its END on the CITING one. Compared by proximity rather than equality
    // because the force simulation keeps moving nodes after seeding.
    lines.forEach((line, index) => {
      const expected = EXPECTED_EDGES[index]!;
      const tail = centres.get(expected.tail)!;
      const head = centres.get(expected.head)!;
      const x1 = Number(line.attributes("x1"));
      const y1 = Number(line.attributes("y1"));
      const x2 = Number(line.attributes("x2"));
      const y2 = Number(line.attributes("y2"));
      expect(
        dist(x1, y1, tail),
        `${expected.tail}→${expected.head}: start should sit on the cited note`,
      ).toBeLessThan(dist(x1, y1, head));
      expect(
        dist(x2, y2, head),
        `${expected.tail}→${expected.head}: end should sit on the citing note`,
      ).toBeLessThan(dist(x2, y2, tail));
    });
    wrapper.unmount();
  });

  it("箭头端点退到节点边缘而不是圆心，避免被圆点遮住", async () => {
    const wrapper = await mountGraph();
    const centres = nodeCentres(wrapper);
    wrapper.findAll("line.graph__edge").forEach((line, index) => {
      const head = centres.get(EXPECTED_EDGES[index]!.head)!;
      const x2 = Number(line.attributes("x2"));
      const y2 = Number(line.attributes("y2"));
      // A centre-to-centre line hides its own arrowhead under the target circle,
      // so the drawn end must stop short of the centre by at least the radius.
      expect(Math.hypot(x2 - head.x, y2 - head.y)).toBeGreaterThan(1);
    });
    wrapper.unmount();
  });
});

describe("图谱书籍下拉与知识清单（1.2 单书限定）", () => {
  it("默认选当前阅读的书取图，切书后按该书取图并可展开知识清单", async () => {
    const wrapper = await mountGraph();
    // 1.2：图谱恒为单书，初始即按当前阅读的书（math）取图，不再有无参全站调用。
    expect(contentApi.getGraph).toHaveBeenCalledWith(300, "math");
    expect(contentApi.getGraph).not.toHaveBeenCalledWith(300, undefined);

    const bookNodes = [
      node({ id: "n1", title: "数列极限", path: "02-极限/数列极限.md" }),
      node({ id: "f1", title: "02-极限", kind: "folder", path: "02-极限" }),
    ];
    vi.mocked(contentApi.getSpaceTree).mockResolvedValue({
      space: SPACES[1],
      nodes: bookNodes,
    } as never);
    vi.mocked(contentApi.getGraph).mockResolvedValue({
      nodes: [{ id: "n1", title: "数列极限", kind: "md", degree: 0 }],
      edges: [],
    } as unknown as GraphOut);

    // Drive the picker to the physics library.
    await wrapper.find("select.stub-select").setValue("physics");
    await flushPromises();
    await nextTick();

    expect(contentApi.getGraph).toHaveBeenLastCalledWith(300, "physics");
    expect(contentApi.getSpaceTree).toHaveBeenCalledWith("physics");

    // The knowledge-list toggle appears and opens the panel; folders are excluded.
    const toggle = wrapper.find(".graph-view__list-toggle");
    expect(toggle.exists()).toBe(true);
    expect(toggle.text()).toContain("1");
    await toggle.trigger("click");
    await nextTick();
    const rows = wrapper.findAll(".graph-view__booklist-row");
    expect(rows.length).toBe(1);
    expect(rows[0]!.text()).toContain("数列极限");

    // Clicking a row navigates within the SELECTED book, not the open one.
    await rows[0]!.trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.params).toEqual({ slug: "physics", nodeId: "n1" });
    wrapper.unmount();
  });

  it("下拉只有书目、无「全部书籍」，空值切换被忽略（单书限定）", async () => {
    const wrapper = await mountGraph();
    const options = wrapper.findAll("select.stub-select option").map((o) => o.text());
    expect(options).toEqual(["数学库", "物理库"]);
    expect(options).not.toContain("全部书籍");

    await wrapper.find("select.stub-select").setValue("physics");
    await flushPromises();
    expect(contentApi.getGraph).toHaveBeenLastCalledWith(300, "physics");

    // 空值（旧「全部书籍」的 value）不再触发全站取图，选择保持在 physics。
    const before = vi.mocked(contentApi.getGraph).mock.calls.length;
    await wrapper.find("select.stub-select").setValue("");
    await flushPromises();
    await nextTick();
    expect(vi.mocked(contentApi.getGraph).mock.calls.length).toBe(before);
    expect(contentApi.getGraph).toHaveBeenLastCalledWith(300, "physics");
    wrapper.unmount();
  });

  it("没有当前阅读书时默认选第一本可见书目", async () => {
    vi.mocked(contentApi.getGraph).mockResolvedValue(GRAPH);
    const { useReaderStore } = await import("@/stores/reader");
    const store = useReaderStore();
    store.spaces = SPACES;
    store.currentSpaceSlug = null;

    const GraphView = (await import("@/views/GraphView.vue")).default;
    const wrapper: VueWrapper = mount(GraphView, {
      global: { plugins: [pinia, router] },
      attachTo: document.body,
    });
    await flushPromises();
    expect(contentApi.getGraph).toHaveBeenCalledWith(300, "math");
    wrapper.unmount();
  });
});

describe("图谱缩放（Bug 5）", () => {
  /** Parse `scale(...)` out of the drawing group's transform. */
  function scaleOf(wrapper: VueWrapper): number {
    const transform = wrapper.find("svg.graph > g").attributes("transform") ?? "";
    const match = /scale\(([\d.eE+-]+)\)/.exec(transform);
    return match ? Number(match[1]) : Number.NaN;
  }

  it("滚轮事件确实绑定了监听器并改变缩放", async () => {
    const wrapper = await mountGraph();
    const before = scaleOf(wrapper);
    expect(Number.isFinite(before)).toBe(true);

    // The original defect: the listener was attached in onMounted while the canvas
    // sat behind `v-else` and had not rendered yet, so canvasRef was null and the
    // wheel was never bound. If that regresses, the scale below does not move.
    await wrapper.find("svg.graph").trigger("wheel", { deltaY: -240 });
    await nextTick();

    const after = scaleOf(wrapper);
    expect(after).toBeGreaterThan(before);
    wrapper.unmount();
  });

  it("放大与缩小按钮改变缩放倍数", async () => {
    const wrapper = await mountGraph();
    const before = scaleOf(wrapper);

    const controls = wrapper.findAll(".graph-view__ctl");
    expect(controls.length).toBe(3);

    // The buttons were dead because pointer capture on the canvas wrapper
    // retargeted the synthesised click away from them.
    await controls[0]!.trigger("click");
    await nextTick();
    expect(scaleOf(wrapper)).toBeCloseTo(before * 1.25, 5);

    await controls[1]!.trigger("click");
    await nextTick();
    expect(scaleOf(wrapper)).toBeCloseTo(before, 5);
    wrapper.unmount();
  });

  it("复位按钮恢复全图变换", async () => {
    const wrapper = await mountGraph();
    const controls = wrapper.findAll(".graph-view__ctl");
    await controls[0]!.trigger("click");
    await nextTick();

    await controls[2]!.trigger("click");
    await nextTick();
    expect(controls[2]!.text()).toContain("复位");
    // Focus mode is cleared, so all three nodes are drawn again.
    expect(wrapper.findAll("g.graph__node").length).toBe(3);
    wrapper.unmount();
  });
});

describe("图谱点击手势（Bug 3）", () => {
  /** Both halves of a tap use these coordinates, so the gesture does not "move". */
  const TAP_X = 100;
  const TAP_Y = 100;

  /**
   * Drive one full tap on a node: pointerdown on the node, pointerup on the SVG.
   *
   * The two events MUST carry the same clientX/clientY. A synthetic event with no
   * coordinates defaults to (0,0), which is 141px away from the pointerdown here --
   * well past `DRAG_THRESHOLD` -- so the component correctly reads the gesture as a
   * drag and refuses to navigate. That looks exactly like "single click stopped
   * opening notes", the very defect this test is meant to guard against.
   *
   * The pointerup goes to the SVG rather than the node on purpose: the node drag
   * path captures the pointer there, so that is where the browser really delivers
   * it. Dispatching it straight at the node would test a sequence that cannot occur.
   *
   * Args:
   *   wrapper: a mounted GraphView.
   *   title: the title prefix of the node to tap.
   */
  async function tap(wrapper: VueWrapper, title: string): Promise<void> {
    const target = wrapper
      .findAll("g.graph__node")
      .find((g) => (g.attributes("aria-label") ?? "").startsWith(title));
    expect(target, `node ${title} not rendered`).toBeTruthy();
    await target!.trigger("pointerdown", {
      button: 0,
      clientX: TAP_X,
      clientY: TAP_Y,
      pointerId: 1,
    });
    await wrapper.find("svg.graph").trigger("pointerup", {
      clientX: TAP_X,
      clientY: TAP_Y,
      pointerId: 1,
    });
  }

  it("单击节点打开对应笔记（原功能已恢复）", async () => {
    const wrapper = await mountGraph();
    vi.useFakeTimers();

    await tap(wrapper, "甲");
    // The click is delayed so a double click can cancel it; without advancing the
    // timer nothing would happen, which is the point of asserting the wait.
    expect(router.currentRoute.value.name).not.toBe("doc");

    // advanceTimersByTime runs the pending setTimeout synchronously, but the
    // router.push inside it is async -- flushing is what lets the navigation land.
    vi.advanceTimersByTime(260);
    await flushPromises();
    await nextTick();

    expect(router.currentRoute.value.name).toBe("doc");
    expect(router.currentRoute.value.params).toEqual({ slug: "math", nodeId: "a" });
    wrapper.unmount();
  });

  it("双击节点进入下一级子图而不是打开笔记", async () => {
    const wrapper = await mountGraph();
    vi.useFakeTimers();

    await tap(wrapper, "乙");
    await tap(wrapper, "乙");
    vi.advanceTimersByTime(400);
    await nextTick();

    // The pending single click was cancelled, so no navigation happened.
    expect(router.currentRoute.value.name).not.toBe("doc");
    // And the sub-graph banner appeared, with only 乙's neighbourhood drawn.
    expect(wrapper.find(".graph-view__focus").exists()).toBe(true);
    expect(wrapper.text()).toContain("子图");
    expect(wrapper.findAll("g.graph__node").length).toBe(3);

    await wrapper.find(".graph-view__focus-exit").trigger("click");
    await nextTick();
    expect(wrapper.find(".graph-view__focus").exists()).toBe(false);
    wrapper.unmount();
  });

  it("拖动过的节点不会被当成点击而跳走", async () => {
    const wrapper = await mountGraph();
    vi.useFakeTimers();

    const target = wrapper.findAll("g.graph__node")[0]!;
    await target.trigger("pointerdown", {
      button: 0,
      clientX: 100,
      clientY: 100,
      pointerId: 1,
    });
    // Move well past the drag threshold, then release.
    await wrapper.find("svg.graph").trigger("pointermove", {
      clientX: 160,
      clientY: 160,
      pointerId: 1,
    });
    await wrapper.find("svg.graph").trigger("pointerup", { pointerId: 1 });
    vi.advanceTimersByTime(400);
    await nextTick();

    expect(router.currentRoute.value.name).not.toBe("doc");
    wrapper.unmount();
  });
});

describe("图谱力导向（Bug 6）", () => {
  it("拖拽节点时钉住其位置，松手后释放", async () => {
    const wrapper = await mountGraph();

    const target = wrapper.findAll("g.graph__node")[0]!;
    await target.trigger("pointerdown", {
      button: 0,
      clientX: 100,
      clientY: 100,
      pointerId: 1,
    });
    // While dragging, the node follows the pointer: fx/fy pin it against the forces.
    const during = target.classes();
    expect(during).toContain("graph__node--dragging");

    await wrapper.find("svg.graph").trigger("pointermove", {
      clientX: 200,
      clientY: 200,
      pointerId: 1,
    });
    await wrapper.find("svg.graph").trigger("pointerup", { pointerId: 1 });
    await nextTick();

    // Released, so the layout can spread outward from the centre again rather than
    // accumulating permanently pinned nodes.
    const after = wrapper.findAll("g.graph__node")[0]!;
    expect(after.classes()).not.toContain("graph__node--dragging");
    wrapper.unmount();
  });

  it("拖拽一个节点会带动其他节点重新排布，且节点互不重叠", async () => {
    const wrapper = await mountGraph();
    const before = nodeCentres(wrapper);

    // Dragging reheats the simulation (`alphaTarget(0.3).restart()` in the node's
    // pointerdown). That is the deterministic way to get the layout moving again:
    // the previous version waited a fixed 400ms and hoped the natural cooldown had
    // not already finished, which is a race -- a cooled simulation never moves, so
    // the assertion flipped between green and red run to run.
    const dragged = wrapper.findAll("g.graph__node")[0]!;
    const draggedTitle = (dragged.attributes("aria-label") ?? "").split("，")[0] ?? "";
    await dragged.trigger("pointerdown", {
      button: 0,
      clientX: 100,
      clientY: 100,
      pointerId: 1,
    });
    await wrapper.find("svg.graph").trigger("pointermove", {
      clientX: 340,
      clientY: 280,
      pointerId: 1,
    });

    // Poll until a node the pointer NEVER touched has responded. Only live forces
    // propagate a drag outward like this; the old static ring placement could not,
    // so this is what actually distinguishes a force layout. waitFor removes the
    // timing race by asserting "eventually moves" rather than "moved within 400ms".
    await vi.waitFor(
      () => {
        const now = nodeCentres(wrapper);
        let movedOthers = 0;
        for (const [title, pos] of before) {
          if (title === draggedTitle) continue;
          const p = now.get(title)!;
          if (Math.hypot(p.x - pos.x, p.y - pos.y) > 0.5) movedOthers += 1;
        }
        expect(movedOthers).toBeGreaterThan(0);
      },
      { timeout: 3000, interval: 25 },
    );

    await wrapper.find("svg.graph").trigger("pointerup", {
      clientX: 340,
      clientY: 280,
      pointerId: 1,
    });
    await nextTick();

    // forceCollide is what stops dots sitting on top of each other. Asserted after
    // the drag, once the layout has had a live simulation to spread through.
    const after = nodeCentres(wrapper);
    const titles = [...after.keys()];
    for (let i = 0; i < titles.length; i += 1) {
      for (let j = i + 1; j < titles.length; j += 1) {
        const p = after.get(titles[i]!)!;
        const q = after.get(titles[j]!)!;
        expect(Math.hypot(p.x - q.x, p.y - q.y)).toBeGreaterThan(4);
      }
    }
    wrapper.unmount();
  });
});

// ---------------------------------------------------------------------------
// Bug 2 -- the note's own scroll region and the floating star
// ---------------------------------------------------------------------------

describe("笔记页滚动与浮动收藏（Bug 2）", () => {
  /** Captured so a test can drive the observer directly. */
  let observerCallback: IntersectionObserverCallback | null;

  beforeEach(() => {
    observerCallback = null;
    class FakeIntersectionObserver {
      constructor(cb: IntersectionObserverCallback) {
        observerCallback = cb;
      }
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
      takeRecords(): IntersectionObserverEntry[] {
        return [];
      }
    }
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
  });

  async function mountDoc(): Promise<VueWrapper> {
    const { useReaderStore } = await import("@/stores/reader");
    const store = useReaderStore();
    store.spaces = SPACES;
    store.currentSpaceSlug = "math";
    store.flatNodes = [
      node({ id: "n1", title: "极限与连续" }),
      node({ id: "n2", title: "导数", sort_order: 1 }),
    ];
    // Seeding `activeNodeId` makes the view's own `open()` return early, so the
    // document is already loaded and no API mock is needed for this test.
    store.activeNodeId = "n1";
    store.doc = {
      id: "n1",
      title: "极限与连续",
      path: "数学分析/极限与连续.md",
      body: "# 极限\n\n正文内容。",
      body_sha256: "abc123",
      truncated: false,
      word_count: 700,
      updated_at: null,
      is_starred: false,
      properties: {},
    } as never;
    store.docTags = ["数学/分析"];
    store.backlinks = [];

    const DocView = (await import("@/views/DocView.vue")).default;
    const wrapper: VueWrapper = mount(DocView, {
      props: { slug: "math", nodeId: "n1" },
      global: { plugins: [pinia, router] },
      attachTo: document.body,
    });
    await nextTick();
    return wrapper;
  }

  it("标题与正文同处一个滚动区块，而不是标题被固定", async () => {
    const wrapper = await mountDoc();
    const scroller = wrapper.find(".doc-view__scroller");
    expect(scroller.exists()).toBe(true);
    // Both the head and the body live inside the scroller, so reading a long note
    // carries the title away instead of pinning it.
    expect(scroller.find(".doc-view__article-head").exists()).toBe(true);
    expect(scroller.find(".doc-view__content").exists()).toBe(true);
    expect(scroller.find(".doc-view__prevnext").exists()).toBe(true);
    wrapper.unmount();
  });

  it("收藏按钮在流内默认存在，浮动副本默认不出现", async () => {
    const wrapper = await mountDoc();
    expect(wrapper.find(".doc-view__star").exists()).toBe(true);
    expect(wrapper.find(".doc-view__star-float").exists()).toBe(false);
    wrapper.unmount();
  });

  it("原按钮向上滚出后出现浮动收藏按钮", async () => {
    const wrapper = await mountDoc();
    expect(observerCallback).toBeTruthy();

    // happy-dom reports every rect as zero, so the scroller's top edge is 0 and a
    // negative top means "scrolled out above" -- exactly the case that must float.
    observerCallback!(
      [
        {
          isIntersecting: false,
          boundingClientRect: { top: -40 },
        } as unknown as IntersectionObserverEntry,
      ],
      {} as IntersectionObserver,
    );
    await nextTick();

    const floating = wrapper.find(".doc-view__star-float");
    expect(floating.exists()).toBe(true);
    // Kept out of the tab order: the in-flow button is still the accessible one,
    // and two controls for one action would be a duplicate stop for keyboard users.
    expect(floating.attributes("tabindex")).toBe("-1");
    expect(floating.attributes("aria-hidden")).toBe("true");

    await floating.trigger("click");
    await vi.waitFor(() => {
      expect(contentApi.setStar).toHaveBeenCalledWith("n1", true);
    });
    wrapper.unmount();
  });

  it("笔记短于视口时不因底部裁切而误触发浮动", async () => {
    const wrapper = await mountDoc();

    // Not intersecting because the note is SHORTER than the viewport, so the
    // button is below the visible bottom -- top is positive. Floating the star
    // here would cover a title that is plainly on screen.
    observerCallback!(
      [
        {
          isIntersecting: false,
          boundingClientRect: { top: 400 },
        } as unknown as IntersectionObserverEntry,
      ],
      {} as IntersectionObserver,
    );
    await nextTick();

    expect(wrapper.find(".doc-view__star-float").exists()).toBe(false);
    wrapper.unmount();
  });

  it("v2.0.6：收藏按钮在标签行内、排在所有标签最前面", async () => {
    const wrapper = await mountDoc();
    const tagsRow = wrapper.find(".doc-view__tags");
    expect(tagsRow.exists()).toBe(true);
    const children = tagsRow.element.children;
    expect(children[0]?.classList.contains("doc-view__star")).toBe(true);
    expect(children[1]?.classList.contains("doc-view__tag")).toBe(true);
    wrapper.unmount();
  });

  it("v2.0.6：没有标签时收藏按钮仍然显示（行恒显）", async () => {
    const wrapper = await mountDoc();
    const { useReaderStore } = await import("@/stores/reader");
    useReaderStore().docTags = [];
    await nextTick();
    expect(wrapper.find(".doc-view__tags").exists()).toBe(true);
    expect(wrapper.find(".doc-view__star").exists()).toBe(true);
    expect(wrapper.find(".doc-view__tag").exists()).toBe(false);
    wrapper.unmount();
  });

  it("笔记页的标签可点击并进入该标签的列表", async () => {
    const wrapper = await mountDoc();
    const tagButton = wrapper.find(".doc-view__tag");
    expect(tagButton.exists()).toBe(true);

    await tagButton.trigger("click");
    await vi.waitFor(() => {
      expect(router.currentRoute.value.name).toBe("tag-detail");
    });
    expect(router.currentRoute.value.query.tag).toBe("数学/分析");
    wrapper.unmount();
  });
});
