/**
 * 声明式公式模型（v4.0.0）：`model: "formula"` + 内容里的 `spec`。
 * 逐行对应 backend/app/services/pbl/sim/formula.py 的 run_spec；共享测试向量核对。
 */
import { MAX_STEPS, pyRound, type SimModel, type SimValues } from "./core";
import { compileExpr, type Compiled } from "./expr";

export const FORMULA_FAILED = -999;

export interface FormulaSpec {
  states: { id: string; label: string; init: string }[];
  params: { id: string; label: string; unit: string; default: number; low: number; high: number }[];
  derivatives: Record<string, string>;
  outputs: { id: string; label: string; unit: string; expr: string }[];
  metrics: {
    id: string;
    label: string;
    unit: string;
    of: string;
    kind: "final" | "max" | "min" | "time_to" | "rmse_to";
    level?: number;
    data?: [number, number][];
  }[];
  dt: number;
  duration: number;
}

export interface FormulaTrace {
  t: number[];
  outputs: Record<string, number[]>;
}

function must(text: string): Compiled {
  return (compileExpr(text).fn ?? compileExpr("0").fn) as Compiled;
}

function sample(ts: number[], ys: number[], t: number): number {
  if (t <= ts[0]) return ys[0];
  if (t >= ts[ts.length - 1]) return ys[ys.length - 1];
  let lo = 0;
  let hi = ts.length - 1;
  while (hi - lo > 1) {
    const mid = Math.floor((lo + hi) / 2);
    if (ts[mid] <= t) lo = mid;
    else hi = mid;
  }
  const span = ts[hi] - ts[lo];
  const frac = span > 0 ? (t - ts[lo]) / span : 0;
  return ys[lo] + frac * (ys[hi] - ys[lo]);
}

export function runSpec(spec: FormulaSpec, values: SimValues): { metrics: SimValues; trace: FormulaTrace } {
  const inits = spec.states.map((s) => [s.id, must(s.init)] as const);
  const derivs = spec.states.map((s) => [s.id, must(spec.derivatives[s.id])] as const);
  const outs = spec.outputs.map((o) => [o.id, must(o.expr)] as const);
  const env: Record<string, number> = {};
  for (const p of spec.params) env[p.id] = values[p.id] ?? p.default;
  let failed = false;
  for (const [sid, fn] of inits) {
    let v = fn(env);
    if (v === null) {
      failed = true;
      v = 0;
    }
    env[sid] = v;
  }
  const dt = spec.dt;
  const steps = Math.min(MAX_STEPS, pyRound(spec.duration / dt));
  const ts: number[] = [];
  const trace: Record<string, number[]> = Object.fromEntries(outs.map(([id]) => [id, [] as number[]]));
  for (let i = 0; i <= steps; i++) {
    const t = i * dt;
    env.t = t;
    ts.push(t);
    for (const [oid, fn] of outs) {
      let v = fn(env);
      if (v === null) {
        failed = true;
        const arr = trace[oid];
        v = arr.length ? arr[arr.length - 1] : 0;
      }
      trace[oid].push(v);
    }
    if (failed || i === steps) break;
    const rates: number[] = [];
    for (const [, fn] of derivs) {
      let r = fn(env);
      if (r === null) {
        failed = true;
        r = 0;
      }
      rates.push(r);
    }
    if (failed) break;
    derivs.forEach(([sid], k) => {
      env[sid] = env[sid] + rates[k] * dt;
      if (!Number.isFinite(env[sid])) failed = true;
    });
  }
  const metrics: SimValues = {};
  for (const m of spec.metrics) {
    const ys = trace[m.of];
    if (failed || !ys || !ys.length) {
      metrics[m.id] = FORMULA_FAILED;
      continue;
    }
    let value: number;
    if (m.kind === "final") value = ys[ys.length - 1];
    else if (m.kind === "max") value = Math.max(...ys);
    else if (m.kind === "min") value = Math.min(...ys);
    else if (m.kind === "time_to") {
      const level = m.level ?? 0;
      const rising = ys[0] < level;
      value = ts[ts.length - 1];
      for (let k = 0; k < ys.length; k++) {
        if ((rising && ys[k] >= level) || (!rising && ys[k] <= level)) {
          value = ts[k];
          break;
        }
      }
    } else {
      const data = m.data ?? [];
      let total = 0;
      for (const [t, y] of data) total += (sample(ts, ys, t) - y) ** 2;
      value = Math.sqrt(total / Math.max(1, data.length));
    }
    metrics[m.id] = value;
  }
  return { metrics, trace: { t: ts, outputs: trace } };
}

/** 把 spec 包成与内置模型同形的 SimModel（预览用）。 */
export function formulaModel(spec: FormulaSpec): SimModel<FormulaTrace> {
  return {
    id: "formula",
    defaults: Object.fromEntries(spec.params.map((p) => [p.id, p.default])),
    run: (values) => runSpec(spec, values),
  };
}
