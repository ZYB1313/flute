/**
 * V2.2.1 开头引导重进恢复 + 公式完整渲染（需求①⑤）。
 *
 * 钉住的是装配细节：
 * * 后端题目投影带 opening_md（保留数学段）；列表题开答（含重进/最近续答/
 *   深链）都要恢复开头引导——旧实现 startProblem 的 resetSolving 把引导清掉，
 *   第二次进做题界面引导就没了（缺陷⑤根因）。
 * * 引导里的公式经 KaTeX 渲染成数学符号，不再是剥掉数学段的空洞散文。
 * * 题目参考栏两种模式统一默认展开（需求⑤），但 V-F3 不回归：
 *   折叠回去后参考文本仍不进 DOM。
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
  fetchSolveProblems,
  fetchSolveRecent,
  fetchSolveTrialQuota,
  generateSolveProblem,
  restartSolveAttempt,
  revealSolveSteps,
  streamSolveContinue,
  submitSolveStep,
  type SolveGenerateResult,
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
const mockedRestart = vi.mocked(restartSolveAttempt);

/** 带公式的开头引导（后端 opening_lead_from_md 保留数学段后的形状）。 */
const OPENING_MD =
  "因为 $0 < x < \\pi$，余弦函数在 $(0, \\pi)$ 上单调递减，考虑半角公式 $\\cos\\frac{x}{2}$。";

/** 列表题投影：V2.2.1 起服务端附带 opening_md（重进恢复的数据源）。 */
const PROBLEM = {
  id: "p1",
  ordinal: 1,
  title: "半角公式大题",
  statement_md: "求 $\\cos\\frac{x}{2}$ 的取值范围。",
  opening_md: OPENING_MD,
  ref_steps: [{ ordinal: 1, step_md: "公开参考步 $2x$", kind: "routine" }],
};

const GEN: SolveGenerateResult = {
  problem_id: "gp1",
  title: "拉格朗日中值定理应用",
  statement_md: "证明存在 $\\xi$ 使 $f'(\\xi)=1$",
  opening_md: OPENING_MD,
  steps: [
    { ordinal: 1, kind: "key", step_md: "秘密关键步参考一" },
    { ordinal: 2, kind: "routine", step_md: "$f(b)-f(a)=2$" },
    { ordinal: 3, kind: "key", step_md: "秘密关键步参考二" },
  ],
  quota: { trial: false, limit: 5, practice_used: 0, correction_used: 0 },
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
  mockedContinue.mockImplementation(
    (async function* () {
      yield { type: "delta" as const, text: "补写" };
      yield { type: "done" as const };
    }) as never,
  );
  mockedRestart.mockResolvedValue({ attempt_id: "a1", reset: true });
});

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

/** AiMarkdown ~100ms 节流：等一个窗口让正文落地。 */
async function settleMarkdown() {
  await new Promise((r) => setTimeout(r, 160));
  await flushPromises();
}

