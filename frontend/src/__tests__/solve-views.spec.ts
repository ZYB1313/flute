/**
 * V2.0.0 大题刷题 / 改错题视图的装配测试。
 *
 * 钉住的是 typecheck 看不见的接线与契约：
 * * 路由是绝对路径子路由（V-F4），深链 /app/solve、/app/correct 可达；
 * * 顶栏含「大题刷题」「改错题」两按钮，solve_enabled=false 时隐藏；
 * * verdict 三态渲染：uncertain 显示「待确认」而非「错误」（V-D2）；
 * * 防泄露（V-F3）：即使后端误传 first_error_idx / standard_reason /
 *   answer_md，DOM 里也不得出现它们的值；
 * * 改错三台阶按 stage 推进，台阶二解释以气泡文本呈现。
 */

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("@/api/solve", () => ({
  fetchSolveProblems: vi.fn(),
  checkSolveExpressions: vi.fn(),
  createSolveAttempt: vi.fn(),
  submitSolveStep: vi.fn(),
  completeSolveAttempt: vi.fn(),
  fetchSolveErrorItems: vi.fn(),
  solveErrorStep1: vi.fn(),
  solveErrorStep3: vi.fn(),
  streamSolveExplanation: vi.fn(),
  fetchSolveTrialQuota: vi.fn(),
  generateSolveCorrection: vi.fn(),
}));

// 购买流程组件桩：额度弹窗用例只验证「弹出来/收回去」，真实支付链路
// 由 PurchaseFlow 自己的测试覆盖，这里不打真实 HTTP。
vi.mock("@/components/auth/PurchaseFlow.vue", () => ({
  default: {
    name: "PurchaseFlow",
    props: ["open", "email", "forceAfdian"],
    emits: ["update:open", "acquired"],
    template: '<div class="stub-purchase-flow" />',
  },
}));

vi.mock("@/api/shop", () => ({
  fetchShopOverview: vi.fn().mockResolvedValue({ wallet: { balance: 0 } }),
}));

vi.mock("@/api/invite", () => ({ getInviteOverview: vi.fn() }));

// 顶栏挂载时拉公共站点配置（solve 入口显隐），不 mock 会打真实 HTTP。
vi.mock("@/api/siteApi", () => ({
  getSiteConfig: vi.fn().mockResolvedValue({ site_name: "Flute", solve_enabled: true }),
}));

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "secondary", "quaternary", "disabled"],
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
  fetchSolveTrialQuota,
  generateSolveCorrection,
  solveErrorStep1,
  streamSolveExplanation,
  submitSolveStep,
} from "@/api/solve";
import { router as appRouter } from "@/router";
import { useReaderStore } from "@/stores/reader";
import { useSiteStore } from "@/stores/site";
import CorrectView from "@/views/CorrectView.vue";
import SolveView from "@/views/SolveView.vue";

/** 视图挂载用的最小路由（goCorrect/goSolve 的跳转目标）。 */
function makeViewRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", name: "home", component: { template: "<div/>" } },
      { path: "/app/solve", name: "solve", component: { template: "<div/>" } },
      { path: "/app/correct", name: "correct", component: { template: "<div/>" } },
    ],
  });
}

const mockedProblems = vi.mocked(fetchSolveProblems);
const mockedCreate = vi.mocked(createSolveAttempt);
const mockedSubmit = vi.mocked(submitSolveStep);
const mockedErrorItems = vi.mocked(fetchSolveErrorItems);
const mockedStep1 = vi.mocked(solveErrorStep1);
const mockedStream = vi.mocked(streamSolveExplanation);
const mockedQuota = vi.mocked(fetchSolveTrialQuota);
const mockedGenerate = vi.mocked(generateSolveCorrection);

/** 题目投影：刻意混入「后端误传」的敏感字段，验证前端不渲染它们。 */
const PROBLEM_WITH_LEAK = {
  id: "p1",
  ordinal: 1,
  title: "求极限",
  statement_md: "求 $\\lim_{x \\to 0} \\frac{\\sin x}{x}$",
  ref_steps: [{ ordinal: 1, step_md: "$1$", kind: "routine" }],
  // 以下三个字段后端契约里不存在；这里模拟误传，前端必须无视。
  first_error_idx: 0,
  standard_reason: "秘密错因文案",
  answer_md: "秘密标准答案",
};

