/**
 * V2.2.1 需求③：改错台阶三「AI 填写」装配测试。
 *
 * 钉住的契约：
 * * api.fetchSolveCorrectAssist 调 POST /solve/error-items/{id}/correct-assist；
 * * store.assistCorrect 成功后把参考式填进 entry.correctedLatex（只填写，
 *   不自动提交——订正仍由学生点「提交订正」走符号判定）；
 * * 失败不动已有输入，错误走 step1Feedback（诚实降级）；
 * * CorrectView 台阶三出现「AI 填写」按钮（correct-assist），点击后
 *   订正框被参考式填充；已订正态按钮禁用。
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
  generateSolveProblem: vi.fn(),
  fetchSolveHint: vi.fn(),
  fetchSolveErrorHint: vi.fn(),
  revealSolveSteps: vi.fn(),
  skipSolveStep: vi.fn(),
  fetchSolveRecent: vi.fn(),
  submitSolveIdea: vi.fn(),
  restartSolveErrorItem: vi.fn(),
  restartSolveAttempt: vi.fn(),
  streamSolveContinue: vi.fn(),
  // V2.2.1（需求③）：AI 填写。mock 工厂替换整模块，新增导出必须同步补。
  fetchSolveCorrectAssist: vi.fn(),
}));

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
  fetchSolveCorrectAssist,
  fetchSolveErrorItems,
  fetchSolveRecent,
  fetchSolveTrialQuota,
  solveErrorStep1,
  solveErrorStep3,
  streamSolveExplanation,
} from "@/api/solve";
import { ApiError } from "@/api/client";
import { useReaderStore } from "@/stores/reader";
import { useSolveStore } from "@/stores/solve";
import CorrectView from "@/views/CorrectView.vue";

const mockedErrorItems = vi.mocked(fetchSolveErrorItems);
const mockedRecent = vi.mocked(fetchSolveRecent);
const mockedQuota = vi.mocked(fetchSolveTrialQuota);
const mockedAssist = vi.mocked(fetchSolveCorrectAssist);
const mockedStep1 = vi.mocked(solveErrorStep1);
const mockedStep3 = vi.mocked(solveErrorStep3);
const mockedStream = vi.mocked(streamSolveExplanation);

/** 已解释态的错题（台阶三可见，AI 填写的起点）。 */
const EXPLAINED_ITEM = {
  id: "e1",
  problem_id: "p1",
  problem_title: "求导",
  statement_md: "题面",
  steps: [
    { ordinal: 1, latex: "x", lead_md: "先观察结构。" },
    { ordinal: 2, latex: "1" },
  ],
  stage: "explained",
  created_at: null,
  explanation_level: 1,
};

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

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  const reader = useReaderStore();
  reader.spaces = [{ id: "s1", slug: "book-a", name: "数学分析" }] as never;
  reader.currentSpaceSlug = "book-a";
  mockedErrorItems.mockImplementation(async () => ({
    items: [structuredClone(EXPLAINED_ITEM)] as never,
  }));
  mockedQuota.mockResolvedValue({
    trial: false,
    limit: 5,
    practice_used: 0,
    correction_used: 0,
  });
  mockedRecent.mockResolvedValue({ problems: [], attempts: [], error_items: [] });
  mockedAssist.mockResolvedValue({ corrected_latex: "2x" });
  mockedStep1.mockResolvedValue({ accepted: true });
  mockedStep3.mockResolvedValue({ verdict: "correct", reason: "" });
  mockedStream.mockImplementation(async function* () {
    yield { type: "delta", text: "解释" } as never;
    yield { type: "done" } as never;
  });
});

async function mountCorrectOpened() {
  const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
  await flushPromises();
  await wrapper.find("select.correct__space").setValue("book-a");
  await flushPromises();
  await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
  await flushPromises();
  return wrapper;
}

describe("solve store：assistCorrect（AI 填写）", () => {
  it("调 correct-assist 接口并把参考式填进订正输入，不自动提交", async () => {
    const store = useSolveStore();
    await store.loadErrorItems("book-a");
    store.openErrorItem("e1");
    const entry = store.progressFor("e1");
    entry.located = true;

    await store.assistCorrect("e1");

    expect(mockedAssist).toHaveBeenCalledWith("e1");
    expect(entry.correctedLatex).toBe("2x");
    expect(entry.correcting).toBe(false);
    // 只填写不提交：判定仍由学生主动触发。
    expect(mockedStep3).not.toHaveBeenCalled();
    expect(entry.correctedVerdict).toBeNull();
  });

  it("失败不动已有输入，错误走 step1Feedback", async () => {
    mockedAssist.mockRejectedValue(new ApiError("网络开小差了", -1, null, 500));
    const store = useSolveStore();
    await store.loadErrorItems("book-a");
    store.openErrorItem("e1");
    const entry = store.progressFor("e1");
    entry.correctedLatex = "我自己的草稿";

    await store.assistCorrect("e1");

    expect(entry.correctedLatex).toBe("我自己的草稿");
    expect(store.step1Feedback).toBe("网络开小差了");
    expect(entry.assisting).toBe(false);
  });

  it("填写中防连点：assisting 为真时不再发请求", async () => {
    const store = useSolveStore();
    await store.loadErrorItems("book-a");
    store.openErrorItem("e1");
    const entry = store.progressFor("e1");
    entry.assisting = true;

    await store.assistCorrect("e1");

    expect(mockedAssist).not.toHaveBeenCalled();
  });
});

describe("CorrectView：台阶三「AI 填写」按钮", () => {
  it("台阶三可见时出现按钮；点击后订正框被参考式填充", async () => {
    const wrapper = await mountCorrectOpened();
    const assist = wrapper.find('[data-test="correct-assist"]');
    expect(assist.exists()).toBe(true);
    expect(assist.text()).toContain("AI 填写");

    await assist.trigger("click");
    await flushPromises();

    expect(mockedAssist).toHaveBeenCalledWith("e1");
    const editor = wrapper.find('[data-test="solve-latex-input"]');
    expect(editor.exists()).toBe(true);
    expect((editor.element as HTMLTextAreaElement).value).toBe("2x");
    // 填写后仍可提交订正（学生确认后才判定）。
    const submit = wrapper.find('[data-test="correct-submit"]');
    expect(submit.attributes("disabled")).toBeUndefined();
  });

  it("已订正态按钮禁用（不再重复填写）", async () => {
    mockedErrorItems.mockImplementation(async () => ({
      items: [{ ...structuredClone(EXPLAINED_ITEM), stage: "corrected" }] as never,
    }));
    const wrapper = await mountCorrectOpened();
    const assist = wrapper.find('[data-test="correct-assist"]');
    expect(assist.exists()).toBe(true);
    expect(assist.attributes("disabled")).toBeDefined();
  });
});