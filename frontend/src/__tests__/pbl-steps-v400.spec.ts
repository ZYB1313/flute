/**
 * v4.0.0 新题型：分镜讲解、先算再验、故障诊断、先猜再验、写公式、拟合数据，以及实验台的
 * 辅助线与「先想后调」。判题都在服务器，这里核对输入区交出去的作答形状与回放。
 */
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import type { StepFace } from "@/api/pbl";
import StepInput from "@/components/pbl/StepInput.vue";
import FormulaScene from "@/components/pbl/sim/FormulaScene.vue";
import SimLab from "@/components/pbl/sim/SimLab.vue";
import { sceneFor } from "@/components/pbl/sim/scenes";
import { formulaModel, LAYERS, type FormulaSpec } from "@/sim";

const BASE = { title: "t", prompt_md: "p", block_title: "", hint_levels: 4 };
const METRICS = [
  { id: "overshoot_pct", label: "超调", unit: "%" },
  { id: "settle_s", label: "调节时间", unit: "s" },
];
const GOALS = [
  { id: "g1", metric: "overshoot_pct", op: "<=" as const, value: 8, label: "超调 ≤ 8%" },
  { id: "g2", metric: "settle_s", op: "<=" as const, value: 0.3, label: "0.3 s 内停稳" },
];

function last(wrapper: ReturnType<typeof mount>): unknown {
  const events = wrapper.emitted("update:modelValue") ?? [];
  return events[events.length - 1]?.[0];
}

const EXPLAIN: StepFace = {
  ...BASE,
  id: "s1",
  kind: "explain",
  model: "gimbal_pid",
  fixed: { ki: 0, load: 0 },
  metrics: METRICS,
  layers: [],
  frames: [
    { caption_md: "只有 P", values: { kp: 10, kd: 0 }, layers: ["pid_terms"], hold_ms: 3000 },
    { caption_md: "Kp 加大", values: { kp: 40, kd: 0 }, layers: ["error_arrow"], hold_ms: 3000 },
    { caption_md: "加 D", values: { kp: 40, kd: 1.5 }, layers: [], hold_ms: 3000 },
  ],
  check: { prompt_md: "谁刹车？", options: [{ id: "a", text: "D" }, { id: "b", text: "P" }], multi: false },
};

describe("explain (storyboard)", () => {
  it("counts frames seen and asks the check only at the end", async () => {
    const wrapper = mount(StepInput, { props: { step: EXPLAIN, modelValue: null } });
    expect(last(wrapper)).toEqual({ seen: 1, check: [] });
    expect(wrapper.find('[data-test="pbl-explain-caption"]').text()).toContain("只有 P");
    expect(wrapper.find('[data-test="pbl-explain-check"]').exists()).toBe(false);
    await wrapper.find('[data-test="pbl-explain-next"]').trigger("click");
    await wrapper.find('[data-test="pbl-explain-next"]').trigger("click");
    expect((last(wrapper) as { seen: number }).seen).toBe(3);
    expect(wrapper.find('[data-test="pbl-explain-caption"]').text()).toContain("加 D");
    await wrapper.find('[data-test="pbl-explain-check"] input').setValue(true);
    expect(last(wrapper)).toEqual({ seen: 3, check: ["a"] });
  });

  it("draws the frame's auxiliary layer on the scene", async () => {
    const wrapper = mount(StepInput, { props: { step: EXPLAIN, modelValue: null } });
    expect(wrapper.find('[data-test="pbl-layer-pid_terms"]').exists()).toBe(true);
    await wrapper.find('[data-test="pbl-explain-next"]').trigger("click");
    expect(wrapper.find('[data-test="pbl-layer-error_arrow"]').exists()).toBe(true);
  });
});

const CALC: StepFace = {
  ...BASE,
  id: "s3",
  kind: "calc_verify",
  model: "gimbal_pid",
  fixed: { ki: 0, load: 0 },
  params: [
    { id: "kp", label: "Kp", unit: "", min: 0, max: 120, step: 1, start: 0 },
    { id: "kd", label: "Kd", unit: "", min: 0, max: 10, step: 1, start: 0 },
  ],
  goals: GOALS,
  metrics: METRICS,
  formula_md: "$K_p=\\omega_n^2\\tau$",
};

