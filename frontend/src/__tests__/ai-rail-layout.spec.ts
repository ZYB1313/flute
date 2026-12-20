/**
 * 1.2.1 任务七：边栏加宽 + 主区让位的接线契约。
 *
 * happy-dom 不做布局，这里钉住「类名/令牌/旗标通路」这些装配面：
 * - 右栏宽度用 --w-ai-rail 令牌（加宽），不再是写死的 420px；
 * - AiDock 开合（宽屏）写 ui.aiRailOpen，小屏恒 false；
 * - ReaderLayout 主区按旗标挂 --ai-open 类（padding-right 让位）；
 * - 令牌与让位规则真实存在于样式源（纯几何由 e2e 真机量）。
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { createPinia, setActivePinia } from "pinia";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";

function src(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf-8");
}

/** 可控 matchMedia（与 responsive-shell.spec 同款）：驱动 isCompact。 */
const mediaState = { queries: new Map<string, boolean>() };
function installMatchMedia(): void {
  vi.stubGlobal("matchMedia", (query: string) => ({
    get matches() {
      return mediaState.queries.get(query) ?? false;
    },
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => true,
    onchange: null,
  }));
}
async function setCompact(compact: boolean): Promise<void> {
  mediaState.queries.set("(max-width: 900px)", compact);
  const { __resetViewportForTests } = await import("@/composables/useViewport");
  __resetViewportForTests();
}

vi.mock("@/api/aiStream", () => ({ streamChat: vi.fn() }));
// 行为用例挂载真实 DocView：渲染器替身渲染真标题（TOC 由标题派生），
// 画线/内容端点全部替身，测试进程不打真实 HTTP。
vi.mock("@/components/doc/MarkdownRenderer.vue", () => ({
  default: {
    name: "MarkdownRenderer",
    props: ["body", "sha256", "truncated", "crossSpaceLinks", "docPath"],
    emits: ["rendered", "math-hydrated"],
    template:
      '<div class="stub-markdown"><h1>极限</h1><h2>定义</h2><p>正文。</p></div>',
    mounted(this: { $emit: (e: string, el: HTMLElement) => void; $el: HTMLElement }) {
      this.$emit("rendered", this.$el);
    },
  },
}));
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
  listSpaces: vi.fn().mockResolvedValue([]),
  getSpaceTree: vi.fn().mockResolvedValue({ space: null, nodes: [] }),
  getNode: vi.fn(),
  getBacklinks: vi.fn().mockResolvedValue([]),
  getNodeTags: vi.fn().mockResolvedValue([]),
  setStar: vi.fn().mockResolvedValue({}),
  search: vi.fn().mockResolvedValue({ items: [] }),
  listTags: vi.fn().mockResolvedValue([]),
  getTagNodes: vi.fn().mockResolvedValue({ tag: "", nodes: [] }),
  listStarred: vi.fn().mockResolvedValue([]),
  getGraph: vi.fn().mockResolvedValue({ nodes: [], edges: [] }),
}));
vi.mock("@/api/feynman", () => ({
  LEVEL_LABELS: { beginner: "入门", intermediate: "进阶", advanced: "精通" },
  PERSONA_LABELS: { student: "好奇的学生", teacher: "循循善诱的教师" },
  DEFAULT_PERSONA: "student",
  DEFAULT_GUIDE: "exam",
  GUIDE_LABELS: { exam: "备考复习", explore: "深度探索" },
  GUIDE_HINT: "深度探索模式下，AI 会更多地引导用户理解概念；备考复习模式下，AI 会更多地引导用户练习解题",
  MIN_QUESTIONS: 3,
  MAX_QUESTIONS: 10,
  DEFAULT_QUESTIONS: 6,
  SEVERITY_VALUES: ["错误", "未作答", "讲后仍未通过", "含糊", "部分正确"],
  streamFeynmanTurn: vi.fn(),
  fetchDashboard: vi.fn(),
  fetchReviewDue: vi.fn(),
  signedExportUrl: vi.fn(async () => "/api/v1/learning/export"),
  purgeLearningData: vi.fn(),
}));
vi.mock("@/api/quiz", () => ({
  QUIZ_LEVEL_LABELS: { understand: "概念辨析", apply: "知识应用", integrate: "综合运用" },
  fetchQuizBlueprint: vi.fn(() => Promise.resolve(null)),
  SESSION_TYPE_LABELS: { diagnostic: "诊断", specialized: "专项", review: "复习" },
  streamQuiz: vi.fn(),
  submitQuizAttempt: vi.fn(),
  addToReviewQueue: vi.fn(),
  fetchMastery: vi.fn(),
  newSubmissionId: vi.fn(() => "sub-1"),
}));
vi.mock("naive-ui", () => ({
  useMessage: () => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() }),
  NButton: { name: "NButton", props: ["type", "size", "disabled", "loading", "secondary", "quaternary", "text"], emits: ["click"], template: '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>' },
  NInput: { name: "NInput", props: ["value", "type", "placeholder", "autosize", "disabled"], emits: ["update:value"], template: '<textarea :value="value" @input="$emit(\'update:value\', $event.target.value)"></textarea>' },
  NInputNumber: { name: "NInputNumber", props: ["value", "min", "max"], emits: ["update:value"], template: '<input type="number" :value="value" />' },
  NSelect: { name: "NSelect", props: ["value", "options", "placeholder", "filterable", "tag", "consistentMenuWidth", "maxTagCount"], emits: ["update:value"], template: '<select :value="value"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select>' },
  NSpin: { name: "NSpin", props: ["size", "show"], template: '<div class="stub-spin" />' },
  NPopconfirm: { name: "NPopconfirm", props: ["positiveText", "negativeText"], emits: ["positive-click", "negative-click"], template: '<span class="stub-popconfirm"><slot name="trigger" /><slot /></span>' },
}));

