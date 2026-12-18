/**
 * V2.1.2 改错题「再做一遍」（任务8）装配测试。
 *
 * 钉住的契约：
 * * store.restartErrorItem 调 POST /solve/error-items/{id}/restart，成功后
 *   本地进度整体归零（guessIdx/located/explanation/correctedLatex/verdict）、
 *   item.stage 回 none、explanation_level 回 0、分级提示缓存清零；
 * * 失败不重置本地态（诚实降级，错误走 step1Feedback）；
 * * CorrectView 打开题目即出现醒目「再做一遍」按钮（correct-restart，V2.2.0
 *   起任意进度可用），点击后猜错步按钮与订正输入框解禁、解释/判定清空；
 * * 源码契约：api 含 restart 路径、视图含按钮与 reduced-motion 降级。
 */

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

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
  // V2.1.2（任务8）：再做一遍。mock 工厂替换整模块，新增导出必须同步补。
  restartSolveErrorItem: vi.fn(),
  // V2.2.0（需求④）：大题从头重做（store 顶层 import，必须同步补）。
  restartSolveAttempt: vi.fn(),
  // V2.2.1（需求③）：改错末步 AI 填写（store 顶层 import，必须同步补）。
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
  fetchSolveErrorItems,
  fetchSolveRecent,
  fetchSolveTrialQuota,
  restartSolveErrorItem,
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
const mockedRestart = vi.mocked(restartSolveErrorItem);
const mockedStep1 = vi.mocked(solveErrorStep1);
const mockedStep3 = vi.mocked(solveErrorStep3);
const mockedStream = vi.mocked(streamSolveExplanation);

/** 已订正完成态的错题（再做一遍的起点）。 */
const CORRECTED_ITEM = {
  id: "e1",
  problem_id: "p1",
  problem_title: "求极限",
  statement_md: "题面",
  steps: [
    { ordinal: 1, latex: "x", lead_md: "先观察结构，再决定化简方向。" },
    { ordinal: 2, latex: "1" },
  ],
  stage: "corrected",
  created_at: null,
  explanation_level: 2,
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
    items: [structuredClone(CORRECTED_ITEM)] as never,
  }));
  mockedQuota.mockResolvedValue({
    trial: false,
    limit: 5,
    practice_used: 0,
    correction_used: 0,
  });
  mockedRecent.mockResolvedValue({ problems: [], attempts: [], error_items: [] });
  mockedRestart.mockImplementation(async (id: string) => ({
    ...structuredClone(CORRECTED_ITEM),
    id,
    stage: "none",
    explanation_level: 0,
  }));
  mockedStep1.mockResolvedValue({ accepted: true });
  mockedStep3.mockResolvedValue({ verdict: "correct", reason: "" });
});

async function mountCorrectPicked() {
  const wrapper = mount(CorrectView, { global: { plugins: [makeViewRouter()] } });
  await flushPromises();
  await wrapper.find("select.correct__space").setValue("book-a");
  await flushPromises();
  return wrapper;
}

describe("solve store：restartErrorItem（再做一遍）", () => {
  it("调 restart 接口并整体归零本地进度/阶段/解释层/提示缓存", async () => {
    const store = useSolveStore();
    await store.loadErrorItems("book-a");
    store.openErrorItem("e1");
    // 造出「上一轮已走完」的本地态。
    const entry = store.progressFor("e1");
    entry.guessIdx = 0;
    entry.located = true;
    entry.explanation = "旧解释";
    entry.correctedLatex = "1";
    entry.correctedVerdict = "correct";
    const hint = store.errorHintFor("e1");
    hint.level = 3;
    hint.max_level = 3;
    hint.hint_md = "旧提示";
    store.step1Feedback = "旧反馈";

    await store.restartErrorItem("e1");

    expect(mockedRestart).toHaveBeenCalledWith("e1");
    const item = store.errorItems.find((i) => i.id === "e1")!;
    expect(item.stage).toBe("none");
    expect(item.explanation_level).toBe(0);
    const fresh = store.progressFor("e1");
    expect(fresh.guessIdx).toBeNull();
    expect(fresh.located).toBe(false);
    expect(fresh.explanation).toBe("");
    expect(fresh.correctedLatex).toBe("");
    expect(fresh.correctedVerdict).toBeNull();
    const freshHint = store.errorHintFor("e1");
    expect(freshHint.level).toBe(0);
    expect(freshHint.hint_md).toBe("");
    expect(store.step1Feedback).toBeNull();
    // 判定依据不动：错步快照原样保留（重刷同一处错误）。
    expect(item.steps).toEqual(CORRECTED_ITEM.steps);
  });

  it("restart 失败不重置本地态，错误走 step1Feedback", async () => {
    mockedRestart.mockRejectedValue(new ApiError("网络开小差了", -1, null, 500));
    const store = useSolveStore();
    await store.loadErrorItems("book-a");
    store.openErrorItem("e1");
    const entry = store.progressFor("e1");
    entry.located = true;
    entry.correctedVerdict = "correct";

    await store.restartErrorItem("e1");

    const item = store.errorItems.find((i) => i.id === "e1")!;
    expect(item.stage).toBe("corrected");
    expect(store.progressFor("e1").located).toBe(true);
    expect(store.progressFor("e1").correctedVerdict).toBe("correct");
    expect(store.step1Feedback).toBe("网络开小差了");
  });

  it("restart 后可重新走台阶一（服务端 accepted 推进 located）", async () => {
    const store = useSolveStore();
    await store.loadErrorItems("book-a");
    store.openErrorItem("e1");
    await store.restartErrorItem("e1");
    await store.submitStep1("e1", 0);
    expect(mockedStep1).toHaveBeenCalledWith("e1", 0);
    expect(store.progressFor("e1").located).toBe(true);
    expect(store.errorItems.find((i) => i.id === "e1")!.stage).toBe("located");
  });
});

