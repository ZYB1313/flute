/**
 * 控制类模型：云台 PID、摩擦轮射速、小陀螺。逐行对应 backend/app/services/pbl/sim/models.py。
 */
import {
  clamp,
  HOOK_FAILED,
  MAX_STEPS,
  pyRound,
  settleMetrics,
  thin,
  type Series,
  type SimHooks, type SimMetrics,
  type SimModel,
} from "../core";

export interface StepTrace {
  response: Series;
  target: number;
  duration: number;
  /** 辅助层用（v4.0.0）：与 response.x 对齐的 P/I/D 三项、总输出与饱和上限。不参与判题。 */
  terms?: { p: number[]; i: number[]; d: number[]; u: number[]; uMax: number };
  failed?: boolean;
}

export const gimbalPid: SimModel<StepTrace> = {
  id: "gimbal_pid",
  defaults: {
    kp: 5,
    ki: 0,
    kd: 0,
    target_deg: 30,
    tau: 0.08,
    load: 20,
    u_max: 1500,
    duration: 1,
  },
  run(v, hooks?: SimHooks) {
    const law = hooks?.control_law;
    let failed = false;
    const dt = 0.0005;
    const steps = Math.min(MAX_STEPS, pyRound(v.duration / dt));
    const { kp, ki, kd, target_deg: target, tau, load, u_max: uMax } = v;
    let theta = 0;
    let omega = 0;
    let integ = 0;
    const trace: number[] = [];
    const tp: number[] = [];
    const ti: number[] = [];
    const td: number[] = [];
    const tu: number[] = [];
    for (let i = 0; i < steps; i++) {
      const err = target - theta;
      integ += err * dt;
      if (ki > 0) integ = clamp(integ, -uMax / ki, uMax / ki);
      let raw: number;
      if (!law) raw = kp * err + ki * integ - kd * omega;
      else {
        const out = law({ e: err, ie: integ, w: omega, kp, ki, kd });
        if (out === null) {
          failed = true;
          break;
        }
        raw = out[0];
      }
      const u = clamp(raw, -uMax, uMax);
      tp.push(kp * err);
      ti.push(ki * integ);
      td.push(-kd * omega);
      tu.push(u);
      omega += ((u - load - omega) / tau) * dt;
      theta += omega * dt;
      trace.push(theta);
    }
    if (failed || !trace.length) {
      return {
        metrics: { overshoot_pct: 0, settle_s: 0, steady_err_deg: 0, peak_deg: 0, [HOOK_FAILED]: 1 } as SimMetrics,
        trace: { response: { x: [], y: [] }, target, duration: steps * dt, failed: true },
      };
    }
    const [overshoot, settle, steady] = settleMetrics(trace, dt, target);
    let peak = -Infinity;
    for (const t of trace) if (t > peak) peak = t;
    const idx = thin(trace.map((_, i) => i), 300);
    return {
      metrics: { overshoot_pct: overshoot, settle_s: settle, steady_err_deg: steady, peak_deg: peak },
      trace: {
        response: { x: idx.map((i) => (i + 1) * dt), y: idx.map((i) => trace[i]) },
        target,
        duration: steps * dt,
        terms: {
          p: idx.map((i) => tp[i]),
          i: idx.map((i) => ti[i]),
          d: idx.map((i) => td[i]),
          u: idx.map((i) => tu[i]),
          uMax,
        },
      },
    };
  },
};

export interface FlywheelTrace {
  speed: Series;
  bullets: { t: number; v: number }[];
  setpoint: number;
  end: number;
}

