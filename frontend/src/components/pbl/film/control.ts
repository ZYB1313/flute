/** 控制类课程的讲解动画：云台 PID（四节）、摩擦轮、小陀螺。 */
import type { SimValues } from "@/sim";
import type { FlywheelTrace, SpinTrace, StepTrace } from "@/sim/models/control";

import {
  arrow, bar, box, chart, damper, dot, fade, formula, line, mix, path, pick, ray, run, seg, sim, spring, steps,
  tag, tank, text, turn, turret, type Film, type Mark,
} from "./kit";

const pid = (v: SimValues) => sim<StepTrace>("gimbal_pid", { ki: 0, load: 0, ...v });
const fly = (v: SimValues) => sim<FlywheelTrace>("flywheel", { tau: 0.15, rate_hz: 15, drop: 1.5, u_max: 28, setpoint: 24, ...v });
const spin = (v: SimValues) => sim<SpinTrace>("spin_top", v);
const deg = (n: number, digits = 0): string => `${n.toFixed(digits)}°`;

/** 左边云台、右边曲线：一次阶跃响应的回放。 */
function step(v: SimValues, o: { ghost?: SimValues; ghostName?: string; cls?: string; note?: (k: number) => Mark; yMax?: number } = {}) {
  return (t: number): Mark[] => {
    const r = pid(v);
    const { response, target, duration } = r.trace;
    const k = run(t, 0.06, 0.8);
    const now = pick(response.y, k);
    const c = chart({ x: 300, y: 44, w: 316, h: 226, xMax: duration, yMin: 0, yMax: o.yMax ?? target * 1.6, xLabel: "时间", yLabel: "云台角度" });
    const g = o.ghost ? pid(o.ghost).trace.response : null;
    return [
      ray(140, 180, target, 48, 122),
      text(140, 316, `现在 ${deg(now)}`, "", "middle", 18),
      turret(140, 180, now, 42, o.cls),
      c.axes(),
      c.level(target, "f-goal", "目标"),
      g ? c.trace(g.x, g.y, 1, "f-ghost") : null,
      g && o.ghostName ? text(608, 262, `虚线：${o.ghostName}`, "f-mute", "end", 14) : null,
      c.trace(response.x, response.y, k, o.cls ?? "f-acc"),
      dot(c.px(k * duration), c.py(now), 5.5, "f-proj-fill"),
      o.note?.(seg(t, 0.8, 0.92)) ?? null,
    ];
  };
}

/** 弹簧拉着滑块去目标；可选阻尼器。位置来自仿真。 */
function slider(y: number, v: SimValues, t: number, o: { width: number; damped?: boolean; name: string; cls?: string }): Mark[] {
  const { response, target } = pid(v).trace;
  const now = pick(response.y, run(t, 0.08, 0.85));
  const at = (d: number): number => 150 + (d / target) * 250;
  const x = at(now);
  const wall = 590;
  return [
    text(34, y - 44, o.name, o.cls ?? "f-acc", "start", 16),
    line(60, y + 24, 600, y + 24, "f-axis"),
    line(wall, y - 26, wall, y + 24, "f-ink"),
    line(at(target), y - 34, at(target), y + 24, "f-dash f-goal"),
    spring(x + 24, wall, o.damped ? y - 12 : y, o.width, o.cls ?? "f-acc"),
    o.damped ? damper(x + 24, wall, y + 11) : null,
    box(x - 24, y - 24, 48, 48, "f-body", 8),
    text(x, y + 6, "云台", "", "middle", 15),
  ];
}

/** 三项输出条 + 曲线。 */
function terms(v: SimValues, max: number, say: (k: number) => Mark) {
  return (t: number): Mark[] => {
    const r = pid(v);
    const { response, target, duration, terms: q } = r.trace;
    const k = run(t, 0.05, 0.84);
    const now = pick(response.y, k);
    const c = chart({ x: 300, y: 40, w: 316, h: 150, xMax: duration, yMin: 0, yMax: target * 1.6, yLabel: "云台角度" });
    return [
      ray(140, 118, target, 44, 108),
      turret(140, 118, now, 36),
      c.axes(),
      c.level(target, "f-goal", "目标"),
      c.trace(response.x, response.y, k),
      bar(458, 236, pick(q?.p ?? [], k), max, 150, "P 项：朝目标推", "f-acc"),
      bar(458, 290, pick(q?.d ?? [], k), max, 150, "D 项：按转速往回拉", "f-bad"),
      arrow(140, 236, 140 + (pick(q?.p ?? [], k) / max) * 110, 236, "f-acc"),
      arrow(140, 264, 140 + (pick(q?.d ?? [], k) / max) * 110, 264, "f-bad"),
      say(seg(t, 0.82, 0.93)),
    ];
  };
}