const ERROR_ITEM = {
  id: "e1",
  problem_id: "p1",
  problem_title: "求极限",
  statement_md: "题面",
  steps: [
    { ordinal: 1, latex: "x", verdict: "incorrect" },
    { ordinal: 2, latex: "1", verdict: "correct" },
  ],
  stage: "none",
  created_at: null,
  // 误传的敏感字段，同样必须被无视。
  first_error_idx: 0,
  standard_reason: "秘密错因文案",
};

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  const reader = useReaderStore();
  reader.spaces = [{ id: "s1", slug: "book-a", name: "数学分析" }] as never;
  reader.currentSpaceSlug = "book-a";
  // 每次返回深拷贝：store 会就地推进 stage，共享常量会被上一个用例污染。
  mockedProblems.mockImplementation(async () => ({
    problems: [structuredClone(PROBLEM_WITH_LEAK)],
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

describe("路由与顶栏入口（V-F4）", () => {
  it("solve/correct 是绝对路径子路由，深链可达", () => {
    const routes = appRouter.getRoutes();
    const solve = routes.find((r) => r.name === "solve");
    const correct = routes.find((r) => r.name === "correct");
    expect(solve?.path).toBe("/app/solve");
    expect(correct?.path).toBe("/app/correct");
  });

  it("顶栏只含「刷题」大模式单按钮；solve_enabled=false 时隐藏", async () => {
    const site = useSiteStore();
    site.config = { solve_enabled: true } as never;
    const { default: AppHeader } = await import("@/components/layout/AppHeader.vue");
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", name: "home", component: { template: "<div/>" } },
        { path: "/app/solve", name: "solve", component: { template: "<div/>" } },
        { path: "/app/correct", name: "correct", component: { template: "<div/>" } },
      ],
    });
    await router.push("/");
    await router.isReady();
    const pinia = createPinia();
    setActivePinia(pinia);
    useSiteStore().config = { solve_enabled: true } as never;
    const wrapper = mount(AppHeader, { global: { plugins: [pinia, router] } });
    await flushPromises();
    const labels = wrapper.findAll(".app-header__nav-item").map((n) => n.text());
    // 大模式一个入口，小模式切换在页面内的 SolveModeTabs 完成。
    expect(labels).toContain("刷题");
    expect(labels).not.toContain("大题刷题");
    expect(labels).not.toContain("大题陪写");
    expect(labels).not.toContain("改错题");

    // 改错页（小模式）也高亮同一个「刷题」按钮。
    await router.push("/app/correct");
    await flushPromises();
    const solveBtn = wrapper
      .findAll(".app-header__nav-item")
      .find((n) => n.text() === "刷题");
    expect(solveBtn?.attributes("data-active")).toBe("true");
    wrapper.unmount();

    const pinia2 = createPinia();
    setActivePinia(pinia2);
    useSiteStore().config = { solve_enabled: false } as never;
    const wrapper2 = mount(AppHeader, { global: { plugins: [pinia2, router] } });
    await flushPromises();
    const labels2 = wrapper2.findAll(".app-header__nav-item").map((n) => n.text());
    expect(labels2).not.toContain("刷题");
    wrapper2.unmount();
  });
});

describe("SolveView：判定渲染与防泄露", () => {
  it("uncertain 渲染成「待确认」，不是「错误」，且给申诉出口（V-D2）", async () => {
    mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "uncertain", reason: "timeout" });
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find('[data-test="solve-start-p1"]').trigger("click");
    await flushPromises();
    const input = wrapper.find('[data-test="solve-latex-input"]');
    await input.setValue("\\frac{\\sin x}{x}");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    const badge = wrapper.find('[data-test="solve-verdict-1"]');
    expect(badge.text()).toBe("待确认");
    expect(badge.classes()).toContain("solve__verdict--uncertain");
    expect(wrapper.find('[data-test="solve-appeal-1"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("correct/incorrect 分别渲染绿/红徽标", async () => {
    mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "correct" });
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find('[data-test="solve-start-p1"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="solve-latex-input"]').setValue("1");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-verdict-1"]').classes()).toContain(
      "solve__verdict--correct",
    );
    wrapper.unmount();
  });

  it("防泄露：误传的 first_error_idx/standard_reason/answer_md 不进 DOM（V-F3）", async () => {
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find('[data-test="solve-start-p1"]').trigger("click");
    await flushPromises();
    const html = wrapper.html();
    expect(html).not.toContain("秘密错因文案");
    expect(html).not.toContain("秘密标准答案");
    wrapper.unmount();
  });

  it("功能未开放时显示降级空态而非白屏", async () => {
    const { ApiError } = await import("@/api/client");
    mockedProblems.mockRejectedValue(new ApiError("功能未开放", 40400, null, 404));
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    expect(wrapper.text()).toContain("功能未开放");
    wrapper.unmount();
  });
});

