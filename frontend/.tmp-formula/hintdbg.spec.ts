import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("@/api/solve", () => ({
  fetchSolveProblems: vi.fn().mockResolvedValue({ problems: [] }),
  checkSolveExpressions: vi.fn(),
  createSolveAttempt: vi.fn().mockResolvedValue({ attempt_id: "a1", resumed: false }),
  submitSolveStep: vi.fn(),
  completeSolveAttempt: vi.fn(),
  fetchSolveErrorItems: vi.fn().mockResolvedValue({ items: [] }),
  solveErrorStep1: vi.fn(),
  solveErrorStep3: vi.fn(),
  streamSolveExplanation: vi.fn(),
  fetchSolveTrialQuota: vi.fn().mockResolvedValue({ trial: false, limit: 5, practice_used: 0, correction_used: 0 }),
  generateSolveCorrection: vi.fn(),
  generateSolveProblem: vi.fn().mockResolvedValue({
    problem_id: "gp1", title: "t", statement_md: "s",
    steps: [{ ordinal: 1, kind: "key", step_md: "k" }],
    quota: { trial: false, limit: 5, practice_used: 0, correction_used: 0 },
  }),
  fetchSolveHint: vi.fn().mockResolvedValue({ level: 1, max_level: 2, hint_md: "想想中值定理" }),
  revealSolveSteps: vi.fn().mockResolvedValue({ steps: [] }),
}));
vi.mock("@/api/siteApi", () => ({ getSiteConfig: vi.fn().mockResolvedValue({ solve_enabled: true }) }));
vi.mock("@/components/auth/PurchaseFlow.vue", () => ({ default: { template: "<div/>" } }));
vi.mock("@/api/shop", () => ({ fetchShopOverview: vi.fn().mockResolvedValue({ wallet: { balance: 0 } }) }));
vi.mock("@/api/invite", () => ({ getInviteOverview: vi.fn() }));

import { useSolveStore } from "@/stores/solve";
import SolveView from "@/views/SolveView.vue";

beforeEach(() => setActivePinia(createPinia()));

describe("dbg", () => {
  it("hint", async () => {
    const router = createRouter({ history: createMemoryHistory(), routes: [
      { path: "/", name: "home", component: { template: "<div/>" } },
      { path: "/app/solve", name: "solve", component: { template: "<div/>" } },
      { path: "/app/correct", name: "correct", component: { template: "<div/>" } },
    ]});
    const wrapper = mount(SolveView, { global: { plugins: [router] } });
    await flushPromises();
    await wrapper.find('[data-test="solve-generate"]').trigger("click");
    await flushPromises();
    const store = useSolveStore();
    console.log("attempt", store.attemptId, "steps", store.solvingSteps.length);
    await wrapper.find('[data-test="solve-hint-1"]').trigger("click");
    await flushPromises();
    console.log("hints", JSON.stringify(store.hints));
    console.log("has hint-md:", wrapper.find('[data-test="solve-hint-md-1"]').exists());
    expect(true).toBe(true);
    wrapper.unmount();
  });
});
