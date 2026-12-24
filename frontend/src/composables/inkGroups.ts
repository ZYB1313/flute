/** 手写板上的笔画怎么归成一个个式子。纯几何，不联网、不收费。 */

export interface InkPoint {
  x: number;
  y: number;
}

export interface Box {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

export function boxOf(points: InkPoint[]): Box {
  const box: Box = { left: Infinity, top: Infinity, right: -Infinity, bottom: -Infinity };
  for (const p of points) {
    box.left = Math.min(box.left, p.x);
    box.right = Math.max(box.right, p.x);
    box.top = Math.min(box.top, p.y);
    box.bottom = Math.max(box.bottom, p.y);
  }
  return box;
}

const join = (a: Box, b: Box): Box => ({
  left: Math.min(a.left, b.left),
  top: Math.min(a.top, b.top),
  right: Math.max(a.right, b.right),
  bottom: Math.max(a.bottom, b.bottom),
});

/** 又长又扁的一笔：分数线。 */
function isBar(box: Box): boolean {
  const width = box.right - box.left;
  return width > 28 && box.bottom - box.top < width * 0.22;
}

function overlap(a: Box, b: Box): number {
  const shared = Math.min(a.right, b.right) - Math.max(a.left, b.left);
  return shared / Math.max(1, Math.min(a.right - a.left, b.right - b.left));
}

/**
 * 按行自动分组，返回每一笔所属的组号（从上到下编号）。
 *
 * 同一行的笔画在竖直方向上连成一片；行间空得够开才算另一个式子。分数的分子、分母
 * 隔着分数线也有空隙，所以贴着分数线的两片总是并回去。拿不准时宁可少分，学生圈一下就能改。
 */
export function groupStrokes(strokes: InkPoint[][]): number[] {
  if (strokes.length === 0) return [];
  const boxes = strokes.map(boxOf);
  const order = boxes.map((_b, i) => i).sort((a, b) => boxes[a]!.top - boxes[b]!.top);
  let bands: { box: Box; items: number[] }[] = [];
  for (const i of order) {
    const box = boxes[i]!;
    const last = bands.at(-1);
    if (last && box.top <= last.box.bottom + 2) {
      last.items.push(i);
      last.box = join(last.box, box);
    } else bands.push({ box, items: [i] });
  }
  const heights = bands.map((b) => b.box.bottom - b.box.top).filter((h) => h > 12).sort((a, b) => a - b);
  const typical = heights[Math.floor(heights.length / 2)] ?? 30;
  const near = Math.max(12, typical * 0.35);
  const touchesBar = (upper: (typeof bands)[number], lower: (typeof bands)[number]): boolean => {
    const gap = lower.box.top - upper.box.bottom;
    if (gap > typical * 0.9) return false;
    // 上片最底下那笔，或下片最顶上那笔，是盖住对方的分数线。
    const bottom = upper.items.map((i) => boxes[i]!).reduce((a, b) => (b.bottom > a.bottom ? b : a));
    const top = lower.items.map((i) => boxes[i]!).reduce((a, b) => (b.top < a.top ? b : a));
    return (isBar(bottom) && overlap(bottom, lower.box) > 0.6) || (isBar(top) && overlap(top, upper.box) > 0.6);
  };
  const merged: typeof bands = [];
  for (const band of bands) {
    const last = merged.at(-1);
    const height = band.box.bottom - band.box.top;
    const small = last !== undefined && (height < typical * 0.5 || last.box.bottom - last.box.top < typical * 0.5);
    const gap = last ? band.box.top - last.box.bottom : Infinity;
    // 很矮的一片多半是上下限、点或横线，跟着近的那一片走。
    if (last && (gap < near || touchesBar(last, band) || (small && gap < typical * 0.6))) {
      last.items.push(...band.items);
      last.box = join(last.box, band.box);
    } else merged.push({ box: { ...band.box }, items: [...band.items] });
  }
  bands = merged;
  const out = new Array<number>(strokes.length).fill(0);
  bands.forEach((band, g) => band.items.forEach((i) => (out[i] = g)));
  return out;
}

function inside(point: InkPoint, loop: InkPoint[]): boolean {
  let hit = false;
  for (let i = 0, j = loop.length - 1; i < loop.length; j = i, i += 1) {
    const a = loop[i]!;
    const b = loop[j]!;
    if (a.y > point.y !== b.y > point.y && point.x < ((b.x - a.x) * (point.y - a.y)) / (b.y - a.y) + a.x) hit = !hit;
  }
  return hit;
}

/** 圈住或划过的笔画：大半在圈里，或者手指从它上面经过。 */
export function strokesUnder(path: InkPoint[], strokes: InkPoint[][], reach = 10): number[] {
  const hits: number[] = [];
  strokes.forEach((points, i) => {
    const within = points.filter((p) => inside(p, path)).length;
    const crossed = path.some((q) => points.some((p) => Math.hypot(p.x - q.x, p.y - q.y) < reach));
    if (within > points.length / 2 || crossed) hits.push(i);
  });
  return hits;
}

/** 把选中的笔画归成一个新式子；空组消失，其余按从上到下、从左到右重新编号。 */
export function regroup(groups: number[], picked: number[], strokes: InkPoint[][]): number[] {
  const next = [...groups];
  const fresh = Math.max(-1, ...groups) + 1;
  for (const i of picked) next[i] = fresh;
  return renumber(next, strokes);
}

export function renumber(groups: number[], strokes: InkPoint[][]): number[] {
  const boxes = new Map<number, Box>();
  groups.forEach((g, i) => {
    const box = boxOf(strokes[i]!);
    const had = boxes.get(g);
    boxes.set(g, had ? join(had, box) : box);
  });
  const ids = [...boxes.keys()].sort((a, b) => {
    const [p, q] = [boxes.get(a)!, boxes.get(b)!];
    // 上下错开才算两行；同一行的从左到右。
    if (p.bottom <= q.top + 4 || q.bottom <= p.top + 4) return p.top - q.top;
    return p.left - q.left;
  });
  return groups.map((g) => ids.indexOf(g));
}

/** 手动分过组以后又写了一笔：归到最近的式子，离得都远就另起一个。 */
export function joinNearest(groups: number[], strokes: InkPoint[][], added: InkPoint[]): number[] {
  const box = boxOf(added);
  let best = Math.max(-1, ...groups) + 1;
  let bestGap = 24;
  new Set(groups).forEach((g) => {
    const own = strokes.filter((_s, i) => groups[i] === g).map(boxOf).reduce(join);
    const dx = Math.max(own.left - box.right, box.left - own.right, 0);
    const dy = Math.max(own.top - box.bottom, box.top - own.bottom, 0);
    // 横向接着写很常见，竖向离得远就是新的一行。
    const gap = dx * 0.4 + dy;
    if (gap < bestGap) [best, bestGap] = [g, gap];
  });
  return renumber([...groups, best], [...strokes, added]);
}