/* ================================================================ 云台 PID */

const gimbalIntro: Film = {
  title: "云台是怎么停稳的",
  chapters: [
    {
      title: "先学会看曲线", seconds: 11,
      say: "云台从 0 度转向目标。曲线冲过目标线的那一段叫超调，来回晃到停进绿色窄带的时间叫调节时间。又快又稳，就是让这两个数都小。",
      draw: (t) => {
        const r = pid({ kp: 40, kd: 0.6 });
        const { response, target, duration } = r.trace;
        const c = chart({ x: 70, y: 40, w: 520, h: 240, xMax: duration, yMin: 0, yMax: 45, xLabel: "时间", yLabel: "云台角度" });
        const top = r.metrics.peak_deg!;
        const at = response.x[response.y.indexOf(Math.max(...response.y))] ?? 0;
        const settle = r.metrics.settle_s!;
        return [
          c.axes(),
          box(c.px(0), c.py(target * 1.04), 520, c.py(target * 0.96) - c.py(target * 1.04), "f-band", 0),
          c.level(target, "f-goal", "目标"),
          c.trace(response.x, response.y, run(t, 0.05, 0.5)),
          fade(seg(t, 0.5, 0.6), arrow(c.px(at), c.py(target), c.px(at), c.py(top), "f-bad"), text(c.px(at) + 12, c.py(top) + 4, "超调", "f-bad", "start", 18)),
          fade(seg(t, 0.68, 0.78), line(c.px(settle), c.py(0), c.px(settle), c.py(target), "f-dash f-ok"), arrow(c.px(0), c.py(5), c.px(settle), c.py(5), "f-ok"), text(c.px(settle) + 8, c.py(4), "调节时间", "f-ok", "start", 18)),
        ];
      },
    },
    {
      title: "P：一根弹簧", seconds: 9,
      say: "比例项按误差出力，差得越多推得越狠，就像一根弹簧把云台往目标拉。弹簧硬了转得快，可到了目标还带着速度，于是冲过头，又被拉回来。",
      draw: (t) => [...slider(110, { kp: 8, kd: 0 }, t, { width: 2.4, name: "软弹簧：Kp 小" }), ...slider(250, { kp: 60, kd: 0 }, t, { width: 5, name: "硬弹簧：Kp 大", cls: "f-bad" })],
    },
    {
      title: "D：一个阻尼器", seconds: 9,
      say: "微分项按转速往回拉，转得越快拉得越狠，像门上的阻尼器。它不管离目标多远，只负责吸收多余的速度，来回晃就被压住了。",
      draw: (t) => [...slider(110, { kp: 60, kd: 0 }, t, { width: 5, name: "只有弹簧", cls: "f-bad" }), ...slider(250, { kp: 60, kd: 2 }, t, { width: 5, name: "弹簧加阻尼器", damped: true, cls: "f-ok" })],
    },
    {
      title: "总差最后一点", seconds: 10,
      say: "线缆一直在往回拖。只有 P 和 D 时，云台停下来必须留一点误差，因为误差是零，P 就不出力了，顶不住线缆。这点差距叫稳态误差。",
      draw: (t) => [
        ...step({ kp: 12, kd: 0.6, load: 60 }, { yMax: 40 })(t),
        fade(seg(t, 0.55, 0.7), arrow(140, 262, 80, 262, "f-warn"), text(140, 290, "线缆往回拖", "f-warn", "middle", 16)),
        fade(seg(t, 0.8, 0.92), text(600, 212, "停在目标下面", "f-warn", "end", 17)),
      ],
    },
    {
      title: "I：把小误差攒起来", seconds: 11,
      say: "积分项把误差一点一点攒进水箱，只要还差一点，水位就继续涨，推力也跟着涨，直到误差真正变成零。攒得太快会冲过头，所以积分要给得小心。",
      draw: (t) => {
        const v = { kp: 12, kd: 0.6, load: 60, ki: 30, duration: 2 };
        const q = pid(v).trace.terms?.i ?? [];
        return [
          ...step(v, { ghost: { ...v, ki: 0 }, ghostName: "没有积分", yMax: 40, cls: "f-ok" })(t),
          tank(18, 60, 26, 200, pick(q, run(t, 0.06, 0.8)) / Math.max(...q, 1), "f-ok", "积分"),
        ];
      },
    },
  ],
};