describe("边栏加宽与让位（1.2.1 任务七）", () => {
  beforeEach(() => {
    mediaState.queries.clear();
    installMatchMedia();
    setActivePinia(createPinia());
    vi.clearAllMocks();
  });
  afterEach(() => vi.unstubAllGlobals());

  it("右栏宽度用 --w-ai-rail 令牌，令牌上限大于旧 420px", () => {
    const dock = src("../components/ai/AiDock.vue");
    expect(dock).toContain("width: min(var(--w-ai-rail), 100vw)");
    const tokens = src("../styles/tokens.css");
    expect(tokens).toContain("--w-ai-rail: clamp(420px, 42vw, 560px)");
  });

  it("主区让位改 margin-right（内容盒不缩），带过渡与 reduced-motion 降级", () => {
    const layout = src("../views/ReaderLayout.vue");
    expect(layout).toContain("reader-layout__main--ai-open");
    // v1.2.4：padding 会收窄内容盒把正文挤窄；margin 只缩外盒，
    // DocView 根盒用负 margin-right 抵消回原宽，被右栏遮住的部分横向可滚。
    expect(layout).not.toContain("padding-right: var(--w-ai-rail)");
    expect(layout).toContain("margin-right: var(--w-ai-rail)");
    expect(layout).toContain("transition: margin-right");
    expect(layout).toContain("prefers-reduced-motion");
    expect(layout).toContain(":class=\"{ 'reader-layout__main--ai-open': ui.aiRailOpen }\"");
  });

  it("AiDock 宽屏展开写旗标，收起清旗标", async () => {
    await setCompact(false);
    const { useUiStore } = await import("@/stores/ui");
    const AiDock = (await import("@/components/ai/AiDock.vue")).default;
    const wrapper = mount(AiDock, { props: { slug: "book-a", chapter: "极限" } });
    const ui = useUiStore();
    expect(ui.aiRailOpen).toBe(false);

    // V2.0.1 需求2：头部三入口按钮已移除，模式改由胶囊抽屉进入；
    // 这里直接调暴露的 openTab（胶囊广播事件的落点）驱动开合。
    wrapper.vm.openTab("chat");
    await nextTick();
    expect(ui.aiRailOpen).toBe(true);

    await wrapper.find("[data-test='dock-rail-close']").trigger("click");
    expect(ui.aiRailOpen).toBe(false);
    wrapper.unmount();
  });

  it("小屏（底部抽屉）展开不写让位旗标", async () => {
    await setCompact(true);
    const { useUiStore } = await import("@/stores/ui");
    const AiDock = (await import("@/components/ai/AiDock.vue")).default;
    const wrapper = mount(AiDock, { props: { slug: "book-a", chapter: "极限" } });
    const ui = useUiStore();
    wrapper.vm.openTab("chat");
    await nextTick();
    expect(ui.aiRailOpen).toBe(false);
    wrapper.unmount();
  });

  it("V2.0.1 需求2：头部三入口按钮已删除，边栏/浮窗容器保留", async () => {
    await setCompact(false);
    const AiDock = (await import("@/components/ai/AiDock.vue")).default;
    const wrapper = mount(AiDock, { props: { slug: "book-a", chapter: "极限" } });
    expect(wrapper.find("[data-test='dock-chat']").exists()).toBe(false);
    expect(wrapper.find("[data-test='dock-feynman']").exists()).toBe(false);
    expect(wrapper.find("[data-test='dock-quiz']").exists()).toBe(false);
    // 容器仍在：openTab 展开右栏。
    wrapper.vm.openTab("chat");
    await nextTick();
    expect(wrapper.find("[data-test='ai-rail']").exists()).toBe(true);
    wrapper.unmount();
  });

  it("V2.0.1 契约接缝：命题浮窗渲染接 quiz.visible——hideWindow 真收起，showWindow 恢复", async () => {
    await setCompact(false);
    const AiDock = (await import("@/components/ai/AiDock.vue")).default;
    const { useQuizStore, __resetQuizSessionCacheForTests } = await import("@/stores/quiz");
    __resetQuizSessionCacheForTests();
    const quiz = useQuizStore();
    const wrapper = mount(AiDock, { props: { slug: "book-a", chapter: "极限" } });
    expect(wrapper.find(".quiz-modal").exists()).toBe(false);

    quiz.open("book-a", "极限");
    await nextTick();
    expect(quiz.status).not.toBe("idle");
    expect(wrapper.find(".quiz-modal").exists()).toBe(true);

    // 隐藏：会话仍在（status!=='idle'），但浮窗必须真正收起。
    quiz.hideWindow();
    await nextTick();
    expect(quiz.status).not.toBe("idle");
    expect(wrapper.find(".quiz-modal").exists()).toBe(false);

    // 重开：原样恢复，不重建会话。
    quiz.showWindow();
    await nextTick();
    expect(wrapper.find(".quiz-modal").exists()).toBe(true);

    // 浮窗关闭按钮 → 只隐藏（不 abort、不清会话）。
    await wrapper.find(".quiz-modal__close").trigger("click");
    await nextTick();
    expect(quiz.visible).toBe(false);
    expect(quiz.status).not.toBe("idle");
    expect(wrapper.find(".quiz-modal").exists()).toBe(false);
    wrapper.unmount();
    quiz.reset();
    __resetQuizSessionCacheForTests();
  });
});

