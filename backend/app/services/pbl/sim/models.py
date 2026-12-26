"""The first eight simulation models: robot-competition lessons (v3.9.0).

每个模型的物理都是教学级简化，参数是**示意值**，不代表任何赛事的官方数字。前端
``frontend/src/sim/models/*.ts`` 逐行对应本文件；改公式必须两边一起改，并重新生成
共享测试向量（``scripts/gen_sim_vectors.py``）。
"""

from __future__ import annotations

import math
from typing import Final

from app.services.pbl.sim.core import (
    HOOK_FAILED,
    MAX_STEPS,
    Hook,
    HookFn,
    Input,
    Lcg,
    Metric,
    SimModel,
    clamp,
)

__all__ = ["MODELS", "gimbal_response"]

_TAU: Final[float] = 2.0 * math.pi


def _settle_metrics(
    trace: list[float], dt: float, target: float
) -> tuple[float, float, float]:
    """Overshoot %, 2 % settling time and steady error of a step response.

    「最终值」取最后 5% 样本的平均：带稳态误差的响应也有明确的超调与调节时间。
    """
    n = len(trace)
    tail = max(1, n // 20)
    final = sum(trace[n - tail :]) / tail
    peak = max(trace)
    scale = abs(final) if abs(final) > 1e-9 else 1.0
    overshoot = max(0.0, (peak - final) / scale * 100.0) if final > 0 else 0.0
    band = 0.02 * abs(target)
    settle = 0.0
    for i in range(n - 1, -1, -1):
        if abs(trace[i] - final) > band:
            settle = (i + 1) * dt
            break
    return overshoot, settle, abs(target - final)


# ---------------------------------------------------------------------------
# 1. 云台 PID
# ---------------------------------------------------------------------------


def _gimbal_pid(v: dict[str, float], hooks: dict[str, HookFn] | None = None) -> dict[str, float]:
    law = (hooks or {}).get("control_law")
    failed = False
    dt = 0.0005
    steps = min(MAX_STEPS, round(v["duration"] / dt))
    kp, ki, kd = v["kp"], v["ki"], v["kd"]
    target, tau, load, u_max = v["target_deg"], v["tau"], v["load"], v["u_max"]
    theta = 0.0
    omega = 0.0
    integ = 0.0
    trace: list[float] = []
    for _ in range(steps):
        err = target - theta
        integ += err * dt
        if ki > 0:
            integ = clamp(integ, -u_max / ki, u_max / ki)
        if law is None:
            raw = kp * err + ki * integ - kd * omega
        else:
            out = law({"e": err, "ie": integ, "w": omega, "kp": kp, "ki": ki, "kd": kd})
            if out is None:
                failed = True
                break
            raw = out[0]
        u = clamp(raw, -u_max, u_max)
        omega += (u - load - omega) / tau * dt
        theta += omega * dt
        trace.append(theta)
    if failed or not trace:
        return {"overshoot_pct": 0.0, "settle_s": 0.0, "steady_err_deg": 0.0, "peak_deg": 0.0,
                HOOK_FAILED: 1.0}
    overshoot, settle, steady = _settle_metrics(trace, dt, target)
    return {
        "overshoot_pct": overshoot,
        "settle_s": settle,
        "steady_err_deg": steady,
        "peak_deg": max(trace),
    }


def gimbal_response(v: dict[str, float]) -> tuple[list[float], list[float]]:
    """The gimbal step response as (times, angles), for curve predictions (v4.0.0).

    与 :func:`_gimbal_pid` 同一段积分；只给「先猜再验」的画曲线模式打分用。
    """
    dt = 0.0005
    steps = min(MAX_STEPS, round(v["duration"] / dt))
    kp, ki, kd = v["kp"], v["ki"], v["kd"]
    target, tau, load, u_max = v["target_deg"], v["tau"], v["load"], v["u_max"]
    theta = omega = integ = 0.0
    ts: list[float] = []
    ys: list[float] = []
    for i in range(steps):
        err = target - theta
        integ += err * dt
        if ki > 0:
            integ = clamp(integ, -u_max / ki, u_max / ki)
        u = clamp(kp * err + ki * integ - kd * omega, -u_max, u_max)
        omega += (u - load - omega) / tau * dt
        theta += omega * dt
        ts.append((i + 1) * dt)
        ys.append(theta)
    return ts, ys


GIMBAL_PID = SimModel(
    id="gimbal_pid",
    title="云台偏航 PID：电机一阶滞后 + 恒定负载 + 输出饱和",
    inputs=(
        Input("kp", "比例 Kp", "", 5.0, 0.0, 120.0),
        Input("ki", "积分 Ki", "", 0.0, 0.0, 120.0),
        Input("kd", "微分 Kd", "", 0.0, 0.0, 10.0),
        Input("target_deg", "目标角度", "°", 30.0, 1.0, 180.0),
        Input("tau", "电机响应时间常数", "s", 0.08, 0.01, 0.5),
        Input("load", "恒定负载（线缆拖拽等）", "°/s", 20.0, 0.0, 300.0),
        Input("u_max", "输出上限", "°/s", 1500.0, 100.0, 6000.0),
        Input("duration", "观察时长", "s", 1.0, 0.3, 4.0),
    ),
    metrics=(
        Metric("overshoot_pct", "超调", "%"),
        Metric("settle_s", "调节时间（±2%）", "s"),
        Metric("steady_err_deg", "稳态误差", "°"),
        Metric("peak_deg", "最大角度", "°"),
    ),
    run=_gimbal_pid,
    hooks=(
        Hook(
            "control_law",
            "控制律 u",
            ("e", "ie", "w", "kp", "ki", "kd"),
            ("u",),
            ("误差 e（°）", "误差积分 ie", "角速度 w（°/s）", "Kp", "Ki", "Kd"),
        ),
    ),
    run_hooked=_gimbal_pid,
)


# ---------------------------------------------------------------------------
# 2. 摩擦轮射速
# ---------------------------------------------------------------------------


def _flywheel(v: dict[str, float]) -> dict[str, float]:
    dt = 0.0005
    setpoint, kp, ki = v["setpoint"], v["kp"], v["ki"]
    tau, friction, drop, u_max = v["tau"], v["friction"], v["drop"], v["u_max"]
    shots = max(1, min(20, round(v["shots"])))
    gap = 1.0 / max(1.0, v["rate_hz"])
    first = 0.5
    end = first + (shots - 1) * gap + 0.3
    steps = min(MAX_STEPS, round(end / dt))
    speed = setpoint - friction
    integ = 0.0
    fired = 0
    bullets: list[float] = []
    for i in range(steps):
        t = i * dt
        if fired < shots and t >= first + fired * gap - 1e-9:
            bullets.append(speed)
            speed -= drop
            fired += 1
        err = setpoint - speed
        integ += err * dt
        if ki > 0:
            integ = clamp(integ, -u_max / ki, u_max / ki)
        u = clamp(setpoint + kp * err + ki * integ, 0.0, u_max)
        speed += (u - speed - friction) / tau * dt
    if not bullets:
        bullets = [speed]
    return {
        "max_speed": max(bullets),
        "spread": max(bullets) - min(bullets),
        "mean_speed": sum(bullets) / len(bullets),
        "min_speed": min(bullets),
    }


FLYWHEEL = SimModel(
    id="flywheel",
    title="摩擦轮转速 PI 控制：每发弹丸带走一截转速",
    inputs=(
        Input("setpoint", "目标弹速", "m/s", 22.0, 10.0, 30.0),
        Input("kp", "比例 Kp", "", 0.0, 0.0, 30.0),
        Input("ki", "积分 Ki", "", 0.0, 0.0, 200.0),
        Input("tau", "摩擦轮响应时间常数", "s", 0.05, 0.005, 0.5),
        Input("friction", "摩擦损耗", "m/s", 1.0, 0.0, 5.0),
        Input("drop", "每发带走的速度", "m/s", 2.0, 0.0, 6.0),
        Input("u_max", "电机输出上限", "m/s", 30.0, 10.0, 40.0),
        Input("shots", "连发数", "发", 5.0, 1.0, 20.0),
        Input("rate_hz", "射频", "Hz", 10.0, 1.0, 30.0),
    ),
    metrics=(
        Metric("max_speed", "最高弹速", "m/s"),
        Metric("spread", "弹速极差", "m/s"),
        Metric("mean_speed", "平均弹速", "m/s"),
        Metric("min_speed", "最低弹速", "m/s"),
    ),
    run=_flywheel,
)


# ---------------------------------------------------------------------------
# 3. 弹道补偿
# ---------------------------------------------------------------------------


def _ballistics(v: dict[str, float]) -> dict[str, float]:
    dt = 0.0005
    angle = math.radians(v["pitch_deg"])
    k, g, goal_x, goal_y = v["k_drag"], v["g"], v["distance"], v["target_h"]
    vx = v["v0"] * math.cos(angle)
    vy = v["v0"] * math.sin(angle)
    x = 0.0
    y = 0.0
    t = 0.0
    hit_y = 0.0
    hit_t = 0.0
    reached = 0.0
    for _ in range(MAX_STEPS):
        speed = math.sqrt(vx * vx + vy * vy)
        vx += -k * speed * vx * dt
        vy += (-g - k * speed * vy) * dt
        nx = x + vx * dt
        ny = y + vy * dt
        if nx >= goal_x:
            frac = (goal_x - x) / (nx - x) if nx > x else 0.0
            hit_y = y + frac * (ny - y)
            hit_t = t + frac * dt
            reached = 1.0
            break
        x, y, t = nx, ny, t + dt
        if vx <= 1e-6:
            break
    miss = (hit_y - goal_y) * 100.0 if reached else -999.0
    return {
        "miss_cm": miss,
        "abs_miss_cm": abs(miss),
        "flight_s": hit_t,
        "reached": reached,
    }


BALLISTICS = SimModel(
    id="ballistics",
    title="带二次空气阻力的抛体运动",
    inputs=(
        Input("pitch_deg", "抬枪角度", "°", 0.0, -10.0, 30.0),
        Input("v0", "出膛速度", "m/s", 25.0, 5.0, 40.0),
        Input("distance", "目标水平距离", "m", 6.0, 0.5, 15.0),
        Input("target_h", "目标比枪口高", "m", 0.0, -2.0, 3.0),
        Input("k_drag", "阻力系数 k", "1/m", 0.02, 0.0, 0.2),
        Input("g", "重力加速度", "m/s²", 9.8, 9.7, 9.9),
    ),
    metrics=(
        Metric("miss_cm", "落点偏差（正=偏高）", "cm"),
        Metric("abs_miss_cm", "落点偏差绝对值", "cm"),
        Metric("flight_s", "飞行时间", "s"),
        Metric("reached", "能否飞到目标", ""),
    ),
    run=_ballistics,
)


# ---------------------------------------------------------------------------
# 4. 装甲板测距
# ---------------------------------------------------------------------------


def _armor_ranging(v: dict[str, float]) -> dict[str, float]:
    focal, plate, true_d = v["focal_px"], v["plate_h"], v["true_dist"]
    measured = v["bottom_px"] - v["top_px"]
    estimate = focal * plate / measured if measured > 0.5 else 0.0
    error = abs(estimate - true_d) / true_d * 100.0 if estimate > 0 else 100.0
    return {
        "est_dist_m": estimate,
        "err_pct": min(error, 100.0),
        "pixel_h": max(0.0, measured),
        "true_pixel_h": focal * plate / true_d,
    }


ARMOR_RANGING = SimModel(
    id="armor_ranging",
    title="小孔成像单目测距：像素高度 → 距离",
    inputs=(
        Input("top_px", "上边缘位置", "px", 200.0, 0.0, 480.0),
        Input("bottom_px", "下边缘位置", "px", 280.0, 0.0, 480.0),
        Input("focal_px", "镜头焦距", "px", 1000.0, 300.0, 3000.0),
        Input("plate_h", "灯条实际高度（示意值）", "m", 0.125, 0.02, 0.5),
        Input("true_dist", "真实距离", "m", 3.5, 0.5, 15.0),
        Input("center_y", "灯条中心在画面中的高度", "px", 233.0, 60.0, 420.0),
    ),
    metrics=(
        Metric("est_dist_m", "测出的距离", "m"),
        Metric("err_pct", "测距误差", "%"),
        Metric("pixel_h", "量出的像素高度", "px"),
        Metric("true_pixel_h", "灯条真实像素高度", "px"),
    ),
    run=_armor_ranging,
)


# ---------------------------------------------------------------------------
# 5. 预测射击
# ---------------------------------------------------------------------------


def _strafe(t: float, amp: float, speed: float) -> float:
    """Triangle-wave strafing: starts at 0 moving +x, reverses at ±amp."""
    period = 4.0 * amp / speed
    s = t - math.floor(t / period) * period
    quarter = period / 4.0
    if s < quarter:
        return speed * s
    if s < 3.0 * quarter:
        return amp - speed * (s - quarter)
    return -amp + speed * (s - 3.0 * quarter)


def _predict_shot(v: dict[str, float], hooks: dict[str, HookFn] | None = None) -> dict[str, float]:
    aim_fn = (hooks or {}).get("aim")
    dt = 0.01
    amp, speed, noise = v["amp"], v["speed"], v["noise"]
    alpha, beta = v["alpha"], v["beta"]
    lead = v["lead_ms"] / 1000.0
    delay = v["delay_ms"] / 1000.0
    half = v["half_w"]
    shots = 10
    fire_at = [round((1.2 + 0.43 * k) / dt) for k in range(shots)]
    last = fire_at[-1]
    rng = Lcg(round(v["seed"]))
    x_est = _strafe(0.0, amp, speed) + noise * rng.gauss()
    v_est = 0.0
    hits = 0
    total_err = 0.0
    shot = 0
    for n in range(1, last + 1):
        z = _strafe(n * dt, amp, speed) + noise * rng.gauss()
        pred = x_est + v_est * dt
        resid = z - pred
        x_est = pred + alpha * resid
        v_est = v_est + beta / dt * resid
        while shot < shots and fire_at[shot] == n:
            if aim_fn is None:
                aim = x_est + v_est * lead
            else:
                out = aim_fn({"x_est": x_est, "v_est": v_est, "lead": lead})
                if out is None:
                    return {"hits": 0.0, "mean_err_cm": 0.0, HOOK_FAILED: 1.0}
                aim = out[0]
            truth = _strafe(n * dt + delay, amp, speed)
            err = abs(aim - truth)
            total_err += err
            if err <= half:
                hits += 1
            shot += 1
    return {"hits": float(hits), "mean_err_cm": total_err / shots * 100.0}


PREDICT_SHOT = SimModel(
    id="predict_shot",
    title="横移目标预测：带噪声观测 + α-β 滤波 + 提前量",
    inputs=(
        Input("lead_ms", "提前量", "ms", 0.0, 0.0, 600.0),
        Input("alpha", "位置修正 α", "", 1.0, 0.01, 1.0),
        Input("beta", "速度修正 β", "", 0.0, 0.0, 1.0),
        Input("amp", "横移幅度", "m", 0.6, 0.1, 2.0),
        Input("speed", "横移速度", "m/s", 1.5, 0.2, 4.0),
        Input("noise", "观测噪声（标准差）", "m", 0.03, 0.0, 0.2),
        Input("delay_ms", "飞行时间 + 系统延迟", "ms", 250.0, 0.0, 800.0),
        Input("half_w", "装甲板半宽", "m", 0.0675, 0.02, 0.2),
        Input("seed", "噪声种子", "", 7.0, 0.0, 1000.0),
    ),
    metrics=(
        Metric("hits", "10 发命中", "发"),
        Metric("mean_err_cm", "平均偏差", "cm"),
    ),
    run=_predict_shot,
    hooks=(
        Hook(
            "aim",
            "瞄准点",
            ("x_est", "v_est", "lead"),
            ("aim",),
            ("估计位置 x_est（m）", "估计速度 v_est（m/s）", "提前量 lead（s）"),
        ),
    ),
    run_hooked=_predict_shot,
)


# ---------------------------------------------------------------------------
# 6. 麦克纳姆轮底盘
# ---------------------------------------------------------------------------


def _mecanum(v: dict[str, float], hooks: dict[str, HookFn] | None = None) -> dict[str, float]:
    dt = 0.01
    rpm = _TAU / 60.0
    w1, w2, w3, w4 = v["w1"] * rpm, v["w2"] * rpm, v["w3"] * rpm, v["w4"] * rpm
    r, half = v["radius"], v["lx"] + v["ly"]
    wheels = (hooks or {}).get("wheel_speeds")
    if wheels is not None:
        env = {"vx": v["cmd_vx"], "vy": v["cmd_vy"], "wz": v["cmd_wz"], "r": r, "L": half}
        out = wheels(env)
        if out is None or len(out) != 4:
            return {"pos_err_m": 0.0, "heading_err_deg": 0.0, "end_x": 0.0, "end_y": 0.0,
                    HOOK_FAILED: 1.0}
        # 学生式子给的是轮子角速度（rad/s），超出电机能力时按 ±400 rpm 截断。
        lim = 400.0 * rpm
        w1, w2, w3, w4 = (clamp(w, -lim, lim) for w in out)
    vx = r / 4.0 * (w1 + w2 + w3 + w4)
    vy = r / 4.0 * (-w1 + w2 + w3 - w4)
    wz = r / (4.0 * half) * (-w1 + w2 - w3 + w4)
    steps = min(MAX_STEPS, round(v["duration"] / dt))
    x = 0.0
    y = 0.0
    heading = 0.0
    for _ in range(steps):
        c, s = math.cos(heading), math.sin(heading)
        x += (vx * c - vy * s) * dt
        y += (vx * s + vy * c) * dt
        heading += wz * dt
    gap = math.degrees(heading) - v["target_heading"]
    gap = (gap + 180.0) - math.floor((gap + 180.0) / 360.0) * 360.0 - 180.0
    return {
        "pos_err_m": math.sqrt((x - v["target_x"]) ** 2 + (y - v["target_y"]) ** 2),
        "heading_err_deg": abs(gap),
        "end_x": x,
        "end_y": y,
    }


MECANUM = SimModel(
    id="mecanum",
    title="麦克纳姆轮底盘正运动学（X 型布置）",
    inputs=(
        Input("w1", "左前轮", "rpm", 0.0, -400.0, 400.0),
        Input("w2", "右前轮", "rpm", 0.0, -400.0, 400.0),
        Input("w3", "左后轮", "rpm", 0.0, -400.0, 400.0),
        Input("w4", "右后轮", "rpm", 0.0, -400.0, 400.0),
        Input("radius", "轮子半径", "m", 0.076, 0.03, 0.2),
        Input("lx", "轮心到中心的前后距离", "m", 0.2, 0.05, 0.5),
        Input("ly", "轮心到中心的左右距离", "m", 0.2, 0.05, 0.5),
        Input("duration", "运行时间", "s", 2.0, 0.5, 6.0),
        Input("target_x", "目标点 x（前）", "m", 1.0, -5.0, 5.0),
        Input("target_y", "目标点 y（左）", "m", 0.0, -5.0, 5.0),
        Input("target_heading", "目标朝向", "°", 0.0, -180.0, 180.0),
        Input("cmd_vx", "期望前进速度（写公式时用）", "m/s", 0.0, -3.0, 3.0),
        Input("cmd_vy", "期望左移速度（写公式时用）", "m/s", 0.0, -3.0, 3.0),
        Input("cmd_wz", "期望自转角速度（写公式时用）", "rad/s", 0.0, -6.0, 6.0),
    ),
    metrics=(
        Metric("pos_err_m", "离目标点", "m"),
        Metric("heading_err_deg", "朝向偏差", "°"),
        Metric("end_x", "终点 x", "m"),
        Metric("end_y", "终点 y", "m"),
    ),
    run=_mecanum,
    hooks=(
        Hook(
            "wheel_speeds",
            "四个轮子的角速度（左前、右前、左后、右后，rad/s）",
            ("vx", "vy", "wz", "r", "L"),
            ("w1", "w2", "w3", "w4"),
            ("前进速度 vx", "左移速度 vy", "自转角速度 wz", "轮半径 r", "L = lx + ly"),
        ),
    ),
    run_hooked=_mecanum,
)


# ---------------------------------------------------------------------------
# 7. 底盘功率限制
# ---------------------------------------------------------------------------


def _power_limit(v: dict[str, float]) -> dict[str, float]:
    dt = 0.001
    a_max, v_max, goal = v["a_max"], v["v_max"], v["distance"]
    mass, roll, visc, eff = v["mass"], v["c_roll"], v["b_visc"], v["eff"]
    p_static, p_limit, cap = v["p_static"], v["p_limit"], v["buffer"]
    x = 0.0
    speed = 0.0
    buffer = cap
    low = cap
    peak = p_static
    braking = False
    t = 0.0
    for _ in range(MAX_STEPS):
        if not braking and goal - x <= speed * speed / (2.0 * a_max):
            braking = True
        if braking:
            acc = -a_max
        elif speed < v_max:
            acc = min(a_max, (v_max - speed) / dt)
        else:
            acc = 0.0
        force = mass * acc + roll + visc * speed
        power = p_static + max(0.0, force * speed) / eff
        peak = max(peak, power)
        if power > p_limit:
            buffer -= (power - p_limit) * dt
        else:
            buffer = min(cap, buffer + (p_limit - power) * dt)
        low = min(low, buffer)
        speed = max(0.0, speed + acc * dt)
        x += speed * dt
        t += dt
        if braking and speed <= 0.0:
            break
    return {"time_s": t, "min_buffer_j": low, "peak_power_w": peak, "end_x": x}


POWER_LIMIT = SimModel(
    id="power_limit",
    title="直线急冲：梯形速度规划 + 底盘功率上限 + 缓冲能量",
    inputs=(
        Input("a_max", "最大加速度", "m/s²", 1.0, 0.2, 8.0),
        Input("v_max", "最高速度", "m/s", 1.0, 0.2, 4.5),
        Input("distance", "冲刺距离", "m", 3.0, 0.5, 10.0),
        Input("mass", "整车质量", "kg", 20.0, 5.0, 40.0),
        Input("c_roll", "滚动阻力", "N", 8.0, 0.0, 50.0),
        Input("b_visc", "速度相关阻力系数", "N·s/m", 4.0, 0.0, 30.0),
        Input("eff", "电机效率", "", 0.8, 0.3, 1.0),
        Input("p_static", "静态功耗", "W", 10.0, 0.0, 50.0),
        Input("p_limit", "底盘功率上限（示意值）", "W", 80.0, 20.0, 300.0),
        Input("buffer", "缓冲能量", "J", 60.0, 0.0, 300.0),
    ),
    metrics=(
        Metric("time_s", "到点用时", "s"),
        Metric("min_buffer_j", "最低缓冲能量", "J"),
        Metric("peak_power_w", "峰值功率", "W"),
        Metric("end_x", "停下位置", "m"),
    ),
    run=_power_limit,
)


# ---------------------------------------------------------------------------
# 8. 小陀螺云台补偿
# ---------------------------------------------------------------------------


def _spin_top(v: dict[str, float], hooks: dict[str, HookFn] | None = None) -> dict[str, float]:
    law = (hooks or {}).get("control_law")
    dt = 0.0005
    kp, kff, tau = v["kp"], v["kff"], v["tau"]
    base, amp, period = v["spin_base"], v["spin_amp"], v["spin_period"]
    lag = max(0, round(v["gyro_delay_ms"] / 1000.0 / dt))
    steps = min(MAX_STEPS, round(v["duration"] / dt))
    settle = v["settle"]
    psi = 0.0
    phi = 0.0
    rate = 0.0
    history: list[float] = []
    worst = 0.0
    square = 0.0
    counted = 0
    for i in range(steps):
        t = i * dt
        omega = base + amp * math.sin(_TAU * t / period)
        history.append(omega)
        measured = history[i - lag] if i >= lag else history[0]
        aim = psi + phi
        if law is None:
            u = kp * (0.0 - aim) - kff * measured
        else:
            out = law({"aim": aim, "w_meas": measured, "kp": kp, "kff": kff})
            if out is None:
                return {"max_err_deg": 0.0, "rms_err_deg": 0.0, HOOK_FAILED: 1.0}
            u = out[0]
        rate += (u - rate) / tau * dt
        psi += omega * dt
        phi += rate * dt
        if t >= settle:
            err = abs(psi + phi)
            worst = max(worst, err)
            square += err * err
            counted += 1
    return {
        "max_err_deg": worst,
        "rms_err_deg": math.sqrt(square / counted) if counted else 0.0,
    }


SPIN_TOP = SimModel(
    id="spin_top",
    title="小陀螺：底盘变速自旋时，云台前馈 + 反馈保持枪口指向",
    inputs=(
        Input("kp", "反馈增益 Kp", "1/s", 5.0, 0.0, 100.0),
        Input("kff", "前馈比例", "", 0.0, 0.0, 1.5),
        Input("tau", "云台速度环时间常数", "s", 0.02, 0.005, 0.2),
        Input("spin_base", "平均自旋速度", "°/s", 360.0, 0.0, 1080.0),
        Input("spin_amp", "自旋速度起伏", "°/s", 120.0, 0.0, 600.0),
        Input("spin_period", "起伏周期", "s", 0.8, 0.2, 5.0),
        Input("gyro_delay_ms", "陀螺仪读数延迟", "ms", 10.0, 0.0, 50.0),
        Input("duration", "观察时长", "s", 2.0, 0.5, 5.0),
        Input("settle", "从第几秒开始统计", "s", 0.5, 0.0, 2.0),
    ),
    metrics=(
        Metric("max_err_deg", "最大指向误差", "°"),
        Metric("rms_err_deg", "平均指向误差（均方根）", "°"),
    ),
    run=_spin_top,
    hooks=(
        Hook(
            "control_law",
            "云台速度指令 u",
            ("aim", "w_meas", "kp", "kff"),
            ("u",),
            ("枪口指向误差 aim（°）", "陀螺仪测得的自旋速度 w_meas（°/s）", "Kp", "前馈比例 kff"),
        ),
    ),
    run_hooked=_spin_top,
)


MODELS: Final[dict[str, SimModel]] = {
    m.id: m
    for m in (
        GIMBAL_PID,
        FLYWHEEL,
        BALLISTICS,
        ARMOR_RANGING,
        PREDICT_SHOT,
        MECANUM,
        POWER_LIMIT,
        SPIN_TOP,
    )
}