describe("calc_verify", () => {
  it("has number boxes and no live preview before submitting", async () => {
    const wrapper = mount(StepInput, { props: { step: CALC, modelValue: null } });
    expect(wrapper.find('[data-test="pbl-calc-replay"]').exists()).toBe(false);
    expect(wrapper.find('input[type="range"]').exists()).toBe(false);
    await wrapper.find('[data-test="pbl-calc-kp"]').setValue("41.8");
    expect(last(wrapper)).toEqual({ values: { kp: "41.8" } });
  });

  it("replays the server's result after a check", () => {
    const replay = { values: { kp: 41.8, kd: 0 }, metrics: { overshoot_pct: 40, settle_s: 0.6 }, missed: ["g1"] };
    const wrapper = mount(StepInput, { props: { step: CALC, modelValue: { values: { kp: "41.8", kd: "0" } }, replay } });
    expect(wrapper.find('[data-test="pbl-calc-replay"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="pbl-goal-list"]').text()).toContain("✗");
  });
});

describe("diagnose", () => {
  const step: StepFace = {
    ...BASE,
    id: "s3",
    kind: "diagnose",
    model: "gimbal_pid",
    fixed: { kp: 60, ki: 120, kd: 1, u_max: 250 },
    goals: GOALS,
    metrics: METRICS,
    layers: ["saturation"],
    cause_prompt: "原因？",
    causes: [{ id: "c1", text: "积分饱和" }, { id: "c2", text: "Kp 小" }],
    fix_prompt: "修法？",
    fixes: [{ id: "f1", text: "Ki=0" }, { id: "f2", text: "Kp 加倍" }],
  };

  it("collects one cause and one fix, and toggles layers on the replay", async () => {
    const wrapper = mount(StepInput, { props: { step, modelValue: null } });
    const radios = wrapper.findAll('input[type="radio"]');
    await radios[0].setValue(true);
    expect(last(wrapper)).toEqual({ cause: ["c1"], fix: [] });
    await wrapper.setProps({ modelValue: last(wrapper) as Record<string, unknown> });
    await wrapper.findAll('input[type="radio"]')[2].setValue(true);
    expect(last(wrapper)).toEqual({ cause: ["c1"], fix: ["f1"] });
    await wrapper.find('[data-test="pbl-layer-toggle-saturation"]').trigger("click");
    expect(wrapper.find('[data-test="pbl-layer-saturation"]').exists()).toBe(true);
  });
});

describe("predict", () => {
  const choice: StepFace = {
    ...BASE,
    id: "s3",
    kind: "predict",
    model: "ballistics",
    mode: "choice",
    observe: "miss_cm",
    fixed: { k_drag: 0 },
    change: { k_drag: 0.02 },
    metrics: [{ id: "miss_cm", label: "落点偏差", unit: "cm" }],
    options: [{ id: "a", text: "更低" }, { id: "b", text: "更高" }],
    multi: false,
    placeholder: "因为……",
  };

  it("locks the prediction after the reveal and then asks for one sentence", async () => {
    const wrapper = mount(StepInput, { props: { step: choice, modelValue: null } });
    expect(wrapper.find('[data-test="pbl-predict-explain"]').exists()).toBe(false);
    await wrapper.find('[data-test="pbl-predict-option-a"]').setValue(true);
    expect(last(wrapper)).toEqual({ prediction: ["a"] });
    const reveal = {
      before: {}, after: {}, prediction: ["a"], prediction_ok: true,
      metrics_before: { miss_cm: -28 }, metrics_after: { miss_cm: -31 },
    };
    await wrapper.setProps({ modelValue: { prediction: ["a"] }, reveal });
    expect(wrapper.find('[data-test="pbl-predict-result"]').text()).toContain("一致");
    expect(wrapper.find('[data-test="pbl-predict-replay"]').exists()).toBe(true);
    await wrapper.find('[data-test="pbl-predict-explain"]').setValue("阻力让飞行时间变长");
    expect(last(wrapper)).toEqual({ prediction: ["a"], explain: "阻力让飞行时间变长" });
  });

  it("starts a curve prediction from the unchanged curve", () => {
    const curve: StepFace = {
      ...BASE,
      id: "s2",
      kind: "predict",
      model: "gimbal_pid",
      mode: "curve",
      observe: "response",
      fixed: { kp: 20, kd: 0, ki: 0, load: 0, target_deg: 30 },
      change: { kp: 40 },
      curve_x: [0.05, 0.1, 0.2, 0.4],
      metrics: METRICS,
    };
    const wrapper = mount(StepInput, { props: { step: curve, modelValue: null } });
    const first = last(wrapper) as { prediction: number[] };
    expect(first.prediction).toHaveLength(4);
    expect(first.prediction[3]).toBeGreaterThan(20);
    expect(wrapper.findAll('[data-test^="pbl-sketch-handle-"]')).toHaveLength(4);
  });
});