describe("CorrectView：三台阶与防泄露", () => {
  it("台阶一猜对后进台阶二；解释文本呈现", async () => {
    mockedStep1.mockResolvedValue({ accepted: true });
    mockedStream.mockReturnValue(
      (async function* () {
        yield { type: "delta", text: "这一步等价无穷小用错了。" };
        yield { type: "done" };
      })(),
    );
    const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="correct-guess-0"]').trigger("click");
    await flushPromises();
    const explainBtn = wrapper.find('[data-test="correct-explain"]');
    expect(explainBtn.exists()).toBe(true);
    await explainBtn.trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="correct-explanation"]').text()).toContain(
      "等价无穷小用错了",
    );
    wrapper.unmount();
  });

  it("防泄露：错题页不渲染误传的敏感字段（V-F3）", async () => {
    const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
    await flushPromises();
    const html = wrapper.html();
    expect(html).not.toContain("秘密错因文案");
    // 学生自己的作答快照应当可见（那是他自己的内容，不是秘密）。
    expect(wrapper.find('[data-test="correct-steps"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("台阶一猜错不扣分：提示再试，仍停留在定位阶段", async () => {
    mockedStep1.mockResolvedValue({ accepted: false });
    const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="correct-guess-1"]').trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("再看看");
    expect(wrapper.find('[data-test="correct-explain"]').exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("刷题大模式：小模式切换、试用额度与自动命制（补充需求）", () => {
  it("两个视图都挂小模式切换条；点「改错题」切到 correct 路由", async () => {
    const router = makeViewRouter();
    await router.push("/app/solve");
    await router.isReady();
    const wrapper = mount(SolveView, { global: { plugins: [router] } });
    await flushPromises();
    expect(wrapper.find('[data-test="solve-mode-tabs"]').exists()).toBe(true);
    const solveTab = wrapper.find('[data-test="solve-tab-solve"]');
    expect(solveTab.text()).toBe("大题陪写");
    expect(solveTab.attributes("aria-selected")).toBe("true");
    await wrapper.find('[data-test="solve-tab-correct"]').trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.name).toBe("correct");
    wrapper.unmount();
  });

  it("试用态显示额度条；非试用态不显示", async () => {
    mockedQuota.mockResolvedValue({
      trial: true,
      limit: 5,
      practice_used: 2,
      correction_used: 1,
    });
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    const bar = wrapper.find('[data-test="solve-quota-bar"]');
    expect(bar.exists()).toBe(true);
    expect(bar.text()).toContain("2/5");
    expect(bar.text()).toContain("1/5");
    wrapper.unmount();

    mockedQuota.mockResolvedValue({
      trial: false,
      limit: 5,
      practice_used: 0,
      correction_used: 0,
    });
    const wrapper2 = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    expect(wrapper2.find('[data-test="solve-quota-bar"]').exists()).toBe(false);
    wrapper2.unmount();
  });

  it("开答遇 40313：弹与自建库一致的购买弹窗；稍后再说收起", async () => {
    const { ApiError } = await import("@/api/client");
    mockedCreate.mockRejectedValue(new ApiError("试用额度已用完", 40313, null, 403));
    mockedQuota.mockResolvedValue({
      trial: true,
      limit: 5,
      practice_used: 5,
      correction_used: 0,
    });
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    expect(wrapper.find('[data-test="solve-quota-modal"]').exists()).toBe(false);
    await wrapper.find('[data-test="solve-start-p1"]').trigger("click");
    await flushPromises();
    const modal = wrapper.find('[data-test="solve-quota-modal"]');
    expect(modal.exists()).toBe(true);
    expect(modal.text()).toContain("购买激活码");
    expect(wrapper.find(".stub-purchase-flow").exists()).toBe(true);
    await wrapper.find('[data-test="solve-quota-later"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-quota-modal"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("改错页「自动命制」按钮调用生成接口并打开新条目", async () => {
    const autoItem = {
      ...structuredClone(ERROR_ITEM),
      id: "e-auto",
      source: "auto",
    };
    mockedGenerate.mockResolvedValue({ item: autoItem as never });
    mockedErrorItems.mockImplementation(async () => ({
      items: [structuredClone(ERROR_ITEM), structuredClone(autoItem)] as never,
    }));
    const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find('[data-test="correct-generate"]').trigger("click");
    await flushPromises();
    expect(mockedGenerate).toHaveBeenCalledWith("book-a");
    // 生成成功直接进三台阶，新条目带「自动命制」来源徽标的队列项也在。
    expect(wrapper.find('[data-test="correct-steps"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("自动命制遇 40313 同样弹购买窗；404 给人话降级", async () => {
    const { ApiError } = await import("@/api/client");
    mockedGenerate.mockRejectedValue(new ApiError("试用额度已用完", 40313, null, 403));
    const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find('[data-test="correct-generate"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-quota-modal"]').exists()).toBe(true);
    await wrapper.find('[data-test="solve-quota-later"]').trigger("click");
    await flushPromises();

    mockedGenerate.mockRejectedValue(new ApiError("无题可命", 40400, null, 404));
    await wrapper.find('[data-test="correct-generate"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-quota-modal"]').exists()).toBe(false);
    expect(wrapper.text()).toContain("暂无可自动命制");
    wrapper.unmount();
  });
});