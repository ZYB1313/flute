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
  restartSolveErrorItem: vi.fn(),
  streamSolveExplanation: vi.fn(),
  fetchSolveTrialQuota: vi.fn(),
  generateSolveCorrection: vi.fn(),
  generateSolveProblem: vi.fn(),
  fetchSolveHint: vi.fn(),
  fetchSolveErrorHint: vi.fn(),
  revealSolveSteps: vi.fn(),
  skipSolveStep: vi.fn(),
  // V2.1.1（契约1/2）：最近聚合与思路引导（mock 工厂补导出纪律）。
  fetchSolveRecent: vi.fn(),
  submitSolveIdea: vi.fn(),
  // V2.1.3（需求一）：独立流式补写面板。
  streamSolveContinue: vi.fn(),
  // V2.2.0（需求④）：大题从头重做（store 顶层 import，必须同步补）。
  restartSolveAttempt: vi.fn(),
  // V2.2.1（需求③）：改错末步 AI 填写（store 顶层 import，必须同步补）。
  fetchSolveCorrectAssist: vi.fn(),
}));

import {
  checkSolveExpressions,
  completeSolveAttempt,
  createSolveAttempt,
  fetchSolveErrorHint,
  fetchSolveErrorItems,
  fetchSolveHint,
  fetchSolveProblems,
  fetchSolveTrialQuota,
  generateSolveCorrection,
  generateSolveProblem,
  revealSolveSteps,
  skipSolveStep,
  solveErrorStep1,
  solveErrorStep3,
  streamSolveContinue,
  streamSolveExplanation,
  submitSolveStep,
  type SolveErrorItem,
  type SolveExplainEvent,
  type SolveGenerateResult,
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
      { ordinal: 1, latex: "x", lead_md: "先观察结构。" },
      { ordinal: 2, latex: "1" },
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
    steps: [{ ordinal: 1, latex: "x" }],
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

describe("solve store：V2.0.1 大题陪写（生成→关键步→AI 补写）", () => {
  const mockedGenSolve = vi.mocked(generateSolveProblem);
  const mockedHint = vi.mocked(fetchSolveHint);
  const mockedReveal = vi.mocked(revealSolveSteps);
  const mockedSkip = vi.mocked(skipSolveStep);
  const mockedContinue = vi.mocked(streamSolveContinue);

  /** V2.1.3：补写改走独立流式面板——mock 一个吐帧即结束的生成器。 */
  function continueFrames(anchorMd: string, fillMd: string) {
    return async function* () {
      yield { type: "delta" as const, text: anchorMd + "\n\n" };
      yield { type: "delta" as const, text: fillMd };
      yield { type: "done" as const };
    };
  }

  const GEN: SolveGenerateResult = {
    problem_id: "gp1",
    title: "柯西中值定理应用",
    statement_md: "设 $f(x)=x^2$…",
    steps: [
      { ordinal: 1, kind: "key", step_md: "应用柯西中值定理（秘密参考，不该被渲染）" },
      { ordinal: 2, kind: "routine", step_md: "$2x$" },
      { ordinal: 3, kind: "key", step_md: "第二个关键步（秘密参考）" },
    ],
    quota: { trial: true, limit: 5, practice_used: 1, correction_used: 0 },
  };

  beforeEach(() => {
    mockedGenSolve.mockResolvedValue(structuredClone(GEN));
    mockedReveal.mockResolvedValue({ steps: [{ ordinal: 2, kind: "routine", step_md: "$2x$" }] });
    mockedHint.mockResolvedValue({ level: 1, max_level: 3, hint_md: "想想中值定理" });
    mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "correct" });
    mockedSkip.mockResolvedValue({ step_ordinal: 1, verdict: "skipped", already_skipped: false });
    // V2.1.3：补写默认吐「锚步正确内容 + 续写」两帧后结束。
    mockedContinue.mockImplementation(
      continueFrames("$f'(\\xi)=1$ 的完整推导", "接着化简 $f(b)-f(a)=2$。") as never,
    );
  });

  it("generate 只铺 key 步槽；routine 不预铺；额度随响应更新", async () => {
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    expect(mockedGenSolve).toHaveBeenCalledWith("book-a", "solve");
    expect(store.attemptId).toBe("a1");
    expect(store.solvingProblem?.problem_id).toBe("gp1");
    expect(store.solvingSteps.map((s) => s.ordinal)).toEqual([1, 3]);
    expect(store.revealedSteps).toHaveLength(0);
    expect(store.keyOrdinals).toEqual([1, 3]);
    expect(store.activeKeyStep?.ordinal).toBe(1);
    expect(store.quota?.practice_used).toBe(1);
    expect(store.solvingGenerating).toBe(false);
  });

  it("真实扣费后派发顶栏余额刷新事件；试用免费生成不派发", async () => {
    const store = useSolveStore();
    await store.loadProblems("book-a");
    let fired = 0;
    const listener = () => {
      fired += 1;
    };
    window.addEventListener("flute:credits-changed", listener);
    try {
      mockedGenSolve.mockResolvedValueOnce({
        ...structuredClone(GEN),
        credits_charged: 120,
      });
      await store.generateSolving();
      expect(fired).toBe(1);
      await store.leaveProblem();
      fired = 0;
      mockedGenSolve.mockResolvedValueOnce({
        ...structuredClone(GEN),
        problem_id: "gp-free",
        credits_charged: 0,
      });
      await store.generateSolving();
      expect(fired).toBe(0);
    } finally {
      window.removeEventListener("flute:credits-changed", listener);
    }
  });

  it("写对关键步：鼓励胶囊 + 独立流式补写面板 + 推进下一 key 槽（V2.1.3）", async () => {
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    store.setStepLatex(1, "\\frac{f(b)-f(a)}{g(b)-g(a)}");
    await store.submitStep(1);
    await flushQuota();
    expect(store.solvingSteps[0]!.verdict).toBe("correct");
    expect(store.cheerText.length).toBeGreaterThan(0);
    expect(store.cheerSeq).toBe(1);
    // V2.1.3：写对后开独立流式面板补写（锚步正确内容 + 续写到下一关键步前），
    // 不再覆盖式 reveal；学生已输入内容原样保留。
    expect(mockedContinue).toHaveBeenCalledWith("a1", 1, expect.anything());
    expect(store.continuePanel).not.toBeNull();
    expect(store.continuePanel!.fromOrdinal).toBe(1);
    expect(store.solvingSteps[0]!.latex).toBe("\\frac{f(b)-f(a)}{g(b)-g(a)}");
    expect(store.activeKeyStep?.ordinal).toBe(3);
    // 旧 reveal 通路保留且幂等：重复 reveal 不产生重复 routine 块。
    await store.revealAfter(1);
    await store.revealAfter(1);
    expect(store.revealedSteps).toHaveLength(1);
  });

  it("写错关键步：停留本槽；后端无指出文案时自动取第一层提示兜底", async () => {
    mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "incorrect" });
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    store.setStepLatex(1, "x");
    await store.submitStep(1);
    await flushQuota();
    expect(store.solvingSteps[0]!.verdict).toBe("incorrect");
    expect(store.activeKeyStep?.ordinal).toBe(1);
    expect(store.cheerSeq).toBe(0);
    expect(mockedReveal).not.toHaveBeenCalled();
    expect(mockedHint).toHaveBeenCalledWith("a1", 1);
    expect(store.hints[1]?.hint_md).toBe("想想中值定理");
  });

  it("V2.2.1（需求④）：复杂参考步打 complex 标（极限/半角倍角/嵌套分式），简单步不打", async () => {
    mockedGenSolve.mockResolvedValue({
      problem_id: "gp-cx",
      title: "复杂步检测",
      statement_md: "求极限与半角变形",
      steps: [
        { ordinal: 1, kind: "key", step_md: "重要极限 $\\lim_{x \\to 0} \\frac{\\sin x}{x} = 1$" },
        { ordinal: 2, kind: "routine", step_md: "$2x$" },
        { ordinal: 3, kind: "key", step_md: "半角公式变形 $\\sin^2\\frac{x}{2} = \\frac{1-\\cos x}{2}$" },
        { ordinal: 4, kind: "key", step_md: "倍角公式 $\\cos 2x = 1 - 2\\sin^2 x$" },
        { ordinal: 5, kind: "key", step_md: "嵌套分式 $\\frac{1}{1+\\frac{1}{x}}$" },
        { ordinal: 6, kind: "key", step_md: "简单式 $2x+1$" },
      ],
    } as never);
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    const byOrdinal = new Map(store.solvingSteps.map((s) => [s.ordinal, s]));
    expect(byOrdinal.get(1)!.complex).toBe(true);
    expect(byOrdinal.get(3)!.complex).toBe(true);
    expect(byOrdinal.get(4)!.complex).toBe(true);
    expect(byOrdinal.get(5)!.complex).toBe(true);
    // 正对照：简单关键步不打标；routine 不铺槽。
    expect(byOrdinal.get(6)!.complex).toBe(false);
    expect(store.solvingSteps.map((s) => s.ordinal)).toEqual([1, 3, 4, 5, 6]);
  });

  it("V2.2.1（需求④）：列表题参考步同样打 complex 标", async () => {
    mockedProblems.mockResolvedValue({
      problems: [
        {
          id: "pcx",
          ordinal: 1,
          title: "极限题",
          statement_md: "求极限",
          ref_steps: [
            { ordinal: 1, step_md: "$\\lim_{n \\to \\infty} a_n$", kind: "key" },
            { ordinal: 2, step_md: "$2x$", kind: "routine" },
          ],
        },
      ] as never,
    });
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("pcx");
    expect(store.steps[0]!.complex).toBe(true);
    expect(store.steps[1]!.complex).toBe(false);
  });

  it("V4.3.0：assistKeyStep 填进点的那一步自己的框，常规步照旧作为只读行", async () => {
    mockedReveal.mockResolvedValue({
      steps: [
        { ordinal: 1, kind: "key", step_md: "$f'(\\xi)=1$" },
        { ordinal: 2, kind: "routine", step_md: "$2x$" },
      ],
    });
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    store.setStepLatex(1, "半角公式");
    await store.assistKeyStep(1);
    expect(mockedReveal).toHaveBeenCalledWith("a1", 1, true);
    expect(store.solvingSteps[0]!.latex).toBe("$f'(\\xi)=1$");
    expect(store.revealedSteps.map((s) => s.ordinal)).toEqual([2]);
  });

  it("V4.3.0：列表题点第 1 步的「AI 帮我写」只填第 1 格，第 2 格不动", async () => {
    mockedProblems.mockResolvedValue({
      problems: [
        {
          id: "plist",
          ordinal: 1,
          title: "列表题",
          statement_md: "求导",
          ref_steps: [
            { ordinal: 1, step_md: "$\\lim_{n \\to \\infty} a_n$", kind: "key" },
            { ordinal: 2, step_md: "$2x$", kind: "routine" },
          ],
        },
      ] as never,
    });
    mockedReveal.mockResolvedValue({
      steps: [
        { ordinal: 1, kind: "key", step_md: "第一步答案" },
        { ordinal: 2, kind: "routine", step_md: "第二步答案" },
      ],
    });
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("plist");
    store.setStepLatex(2, "我自己写的");
    await store.assistKeyStep(1);
    expect(store.steps[0]!.latex).toBe("第一步答案");
    expect(store.steps[1]!.latex).toBe("我自己写的");
  });

  it("V2.2.1（需求④）：assistKeyStep 防连点；失败给人话提示不挡作答", async () => {
    let release: (v: { steps: { ordinal: number; kind: string; step_md: string }[] }) => void =
      () => {};
    mockedReveal.mockImplementation(
      () =>
        new Promise((resolve) => {
          release = resolve;
        }) as never,
    );
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    const first = store.assistKeyStep(1);
    await store.assistKeyStep(1);
    expect(mockedReveal).toHaveBeenCalledTimes(1);
    release({ steps: [{ ordinal: 1, kind: "key", step_md: "$\\lim_{x \\to 0} \\frac{\\sin x}{x}=1$" }] });
    await first;
    expect(store.solvingSteps[0]!.assisting).toBe(false);

    mockedReveal.mockRejectedValue(new ApiError("网关忙", 50300, null, 503));
    await store.assistKeyStep(1);
    expect(store.attemptError).toContain("网关忙");
    expect(store.solvingSteps[0]!.assisting).toBe(false);
  });

  it("后端带指出文案时直接展示，不再重复请求提示", async () => {
    mockedSubmit.mockResolvedValue({
      ordinal: 1,
      verdict: "incorrect",
      feedback_md: "这里应当用**柯西**中值定理",
    } as never);
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    store.setStepLatex(1, "x");
    await store.submitStep(1);
    expect(store.solvingSteps[0]!.feedbackMd).toContain("柯西");
    expect(mockedHint).not.toHaveBeenCalled();
  });

  it("uncertain 保持诚实态：不推进不扣分，不算写对", async () => {
    mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "uncertain" });
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    store.setStepLatex(1, "x");
    await store.submitStep(1);
    expect(store.solvingSteps[0]!.verdict).toBe("uncertain");
    expect(store.cheerSeq).toBe(0);
    expect(mockedReveal).not.toHaveBeenCalled();
    // uncertain 是诚实态：不触发补写、不弹鼓励；槽位视为已处理（申诉通路
    // 负责复核），学生可继续下一关键步，不被一次判不了卡死。
    expect(store.activeKeyStep?.ordinal).toBe(3);
  });

  it("提示 level 递增到 max 后不再请求", async () => {
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    await store.requestHint(1);
    expect(store.hints[1]?.level).toBe(1);
    mockedHint.mockResolvedValue({ level: 3, max_level: 3, hint_md: "直接写出定理式" });
    await store.requestHint(1);
    expect(store.hints[1]?.level).toBe(3);
    const calls = mockedHint.mock.calls.length;
    await store.requestHint(1);
    expect(mockedHint.mock.calls.length).toBe(calls);
  });

  it("提示失败给人话错误，不抛异常", async () => {
    mockedHint.mockRejectedValue(new ApiError("网络失败", -1, null, null));
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    await store.requestHint(1);
    expect(store.hints[1]?.error).toBe("网络失败");
    expect(store.hints[1]?.level).toBe(0);
  });

  it("生成遇 40313 走既有购买弹窗通路；其余失败人话降级", async () => {
    mockedGenSolve.mockRejectedValue(new ApiError("试用额度已用完", 40313, null, 403));
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    expect(store.quotaBlocked).toBe(true);
    expect(store.solvingProblem).toBeNull();
    expect(store.solvingGenerateError).toBeNull();

    store.dismissQuotaModal();
    mockedGenSolve.mockRejectedValue(new ApiError("服务繁忙", 50000, null, 500));
    await store.generateSolving();
    expect(store.quotaBlocked).toBe(false);
    expect(store.solvingGenerateError).toBe("服务繁忙");
  });

  it("补写流中断不挡推进：面板内给人话提示，下一 key 槽照常激活（V2.1.3）", async () => {
    mockedContinue.mockImplementation(
      (async function* () {
        throw new ApiError("网络失败", -1, null, null);
      }) as never,
    );
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    store.setStepLatex(1, "x");
    await store.submitStep(1);
    await flushQuota();
    expect(store.solvingSteps[0]!.verdict).toBe("correct");
    expect(store.activeKeyStep?.ordinal).toBe(3);
    // 失败只落在面板内（可重试），不污染整题错误态。
    expect(store.continuePanel?.error).toContain("补写中断");
    expect(store.attemptError).toBeNull();
  });

  it("跳过本步：verdict=skipped，不弹鼓励，开独立补写面板并推进下一槽（V2.1.3）", async () => {
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    await store.skipStep(1);
    expect(mockedSkip).toHaveBeenCalledWith("a1", 1);
    expect(store.solvingSteps[0]!.verdict).toBe("skipped");
    expect(store.cheerSeq).toBe(0);
    // V2.1.3：跳过同口径开独立流式补写面板（含锚步正确内容），不动学生输入。
    expect(mockedContinue).toHaveBeenCalledWith("a1", 1, expect.anything());
    expect(store.continuePanel).not.toBeNull();
    expect(store.activeKeyStep?.ordinal).toBe(3);
    // 跳过不是写错：不请求提示兜底。
    expect(mockedHint).not.toHaveBeenCalled();
  });

  it("V2.0.5 已写对/已跳过的步拒绝再跳；busy 中不重复请求", async () => {
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    store.setStepLatex(1, "x");
    await store.submitStep(1); // correct
    await store.skipStep(1);
    expect(mockedSkip).not.toHaveBeenCalled();
    await store.skipStep(3);
    expect(mockedSkip).toHaveBeenCalledTimes(1);
    await store.skipStep(3); // 已 skipped，幂等拒绝
    expect(mockedSkip).toHaveBeenCalledTimes(1);
  });

  it("V2.0.5 跳过失败给人话错误，停留本槽不推进", async () => {
    mockedSkip.mockRejectedValue(new ApiError("网络失败", -1, null, null));
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    await store.skipStep(1);
    expect(store.attemptError).toBe("网络失败");
    expect(store.solvingSteps[0]!.verdict).toBeNull();
    expect(store.activeKeyStep?.ordinal).toBe(1);
    expect(mockedReveal).not.toHaveBeenCalled();
  });

  it("切书清陪写态：另一本书的生成题不跟过来", async () => {
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.generateSolving();
    expect(store.solvingProblem).not.toBeNull();
    await store.loadProblems("book-b");
    expect(store.solvingProblem).toBeNull();
    expect(store.solvingSteps).toHaveLength(0);
    expect(store.revealedSteps).toHaveLength(0);
    expect(store.attemptId).toBeNull();
  });
});