describe("formula_sim", () => {
  const step: StepFace = {
    ...BASE,
    id: "s4",
    kind: "formula_sim",
    model: "gimbal_pid",
    hook: "control_law",
    hook_label: "控制律 u",
    fixed: { kp: 41.8, kd: 1.56, ki: 0 },
    variables: ["e", "ie", "w", "kp", "ki", "kd"].map((name) => ({ name, label: name })),
    outputs: ["u"],
    prefix: "u =",
    metrics: METRICS,
    cases: [{ id: "c1", label: "目标 30°", fixed: { target_deg: 30, load: 0 }, goals: GOALS }],
  };

  it("previews the parsed formula or a Chinese error, and inserts variables", async () => {
    const wrapper = mount(StepInput, { props: { step, modelValue: { exprs: ["2x"] } } });
    expect(wrapper.text()).toContain("乘号");
    await wrapper.setProps({ modelValue: { exprs: ["kp*q"] } });
    expect(wrapper.text()).toContain("不认识变量");
    await wrapper.setProps({ modelValue: { exprs: ["kp*e"] } });
    expect(wrapper.find(".katex").exists()).toBe(true);
    await wrapper.find('[data-test="pbl-formula-var-w"]').trigger("click");
    expect((last(wrapper) as { exprs: string[] }).exprs[0]).toContain("w");
  });

  it("replays each case with the learner's own formula after a check", () => {
    const replay = { cases: [{ id: "c1", label: "目标 30°", metrics: { overshoot_pct: 4, settle_s: 0.26 }, failed: false }] };
    const wrapper = mount(StepInput, { props: { step, modelValue: { exprs: ["kp*e - kd*w"] }, replay } });
    expect(wrapper.find('[data-test="pbl-formula-replay"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="pbl-goal-list"]').text()).toContain("✓");
  });
});

describe("fit", () => {
  const step: StepFace = {
    ...BASE,
    id: "s1",
    kind: "fit",
    target: "K*(1-exp(-t/tau))",
    x_var: "t",
    x_label: "t",
    y_label: "ω",
    constants: {},
    fit_params: [
      { id: "K", label: "K", unit: "", min: 0, max: 600, step: 5, start: 150 },
      { id: "tau", label: "τ", unit: "s", min: 0.01, max: 0.3, step: 0.002, start: 0.03 },
    ],
    data: [[0.05, 102], [0.1, 170], [0.2, 245], [0.4, 290]],
    tolerance: { kind: "rel", value: 0.1 },
    save_as: ["tau"],
  };

  it("shows a live RMSE that falls as the curve meets the data", async () => {
    const wrapper = mount(StepInput, { props: { step, modelValue: null } });
    const before = Number(wrapper.find('[data-test="pbl-fit-rmse"]').text().match(/[\d.]+/)?.[0]);
    await wrapper.find('[data-test="pbl-fit-K"]').setValue("300");
    await wrapper.find('[data-test="pbl-fit-tau"]').setValue("0.12");
    const after = Number(wrapper.find('[data-test="pbl-fit-rmse"]').text().match(/[\d.]+/)?.[0]);
    expect(after).toBeLessThan(before);
    expect(last(wrapper)).toEqual({ values: { K: 300, tau: 0.12 } });
    expect(wrapper.text()).toContain("拟合出的 τ");
  });
});

