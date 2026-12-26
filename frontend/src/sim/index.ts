/**
 * 互动实验模型注册表（v3.9.0）。新工程场景：在 models/ 加一个模型并登记在这里，
 * 后端 backend/app/services/pbl/sim/models.py 加同名模型，再重跑 scripts/gen_sim_vectors.py。
 */
import type { SimModel, SimValues } from "./core";
import { armorRanging, ballistics, predictShot } from "./models/aiming";
import { mecanum, powerLimit } from "./models/chassis";
import { flywheel, gimbalPid, spinTop } from "./models/control";

export * from "./core";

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