const pidSee: Film = {
  title: "P 推，D 刹：两只手怎么配合",
  chapters: [
    {
      title: "弹簧软和硬", seconds: 9,
      say: "把云台想成滑块，P 是拉它的弹簧。两根弹簧同时松手：软的慢吞吞，硬的冲得快，但也冲得远，来回晃好几次。",
      draw: (t) => [...slider(110, { kp: 10, kd: 0 }, t, { width: 2.4, name: "软弹簧" }), ...slider(250, { kp: 40, kd: 0 }, t, { width: 4.6, name: "硬弹簧", cls: "f-bad" })],
    },
    {
      title: "到站时还带着速度", seconds: 11,
      say: "为什么会冲过头？看蓝条：越接近目标，P 的推力越小，到目标那一刻正好是零。但云台已经转得很快，没有人让它停下来，只能冲过去。",
      draw: terms({ kp: 40, kd: 0 }, 1200, (k) => tag(140, 316, "没有人刹车", "f-bad", k, "middle")),
    },
    {
      title: "D 提前刹车", seconds: 11,
      say: "加上 D，红条出现了：云台转得越快，它往回拉得越狠。还没到目标，刹车就已经踩下去，到站时速度刚好用完。",
      draw: terms({ kp: 40, kd: 1.5 }, 1200, (k) => tag(140, 316, "到站前就在减速", "f-ok", k, "middle")),
    },
    {
      title: "刹车也不能太重", seconds: 10,
      say: "D 是不是越大越好？也不是。阻尼太重，像在蜂蜜里推门，不会冲过头，却半天到不了。虚线是刚刚好的那一条。",
      draw: step({ kp: 40, kd: 7 }, { ghost: { kp: 40, kd: 1.5 }, ghostName: "阻尼合适", cls: "f-warn" }),
    },
    {
      title: "先 P 后 D", seconds: 12,
      say: "所以调参有顺序。先加 P，直到够快，这时会晃；再加 D，把晃压下去。一次只动一个旋钮，才知道是谁起的作用。",
      draw: (t) => {
        const all: [SimValues, string, string][] = [[{ kp: 5, kd: 0 }, "一开始：太慢", "f-mute"], [{ kp: 40, kd: 0 }, "加 P：快了，但会晃", "f-bad"], [{ kp: 40, kd: 1.5 }, "再加 D：又快又稳", "f-ok"]];
        const c = chart({ x: 60, y: 40, w: 340, h: 240, xMax: 1, yMin: 0, yMax: 48, xLabel: "时间", yLabel: "云台角度" });
        return [
          c.axes(),
          c.level(30, "f-goal", "目标"),
          ...all.map(([v, name, cls], i) => {
            const { response } = pid(v).trace;
            const k = run(t, 0.04 + i * 0.3, 0.28 + i * 0.3);
            return [c.trace(response.x, response.y, k, cls === "f-mute" ? "f-ghost" : cls), fade(seg(t, 0.04 + i * 0.3, 0.1 + i * 0.3), dot(430, 96 + i * 62, 6, cls === "f-mute" ? "f-mute-fill" : `${cls}-fill`), text(446, 102 + i * 62, name, cls, "start", 17))];
          }),
        ];
      },
    },
  ],
};

/** 指定 ζ、ωn 反推参数（τ = 0.08）。 */
const tuned = (zeta: number, wn: number): SimValues => ({ kp: wn * wn * 0.08, kd: 2 * zeta * wn * 0.08 - 1 });