describe("CorrectView：醒目「再做一遍」按钮", () => {
  it("已订正态出现按钮；点击后猜步/订正框解禁、解释与判定清空", async () => {
    mockedStream.mockImplementation(async function* () {
      yield { type: "delta", text: "旧解释" } as never;
      yield { type: "done" } as never;
    });
    const wrapper = await mountCorrectPicked();
    await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
    await flushPromises();
    // corrected 既成事实：猜步按钮锁死、订正框锁死。
    expect(wrapper.find('[data-test="correct-guess-0"]').attributes("disabled")).toBeDefined();
    const restart = wrapper.find('[data-test="correct-restart"]');
    expect(restart.exists()).toBe(true);
    expect(restart.text()).toContain("再做一遍");

    await restart.trigger("click");
    await flushPromises();

    expect(mockedRestart).toHaveBeenCalledWith("e1");
    // 台阶一重新可猜。
    expect(wrapper.find('[data-test="correct-guess-0"]').attributes("disabled")).toBeUndefined();
    // 台阶二/三收起（stage=none、无解释），订正框不再渲染旧判定。
    expect(wrapper.find('[data-test="correct-explanation"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="correct-verdict"]').exists()).toBe(false);
    // 重走三步：定位 → 解释 → 订正框解禁可写。
    await wrapper.find('[data-test="correct-guess-0"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-test="correct-explain"]').trigger("click");
    await flushPromises();
    const editor = wrapper.find('[data-test="solve-latex-input"]');
    expect(editor.exists()).toBe(true);
    expect(editor.attributes("disabled")).toBeUndefined();
    await editor.setValue("1");
    await wrapper.find('[data-test="correct-submit"]').trigger("click");
    await flushPromises();
    expect(mockedStep3).toHaveBeenCalledWith("e1", "1");
    expect(wrapper.find('[data-test="correct-verdict"]').text()).toContain("正确");
    // 再次完成订正后「再做一遍」重新出现（可无限重刷）。
    expect(wrapper.find('[data-test="correct-restart"]').exists()).toBe(true);
  });

  it("未完成态（none）也出现再做一遍按钮，点击清空上一轮记录（V2.2.0）", async () => {
    mockedErrorItems.mockImplementation(async () => ({
      items: [{ ...structuredClone(CORRECTED_ITEM), stage: "none", explanation_level: 0 }] as never,
    }));
    const wrapper = await mountCorrectPicked();
    await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
    await flushPromises();
    const restart = wrapper.find('[data-test="correct-restart"]');
    expect(restart.exists()).toBe(true);
    // 造出上一轮猜过的记录，点重做后应清空。
    await wrapper.find('[data-test="correct-guess-1"]').trigger("click");
    await flushPromises();
    await restart.trigger("click");
    await flushPromises();
    expect(mockedRestart).toHaveBeenCalledWith("e1");
    expect(wrapper.find('[data-test="correct-guess-0"]').attributes("disabled")).toBeUndefined();
  });

  it("步骤间推理文字只读展示：lead_md 渲染为文本而非按钮（V2.2.0）", async () => {
    const wrapper = await mountCorrectPicked();
    await wrapper.find('[data-test="correct-open-e1"]').trigger("click");
    await flushPromises();
    const leads = wrapper.findAll('[data-test="correct-step-lead"]');
    expect(leads.length).toBe(1);
    expect(leads[0].text()).toContain("先观察结构");
    expect(leads[0].element.tagName).not.toBe("BUTTON");
  });
});

describe("源码契约（任务8）", () => {
  const root = resolve(__dirname, "..");
  const api = readFileSync(resolve(root, "api/solve.ts"), "utf8");
  const view = readFileSync(resolve(root, "views/CorrectView.vue"), "utf8");

  it("api 导出 restartSolveErrorItem 且打 restart 路径", () => {
    expect(api).toContain("export function restartSolveErrorItem");
    expect(api).toContain("/restart");
  });

  it("视图按钮有 reduced-motion 降级与 coarse 触达尺寸", () => {
    expect(view).toContain("correct-restart");
    expect(view).toContain("correct__restart");
    expect(view).toContain("prefers-reduced-motion");
    expect(view).toContain("pointer: coarse");
  });
});
