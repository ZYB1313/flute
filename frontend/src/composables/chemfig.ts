/**
 * 化学结构式：把 LaTeX 的 \chemfig{…} 画成 SVG（KaTeX 不认识这个命令）。
 *
 * 支持手写识别与教材里常见的写法：单/双/三键、楔形键与虚楔键、角度（[:30]、[::60]、[2]）、
 * 键长、支链、任意边数的环、并环、芳香圆圈 **6(…)、同名钩子 ?[a] 成环。
 * 不认识的写法返回 null，由调用方显示源码——宁可看到源码，也不画错结构。
 */

type BondKind = "single" | "double" | "triple" | "wedge" | "hash" | "dotted";


interface Atom {
  x: number;
  y: number;
  /** 原子团：按大写字母切成的若干原子，键从首或尾原子连出。 */
  parts: string[];
  /** 环心方向（弧度），环上的支链朝外画。 */
  outward?: number;
}

interface Bond {
  from: Atom;
  to: Atom;
  kind: BondKind;
  /** 双键第二条线画在哪一侧；0 为居中。 */
  side: -1 | 0 | 1;
  /** 楔形键写成 > 时尖端在终点。 */
  flip?: boolean;
}

const LENGTH = 34;
const FONT = 15;
const MAX_CODE = 1200;
const MAX_ATOMS = 200;
const RAD = Math.PI / 180;

class Unsupported extends Error {}

const SYMBOLS: Record<string, string> = {
  alpha: "α", beta: "β", gamma: "γ", delta: "δ", Delta: "Δ", omega: "ω", pi: "π", sigma: "σ",
  oplus: "⊕", ominus: "⊖", cdot: "·", bullet: "•", pm: "±", circ: "°", prime: "′", ldots: "…",
};

/** 去掉排版外壳：\mathrm{CH}_3 → CH_3；认不出的命令交给上层兜底。 */
function plain(text: string): string {
  let out = text.replace(/~|\\[,;:! ]/g, "").replace(/\$/g, "");
  let before = "";
  while (before !== out) {
    before = out;
    out = out.replace(/\\(?:mathrm|text|mathbf|mathit|operatorname|textrm|rm)\s*\{([^{}]*)\}/g, "$1");
  }
  out = out.replace(/\\([a-zA-Z]+)\s*/g, (_m, name: string) => {
    const hit = SYMBOLS[name];
    if (!hit) throw new Unsupported(name);
    return hit;
  });
  return out.replace(/\\/g, "");
}

function splitParts(text: string): string[] {
  const parts: string[] = [];
  let depth = 0;
  for (const ch of plain(text)) {
    if (depth === 0 && (parts.length === 0 || (/[A-Z]/.test(ch) && !/[_^]$/.test(parts.at(-1)!)))) parts.push(ch);
    else parts[parts.length - 1] += ch;
    if (ch === "{") depth += 1;
    if (ch === "}") depth -= 1;
  }
  return parts;
}

/** 单个原子的文字拆成正常/上标/下标三种小段。 */
function runs(part: string): { text: string; shift: -1 | 0 | 1 }[] {
  const out: { text: string; shift: -1 | 0 | 1 }[] = [];
  const re = /([_^])(?:\{([^{}]*)\}|(.))|([^_^{}]+)|[{}]/gu;
  for (const m of part.matchAll(re)) {
    if (m[1]) out.push({ text: m[2] ?? m[3] ?? "", shift: m[1] === "_" ? 1 : -1 });
    else if (m[4]) out.push({ text: m[4], shift: 0 });
  }
  return out;
}

function widthOf(part: string): number {
  let width = 0;
  for (const run of runs(part)) {
    for (const ch of run.text) {
      const unit = /[㐀-鿿]/.test(ch) ? 1 : /[MW]/.test(ch) ? 0.88 : /[A-Z⊕⊖]/.test(ch) ? 0.7 : /[il().,·′]/.test(ch) ? 0.32 : 0.56;
      width += unit * FONT * (run.shift === 0 ? 1 : 0.7);
    }
  }
  return width;
}

const total = (parts: string[]): number => parts.reduce((sum, p) => sum + widthOf(p), 0);

class Drawing {
  atoms: Atom[] = [];
  bonds: Bond[] = [];
  circles: { x: number; y: number; r: number }[] = [];
  hooks = new Map<string, Atom>();
  pos = 0;

  constructor(readonly code: string) {}

  atom(x: number, y: number, parts: string[]): Atom {
    if (this.atoms.length >= MAX_ATOMS) throw new Unsupported("too large");
    const atom: Atom = { x, y, parts };
    this.atoms.push(atom);
    return atom;
  }