describe("SolveView：V2.2.1 开头引导重进恢复（需求⑤）", () => {
  it("列表题开答：投影 opening_md 渲染成开头引导（旧实现 resetSolving 后丢失）", async () => {
    const wrapper = await mountListProblem();
    const opening = wrapper.find('[data-test="solve-opening"]');
    expect(opening.exists()).toBe(true);
    expect(opening.text()).toContain("开头引导");
    await settleMarkdown();
    expect(opening.element.textContent).toContain("单调递减");
    wrapper.unmount();
  });

  it("退出再进同一道题：开头引导仍在（缺陷⑤「再进去就没了」）", async () => {
    const wrapper = await mountListProblem();
    expect(wrapper.find('[data-test="solve-opening"]').exists()).toBe(true);
    // 退出作答面板回题列表（返回 → 二次确认）。
    await wrapper.find('[data-test="solve-leave"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="solve-leave-ok"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-panel"]').exists()).toBe(false);
    // 第二次开答同一道题。
    await wrapper.find('[data-test="solve-start-p1"]').trigger("click");
    await flushPromises();
    const opening = wrapper.find('[data-test="solve-opening"]');
    expect(opening.exists()).toBe(true);
    await settleMarkdown();
    expect(opening.element.textContent).toContain("半角公式");
    wrapper.unmount();
  });

  it("store.startProblem 把投影 opening_md 存入状态（最近续答/深链同路径）", async () => {
    const store = useSolveStore();
    store.slug = "book-a";
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    expect(store.openingMd).toBe(OPENING_MD);
  });

  it("旧后端投影不带 opening_md 时不渲染引导块（不报错、不猜补）", async () => {
    mockedProblems.mockImplementation(async () => ({
      problems: [{ ...structuredClone(PROBLEM), opening_md: undefined }] as never,
    }));
    const wrapper = await mountListProblem();
    expect(wrapper.find('[data-test="solve-opening"]').exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("SolveView：V2.2.1 引导公式完整渲染（需求①）", () => {
  it("陪写引导里的 $…$ 经 KaTeX 渲染成数学符号，不是空洞散文", async () => {
    const wrapper = await mountAndGenerate();
    const opening = wrapper.find('[data-test="solve-opening"]');
    expect(opening.exists()).toBe(true);
    await settleMarkdown();
    expect(opening.element.querySelector(".katex")).not.toBeNull();
    // 公式内容进了 DOM（旧实现剥掉数学段后这里只剩连接文字）。
    expect(opening.element.textContent).toContain("单调递减");
    expect(opening.element.innerHTML).toContain("katex");
    wrapper.unmount();
  });

  it("列表题引导同样渲染公式（两模式同管线）", async () => {
    const wrapper = await mountListProblem();
    const opening = wrapper.find('[data-test="solve-opening"]');
    await settleMarkdown();
    expect(opening.element.querySelector(".katex")).not.toBeNull();
    wrapper.unmount();
  });
});

describe("SolveView：开头引导位于题干之后，并说明关键步粒度", () => {
  it("列表题：题干 → 开头引导 → 作答步骤", async () => {
    const wrapper = await mountListProblem();
    const statement = wrapper.find(".solve__statement").element;
    const opening = wrapper.find('[data-test="solve-opening"]').element;
    const steps = wrapper.find('[data-test="solve-steps"]').element;
    expect(statement.compareDocumentPosition(opening) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(opening.compareDocumentPosition(steps) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    wrapper.unmount();
  });

  it("陪写：题干 → 开头引导 → 关键步；玩法卡写明一个关键步只写一个式子或一句话", async () => {
    const wrapper = await mountAndGenerate();
    const statement = wrapper.find('[data-test="solve-statement"]').element;
    const opening = wrapper.find('[data-test="solve-opening"]').element;
    const steps = wrapper.find('[data-test="solve-steps"]').element;
    expect(statement.compareDocumentPosition(opening) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(opening.compareDocumentPosition(steps) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const card = wrapper.find('[data-test="solve-mode-card"]').text();
    expect(card).toContain("每个关键步骤只写一个式子或一句话");
    expect(card).toContain("常规变形由 AI 补写");
    wrapper.unmount();
  });
});

describe("SolveView：参考栏默认折叠（v4.9.0，原 V2.2.1 默认展开）", () => {
  it("陪写模式参考栏默认折叠，参考步不进 DOM；展开才看得到", async () => {
    const wrapper = await mountAndGenerate();
    const refs = wrapper.find('[data-test="solve-refs"]');
    expect(refs.exists()).toBe(true);
    expect((refs.element as HTMLDetailsElement).open).toBe(false);
    expect(wrapper.text()).not.toContain("秘密关键步参考一");
    (refs.element as HTMLDetailsElement).open = true;
    await refs.trigger("toggle");
    await flushPromises();
    expect(wrapper.text()).toContain("秘密关键步参考一");
    expect(wrapper.text()).toContain("秘密关键步参考二");
    wrapper.unmount();
  });

  it("列表题模式参考栏同样默认折叠（两模式行为一致）", async () => {
    const wrapper = await mountListProblem();
    const refs = wrapper.find('[data-test="solve-refs"]');
    expect(refs.exists()).toBe(true);
    expect((refs.element as HTMLDetailsElement).open).toBe(false);
    expect(wrapper.text()).not.toContain("公开参考步");
    wrapper.unmount();
  });

  it("V-F3 不回归：展开后再折叠，参考文本退出 DOM（不预渲染）", async () => {
    const wrapper = await mountAndGenerate();
    const refs = wrapper.find('[data-test="solve-refs"]');
    (refs.element as HTMLDetailsElement).open = true;
    await refs.trigger("toggle");
    await flushPromises();
    expect(refs.findAll(".solve__ref-step").length).toBe(3);
    (refs.element as HTMLDetailsElement).open = false;
    await refs.trigger("toggle");
    await flushPromises();
    expect(wrapper.text()).not.toContain("秘密关键步参考一");
    expect(wrapper.text()).not.toContain("秘密关键步参考二");
    wrapper.unmount();
  });
});
