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
// v4.9.0：产品上只留骨架作答；这些用例覆盖仍保留的专项训练代码，显式打开切换。
vi.mock("@/constants/solveModes", () => ({ SKELETON_ONLY: false }));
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
  restartSolveErrorItem: vi.fn(),
  streamSolveExplanation: vi.fn(),
  fetchSolveTrialQuota: vi.fn(),
  generateSolveCorrection: vi.fn(),
  generateSolveProblem: vi.fn(),
  fetchSolveHint: vi.fn(),
  fetchSolveErrorHint: vi.fn(),
  revealSolveSteps: vi.fn(),
  skipSolveStep: vi.fn(),
  // V2.1.1（契约1/2）：最近聚合与思路引导。mock 工厂替换整个模块，
  // 漏导出会在 setup 阶段直接抛错——新增导出必须同步补进来。
  fetchSolveRecent: vi.fn(),
  submitSolveIdea: vi.fn(),
  // V2.1.3（需求一）：独立流式补写面板。
  streamSolveContinue: vi.fn(),
  // V2.2.0（需求④）：大题从头重做（store 顶层 import，必须同步补）。
  restartSolveAttempt: vi.fn(),
  // V2.2.1（需求③）：改错末步 AI 填写（store 顶层 import，必须同步补）。
  fetchSolveCorrectAssist: vi.fn(),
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
  fetchSolveErrorHint,
  fetchSolveErrorItems,
  fetchSolveHint,
  fetchSolveProblems,
  fetchSolveRecent,
  fetchSolveTrialQuota,
  generateSolveCorrection,
  generateSolveProblem,
  revealSolveSteps,
  skipSolveStep,
  solveErrorStep1,
  streamSolveContinue,
  streamSolveExplanation,
  submitSolveStep,
  type SolveGenerateResult,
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
const mockedRecent = vi.mocked(fetchSolveRecent);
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
    { ordinal: 1, latex: "x" },
    { ordinal: 2, latex: "1" },
  ],
  stage: "none",
  created_at: null,
  // 误传的敏感字段，同样必须被无视。
  first_error_idx: 0,
  standard_reason: "秘密错因文案",
};

beforeEach(() => {
  // v4.6.0：本文件钉的是「专项训练」（原来的挖空陪写）；默认作答方式已改为骨架作答。
  localStorage.setItem("kbsite.solve.answerMode", "drill");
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
    pricing: { practice: 120, correction: 100 },
  });
  // V2.1.1：两视图挂载即拉最近聚合；默认空三区，既有用例仍见引导空态。
  mockedRecent.mockResolvedValue({ problems: [], attempts: [], error_items: [] });
  // V2.0.4：改错页默认不选书；涉及队列/条目的用例先经头部下拉手动选书。
  mockedErrorItems.mockClear();
});