  /** 读一段原子文字（遇到键、支链、环或收尾为止），并处理钩子。 */
  atomText(): { text: string; hooks: string[] } {
    let text = "";
    const hooks: string[] = [];
    while (this.pos < this.code.length) {
      const ch = this.code[this.pos]!;
      if (/[-=~<>()*]/.test(ch)) break;
      if (ch === "?") {
        const m = /^\?(?:\[([^\],]*)[^\]]*\])?/.exec(this.code.slice(this.pos))!;
        hooks.push(m[1] ?? "a");
        this.pos += m[0].length;
      } else if (ch === "{") {
        const end = closing(this.code, this.pos, "{", "}");
        text += this.code.slice(this.pos, end + 1);
        this.pos = end + 1;
      } else if (/[!@|&#]/.test(ch)) {
        if (ch !== "|") throw new Unsupported(ch);
        this.pos += 1;
      } else {
        text += ch;
        this.pos += 1;
      }
    }
    return { text, hooks };
  }

  /** 键的种类与可选参数 [角度,长度,…]。 */
  bond(): { kind: BondKind; side: -1 | 0 | 1; flip: boolean; angle: string; length: number } | null {
    const m = /^(<:|>:|<\||>\||[-=~<>])/.exec(this.code.slice(this.pos));
    if (!m) return null;
    this.pos += m[0].length;
    const mark = m[0];
    let side: -1 | 0 | 1 = 0;
    if (mark === "=" && /[\^_]/.test(this.code[this.pos] ?? "")) {
      side = this.code[this.pos] === "^" ? 1 : -1;
      this.pos += 1;
    }
    const kind: BondKind =
      mark === "=" ? "double" : mark === "~" ? "triple" : mark.endsWith(":") ? "hash" : mark === "-" ? "single" : "wedge";
    let angle = "";
    let length = 1;
    if (this.code[this.pos] === "[") {
      const end = this.code.indexOf("]", this.pos);
      if (end < 0) throw new Unsupported("[");
      const args = this.code.slice(this.pos + 1, end).split(",");
      this.pos = end + 1;
      angle = args[0]?.trim() ?? "";
      const len = Number(args[1]?.trim() || 1);
      if (!(len > 0 && len <= 6)) throw new Unsupported("length");
      length = len;
      if (/dash|dotted/.test(args[4] ?? "")) return { kind: "dotted", side, flip: false, angle, length };
    }
    return { kind, side, flip: mark.startsWith(">"), angle, length };
  }

  place(atom: Atom): void {
    const { text, hooks } = this.atomText();
    atom.parts = splitParts(text);
    for (const name of hooks) {
      const other = this.hooks.get(name);
      if (other && other !== atom) this.bonds.push({ from: other, to: atom, kind: "single", side: 0 });
      else this.hooks.set(name, atom);
    }
  }

  /** 从已定位的原子往后读一条链。 */
  chain(start: Atom, incoming: number | null, base: number): void {
    this.place(start);
    this.continueFrom(start, incoming, base);
  }

  /** 原子后面的支链与环，可以有多个。 */
  attachments(atom: Atom, heading: number | null, base: number, edge?: number): void {
    for (;;) {
      const ch = this.code[this.pos];
      if (ch === "*") {
        this.ring(atom, heading, base, edge);
      } else if (ch === "(") {
        const end = closing(this.code, this.pos, "(", ")");
        this.pos += 1;
        if (this.code[this.pos] === "*") this.ring(atom, heading, base, edge);
        else {
          const first = this.bond();
          if (!first) throw new Unsupported("branch");
          const dir = direction(first.angle, heading ?? base, atom.outward ?? base);
          const next = this.atom(0, 0, []);
          this.place(next);
          const [x, y] = arrive(atom, next.parts, dir, first.length);
          next.x = x;
          next.y = y;
          this.bonds.push({ from: atom, to: next, kind: first.kind, side: first.side, flip: first.flip });
          this.continueFrom(next, dir, base);
        }
        if (this.pos !== end) throw new Unsupported("branch end");
        this.pos = end + 1;
      } else return;
    }
  }

  continueFrom(atom: Atom, heading: number | null, base: number): void {
    let at = atom;
    let dir = heading;
    for (;;) {
      this.attachments(at, dir, base);
      const bond = this.bond();
      if (!bond) return;
      const go = direction(bond.angle, dir ?? base, at.outward ?? base);
      const next = this.atom(0, 0, []);
      this.place(next);
      const [x, y] = arrive(at, next.parts, go, bond.length);
      next.x = x;
      next.y = y;
      this.bonds.push({ from: at, to: next, kind: bond.kind, side: bond.side, flip: bond.flip });
      at = next;
      dir = go;
    }
  }

  /**
   * 逆时针画一个环。`edge` 是并环时共用边的方向：新环借用主环上「本原子 → 下一个原子」
   * 那条边，所以少写一条键。
   */
  ring(atom: Atom, heading: number | null, base: number, edge?: number): void {
    const m = /^\*(\*?)(?:\[[^\]]*\])?(\d+)\(/.exec(this.code.slice(this.pos));
    if (!m) throw new Unsupported("ring");
    const n = Number(m[2]);
    if (n < 3 || n > 12) throw new Unsupported("ring size");
    this.pos += m[0].length;
    const turn = 360 / n;
    let dir =
      edge !== undefined ? edge + 180 + turn
      : heading !== null ? heading - 90 + turn / 2
      : base + (n === 6 ? -30 : 0);
    // 环心在行进方向的左侧。
    const radius = LENGTH / (2 * Math.sin(Math.PI / n));
    const toCentre = dir + 90 - turn / 2;
    const cx = atom.x + radius * Math.cos(toCentre * RAD);
    const cy = atom.y + radius * Math.sin(toCentre * RAD);
    if (m[1]) this.circles.push({ x: cx, y: cy, r: radius * 0.6 });
    const outside = (a: Atom): number => Math.atan2(a.y - cy, a.x - cx) / RAD;
    let at = atom;
    if (at.outward === undefined && edge === undefined) at.outward = outside(at);
    // 环内第一个原子可以先带支链：*6((-CH_3)-=-=-=)。
    this.attachments(at, null, base, dir);
    for (let i = 0; i < n; i += 1) {
      const bond = this.bond();
      if (!bond) break;
      const last = i === n - 1;
      const next = last ? atom : this.atom(at.x + LENGTH * Math.cos(dir * RAD), at.y + LENGTH * Math.sin(dir * RAD), []);
      if (last) {
        const extra = this.atomText();
        if (extra.text.trim()) throw new Unsupported("ring overflow");
      } else {
        this.place(next);
        next.outward = outside(next);
      }
      this.bonds.push({ from: at, to: next, kind: bond.kind, side: 1, flip: bond.flip });
      dir += turn;
      if (!last) this.attachments(next, null, base, dir);
      at = next;
    }
    if (this.code[this.pos] !== ")") throw new Unsupported("ring end");
    this.pos += 1;
  }
}

