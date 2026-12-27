/**
 * 讲解动画的画笔（v4.1.0）：全部用代码画 SVG，不用图片和视频。
 *
 * 画布 640×340。每一章是一个 `draw(t)`，t 从 0 走到 1；同一个 t 永远画出同一幅画，所以能暂停、
 * 能拖进度条、能倒着看。数值曲线一律来自 `@/sim` 的仿真模型，与学生在实验台里跑出来的一致。
 */
import { h, type VNode } from "vue";

import { SIM_MODELS, type SimResult, type SimValues } from "@/sim";

export type Mark = VNode | Mark[] | null | false;

export interface Chapter {
  title: string;
  /** 这一章在讲什么：既是字幕，也是朗读稿。 */
  say: string;
  /** 画面走完要几秒（字幕长时播放器会自动放慢）。 */
  seconds: number;
  draw: (t: number) => Mark[];
}

export interface Film {
  title: string;
  chapters: Chapter[];
}

export const W = 640;
export const H = 340;

/* ---------------- 时间 ---------------- */

/** t 在 [a,b] 之间时从 0 走到 1，缓入缓出。 */
export function seg(t: number, a: number, b: number): number {
  const k = Math.min(1, Math.max(0, (t - a) / (b - a)));
  return k * k * (3 - 2 * k);
}
/** 同上，但匀速（回放仿真时用，不能改变快慢）。 */
export function run(t: number, a: number, b: number): number {
  return Math.min(1, Math.max(0, (t - a) / (b - a)));
}
export const mix = (a: number, b: number, k: number): number => a + (b - a) * k;

/* ---------------- 仿真 ---------------- */

const cache = new Map<string, SimResult<unknown>>();
export function sim<T>(model: string, values: SimValues): SimResult<T> {
  const key = model + JSON.stringify(values);
  let found = cache.get(key);
  if (!found) {
    const m = SIM_MODELS[model]!;
    found = m.run({ ...m.defaults, ...values });
    cache.set(key, found);
  }
  return found as SimResult<T>;
}
/** 数组按 0..1 的进度取值。 */
export function pick(list: number[], k: number): number {
  if (!list.length) return 0;
  const at = Math.min(1, Math.max(0, k)) * (list.length - 1);
  const i = Math.floor(at);
  return mix(list[i]!, list[Math.min(i + 1, list.length - 1)]!, at - i);
}

/* ---------------- 基本图形 ---------------- */

export function text(x: number, y: number, value: string, cls = "", anchor = "start", size = 16): VNode {
  // 字号乘 --fs-k：窄屏上画面整体缩小，文字要单独放大才看得清（film.css）。
  return h("text", { x, y, class: `f-text ${cls}`, "text-anchor": anchor, style: { fontSize: `calc(${size}px * var(--fs-k, 1))` } }, value);
}
export function line(x1: number, y1: number, x2: number, y2: number, cls = ""): VNode {
  return h("line", { x1, y1, x2, y2, class: `f-line ${cls}` });
}
export function box(x: number, y: number, w: number, hgt: number, cls = "f-body", rx = 6): VNode {
  return h("rect", { x, y, width: Math.max(0, w), height: Math.max(0, hgt), rx, class: cls });
}
export function dot(x: number, y: number, r: number, cls = "f-acc-fill"): VNode {
  return h("circle", { cx: x, cy: y, r: Math.max(0, r), class: cls });
}
export function path(d: string, cls = ""): VNode {
  return h("path", { d, class: `f-line ${cls}` });
}
export function fade(k: number, ...marks: Mark[]): VNode | null {
  return k <= 0.001 ? null : h("g", { opacity: k }, marks as VNode[]);
}
export function turn(deg: number, cx: number, cy: number, ...marks: Mark[]): VNode {
  return h("g", { transform: `rotate(${deg} ${cx} ${cy})` }, marks as VNode[]);
}
export function shift(x: number, y: number, ...marks: Mark[]): VNode {
  return h("g", { transform: `translate(${x} ${y})` }, marks as VNode[]);
}
/** 箭头：太短就不画头，免得一团糊。 */
export function arrow(x1: number, y1: number, x2: number, y2: number, cls = ""): VNode | null {
  const len = Math.hypot(x2 - x1, y2 - y1);
  if (len < 3) return null;
  const [ux, uy] = [(x2 - x1) / len, (y2 - y1) / len];
  const head = Math.min(11, len * 0.6);
  const [bx, by] = [x2 - ux * head, y2 - uy * head];
  return h("g", { class: `f-arrow ${cls}` }, [
    h("line", { x1, y1, x2: bx, y2: by }),
    h("polygon", { points: `${x2},${y2} ${bx - uy * head * 0.5},${by + ux * head * 0.5} ${bx + uy * head * 0.5},${by - ux * head * 0.5}` }),
  ]);
}
/** 一行放大的式子，带底色。 */
export function formula(cx: number, y: number, value: string, k = 1, cls = "", size = 21): VNode | null {
  const w = [...value].reduce((n, c) => n + (c.charCodeAt(0) > 0x2e80 ? size : size * 0.56), 30);
  return fade(k, box(cx - w / 2, y - size * 1.25, w, size * 1.85, `f-chip ${cls}`, 10), text(cx, y, value, cls, "middle", size));
}
export function tag(x: number, y: number, value: string, cls = "f-acc", k = 1, anchor = "start"): VNode | null {
  return fade(k, text(x, y, value, cls, anchor, 16));
}

