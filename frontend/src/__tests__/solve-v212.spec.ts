/**
 * V2.1.2 陪写输入整合与「写到下一步」交互（任务7 前端契约）。
 *
 * 钉住的是 typecheck 看不见的装配细节：
 * * 公式输入框兼收思路：蓝模式卡写明「不会写公式就写思路，提交本步 AI 判定」；
 *   列表题专属思路箱/按钮删除（store.submitIdea 保留，仅视图不再挂）；
 * * reveal 门控：verdict ∈ {correct, uncertain} 才解禁＋动态高亮（glow），
 *   incorrect/未提交 disabled；correct 自动补写带 include_anchor=true；
 * * 锚解答面板：kind="key" 的补写行渲染「AI 完整解答 · 关键步 N」，
 *   与 routine 行同走虚线面板，随内容向下延伸；
 * * 源码契约：include_anchor 透传、pulse 动画、reduced-motion 降级。
 *
 * mock 工厂补导出纪律：@/api/solve 工厂必须覆盖 store 顶层 import 的全部函数。
 */

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

/** 源码契约读取（与 solve-v211 同范式：顶层静态 import）。 */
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
  fetchSolveHint,
  fetchSolveProblems,
  fetchSolveRecent,
  fetchSolveTrialQuota,
  generateSolveProblem,
  revealSolveSteps,
  submitSolveStep,
  type SolveGenerateResult,
} from "@/api/solve";
import { useReaderStore } from "@/stores/reader";
import SolveView from "@/views/SolveView.vue";

const mockedProblems = vi.mocked(fetchSolveProblems);
const mockedRecent = vi.mocked(fetchSolveRecent);
const mockedCreate = vi.mocked(createSolveAttempt);
const mockedSubmit = vi.mocked(submitSolveStep);
const mockedQuota = vi.mocked(fetchSolveTrialQuota);
const mockedGenSolve = vi.mocked(generateSolveProblem);
const mockedReveal = vi.mocked(revealSolveSteps);
const mockedHint = vi.mocked(fetchSolveHint);

/** 视图挂载用的最小路由（与 solve-v211 同范式）。 */
function makeViewRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", name: "home", component: { template: "<div/>" } },
      { path: "/app/solve", name: "solve", component: { template: "<div/>" } },
      { path: "/app/correct", name: "correct", component: { template: "<div/>" } },
      { path: "/app/project", name: "project", component: { template: "<div/>" } },
      { path: "/space/:slug", name: "space", component: { template: "<div/>" } },
    ],
  });
}

const PROBLEM = {
  id: "p1",
  ordinal: 1,
  title: "求极限",
  statement_md: "求 $\\lim_{x \\to 0} \\frac{\\sin x}{x}$",
  ref_steps: [{ ordinal: 1, step_md: "$1$", kind: "routine" }],
};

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
  setActivePinia(createPinia());
  vi.clearAllMocks();
  const reader = useReaderStore();
  reader.spaces = [{ id: "s1", slug: "book-a", name: "数学分析" }] as never;
  reader.currentSpaceSlug = "book-a";
  mockedRecent.mockResolvedValue({ problems: [], attempts: [], error_items: [] });
  mockedProblems.mockImplementation(async () => ({
    problems: [structuredClone(PROBLEM)] as never,
  }));
  mockedCreate.mockResolvedValue({ attempt_id: "a1", resumed: false });
  mockedQuota.mockResolvedValue({
    trial: false,
    limit: 5,
    practice_used: 0,
    correction_used: 0,
  });
  mockedGenSolve.mockImplementation(async () => structuredClone(GEN));
  mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "correct" });
  mockedReveal.mockResolvedValue({
    steps: [{ ordinal: 2, kind: "routine", step_md: "$f(b)-f(a)=2$" }],
  });
  mockedHint.mockResolvedValue({ level: 1, max_level: 2, hint_md: "想想**中值定理**" });
});

/** 陪写模式：生成 → 选书 → 进入做题面板（与 solve-views 同范式）。 */
async function mountAndGenerate() {
  const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
  await flushPromises();
  await wrapper.find('[data-test="solve-generate"]').trigger("click");
  await flushPromises();
  await wrapper.find('[data-test="solve-pick-book-a"]').trigger("click");
  await flushPromises();
  return wrapper;
}

/** 列表题模式：选书 → 点题开答。 */
async function mountListProblem() {
  const wrapper = mount(SolveView, { global: { plugins: [makeViewRouter()] } });
  await flushPromises();
  await wrapper.find("select.solve__space").setValue("book-a");
  await flushPromises();
  await wrapper.find('[data-test="solve-start-p1"]').trigger("click");
  await flushPromises();
  return wrapper;
}

