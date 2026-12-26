/**
 * v3.9.0 互动实验：浏览器预览模型与服务器裁决模型算出同样的数。
 *
 * 向量由 scripts/gen_sim_vectors.py 用 Python 模型生成；后端 pytest 另有一条确认文件没过期。
 */
import { describe, expect, it } from "vitest";

import vectors from "@/sim/__fixtures__/sim_vectors.json";
import { goalMet, Lcg, pyRound, SIM_MODELS, simValues } from "@/sim";

interface Vector {
  model: string;
  values: Record<string, number>;
  metrics: Record<string, number>;
  why: string;
}

const CASES = vectors as unknown as Vector[];

function close(a: number, b: number): boolean {
  return Math.abs(a - b) <= 1e-6 * Math.max(1, Math.abs(a), Math.abs(b));
}

describe("sim models: TypeScript preview == Python verdict", () => {
  it("covers all eight models", () => {
    expect(Object.keys(SIM_MODELS).sort()).toEqual(
      [
        "armor_ranging",
        "ballistics",
        "flywheel",
        "gimbal_pid",
        "mecanum",
        "power_limit",
        "predict_shot",
        "spin_top",
      ].sort(),
    );
    expect(new Set(CASES.map((c) => c.model)).size).toBe(8);
  });

  it("uses the same defaults as the server", () => {
    for (const c of CASES.filter((v) => v.why === "defaults")) {
      expect(SIM_MODELS[c.model].defaults, c.model).toEqual(c.values);
    }
  });

  it.each(CASES.map((c) => [`${c.model} · ${c.why}`, c] as const))("%s", (_name, c) => {
    const result = SIM_MODELS[c.model].run(c.values);
    for (const [key, expected] of Object.entries(c.metrics)) {
      const got = result.metrics[key];
      expect(close(got, expected), `${key}: ts=${got} py=${expected}`).toBe(true);
    }
  });
});

describe("sim core", () => {
  it("rounds halves to even like Python", () => {
    expect([0.5, 1.5, 2.5, -2.5, -3.5, 2.4, 2.6].map(pyRound)).toEqual([0, 2, 2, -2, -4, 2, 3]);
  });

  it("generates the same noise sequence as Python", () => {
    const rng = new Lcg(7);
    rng.uniform();
    expect(rng.state).toBe((1664525 * 7 + 1013904223) % 2 ** 32);
  });

  it("layers defaults, fixed constants and the learner's values", () => {
    const v = simValues("gimbal_pid", { ki: 0, duration: 1.5 }, { kp: 25 });
    expect(v).toMatchObject({ kp: 25, ki: 0, duration: 1.5, tau: 0.08 });
  });

  it("compares goals with the server's slack", () => {
    expect(goalMet("<=", 10.0000000001, 10)).toBe(true);
    expect(goalMet("<=", 10.01, 10)).toBe(false);
    expect(goalMet(">=", 7, 7)).toBe(true);
  });
});