function closing(code: string, from: number, open: string, close: string): number {
  let depth = 0;
  for (let i = from; i < code.length; i += 1) {
    if (code[i] === open) depth += 1;
    else if (code[i] === close && --depth === 0) return i;
  }
  throw new Unsupported("unbalanced");
}

function direction(raw: string, previous: number, fallback: number): number {
  if (!raw) return fallback;
  const m = /^(::?)?([+-]?\d+(?:\.\d+)?)$/.exec(raw.replace(/\s/g, ""));
  if (!m) throw new Unsupported("angle");
  const value = Number(m[2]);
  return m[1] === "::" ? previous + value : m[1] === ":" ? value : value * 45;
}

/** 键从原子团的哪一端出去：朝右从最后一个原子，朝左从第一个。坐标记的是首个原子中心。 */
function anchor(atom: Atom, dir: number): number {
  if (atom.parts.length < 2) return atom.x;
  const right = Math.cos(dir * RAD) > 0.001;
  return right ? atom.x - widthOf(atom.parts[0]!) / 2 + total(atom.parts) - widthOf(atom.parts.at(-1)!) / 2 : atom.x;
}

function arrive(from: Atom, parts: string[], dir: number, length: number): [number, number] {
  // 有文字的两端各让出一点，键才看得见。
  const pad = (parts.length ? 7 : 0) + (from.parts.length ? 7 : 0);
  const reach = LENGTH * length + pad;
  let x = anchor(from, dir) + reach * Math.cos(dir * RAD);
  const y = from.y + reach * Math.sin(dir * RAD);
  // 朝左连到的是对方最后一个原子，把整团左移。
  if (parts.length > 1 && Math.cos(dir * RAD) < -0.001) {
    x -= total(parts) - widthOf(parts[0]!) / 2 - widthOf(parts.at(-1)!) / 2;
  }
  return [x, y];
}

const esc = (s: string): string =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const num = (v: number): string => String(Math.round(v * 100) / 100);

