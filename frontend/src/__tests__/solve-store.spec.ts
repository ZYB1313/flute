/**
 * V2.0.0 solve 状态机（D8 独立第四套）。
 *
 * 钉住的核心纪律：
 * * uncertain 是诚实态：不并入 incorrect、不扣分、保留申诉出口（V-D2）；
 * * 台阶一只认服务端 accepted，猜错不惩罚（V-F3/V-D2）；
 * * 台阶二 SSE 失败降级「已记录暂不判定」，绝不抛给用户一个假装判定的错误；
 * * 切书清作答态，功能未开放（404/403）降级不白屏。
 */

import { setActivePinia, createPinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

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

import {
  checkSolveExpressions,
  completeSolveAttempt,
  createSolveAttempt,
  fetchSolveErrorItems,
  fetchSolveProblems,
  fetchSolveTrialQuota,
  generateSolveCorrection,
  solveErrorStep1,
  solveErrorStep3,
  streamSolveExplanation,
  submitSolveStep,
  type SolveErrorItem,
  type SolveExplainEvent,
  type SolveProblem,
} from "@/api/solve";
import { ApiError } from "@/api/client";
import { useSolveStore } from "@/stores/solve";

const mockedProblems = vi.mocked(fetchSolveProblems);
const mockedCreate = vi.mocked(createSolveAttempt);
const mockedSubmit = vi.mocked(submitSolveStep);
const mockedComplete = vi.mocked(completeSolveAttempt);
const mockedErrorItems = vi.mocked(fetchSolveErrorItems);
const mockedStep1 = vi.mocked(solveErrorStep1);
const mockedStep3 = vi.mocked(solveErrorStep3);
const mockedStream = vi.mocked(streamSolveExplanation);
const mockedCheck = vi.mocked(checkSolveExpressions);
const mockedQuota = vi.mocked(fetchSolveTrialQuota);
const mockedGenerate = vi.mocked(generateSolveCorrection);

const PROBLEM: SolveProblem = {
  id: "p1",
  ordinal: 1,
  title: "求极限",
  statement_md: "求 $\\lim_{x \\to 0} \\frac{\\sin x}{x}$",
  ref_steps: [
    { ordinal: 1, step_md: "等价无穷小 $\\sin x \\sim x$", kind: "key" },
    { ordinal: 2, step_md: "$1$", kind: "routine" },
  ],
};

function fakeExplain(texts: string[]): AsyncGenerator<SolveExplainEvent> {
  return (async function* () {
    for (const text of texts) yield { type: "delta", text } as SolveExplainEvent;
    yield { type: "done" } as SolveExplainEvent;
  })();
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  mockedProblems.mockResolvedValue({ problems: [PROBLEM] });
  mockedCreate.mockResolvedValue({ attempt_id: "a1", resumed: false });
  mockedErrorItems.mockResolvedValue({ items: [] });
  mockedQuota.mockResolvedValue({
    trial: false,
    limit: 5,
    practice_used: 0,
    correction_used: 0,
  });
});

