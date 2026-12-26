/**
 * 底盘类模型：麦克纳姆轮运动学、功率限制。逐行对应 backend/app/services/pbl/sim/models.py。
 */
import { clamp, degrees, MAX_STEPS, pyRound, thin, type SimModel, HOOK_FAILED, type SimHooks, type SimMetrics } from "../core";

export interface MecanumTrace {
  /** [x, y, heading(rad)] 抽稀后的轨迹。 */
  path: [number, number, number][];
  body: { vx: number; vy: number; wz: number };
  target: [number, number];
}

export const mecanum: SimModel<MecanumTrace> = {
  id: "mecanum",
  defaults: {
    w1: 0,
    w2: 0,
    w3: 0,
    w4: 0,
    radius: 0.076,
    lx: 0.2,
    ly: 0.2,
    duration: 2,
    target_x: 1,
    target_y: 0,
    target_heading: 0,
    cmd_vx: 0,
    cmd_vy: 0,
    cmd_wz: 0,
  },
  run(v, hooks?: SimHooks) {
    const dt = 0.01;
    const rpm = (2 * Math.PI) / 60;
    let w1 = v.w1 * rpm;
    let w2 = v.w2 * rpm;
    let w3 = v.w3 * rpm;
    let w4 = v.w4 * rpm;
    const r = v.radius;
    const half = v.lx + v.ly;
    const wheels = hooks?.wheel_speeds;
    if (wheels) {
      const out = wheels({ vx: v.cmd_vx, vy: v.cmd_vy, wz: v.cmd_wz, r, L: half });
      if (out === null || out.length !== 4) {
        return {
          metrics: { pos_err_m: 0, heading_err_deg: 0, end_x: 0, end_y: 0, [HOOK_FAILED]: 1 } as SimMetrics,
          trace: { path: [[0, 0, 0]], body: { vx: 0, vy: 0, wz: 0 }, target: [v.target_x, v.target_y] },
        };
      }
      const lim = 400 * rpm;
      [w1, w2, w3, w4] = out.map((w) => clamp(w, -lim, lim));
    }
    const vx = (r / 4) * (w1 + w2 + w3 + w4);
    const vy = (r / 4) * (-w1 + w2 + w3 - w4);
    const wz = (r / (4 * half)) * (-w1 + w2 - w3 + w4);
    const steps = Math.min(MAX_STEPS, pyRound(v.duration / dt));
    let x = 0;
    let y = 0;
    let heading = 0;
    const path: [number, number, number][] = [[0, 0, 0]];
    for (let i = 0; i < steps; i++) {
      const c = Math.cos(heading);
      const s = Math.sin(heading);
      x += (vx * c - vy * s) * dt;
      y += (vx * s + vy * c) * dt;
      heading += wz * dt;
      path.push([x, y, heading]);
    }
    let gap = degrees(heading) - v.target_heading;
    gap = gap + 180 - Math.floor((gap + 180) / 360) * 360 - 180;
    return {
      metrics: {
        pos_err_m: Math.sqrt((x - v.target_x) ** 2 + (y - v.target_y) ** 2),
        heading_err_deg: Math.abs(gap),
        end_x: x,
        end_y: y,
      },
      trace: { path: thin(path, 200), body: { vx, vy, wz }, target: [v.target_x, v.target_y] },
    };
  },
};

export interface PowerTrace {
  t: number[];
  speed: number[];
  power: number[];
  buffer: number[];
  x: number[];
  limit: number;
  cap: number;
  distance: number;
}

export const powerLimit: SimModel<PowerTrace> = {
  id: "power_limit",
  defaults: {
    a_max: 1,
    v_max: 1,
    distance: 3,
    mass: 20,
    c_roll: 8,
    b_visc: 4,
    eff: 0.8,
    p_static: 10,
    p_limit: 80,
    buffer: 60,
  },
  run(v) {
    const dt = 0.001;
    const { a_max: aMax, v_max: vMax, distance: goal, mass } = v;
    const { c_roll: roll, b_visc: visc, eff, p_static: pStatic, p_limit: pLimit, buffer: cap } = v;
    let x = 0;
    let speed = 0;
    let buffer = cap;
    let low = cap;
    let peak = pStatic;
    let braking = false;
    let t = 0;
    const trace: PowerTrace = {
      t: [],
      speed: [],
      power: [],
      buffer: [],
      x: [],
      limit: pLimit,
      cap,
      distance: goal,
    };
    for (let i = 0; i < MAX_STEPS; i++) {
      if (!braking && goal - x <= (speed * speed) / (2 * aMax)) braking = true;
      let acc: number;
      if (braking) acc = -aMax;
      else if (speed < vMax) acc = Math.min(aMax, (vMax - speed) / dt);
      else acc = 0;
      const force = mass * acc + roll + visc * speed;
      const power = pStatic + Math.max(0, force * speed) / eff;
      peak = Math.max(peak, power);
      if (power > pLimit) buffer -= (power - pLimit) * dt;
      else buffer = Math.min(cap, buffer + (pLimit - power) * dt);
      low = Math.min(low, buffer);
      speed = Math.max(0, speed + acc * dt);
      x += speed * dt;
      t += dt;
      if (i % 10 === 0) {
        trace.t.push(t);
        trace.speed.push(speed);
        trace.power.push(power);
        trace.buffer.push(buffer);
        trace.x.push(x);
      }
      if (braking && speed <= 0) break;
    }
    trace.t.push(t);
    trace.speed.push(speed);
    trace.power.push(pStatic);
    trace.buffer.push(buffer);
    trace.x.push(x);
    return { metrics: { time_s: t, min_buffer_j: low, peak_power_w: peak, end_x: x }, trace };
  },
};