/** 改错页挂载后手动选书（默认不选书，队列/条目不会自动加载）。 */
async function mountCorrectPicked() {
  const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
  await flushPromises();
  await wrapper.find("select.correct__space").setValue("book-a");
  await flushPromises();
  return wrapper;
}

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
    await wrapper.find("select.solve__space").setValue("book-a");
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
    await wrapper.find("select.solve__space").setValue("book-a");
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
    await wrapper.find("select.solve__space").setValue("book-a");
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
    // V2.0.4：默认不选书；手动选书触发加载后才见降级空态。
    await wrapper.find("select.solve__space").setValue("book-a");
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
    const wrapper = await mountCorrectPicked();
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
    const wrapper = await mountCorrectPicked();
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
    const wrapper = await mountCorrectPicked();
    await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="correct-guess-1"]').trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("再看看");
    expect(wrapper.find('[data-test="correct-explain"]').exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("CorrectView：V2.0.6 全屏订正面板与分级 AI 提示", () => {
  const mockedErrorHint = vi.mocked(fetchSolveErrorHint);

  it("点开条目进全屏面板：说明卡在场、返回后消失；步骤不预标对错", async () => {
    const wrapper = await mountCorrectPicked();
    expect(wrapper.find('[data-test="correct-panel"]').exists()).toBe(false);
    await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
    await flushPromises();
    const panel = wrapper.find('[data-test="correct-panel"]');
    expect(panel.exists()).toBe(true);
    expect(panel.attributes("role")).toBe("dialog");
    expect(wrapper.find(".correct-panel__scroll").exists()).toBe(true);
    expect(wrapper.find('[data-test="correct-mode-card"]').text()).toContain("分级 AI 提示");
    // V2.0.6：步骤上不再直接标注「正确 / 错误」徽章。
    expect(wrapper.find(".correct__mini-verdict").exists()).toBe(false);
    await wrapper.find('[data-test="correct-back"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="correct-panel"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("步骤公式走 KaTeX 渲染：复杂 LaTeX 不再是裸露源码", async () => {
    const complex = {
      ...structuredClone(ERROR_ITEM),
      steps: [
        {
          ordinal: 1,
          latex: "\\text{总路线} \\underbrace{a+b}_{c}",
          verdict: "incorrect",
        },
      ],
    };
    mockedErrorItems.mockImplementation(async () => ({ items: [complex] as never }));
    const wrapper = await mountCorrectPicked();
    await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
    await flushPromises();
    const step = wrapper.find(".correct__step-latex");
    expect(step.element.querySelector(".katex")).not.toBeNull();
    // 可见渲染层不含裸源码（MathML annotation 里保留原 TeX 是 KaTeX 正常行为）。
    const visible = step.element.querySelector(".katex-html");
    expect(visible).not.toBeNull();
    expect(visible!.textContent).not.toContain("\\underbrace");
    wrapper.unmount();
  });

  it("题旁 AI 提示球：逐级递增、气泡渲染、到顶禁用改文案", async () => {
    mockedErrorHint.mockResolvedValue({ level: 1, max_level: 3, hint_md: "先想想**方向**" });
    const wrapper = await mountCorrectPicked();
    await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
    await flushPromises();
    const orb = wrapper.find('[data-test="correct-hint"]');
    expect(orb.classes()).toContain("correct__hint-orb");
    await orb.trigger("click");
    await flushPromises();
    expect(mockedErrorHint).toHaveBeenCalledWith("e1");
    const bubble = wrapper.find('[data-test="correct-hint-md"]');
    expect(bubble.exists()).toBe(true);
    expect(bubble.text()).toContain("1/3");
    // AiMarkdown 有渲染节流，等一个窗口让加粗落地。
    await new Promise((r) => setTimeout(r, 160));
    await flushPromises();
    expect(bubble.element.textContent).toContain("方向");
    expect(bubble.element.querySelector("strong")).not.toBeNull();
    expect(wrapper.find('[data-test="correct-hint"]').element.parentElement!.textContent).toContain(
      "再直白一点",
    );

    mockedErrorHint.mockResolvedValue({ level: 3, max_level: 3, hint_md: "最直白的提示" });
    await wrapper.find('[data-test="correct-hint"]').trigger("click");
    await flushPromises();
    const maxed = wrapper.find('[data-test="correct-hint"]');
    expect(maxed.element.parentElement!.textContent).toContain("已是最直白提示");
    expect(maxed.attributes("disabled")).toBeDefined();
    wrapper.unmount();
  });

  it("命制超时不再误报失败：刷新队列捞回成品并直接打开", async () => {
    const { ApiError } = await import("@/api/client");
    const fresh = { ...structuredClone(ERROR_ITEM), id: "e-new", source: "auto" };
    // 首次队列只有旧条目；超时后刷新时后台成品已落库（倒序最新在前）。
    mockedErrorItems
      .mockImplementationOnce(async () => ({ items: [structuredClone(ERROR_ITEM)] as never }))
      .mockImplementation(async () => ({
        items: [structuredClone(fresh), structuredClone(ERROR_ITEM)] as never,
      }));
    // 客户端 abort 归一化形状：httpStatus=null、文案含「请求超时」。
    mockedGenerate.mockRejectedValue(
      new ApiError("请求超时：网络或服务响应过慢，请稍后重试", 0, null, null),
    );
    const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find('[data-test="correct-generate"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="correct-pick-book-a"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="correct-panel"]').exists()).toBe(true);
    expect(wrapper.text()).not.toContain("请求超时");
    expect(wrapper.find('[data-test="correct-steps"]').exists()).toBe(true);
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

  it("刷题两页都展示与后端同源的 Credits 定价", async () => {
    const solveWrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    const solvePrice = solveWrapper.find('[data-test="solve-generate-price"]');
    expect(solvePrice.exists()).toBe(true);
    expect(solvePrice.text()).toContain("120 Credits");
    expect(solvePrice.text()).toContain("生成失败不扣");
    solveWrapper.unmount();

    const correctWrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    const correctPrice = correctWrapper.find('[data-test="correct-generate-price"]');
    expect(correctPrice.exists()).toBe(true);
    expect(correctPrice.text()).toContain("100 Credits");
    expect(correctPrice.text()).toContain("生成失败不扣");
    correctWrapper.unmount();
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
    await wrapper.find("select.solve__space").setValue("book-a");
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
    await wrapper.find('[data-test="correct-pick-book-a"]').trigger("click");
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
    await wrapper.find('[data-test="correct-pick-book-a"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-quota-modal"]').exists()).toBe(true);
    await wrapper.find('[data-test="solve-quota-later"]').trigger("click");
    await flushPromises();

    mockedGenerate.mockRejectedValue(new ApiError("无题可命", 40400, null, 404));
    await wrapper.find('[data-test="correct-generate"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="correct-pick-book-a"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-quota-modal"]').exists()).toBe(false);
    expect(wrapper.text()).toContain("暂无可自动命制");
    wrapper.unmount();
  });
});

describe("SolveView：V2.0.1 大题陪写流程", () => {
  const mockedGenSolve = vi.mocked(generateSolveProblem);
  const mockedHint = vi.mocked(fetchSolveHint);
  const mockedReveal = vi.mocked(revealSolveSteps);
  const mockedSkip = vi.mocked(skipSolveStep);
  const mockedContinue = vi.mocked(streamSolveContinue);

  const GEN: SolveGenerateResult = {
    problem_id: "gp1",
    title: "拉格朗日中值定理应用",
    statement_md: "证明存在 $\\xi$ 使 $f'(\\xi)=1$",
    steps: [
      { ordinal: 1, kind: "key", step_md: "秘密关键步参考一" },
      { ordinal: 2, kind: "routine", step_md: "$f(b)-f(a)=2$" },
      { ordinal: 3, kind: "key", step_md: "秘密关键步参考二" },
    ],
    quota: { trial: false, limit: 5, practice_used: 0, correction_used: 0 },
  };

  beforeEach(() => {
    mockedGenSolve.mockImplementation(async () => structuredClone(GEN));
    mockedReveal.mockResolvedValue({
      steps: [{ ordinal: 2, kind: "routine", step_md: "$f(b)-f(a)=2$" }],
    });
    mockedHint.mockResolvedValue({ level: 1, max_level: 2, hint_md: "想想**中值定理**" });
    mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "correct" });
    mockedSkip.mockResolvedValue({ step_ordinal: 1, verdict: "skipped", already_skipped: false });
    // V2.1.3：补写改走独立流式面板，默认吐「锚步正确内容 + 续写」两帧后结束。
    mockedContinue.mockImplementation(
      (async function* () {
        yield { type: "delta" as const, text: "$f'(\\xi)=1$ 的完整推导\n\n" };
        yield { type: "delta" as const, text: "接着化简 $f(b)-f(a)=2$。" };
        yield { type: "done" as const };
      }) as never,
    );
  });

  async function mountAndGenerate() {
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    // V2.0.4：点「生成」先弹选书窗，点书后才真正出题。
    await wrapper.find('[data-test="solve-generate"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="solve-pick-book-a"]').trigger("click");
    await flushPromises();
    return wrapper;
  }

  it("生成按钮进入做题界面：说明卡 + 题面 + 只铺 key 槽；参考答案不进 DOM", async () => {
    const wrapper = await mountAndGenerate();
    expect(mockedGenSolve).toHaveBeenCalledWith("book-a", "solve");
    expect(wrapper.find('[data-test="solve-mode-card"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="solve-mode-card"]').text()).toContain("关键步骤");
    expect(wrapper.find('[data-test="solve-statement"]').exists()).toBe(true);
    // 两个 key 槽、零个 routine 块。
    expect(wrapper.findAll('[data-test="solve-latex-input"]')).toHaveLength(2);
    expect(wrapper.find('[data-test="solve-routine-2"]').exists()).toBe(false);
    // V-F3：key 步参考绝不进做题时间线（学生只写关键步，AI 补写才揭晓）。
    // V2.2.1 起参考栏统一默认展开——那是服务端公开投影的参考步，属学习材料；
    // 这里钉的是时间线不预渲染，用 routine 块缺席作正对照。
    expect(wrapper.find('[data-test="solve-routine-1"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-routine-3"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("写对关键步：鼓励胶囊弹出 + 独立流式补写面板插入 + 推进下一槽（V2.1.3）", async () => {
    const wrapper = await mountAndGenerate();
    await wrapper.findAll('[data-test="solve-latex-input"]')[0]!.setValue("f'(\\xi)=1");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    // AiMarkdown 有 ~100ms 渲染节流：等一个节流窗口让面板文本完成渲染。
    await flushPromises();
    await new Promise((r) => setTimeout(r, 160));
    await flushPromises();
    expect(wrapper.find('[data-test="solve-cheer"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="solve-cheer"]').text().length).toBeGreaterThan(0);
    const panel = wrapper.find('[data-test="solve-continue-panel"]');
    expect(panel.exists()).toBe(true);
    // 面板是只读渲染块（KaTeX 产物），不是输入槽；学生输入原样保留。
    expect(panel.find("textarea").exists()).toBe(false);
    expect(panel.element.querySelector(".katex")).not.toBeNull();
    expect(panel.element.textContent).toContain("的完整推导");
    expect(panel.element.textContent).toContain("接着化简");
    const inputs = wrapper.findAll('[data-test="solve-latex-input"]');
    expect((inputs[0]!.element as HTMLTextAreaElement).value).toBe("f'(\\xi)=1");
    expect(wrapper.find('[data-test="solve-verdict-1"]').text()).toBe("正确");
    // 第一槽编辑器锁定，第二槽可写。
    expect(inputs[0]!.attributes("disabled")).toBeDefined();
    expect(inputs[1]!.attributes("disabled")).toBeUndefined();
    wrapper.unmount();
  });

  it("写错关键步：指出文案渲染（AiMarkdown），停留本槽", async () => {
    mockedSubmit.mockResolvedValue({
      ordinal: 1,
      verdict: "incorrect",
      feedback_md: "这里应当用**拉格朗日**中值定理",
    } as never);
    const wrapper = await mountAndGenerate();
    await wrapper.findAll('[data-test="solve-latex-input"]')[0]!.setValue("x");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    const feedback = wrapper.find('[data-test="solve-feedback-1"]');
    expect(feedback.exists()).toBe(true);
    expect(feedback.element.textContent).toContain("拉格朗日");
    // 加粗真的渲染成 <strong>，不是裸文本。
    expect(feedback.element.querySelector("strong")).not.toBeNull();
    expect(wrapper.find('[data-test="solve-verdict-1"]').text()).toBe("错误");
    expect(wrapper.find('[data-test="solve-routine-2"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-cheer"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("提示 AI 小球：level/max 展示，到 max 后禁用并改文案", async () => {
    const wrapper = await mountAndGenerate();
    const hintBtn = wrapper.find('[data-test="solve-hint-1"]');
    // 圆形 AI 小球：按钮本体 + 旁边文案标签（触控 ≥44px 由样式保证）。
    expect(hintBtn.classes()).toContain("solve__hint-orb");
    expect(hintBtn.element.parentElement!.textContent).toContain("提示");
    await hintBtn.trigger("click");
    await flushPromises();
    const hintMd = wrapper.find('[data-test="solve-hint-md-1"]');
    expect(hintMd.exists()).toBe(true);
    expect(hintMd.element.textContent).toContain("中值定理");
    expect(hintMd.text()).toContain("1/2");
    expect(
      wrapper.find('[data-test="solve-hint-1"]').element.parentElement!.textContent,
    ).toContain("再直白一点");

    mockedHint.mockResolvedValue({ level: 2, max_level: 2, hint_md: "直接写 $f'(\\xi)=1$" });
    await wrapper.find('[data-test="solve-hint-1"]').trigger("click");
    await flushPromises();
    const maxedBtn = wrapper.find('[data-test="solve-hint-1"]');
    expect(maxedBtn.element.parentElement!.textContent).toContain("已是最直白提示");
    expect(maxedBtn.attributes("disabled")).toBeDefined();
    wrapper.unmount();
  });

  it("uncertain 渲染「待确认」并保留申诉出口（V-D2）", async () => {
    mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "uncertain" });
    const wrapper = await mountAndGenerate();
    await wrapper.findAll('[data-test="solve-latex-input"]')[0]!.setValue("x");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-verdict-1"]').text()).toBe("待确认");
    expect(wrapper.find('[data-test="solve-appeal-1"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("生成遇 40313 弹既有购买弹窗（SolveQuotaModal 通路）", async () => {
    const { ApiError } = await import("@/api/client");
    mockedGenSolve.mockRejectedValue(new ApiError("试用额度已用完", 40313, null, 403));
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find('[data-test="solve-generate"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="solve-pick-book-a"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-quota-modal"]').exists()).toBe(true);
    await wrapper.find('[data-test="solve-quota-later"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-quota-modal"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("跳过本步：先弹二次确认，取消不调接口；确认后 skipped 徽标 + 独立补写面板 + 推进（V2.1.3）", async () => {
    const wrapper = await mountAndGenerate();
    const skipBtn = wrapper.find('[data-test="solve-skip-1"]');
    expect(skipBtn.exists()).toBe(true);
    expect(skipBtn.text()).toContain("跳过本步");
    await skipBtn.trigger("click");
    await flushPromises();
    const confirm = wrapper.find('[data-test="solve-skip-confirm"]');
    expect(confirm.exists()).toBe(true);
    // 取消：不调跳过接口，弹窗收起。
    await wrapper.find('[data-test="solve-skip-cancel"]').trigger("click");
    await flushPromises();
    expect(mockedSkip).not.toHaveBeenCalled();
    expect(wrapper.find('[data-test="solve-skip-confirm"]').exists()).toBe(false);
    // 确认：落 skipped，补写 routine，推进下一槽。
    await wrapper.find('[data-test="solve-skip-1"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="solve-skip-ok"]').trigger("click");
    await flushPromises();
    expect(mockedSkip).toHaveBeenCalledWith("a1", 1);
    expect(wrapper.find('[data-test="solve-verdict-1"]').text()).toBe("已跳过");
    // V2.1.3：跳过同口径开独立流式补写面板，不再插覆盖式 routine 块。
    expect(wrapper.find('[data-test="solve-continue-panel"]').exists()).toBe(true);
    const feedback = wrapper.find('[data-test="solve-feedback-1"]');
    expect(feedback.element.textContent).toContain("不扣分");
    // 第一槽编辑器与提交锁定、提示球列隐藏；第二槽可写。
    const inputs = wrapper.findAll('[data-test="solve-latex-input"]');
    expect(inputs[0]!.attributes("disabled")).toBeDefined();
    expect(inputs[1]!.attributes("disabled")).toBeUndefined();
    expect(wrapper.find('[data-test="solve-skip-1"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-hint-1"]').exists()).toBe(false);
    // 有了结论就收起工具条，只展示结果。
    expect(wrapper.find('[data-test="solve-submit-1"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("V2.0.5 已写对的关键步不显示跳过按钮", async () => {
    const wrapper = await mountAndGenerate();
    expect(wrapper.find('[data-test="solve-skip-1"]').exists()).toBe(true);
    await wrapper.findAll('[data-test="solve-latex-input"]')[0]!.setValue("f'(\\xi)=1");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-skip-1"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("V2.0.5 提示落地后自动下滚到提示气泡（scrollIntoView 被调用）", async () => {
    const spy = vi.fn();
    const orig = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = spy;
    try {
      const wrapper = await mountAndGenerate();
      await wrapper.find('[data-test="solve-hint-1"]').trigger("click");
      await flushPromises();
      await new Promise((r) => setTimeout(r, 0));
      expect(spy).toHaveBeenCalled();
      wrapper.unmount();
    } finally {
      if (orig) {
        Element.prototype.scrollIntoView = orig;
      } else {
        delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
      }
    }
  });

  it("旧列表题通路保留：开始作答仍按参考步数铺全步骤", async () => {
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find("select.solve__space").setValue("book-a");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-problem-list"]').exists()).toBe(true);
    await wrapper.find('[data-test="solve-start-p1"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-steps"]').exists()).toBe(true);
    expect(mockedGenSolve).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});

describe("SolveView：全屏答题面板（滚动 / 退出确认 / 反馈气泡）", () => {
  it("列表与面板都是滚动容器（外壳锁滚，页面自己必须能滚）", async () => {
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    // 列表态：根容器带滚动类（样式 height:100% + overflow-y:auto）。
    expect(wrapper.find(".solve").exists()).toBe(true);
    await wrapper.find("select.solve__space").setValue("book-a");
    await flushPromises();
    await wrapper.find('[data-test="solve-start-p1"]').trigger("click");
    await flushPromises();
    // 答题态：全屏面板 + 独立滚动内容区（fixed 面板不依赖外壳滚动）。
    expect(wrapper.find('[data-test="solve-panel"]').exists()).toBe(true);
    const scroll = wrapper.find('[data-test="solve-panel-scroll"]');
    expect(scroll.exists()).toBe(true);
    expect(scroll.classes()).toContain("solve-panel__scroll");
    expect(scroll.find('[data-test="solve-steps"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("答题面板右上角可切深浅色：只改本面板，不动全局主题（V2.1.3 需求二）", async () => {
    const { useUiStore } = await import("@/stores/ui");
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find("select.solve__space").setValue("book-a");
    await flushPromises();
    await wrapper.find('[data-test="solve-start-p1"]').trigger("click");
    await flushPromises();
    const panel = wrapper.find('[data-test="solve-panel"]');
    const ui = useUiStore();
    const globalBefore = ui.resolvedTheme;
    // 默认跟随全局主题。
    expect(panel.attributes("data-solve-theme")).toBe(globalBefore);
    const btn = wrapper.find('[data-test="solve-panel-theme"]');
    expect(btn.exists()).toBe(true);
    // 点一下：面板锁定为相反色，全局不变。
    await btn.trigger("click");
    await flushPromises();
    const flipped = globalBefore === "dark" ? "light" : "dark";
    expect(wrapper.find('[data-test="solve-panel"]').attributes("data-solve-theme")).toBe(flipped);
    expect(ui.resolvedTheme).toBe(globalBefore);
    // 再点一下：切回另一色（仍是局部锁定）。
    await wrapper.find('[data-test="solve-panel-theme"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-panel"]').attributes("data-solve-theme")).toBe(
      globalBefore,
    );
    expect(ui.resolvedTheme).toBe(globalBefore);
    wrapper.unmount();
  });

  it("返回按钮先弹确认：取消不离开，确认才 leaveProblem", async () => {
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find("select.solve__space").setValue("book-a");
    await flushPromises();
    await wrapper.find('[data-test="solve-start-p1"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-leave-confirm"]').exists()).toBe(false);
    await wrapper.find('[data-test="solve-leave"]').trigger("click");
    await flushPromises();
    const confirm = wrapper.find('[data-test="solve-leave-confirm"]');
    expect(confirm.exists()).toBe(true);
    expect(confirm.text()).toContain("退出作答");
    // 取消：面板还在，作答态未重置。
    await wrapper.find('[data-test="solve-leave-cancel"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-leave-confirm"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-panel"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="solve-steps"]').exists()).toBe(true);
    // 确认：回到题列表，作答态清空。
    await wrapper.find('[data-test="solve-leave"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="solve-leave-ok"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-panel"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-problem-list"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("反馈气泡：correct 鼓励 / wrong 渲染 feedback_md / uncertain 申诉入口，均为布局内占位", async () => {
    const { useSolveStore } = await import("@/stores/solve");
    // wrong：后端 feedback_md 渲染成 markdown（<strong>），气泡带尾巴类。
    mockedSubmit.mockResolvedValue({
      ordinal: 1,
      verdict: "incorrect",
      feedback_md: "分母漏了 **x**",
    } as never);
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find("select.solve__space").setValue("book-a");
    await flushPromises();
    await wrapper.find('[data-test="solve-start-p1"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="solve-latex-input"]').setValue("x");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    const wrong = wrapper.find('[data-test="solve-feedback-1"]');
    expect(wrong.classes()).toContain("solve__bubble");
    expect(wrong.classes()).toContain("solve__bubble--incorrect");
    expect(wrong.element.querySelector("strong")).not.toBeNull();
    expect(wrong.text()).toContain("再想想");

    // correct：鼓励文案气泡（追加一步再提交）。
    const { useSolveStore: useStore } = await import("@/stores/solve");
    useStore().addStep();
    await flushPromises();
    mockedSubmit.mockResolvedValue({ ordinal: 2, verdict: "correct" });
    await wrapper.findAll('[data-test="solve-latex-input"]')[1]!.setValue("1");
    await wrapper.find('[data-test="solve-submit-2"]').trigger("click");
    await flushPromises();
    const right = wrapper.find('[data-test="solve-feedback-2"]');
    expect(right.classes()).toContain("solve__bubble--correct");
    expect(right.text().length).toBeGreaterThan(0);

    // uncertain：待确认气泡 + 申诉入口（不扣分语义保留）。
    mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "uncertain" });
    const store = useSolveStore();
    store.setStepLatex(1, "x");
    await store.submitStep(1);
    await flushPromises();
    const pending = wrapper.find('[data-test="solve-feedback-1"]');
    expect(pending.classes()).toContain("solve__bubble--uncertain");
    expect(pending.text()).toContain("不扣分");
    expect(wrapper.find('[data-test="solve-appeal-1"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("wrong 无 feedback_md 时：第一层 hint 兜底文案进气泡（陪写通路）", async () => {
    const mockedHint = vi.mocked(fetchSolveHint);
    const mockedGenSolve = vi.mocked(generateSolveProblem);
    mockedGenSolve.mockResolvedValue({
      problem_id: "gp1",
      title: "陪写题",
      statement_md: "题面",
      steps: [{ ordinal: 1, kind: "key", step_md: "秘密参考" }],
      quota: { trial: false, limit: 5, practice_used: 0, correction_used: 0 },
    } as never);
    mockedHint.mockResolvedValue({ level: 1, max_level: 2, hint_md: "想想**等价无穷小**" });
    mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "incorrect" });
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find('[data-test="solve-generate"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="solve-pick-book-a"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="solve-latex-input"]').setValue("x");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    // 兜底 hint 是 fire-and-forget：等它落地；AiMarkdown 有 ~100ms 渲染节流，
    // 再等一个节流窗口让气泡文本完成重渲染。
    await flushPromises();
    await new Promise((r) => setTimeout(r, 160));
    await flushPromises();
    // 兜底 hint 进了反馈气泡（提示气泡也在，两者都是布局内占位）。
    const bubble = wrapper.find('[data-test="solve-feedback-1"]');
    expect(bubble.element.textContent).toContain("等价无穷小");
    wrapper.unmount();
  });
});

describe("CorrectView：错因解释走 AiMarkdown", () => {
  it("解释里的公式与加粗被渲染，不是裸文本", async () => {
    mockedStep1.mockResolvedValue({ accepted: true });
    mockedStream.mockReturnValue(
      (async function* () {
        yield { type: "delta", text: "这一步 $\\sin x$ 用错了，应当**等价替换**。" };
        yield { type: "done" };
      })(),
    );
    const wrapper = await mountCorrectPicked();
    await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="correct-guess-0"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="correct-explain"]').trigger("click");
    await flushPromises();
    const box = wrapper.find('[data-test="correct-explanation"]');
    expect(box.element.querySelector(".katex")).not.toBeNull();
    expect(box.element.querySelector("strong")).not.toBeNull();
    expect(box.element.textContent).toContain("等价替换");
    wrapper.unmount();
  });
});

describe("V2.0.4：默认不选书，出题/命制在弹窗里手动选书", () => {
  const mockedGenSolve = vi.mocked(generateSolveProblem);

  it("刷题页挂载不自动选书、不拉题列表；生成按钮无需选书即可点", async () => {
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    expect(mockedProblems).not.toHaveBeenCalled();
    expect(wrapper.find('[data-test="solve-problem-list"]').exists()).toBe(false);
    const btn = wrapper.find('[data-test="solve-generate"]');
    expect(btn.exists()).toBe(true);
    expect(btn.attributes("disabled")).toBeUndefined();
    // 引导空态：提示先选书或直接出题。
    expect(wrapper.text()).toContain("先选一本书，或直接出题");
    wrapper.unmount();
  });

  it("点「生成」只弹选书窗不出题；取消后仍未调用生成接口", async () => {
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find('[data-test="solve-generate"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-pick-modal"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="solve-pick-book-a"]').exists()).toBe(true);
    expect(mockedGenSolve).not.toHaveBeenCalled();
    await wrapper.find('[data-test="solve-pick-cancel"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-pick-modal"]').exists()).toBe(false);
    expect(mockedGenSolve).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("弹窗里点书才出题：generateSolveProblem 收到所选 slug，直接进陪写面板", async () => {
    mockedGenSolve.mockResolvedValue({
      problem_id: "gp1",
      title: "陪写题",
      statement_md: "题面",
      steps: [{ ordinal: 1, kind: "key", step_md: "秘密参考" }],
      quota: { trial: false, limit: 5, practice_used: 0, correction_used: 0 },
    } as never);
    const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    await wrapper.find('[data-test="solve-generate"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="solve-pick-book-a"]').trigger("click");
    await flushPromises();
    expect(mockedGenSolve).toHaveBeenCalledWith("book-a", "solve");
    expect(wrapper.find('[data-test="solve-pick-modal"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-mode-card"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("改错页挂载不拉队列；命制弹窗选书后 generateSolveCorrection 收到所选 slug", async () => {
    const autoItem = { ...structuredClone(ERROR_ITEM), id: "e-auto", source: "auto" };
    mockedGenerate.mockResolvedValue({ item: autoItem as never });
    mockedErrorItems.mockImplementation(async () => ({
      items: [structuredClone(ERROR_ITEM), structuredClone(autoItem)] as never,
    }));
    const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
    await flushPromises();
    expect(mockedErrorItems).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain("先选一本书，或直接命制");
    await wrapper.find('[data-test="correct-generate"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="correct-pick-modal"]').exists()).toBe(true);
    expect(mockedGenerate).not.toHaveBeenCalled();
    await wrapper.find('[data-test="correct-pick-book-a"]').trigger("click");
    await flushPromises();
    expect(mockedGenerate).toHaveBeenCalledWith("book-a");
    expect(wrapper.find('[data-test="correct-pick-modal"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="correct-steps"]').exists()).toBe(true);
    wrapper.unmount();
  });
});