describe("experiment bench v4.0.0", () => {
  const step: StepFace = {
    ...BASE,
    id: "s3",
    kind: "sim",
    model: "gimbal_pid",
    fixed: { ki: 0 },
    params: [{ id: "kp", label: "Kp", unit: "", min: 0, max: 120, step: 1, start: 5 }],
    goals: GOALS,
    metrics: METRICS,
    min_trials: 1,
    layers: ["pid_terms"],
    intent: {
      prompt_md: "先动哪个？",
      options: [
        { id: "i1", text: "Kp", good: true, feedback: "好思路" },
        { id: "i2", text: "Kd", good: false, feedback: "还没冲过头" },
      ],
    },
  };

  it("locks the sliders until the intent is answered, then gives feedback", async () => {
    const wrapper = mount(SimLab, { props: { step, modelValue: null } });
    expect((wrapper.find('[data-test="pbl-sim-range-kp"]').element as HTMLInputElement).disabled).toBe(true);
    await wrapper.find('[data-test="pbl-sim-intent-i2"]').setValue(true);
    expect(wrapper.text()).toContain("还没冲过头");
    expect((last(wrapper) as { intent: string[] }).intent).toEqual(["i2"]);
    expect((wrapper.find('[data-test="pbl-sim-range-kp"]').element as HTMLInputElement).disabled).toBe(false);
  });

  it("offers only the whitelisted layers", async () => {
    const wrapper = mount(SimLab, { props: { step, modelValue: null } });
    expect(wrapper.findAll('[data-test^="pbl-layer-toggle-"]')).toHaveLength(1);
    expect(wrapper.find('[data-test="pbl-layer-pid_terms"]').exists()).toBe(false);
    await wrapper.find('[data-test="pbl-layer-toggle-pid_terms"]').trigger("click");
    expect(wrapper.find('[data-test="pbl-layer-pid_terms"]').exists()).toBe(true);
  });

  it("knows every layer of every scene", () => {
    expect(Object.keys(LAYERS).sort()).toEqual(
      ["armor_ranging", "ballistics", "flywheel", "gimbal_pid", "mecanum", "power_limit", "predict_shot", "spin_top"],
    );
  });
});

describe("formula models", () => {
  const spec: FormulaSpec = {
    states: [{ id: "w", label: "转速", init: "0" }],
    params: [{ id: "K", label: "K", unit: "", default: 2, low: 0, high: 5 }],
    derivatives: { w: "(K-w)/0.1" },
    outputs: [{ id: "w", label: "转速", unit: "", expr: "w" }],
    metrics: [{ id: "end", label: "终值", unit: "", of: "w", kind: "final" }],
    dt: 0.001,
    duration: 1,
  };

  it("runs in the browser and draws its outputs", () => {
    const model = formulaModel(spec);
    const result = model.run({ K: 3 });
    expect(result.metrics.end).toBeCloseTo(3, 2);
    const wrapper = mount(FormulaScene, {
      props: { values: { K: 3 }, result, playhead: 1, editable: false, goals: [], spec },
    });
    expect(wrapper.find("svg").exists()).toBe(true);
    expect(sceneFor("formula")?.component).toBeTruthy();
  });

  it("drives the bench when a sim step declares a formula model", () => {
    const step: StepFace = {
      ...BASE,
      id: "s9",
      kind: "sim",
      model: "formula",
      spec,
      fixed: {},
      params: [{ id: "K", label: "K", unit: "", min: 0, max: 5, step: 0.1, start: 3 }],
      goals: [{ id: "g1", metric: "end", op: "<=", value: 1, label: "终值 ≤ 1" }],
      metrics: [{ id: "end", label: "终值", unit: "" }],
      min_trials: 1,
    };
    const wrapper = mount(SimLab, { props: { step, modelValue: null } });
    expect(wrapper.find('[data-test="pbl-formula-scene"]').exists()).toBe(true);
  });
});