const pidCalc: Film = {
  title: "从想要的样子，倒推出参数",
  chapters: [
    {
      title: "云台就是弹簧加阻尼", seconds: 11,
      say: "加了 P 和 D 的云台，和挂着弹簧、阻尼器的滑块，写出来是同一条方程。惯性对应 τ，阻尼对应一加 Kd，弹簧对应 Kp。它们叫二阶系统。",
      draw: (t) => {
        const [a, b, c, d] = steps(t, 4, 0.12, 0.8);
        return [
          ...slider(92, { kp: 40, kd: 1 }, Math.min(1, t * 1.6), { width: 4, damped: true, name: "" }),
          formula(320, 190, "τ·θ″ + (1 + Kd)·θ′ + Kp·θ = Kp·目标", a, "", 22),
          fade(b!, arrow(170, 208, 170, 238), text(170, 262, "惯性 τ", "", "middle", 18)),
          fade(c!, arrow(292, 208, 292, 238, "f-ok"), text(292, 262, "阻尼 1 + Kd", "f-ok", "middle", 18)),
          fade(d!, arrow(410, 208, 410, 238, "f-acc"), text(410, 262, "弹簧 Kp", "f-acc", "middle", 18)),
        ];
      },
    },
    {
      title: "ζ 决定晃不晃", seconds: 12,
      say: "阻尼比 ζ 是阻尼和弹簧的比例。它小，曲线来回晃；它大，曲线慢吞吞地爬；在零点七附近，只冲过去一点点，停得最快。",
      draw: (t) => {
        const c = chart({ x: 60, y: 40, w: 400, h: 244, xMax: 0.8, yMin: 0, yMax: 46, xLabel: "时间", yLabel: "云台角度" });
        const all: [number, string][] = [[0.3, "f-bad"], [0.5, "f-warn"], [0.7, "f-ok"], [1.5, "f-acc"]];
        return [
          c.axes(),
          c.level(30, "f-goal", ""),
          ...all.map(([z, cls], i) => {
            const { response } = pid({ ...tuned(z, 23), duration: 0.8 }).trace;
            return [c.trace(response.x, response.y, run(t, 0.03 + i * 0.21, 0.26 + i * 0.21), cls), tag(484, 92 + i * 46, `ζ = ${z}`, cls, seg(t, 0.03 + i * 0.21, 0.1 + i * 0.21))];
          }),
        ];
      },
    },
    {
      title: "ωn 决定快不快", seconds: 11,
      say: "固有频率 ωn 决定快慢。三条曲线的 ζ 都一样，形状也就一模一样，只是在时间上被拉长或压短。所以先用 ζ 定形状，再用 ωn 定快慢。",
      draw: (t) => {
        const c = chart({ x: 60, y: 40, w: 400, h: 244, xMax: 0.8, yMin: 0, yMax: 40, xLabel: "时间", yLabel: "云台角度" });
        return [
          c.axes(),
          c.level(30, "f-goal", "目标"),
          ...([[12, "f-warn", "ωn 小：慢"], [20, "f-acc", "ωn 中等"], [34, "f-ok", "ωn 大：快"]] as const).map(([wn, cls, name], i) => {
            const { response } = pid({ ...tuned(0.7, wn), duration: 0.8 }).trace;
            return [c.trace(response.x, response.y, run(t, 0.05 + i * 0.26, 0.34 + i * 0.26), cls), tag(478, 100 + i * 52, name, cls, seg(t, 0.05 + i * 0.26, 0.14 + i * 0.26))];
          }),
        ];
      },
    },
    {
      title: "倒着算回去", seconds: 12,
      say: "先说清想要什么：多快停稳、晃多少。停稳的时间决定 ζ 乘 ωn，再除以 ζ 得到 ωn，最后代回去，Kp 和 Kd 就都有了。每一步只算一个数。",
      draw: (t) => {
        const k = steps(t, 5, 0.04, 0.84);
        const rows: [string, string][] = [["想要的停稳时间 ts、阻尼比 ζ", "f-proj"], ["ζ·ωn = 4 / ts", ""], ["ωn = (ζ·ωn) / ζ", ""], ["Kp = ωn²·τ", "f-acc"], ["Kd = 2·(ζ·ωn)·τ − 1", "f-ok"]];
        return rows.map(([s, cls], i) => [formula(320, 52 + i * 63, s, k[i]!, cls, 21), i ? fade(k[i]!, arrow(320, 66 + (i - 1) * 63, 320, 88 + (i - 1) * 63)) : null]);
      },
    },
    {
      title: "控制律就是三只手相加", seconds: 12,
      say: "最后把它写成一句话给电机听：误差乘 Kp，误差的积累乘 Ki，转速乘 Kd 再取负号，三项加起来就是输出。负号代表刹车，漏掉它就变成了油门。",
      draw: (t) => {
        const rows: [string, string, string][] = [["误差 e", "× Kp", "f-acc"], ["误差积累 ie", "× Ki", "f-ok"], ["转速 ω", "× (−Kd)", "f-bad"]];
        const k = steps(t, 3, 0.04, 0.6);
        const flow = (t * 5) % 1;
        const out = seg(t, 0.66, 0.78);
        return [
          ...rows.map(([a, b, cls], i) => {
            const y = 70 + i * 96;
            return fade(k[i]!, box(24, y - 24, 118, 48, "f-chip", 10), text(83, y + 6, a, "", "middle", 17), arrow(146, y, 206, y, cls), box(210, y - 24, 104, 48, "f-chip", 10), text(262, y + 6, b, cls, "middle", 18), path(`M318 ${y}Q390 ${y} 424 ${mix(y, 166, 0.82)}`, cls), out > 0.5 ? dot(mix(318, 424, flow), mix(y, mix(y, 166, 0.82), flow * flow), 5, `${cls}-fill`) : null);
          }),
          fade(k[2]!, dot(448, 166, 26, "f-body"), text(448, 174, "＋", "", "middle", 22)),
          fade(out, arrow(478, 166, 524, 166, "f-proj"), text(574, 172, "输出 u", "f-proj", "middle", 19)),
        ];
      },
    },
  ],
};

