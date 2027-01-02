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
// v4.9.0：产品上只留骨架作答；这些用例覆盖仍保留的专项训练代码，显式打开切换。
vi.mock("@/constants/solveModes", () => ({ SKELETON_ONLY: false }));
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
  // V2.2.0（需求④）：大题从头重做（store 顶层 import，必须同步补）。
  restartSolveAttempt: vi.fn(),
  // V2.2.1（需求③）：改错末步 AI 填写（store 顶层 import，必须同步补）。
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
const mockedHint = vi.mocked(fetchSolveHint);
const mockedRestart = vi.mocked(restartSolveAttempt);

/** V2.1.3：补写改走独立流式面板——mock 一个吐帧即结束的生成器。 */
function continueFrames(anchorMd: string, fillMd: string) {
  return async function* () {
    yield { type: "delta" as const, text: anchorMd + "\n\n" };
    yield { type: "delta" as const, text: fillMd };
    yield { type: "done" as const };
  };
}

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
  // V2.2.0（需求⑬）：开头引导——只给答案开头一点点，不写出第一个关键步。
  opening_md: "先确认函数在闭区间上连续、开区间内可导，再考虑套用中值定理。",
  steps: [
    { ordinal: 1, kind: "key", step_md: "秘密关键步参考一" },
    { ordinal: 2, kind: "routine", step_md: "$f(b)-f(a)=2$" },
    { ordinal: 3, kind: "key", step_md: "秘密关键步参考二" },
  ],
  quota: { trial: false, limit: 5, practice_used: 0, correction_used: 0 },
};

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
    continueFrames("$f'(\\xi)=1$ 的完整推导", "接着化简 $f(b)-f(a)=2$。") as never,
  );
  mockedHint.mockResolvedValue({ level: 1, max_level: 2, hint_md: "想想**中值定理**" });
  mockedRestart.mockResolvedValue({ attempt_id: "a1", reset: true });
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

  it("列表题删除专属思路箱/按钮；提示保留、写到下一步判定后才出现", async () => {
    const wrapper = await mountListProblem();
    expect(wrapper.find('[data-test="solve-idea-1"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-idea-box-1"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-idea-input-1"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-idea-send-1"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="solve-hint-1"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="solve-reveal-1"]').exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("SolveView：V2.1.2 写到下一步（门控＋高亮＋锚解答）", () => {
  it("未提交/判错时不出现 reveal；判对后出现并带动态高亮", async () => {
    const wrapper = await mountAndGenerate();
    expect(wrapper.find('[data-test="solve-reveal-1"]').exists()).toBe(false);

    await wrapper.findAll('[data-test="solve-latex-input"]')[0]!.setValue("f'(\\xi)=1");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    const after = wrapper.find('[data-test="solve-reveal-1"]');
    expect(after.attributes("disabled")).toBeUndefined();
    expect(after.classes()).toContain("solve__reveal-btn--glow");
    wrapper.unmount();
  });

  it("uncertain 不自动补写，但按钮高亮可手点；点击开独立流式面板（V2.1.3）", async () => {
    mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "uncertain" } as never);
    const wrapper = await mountAndGenerate();
    await wrapper.findAll('[data-test="solve-latex-input"]')[0]!.setValue("先把分子分母同除以x");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    expect(mockedContinue).not.toHaveBeenCalled();
    const reveal = wrapper.find('[data-test="solve-reveal-1"]');
    expect(reveal.attributes("disabled")).toBeUndefined();
    expect(reveal.classes()).toContain("solve__reveal-btn--glow");
    await reveal.trigger("click");
    await flushPromises();
    expect(mockedContinue).toHaveBeenCalledWith("a1", 1, expect.anything());
    expect(wrapper.find('[data-test="solve-continue-panel"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("判对自动开独立流式补写面板：先锚步正确内容再续写，不动学生输入（V2.1.3）", async () => {
    const wrapper = await mountAndGenerate();
    const input = wrapper.findAll('[data-test="solve-latex-input"]')[0]!;
    await input.setValue("f'(\\xi)=1");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    expect(mockedContinue).toHaveBeenCalledWith("a1", 1, expect.anything());
    const panel = wrapper.find('[data-test="solve-continue-panel"]');
    expect(panel.exists()).toBe(true);
    // AiMarkdown 有 ~100ms 渲染节流，等一个窗口让流式正文落地（同 solve-views 范式）。
    await new Promise((r) => setTimeout(r, 160));
    await flushPromises();
    // 先填锚步参考正确内容，再流式补写；$...$ 经 KaTeX 渲染为数学符号。
    expect(panel.element.textContent).toContain("的完整推导");
    expect(panel.element.textContent).toContain("接着化简");
    expect(panel.element.querySelector(".katex")).not.toBeNull();
    // 面板只读：没有输入槽；学生输入原样保留。
    expect(panel.find("textarea").exists()).toBe(false);
    expect((input.element as HTMLTextAreaElement).value).toBe("f'(\\xi)=1");
    wrapper.unmount();
  });
});

describe("SolveView：V2.2.0 从头重做（需求④）", () => {
  it("顶栏有重做按钮；点击弹二次确认，取消不调接口、不清输入", async () => {
    const wrapper = await mountAndGenerate();
    const btn = wrapper.find('[data-test="solve-restart"]');
    expect(btn.exists()).toBe(true);
    expect(btn.text()).toContain("从头重做");
    // 先写一步，确认取消后输入仍在。
    await wrapper.findAll('[data-test="solve-latex-input"]')[0]!.setValue("f'(\\xi)=1");
    await btn.trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-restart-confirm"]').exists()).toBe(true);
    await wrapper.find('[data-test="solve-restart-cancel"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="solve-restart-confirm"]').exists()).toBe(false);
    expect(mockedRestart).not.toHaveBeenCalled();
    expect(
      (wrapper.findAll('[data-test="solve-latex-input"]')[0]!.element as HTMLTextAreaElement).value,
    ).toBe("f'(\\xi)=1");
    wrapper.unmount();
  });

  it("确认重做：调接口清空已写步骤与判定，保留题面与开头引导", async () => {
    const wrapper = await mountAndGenerate();
    const store = useSolveStore();
    await wrapper.findAll('[data-test="solve-latex-input"]')[0]!.setValue("f'(\\xi)=1");
    await wrapper.find('[data-test="solve-submit-1"]').trigger("click");
    await flushPromises();
    expect(store.solvingSteps[0]!.verdict).toBe("correct");
    await wrapper.find('[data-test="solve-restart"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="solve-restart-ok"]').trigger("click");
    await flushPromises();
    expect(mockedRestart).toHaveBeenCalledWith("a1");
    expect(wrapper.find('[data-test="solve-restart-confirm"]').exists()).toBe(false);
    // 输入与判定清空，但题面/开头引导/参考栏仍在（同一 attempt 重写）。
    expect(
      (wrapper.findAll('[data-test="solve-latex-input"]')[0]!.element as HTMLTextAreaElement).value,
    ).toBe("");
    expect(store.solvingSteps[0]!.verdict).toBeNull();
    expect(store.solvingSteps[0]!.latex).toBe("");
    expect(wrapper.find('[data-test="solve-opening"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="solve-refs"]').exists()).toBe(true);
    wrapper.unmount();
  });
});

describe("SolveView：V2.2.0 参考步骤栏与开头引导（需求⑤⑬）", () => {
  it("v4.9.0：参考栏默认折叠，展开可见；手动折叠时参考文本退出 DOM（V-F3）", async () => {
    const wrapper = await mountAndGenerate();
    const refs = wrapper.find('[data-test="solve-refs"]');
    expect(refs.exists()).toBe(true);
    expect(refs.text()).toContain("查看参考步骤");
    expect(refs.text()).toContain("3 步");
    // v4.9.0：默认折叠，参考步不进 DOM；展开后可见。
    expect((refs.element as HTMLDetailsElement).open).toBe(false);
    expect(wrapper.text()).not.toContain("秘密关键步参考一");
    (refs.element as HTMLDetailsElement).open = true;
    await refs.trigger("toggle");
    await flushPromises();
    expect(wrapper.text()).toContain("秘密关键步参考一");
    expect(wrapper.text()).toContain("秘密关键步参考二");
    expect(refs.findAll(".solve__ref-step").length).toBe(3);
    // 手动折叠 → 参考文本退出 DOM（不预渲染）。
    (refs.element as HTMLDetailsElement).open = false;
    await refs.trigger("toggle");
    await flushPromises();
    expect(wrapper.text()).not.toContain("秘密关键步参考一");
    expect(wrapper.text()).not.toContain("秘密关键步参考二");
    wrapper.unmount();
  });

  it("开头引导渲染服务端 opening_md，带「开头引导」标记", async () => {
    const wrapper = await mountAndGenerate();
    const opening = wrapper.find('[data-test="solve-opening"]');
    expect(opening.exists()).toBe(true);
    expect(opening.text()).toContain("开头引导");
    // AiMarkdown ~100ms 节流，等一个窗口让正文落地。
    await new Promise((r) => setTimeout(r, 160));
    await flushPromises();
    expect(opening.element.textContent).toContain("先确认函数在闭区间上连续");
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