describe("solve store：题目与作答", () => {
  it("拉题目并按参考步数铺输入行", async () => {
    const store = useSolveStore();
    await store.loadProblems("book-a");
    expect(store.problems).toHaveLength(1);
    await store.startProblem("p1");
    expect(store.attemptId).toBe("a1");
    expect(store.steps).toHaveLength(2);
    expect(store.steps[0]!.ordinal).toBe(1);
    expect(store.steps[0]!.verdict).toBeNull();
  });

  it("功能未开放（404）降级为 featureDisabled，不白屏", async () => {
    mockedProblems.mockRejectedValue(new ApiError("功能未开放", 40400, null, 404));
    const store = useSolveStore();
    await store.loadProblems("book-a");
    expect(store.featureDisabled).toBe(true);
    expect(store.problemsError).toBe("功能未开放");
    expect(store.problems).toHaveLength(0);
  });

  it("提交一步：uncertain 原样保留，绝不并入 incorrect（V-D2）", async () => {
    mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "uncertain", reason: "timeout" });
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    store.setStepLatex(1, "\\frac{\\sin x}{x}");
    await store.submitStep(1);
    expect(store.steps[0]!.verdict).toBe("uncertain");
    expect(store.stepCounts.uncertain).toBe(1);
    expect(store.stepCounts.incorrect).toBe(0);
    expect(store.stepCounts.correct).toBe(0);
  });

  it("空输入不提交；重复提交中不连点", async () => {
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    await store.submitStep(1);
    expect(mockedSubmit).not.toHaveBeenCalled();
  });

  it("收尾汇总后刷新错题队列", async () => {
    mockedComplete.mockResolvedValue({
      attempt_id: "a1",
      steps_total: 2,
      correct: 1,
      incorrect: 1,
      uncertain: 0,
      already_completed: false,
    });
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    await store.completeAttempt();
    expect(store.summary?.incorrect).toBe(1);
    expect(mockedErrorItems).toHaveBeenCalledWith("book-a");
  });

  it("切书清作答态：另一本书的 attempt 不跟过来", async () => {
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    expect(store.attemptId).toBe("a1");
    await store.loadProblems("book-b");
    expect(store.attemptId).toBeNull();
    expect(store.steps).toHaveLength(0);
    expect(store.currentProblemId).toBeNull();
  });

  it("申诉复核走符号检查，失败降级 uncertain 不抛错", async () => {
    mockedCheck.mockRejectedValue(new ApiError("网络失败", -1, null, null));
    const store = useSolveStore();
    const verdict = await store.appealCheck("x", "x");
    expect(verdict).toBe("uncertain");
  });
});

describe("solve store：改错三台阶", () => {
  const ITEM = {
    id: "e1",
    problem_id: "p1",
    problem_title: "求极限",
    statement_md: "题面",
    steps: [
      { ordinal: 1, latex: "x", verdict: "incorrect" as const },
      { ordinal: 2, latex: "1", verdict: "correct" as const },
    ],
    stage: "none" as const,
    created_at: null,
  };

  it("台阶一：accepted=true 才进 located；猜错不扣分只提示", async () => {
    mockedErrorItems.mockResolvedValue({ items: [ITEM] });
    mockedStep1.mockResolvedValue({ accepted: false });
    const store = useSolveStore();
    await store.loadErrorItems("book-a");
    store.openErrorItem("e1");
    await store.submitStep1("e1", 1);
    expect(store.progressFor("e1").located).toBe(false);
    expect(store.step1Feedback).toContain("再看看");

    mockedStep1.mockResolvedValue({ accepted: true });
    await store.submitStep1("e1", 0);
    expect(store.progressFor("e1").located).toBe(true);
    expect(store.errorItems[0]!.stage).toBe("located");
  });

  it("台阶二：SSE 增量累积；失败降级「已记录暂不判定」", async () => {
    mockedErrorItems.mockResolvedValue({ items: [{ ...ITEM, stage: "located" }] });
    mockedStream.mockReturnValue(fakeExplain(["这一步", "用错了等价无穷小。"]));
    const store = useSolveStore();
    await store.loadErrorItems("book-a");
    store.openErrorItem("e1");
    await store.runStep2("e1");
    expect(store.progressFor("e1").explanation).toBe("这一步用错了等价无穷小。");
    expect(store.errorItems[0]!.stage).toBe("explained");

    mockedStream.mockImplementation(() => {
      throw new ApiError("连接中断", -1, null, null);
    });
    await store.runStep2("e1");
    expect(store.progressFor("e1").explanation).toContain("已记录，暂不判定");
  });

  it("台阶三：correct 才置 corrected；uncertain 不惩罚", async () => {
    mockedErrorItems.mockResolvedValue({ items: [{ ...ITEM, stage: "explained" }] });
    mockedStep3.mockResolvedValue({ verdict: "uncertain", reason: "timeout" });
    const store = useSolveStore();
    await store.loadErrorItems("book-a");
    store.openErrorItem("e1");
    const entry = store.progressFor("e1");
    entry.correctedLatex = "\\sin x \\sim x";
    await store.submitStep3("e1");
    expect(entry.correctedVerdict).toBe("uncertain");
    expect(store.errorItems[0]!.stage).toBe("explained");

    mockedStep3.mockResolvedValue({ verdict: "correct" });
    await store.submitStep3("e1");
    expect(entry.correctedVerdict).toBe("correct");
    expect(store.errorItems[0]!.stage).toBe("corrected");
  });

  it("reset 清空全部状态（登出/切书兜底）", async () => {
    mockedErrorItems.mockResolvedValue({ items: [ITEM] });
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    await store.loadErrorItems("book-a");
    store.reset();
    expect(store.problems).toHaveLength(0);
    expect(store.attemptId).toBeNull();
    expect(store.errorItems).toHaveLength(0);
    expect(store.currentItemId).toBeNull();
  });
});

