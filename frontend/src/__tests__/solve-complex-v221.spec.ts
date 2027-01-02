/**
 * V2.2.1（需求④）：陪写复杂关键步——气泡提示 + AI 代写。
 *
 * 钉住的是装配细节：
 * * 复杂参考步（极限式/半角倍角变形/嵌套分式）的关键步卡片弹出对话气泡，
 *   文案逐字为「这一步输入有些复杂，你只需要写出所用的公式名称或思路方向，
 *   我可以帮你完成。」；简单关键步不弹（正对照）。
 * * 气泡内「AI 帮我写」调 store.assistKeyStep → reveal(include_anchor=true)，
 *   代写内容进只读面板，学生输入框不被覆盖。
 * * 写对/跳过后气泡收起；列表题模式同一套气泡。
 *
 * mock 工厂补导出纪律：@/api/solve 工厂必须覆盖 store 顶层 import 的全部函数。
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
  streamSolveContinue: vi.fn(),
  fetchSolveTrialQuota: vi.fn(),
  generateSolveCorrection: vi.fn(),
  generateSolveProblem: vi.fn(),
  fetchSolveHint: vi.fn(),
  fetchSolveErrorHint: vi.fn(),
  revealSolveSteps: vi.fn(),
  skipSolveStep: vi.fn(),
  fetchSolveRecent: vi.fn(),
  submitSolveIdea: vi.fn(),
  restartSolveAttempt: vi.fn(),
  fetchSolveCorrectAssist: vi.fn(),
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
  streamSolveContinue,
  submitSolveStep,
} from "@/api/solve";
import { useReaderStore } from "@/stores/reader";
import { useSolveStore } from "@/stores/solve";
import SolveView from "@/views/SolveView.vue";

const mockedProblems = vi.mocked(fetchSolveProblems);
const mockedRecent = vi.mocked(fetchSolveRecent);
const mockedCreate = vi.mocked(createSolveAttempt);
const mockedSubmit = vi.mocked(submitSolveStep);
const mockedQuota = vi.mocked(fetchSolveTrialQuota);
const mockedGenSolve = vi.mocked(generateSolveProblem);
const mockedReveal = vi.mocked(revealSolveSteps);
const mockedContinue = vi.mocked(streamSolveContinue);

/** 用户指定的气泡文案（逐字）。 */
const BUBBLE_TEXT =
  "这一步输入有些复杂，你只需要写出所用的公式名称或思路方向，我可以帮你完成。";

/** 陪写题：关键步 1 是重要极限（复杂），关键步 3 是简单式（正对照）。 */
const GEN_COMPLEX = {
  problem_id: "gp-cx",
  title: "重要极限应用",
  statement_md: "求 $\\lim_{x \\to 0} \\frac{\\sin 3x}{x}$。",
  steps: [
    { ordinal: 1, kind: "key", step_md: "重要极限 $\\lim_{x \\to 0} \\frac{\\sin x}{x} = 1$" },
    { ordinal: 2, kind: "routine", step_md: "$3$" },
    { ordinal: 3, kind: "key", step_md: "整理得 $3 \\cdot 1 = 3$" },
  ],
  quota: { trial: false, limit: 5, practice_used: 0, correction_used: 0 },
};

/** 列表题：参考步 1 复杂、步 2 简单。 */
const PROBLEM_COMPLEX = {
  id: "pcx",
  ordinal: 1,
  title: "极限题",
  statement_md: "求极限。",
  ref_steps: [
    { ordinal: 1, step_md: "$\\lim_{n \\to \\infty} \\frac{1}{n} = 0$", kind: "key" },
    { ordinal: 2, step_md: "$0$", kind: "routine" },
  ],
};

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

