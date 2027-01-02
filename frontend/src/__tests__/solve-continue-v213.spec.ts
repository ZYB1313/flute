/**
 * V2.1.3（需求一）：AI 补写独立流式面板的 store 状态机契约。
 *
 * 钉住的核心纪律：
 * * 判对/跳过 → 开独立只读面板（streamSolveContinue），绝不覆盖学生输入；
 * * 面板随 delta 帧累积延伸，done 后停流；
 * * 关闭面板中止进行中的流；重开新窗口先中止旧流（旧帧不再落新面板）；
 * * 流失败 → 人话错误 + 可重试，不挡作答；
 * * 列表题主通路不再走覆盖式 reveal（revealSolveSteps 不被调用）。
 *
 * mock 工厂补导出纪律：@/api/solve 工厂必须覆盖 store 顶层 import 的全部函数。
 */

import { setActivePinia, createPinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
// v4.9.0：产品上只留骨架作答；这些用例覆盖仍保留的专项训练代码，显式打开切换。
vi.mock("@/constants/solveModes", () => ({ SKELETON_ONLY: false }));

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

import {
  createSolveAttempt,
  fetchSolveHint,
  fetchSolveProblems,
  fetchSolveTrialQuota,
  generateSolveProblem,
  revealSolveSteps,
  skipSolveStep,
  streamSolveContinue,
  submitSolveStep,
  type SolveGenerateResult,
  type SolveProblem,
} from "@/api/solve";
import { ApiError } from "@/api/client";
import { useSolveStore } from "@/stores/solve";

const mockedProblems = vi.mocked(fetchSolveProblems);
const mockedCreate = vi.mocked(createSolveAttempt);
const mockedSubmit = vi.mocked(submitSolveStep);
const mockedQuota = vi.mocked(fetchSolveTrialQuota);
const mockedGen = vi.mocked(generateSolveProblem);
const mockedReveal = vi.mocked(revealSolveSteps);
const mockedSkip = vi.mocked(skipSolveStep);
const mockedContinue = vi.mocked(streamSolveContinue);
const mockedHint = vi.mocked(fetchSolveHint);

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

/** 立即吐帧即结束的补写流（锚内容 + 续写 + done）。 */
function continueFrames(anchorMd: string, fillMd: string) {
  return async function* () {
    yield { type: "delta" as const, text: anchorMd + "\n\n" };
    yield { type: "delta" as const, text: fillMd };
    yield { type: "done" as const };
  };
}

/** 可控流：外部决定何时吐帧/结束/抛错（模拟真实 SSE 的悬挂与中断）。 */
function controllableStream() {
  let push!: (text: string) => void;
  let finish!: () => void;
  let fail!: (err: unknown) => void;
  const queue: Array<{ type: "delta"; text: string } | { type: "done" }> = [];
  let ended = false;
  let failure: unknown = null;
  let notify: (() => void) | null = null;
  push = (text) => {
    queue.push({ type: "delta", text });
    notify?.();
  };
  finish = () => {
    ended = true;
    notify?.();
  };
  fail = (err) => {
    failure = err;
    ended = true;
    notify?.();
  };
  const gen = (async function* () {
    for (;;) {
      while (queue.length > 0) yield queue.shift()!;
      if (failure !== null) throw failure;
      if (ended) {
        yield { type: "done" as const };
        return;
      }
      await new Promise<void>((r) => {
        notify = r;
      });
      notify = null;
    }
  })();
  return { gen, push, finish, fail };
}

/** 等微任务队列清空（可控流的帧落地）。 */
async function settle(): Promise<void> {
  for (let i = 0; i < 6; i++) await Promise.resolve();
}

beforeEach(() => {
  // v4.6.0：本文件钉的是「专项训练」（原来的挖空陪写）；默认作答方式已改为骨架作答。
  localStorage.setItem("kbsite.solve.answerMode", "drill");
  setActivePinia(createPinia());
  vi.clearAllMocks();
  mockedProblems.mockResolvedValue({ problems: [PROBLEM] } as never);
  mockedCreate.mockResolvedValue({ attempt_id: "a1", resumed: false });
  mockedQuota.mockResolvedValue({
    trial: false,
    limit: 5,
    practice_used: 0,
    correction_used: 0,
  });
  mockedGen.mockImplementation(async () => structuredClone(GEN));
  mockedSubmit.mockResolvedValue({ ordinal: 1, verdict: "correct" });
  mockedSkip.mockResolvedValue({ step_ordinal: 1, verdict: "skipped", already_skipped: false });
  mockedHint.mockResolvedValue({ level: 1, max_level: 2, hint_md: "想想**中值定理**" });
  mockedContinue.mockImplementation(
    continueFrames("$f'(\\xi)=1$ 的完整推导", "接着化简 $f(b)-f(a)=2$。") as never,
  );
});

describe("solve store：V2.1.3 独立流式补写面板", () => {
  it("列表题判对：开面板流式累积，学生输入原样，不走覆盖式 reveal", async () => {
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    store.setStepLatex(1, "学生自己写的等价无穷小");
    await store.submitStep(1);
    await settle();

    expect(mockedContinue).toHaveBeenCalledWith("a1", 1, expect.anything());
    expect(mockedReveal).not.toHaveBeenCalled();
    const panel = store.continuePanel;
    expect(panel).not.toBeNull();
    expect(panel!.fromOrdinal).toBe(1);
    expect(panel!.text).toContain("$f'(\\xi)=1$ 的完整推导");
    expect(panel!.text).toContain("接着化简");
    expect(panel!.streaming).toBe(false);
    expect(panel!.error).toBeNull();
    // 需求一核心：学生输入一个字都不动。
    expect(store.steps[0]!.latex).toBe("学生自己写的等价无穷小");
    expect(store.steps[0]!.verdict).toBe("correct");
    expect(store.steps[1]!.latex).toBe("");
  });

  it("陪写判对：同样开独立面板，关键步输入不被覆盖", async () => {
    const store = useSolveStore();
    await store.generateSolving("book-a");
    store.setStepLatex(1, "f'(\\xi)=1");
    await store.submitStep(1);
    await settle();

    expect(mockedContinue).toHaveBeenCalledWith("a1", 1, expect.anything());
    expect(mockedReveal).not.toHaveBeenCalled();
    expect(store.continuePanel!.text).toContain("的完整推导");
    expect(store.solvingSteps[0]!.latex).toBe("f'(\\xi)=1");
  });

  it("跳过本步（陪写）：也开独立面板补写中间演算", async () => {
    const store = useSolveStore();
    await store.generateSolving("book-a");
    await store.skipStep(1);
    await settle();

    expect(mockedSkip).toHaveBeenCalledWith("a1", 1);
    expect(mockedContinue).toHaveBeenCalledWith("a1", 1, expect.anything());
    expect(store.continuePanel).not.toBeNull();
    expect(store.solvingSteps[0]!.verdict).toBe("skipped");
  });

  it("关闭面板：中止进行中的流，后续帧不再落地", async () => {
    const ctl = controllableStream();
    mockedContinue.mockReturnValue(ctl.gen as never);
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    store.setStepLatex(1, "思路");
    await store.submitStep(1);
    await settle();
    expect(store.continuePanel!.streaming).toBe(true);

    ctl.push("第一段");
    await settle();
    expect(store.continuePanel!.text).toBe("第一段");

    store.dismissContinue();
    expect(store.continuePanel).toBeNull();
    ctl.push("关闭后不该出现的第二段");
    ctl.finish();
    await settle();
    expect(store.continuePanel).toBeNull();
  });

  it("重开新窗口：先中止旧流，旧帧不串进新面板", async () => {
    const first = controllableStream();
    const second = controllableStream();
    mockedContinue.mockReturnValueOnce(first.gen as never).mockReturnValueOnce(second.gen as never);
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    store.setStepLatex(1, "思路");
    await store.submitStep(1);
    await settle();
    first.push("旧窗内容");
    await settle();

    // 学生在第二步写对 → 新窗口（fromOrdinal=2）。
    mockedSubmit.mockResolvedValue({ ordinal: 2, verdict: "correct" });
    store.setStepLatex(2, "第二步思路");
    await store.submitStep(2);
    await settle();
    expect(store.continuePanel!.fromOrdinal).toBe(2);

    first.push("旧窗迟到的帧");
    first.finish();
    await settle();
    expect(store.continuePanel!.text).not.toContain("旧窗");

    second.push("新窗内容");
    second.finish();
    await settle();
    expect(store.continuePanel!.text).toBe("新窗内容");
    expect(store.continuePanel!.streaming).toBe(false);
  });

  it("流失败：面板内人话错误可重试，不挡作答", async () => {
    const ctl = controllableStream();
    mockedContinue.mockReturnValue(ctl.gen as never);
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    store.setStepLatex(1, "思路");
    await store.submitStep(1);
    await settle();

    ctl.fail(new ApiError("网关繁忙", 50300, null, 503));
    await settle();
    const panel = store.continuePanel;
    expect(panel).not.toBeNull();
    expect(panel!.streaming).toBe(false);
    expect(panel!.error).toContain("补写中断");
    expect(panel!.error).toContain("重试");
    // 作答态不受影响：判定与输入都在。
    expect(store.steps[0]!.verdict).toBe("correct");
    expect(store.attemptError).toBeNull();

    // 重试：换一条成功的流，错误清除、正文落地。
    mockedContinue.mockImplementation(
      continueFrames("锚步正确内容", "重试后的续写") as never,
    );
    await store.startContinue(1);
    await settle();
    expect(store.continuePanel!.error).toBeNull();
    expect(store.continuePanel!.text).toContain("重试后的续写");
  });

  it("切书/离开重置：补写面板一并关闭", async () => {
    const store = useSolveStore();
    await store.loadProblems("book-a");
    await store.startProblem("p1");
    store.setStepLatex(1, "思路");
    await store.submitStep(1);
    await settle();
    expect(store.continuePanel).not.toBeNull();
    store.leaveProblem();
    expect(store.continuePanel).toBeNull();
  });
});