/* ---------------- 坐标图 ---------------- */

export interface Frame {
  x: number;
  y: number;
  w: number;
  h: number;
  xMax: number;
  yMin: number;
  yMax: number;
  xLabel?: string;
  yLabel?: string;
}
export function chart(f: Frame) {
  const px = (v: number): number => f.x + (v / f.xMax) * f.w;
  const py = (v: number): number => f.y + f.h - ((v - f.yMin) / (f.yMax - f.yMin)) * f.h;
  const trace = (xs: number[], ys: number[], k = 1, cls = "f-acc"): VNode | null => {
    const n = Math.max(1, Math.round(k * (xs.length - 1)));
    if (k <= 0) return null;
    const step = Math.max(1, Math.floor(xs.length / 260));
    let d = "";
    for (let i = 0; i <= n; i += step) d += `${d ? "L" : "M"}${px(xs[i]!).toFixed(1)} ${py(ys[i]!).toFixed(1)}`;
    d += `L${px(xs[n]!).toFixed(1)} ${py(ys[n]!).toFixed(1)}`;
    return h("path", { d, class: `f-curve ${cls}` });
  };
  return {
    px,
    py,
    trace,
    axes: (): VNode =>
      h("g", [
        box(f.x, f.y, f.w, f.h, "f-plot", 8),
        line(f.x, f.y + f.h, f.x + f.w, f.y + f.h, "f-axis"),
        line(f.x, f.y, f.x, f.y + f.h, "f-axis"),
        f.xLabel ? text(f.x + f.w, f.y + f.h + 19, f.xLabel, "f-mute", "end", 14) : null,
        f.yLabel ? text(f.x, f.y - 8, f.yLabel, "f-mute", "start", 14) : null,
      ]),
    level: (v: number, cls = "f-goal", label = ""): VNode =>
      h("g", [
        line(f.x, py(v), f.x + f.w, py(v), `f-dash ${cls}`),
        label ? text(f.x + f.w - 4, py(v) - 6, label, cls, "end", 14) : null,
      ]),
  };
}

/* ---------------- 零件 ---------------- */