const rise = (x: number, K: number, tau: number): number => K * (1 - Math.exp(-x / tau));
const JITTER = [6, -9, 4, 8, -6, -3, 7, -5, 3, -7, 5, -2, 4, -4];
const WIND = { kp: 60, ki: 120, kd: 1, u_max: 250, tau: 0.12, target_deg: 90, load: 20, duration: 2 };

const pidReal: Film = {
  title: "真电机和纸上的不一样",
  chapters: [
    {
      title: "τ 从哪里来", seconds: 10,
      say: "τ 不用猜，量得出来。给电机一个固定指令，转速先快后慢地爬上去。爬到最终转速的百分之六十三，用掉的时间就是 τ。",
      draw: (t) => {
        const c = chart({ x: 70, y: 40, w: 520, h: 240, xMax: 0.6, yMin: 0, yMax: 340, xLabel: "时间", yLabel: "转速" });
        const xs = Array.from({ length: 80 }, (_, i) => (i / 79) * 0.6);
        const k = seg(t, 0.52, 0.64);
        return [
          c.axes(), c.level(260, "f-goal", "最终转速"),
          c.trace(xs, xs.map((x) => rise(x, 260, 0.15)), run(t, 0.04, 0.48)),
          fade(k, line(c.px(0), c.py(260 * 0.632), c.px(0.15), c.py(260 * 0.632), "f-dash f-warn"), text(c.px(0.15) + 14, c.py(260 * 0.632) + 6, "63%", "f-warn", "start", 18), dot(c.px(0.15), c.py(260 * 0.632), 6, "f-warn-fill")),
          fade(seg(t, 0.68, 0.8), line(c.px(0.15), c.py(260 * 0.632), c.px(0.15), c.py(0), "f-dash f-warn"), arrow(c.px(0), c.py(22), c.px(0.15), c.py(22), "f-ok"), text(c.px(0.15) + 12, c.py(16), "τ", "f-ok", "start", 22)),
        ];
      },
    },
    {
      title: "用整条曲线来拟合", seconds: 11,
      say: "实测的点会抖，只看一个点不可靠。让模型曲线去贴所有的点：竖线是每个点的误差，τ 从太大慢慢往回调，竖线整体最短的时候，就是最合适的 τ。",
      draw: (t) => {
        const c = chart({ x: 70, y: 40, w: 440, h: 240, xMax: 0.6, yMin: 0, yMax: 320, xLabel: "时间", yLabel: "转速" });
        const pts = JITTER.map((j, i) => [0.03 + i * 0.04, rise(0.03 + i * 0.04, 260, 0.15) + j] as const);
        const tau = mix(0.42, 0.15, seg(t, 0.25, 0.85));
        const xs = Array.from({ length: 80 }, (_, i) => (i / 79) * 0.6);
        const err = pts.reduce((n, [x, y]) => n + Math.abs(y - rise(x, 260, tau)), 0) / pts.length;
        return [
          c.axes(),
          ...pts.map(([x, y], i) => fade(seg(t, i * 0.014, i * 0.014 + 0.05), line(c.px(x), c.py(y), c.px(x), c.py(rise(x, 260, tau)), "f-bad"), dot(c.px(x), c.py(y), 5, "f-proj-fill"))),
          c.trace(xs, xs.map((x) => rise(x, 260, tau))),
          tank(556, 50, 36, 210, err / 100, "f-bad", "总误差"),
        ];
      },
    },
    {
      title: "输出有天花板", seconds: 10,
      say: "公式可以要求很大的输出，电机却给不出来。灰色是控制器想要的，蓝色是电机实际给的，超过上限的部分被削平了，这叫输出饱和。大角度转动时最容易碰到。",
      draw: (t) => {
        const q = pid({ ...WIND, ki: 0, kd: 2.5 }).trace;
        const u = q.terms!.u;
        const want = q.terms!.p.map((p, i) => p + q.terms!.d[i]! + q.terms!.i[i]!);
        const top = Math.max(...want);
        const c = chart({ x: 70, y: 40, w: 520, h: 240, xMax: q.duration, yMin: Math.min(0, ...u) - 40, yMax: top * 0.5, xLabel: "时间", yLabel: "输出" });
        const k = run(t, 0.05, 0.8);
        const cut = want.map((v) => Math.min(v, top * 0.5));
        return [c.axes(), c.level(q.terms!.uMax, "f-warn", "电机上限"), c.trace(q.response.x, cut, k, "f-ghost"), c.trace(q.response.x, u, k), tag(586, 72, "灰虚线：控制器想要的", "f-mute", seg(t, 0.2, 0.3), "end"), tag(586, 98, "蓝线：电机给出的", "f-acc", seg(t, 0.3, 0.4), "end")];
      },
    },
    {
      title: "积分悄悄攒多了", seconds: 12,
      say: "输出已经到顶，误差却还在，积分不知道自己帮不上忙，继续往水箱里攒。等云台终于到了目标，满满一箱水还在推，只好冲过去很远，直到把水放完。",
      draw: (t) => {
        const q = pid(WIND).trace.terms!.i;
        return [...step(WIND, { cls: "f-bad", yMax: 150 })(t), tank(18, 60, 26, 200, pick(q, run(t, 0.06, 0.8)) / Math.max(...q), "f-warn", "积分")];
      },
    },
    {
      title: "大误差时先别积分", seconds: 11,
      say: "解决办法是分工：离目标还远的时候，关掉积分，只用 P 和 D 转过去；快到了，再让积分收拾最后一点误差。虚线是刚才积分攒过头的样子。",
      draw: step({ ...WIND, ki: 0, kd: 2.5 }, { ghost: WIND, ghostName: "积分攒过头", cls: "f-ok", yMax: 150 }),
    },
  ],
};

