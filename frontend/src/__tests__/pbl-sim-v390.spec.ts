/**
 * v3.9.0 互动实验台：滑块驱动实时预览、松手记一组实验、达标清单、只读回看、接入 StepInput。
 */
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import type { SimAnswer, StepFace } from "@/api/pbl";
import StepInput from "@/components/pbl/StepInput.vue";
import SimLab from "@/components/pbl/sim/SimLab.vue";
import { SCENES } from "@/components/pbl/sim/scenes";
import { SIM_MODELS } from "@/sim";

const GIMBAL: StepFace = {
  id: "s2",
  kind: "sim",
  title: "把云台调稳",
  prompt_md: "调 Kp 和 Kd",
  block_title: "",
  hint_levels: 4,
  model: "gimbal_pid",
  fixed: { ki: 0 },
  params: [
    { id: "kp", label: "比例 Kp", unit: "", min: 0, max: 60, step: 0.5, start: 40 },
    { id: "kd", label: "微分 Kd", unit: "", min: 0, max: 4, step: 0.05, start: 0 },
  ],
  goals: [
    { id: "g1", metric: "overshoot_pct", op: "<=", value: 10, label: "超调不超过 10%" },
    { id: "g2", metric: "settle_s", op: "<=", value: 0.3, label: "0.3 秒内停稳" },
  ],
  metrics: [
    { id: "overshoot_pct", label: "超调", unit: "%" },
    { id: "settle_s", label: "调节时间（±2%）", unit: "s" },
    { id: "steady_err_deg", label: "稳态误差", unit: "°" },
    { id: "peak_deg", label: "最大角度", unit: "°" },
  ],
  min_trials: 3,
};

/** 拖动中：只发 input，不发 change（松手才发）。 */
async function drag(wrapper: ReturnType<typeof mount>, id: string, value: string): Promise<void> {
  const el = wrapper.find(`[data-test="pbl-sim-range-${id}"]`);
  (el.element as HTMLInputElement).value = value;
  await el.trigger("input");
}

function lastAnswer(wrapper: ReturnType<typeof mount>): SimAnswer {
  const events = wrapper.emitted("update:modelValue") ?? [];
  return events[events.length - 1][0] as SimAnswer;
}

describe("SimLab", () => {
  it("has a scene for every registered model", () => {
    expect(Object.keys(SCENES).sort()).toEqual(Object.keys(SIM_MODELS).sort());
  });

  it("starts from the authored values with every goal shown as not met", () => {
    const wrapper = mount(SimLab, { props: { step: GIMBAL, modelValue: null } });
    expect(wrapper.find('[data-test="pbl-sim-goal-g1"]').text()).toContain("✗");
    expect(wrapper.find('[data-test="pbl-sim-goal-g1"]').text()).toContain("%");
    expect(wrapper.find('[data-test="pbl-sim-trials"]').text()).toContain("已试 0 组，至少 3 组");
    expect((wrapper.find('[data-test="pbl-sim-range-kp"]').element as HTMLInputElement).value).toBe("40");
  });

  it("previews live while dragging and records one trial on release", async () => {
    const wrapper = mount(SimLab, { props: { step: GIMBAL, modelValue: null } });
    const kd = wrapper.find('[data-test="pbl-sim-range-kd"]');
    await drag(wrapper, "kp", "25");
    await drag(wrapper, "kd", "1.25");
    expect(lastAnswer(wrapper).trials).toBe(0);
    expect(wrapper.find('[data-test="pbl-sim-goal-g1"]').text()).toContain("✓");
    expect(wrapper.find('[data-test="pbl-sim-goal-g2"]').text()).toContain("✓");
    await kd.trigger("change");
    const answer = lastAnswer(wrapper);
    expect(answer.values).toEqual({ kp: 25, kd: 1.25 });
    expect(answer.trials).toBe(1);
    expect(answer.log).toEqual([{ values: { kp: 25, kd: 1.25 }, ok: true }]);
    await kd.trigger("change");
    expect(lastAnswer(wrapper).trials).toBe(1);
  });

  it("snaps typed values to the slider grid and range", async () => {
    const wrapper = mount(SimLab, { props: { step: GIMBAL, modelValue: null } });
    const box = wrapper.find('[data-test="pbl-sim-box-kp"]');
    await box.setValue("99");
    await box.trigger("change");
    expect(lastAnswer(wrapper).values.kp).toBe(60);
    await box.setValue("12.3");
    await box.trigger("change");
    expect(lastAnswer(wrapper).values.kp).toBe(12.5);
  });

  it("flags goals the server rejected", () => {
    const wrapper = mount(SimLab, { props: { step: GIMBAL, modelValue: null, wrong: ["g2"] } });
    expect(wrapper.find('[data-test="pbl-sim-goal-g2"]').classes()).toContain("sim__goal--flag");
  });

  it("is read-only when reviewing a finished step", async () => {
    const done: SimAnswer = { values: { kp: 25, kd: 1.25 }, trials: 4, log: [] };
    const wrapper = mount(SimLab, { props: { step: GIMBAL, modelValue: done, disabled: true } });
    expect((wrapper.find('[data-test="pbl-sim-range-kp"]').element as HTMLInputElement).disabled).toBe(true);
    await wrapper.find('[data-test="pbl-sim-range-kp"]').trigger("change");
    expect(wrapper.emitted("update:modelValue")).toBeUndefined();
    expect(wrapper.text()).toContain("全部达标");
  });
});

describe("StepInput with a sim step", () => {
  it("renders the experiment bench and forwards the answer", async () => {
    const wrapper = mount(StepInput, { props: { step: GIMBAL, modelValue: null } });
    expect(wrapper.find('[data-test="pbl-sim"]').exists()).toBe(true);
    await drag(wrapper, "kd", "1");
    await wrapper.find('[data-test="pbl-sim-range-kd"]').trigger("change");
    const events = wrapper.emitted("update:modelValue") ?? [];
    expect((events[events.length - 1][0] as SimAnswer).trials).toBe(1);
  });

  it.each(Object.keys(SCENES))("mounts the %s scene from its defaults", (model) => {
    const defaults = SIM_MODELS[model].defaults;
    const id = Object.keys(defaults)[0];
    const step: StepFace = {
      ...GIMBAL,
      model,
      fixed: {},
      params: [{ id, label: id, unit: "", min: -1000, max: 1000, step: 1, start: defaults[id] }],
      goals: [],
      metrics: [],
    };
    const wrapper = mount(SimLab, { props: { step, modelValue: null } });
    expect(wrapper.find(".sim__missing").exists()).toBe(false);
    expect(wrapper.find("svg").exists()).toBe(true);
  });
});
