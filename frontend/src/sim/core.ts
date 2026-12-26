/**
 * 互动实验（v3.9.0）的公共部分：浏览器里的实时预览。
 *
 * 服务器上的 Python 模型（backend/app/services/pbl/sim）才是判题裁决；这里逐行对应它，
 * 只用来让学生拖动滑块时立刻看到结果。两边由共享测试向量核对
 * （scripts/gen_sim_vectors.py → src/sim/__fixtures__/sim_vectors.json）。
 */

export type SimValues = Record<string, number>;
export type SimMetrics = Record<string, number>;

/** 一条时间曲线：x 与 y 等长。 */
export interface Series {
  x: number[];
  y: number[];
}

export interface SimResult<T = unknown> {
  metrics: SimMetrics;
  /** 画面用的过程数据，形状由各模型决定；不参与判题。 */
  trace: T;
}

/** 公式钩子的实现：读环境变量，返回各输出；算不出来返回 null（v4.0.0）。 */
export type HookFn = (env: Record<string, number>) => number[] | null;
export type SimHooks = Record<string, HookFn>;
/** 带钩子的运行算不出来时，指标里放这个键 = 1。 */
export const HOOK_FAILED = "_hook_failed";

export interface SimModel<T = unknown> {
  id: string;
  /** 与 Python 模型的默认值逐项一致（vitest 核对）。 */
  defaults: SimValues;
  run: (values: SimValues, hooks?: SimHooks) => SimResult<T>;
}

/** 积分步数上限，与 Python 的 MAX_STEPS 一致。 */
export const MAX_STEPS = 20_000;

export function clamp(value: number, low: number, high: number): number {
  return value < low ? low : value > high ? high : value;
}

/**
 * Python 的 round()：恰好在 .5 上时取偶数。步数、发射时刻都经过它，
 * 用 Math.round 会在极少数输入上与服务器差一步。
 */
export function pyRound(x: number): number {
  if (Math.abs(x % 1) === 0.5) return 2 * Math.round(x / 2);
  return Math.round(x);
}

export const radians = (deg: number): number => deg * (Math.PI / 180);
export const degrees = (rad: number): number => rad * (180 / Math.PI);

/** 与 Python core.Lcg 位级一致的 32 位线性同余 + Box-Muller。 */
export class Lcg {
  state: number;

  constructor(seed: number) {
    this.state = seed >>> 0;
  }

  uniform(): number {
    this.state = (Math.imul(1664525, this.state) + 1013904223) >>> 0;
    return (this.state + 0.5) / 4294967296;
  }

  gauss(): number {
    const u1 = this.uniform();
    const u2 = this.uniform();
    return Math.sqrt(-2 * Math.log(u1)) * Math.cos(2 * Math.PI * u2);
  }
}

/** 抽稀：最多留 `limit` 个点给画面，判题不用它。 */
export function thin<T>(items: T[], limit = 400): T[] {
  if (items.length <= limit) return items;
  const stride = Math.ceil(items.length / limit);
  const out = items.filter((_, i) => i % stride === 0);
  if (out[out.length - 1] !== items[items.length - 1]) out.push(items[items.length - 1]);
  return out;
}

/** 阶跃响应的超调、±2% 调节时间与稳态误差（Python _settle_metrics）。 */
export function settleMetrics(trace: number[], dt: number, target: number): [number, number, number] {
  const n = trace.length;
  const tail = Math.max(1, Math.floor(n / 20));
  let total = 0;
  for (let i = n - tail; i < n; i++) total += trace[i];
  const final = total / tail;
  let peak = -Infinity;
  for (const v of trace) if (v > peak) peak = v;
  const scale = Math.abs(final) > 1e-9 ? Math.abs(final) : 1;
  const overshoot = final > 0 ? Math.max(0, ((peak - final) / scale) * 100) : 0;
  const band = 0.02 * Math.abs(target);
  let settle = 0;
  for (let i = n - 1; i >= 0; i--) {
    if (Math.abs(trace[i] - final) > band) {
      settle = (i + 1) * dt;
      break;
    }
  }
  return [overshoot, settle, Math.abs(target - final)];
}

export type GoalOp = "<=" | ">=" | "<" | ">";

/** 与服务器 goal_met 相同的比较（含极小的浮点余量）。 */
export function goalMet(op: GoalOp, value: number, target: number): boolean {
  const slack = 1e-9 * Math.max(1, Math.abs(target));
  if (op === "<=") return value <= target + slack;
  if (op === ">=") return value >= target - slack;
  if (op === "<") return value < target;
  return value > target;
}