describe("solve store：V2.0.4 弹窗选书直接传 slug（无需先加载列表）", () => {
  const mockedGenSolve = vi.mocked(generateSolveProblem);

  it("generateSolving(targetSlug)：未选书也能出题，slug 同步为所选书", async () => {
    mockedGenSolve.mockResolvedValue({
      problem_id: "gp1",
      title: "陪写题",
      statement_md: "题面",
      steps: [{ ordinal: 1, kind: "key", step_md: "秘密参考" }],
      quota: { trial: false, limit: 5, practice_used: 0, correction_used: 0 },
    } as never);
    const store = useSolveStore();
    expect(store.slug).toBeNull();
    await store.generateSolving("book-b");
    expect(mockedGenSolve).toHaveBeenCalledWith("book-b", "solve");
    expect(store.slug).toBe("book-b");
    expect(store.attemptId).toBe("a1");
    expect(store.solvingProblem?.problem_id).toBe("gp1");
    // 弹窗通路不预拉题列表。
    expect(mockedProblems).not.toHaveBeenCalled();
  });

  it("generateCorrection(targetSlug)：未选书也能命制，slug 同步为所选书", async () => {
    const autoItem = {
      id: "e-auto",
      problem_id: "p1",
      problem_title: "求极限",
      statement_md: "题面",
      steps: [{ ordinal: 1, latex: "x" }],
      stage: "none",
      created_at: null,
      source: "auto",
    };
    mockedGenerate.mockResolvedValue({ item: autoItem as never });
    mockedErrorItems.mockResolvedValue({ items: [autoItem] as never });
    const store = useSolveStore();
    expect(store.slug).toBeNull();
    await store.generateCorrection("book-b");
    expect(mockedGenerate).toHaveBeenCalledWith("book-b");
    expect(store.slug).toBe("book-b");
    expect(store.currentItemId).toBe("e-auto");
  });
});

