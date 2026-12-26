/**
 * v3.9.0 后台：校样里的互动实验预览、AI 草稿的工程类选项、模型目录接口。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/adminPbl", () => ({
  listPblSimModels: vi.fn(),
  generatePblDrafts: vi.fn(),
}));

import * as api from "@/api/adminPbl";
import PblDraftPanel from "@/components/admin/pbl/PblDraftPanel.vue";
import PblSimPreview from "@/components/admin/pbl/PblSimPreview.vue";
import { SIM_MODELS } from "@/sim";

const mocked = api as unknown as {
  listPblSimModels: ReturnType<typeof vi.fn>;
  generatePblDrafts: ReturnType<typeof vi.fn>;
};

const GIMBAL = {
  id: "gimbal_pid",
  title: "云台",
  inputs: Object.entries(SIM_MODELS.gimbal_pid.defaults).map(([id, value]) => ({
    id,
    label: id === "kp" ? "比例 Kp" : id === "kd" ? "微分 Kd" : id,
    unit: "",
    default: value,
    low: 0,
    high: 6000,
  })),
  metrics: [
    { id: "overshoot_pct", label: "超调", unit: "%" },
    { id: "settle_s", label: "调节时间", unit: "s" },
    { id: "steady_err_deg", label: "稳态误差", unit: "°" },
    { id: "peak_deg", label: "最大角度", unit: "°" },
  ],
};

function content(step: Record<string, unknown>): string {
  return JSON.stringify({ thread: {}, steps: [{ id: "s1", kind: "choice" }, step], delivery: {} });
}

const SIM_STEP = {
  id: "s2",
  kind: "sim",
  title: "把云台调稳",
  model: "gimbal_pid",
  fixed: { ki: 0 },
  params: [
    { id: "kp", min: 0, max: 60, step: 0.5, start: 40 },
    { id: "kd", min: 0, max: 4, step: 0.05, start: 0 },
  ],
  goals: [
    { id: "g1", metric: "overshoot_pct", op: "<=", value: 10 },
    { id: "g2", metric: "settle_s", op: "<=", value: 0.3 },
  ],
  reference: { kp: 25, kd: 1.25 },
  min_trials: 3,
};

beforeEach(() => {
  mocked.listPblSimModels.mockReset().mockResolvedValue({ items: [GIMBAL] });
  mocked.generatePblDrafts.mockReset().mockResolvedValue({ items: [], reason: "" });
});

describe("PblSimPreview", () => {
  it("renders each experiment with local self-checks", async () => {
    const wrapper = mount(PblSimPreview, { props: { contentJson: content(SIM_STEP) } });
    await flushPromises();
    expect(wrapper.find('[data-test="pbl-sim"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="pbl-sim-preview-start"]').text()).toContain("未达标 ✓");
    expect(wrapper.find('[data-test="pbl-sim-preview-reference"]').text()).toContain("达标 ✓");
    expect(wrapper.text()).toContain("超调不超过 10%");
  });

  it("loads the reference values into the bench on demand", async () => {
    const wrapper = mount(PblSimPreview, { props: { contentJson: content(SIM_STEP) } });
    await flushPromises();
    expect(wrapper.find('[data-test="pbl-sim-goal-g1"]').text()).toContain("✗");
    await wrapper.find('[data-test="pbl-sim-preview-load-ref"]').trigger("click");
    expect((wrapper.find('[data-test="pbl-sim-range-kp"]').element as HTMLInputElement).value).toBe("25");
    expect(wrapper.find('[data-test="pbl-sim-goal-g1"]').text()).toContain("✓");
  });

  it("flags a reference that fails and a start that already passes", async () => {
    const broken = { ...SIM_STEP, reference: { kp: 40, kd: 0 } };
    const easy = {
      ...SIM_STEP,
      params: [
        { id: "kp", min: 0, max: 60, step: 0.5, start: 25 },
        { id: "kd", min: 0, max: 4, step: 0.05, start: 1.25 },
      ],
    };
    const a = mount(PblSimPreview, { props: { contentJson: content(broken) } });
    const b = mount(PblSimPreview, { props: { contentJson: content(easy) } });
    await flushPromises();
    expect(a.find('[data-test="pbl-sim-preview-reference"]').text()).toContain("题目做不出来");
    expect(b.find('[data-test="pbl-sim-preview-start"]').text()).toContain("学生不动手就能过");
  });

  it("explains unknown models and unreadable JSON", async () => {
    const unknown = mount(PblSimPreview, { props: { contentJson: content({ ...SIM_STEP, model: "warp" }) } });
    const bad = mount(PblSimPreview, { props: { contentJson: "{ not json" } });
    await flushPromises();
    expect(unknown.text()).toContain("模型「warp」未注册");
    expect(unknown.text()).toContain("gimbal_pid");
    expect(bad.text()).toContain("还不能解析");
  });
});

describe("PblDraftPanel engineering option", () => {
  it("sends domain only for engineering drafts", async () => {
    const wrapper = mount(PblDraftPanel, { props: { meta: {} as never } });
    await wrapper.find('[data-test="pbl-draft-brief"]').setValue("一个关于机器人云台抖动与调参的真实技术问题，需要拆成互动课。");
    await wrapper.find('[data-test="pbl-draft-domain"]').setValue("engineering");
    await wrapper.find("form").trigger("submit");
    await flushPromises();
    expect(mocked.generatePblDrafts).toHaveBeenLastCalledWith(
      expect.objectContaining({ domain: "engineering", count: 2 }),
    );
    await wrapper.find('[data-test="pbl-draft-domain"]').setValue("math");
    await wrapper.find("form").trigger("submit");
    await flushPromises();
    expect(mocked.generatePblDrafts.mock.calls.at(-1)?.[0]).not.toHaveProperty("domain");
  });
});
