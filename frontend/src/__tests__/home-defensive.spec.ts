/**
 * 首页防御性编程回归（2026-12-02 线上白屏事故）。
 *
 * 事故链路：后端初始态/异常返回 {code:0, data:null} → client.ts 的 unwrap
 * 用 as T 放行 null → reader store 直接赋值 → HomeView 读 .length 抛
 * TypeError → 组件树卸载白屏。catch 分支只防 reject，不防 resolve-null。
 *
 * 这里把「接口 resolve 出 null/undefined/非数组」逐一喂给 store 与组件，
 * 断言：不抛错、列表兜底为空数组、首页降级为空态而非白屏。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/content", () => ({
  listSpaces: vi.fn(),
  deleteManagedSpaces: vi.fn(),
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

vi.mock("@/api/auth", () => ({
  fetchAccess: vi.fn(),
}));

// V2.1.1：首页首屏大卡挂载即拉 GET /solve/recent。默认空三区；
// 补导出纪律：solve store 顶层 import 的全部函数都要存在。
vi.mock("@/api/solve", () => ({
  fetchSolveRecent: vi
    .fn()
    .mockResolvedValue({ problems: [], attempts: [], error_items: [] }),
  fetchSolveProblems: vi.fn(),
  checkSolveExpressions: vi.fn(),
  createSolveAttempt: vi.fn(),
  submitSolveStep: vi.fn(),
  completeSolveAttempt: vi.fn(),
  fetchSolveErrorItems: vi.fn(),
  solveErrorStep1: vi.fn(),
  solveErrorStep3: vi.fn(),
  restartSolveErrorItem: vi.fn(),
  streamSolveExplanation: vi.fn(),
  fetchSolveTrialQuota: vi.fn(),
  generateSolveCorrection: vi.fn(),
  generateSolveProblem: vi.fn(),
  fetchSolveHint: vi.fn(),
  fetchSolveErrorHint: vi.fn(),
  revealSolveSteps: vi.fn(),
  skipSolveStep: vi.fn(),
  submitSolveIdea: vi.fn(),
  // V2.2.1（需求③）：改错末步 AI 填写（补导出纪律）。
  fetchSolveCorrectAssist: vi.fn(),
}));

vi.mock("naive-ui", () => ({
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
}));

const push = vi.fn();
vi.mock("vue-router", () => ({
  useRouter: () => ({ push }),
}));

import HomeView from "@/views/HomeView.vue";
import * as contentApi from "@/api/content";
import { fetchAccess } from "@/api/auth";
import { useReaderStore } from "@/stores/reader";
import { spaceInitials } from "@/composables/useSpacePalette";

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  vi.mocked(fetchAccess).mockResolvedValue(null as never);
});

describe("reader store：接口 resolve 空值时列表兜底", () => {
  it.each([null, undefined, "oops", 42])(
    "listSpaces 返回 %s 时 spaces 兜底为空数组",
    async (bad) => {
      vi.mocked(contentApi.listSpaces).mockResolvedValue(bad as never);
      const store = useReaderStore();
      await store.loadSpaces();
      expect(store.spaces).toEqual([]);
      expect(store.spacesLoading).toBe(false);
    },
  );

  it("getSpaceTree 载荷缺 nodes 时 flatNodes 兜底且派生树可渲染", async () => {
    vi.mocked(contentApi.getSpaceTree).mockResolvedValue({ space: null } as never);
    const store = useReaderStore();
    await store.loadTree("math");
    expect(store.flatNodes).toEqual([]);
    expect(store.tree).toEqual([]);
    expect(store.folderKeys).toEqual([]);
    expect(store.currentSpace).toBeNull();
  });

  it("getSpaceTree 整体为 null 时不抛错", async () => {
    vi.mocked(contentApi.getSpaceTree).mockResolvedValue(null as never);
    const store = useReaderStore();
    await store.loadTree("math");
    expect(store.flatNodes).toEqual([]);
    expect(store.currentSpace).toBeNull();
  });

  it("反链/标签 resolve null 时兜底为空数组", async () => {
    vi.mocked(contentApi.getNode).mockResolvedValue({ id: "n1" } as never);
    vi.mocked(contentApi.getBacklinks).mockResolvedValue(null as never);
    vi.mocked(contentApi.getNodeTags).mockResolvedValue(undefined as never);
    const store = useReaderStore();
    await store.openDoc("n1");
    expect(store.backlinks).toEqual([]);
    expect(store.docTags).toEqual([]);
  });

  it("listTags resolve null 时兜底为空数组", async () => {
    vi.mocked(contentApi.listTags).mockResolvedValue(null as never);
    const store = useReaderStore();
    await store.loadTags();
    expect(store.tags).toEqual([]);
  });
});

describe("HomeView：任何空值/异常都优雅降级，绝不白屏", () => {
  it("listSpaces resolve undefined：挂载不抛错并显示空态", async () => {
    vi.mocked(contentApi.listSpaces).mockResolvedValue(undefined as never);
    const store = useReaderStore();
    const wrapper = mount(HomeView);
    await flushPromises();
    expect(store.spaces).toEqual([]);
    expect(wrapper.find(".space-card--create").exists()).toBe(true);
    expect(wrapper.text()).toContain("暂无站长提供的知识库");
    wrapper.unmount();
  });

  it("listSpaces reject：挂载不抛错并显示空态", async () => {
    vi.mocked(contentApi.listSpaces).mockRejectedValue(new Error("network down"));
    const wrapper = mount(HomeView);
    await flushPromises();
    expect(wrapper.text()).toContain("暂无站长提供的知识库");
    wrapper.unmount();
  });

  it.each([null, undefined])("store.spaces 被置为 %s 时渲染不崩溃", async (bad) => {
    const store = useReaderStore();
    store.spaces = bad as never;
    store.spacesLoading = false;
    const wrapper = mount(HomeView);
    await flushPromises();
    expect(wrapper.find(".space-card--create").exists()).toBe(true);
    expect(wrapper.text()).toContain("暂无站长提供的知识库");
    wrapper.unmount();
  });

  it("条目缺 name 时卡片仍渲染（缩写走占位字）", () => {
    const store = useReaderStore();
    store.spaces = [
      { id: "s1", slug: "math", description: "", visibility: "licensed", node_count: 1 },
    ] as never;
    store.spacesLoading = false;
    const wrapper = mount(HomeView);
    expect(wrapper.findAll(".space-card").length).toBe(2);
    wrapper.unmount();
  });
});

describe("spaceInitials：名称缺失不抛错", () => {
  it.each([undefined, null, ""])("name=%s 返回占位字「库」", (bad) => {
    expect(spaceInitials(bad as never)).toBe("库");
  });
});