/** 俯视的云台：圆座加枪管，0° 朝右，逆时针为正。 */
export function turret(cx: number, cy: number, deg: number, r = 40, cls = "f-acc"): VNode {
  return h("g", [
    dot(cx, cy, r, "f-body"),
    turn(-deg, cx, cy, box(cx, cy - 6, r * 1.75, 12, `f-fill ${cls}`, 5), box(cx - r * 0.55, cy - r * 0.42, r * 1.1, r * 0.84, "f-body-2", 7)),
    dot(cx, cy, 5, "f-hub"),
  ]);
}
export function ray(cx: number, cy: number, deg: number, r1: number, r2: number, cls = "f-goal"): VNode {
  const a = (-deg * Math.PI) / 180;
  return line(cx + r1 * Math.cos(a), cy + r1 * Math.sin(a), cx + r2 * Math.cos(a), cy + r2 * Math.sin(a), `f-dash ${cls}`);
}
/** 弹簧：粗细表示软硬。 */
export function spring(x1: number, x2: number, y: number, width = 3, cls = "f-acc"): VNode {
  const n = 9;
  const pad = Math.min(14, Math.abs(x2 - x1) * 0.1);
  const [a, b] = [x1 + pad, x2 - pad];
  let d = `M${x1} ${y}L${a} ${y}`;
  for (let i = 0; i < n; i += 1) d += `L${mix(a, b, (i + 0.5) / n)} ${y + (i % 2 ? 11 : -11)}`;
  d += `L${b} ${y}L${x2} ${y}`;
  return h("path", { d, class: `f-line ${cls}`, style: { strokeWidth: `${width}px` } });
}
/** 阻尼器：一个缸套一根活塞杆。 */
export function damper(x1: number, x2: number, y: number, cls = "f-ok"): VNode {
  const m = mix(x1, x2, 0.45);
  return h("g", [
    line(x1, y, m - 26, y, cls),
    path(`M${m + 26} ${y - 11}L${m - 26} ${y - 11}L${m - 26} ${y + 11}L${m + 26} ${y + 11}`, cls),
    line(mix(x1, x2, 0.45) + 4, y - 8, mix(x1, x2, 0.45) + 4, y + 8, cls),
    line(mix(x1, x2, 0.45) + 4, y, x2, y, cls),
  ]);
}
/** 侧视的步兵机器人，枪口在 (x, y)。 */
export function shooter(x: number, y: number, pitch = 0): VNode {
  return h("g", [
    box(x - 78, y + 34, 74, 24, "f-body-2", 7),
    dot(x - 62, y + 62, 10, "f-hub"),
    dot(x - 20, y + 62, 10, "f-hub"),
    line(x - 42, y + 34, x - 42, y + 12, "f-ink"),
    turn(-pitch, x - 42, y, box(x - 62, y - 13, 40, 26, "f-body", 6), box(x - 24, y - 4, 26, 8, "f-fill f-acc", 3)),
  ]);
}
/** 侧视的装甲板。 */
export function plate(x: number, y: number, size = 26, cls = "f-proj"): VNode {
  return h("g", [box(x - 5, y - size, 10, size * 2, `f-fill ${cls}`, 3), box(x + 5, y - size * 0.6, 7, size * 1.2, "f-body-2", 2)]);
}
/** 竖直的液位条。 */
export function tank(x: number, y: number, w: number, hgt: number, k: number, cls = "f-acc", label = ""): VNode {
  const level = Math.min(1, Math.max(0, k));
  return h("g", [
    box(x, y, w, hgt, "f-plot", 8),
    box(x + 3, y + 3 + (hgt - 6) * (1 - level), w - 6, (hgt - 6) * level, `f-fill f-soft ${cls}`, 5),
    box(x, y, w, hgt, "f-frame", 8),
    label ? text(x + w / 2, y + hgt + 20, label, "f-mute", "middle", 14) : null,
  ]);
}
/** 从中线向左右伸的出力条。 */
export function bar(cx: number, y: number, value: number, max: number, half: number, label: string, cls: string): VNode {
  const w = Math.min(1, Math.abs(value) / max) * half;
  return h("g", [
    line(cx - half, y, cx + half, y, "f-axis"),
    box(value >= 0 ? cx : cx - w, y - 8, w, 16, `f-fill ${cls}`, 3),
    line(cx, y - 12, cx, y + 12, "f-ink"),
    text(cx - half, y - 15, label, cls, "start", 14),
  ]);
}
/** 一轮一轮按时间浮现。 */
export const steps = (t: number, count: number, from = 0.05, to = 0.85): number[] =>
  Array.from({ length: count }, (_, i) => seg(t, mix(from, to, i / count), mix(from, to, i / count) + 0.1));