export const flywheel: SimModel<FlywheelTrace> = {
  id: "flywheel",
  defaults: {
    setpoint: 22,
    kp: 0,
    ki: 0,
    tau: 0.05,
    friction: 1,
    drop: 2,
    u_max: 30,
    shots: 5,
    rate_hz: 10,
  },
  run(v) {
    const dt = 0.0005;
    const { setpoint, kp, ki, tau, friction, drop, u_max: uMax } = v;
    const shots = Math.max(1, Math.min(20, pyRound(v.shots)));
    const gap = 1 / Math.max(1, v.rate_hz);
    const first = 0.5;
    const end = first + (shots - 1) * gap + 0.3;
    const steps = Math.min(MAX_STEPS, pyRound(end / dt));
    let speed = setpoint - friction;
    let integ = 0;
    let fired = 0;
    const bullets: { t: number; v: number }[] = [];
    const curve: number[] = [];
    for (let i = 0; i < steps; i++) {
      const t = i * dt;
      if (fired < shots && t >= first + fired * gap - 1e-9) {
        bullets.push({ t, v: speed });
        speed -= drop;
        fired += 1;
      }
      const err = setpoint - speed;
      integ += err * dt;
      if (ki > 0) integ = clamp(integ, -uMax / ki, uMax / ki);
      const u = clamp(setpoint + kp * err + ki * integ, 0, uMax);
      speed += ((u - speed - friction) / tau) * dt;
      curve.push(speed);
    }
    const speeds = bullets.length ? bullets.map((b) => b.v) : [speed];
    let hi = -Infinity;
    let lo = Infinity;
    let total = 0;
    for (const s of speeds) {
      if (s > hi) hi = s;
      if (s < lo) lo = s;
      total += s;
    }
    const idx = thin(curve.map((_, i) => i), 400);
    return {
      metrics: { max_speed: hi, spread: hi - lo, mean_speed: total / speeds.length, min_speed: lo },
      trace: {
        speed: { x: idx.map((i) => i * dt), y: idx.map((i) => curve[i]) },
        bullets,
        setpoint,
        end: steps * dt,
      },
    };
  },
};

export interface SpinTrace {
  /** 抽稀后的时刻、底盘朝向、枪口在场地中的指向（度）。 */
  t: number[];
  chassis: number[];
  aim: number[];
  settle: number;
}

export const spinTop: SimModel<SpinTrace> = {
  id: "spin_top",
  defaults: {
    kp: 5,
    kff: 0,
    tau: 0.02,
    spin_base: 360,
    spin_amp: 120,
    spin_period: 0.8,
    gyro_delay_ms: 10,
    duration: 2,
    settle: 0.5,
  },
  run(v, hooks?: SimHooks) {
    const law = hooks?.control_law;
    const dt = 0.0005;
    const { kp, kff, tau, spin_base: base, spin_amp: amp, spin_period: period } = v;
    const lag = Math.max(0, pyRound(v.gyro_delay_ms / 1000 / dt));
    const steps = Math.min(MAX_STEPS, pyRound(v.duration / dt));
    const settle = v.settle;
    let psi = 0;
    let phi = 0;
    let rate = 0;
    const history: number[] = [];
    let worst = 0;
    let square = 0;
    let counted = 0;
    const ts: number[] = [];
    const chassis: number[] = [];
    const aims: number[] = [];
    for (let i = 0; i < steps; i++) {
      const t = i * dt;
      const omega = base + amp * Math.sin((2 * Math.PI * t) / period);
      history.push(omega);
      const measured = i >= lag ? history[i - lag] : history[0];
      const aim = psi + phi;
      let u: number;
      if (!law) u = kp * (0 - aim) - kff * measured;
      else {
        const out = law({ aim, w_meas: measured, kp, kff });
        if (out === null) {
          return {
            metrics: { max_err_deg: 0, rms_err_deg: 0, [HOOK_FAILED]: 1 } as SimMetrics,
            trace: { t: ts, chassis, aim: aims, settle },
          };
        }
        u = out[0];
      }
      rate += ((u - rate) / tau) * dt;
      psi += omega * dt;
      phi += rate * dt;
      if (t >= settle) {
        const err = Math.abs(psi + phi);
        worst = Math.max(worst, err);
        square += err * err;
        counted += 1;
      }
      if (i % 10 === 0) {
        ts.push(t);
        chassis.push(psi);
        aims.push(psi + phi);
      }
    }
    return {
      metrics: { max_err_deg: worst, rms_err_deg: counted ? Math.sqrt(square / counted) : 0 },
      trace: { t: ts, chassis, aim: aims, settle },
    };
  },
};
