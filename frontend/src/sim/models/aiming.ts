/**
 * 瞄准类模型：弹道补偿、装甲板测距、预测射击。逐行对应 backend/app/services/pbl/sim/models.py。
 */
import { Lcg, MAX_STEPS, pyRound, radians, thin, type SimModel, HOOK_FAILED, type SimHooks, type SimMetrics } from "../core";

export interface BallisticsTrace {
  path: [number, number][];
  hitY: number;
  reached: boolean;
}

export const ballistics: SimModel<BallisticsTrace> = {
  id: "ballistics",
  defaults: { pitch_deg: 0, v0: 25, distance: 6, target_h: 0, k_drag: 0.02, g: 9.8 },
  run(v) {
    const dt = 0.0005;
    const angle = radians(v.pitch_deg);
    const { k_drag: k, g, distance: goalX, target_h: goalY } = v;
    let vx = v.v0 * Math.cos(angle);
    let vy = v.v0 * Math.sin(angle);
    let x = 0;
    let y = 0;
    let t = 0;
    let hitY = 0;
    let hitT = 0;
    let reached = 0;
    const path: [number, number][] = [[0, 0]];
    for (let i = 0; i < MAX_STEPS; i++) {
      const speed = Math.sqrt(vx * vx + vy * vy);
      vx += -k * speed * vx * dt;
      vy += (-g - k * speed * vy) * dt;
      const nx = x + vx * dt;
      const ny = y + vy * dt;
      if (nx >= goalX) {
        const frac = nx > x ? (goalX - x) / (nx - x) : 0;
        hitY = y + frac * (ny - y);
        hitT = t + frac * dt;
        reached = 1;
        path.push([goalX, hitY]);
        break;
      }
      x = nx;
      y = ny;
      t += dt;
      if (i % 8 === 0) path.push([x, y]);
      if (vx <= 1e-6) break;
    }
    const miss = reached ? (hitY - goalY) * 100 : -999;
    return {
      metrics: { miss_cm: miss, abs_miss_cm: Math.abs(miss), flight_s: hitT, reached },
      trace: { path: thin(path, 300), hitY, reached: reached === 1 },
    };
  },
};

export interface RangingTrace {
  /** 灯条在画面中的真实上下边缘（像素）。 */
  barTop: number;
  barBottom: number;
}

export const armorRanging: SimModel<RangingTrace> = {
  id: "armor_ranging",
  defaults: {
    top_px: 200,
    bottom_px: 280,
    focal_px: 1000,
    plate_h: 0.125,
    true_dist: 3.5,
    center_y: 233,
  },
  run(v) {
    const { focal_px: focal, plate_h: plate, true_dist: trueD } = v;
    const measured = v.bottom_px - v.top_px;
    const estimate = measured > 0.5 ? (focal * plate) / measured : 0;
    const error = estimate > 0 ? (Math.abs(estimate - trueD) / trueD) * 100 : 100;
    const truePx = (focal * plate) / trueD;
    return {
      metrics: {
        est_dist_m: estimate,
        err_pct: Math.min(error, 100),
        pixel_h: Math.max(0, measured),
        true_pixel_h: truePx,
      },
      trace: { barTop: v.center_y - truePx / 2, barBottom: v.center_y + truePx / 2 },
    };
  },
};

export function strafe(t: number, amp: number, speed: number): number {
  const period = (4 * amp) / speed;
  const s = t - Math.floor(t / period) * period;
  const quarter = period / 4;
  if (s < quarter) return speed * s;
  if (s < 3 * quarter) return amp - speed * (s - quarter);
  return -amp + speed * (s - 3 * quarter);
}

export interface PredictShot {
  t: number;
  aim: number;
  truth: number;
  hit: boolean;
}

export interface PredictTrace {
  t: number[];
  truth: number[];
  measured: number[];
  estimate: number[];
  velocity: number[];
  shots: PredictShot[];
  delay: number;
  halfW: number;
  amp: number;
  speed: number;
}

export const predictShot: SimModel<PredictTrace> = {
  id: "predict_shot",
  defaults: {
    lead_ms: 0,
    alpha: 1,
    beta: 0,
    amp: 0.6,
    speed: 1.5,
    noise: 0.03,
    delay_ms: 250,
    half_w: 0.0675,
    seed: 7,
  },
  run(v, hooks?: SimHooks) {
    const aimFn = hooks?.aim;
    const dt = 0.01;
    const { amp, speed, noise, alpha, beta } = v;
    const lead = v.lead_ms / 1000;
    const delay = v.delay_ms / 1000;
    const half = v.half_w;
    const shots = 10;
    const fireAt: number[] = [];
    for (let k = 0; k < shots; k++) fireAt.push(pyRound((1.2 + 0.43 * k) / dt));
    const last = fireAt[shots - 1];
    const rng = new Lcg(pyRound(v.seed));
    let xEst = strafe(0, amp, speed) + noise * rng.gauss();
    let vEst = 0;
    let hits = 0;
    let totalErr = 0;
    let shot = 0;
    const trace: PredictTrace = {
      t: [],
      truth: [],
      measured: [],
      estimate: [],
      velocity: [],
      shots: [],
      delay,
      halfW: half,
      amp,
      speed,
    };
    for (let n = 1; n <= last; n++) {
      const truthNow = strafe(n * dt, amp, speed);
      const z = truthNow + noise * rng.gauss();
      const pred = xEst + vEst * dt;
      const resid = z - pred;
      xEst = pred + alpha * resid;
      vEst = vEst + (beta / dt) * resid;
      if (n % 2 === 0) {
        trace.t.push(n * dt);
        trace.truth.push(truthNow);
        trace.measured.push(z);
        trace.estimate.push(xEst);
        trace.velocity.push(vEst);
      }
      while (shot < shots && fireAt[shot] === n) {
        let aim: number;
        if (!aimFn) aim = xEst + vEst * lead;
        else {
          const out = aimFn({ x_est: xEst, v_est: vEst, lead });
          if (out === null) return { metrics: { hits: 0, mean_err_cm: 0, [HOOK_FAILED]: 1 } as SimMetrics, trace };
          aim = out[0];
        }
        const truth = strafe(n * dt + delay, amp, speed);
        const err = Math.abs(aim - truth);
        totalErr += err;
        const hit = err <= half;
        if (hit) hits += 1;
        trace.shots.push({ t: n * dt, aim, truth, hit });
        shot += 1;
      }
    }
    return { metrics: { hits, mean_err_cm: (totalErr / shots) * 100 }, trace };
  },
};
