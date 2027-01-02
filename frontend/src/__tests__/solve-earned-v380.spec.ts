/** V3.8.0 会了才省：练习步的槽位、进度与学会之后的接管。 */
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
// v4.9.0：产品上只留骨架作答；这些用例覆盖仍保留的专项训练代码，显式打开切换。
vi.mock("@/constants/solveModes", () => ({ SKELETON_ONLY: false }));

vi.mock("@/api/solve", () => ({
  fetchSolveProblems: vi.fn(), checkSolveExpressions: vi.fn(), createSolveAttempt: vi.fn(),
  submitSolveStep: vi.fn(), completeSolveAttempt: vi.fn(), fetchSolveErrorItems: vi.fn(),
  solveErrorStep1: vi.fn(), solveErrorStep3: vi.fn(), restartSolveErrorItem: vi.fn(),
  streamSolveExplanation: vi.fn(), streamSolveContinue: vi.fn(), fetchSolveTrialQuota: vi.fn(),
  generateSolveCorrection: vi.fn(), generateSolveProblem: vi.fn(), fetchSolveHint: vi.fn(),
  fetchSolveErrorHint: vi.fn(), revealSolveSteps: vi.fn(), skipSolveStep: vi.fn(),
  fetchSolveRecent: vi.fn(), submitSolveIdea: vi.fn(), restartSolveAttempt: vi.fn(),
  fetchSolveCorrectAssist: vi.fn(),
}));

import * as solve from "@/api/solve";
import { useSolveStore } from "@/stores/solve";

const api = vi.mocked(solve);
const drill = (done: number) => ({ skill: "substitute", label: "代入求值", done, need: 2 });

async function begin(done = 0) {
  const store = useSolveStore();
  store.slug = "s";
  api.createSolveAttempt.mockResolvedValue({ attempt_id: "a" } as never);
  api.streamSolveContinue.mockImplementation(async function* () { yield { type: "done" }; } as never);
  api.generateSolveProblem.mockResolvedValue({
    problem_id: "p", title: "题", statement_md: "", quota: { trial: false }, steps: [
      { ordinal: 1, kind: "key", step_md: "$a=1$" },
      { ordinal: 2, kind: "routine", step_md: "", practice: drill(done) },
      { ordinal: 3, kind: "routine", step_md: "$c=3$" },
      { ordinal: 4, kind: "routine", step_md: "", practice: drill(done) },
    ],
  } as never);
  await store.generateSolving();
  return store;
}

async function write(store: ReturnType<typeof useSolveStore>, ordinal: number, practice: object) {
  store.setStepLatex(ordinal, "b=2");
  api.submitSolveStep.mockResolvedValue({ ordinal, verdict: "correct", practice, step_md: "$b=2$" } as never);
  await store.submitStep(ordinal);
}

describe("会了才省", () => {
  beforeEach(() => {
    // v4.6.0：「会了才省」属于专项训练（挖空陪写）。
    localStorage.setItem("kbsite.solve.answerMode", "drill");
    setActivePinia(createPinia());
    vi.clearAllMocks();
  });

  it("关键步之外，没学会的常规步也要自己写；其余仍归 AI", async () => {
    const store = await begin();
    expect(store.solvingSteps.map((s) => s.ordinal)).toEqual([1, 2, 4]);
    expect(store.keyOrdinals).toEqual([1]);
  });

  it("写对一次：进度更新到同类步骤，参考写法补回，接着请 AI 往下写", async () => {
    const store = await begin();
    await write(store, 2, { ...drill(1), counted: true });
    expect(store.solvingSteps.find((s) => s.ordinal === 4)?.practice?.done).toBe(1);
    expect(store.solvingSteps.find((s) => s.ordinal === 2)?.practice).toBeUndefined();
    expect(store.solvingProblem?.steps[1]).toMatchObject({ step_md: "$b=2$", practice: undefined });
    expect(store.cheerText).toContain("1/2");
    expect(api.streamSolveContinue).toHaveBeenCalledWith("a", 2, expect.anything());
  });

  it("学会之后：后面同类的空槽撤掉交给 AI，已经动笔的留着", async () => {
    const store = await begin(1);
    await write(store, 2, { ...drill(2), counted: true });
    expect(store.solvingSteps.map((s) => s.ordinal)).toEqual([1, 2]);
    expect(store.cheerText).toContain("学会了");

    setActivePinia(createPinia());
    const busy = await begin(1);
    busy.setStepLatex(4, "d=");
    await write(busy, 2, { ...drill(2), counted: true });
    expect(busy.solvingSteps.map((s) => s.ordinal)).toEqual([1, 2, 4]);
  });

  it("看示范不替学生填框，也说明不计数", async () => {
    const store = await begin();
    api.fetchSolveHint.mockResolvedValue({
      level: 3, max_level: 3, hint_md: "示范", revealed: true,
      steps: [{ ordinal: 2, kind: "routine", step_md: "$b=2$" }],
    } as never);
    await store.requestHint(2);
    expect(store.solvingSteps.find((s) => s.ordinal === 2)?.latex).toBe("");
    expect(store.revealedSteps).toEqual([{ ordinal: 2, kind: "key", step_md: "$b=2$" }]);
    await write(store, 2, { ...drill(0), counted: false });
    expect(store.cheerText).toContain("不计入");
  });

  it("跳过或看过示范的步骤，写完后参考栏同样补上", async () => {
    const store = await begin();
    api.skipSolveStep.mockResolvedValue({ step_ordinal: 2, verdict: "skipped", already_skipped: false, step_md: "$b=2$" } as never);
    await store.skipStep(2);
    expect(store.solvingProblem?.steps[1]).toMatchObject({ step_md: "$b=2$", practice: undefined });
    api.submitSolveStep.mockResolvedValue({ ordinal: 4, verdict: "correct", step_md: "$d=4$" } as never);
    store.setStepLatex(4, "d=4");
    await store.submitStep(4);
    expect(store.solvingProblem?.steps[3]).toMatchObject({ step_md: "$d=4$", practice: undefined });
  });
});
