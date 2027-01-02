/**
 * V2.1.1 界面收尾的接线契约（契约1/5/14 的前端消费面）。
 *
 * 钉住的是 typecheck 看不见的装配细节：
 * * CorrectView 未选书时默认展示「最近新出（recentErrorItems）/ 最近做过」两区，
 *   点题进入订正面板 / 带参跳陪写续答（复用 SolveView 两区范式）；
 * * 「重新生成解释」改「进一步解释」：首次无 explanation 仍「生成错因解释」，
 *   runStep2 传 level（min(已解释层数+1, 3)），解释块带 L1/3 等级角标；
 * * HomeView 首屏米色点纸大卡「今天动手做什么」：in_progress attempt →
 *   「继续这道题」（solve + space/problem 参数）；待订正 → 次按钮「去订正」
 *   （correct + space/item 参数）；都无 → 「开始一道新题」；书架网格保留其下；
 * * SolveView 深链 ?space=&problem= 恢复题目；超时自愈走米色 paper toast；
 * * store.loadRecent 三区兜底 / runStep2 乐观 explanation_level / submitIdea。
 *
 * mock 工厂补导出纪律：@/api/solve 工厂必须覆盖 store 顶层 import 的全部函数。
 */

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
// v4.9.0：产品上只留骨架作答；这些用例覆盖仍保留的专项训练代码，显式打开切换。
vi.mock("@/constants/solveModes", () => ({ SKELETON_ONLY: false }));
import { createMemoryHistory, createRouter } from "vue-router";

/** 源码契约读取（与 home-manage/v18-ui 同范式：顶层静态 import）。 */
function src(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf-8");
}

vi.mock("@/api/solve", () => ({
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
  fetchSolveRecent: vi.fn(),
  submitSolveIdea: vi.fn(),
  // V2.2.0（需求④）：大题从头重做（store 顶层 import，必须同步补）。
  restartSolveAttempt: vi.fn(),
  // V2.2.1（需求③）：改错末步 AI 填写（store 顶层 import，必须同步补）。
  fetchSolveCorrectAssist: vi.fn(),
}));

vi.mock("@/api/pbl", () => ({
  fetchMyPbl: vi.fn().mockRejectedValue(new Error("off")),
  fetchPaths: vi.fn().mockRejectedValue(new Error("off")),
  fetchFacets: vi.fn().mockRejectedValue(new Error("off")),
}));

vi.mock("@/api/content", () => ({
  listSpaces: vi.fn().mockResolvedValue([]),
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
  fetchAccess: vi.fn().mockResolvedValue(null),
}));

vi.mock("@/api/shop", () => ({
  fetchShopOverview: vi.fn().mockResolvedValue({ wallet: { balance: 0 } }),
}));

vi.mock("@/api/invite", () => ({ getInviteOverview: vi.fn() }));

vi.mock("@/api/siteApi", () => ({
  getSiteConfig: vi.fn().mockResolvedValue({ site_name: "Flute", solve_enabled: true }),
}));

vi.mock("@/components/auth/PurchaseFlow.vue", () => ({
  default: {
    name: "PurchaseFlow",
    props: ["open", "email", "forceAfdian"],
    emits: ["update:open", "acquired"],
    template: '<div class="stub-purchase-flow" />',
  },
}));

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "secondary", "quaternary", "disabled", "loading"],
    emits: ["click"],
    template:
      '<button class="stub-button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
  NSelect: {
    name: "NSelect",
    props: ["value", "options", "placeholder"],
    emits: ["update:value"],
    template:
      '<select class="stub-select" :value="value" @change="$emit(\'update:value\', $event.target.value)">' +
      '<option v-for="o in options ?? []" :key="o.value" :value="o.value">{{ o.label }}</option>' +
      "</select>",
  },
  NAvatar: { name: "NAvatar", template: '<div class="stub-avatar" />' },
  NTag: { name: "NTag", template: '<span class="stub-tag"><slot /></span>' },
  NDropdown: { name: "NDropdown", template: '<div class="stub-dropdown" />' },
  NModal: { name: "NModal", props: ["show"], template: '<div class="stub-modal" />' },
  useMessage: () => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() }),
}));

import {
  createSolveAttempt,
  fetchSolveErrorItems,
  fetchSolveProblems,
  fetchSolveRecent,
  fetchSolveTrialQuota,
  generateSolveProblem,
  solveErrorStep1,
  streamSolveExplanation,
  submitSolveIdea,
  type SolveErrorItem,
  type SolveRecentResult,
} from "@/api/solve";
import { ApiError } from "@/api/client";
import { useReaderStore } from "@/stores/reader";
import { useSolveStore } from "@/stores/solve";
import CorrectView from "@/views/CorrectView.vue";
import HomeView from "@/views/HomeView.vue";
import SolveView from "@/views/SolveView.vue";

const mockedRecent = vi.mocked(fetchSolveRecent);
const mockedProblems = vi.mocked(fetchSolveProblems);
const mockedCreate = vi.mocked(createSolveAttempt);
const mockedErrorItems = vi.mocked(fetchSolveErrorItems);
const mockedStep1 = vi.mocked(solveErrorStep1);
const mockedStream = vi.mocked(streamSolveExplanation);
const mockedQuota = vi.mocked(fetchSolveTrialQuota);
const mockedGenSolve = vi.mocked(generateSolveProblem);
const mockedIdea = vi.mocked(submitSolveIdea);