/* ================================================================ 摩擦轮 */

/** 两个对转的摩擦轮夹着弹丸往前送，右边是弹速曲线。 */
function wheels(v: SimValues, o: { ghost?: SimValues; ghostName?: string; cls?: string; lo?: number; hi?: number; band?: [number, number]; note?: (k: number) => Mark } = {}) {
  return (t: number): Mark[] => {
    const { speed, bullets, setpoint, end } = fly(v).trace;
    const k = run(t, 0.05, 0.84);
    const time = k * end;
    const now = pick(speed.y, k);
    const c = chart({ x: 300, y: 46, w: 316, h: 226, xMax: end, yMin: o.lo ?? 14, yMax: o.hi ?? 27, xLabel: "时间", yLabel: "摩擦轮线速度" });
    const g = o.ghost ? fly(o.ghost).trace.speed : null;
    const angle = time * now * 60;
    const wheel = (y: number, dir: number): Mark => [dot(124, y, 52, "f-body"), turn(dir * angle, 124, y, line(124, y - 44, 124, y + 44, "f-acc"), line(80, y, 168, y, "f-acc")), dot(124, y, 7, "f-hub")];
    return [
      wheel(102, 1), wheel(230, -1),
      ...bullets.map((b) => {
        const s = (time - b.t) / 0.05;
        return s > -0.6 && s < 1.6 ? dot(124 + s * 100, 166, 10, "f-proj-fill") : null;
      }),
      text(124, 316, `${now.toFixed(1)} m/s`, "", "middle", 19),
      c.axes(),
      o.band ? box(c.px(0), c.py(o.band[1]), 316, c.py(o.band[0]) - c.py(o.band[1]), "f-band", 0) : null,
      c.level(setpoint, "f-goal", "设定值"),
      g ? c.trace(g.x, g.y, 1, "f-ghost") : null,
      g && o.ghostName ? text(608, 264, `虚线：${o.ghostName}`, "f-mute", "end", 14) : null,
      c.trace(speed.x, speed.y, k, o.cls),
      ...bullets.filter((b) => b.t <= time).map((b) => dot(c.px(b.t), c.py(b.v), 5, "f-proj-fill")),
      o.note?.(seg(t, 0.82, 0.93)) ?? null,
    ];
  };
}