describe("solve store：试用额度与自动命制（V2.0.0 补充需求）", () => {
  const AUTO_ITEM: SolveErrorItem = {
    id: "e-auto",
    problem_id: "p1",
    problem_title: "求极限",
    statement_md: "题面",
    steps: [{ ordinal: 1, latex: "x", verdict: "incorrect" }],
    stage: "none",
    created_at: null,
    source: "auto",
  };

  it("loadQuota 失败静默置 null：额度条只是表现层，锁在后端", async () => {
    mockedQuota.mockRejectedValue(new ApiError("网络失败", -1, null, null));
    const store = useSolveStore();
    await store.loadQuota();
    expect(store.quota).toBeNull();
    expect(store.quotaBlocked).toBe(false);
  });

  it("开答遇 40313：置 quotaBlocked 并拉额度（弹与自建库一致的购买弹窗）", async () => {
    mockedCreate.mockRejectedValue(new ApiError("试用额度已用完", 40313, null, 403));
    mockedQuota.mockResolvedValue({
      trial: true,
      limit: 5,
      practice_used: 5,
      correction_used: 2,
    });
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    expect(store.quotaBlocked).toBe(true);
    expect(store.attemptId).toBeNull();
    await flushQuota();
    expect(store.quota?.practice_used).toBe(5);
    store.dismissQuotaModal();
    expect(store.quotaBlocked).toBe(false);
  });

  it("自动命制成功：刷新队列并直接打开新条目", async () => {
    mockedGenerate.mockResolvedValue({ item: AUTO_ITEM });
    mockedErrorItems.mockResolvedValue({ items: [AUTO_ITEM] });
    const store = useSolveStore();
    await store.loadErrorItems("book-a");
    await store.generateCorrection();
    expect(mockedGenerate).toHaveBeenCalledWith("book-a");
    expect(store.currentItemId).toBe("e-auto");
    expect(store.generating).toBe(false);
    expect(store.generateError).toBeNull();
  });

  it("自动命制遇 40313 弹购买窗；404 给人话降级不弹窗", async () => {
    mockedGenerate.mockRejectedValue(new ApiError("试用额度已用完", 40313, null, 403));
    const store = useSolveStore();
    await store.loadErrorItems("book-a");
    await store.generateCorrection();
    expect(store.quotaBlocked).toBe(true);
    expect(store.generateError).toBeNull();

    store.dismissQuotaModal();
    mockedGenerate.mockRejectedValue(new ApiError("无题可命", 40400, null, 404));
    await store.generateCorrection();
    expect(store.quotaBlocked).toBe(false);
    expect(store.generateError).toContain("暂无可自动命制");
  });

  it("onQuotaUnlocked 收起弹窗并刷新额度；reset 清额度四态", async () => {
    mockedQuota.mockResolvedValue({
      trial: true,
      limit: 5,
      practice_used: 5,
      correction_used: 5,
    });
    const store = useSolveStore();
    store.quotaBlocked = true;
    await store.onQuotaUnlocked();
    expect(store.quotaBlocked).toBe(false);
    expect(store.quota?.trial).toBe(true);
    store.reset();
    expect(store.quota).toBeNull();
    expect(store.quotaBlocked).toBe(false);
    expect(store.generating).toBe(false);
    expect(store.generateError).toBeNull();
  });
});

/** 额度刷新是 fire-and-forget：等微任务队列清空再断言。 */
async function flushQuota(): Promise<void> {
  await Promise.resolve();
  await Promise.resolve();
}