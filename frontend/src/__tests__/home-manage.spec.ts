/**
 * 首页「管理知识库」接线测试（v4.1.1 改为 iOS 式）。
 *
 * 产品硬要求：
 * - 管理态下全部知识库抖动，只有自建私有库有减号，公共库删不掉；
 * - 删除必须二次确认，取消不删；
 * - 删除成功后其余卡片补位；失败给出人话原因。
 *
 * 这些是 typecheck 看不见的装配细节，只能挂载真实组件断言 DOM。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/content", () => ({
  listSpaces: vi.fn(),
  deleteManagedSpaces: vi.fn(),
  renameManagedSpace: vi.fn(),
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

/** 确认框 Teleport 到 body，不在 wrapper 里。 */
function inBody(sel: string): HTMLElement | null {
  return document.body.querySelector<HTMLElement>(sel);
}

async function enterManage(wrapper: ReturnType<typeof mountHome>): Promise<void> {
  await wrapper.find('[data-test="home-manage-toggle"]').trigger("click");
}

describe("v4.1.1 管理知识库：iOS 式抖动与删除", () => {
  afterEach(() => document.body.replaceChildren());

  it("进入管理态全部知识库抖动，只有自建私有库出现减号；点「完成」恢复", async () => {
    const publicOwned = { ...MINE2, id: "s-pub", name: "我公开的库", visibility: "public" };
    const wrapper = mountHome([MINE, publicOwned, OPERATOR]);
    expect(wrapper.findAll(".home__jiggle--on")).toHaveLength(0);
    await enterManage(wrapper);
    expect(wrapper.find('[data-test="home-manage-toggle"]').text()).toBe("完成");
    expect(wrapper.findAll(".home__jiggle--on")).toHaveLength(3);
    const minus = wrapper.findAll('[data-test="home-minus"]');
    expect(minus).toHaveLength(1);
    expect(minus[0]!.attributes("aria-label")).toBe("删除 我的自建库");
    await enterManage(wrapper);
    expect(wrapper.findAll(".home__jiggle--on")).toHaveLength(0);
    wrapper.unmount();
  });

  it("相邻卡片抖动相位错开", async () => {
    const wrapper = mountHome();
    const delays = wrapper
      .findAll("[data-space-id]")
      .map((c) => (c.attributes("style") ?? "").match(/--jiggle-delay:\s*([^;]+)/)?.[1]);
    expect(new Set(delays).size).toBe(3);
    wrapper.unmount();
  });

  it("点公共知识库：不打开、不弹确认，说明不能删除", async () => {
    const wrapper = mountHome();
    await enterManage(wrapper);
    await wrapper.find('[data-space-id="s-op"] .space-card').trigger("click");
    expect(push).not.toHaveBeenCalled();
    expect(inBody('[data-test="home-manage-confirm"]')).toBeNull();
    expect(wrapper.find('[data-test="home-manage-hint"]').text()).toContain("不能删除");
    wrapper.unmount();
  });

  it("普通态点卡片仍是打开阅读", async () => {
    const wrapper = mountHome();
    await wrapper.find('[data-space-id="s-mine"] .space-card').trigger("click");
    expect(push).toHaveBeenCalledWith({ name: "space", params: { slug: "my-abc" } });
    wrapper.unmount();
  });

  it("点减号先弹确认，焦点在「取消」；取消不删", async () => {
    const wrapper = mountHome();
    await enterManage(wrapper);
    await wrapper.find('[data-test="home-minus"]').trigger("click");
    await flushPromises();
    expect(inBody('[data-test="home-manage-confirm"]')?.textContent).toContain("我的自建库");
    expect(document.activeElement).toBe(inBody('[data-test="home-manage-cancel"]'));
    inBody('[data-test="home-manage-cancel"]')!.click();
    await flushPromises();
    expect(contentApi.deleteManagedSpaces).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("确认后只删这一个，从列表摘掉且不整表重载，仍留在管理态", async () => {
    vi.mocked(contentApi.deleteManagedSpaces).mockResolvedValue({
      deleted: [{ id: "s-mine", slug: "my-abc", name: "我的自建库" }],
      count: 1,
    });
    const wrapper = mountHome();
    const store = useReaderStore();
    await enterManage(wrapper);
    await wrapper.find('[data-test="home-minus"]').trigger("click");
    inBody('[data-test="home-manage-confirm-delete"]')!.click();
    await vi.waitFor(() => expect(store.spaces.map((x) => x.id)).toEqual(["s-mine2", "s-op"]));
    expect(contentApi.deleteManagedSpaces).toHaveBeenCalledWith(["s-mine"]);
    // 重载会把网格换成加载圈，「往上补位」就看不到了。
    expect(contentApi.listSpaces).not.toHaveBeenCalled();
    expect(wrapper.findAll(".home__jiggle--on")).toHaveLength(2);
    wrapper.unmount();
  });

  it("删除失败：确认框里显示原因，知识库还在", async () => {
    vi.mocked(contentApi.deleteManagedSpaces).mockRejectedValue(new Error("网络异常"));
    const wrapper = mountHome();
    await enterManage(wrapper);
    await wrapper.find('[data-test="home-minus"]').trigger("click");
    inBody('[data-test="home-manage-confirm-delete"]')!.click();
    await flushPromises();
    expect(inBody('[data-test="home-manage-error"]')).not.toBeNull();
    expect(useReaderStore().spaces).toHaveLength(3);
    wrapper.unmount();
  });
});

describe("v4.7.0 管理知识库：改名", () => {
  afterEach(() => document.body.replaceChildren());

  it("只有自建私有库出现改名笔；删除确认说明学习数据会保留", async () => {
    const wrapper = mountHome();
    await enterManage(wrapper);
    const pens = wrapper.findAll('[data-test="home-rename"]');
    expect(pens).toHaveLength(2);
    expect(pens[0]!.attributes("aria-label")).toBe("改名 我的自建库");
    await wrapper.find('[data-test="home-minus"]').trigger("click");
    await flushPromises();
    const text = inBody('[data-test="home-manage-confirm"]')?.textContent ?? "";
    expect(text).toContain("会保留");
    expect(text).toContain("我的学习");
    wrapper.unmount();
  });

  it("改名成功：调接口、卡片换成服务端返回的名字，不整表重载", async () => {
    vi.mocked(contentApi.renameManagedSpace).mockResolvedValue({
      id: "s-mine",
      slug: "my-abc",
      name: "高数错题本",
      changed: true,
    });
    const wrapper = mountHome();
    await enterManage(wrapper);
    await wrapper.find('[data-test="home-rename"]').trigger("click");
    await flushPromises();
    const input = inBody('[data-test="home-rename-input"]') as HTMLInputElement;
    expect(input.value).toBe("我的自建库");
    expect(document.activeElement).toBe(input);
    input.value = "  高数错题本 ";
    input.dispatchEvent(new Event("input"));
    inBody('[data-test="home-rename-save"]')!.click();
    await flushPromises();
    expect(contentApi.renameManagedSpace).toHaveBeenCalledWith("s-mine", "  高数错题本 ");
    expect(useReaderStore().spaces.find((s) => s.id === "s-mine")?.name).toBe("高数错题本");
    expect(contentApi.listSpaces).not.toHaveBeenCalled();
    expect(inBody('[data-test="home-rename-dialog"]')).toBeNull();
    expect(wrapper.find('[data-test="home-manage-hint"]').text()).toContain("高数错题本");
    wrapper.unmount();
  });

  it("空名、和自己的库重名在前端就拦住；服务端拒绝时显示原因", async () => {
    const wrapper = mountHome();
    await enterManage(wrapper);
    await wrapper.find('[data-test="home-rename"]').trigger("click");
    await flushPromises();
    const input = inBody('[data-test="home-rename-input"]') as HTMLInputElement;
    for (const bad of ["   ", "另一本自建", "我的笔记"]) {
      input.value = bad;
      input.dispatchEvent(new Event("input"));
      inBody('[data-test="home-rename-save"]')!.click();
      await flushPromises();
      expect(inBody('[data-test="home-rename-error"]')).not.toBeNull();
    }
    expect(contentApi.renameManagedSpace).not.toHaveBeenCalled();

    vi.mocked(contentApi.renameManagedSpace).mockRejectedValue(new Error("名称最多 200 个字"));
    input.value = "合法的新名字";
    input.dispatchEvent(new Event("input"));
    inBody('[data-test="home-rename-save"]')!.click();
    await flushPromises();
    expect(inBody('[data-test="home-rename-error"]')?.textContent).toBeTruthy();
    expect(useReaderStore().spaces.find((s) => s.id === "s-mine")?.name).toBe("我的自建库");
    inBody('[data-test="home-rename-cancel"]')!.click();
    await flushPromises();
    expect(inBody('[data-test="home-rename-dialog"]')).toBeNull();
    wrapper.unmount();
  });
});

describe("v2.1.2 首页知识库视觉收紧（需求6）", () => {
  it("书卡不再渲染液态玻璃图标", () => {
    const wrapper = mountHome();
    expect(wrapper.find(".gi__glass").exists()).toBe(false);
    const home = src("../views/HomeView.vue");
    expect(home).not.toContain("GlassIcon");
    wrapper.unmount();
  });

  it("源码契约：专属色边框与代表色箭头常驻，布局收紧", () => {
    const home = src("../views/HomeView.vue");
    const cardRule = home.slice(home.indexOf(".space-card {"));
    const cardBody = cardRule.slice(0, cardRule.indexOf("}"));
    // v4.4.0 新拟态：彩边换成高光边 + 两束投影，专属色由左上色晕与箭头表达。
    expect(cardBody).toContain("border: 1px solid var(--nm-edge)");
    expect(cardBody).toContain("box-shadow: var(--nm-raised)");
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