describe("问答/费曼边栏展开时的索引栏联动（v1.2.4）", () => {
  it("DocView 读右栏旗标：展开时挂 ai-open 类并移除常驻索引栏", () => {
    const doc = src("../views/DocView.vue");
    expect(doc).toContain("useUiStore");
    expect(doc).toContain("doc-view--ai-open");
    expect(doc).toContain(":class=\"{ 'doc-view--ai-open': ui.aiRailOpen }\"");
    // 常驻目录用 v-if 真移除（不是 display:none 占位），空间让给正文。
    expect(doc).toContain('v-if="toc.length && !ui.aiRailOpen"');
  });

  it("正文保原宽：卡片定宽 prose-max，尾部补偿右栏同宽，根盒横向可滚", () => {
    const doc = src("../views/DocView.vue");
    const layout = src("../views/ReaderLayout.vue");
    // 让位改 margin-right：外盒缩进右栏底下，overflow:hidden 的裁切线
    // 移到右栏左缘——内容盒不收窄，正文宽度与未开右栏时一致。
    expect(layout).toContain("margin-right: var(--w-ai-rail)");
    expect(doc).toContain(".doc-view--ai-open {");
    // 尾部 padding 补偿右栏同宽：制造恰好 RAIL 的滚动行程，
    // 被右栏遮住的正文能横向滚进可视区；纵向仍锁死（正文自带滚动器）。
    expect(doc).toContain("padding-right: calc(var(--sp-5) + var(--w-ai-rail));");
    expect(doc).toContain("overflow-x: auto;");
    expect(doc).toContain("overflow-y: hidden;");
    // 卡片钉死 prose-max（不随让位收缩），与未开右栏时同宽。
    expect(doc).toContain(".doc-view--ai-open .doc-view__article {");
    expect(doc).toContain("flex: 0 0 var(--prose-max);");
    expect(doc).toContain("max-width: var(--prose-max);");
  });

  it("右栏展开时索引改走右侧拉出面板，按钮与面板避让右栏", () => {
    const doc = src("../views/DocView.vue");
    expect(doc).toContain(".doc-view--ai-open .doc-view__toc-pull {");
    expect(doc).toContain("display: inline-flex;");
    expect(doc).toContain("right: calc(var(--w-ai-rail) + var(--sp-2));");
    expect(doc).toContain(".doc-view--ai-open .doc-view__toc-panel {");
    // v1.6 平板缝隙区间的原规则不能被删。
    expect(doc).toContain("(min-width: 901px) and (max-width: 1180px)");
  });

  it("行为：宽屏开右栏隐藏常驻目录、挂 ai-open 类，拉出面板可用；收起恢复", async () => {
    class FakeIntersectionObserver {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
      takeRecords(): IntersectionObserverEntry[] {
        return [];
      }
    }
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
    await setCompact(false);
    const pinia = createPinia();
    setActivePinia(pinia);
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", name: "home", component: { template: "<div />" } },
        { path: "/s/:slug", name: "space", component: { template: "<div />" } },
        { path: "/s/:slug/n/:nodeId", name: "doc", component: { template: "<div />" } },
        { path: "/tags/detail", name: "tag-detail", component: { template: "<div />" } },
      ],
    });
    await router.push("/s/math/n/n1");
    await router.isReady();

    const { useReaderStore } = await import("@/stores/reader");
    const { useUiStore } = await import("@/stores/ui");
    const store = useReaderStore();
    store.currentSpaceSlug = "math";
    store.flatNodes = [
      { id: "n1", title: "极限与连续", space_id: "space-a", parent_id: null, path: "数学分析/极限与连续.md", kind: "md", sort_order: 0 } as never,
    ];
    // 预置 activeNodeId 让视图自己的 open() 提前返回，文档已就位、无需内容接口。
    store.activeNodeId = "n1";
    store.doc = {
      id: "n1",
      title: "极限与连续",
      path: "数学分析/极限与连续.md",
      body: "# 极限\n\n## 定义\n\n正文。",
      body_sha256: "abc123",
      truncated: false,
      word_count: 700,
      updated_at: null,
      is_starred: false,
      properties: {},
    } as never;
    store.docTags = [];
    store.backlinks = [];

    const DocView = (await import("@/views/DocView.vue")).default;
    const wrapper: VueWrapper = mount(DocView, {
      props: { slug: "math", nodeId: "n1" },
      global: { plugins: [pinia, router] },
      attachTo: document.body,
    });
    await flushPromises();
    await nextTick();

    const ui = useUiStore();
    // 初始：常驻目录在（替身渲染器给出两个标题），未挂 ai-open 类。
    expect(wrapper.find(".doc-view__toc").exists()).toBe(true);
    expect(wrapper.find(".doc-view--ai-open").exists()).toBe(false);

    ui.setAiRailOpen(true);
    await nextTick();
    expect(wrapper.find(".doc-view").classes()).toContain("doc-view--ai-open");
    expect(wrapper.find(".doc-view__toc").exists()).toBe(false);
    // 目录入口改走右侧拉出：按钮在，点开有面板。
    const pull = wrapper.find("[data-test='toc-pull']");
    expect(pull.exists()).toBe(true);
    await pull.trigger("click");
    expect(wrapper.find("[data-test='toc-panel']").exists()).toBe(true);
    expect(wrapper.findAll("[data-test='toc-panel-item']").length).toBe(2);

    ui.setAiRailOpen(false);
    await nextTick();
    expect(wrapper.find(".doc-view").classes()).not.toContain("doc-view--ai-open");
    expect(wrapper.find(".doc-view__toc").exists()).toBe(true);
    wrapper.unmount();
  });
});