describe("SolveView：V2.1.2 输入整合（公式框兼收思路）", () => {
  it("蓝模式卡写明：不会写公式就写思路，提交本步时 AI 理解并判定", async () => {
    const wrapper = await mountAndGenerate();
    const card = wrapper.find('[data-test="solve-mode-card"]');
    expect(card.exists()).toBe(true);
    expect(card.text()).toContain("思路");
    expect(card.text()).toContain("提交本步");
    wrapper.unmount();
  });

  it("列表题删除专属思路箱/按钮；提示球与写到下一步保留", async () => {
    const wrapper = await mountListProblem();
    expect(wrapper.find('[data-test="solve-idea-1"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-idea-box-1"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-idea-input-1"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-idea-send-1"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-hint-1"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="solve-reveal-1"]').exists()).toBe(true);
    wrapper.unmount();
  });
});

describe("SolveView：V2.1.2 写到下一步（门控＋高亮＋锚解答）", () => {
  it("未提交/判错时 reveal 禁用；判对后解禁并带动态高亮", async () => {
    const wrapper = await mountAndGenerate();
    const reveal = wrapper.find('[data-test="solve-reveal-1"]');
    expect(reveal.exists()).toBe(true);
    expect(reveal.attributes("disabled")).toBeDefined();
    expect(reveal.classes()).not.toContain("solve__reveal-btn--glow");

    await wrapper.findAll('[data-test="solve-latex-input"]')[0]!.setValue("f'(\\xi)=1");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    const after = wrapper.find('[data-test="solve-reveal-1"]');
    expect(after.attributes("disabled")).toBeUndefined();
    expect(after.classes()).toContain("solve__reveal-btn--glow");
    wrapper.unmount();
  });

  it("uncertain 不自动补写，但按钮高亮可手点；点击带 include_anchor=true", async () => {
    mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "uncertain" } as never);
    const wrapper = await mountAndGenerate();
    await wrapper.findAll('[data-test="solve-latex-input"]')[0]!.setValue("先把分子分母同除以x");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    expect(mockedReveal).not.toHaveBeenCalled();
    const reveal = wrapper.find('[data-test="solve-reveal-1"]');
    expect(reveal.attributes("disabled")).toBeUndefined();
    expect(reveal.classes()).toContain("solve__reveal-btn--glow");
    await reveal.trigger("click");
    await flushPromises();
    expect(mockedReveal).toHaveBeenCalledWith("a1", 1, true);
    wrapper.unmount();
  });

  it("判对自动补写带 include_anchor=true；key 行渲染「AI 完整解答」锚面板", async () => {
    mockedReveal.mockResolvedValue({
      steps: [
        { ordinal: 1, kind: "key", step_md: "$f'(\\xi)=1$ 的完整推导" },
        { ordinal: 2, kind: "routine", step_md: "$f(b)-f(a)=2$" },
      ],
    } as never);
    const wrapper = await mountAndGenerate();
    await wrapper.findAll('[data-test="solve-latex-input"]')[0]!.setValue("f'(\\xi)=1");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    expect(mockedReveal).toHaveBeenCalledWith("a1", 1, true);
    const anchor = wrapper.find('[data-test="solve-anchor-1"]');
    expect(anchor.exists()).toBe(true);
    expect(anchor.text()).toContain("AI 完整解答");
    // routine 行照旧渲染，锚面板不是输入槽。
    expect(wrapper.find('[data-test="solve-routine-2"]').exists()).toBe(true);
    expect(anchor.find("textarea").exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("V2.1.2 源码契约：include_anchor 透传 / 脉冲高亮 / 动效降级", () => {
  it("api 与 store 透传 include_anchor；视图 glow 脉冲且 reduced-motion 关闭", () => {
    const api = src("../api/solve.ts");
    expect(api).toContain("include_anchor");
    const store = src("../stores/solve.ts");
    expect(store).toContain("includeAnchor");
    const solve = src("../views/SolveView.vue");
    expect(solve).toContain("solve__reveal-btn--glow");
    expect(solve).toContain("@keyframes");
    expect(solve).toContain("prefers-reduced-motion");
    // 专属思路箱整体退场（样式与模板都不留）。
    expect(solve).not.toContain("solve__idea-box");
    expect(solve).not.toContain("solve-idea-input");
  });
});
