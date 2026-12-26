/**
 * v4.0.0 表达式语言、公式模型与模型钩子：浏览器预览与服务器裁决算出同样的数。
 * 向量由 scripts/gen_sim_vectors.py 生成（expr_vectors.json）。
 */
import { describe, expect, it } from "vitest";

import vectors from "@/sim/__fixtures__/expr_vectors.json";
import {
  compileExpr,
  hookFrom,
  LAYERS,
  previewExpr,
  runSpec,
  SIM_MODELS,
  type FormulaSpec,
} from "@/sim";

interface ExprCase {
  text: string;
  env: Record<string, number>;
  ok: boolean;
  value: number | null;
  error: string;
  why: string;
}
interface HookCase {
  model: string;
  hook: string;
  exprs: string[];
  values: Record<string, number>;
  metrics: Record<string, number>;
  why: string;
}
interface FormulaCase {
  spec: FormulaSpec;
  values: Record<string, number>;
  metrics: Record<string, number>;
  why: string;
}

interface SimCase {
  model: string;
  values: Record<string, number>;
  metrics: Record<string, number>;
  why: string;
}

const V = vectors as unknown as {
  exprs: ExprCase[];
  hooks: HookCase[];
  formulas: FormulaCase[];
  sims: SimCase[];
  layers: Record<string, Record<string, string>>;
};

function close(a: number, b: number): boolean {
  return Math.abs(a - b) <= 1e-6 * Math.max(1, Math.abs(a), Math.abs(b));
}

describe("expression language parity", () => {
  it("has at least 200 expressions", () => {
    expect(V.exprs.length).toBeGreaterThanOrEqual(200);
  });

  it.each(V.exprs.map((c) => [`${c.why}: ${c.text.slice(0, 40)}`, c] as const))("%s", (_n, c) => {
    const { fn, error } = compileExpr(c.text);
    expect(fn !== null, `parse ${c.text}`).toBe(c.ok);
    expect(error).toBe(c.error);
    if (!fn) return;
    const got = fn(c.env);
    if (c.value === null) expect(got).toBeNull();
    else {
      expect(got).not.toBeNull();
      expect(close(got as number, c.value), `ts=${got} py=${c.value}`).toBe(true);
    }
  });
});

describe("model hooks parity", () => {
  it.each(V.hooks.map((c) => [`${c.why} ${c.exprs.join(";")}`, c] as const))("%s", (_n, c) => {
    const { hook } = hookFrom(c.exprs, Object.keys(c.values).concat(["e", "ie", "w", "aim", "w_meas", "x_est", "v_est", "lead", "vx", "vy", "wz", "r", "L"]));
    expect(hook).not.toBeNull();
    const result = SIM_MODELS[c.model].run(c.values, { [c.hook]: hook! });
    for (const [key, expected] of Object.entries(c.metrics)) {
      expect(close(result.metrics[key], expected), `${key}: ts=${result.metrics[key]} py=${expected}`).toBe(true);
    }
  });
});

describe("formula models parity", () => {
  it.each(V.formulas.map((c) => [c.why, c] as const))("%s", (_n, c) => {
    const { metrics } = runSpec(c.spec, c.values);
    for (const [key, expected] of Object.entries(c.metrics)) {
      expect(close(metrics[key], expected), `${key}: ts=${metrics[key]} py=${expected}`).toBe(true);
    }
  });
});

describe("expression safety and preview", () => {
  it("rejects dangerous input without throwing", () => {
    for (const bad of ["__import__('os')", "a.b", "constructor", "x[0]", "x;y", "`x`", "x".repeat(400)]) {
      expect(() => compileExpr(bad)).not.toThrow();
    }
    expect(compileExpr("constructor", ["x"]).fn).toBeNull();
    expect(compileExpr("x[0]").fn).toBeNull();
  });

  it("does not read prototype properties as variables", () => {
    const { fn } = compileExpr("toString+1");
    expect(fn!({})).toBeNull();
  });

  it("previews LaTeX or a Chinese error", () => {
    expect(previewExpr("kp*e-kd*w").latex).toContain("\\cdot");
    expect(previewExpr("2x").error).toContain("乘号");
    expect(previewExpr("q", ["e"]).error).toContain("不认识变量");
  });
});

describe("later packs and layers", () => {
  it.each(V.sims.map((c) => [c.why, c] as const))("%s", (_n, c) => {
    const result = SIM_MODELS[c.model].run(c.values);
    for (const [key, expected] of Object.entries(c.metrics)) {
      expect(close(result.metrics[key], expected), `${key}: ts=${result.metrics[key]} py=${expected}`).toBe(true);
    }
  });

  it("uses the same layer catalogue as the server", () => {
    expect(LAYERS).toEqual(V.layers);
  });
});