beforeEach(() => {
  // v4.6.0：本文件钉的是「专项训练」（原来的挖空陪写）；默认作答方式已改为骨架作答。
  localStorage.setItem("kbsite.solve.answerMode", "drill");
  setActivePinia(createPinia());
  vi.clearAllMocks();
  const reader = useReaderStore();
  reader.spaces = [{ id: "s1", slug: "book-a", name: "数学分析" }] as never;
  reader.currentSpaceSlug = "book-a";
  mockedRecent.mockResolvedValue({ problems: [], attempts: [], error_items: [] });
  mockedProblems.mockImplementation(async () => ({
    problems: [structuredClone(PROBLEM_COMPLEX)] as never,
  }));
  mockedCreate.mockResolvedValue({ attempt_id: "a1", resumed: false });
  mockedQuota.mockResolvedValue({
    trial: false,
    limit: 5,
    practice_used: 0,
    correction_used: 0,
  });
  mockedGenSolve.mockImplementation(async () => structuredClone(GEN_COMPLEX) as never);
  mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "correct" });
  mockedReveal.mockResolvedValue({
    steps: [
      { ordinal: 1, kind: "key", step_md: "代写出的完整极限推导 $\\lim_{x \\to 0} \\frac{\\sin x}{x} = 1$" },
    ],
  });
  mockedContinue.mockImplementation(
    (async function* () {
      yield { type: "delta" as const, text: "补写" };
      yield { type: "done" as const };
    }) as never,
  );
});

/** 陪写模式：生成 → 选书 → 进入做题面板。 */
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
  await wrapper.find('[data-test="solve-start-pcx"]').trigger("click");
  await flushPromises();
  return wrapper;
}

describe("SolveView：V2.2.1 复杂关键步气泡（需求④）", () => {
  it("复杂关键步弹气泡：文案逐字命中，附「AI 帮我写」按钮", async () => {
    const wrapper = await mountAndGenerate();
    const bubble = wrapper.find('[data-test="solve-complex-1"]');
    expect(bubble.exists()).toBe(true);
    expect(bubble.text()).toContain(BUBBLE_TEXT);
    expect(wrapper.find('[data-test="solve-complex-assist-1"]').exists()).toBe(true);
    // 正对照：简单关键步 3 不弹气泡。
    expect(wrapper.find('[data-test="solve-complex-3"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("点「AI 帮我写」：reveal 带 include_anchor=true，代写填进本步自己的框", async () => {
    const wrapper = await mountAndGenerate();
    await wrapper.find('[data-test="solve-complex-assist-1"]').trigger("click");
    await flushPromises();
    expect(mockedReveal).toHaveBeenCalledWith("a1", 1, true);
    expect(useSolveStore().solvingSteps[0]!.latex).toContain("代写出的完整极限推导");
    wrapper.unmount();
  });

  it("v4.5.1 最高级提示「AI 帮我写到下一关键步前」：本步解答也填进本步的框", async () => {
    const wrapper = await mountAndGenerate();
    vi.mocked(fetchSolveHint).mockResolvedValue({
      level: 3,
      max_level: 3,
      hint_md: "已为你写到下一个关键步骤前，请接着写。",
      revealed: true,
      steps: [],
    } as never);
    await useSolveStore().requestHint(1);
    await flushPromises();
    expect(mockedReveal).toHaveBeenCalledWith("a1", 1, true);
    expect(useSolveStore().solvingSteps[0]!.latex).toContain("代写出的完整极限推导");
    wrapper.unmount();
  });

  it("写对本步后气泡收起（不再劝学生找 AI）", async () => {
    const wrapper = await mountAndGenerate();
    expect(wrapper.find('[data-test="solve-complex-1"]').exists()).toBe(true);
    const editor = wrapper.find('[data-test="solve-latex-input"]');
    await editor.setValue("重要极限");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-complex-1"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("列表题模式同一套气泡：复杂参考步弹、简单步不弹（正对照）", async () => {
    const wrapper = await mountListProblem();
    const bubble = wrapper.find('[data-test="solve-complex-1"]');
    expect(bubble.exists()).toBe(true);
    expect(bubble.text()).toContain(BUBBLE_TEXT);
    expect(wrapper.find('[data-test="solve-complex-2"]').exists()).toBe(false);
    wrapper.unmount();
  });
});