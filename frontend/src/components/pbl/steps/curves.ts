/** v4.0.0 先猜再验的曲线：从浏览器预览模型里取出要观察的那条时间曲线。 */
import { modelFor, type FormulaTrace, type SimValues } from "@/sim";
import type { StepTrace } from "@/sim/models/control";

export interface Curve {
  x: number[];
  y: number[];
}

export function curveOf(model: string, spec: unknown, values: SimValues, observe: string): Curve | null {
  const sim = modelFor(model, spec);
  if (!sim) return null;
  const full = { ...sim.defaults, ...values };
  const trace = sim.run(full).trace;
  if (model === "formula") {
    const t = trace as FormulaTrace;
    return { x: t.t, y: t.outputs[observe] ?? [] };
  }
  if (model === "gimbal_pid") return (trace as StepTrace).response;
  return null;
}

/** 线性插值取 x 处的值（两端外取端点）。 */
export function sampleAt(curve: Curve, x: number): number {
  const { x: xs, y: ys } = curve;
  if (!xs.length) return 0;
  if (x <= xs[0]) return ys[0];
  if (x >= xs[xs.length - 1]) return ys[ys.length - 1];
  let k = 1;
  while (k < xs.length && xs[k] < x) k++;
  const f = (x - xs[k - 1]) / (xs[k] - xs[k - 1] || 1);
  return ys[k - 1] + f * (ys[k] - ys[k - 1]);
}