const flywheelFilm: Film = {
  title: "连发时，摩擦轮发生了什么",
  chapters: [
    { title: "弹速就是轮子的速度", seconds: 9, say: "两个轮子对着转，把弹丸夹在中间搓出去，弹丸的速度基本等于轮子边缘的速度。所以想让每一发一样快，就要让轮子的速度一直不变。", draw: wheels({ kp: 6, ki: 0, drop: 0.2, friction: 0.5 }) },
    { title: "每一发都带走一点", seconds: 10, say: "弹丸被加速，能量是从轮子上拿走的。每过一发，转速就往下掉一截。连发时还没来得及恢复，下一发又到了，于是一发比一发慢。", draw: wheels({ kp: 0, ki: 0 }, { cls: "f-bad" }) },
    { title: "P：掉多少，补多少", seconds: 10, say: "装上反馈：转速一低于设定值，就按差距加大输出。掉下去的缺口很快被拉回来，每一发又变得整齐了。虚线是没有反馈时的样子。", draw: wheels({ kp: 6, ki: 0 }, { ghost: { kp: 0, ki: 0 }, ghostName: "没有反馈" }) },
    { title: "整齐了，但整体偏低", seconds: 11, say: "放大看：曲线齐了，却始终在设定值下面。轮子有摩擦，要靠一点误差才能换来补偿的力。积分项把这点误差攒起来，替它顶住摩擦，曲线就升到了设定值。", draw: wheels({ kp: 6, ki: 40 }, { ghost: { kp: 6, ki: 0 }, ghostName: "只有 P", cls: "f-ok", lo: 21.5, hi: 26 }) },
    {
      title: "离上限留多少余量", seconds: 11,
      say: "弹速有一条不能越过的红线。设定值贴着红线，波动的尖峰就会超速；压得太低，又打不快。波动越小，设定值才能放心地往红线靠。先求稳，再求快。",
      draw: (t) => {
        const wave = (x: number, a: number): number => a * Math.sin(x * 26) * (0.7 + 0.3 * Math.sin(x * 9));
        const xs = Array.from({ length: 160 }, (_, i) => i / 159);
        const amp = mix(1.3, 0.25, seg(t, 0.3, 0.55));
        const set = mix(23.1, 24.4, seg(t, 0.62, 0.85));
        const c = chart({ x: 70, y: 44, w: 500, h: 236, xMax: 1, yMin: 20, yMax: 26, xLabel: "时间", yLabel: "弹速" });
        return [c.axes(), box(c.px(0), c.py(26), 500, c.py(25) - c.py(26), "f-over", 0), c.level(25, "f-bad", "上限"), c.level(set, "f-goal", ""), text(c.px(0) + 8, c.py(set) - 7, "设定值", "f-goal", "start", 15), c.trace(xs, xs.map((x) => set + wave(x + t * 0.6, amp)), 1), tag(320, 266, t < 0.58 ? "先把波动压小" : "再把设定值抬高", "f-ok", seg(t, 0.28, 0.36), "middle")];
      },
    },
  ],
};

/* ================================================================ 小陀螺 */

/** 俯视：底盘转、枪口指向目标。 */
function whirl(v: SimValues, o: { cls?: string; note?: string; arrows?: boolean } = {}) {
  return (t: number): Mark[] => {
    const r = spin({ duration: 2, ...v });
    const q = r.trace;
    const k = run(t, 0.03, 0.88);
    const chassis = pick(q.chassis, k);
    const aim = pick(q.aim, k);
    const top = Math.max(12, ...q.aim.map(Math.abs)) * 1.15;
    const c = chart({ x: 330, y: 50, w: 286, h: 216, xMax: 2, yMin: -top, yMax: top, xLabel: "时间", yLabel: "枪口偏了多少度" });
    return [
      ray(150, 170, 0, 60, 158),
      box(302, 156, 10, 28, "f-fill f-proj", 3),
      turn(-chassis, 150, 170, box(88, 108, 124, 124, "f-body-2", 18), ...[[88, 108], [212, 108], [88, 232], [212, 232]].map(([x, y]) => box(x! - 9, y! - 15, 18, 30, "f-body", 4))),
      turret(150, 170, aim, 38, o.cls),
      o.arrows ? [path("M62 100A112 112 0 0 1 130 60", "f-warn"), arrow(116, 64, 134, 59, "f-warn"), text(40, 66, "底盘自旋", "f-warn", "start", 16)] : null,
      c.axes(), c.level(0, "f-goal", ""),
      c.trace(q.t, q.aim, k, o.cls),
      o.note ? tag(473, 300, o.note, o.cls ?? "f-acc", seg(t, 0.8, 0.92), "middle") : null,
    ];
  };
}

