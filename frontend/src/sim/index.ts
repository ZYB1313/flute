/**
 * 互动实验模型注册表（v3.9.0）。新工程场景：在 models/ 加一个模型并登记在这里，
 * 后端 backend/app/services/pbl/sim/models.py 加同名模型，再重跑 scripts/gen_sim_vectors.py。
 */
import type { HookFn, SimModel, SimValues } from "./core";
import { compileExpr, type Compiled } from "./expr";
import { formulaModel, type FormulaSpec } from "./formula";
import { armorRanging, ballistics, predictShot } from "./models/aiming";
import { mecanum, powerLimit } from "./models/chassis";
import { flywheel, gimbalPid, spinTop } from "./models/control";

export * from "./core";
export * from "./expr";
export * from "./formula";

export const SIM_MODELS: Record<string, SimModel<unknown>> = Object.fromEntries(
  [gimbalPid, flywheel, ballistics, armorRanging, predictShot, mecanum, powerLimit, spinTop].map(
    (m) => [m.id, m as SimModel<unknown>],
  ),
);

/** 默认值 → 作者写死的常量 → 学生此刻的参数（与服务器 values_for 同序）。 */
export function simValues(
  model: string,
  fixed: SimValues | undefined,
  chosen: SimValues,
): SimValues {
  const found = SIM_MODELS[model];
  return { ...(found?.defaults ?? {}), ...(fixed ?? {}), ...chosen };
}

/** 一步实验用的模型：已注册的，或内容里声明的公式模型（v4.0.0）。 */
export function modelFor(model: string | undefined, spec?: unknown): SimModel<unknown> | undefined {
  if (model === "formula" && spec) return formulaModel(spec as FormulaSpec) as SimModel<unknown>;
  return SIM_MODELS[model ?? ""];
}

/** 把学生写的几条式子编成一个钩子；有一条读不懂就返回 null 与错误。 */
export function hookFrom(
  texts: string[],
  allowed: string[],
): { hook: HookFn | null; error: string } {
  const fns: Compiled[] = [];
  for (const t of texts) {
    const { fn, error } = compileExpr(t, allowed);
    if (!fn) return { hook: null, error };
    fns.push(fn);
  }
  return {
    hook: (env) => {
      const out: number[] = [];
      for (const fn of fns) {
        const v = fn(env);
        if (v === null) return null;
        out.push(v);
      }
      return out;
    },
    error: "",
  };
}
export * from "./layers";