function bondLines(bond: Bond): string {
  const from = bond.flip ? bond.to : bond.from;
  const to = bond.flip ? bond.from : bond.to;
  const guess = Math.atan2(to.y - from.y, to.x - from.x) / RAD;
  let [x1, y1, x2, y2] = [anchor(from, guess), from.y, anchor(to, guess + 180), to.y];
  const len = Math.hypot(x2 - x1, y2 - y1) || 1;
  const [ux, uy] = [(x2 - x1) / len, (y2 - y1) / len];
  const gap = (atom: Atom): number => (atom.parts.length ? 9.5 : 0);
  x1 += ux * gap(from);
  y1 += uy * gap(from);
  x2 -= ux * gap(to);
  y2 -= uy * gap(to);
  const [nx, ny] = [-uy, ux];
  // SVG 的 y 轴朝下，这里统一翻转。
  const line = (offset: number, trim = 0, extra = ""): string =>
    `<line x1="${num(x1 + nx * offset + ux * trim)}" y1="${num(-(y1 + ny * offset + uy * trim))}" x2="${num(x2 + nx * offset - ux * trim)}" y2="${num(-(y2 + ny * offset - uy * trim))}"${extra}/>`;
  if (bond.kind === "single") return line(0);
  if (bond.kind === "dotted") return line(0, 0, ' stroke-dasharray="3 3"');
  if (bond.kind === "triple") return line(0) + line(4) + line(-4);
  if (bond.kind === "double") return bond.side === 0 ? line(2.2) + line(-2.2) : line(0) + line(4.5 * bond.side, 4);
  if (bond.kind === "wedge") {
    const p = (x: number, y: number): string => `${num(x)},${num(-y)}`;
    return `<polygon points="${p(x1, y1)} ${p(x2 + nx * 4, y2 + ny * 4)} ${p(x2 - nx * 4, y2 - ny * 4)}" fill="currentColor" stroke="none"/>`;
  }
  let out = "";
  for (let i = 1; i <= 6; i += 1) {
    const t = i / 6;
    const [mx, my, w] = [x1 + (x2 - x1) * t, y1 + (y2 - y1) * t, 4 * t];
    out += `<line x1="${num(mx + nx * w)}" y1="${num(-(my + ny * w))}" x2="${num(mx - nx * w)}" y2="${num(-(my - ny * w))}"/>`;
  }
  return out;
}

function atomTextSvg(atom: Atom): string {
  if (!atom.parts.length) return "";
  let shift = 0;
  let body = "";
  for (const run of atom.parts.flatMap(runs)) {
    const want = run.shift * 4;
    const dy = want - shift;
    shift = want;
    body += `<tspan${dy ? ` dy="${dy}"` : ""}${run.shift ? ` font-size="${FONT * 0.7}"` : ""}>${esc(run.text)}</tspan>`;
  }
  const x = atom.x - widthOf(atom.parts[0]!) / 2;
  return `<text x="${num(x)}" y="${num(-atom.y + FONT * 0.35)}" textLength="${num(total(atom.parts))}">${body}</text>`;
}

/** 画一个 \chemfig 的参数；不支持的写法返回 null。 */
export function renderChemfig(source: string): string | null {
  // 识别服务会在记号之间插空格：「* 6 ( - = - )」。
  const code = source.replace(/\s+/g, "").replace(/\\(?:left|right)(?=[()[\]])/g, "");
  if (!code || code.length > MAX_CODE) return null;
  try {
    const lead = /^\[([^\],]*)[^\]]*\]/.exec(code);
    const drawing = new Drawing(lead ? code.slice(lead[0].length) : code);
    const base = lead ? direction(lead[1] ?? "", 0, 0) : 0;
    drawing.chain(drawing.atom(0, 0, []), null, base);
    if (drawing.pos !== drawing.code.length) return null;
    const { atoms, bonds, circles } = drawing;
    if (bonds.length === 0 && atoms.every((a) => a.parts.length === 0)) return null;
    const pad = 8;
    const left = Math.min(...atoms.map((a) => a.x - (a.parts.length ? widthOf(a.parts[0]!) / 2 : 0))) - pad;
    const right = Math.max(...atoms.map((a) => a.x - (a.parts.length ? widthOf(a.parts[0]!) / 2 : 0) + total(a.parts))) + pad;
    const top = Math.max(...atoms.map((a) => a.y + (a.parts.length ? 11 : 0))) + pad;
    const bottom = Math.min(...atoms.map((a) => a.y - (a.parts.length ? 11 : 0))) - pad;
    const [w, h] = [right - left, top - bottom];
    return (
      `<svg class="chemfig" role="img" aria-label="${esc(`化学结构式 ${code}`)}" xmlns="http://www.w3.org/2000/svg"` +
      ` viewBox="${num(left)} ${num(-top)} ${num(w)} ${num(h)}" width="${num(w)}" height="${num(h)}"` +
      ` style="vertical-align:middle;max-width:100%;height:auto;color:inherit">` +
      `<g stroke="currentColor" stroke-width="1.5" stroke-linecap="round" fill="none">` +
      circles.map((c) => `<circle cx="${num(c.x)}" cy="${num(-c.y)}" r="${num(c.r)}"/>`).join("") +
      bonds.map(bondLines).join("") +
      `</g><g fill="currentColor" font-family="KaTeX_Main, 'Times New Roman', serif" font-size="${FONT}">` +
      atoms.map(atomTextSvg).join("") +
      `</g></svg>`
    );
  } catch (err) {
    if (err instanceof Unsupported) return null;
    throw err;
  }
}
