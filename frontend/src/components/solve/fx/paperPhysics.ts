/**
 * V3.5.0 纸张动效的几何与物理（纯函数，种子固定则结果固定）。
 *
 * 碎片：在抖动过的网格上取多边形，相邻碎片共用同一条锯齿边，拼起来严丝合缝；
 * 下落：重力 + 空气阻力（纸片很快到达终速）+ 左右飘摆 + 三轴翻转。
 */

export interface Shard {
  /** 碎片轮廓（百分比坐标）。 */
  outline: string;
  /** 稍大一圈的轮廓：露出来的白边就是撕开的纸纤维。 */
  fibre: string;
  /** 中心（0–1），用作旋转轴。 */
  x: number;
  y: number;
}

export type Random = () => number;

/** mulberry32：够用的小型伪随机数。 */
export function seeded(seed: number): Random {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

type Pt = [number, number];

/** 两点之间的撕裂线：中间插几个偏离直线的点。 */
function tornEdge(a: Pt, b: Pt, rough: number, random: Random): Pt[] {
  const out: Pt[] = [];
  const steps = 5;
  const [dx, dy] = [b[0] - a[0], b[1] - a[1]];
  const length = Math.hypot(dx, dy) || 1;
  for (let i = 1; i < steps; i += 1) {
    const t = i / steps + (random() - 0.5) * 0.08;
    const off = (random() - 0.5) * 2 * rough;
    out.push([a[0] + dx * t - (dy / length) * off, a[1] + dy * t + (dx / length) * off]);
  }
  return out;
}

const polygon = (points: Pt[]): string =>
  `polygon(${points.map(([x, y]) => `${x.toFixed(2)}% ${y.toFixed(2)}%`).join(",")})`;

/** 把一张纸撕成 cols×rows 块。 */
export function tearPaper(cols: number, rows: number, random: Random): Shard[] {
  const nodes: Pt[][] = [];
  for (let r = 0; r <= rows; r += 1) {
    nodes.push([]);
    for (let c = 0; c <= cols; c += 1) {
      const jx = c === 0 || c === cols ? 0 : (random() - 0.5) * (46 / cols);
      const jy = r === 0 || r === rows ? 0 : (random() - 0.5) * (46 / rows);
      nodes[r]!.push([(c / cols) * 100 + jx, (r / rows) * 100 + jy]);
    }
  }
  const across: Pt[][][] = nodes.map((row, r) =>
    row.slice(1).map((p, c) => tornEdge(row[c]!, p, r === 0 || r === rows ? 0 : 2.6, random)),
  );
  const down: Pt[][][] = nodes.slice(1).map((row, r) =>
    row.map((p, c) => tornEdge(nodes[r]![c]!, p, c === 0 || c === cols ? 0 : 1.4, random)),
  );
  const shards: Shard[] = [];
  for (let r = 0; r < rows; r += 1) {
    for (let c = 0; c < cols; c += 1) {
      const points: Pt[] = [
        nodes[r]![c]!, ...across[r]![c]!, nodes[r]![c + 1]!, ...down[r]![c + 1]!,
        nodes[r + 1]![c + 1]!, ...[...across[r + 1]![c]!].reverse(), nodes[r + 1]![c]!,
        ...[...down[r]![c]!].reverse(),
      ];
      const cx = points.reduce((sum, p) => sum + p[0], 0) / points.length;
      const cy = points.reduce((sum, p) => sum + p[1], 0) / points.length;
      const grown = points.map(([x, y]): Pt => {
        const k = 1 + (0.03 + random() * 0.05);
        return [cx + (x - cx) * k, cy + (y - cy) * k];
      });
      shards.push({ outline: polygon(points), fibre: polygon(grown), x: cx / 100, y: cy / 100 });
    }
  }
  return shards;
}

/** 边缘略有毛糙的整张纸轮廓。 */
export function deckle(random: Random): string {
  const points: Pt[] = [];
  const wobble = (): number => random() * 0.7;
  for (let i = 0; i <= 24; i += 1) points.push([(i / 24) * 100, wobble() * 1.6]);
  for (let i = 1; i <= 8; i += 1) points.push([100 - wobble() * 0.5, (i / 8) * 100]);
  for (let i = 23; i >= 0; i -= 1) points.push([(i / 24) * 100, 100 - wobble() * 1.6]);
  for (let i = 7; i >= 1; i -= 1) points.push([wobble() * 0.5, (i / 8) * 100]);
  return polygon(points);
}

export interface Fall {
  /** 初速度（像素/秒，y 向下为正）。 */
  vx: number;
  vy: number;
  /** 起飞前沿撕裂方向分开的距离与角度。 */
  part?: { x: number; angle: number; ms: number };
  /** 掉出多远算结束。 */
  distance: number;
}

const GRAVITY = 1700;
const STEP = 1 / 60;

/** 模拟一片纸的下落，返回 Web Animations 关键帧与时长。 */
export function fallFrames(fall: Fall, random: Random): { frames: Keyframe[]; duration: number } {
  const drag = 2.1 + random() * 1.1;
  const sway = 26 + random() * 46;
  const pace = 4 + random() * 4;
  const phase = random() * Math.PI * 2;
  const spin = [(random() - 0.5) * 620, (random() - 0.5) * 620, (random() - 0.5) * 300];
  const lead = (fall.part?.ms ?? 0) / 1000;
  let [x, y, vx, vy, t] = [fall.part?.x ?? 0, 0, fall.vx, fall.vy, 0];
  const track: { t: number; transform: string }[] = [{ t: 0, transform: pose(0, 0, 0, 0, 0) }];
  if (fall.part) track.push({ t: lead, transform: pose(x, 0, 0, 0, fall.part.angle) });
  let frame = 0;
  while (y < fall.distance && t < 2.6) {
    vy += (GRAVITY - drag * vy) * STEP;
    vx -= drag * 0.6 * vx * STEP;
    y += vy * STEP;
    x += vx * STEP;
    t += STEP;
    if ((frame += 1) % 4 === 0) {
      const swing = sway * Math.min(1, t * 2) * (Math.sin(pace * t + phase) - Math.sin(phase));
      const [rx, ry, rz] = spin.map((s) => s * t) as [number, number, number];
      track.push({
        t: lead + t,
        transform: pose(x + swing, y, rx, ry, (fall.part?.angle ?? 0) + rz),
      });
    }
  }
  const total = lead + t;
  const frames: Keyframe[] = track.map(({ t: at, transform }) => ({
    offset: Math.min(1, at / total),
    transform,
    opacity: at / total > 0.82 ? Math.max(0, (1 - at / total) / 0.18) : 1,
    easing: fall.part && at === 0 ? "cubic-bezier(0.6, 0, 0.9, 0.4)" : "linear",
  }));
  frames.push({ ...frames.at(-1)!, offset: 1, opacity: 0 });
  return { frames, duration: total * 1000 };
}

function pose(x: number, y: number, rx: number, ry: number, rz: number): string {
  return `perspective(900px) translate3d(${x.toFixed(1)}px,${y.toFixed(1)}px,0) rotateX(${rx.toFixed(1)}deg) rotateY(${ry.toFixed(1)}deg) rotate(${rz.toFixed(1)}deg)`;
}

/** 用户要求减少动态效果，或环境不支持动画时，一律走静态结果。 */
export function canAnimate(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof Element.prototype.animate === "function" &&
    !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
  );
}
