/**
 * V2.0.0 T3：首页「管理知识库」接线测试。
 *
 * 产品硬要求：
 * - 管理入口在首页头部，进入管理态后只有「我拥有的自建库」可勾选；
 * - 删除必须二次确认，取消不删；
 * - 删除成功后刷新列表并退出管理态；失败给出人话原因且不退出。
 *
 * 这些是 typecheck 看不见的装配细节，只能挂载真实组件断言 DOM。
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

// V2.1.1：首页首屏大卡挂载即拉 GET /solve/recent（solve store.loadRecent）。
// 不 mock 会打真实 HTTP；默认空三区，管理态用例不受大卡影响。
// 补导出纪律：solve store 顶层 import 的全部函数都要在工厂里存在，
// 漏一个会在模块装配阶段直接抛错。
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

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import HomeView from "@/views/HomeView.vue";
import * as contentApi from "@/api/content";
import { fetchAccess } from "@/api/auth";
import { useReaderStore } from "@/stores/reader";

function src(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf-8");
}

const MINE = {
  id: "s-mine",
  slug: "my-abc",
  name: "我的自建库",
  description: "",
  visibility: "private",
  node_count: 3,
  is_owner: true,
};
const MINE2 = {
  id: "s-mine2",
  slug: "my-def",
  name: "另一本自建",
  description: "",
  visibility: "private",
  node_count: 1,
  is_owner: true,
};
const OPERATOR = {
  id: "s-op",
  slug: "math",
  name: "站长的高数",
  description: "",
  visibility: "licensed",
  node_count: 12,
  is_owner: false,
};

function mountHome(spaces: unknown[] = [MINE, MINE2, OPERATOR]) {
  const store = useReaderStore();
  store.spaces = spaces as never;
  store.spacesLoading = false;
  return mount(HomeView);
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  vi.mocked(fetchAccess).mockResolvedValue(null as never);
});

describe("管理态开关", () => {
  it("默认不显示操作条；点「管理知识库」进入，按钮变「完成」", async () => {
    const wrapper = mountHome();
    expect(wrapper.find('[data-test="home-manage-bar"]').exists()).toBe(false);
    await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
    expect(wrapper.find('[data-test="home-manage-bar"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="home-manage-toggle"]').text()).toBe("完成");
    wrapper.unmount();
  });

  it("再点「完成」退出管理态并清空勾选", async () => {
    const wrapper = mountHome();
    await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
    const cards = wrapper.findAll(".space-card");
    await cards[1]!.trigger("click"); // 第一张是自建入口卡，第二张才是 MINE
    expect(wrapper.find('[data-test="home-manage-count"]').text()).toContain("已选 1");
    await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
    expect(wrapper.find('[data-test="home-manage-bar"]').exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("勾选范围：仅自有自建库", () => {
  it("只有 is_owner 的库显示复选标记；站长书不可选", async () => {
    const wrapper = mountHome();
    await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
    const checks = wrapper.findAll('[data-test="home-manage-check"]');
    expect(checks.length).toBe(2);
    const cards = wrapper.findAll(".space-card");
    // cards[0]=自建入口，cards[1]=MINE，cards[2]=MINE2，cards[3]=OPERATOR
    expect(cards[3]!.classes()).toContain("space-card--locked");
    await cards[3]!.trigger("click");
    expect(wrapper.find('[data-test="home-manage-count"]').text()).toContain("已选 0");
    wrapper.unmount();
  });

  it("管理态点自有卡片=勾选而非跳转；再点取消", async () => {
    const wrapper = mountHome();
    await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
    const cards = wrapper.findAll(".space-card");
    await cards[1]!.trigger("click");
    expect(push).not.toHaveBeenCalled();
    expect(cards[1]!.classes()).toContain("space-card--selected");
    await cards[1]!.trigger("click");
    expect(cards[1]!.classes()).not.toContain("space-card--selected");
    wrapper.unmount();
  });

  it("普通态点卡片仍是打开阅读", async () => {
    const wrapper = mountHome();
    const cards = wrapper.findAll(".space-card");
    await cards[1]!.trigger("click");
    expect(push).toHaveBeenCalledWith({ name: "space", params: { slug: "my-abc" } });
    wrapper.unmount();
  });

  it("全选只选自有库；再点清空", async () => {
    const wrapper = mountHome();
    await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
    const all = wrapper.find('[data-test="home-manage-select-all"]');
    await all.setValue(true);
    expect(wrapper.find('[data-test="home-manage-count"]').text()).toContain("已选 2");
    await all.setValue(false);
    expect(wrapper.find('[data-test="home-manage-count"]').text()).toContain("已选 0");
    wrapper.unmount();
  });
});

describe("删除：二次确认 + 刷新", () => {
  it("未勾选时删除按钮禁用；勾选后先弹确认，不直接调接口", async () => {
    const wrapper = mountHome();
    await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
    const del = wrapper.find('[data-test="home-manage-delete"]');
    expect((del.element as HTMLButtonElement).disabled).toBe(true);
    await wrapper.findAll(".space-card")[1]!.trigger("click");
    expect((del.element as HTMLButtonElement).disabled).toBe(false);
    await del.trigger("click");
    expect(wrapper.find('[data-test="home-manage-confirm"]').exists()).toBe(true);
    expect(contentApi.deleteManagedSpaces).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("取消确认：不调接口、保留勾选", async () => {
    const wrapper = mountHome();
    await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
    await wrapper.findAll(".space-card")[1]!.trigger("click");
    await wrapper.find('[data-test="home-manage-delete"]').trigger("click");
    await wrapper.find('[data-test="home-manage-cancel"]').trigger("click");
    expect(contentApi.deleteManagedSpaces).not.toHaveBeenCalled();
    expect(wrapper.find('[data-test="home-manage-confirm"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="home-manage-count"]').text()).toContain("已选 1");
    wrapper.unmount();
  });

  it("确认删除：调接口→刷新列表→退出管理态", async () => {
    vi.mocked(contentApi.deleteManagedSpaces).mockResolvedValue({
      deleted: [{ id: "s-mine", slug: "my-abc", name: "我的自建库" }],
      count: 1,
    });
    vi.mocked(contentApi.listSpaces).mockResolvedValue([MINE2, OPERATOR] as never);
    const wrapper = mountHome();
    const store = useReaderStore();
    await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
    await wrapper.findAll(".space-card")[1]!.trigger("click");
    await wrapper.find('[data-test="home-manage-delete"]').trigger("click");
    // 删除动画用 setTimeout(240ms)：先装假钟再触发，动画期间可精确断言。
    vi.useFakeTimers();
    await wrapper.find('[data-test="home-manage-confirm-delete"]').trigger("click");
    await vi.advanceTimersByTimeAsync(0); // 让 delete 接口的微任务落地
    expect(contentApi.deleteManagedSpaces).toHaveBeenCalledWith(["s-mine"]);
    // V2.0.1 需求1：被删卡片先播「非线性缩小消失」（removing 类），期间仍在列表。
    const removing = wrapper.find('[data-space-id="s-mine"]');
    expect(removing.classes()).toContain("home__cell--removing");
    expect(contentApi.listSpaces).not.toHaveBeenCalled();
    // 动画时长（240ms）走完才刷新列表并 FLIP 补齐。
    await vi.advanceTimersByTimeAsync(300);
    vi.useRealTimers();
    await flushPromises();
    expect(contentApi.listSpaces).toHaveBeenCalled();
    expect(store.spaces.map((s) => s.id)).toEqual(["s-mine2", "s-op"]);
    expect(wrapper.find('[data-test="home-manage-bar"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("删除失败：显示人话原因，留在管理态", async () => {
    vi.mocked(contentApi.deleteManagedSpaces).mockRejectedValue(new Error("网络异常"));
    const wrapper = mountHome();
    await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
    await wrapper.findAll(".space-card")[1]!.trigger("click");
    await wrapper.find('[data-test="home-manage-delete"]').trigger("click");
    await wrapper.find('[data-test="home-manage-confirm-delete"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="home-manage-error"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="home-manage-bar"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("没有自有库时给出空提示，全选禁用", async () => {
    const wrapper = mountHome([OPERATOR]);
    await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
    expect(wrapper.text()).toContain("暂无可管理的自建知识库");
    const all = wrapper.find('[data-test="home-manage-select-all"]');
    expect((all.element as HTMLInputElement).disabled).toBe(true);
    wrapper.unmount();
  });
});

describe("V2.0.1 需求1：管理态动效（happy-dom 只断类名/状态机，不断坐标）", () => {
  it("进入管理态图标挂 wiggle 类且错相位；退出即摘除", async () => {
    const wrapper = mountHome();
    expect(wrapper.findAll(".home__icon-wiggle--on").length).toBe(0);
    await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
    const wiggles = wrapper.findAll(".home__icon-wiggle--on");
    expect(wiggles.length).toBe(3); // 每张书卡一个（自建入口卡不抖）
    // 错相位：各卡 --wiggle-delay 不全相同。
    const delays = wrapper
      .findAll("[data-space-id]")
      .map((cell) => cell.attributes("style") ?? "");
    // index 0/1/2 → 0/-70/-140ms：三种相位。
    expect(new Set(delays.map((s) => s.match(/--wiggle-delay:\s*([^;]+)/)?.[1])).size).toBe(3);
    await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
    expect(wrapper.findAll(".home__icon-wiggle--on").length).toBe(0);
    wrapper.unmount();
  });

  it("源码契约：加速缩小曲线、FLIP 反演、操作条 Transition 滑入", () => {
    const home = src("../views/HomeView.vue");
    // 被删卡片：非线性加速 cubic-bezier 迅速缩小消失。
    expect(home).toContain("home-card-out 240ms cubic-bezier(0.55, 0, 0.85, 0.36) forwards");
    // 其余卡片 FLIP：删除前记 rect，更新后反演过渡到 0。
    expect(home).toContain("captureCardRects");
    expect(home).toContain("playFlip(before)");
    expect(home).toContain("getBoundingClientRect");
    // 管理操作条：Transition 从上往下推进出现，不再是 v-if 硬切。
    expect(home).toContain('<Transition name="manage-bar-slide">');
    expect(home).toContain("manage-bar-slide-enter-from");
    expect(home).toContain("translateY(-14px)");
    // iOS 式 wiggle 关键帧与错相位注入。
    expect(home).toContain("@keyframes home-icon-wiggle");
    expect(home).toContain("--wiggle-delay");
    // reduced-motion 降级。
    expect(home).toContain("prefers-reduced-motion");
  });
});

describe("v2.1.2 首页知识库视觉收紧（需求6）", () => {
  it("书卡不再渲染液态玻璃图标，wiggle 壳保留", () => {
    const wrapper = mountHome();
    expect(wrapper.find(".gi__glass").exists()).toBe(false);
    // 管理态抖动壳仍在（既有 wiggle 契约不破）。
    expect(wrapper.findAll(".home__icon-wiggle").length).toBe(3);
    const home = src("../views/HomeView.vue");
    expect(home).not.toContain("GlassIcon");
    wrapper.unmount();
  });

  it("源码契约：专属色边框与代表色箭头常驻，布局收紧", () => {
    const home = src("../views/HomeView.vue");
    const cardRule = home.slice(home.indexOf(".space-card {"));
    const cardBody = cardRule.slice(0, cardRule.indexOf("}"));
    // 常驻彩边：基础边框就用专属色，不再等 hover。
    expect(cardBody).toMatch(/border:\s*1px solid color-mix\(in srgb, var\(--space-hue\)/);
    // 收紧：卡片内边距与网格间距降档。
    expect(cardBody).toContain("padding: var(--sp-4)");
    const gridRule = home.slice(home.indexOf(".home__grid {"));
    expect(gridRule.slice(0, gridRule.indexOf("}"))).toContain("gap: var(--sp-3)");
    // 代表色箭头圆钮常驻着色。
    const arrowRule = home.slice(home.indexOf(".space-card__arrow {"));
    const arrowBody = arrowRule.slice(0, arrowRule.indexOf("}"));
    expect(arrowBody).toContain("color: var(--space-hue)");
    expect(arrowBody).toContain("background: var(--space-soft)");
  });
});