/** 视图挂载用的最小路由（含首页大卡与最近两区的跳转目标）。 */
function makeViewRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", name: "home", component: { template: "<div/>" } },
      { path: "/app/solve", name: "solve", component: { template: "<div/>" } },
      { path: "/app/correct", name: "correct", component: { template: "<div/>" } },
      { path: "/app/project", name: "project", component: { template: "<div/>" } },
      { path: "/app/project/workbench", name: "project-workbench", component: { template: "<div/>" } },
      { path: "/space/:slug", name: "space", component: { template: "<div/>" } },
    ],
  });
}

const ERROR_ITEM: SolveErrorItem = {
  id: "e1",
  problem_id: "p1",
  problem_title: "求极限",
  statement_md: "题面",
  steps: [
    { ordinal: 1, latex: "x" },
    { ordinal: 2, latex: "1" },
  ],
  stage: "none",
  created_at: null,
};

/** 最近聚合投影（契约1）：跨书带 space_slug/space_name。 */
function recentPayload(overrides: Partial<SolveRecentResult> = {}): SolveRecentResult {
  return {
    problems: [],
    attempts: [],
    error_items: [],
    ...overrides,
  };
}

const RECENT_ERROR = {
  ...structuredClone(ERROR_ITEM),
  space_slug: "book-a",
  space_name: "数学分析",
};

const RECENT_ATTEMPT = {
  attempt_id: "a1",
  problem_id: "p1",
  space_slug: "book-a",
  space_name: "数学分析",
  title: "求极限",
  status: "in_progress",
  created_at: "2026-12-14T20:15:00Z",
  steps_done: 2,
};

const PROBLEM = {
  id: "p1",
  ordinal: 1,
  title: "求极限",
  statement_md: "求 $\\lim_{x \\to 0} \\frac{\\sin x}{x}$",
  ref_steps: [{ ordinal: 1, step_md: "$1$", kind: "routine" }],
};

beforeEach(() => {
  // v4.6.0：本文件钉的是「专项训练」（原来的挖空陪写）；默认作答方式已改为骨架作答。
  localStorage.setItem("kbsite.solve.answerMode", "drill");
  setActivePinia(createPinia());
  vi.clearAllMocks();
  const reader = useReaderStore();
  reader.spaces = [{ id: "s1", slug: "book-a", name: "数学分析" }] as never;
  reader.currentSpaceSlug = "book-a";
  mockedRecent.mockResolvedValue(recentPayload());
  mockedProblems.mockImplementation(async () => ({
    problems: [structuredClone(PROBLEM)] as never,
  }));
  mockedCreate.mockResolvedValue({ attempt_id: "a1", resumed: false });
  mockedErrorItems.mockImplementation(async () => ({
    items: [structuredClone(ERROR_ITEM)] as never,
  }));
  mockedQuota.mockResolvedValue({
    trial: false,
    limit: 5,
    practice_used: 0,
    correction_used: 0,
  });
});

describe("store：V2.1.1 最近聚合 / 分级解释 / 思路引导", () => {
  it("loadRecent 三区照单渲染；缺字段兜底空数组", async () => {
    mockedRecent.mockResolvedValue(
      recentPayload({
        problems: [{ ...structuredClone(PROBLEM), space_slug: "book-a" }] as never,
        attempts: [structuredClone(RECENT_ATTEMPT)] as never,
        error_items: [structuredClone(RECENT_ERROR)] as never,
      }),
    );
    const store = useSolveStore();
    await store.loadRecent();
    expect(store.recentProblems).toHaveLength(1);
    expect(store.recentAttempts).toHaveLength(1);
    expect(store.recentErrorItems).toHaveLength(1);
    expect(store.recentError).toBeNull();

    mockedRecent.mockResolvedValue(null as never);
    await store.loadRecent();
    expect(store.recentProblems).toEqual([]);
    expect(store.recentAttempts).toEqual([]);
    expect(store.recentErrorItems).toEqual([]);
  });

  it("loadRecent 404/403 降级「功能未开放」，其余给人话", async () => {
    mockedRecent.mockRejectedValue(new ApiError("功能未开放", 40400, null, 404));
    const store = useSolveStore();
    await store.loadRecent();
    expect(store.recentError).toBe("功能未开放");
    expect(store.recentLoading).toBe(false);

    mockedRecent.mockRejectedValue(new ApiError("网络异常", -1, null, null));
    await store.loadRecent();
    expect(store.recentError).toBe("网络异常");
  });

  it("runStep2 传 level：SSE 收到等级，成功后乐观推进 explanation_level", async () => {
    mockedErrorItems.mockResolvedValue({
      items: [{ ...structuredClone(ERROR_ITEM), stage: "located" }] as never,
    });
    mockedStream.mockReturnValue(
      (async function* () {
        yield { type: "delta", text: "这道题的错因是等价无穷小用错了。" };
        yield { type: "done" };
      })(),
    );
    const store = useSolveStore();
    await store.loadErrorItems("book-a");
    store.openErrorItem("e1");
    await store.runStep2("e1", 1);
    expect(mockedStream).toHaveBeenCalledWith("e1", undefined, 1);
    expect(store.errorItems[0]!.explanation_level).toBe(1);

    mockedStream.mockReturnValue(
      (async function* () {
        yield { type: "delta", text: "更直白的解释。" };
        yield { type: "done" };
      })(),
    );
    await store.runStep2("e1", 2);
    expect(mockedStream).toHaveBeenLastCalledWith("e1", undefined, 2);
    expect(store.errorItems[0]!.explanation_level).toBe(2);
  });

  it("runStep2 不传 level：按已有层数 +1 乐观递增，封顶 3", async () => {
    mockedErrorItems.mockResolvedValue({
      items: [
        { ...structuredClone(ERROR_ITEM), stage: "located", explanation_level: 2 },
      ] as never,
    });
    mockedStream.mockReturnValue(
      (async function* () {
        yield { type: "done" };
      })(),
    );
    const store = useSolveStore();
    await store.loadErrorItems("book-a");
    await store.runStep2("e1");
    expect(mockedStream).toHaveBeenCalledWith("e1", undefined, undefined);
    expect(store.errorItems[0]!.explanation_level).toBe(3);
    await store.runStep2("e1");
    expect(store.errorItems[0]!.explanation_level).toBe(3);
  });

  it("submitIdea：guidance_md 落地；空文本不请求；失败给人话", async () => {
    mockedIdea.mockResolvedValue({ step_ordinal: 1, guidance_md: "方向对了一半，再想想符号。" });
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    const entry = store.ideaFor(1);
    await store.submitIdea(1);
    expect(mockedIdea).not.toHaveBeenCalled();
    entry.text = "打算用等价无穷小";
    await store.submitIdea(1);
    expect(mockedIdea).toHaveBeenCalledWith("a1", 1, "打算用等价无穷小");
    expect(store.ideas[1]!.guidance_md).toContain("方向对了一半");
    expect(store.ideas[1]!.busy).toBe(false);

    mockedIdea.mockRejectedValue(new ApiError("网络异常", -1, null, null));
    await store.submitIdea(1);
    expect(store.ideas[1]!.error).toBe("网络异常");
  });

  it("reset 清空最近三区与 paper toast", async () => {
    mockedRecent.mockResolvedValue(
      recentPayload({ attempts: [structuredClone(RECENT_ATTEMPT)] as never }),
    );
    const store = useSolveStore();
    await store.loadRecent();
    store.notifyPaperToast("生成用时较长");
    expect(store.paperToastSeq).toBe(1);
    store.reset();
    expect(store.recentAttempts).toEqual([]);
    expect(store.recentProblems).toEqual([]);
    expect(store.recentErrorItems).toEqual([]);
    expect(store.paperToast).toBe("");
  });
});