const spinFilm: Film = {
  title: "底盘在转，枪口怎么不动",
  chapters: [
    {
      title: "枪口朝向等于两个角相加", seconds: 11,
      say: "云台装在底盘上，所以枪口在场地里的朝向，等于底盘转过的角，加上云台相对底盘转过的角。底盘往左转多少，云台就得往右转多少，和才会不变。",
      draw: (t) => {
        const a = 70 * Math.sin(seg(t, 0.1, 0.9) * Math.PI * 1.5);
        return [
          ray(200, 170, 0, 60, 178),
          turn(-a, 200, 170, box(130, 100, 140, 140, "f-body-2", 18), line(200, 170, 270, 170, "f-warn")),
          turret(200, 170, 0, 42),
          text(500, 104, `底盘 ${a >= 0 ? "+" : "−"}${Math.abs(a).toFixed(0)}°`, "f-warn", "middle", 23),
          text(500, 150, `云台 ${a >= 0 ? "−" : "+"}${Math.abs(a).toFixed(0)}°`, "f-acc", "middle", 23),
          line(420, 170, 580, 170, "f-ink"),
          text(500, 206, "枪口 0°", "f-proj", "middle", 25),
        ];
      },
    },
    { title: "什么都不做", seconds: 8, say: "如果云台锁死，底盘一转，枪口就跟着转走了。这里只给很弱的纠正，你会看到枪口被底盘带得越来越偏。", draw: whirl({ kp: 1.5, kff: 0 }, { cls: "f-bad", arrows: true }) },
    { title: "反馈总是慢一步", seconds: 11, say: "加强反馈：偏了就往回拉。误差小多了，却消不掉。因为反馈要先看到偏差才会动手，而底盘一直在转，每一刻都在制造新的偏差。", draw: whirl({ kp: 30, kff: 0 }, { cls: "f-warn", note: "先偏了，才去拉", arrows: true }) },
    { title: "前馈：提前知道要偏", seconds: 11, say: "陀螺仪能直接读出底盘转得多快。那就不等它偏，直接命令云台用同样的速度反着转，偏差还没出现就被抵消了。这叫前馈。", draw: whirl({ kp: 5, kff: 1 }, { note: "转多快，就反着转多快", arrows: true }) },
    {
      title: "两个一起用", seconds: 12,
      say: "前馈抵消掉大头，反馈收拾剩下的一点点：读数有延迟，电机有惯性，总会漏掉一些。三条曲线放在一起，前馈加反馈的几乎贴着零线。",
      draw: (t) => {
        const all: [SimValues, string, string][] = [[{ kp: 10, kff: 0 }, "弱反馈", "f-bad"], [{ kp: 30, kff: 0 }, "强反馈", "f-warn"], [{ kp: 30, kff: 1 }, "前馈加反馈", "f-ok"]];
        const top = Math.max(...spin({ duration: 2, kp: 10, kff: 0 }).trace.aim.map(Math.abs)) * 1.1;
        const c = chart({ x: 60, y: 44, w: 400, h: 240, xMax: 2, yMin: -top * 0.25, yMax: top, xLabel: "时间", yLabel: "枪口偏了多少度" });
        return [c.axes(), c.level(0, "f-goal", ""), ...all.map(([v, name, cls], i) => { const q = spin({ duration: 2, ...v }).trace; return [c.trace(q.t, q.aim, run(t, 0.04 + i * 0.26, 0.32 + i * 0.26), cls), tag(480, 110 + i * 54, name, cls, seg(t, 0.06 + i * 0.26, 0.14 + i * 0.26))]; })];
      },
    },
  ],
};

export const CONTROL_FILMS: Record<string, Film> = {
  "robot-gimbal-pid": gimbalIntro,
  "robot-pid-1-see": pidSee,
  "robot-pid-2-calc": pidCalc,
  "robot-pid-3-real": pidReal,
  "robot-flywheel-speed": flywheelFilm,
  "robot-spin-top": spinFilm,
};