describe("solve store：V2.0.6 分级提示与命制超时恢复", () => {
  const mockedErrorHint = vi.mocked(fetchSolveErrorHint);
  const mockedGenSolve = vi.mocked(generateSolveProblem);

  it("改错分级提示：level 递增到顶后不再请求；失败给人话", async () => {
    mockedErrorHint
      .mockResolvedValueOnce({ level: 1, max_level: 3, hint_md: "方向提示" })
      .mockResolvedValueOnce({ level: 3, max_level: 3, hint_md: "最直白提示" });
    const store = useSolveStore();
    await store.requestErrorHint("e1");
    expect(mockedErrorHint).toHaveBeenCalledWith("e1");
    expect(store.errorHintFor("e1").level).toBe(1);
    expect(store.errorHintFor("e1").hint_md).toBe("方向提示");
    await store.requestErrorHint("e1");
    expect(store.errorHintFor("e1").level).toBe(3);
    await store.requestErrorHint("e1"); // 到顶幂等拒绝
    expect(mockedErrorHint).toHaveBeenCalledTimes(2);

    mockedErrorHint.mockRejectedValue(new ApiError("提示生成失败，请稍后重试", 50300, null, 503));
    await store.requestErrorHint("e2");
    expect(store.errorHintFor("e2").error).toContain("提示生成失败");
    expect(store.errorHintFor("e2").busy).toBe(false);
  });

  it("陪写命制超时：刷新题列表捞回成品，不清空在写作答", async () => {
    mockedGenSolve.mockRejectedValue(
      new ApiError("请求超时：网络或服务响应过慢，请稍后重试", 0, null, null),
    );
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    store.setStepLatex(1, "x");
    await store.generateSolving();
    expect(store.solvingGenerateError).toContain("生成用时较长");
    // 在写作答不被误清（不走 loadProblems 的 resetAttempt）。
    expect(store.attemptId).toBe("a1");
    expect(store.steps[0]!.latex).toBe("x");
    expect(store.problems).toHaveLength(1);
  });

  it("改错命制超时：最新一条是新增才打开；无新题给人话", async () => {
    mockedGenerate.mockRejectedValue(new ApiError("请求超时：网络或服务响应过慢", 0, null, null));
    const fresh = {
      id: "e-new",
      problem_id: "p1",
      problem_title: "求极限",
      statement_md: "题面",
      steps: [{ ordinal: 1, latex: "x" }],
      stage: "none",
      created_at: null,
      source: "auto",
    };
    const old = { ...fresh, id: "e-old", source: "manual" };
    const store = useSolveStore();
    // 先有旧条目：超时刷新后最新一条是新增，才认定后台成品。
    mockedErrorItems.mockResolvedValue({ items: [old] as never });
    await store.loadErrorItems("book-a");
    mockedErrorItems.mockResolvedValue({ items: [fresh, old] as never });
    await store.generateCorrection("book-a");
    expect(store.currentItemId).toBe("e-new");
    expect(store.generateError).toBeNull();

    // 无新题：队列仍只有旧条目，不打开、给人话提示。
    store.closeErrorItem();
    mockedErrorItems.mockResolvedValue({ items: [old] as never });
    await store.generateCorrection("book-a");
    expect(store.currentItemId).toBeNull();
    expect(store.generateError).toContain("生成用时较长");
  });
});