describe("CorrectView：V2.1.1 最近区（契约1；V2.2.0 起仅最近新出）", () => {
  it("未选书默认展示「最近新出」且不展示解答题，点最近新出进入订正面板", async () => {
    mockedRecent.mockResolvedValue(
      recentPayload({
        error_items: [structuredClone(RECENT_ERROR)] as never,
        attempts: [structuredClone(RECENT_ATTEMPT)] as never,
      }),
    );
    const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    expect(mockedRecent).toHaveBeenCalled();
    expect(wrapper.find('[data-test="correct-recent-errors"]').exists()).toBe(true);
    // V2.2.0：改错题界面不得出现最近生成的解答题。
    expect(wrapper.find('[data-test="correct-recent-attempts"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="correct-recent-errors"]').text()).toContain("数学分析");

    await wrapper.find('[data-test="correct-recent-error-e1"]').trigger("click");
    await flushPromises();
    // 点题进入：按投影 space_slug 拉该书队列并打开全屏订正面板。
    expect(mockedErrorItems).toHaveBeenCalledWith("book-a");
    expect(wrapper.find('[data-test="correct-panel"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="correct-steps"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("即使后端返回最近解答题，改错题页也不渲染任何续答入口（V2.2.0）", async () => {
    mockedRecent.mockResolvedValue(
      recentPayload({ attempts: [structuredClone(RECENT_ATTEMPT)] as never }),
    );
    const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    expect(wrapper.find('[data-test="correct-recent-attempts"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="correct-recent-attempt-a1"]').exists()).toBe(false);
    expect(wrapper.text()).not.toContain("最近做过");
    wrapper.unmount();
  });

  it("最近两区为空时保留引导空态；选书后走原队列通路", async () => {
    const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    expect(wrapper.text()).toContain("先选一本书，或直接命制");
    expect(wrapper.find('[data-test="correct-recent-errors"]').exists()).toBe(false);
    await wrapper.find("select.correct__space").setValue("book-a");
    await flushPromises();
    expect(wrapper.find('[data-test="correct-list"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="correct-recent-errors"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("首页「去订正」深链 ?space=&item= 直达订正面板", async () => {
    const router = makeViewRouter();
    await router.push("/app/correct?space=book-a&item=e1");
    await router.isReady();
    const wrapper = mount(CorrectView, { global: { plugins: [router] } });
    await flushPromises();
    expect(mockedErrorItems).toHaveBeenCalledWith("book-a");
    expect(wrapper.find('[data-test="correct-panel"]').exists()).toBe(true);
    wrapper.unmount();
  });
});

describe("CorrectView：V2.1.1 分级解释（契约5）", () => {
  async function mountLocated() {
    mockedStep1.mockResolvedValue({ accepted: true });
    const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find("select.correct__space").setValue("book-a");
    await flushPromises();
    await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="correct-guess-0"]').trigger("click");
    await flushPromises();
    return wrapper;
  }

  it("首次「生成错因解释」→ 解释后「进一步解释」＋ L1/3 角标；再点传 level 2", async () => {
    mockedStream.mockReturnValue(
      (async function* () {
        yield { type: "delta", text: "这道题的错因是等价无穷小用错了。" };
        yield { type: "done" };
      })(),
    );
    const wrapper = await mountLocated();
    const btn = wrapper.find('[data-test="correct-explain"]');
    expect(btn.text()).toBe("生成错因解释");
    expect(wrapper.find('[data-test="correct-explain-level"]').exists()).toBe(false);
    await btn.trigger("click");
    await flushPromises();
    expect(mockedStream).toHaveBeenCalledWith("e1", undefined, 1);
    expect(wrapper.find('[data-test="correct-explain"]').text()).toBe("进一步解释");
    const badge = wrapper.find('[data-test="correct-explain-level"]');
    expect(badge.exists()).toBe(true);
    expect(badge.text()).toBe("L1/3");

    mockedStream.mockReturnValue(
      (async function* () {
        yield { type: "delta", text: "更直白：概念用错了。" };
        yield { type: "done" };
      })(),
    );
    await wrapper.find('[data-test="correct-explain"]').trigger("click");
    await flushPromises();
    expect(mockedStream).toHaveBeenLastCalledWith("e1", undefined, 2);
    expect(wrapper.find('[data-test="correct-explain-level"]').text()).toBe("L2/3");
    wrapper.unmount();
  });

  it("解释到 L3 后按钮禁用并改「已是最直白解释」", async () => {
    mockedErrorItems.mockImplementation(async () => ({
      items: [
        { ...structuredClone(ERROR_ITEM), stage: "explained", explanation_level: 3 },
      ] as never,
    }));
    mockedStep1.mockResolvedValue({ accepted: true });
    const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find("select.correct__space").setValue("book-a");
    await flushPromises();
    await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
    await flushPromises();
    const btn = wrapper.find('[data-test="correct-explain"]');
    expect(btn.text()).toBe("已是最直白解释");
    expect(btn.attributes("disabled")).toBeDefined();
    wrapper.unmount();
  });

  it("旧后端不带 explanation_level：本地已有解释时按 L1 兜底推进", async () => {
    mockedStream.mockReturnValue(
      (async function* () {
        yield { type: "delta", text: "这道题的错因是方向问题。" };
        yield { type: "done" };
      })(),
    );
    const wrapper = await mountLocated();
    await wrapper.find('[data-test="correct-explain"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="correct-explain-level"]').text()).toBe("L1/3");
    // 第二次：乐观 level 已 1 → 传 2。
    mockedStream.mockReturnValue(
      (async function* () {
        yield { type: "done" };
      })(),
    );
    await wrapper.find('[data-test="correct-explain"]').trigger("click");
    await flushPromises();
    expect(mockedStream).toHaveBeenLastCalledWith("e1", undefined, 2);
    wrapper.unmount();
  });
});

describe("HomeView：V2.1.1 首屏「今天动手做什么」大卡（契约14）", () => {
  function mountHome() {
    const reader = useReaderStore();
    reader.spaces = [
      { id: "s1", slug: "book-a", name: "数学分析", description: "", visibility: "licensed", node_count: 3, is_owner: false },
    ] as never;
    reader.spacesLoading = false;
    const router = makeViewRouter();
    return { wrapper: mount(HomeView, { global: { plugins: [router] } }), router };
  }

  it("有 in_progress attempt：主按钮「继续这道题」，带 space/problem 跳陪写", async () => {
    mockedRecent.mockResolvedValue(
      recentPayload({ attempts: [structuredClone(RECENT_ATTEMPT)] as never }),
    );
    const { wrapper, router } = mountHome();
    await flushPromises();
    const hero = wrapper.find('[data-test="home-hero"]');
    expect(hero.exists()).toBe(true);
    // v4.2.0：练习条压成一行，标题即进行中的题名。
    expect(hero.text()).toContain("求极限");
    const primary = wrapper.find('[data-test="home-hero-primary"]');
    expect(primary.text()).toBe("继续这道题");
    expect(wrapper.find('[data-test="home-hero-correct"]').exists()).toBe(false);
    await primary.trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.name).toBe("solve");
    expect(router.currentRoute.value.query).toEqual({ space: "book-a", problem: "p1" });
    wrapper.unmount();
  });

  // v4.2.0：一块只给一个动作——有进行中的题时只给「继续这道题」，订正让位。
  it("有进行中又有待订正：只给「继续这道题」一个动作", async () => {
    mockedRecent.mockResolvedValue(
      recentPayload({
        attempts: [structuredClone(RECENT_ATTEMPT)] as never,
        error_items: [structuredClone(RECENT_ERROR)] as never,
      }),
    );
    const { wrapper, router } = mountHome();
    await flushPromises();
    expect(wrapper.find('[data-test="home-hero-primary"]').text()).toBe("继续这道题");
    expect(wrapper.find('[data-test="home-hero-correct"]').exists()).toBe(false);
    expect(router.currentRoute.value.name).not.toBe("correct");
    wrapper.unmount();
  });

  it("只有待订正（无进行中）：唯一动作「去订正」带 space/item 跳订正", async () => {
    mockedRecent.mockResolvedValue(
      recentPayload({ error_items: [structuredClone(RECENT_ERROR)] as never }),
    );
    const { wrapper, router } = mountHome();
    await flushPromises();
    expect(wrapper.find('[data-test="home-hero-primary"]').exists()).toBe(false);
    const ghost = wrapper.find('[data-test="home-hero-correct"]');
    expect(ghost.text()).toBe("去订正");
    await ghost.trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.name).toBe("correct");
    expect(router.currentRoute.value.query).toEqual({ space: "book-a", item: "e1" });
    wrapper.unmount();
  });

  it("都无：只有「开始一道新题」；recent 失败也降级为该态不白屏", async () => {
    const { wrapper, router } = mountHome();
    await flushPromises();
    expect(wrapper.find('[data-test="home-hero-primary"]').text()).toBe("开始一道新题");
    expect(wrapper.find('[data-test="home-hero-correct"]').exists()).toBe(false);
    await wrapper.find('[data-test="home-hero-primary"]').trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.name).toBe("solve");
    wrapper.unmount();

    mockedRecent.mockRejectedValue(new ApiError("功能未开放", 40400, null, 404));
    const second = mountHome();
    await flushPromises();
    expect(second.wrapper.find('[data-test="home-hero-primary"]').text()).toBe("开始一道新题");
    expect(second.wrapper.find(".space-card--create").exists()).toBe(true);
    second.wrapper.unmount();
  });

  it("已订正（corrected）条目不算待订正；completed attempt 不算进行中", async () => {
    mockedRecent.mockResolvedValue(
      recentPayload({
        attempts: [{ ...structuredClone(RECENT_ATTEMPT), status: "completed" }] as never,
        error_items: [{ ...structuredClone(RECENT_ERROR), stage: "corrected" }] as never,
      }),
    );
    const { wrapper } = mountHome();
    await flushPromises();
    expect(wrapper.find('[data-test="home-hero-primary"]').text()).toBe("开始一道新题");
    expect(wrapper.find('[data-test="home-hero-correct"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("左上小字 学科·时间；书架网格保留在大卡之下", async () => {
    const now = new Date();
    const yesterday = new Date(now.getTime() - 86_400_000);
    yesterday.setHours(20, 15, 0, 0);
    mockedRecent.mockResolvedValue(
      recentPayload({
        attempts: [
          { ...structuredClone(RECENT_ATTEMPT), created_at: yesterday.toISOString() },
        ] as never,
      }),
    );
    const { wrapper } = mountHome();
    await flushPromises();
    const meta = wrapper.find('[data-test="home-hero-meta"]');
    expect(meta.exists()).toBe(true);
    expect(meta.text()).toContain("数学分析");
    expect(meta.text()).toContain("昨天 20:15");
    // 书架网格仍在，且 DOM 顺序在大卡之后。
    const hero = wrapper.find('[data-test="home-hero"]').element;
    const grid = wrapper.find(".home__grid").element;
    expect(hero.compareDocumentPosition(grid) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    wrapper.unmount();
  });

  it("源码契约：大卡走米色点纸令牌，主按钮实心蓝、次按钮描边", () => {
    const home = src("../views/HomeView.vue");
    expect(home).toContain("--c-paper-bg");
    expect(home).toContain("--c-paper-dot");
    expect(home).toContain("home__hero-btn--primary");
    expect(home).toContain("home__hero-btn--ghost");
    // 触控 ≥44px 与 reduced-motion 降级沿用页面既有纪律。
    expect(home).toContain("min-height: 44px");
    expect(home).toContain("prefers-reduced-motion");
  });
});

describe("SolveView：V2.1.1 深链恢复与 paper toast（契约14）", () => {
  it("深链 ?space=&problem=：加载该书并直接开答", async () => {
    const router = makeViewRouter();
    await router.push("/app/solve?space=book-a&problem=p1");
    await router.isReady();
    const wrapper = mount(SolveView, { global: { plugins: [router] } });
    await flushPromises();
    expect(mockedProblems).toHaveBeenCalledWith("book-a");
    expect(mockedCreate).toHaveBeenCalledWith("book-a", "p1");
    expect(wrapper.find('[data-test="solve-panel"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("陪写命制超时：米色 paper toast 顶滑入约 2s 自动消，不用红错误条", async () => {
    mockedGenSolve.mockRejectedValue(
      new ApiError("请求超时：网络或服务响应过慢，请稍后重试", 0, null, null),
    );
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find("select.solve__space").setValue("book-a");
    await flushPromises();
    await wrapper.find('[data-test="solve-generate"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="solve-pick-book-a"]').trigger("click");
    await flushPromises();
    const toast = wrapper.find('[data-test="solve-paper-toast"]');
    expect(toast.exists()).toBe(true);
    expect(toast.text()).toContain("生成用时较长");
    expect(toast.classes()).toContain("solve__paper-toast");
    // 自愈文案不再走红错误条（role=alert 的 solve__error）。
    expect(wrapper.find(".solve__error").exists()).toBe(false);
    // ~2s 自动消失。
    await new Promise((r) => setTimeout(r, 2100));
    await flushPromises();
    expect(wrapper.find('[data-test="solve-paper-toast"]').exists()).toBe(false);
    wrapper.unmount();
  }, 10_000);

  it("列表题每步有提示球＋AI写到下一步；V2.1.2 思路箱退场、补写按判定门控", async () => {
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find("select.solve__space").setValue("book-a");
    await flushPromises();
    await wrapper.find('[data-test="solve-start-p1"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-hint-1"]').exists()).toBe(true);
    // V2.1.2：专属思路入口删除，公式框兼收思路（placeholder 提示）。
    expect(wrapper.find('[data-test="solve-idea-1"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-idea-box-1"]').exists()).toBe(false);
    const editor = wrapper.find('[data-test="solve-latex-input"]');
    expect(editor.attributes("placeholder")).toContain("思路");
    // 未提交时不给补写（「最起码不算错误」才出现，不再摆一个灰按钮）。
    expect(wrapper.find('[data-test="solve-reveal-1"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("源码契约：装订线走 --c-paper-rule，incorrect 气泡走琥珀 co-notice-*", () => {
    const solve = src("../views/SolveView.vue");
    expect(solve).toContain("solve__steps--rail");
    expect(solve).toContain("--c-paper-rule");
    const incorrect = solve.slice(solve.indexOf(".solve__bubble--incorrect {"));
    expect(incorrect.slice(0, 400)).toContain("--co-notice-bg");
    expect(incorrect.slice(0, 400)).not.toContain("--co-danger-bg");
    expect(solve).toContain("solve-paper-toast-enter-active");
    expect(solve).toContain("prefers-reduced-motion");
  });
});

describe("SolveView：Issue 3「最近新出」48 小时窗口文案与空态", () => {
  it("有窗内新题：标题/说明写明 48 小时，题目按后端返回渲染", async () => {
    mockedRecent.mockResolvedValue(
      recentPayload({
        problems: [
          {
            ...structuredClone(PROBLEM),
            space_slug: "book-a",
            space_name: "数学分析",
            created_at: "2026-12-20T20:00:00+00:00",
          },
        ] as never,
      }),
    );
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    const section = wrapper.find('[data-test="solve-recent-problems"]');
    expect(section.exists()).toBe(true);
    expect(section.attributes("aria-label")).toBe("最近 48 小时新出");
    expect(section.find(".solve__recent-title").text()).toBe("最近 48 小时新出");
    expect(section.text()).toContain("求极限");
    expect(section.text()).toContain("数学分析");
    expect(wrapper.find('[data-test="solve-recent-window"]').text()).toContain("48 小时");
    expect(wrapper.find('[data-test="solve-recent-problems-empty"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("窗内无新题但最近做过有数据：显示「最近 48 小时暂无新发布的题目」，最近做过照常渲染", async () => {
    mockedRecent.mockResolvedValue(
      recentPayload({ attempts: [structuredClone(RECENT_ATTEMPT)] as never }),
    );
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    expect(wrapper.find('[data-test="solve-recent-problems"]').exists()).toBe(false);
    const hint = wrapper.find('[data-test="solve-recent-problems-empty"]');
    expect(hint.exists()).toBe(true);
    expect(hint.text()).toBe("最近 48 小时暂无新发布的题目");
    expect(hint.classes()).toContain("solve__recent-empty");
    expect(wrapper.find('[data-test="solve-recent-attempts"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="solve-recent-window"]').text()).toContain("48 小时");
    wrapper.unmount();
  });

  it("三区全空：原空态标题保留，48 小时提示与窗内新题说明可见", async () => {
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    expect(wrapper.text()).toContain("先选一本书，或直接出题");
    expect(wrapper.find('[data-test="solve-recent-problems-empty"]').text()).toBe(
      "最近 48 小时暂无新发布的题目",
    );
    expect(wrapper.find('[data-test="solve-recent-window"]').text()).toContain("最近 48 小时");
    wrapper.unmount();
  });

  it("最近聚合失败：不误报「暂无新发布」，保留原引导空态", async () => {
    mockedRecent.mockRejectedValue(new ApiError("网络异常", -1, null, null));
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    expect(wrapper.find('[data-test="solve-recent-problems-empty"]').exists()).toBe(false);
    expect(wrapper.text()).toContain("先选一本书，或直接出题");
    wrapper.unmount();
  });
});

describe("AppHeader / UserSettingsDialog：V2.1.1 设置入口与分组（契约14）", () => {
  it("导航分「学」「练」「做」三组小标；了解更多/深浅色/字号按钮保留", async () => {
    const { useSiteStore } = await import("@/stores/site");
    const router = makeViewRouter();
    await router.push("/");
    await router.isReady();
    const pinia = createPinia();
    setActivePinia(pinia);
    useSiteStore().config = { solve_enabled: true } as never;
    const { default: AppHeader } = await import("@/components/layout/AppHeader.vue");
    const wrapper = mount(AppHeader, { global: { plugins: [pinia, router] } });
    await flushPromises();
    const groups = wrapper.findAll(".app-header__nav-group-label").map((n) => n.text());
    // v4.2.0：「做」（PBL）排到最前。
    expect(groups).toEqual(["做", "练", "学"]);
    const doGroup = wrapper.findAll(".app-header__nav-group")[0]!;
    expect(doGroup.find(".app-header__nav-item").text()).toContain("项目");
    expect(wrapper.find('[data-test="header-more"]').exists()).toBe(true);
    const iconBtns = wrapper.findAll(".app-header__icon-btn").map((n) => n.text());
    expect(iconBtns.some((t) => t === "浅色" || t === "深色")).toBe(true);
    expect(iconBtns).toContain("字号");
    wrapper.unmount();
  });

  it("头像菜单「设置」打开 UserSettingsDialog；字号三档＋字体族持久化", async () => {
    const { useSiteStore } = await import("@/stores/site");
    const { useUiStore } = await import("@/stores/ui");
    const router = makeViewRouter();
    await router.push("/");
    await router.isReady();
    const pinia = createPinia();
    setActivePinia(pinia);
    useSiteStore().config = { solve_enabled: true } as never;
    const { default: AppHeader } = await import("@/components/layout/AppHeader.vue");
    const wrapper = mount(AppHeader, { global: { plugins: [pinia, router] } });
    await flushPromises();
    const settingsItem = wrapper
      .findAll(".app-header__menu-item")
      .find((n) => n.text() === "设置");
    expect(settingsItem).toBeTruthy();
    await settingsItem!.trigger("click");
    await flushPromises();
    // Teleport 到 body：断言查 document。
    const dialog = document.body.querySelector('[data-test="user-settings-dialog"]');
    expect(dialog).not.toBeNull();
    // 字号三档（复用 FONT_SIZES：15/17/19）。
    for (const scale of ["small", "medium", "large"]) {
      expect(document.body.querySelector(`[data-test="settings-font-${scale}"]`)).not.toBeNull();
    }
    // 字体族四档。
    for (const family of ["system", "serif", "hei", "kai"]) {
      expect(document.body.querySelector(`[data-test="settings-family-${family}"]`)).not.toBeNull();
    }
    const ui = useUiStore();
    (document.body.querySelector('[data-test="settings-font-large"]') as HTMLElement).click();
    await flushPromises();
    expect(ui.fontScale).toBe("large");
    expect(localStorage.getItem("kbsite.ui.font")).toBe("large");
    (document.body.querySelector('[data-test="settings-family-kai"]') as HTMLElement).click();
    await flushPromises();
    expect(ui.fontFamily).toBe("kai");
    expect(localStorage.getItem("kbsite.ui.fontfamily")).toBe("kai");
    // 关闭按钮收起弹窗。
    (document.body.querySelector('[data-test="user-settings-close"]') as HTMLElement).click();
    await flushPromises();
    expect(document.body.querySelector('[data-test="user-settings-dialog"]')).toBeNull();
    wrapper.unmount();
    localStorage.removeItem("kbsite.ui.font");
    localStorage.removeItem("kbsite.ui.fontfamily");
  });

  it("ReaderLayout 把字体族写成 --prose-font；系统默认档移除变量", async () => {
    const { useUiStore, FONT_FAMILY_STACKS } = await import("@/stores/ui");
    const ui = useUiStore();
    // 直接验证 ReaderLayout 的应用函数语义（组件挂载依赖过多，走 store 契约面）。
    ui.setFontFamily("serif");
    await flushPromises();
    expect(FONT_FAMILY_STACKS.serif).toContain("SimSun");
    // base.css body 用 var(--prose-font, 原栈) 兜底。
    const base = src("../styles/base.css");
    expect(base).toContain("--prose-font");
    const layout = src("../views/ReaderLayout.vue");
    expect(layout).toContain('setProperty("--prose-font"');
    expect(layout).toContain('removeProperty("--prose-font")');
    ui.setFontFamily("system");
  });

  it("v2.1.2：学练做三组最外围细线框；做组青绿小标；口号已删", async () => {
    const { useSiteStore } = await import("@/stores/site");
    const router = makeViewRouter();
    await router.push("/");
    await router.isReady();
    const pinia = createPinia();
    setActivePinia(pinia);
    useSiteStore().config = { solve_enabled: true } as never;
    const { default: AppHeader } = await import("@/components/layout/AppHeader.vue");
    const wrapper = mount(AppHeader, { global: { plugins: [pinia, router] } });
    await flushPromises();
    const header = src("../components/layout/AppHeader.vue");
    // 口号整体删除（模板/常量/样式都不留）。
    expect(header).not.toContain("让知识真正被看见");
    expect(header).not.toContain("app-header__slogan");
    expect(wrapper.find(".app-header__slogan").exists()).toBe(false);
    // 三组最外围细线框：1px 实线描边 + 圆角，组仍是静态 flex（滑动块测量不受影响）。
    const groupRule = header.slice(header.indexOf(".app-header__nav-group {"));
    const groupBody = groupRule.slice(0, groupRule.indexOf("}"));
    expect(groupBody).toMatch(/border:\s*1px solid/);
    expect(groupBody).toMatch(/border-radius:/);
    expect(groupBody).not.toMatch(/position:/);
    // 做组小标用青绿令牌。
    const doLabel = header.slice(header.indexOf(".app-header__nav-group-label--do"));
    expect(doLabel.slice(0, 200)).toContain("--c-project");
    expect(wrapper.find(".app-header__nav-group-label--do").text()).toBe("做");
    wrapper.unmount();
  });

  it("v2.1.2：每个导航按钮有点按反馈（active 缩放），reduced-motion 降级", () => {
    const header = src("../components/layout/AppHeader.vue");
    expect(header).toMatch(/\.app-header__nav-item:active\s*\{[^}]*transform:\s*scale/);
    const reduced = header.slice(header.indexOf("@media (prefers-reduced-motion: reduce)"));
    expect(reduced).toContain(".app-header__nav-item:active");
  });

  it("v3.2.0：顶栏只保留搜索框左侧一个全屏按钮，退出图标正确且可再点退出", async () => {
    const { useSiteStore } = await import("@/stores/site");
    const router = makeViewRouter();
    await router.push("/");
    await router.isReady();
    const pinia = createPinia();
    setActivePinia(pinia);
    useSiteStore().config = { solve_enabled: true } as never;

    const root = document.documentElement;
    const oldRoot = Object.getOwnPropertyDescriptor(root, "requestFullscreen");
    const oldExit = Object.getOwnPropertyDescriptor(document, "exitFullscreen");
    const oldEnabled = Object.getOwnPropertyDescriptor(document, "fullscreenEnabled");
    const oldEl = Object.getOwnPropertyDescriptor(document, "fullscreenElement");
    let active: Element | null = null;
    const request = vi.fn(async () => {
      active = root;
      document.dispatchEvent(new Event("fullscreenchange"));
    });
    const exit = vi.fn(async () => {
      active = null;
      document.dispatchEvent(new Event("fullscreenchange"));
    });
    Object.defineProperty(root, "requestFullscreen", { configurable: true, value: request });
    Object.defineProperty(document, "exitFullscreen", { configurable: true, value: exit });
    Object.defineProperty(document, "fullscreenEnabled", { configurable: true, value: true });
    Object.defineProperty(document, "fullscreenElement", {
      configurable: true,
      get: () => active,
    });
    const restore = (key: PropertyKey, target: object, previous?: PropertyDescriptor) => {
      if (previous) Object.defineProperty(target, key, previous);
      else delete (target as Record<PropertyKey, unknown>)[key];
    };
    try {
      const { default: AppHeader } = await import("@/components/layout/AppHeader.vue");
      const wrapper = mount(AppHeader, { global: { plugins: [pinia, router] } });
      await flushPromises();
      expect(wrapper.find('[data-test="header-fullscreen-left"]').exists()).toBe(false);
      const fullscreen = wrapper.findAll('[data-test="header-fullscreen-right"]');
      expect(fullscreen).toHaveLength(1);
      const button = fullscreen[0]!;
      expect(button.text()).toBe("全屏");
      const search = wrapper.find(".app-header__search").element;
      expect(
        button.element.compareDocumentPosition(search) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
      const enterIcon = button.find("path").attributes("d");
      expect(enterIcon).toBe("M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7");
      expect(button.find("svg").attributes("viewBox")).toBe("0 0 24 24");

      await button.trigger("click");
      await flushPromises();
      expect(request).toHaveBeenCalledTimes(1);
      expect(button.text()).toBe("退出全屏");
      expect(button.attributes("aria-pressed")).toBe("true");
      expect(button.find("path").attributes("d")).toBe(
        "M14 10l7-7M20 10h-6V4M3 21l7-7M4 14h6v6",
      );
      expect(button.find("path").attributes("d")).not.toBe(enterIcon);

      await button.trigger("click");
      await flushPromises();
      expect(exit).toHaveBeenCalledTimes(1);
      expect(button.text()).toBe("全屏");
      expect(button.attributes("aria-pressed")).toBe("false");
      expect(button.find("path").attributes("d")).toBe(enterIcon);
      wrapper.unmount();
    } finally {
      restore("requestFullscreen", root, oldRoot);
      restore("exitFullscreen", document, oldExit);
      restore("fullscreenEnabled", document, oldEnabled);
      restore("fullscreenElement", document, oldEl);
    }
  });
});

describe("HomeView：V2.1.2 第三屏进行中项目条（需求6）", () => {
  function mountHomeWithProjects() {
    const reader = useReaderStore();
    reader.spaces = [] as never;
    reader.spacesLoading = false;
    const router = makeViewRouter();
    return { wrapper: mount(HomeView, { global: { plugins: [router] } }), router };
  }

  // v4.2.0：首屏大问题舞台取代空项目条；取不到大问题时退回「挑一个问题」。
  it("无项目也无大问题：舞台给「挑一个问题」，点击去问题库", async () => {
    const { wrapper, router } = mountHomeWithProjects();
    await flushPromises();
    expect(wrapper.find('[data-test="home-project-strip"]').exists()).toBe(false);
    const entry = wrapper.find('[data-test="home-big-go"]');
    expect(entry.text()).toContain("挑一个问题");
    await entry.trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.name).toBe("project");
    wrapper.unmount();
  });

  it("有项目：青绿强调条显示当前卡点与下一步；点击带参直达工作台", async () => {
    const { useProjectStore } = await import("@/stores/project");
    const store = useProjectStore();
    const pid = store.createProject("电赛电源设计");
    store.addBlocker(pid, "输出纹波压不下来", "电赛·电源纹波");
    store.updateBlockerNextStep(pid, store.projects[0].blockers[0].id, "加大输出滤波电容再测");
    const { wrapper, router } = mountHomeWithProjects();
    await flushPromises();
    const strip = wrapper.find('[data-test="home-project-strip"]');
    expect(strip.text()).toContain("电赛电源设计");
    expect(strip.text()).toContain("输出纹波压不下来");
    expect(strip.text()).toContain("加大输出滤波电容再测");
    await wrapper.find('[data-test="home-project-open"]').trigger("click");
    await flushPromises();
    // V2.3.0：学生自己的课题搬到 project-workbench，/app/project 是问题库。
    expect(router.currentRoute.value.name).toBe("project-workbench");
    expect(router.currentRoute.value.query.project).toBe(pid);
    // 青绿强调走令牌，不造新色。
    const home = src("../views/HomeView.vue");
    const stripRule = home.slice(home.indexOf(".home__project-strip {"));
    expect(stripRule.slice(0, 400)).toContain("--c-project");
    wrapper.unmount();
  });
});
