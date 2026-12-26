/**
 * 安全表达式语言（v4.0.0）：学生写的控制律、拟合式和公式模型都经过这里。
 * 逐行对应 backend/app/services/pbl/expr.py；两边由共享测试向量核对。
 * 从不使用 eval / new Function：手写分词 + 递归下降 → 小语法树 → 闭包求值。
 */

export const MAX_CHARS = 300;
export const MAX_NODES = 200;
export const MAX_DEPTH = 30;

export const FUNCTIONS: Record<string, [number, number]> = {
  sin: [1, 1],
  cos: [1, 1],
  tan: [1, 1],
  sqrt: [1, 1],
  abs: [1, 1],
  exp: [1, 1],
  log: [1, 1],
  sign: [1, 1],
  min: [2, 6],
  max: [2, 6],
  clamp: [3, 3],
};
export const CONSTANTS: Record<string, number> = { pi: Math.PI, e: Math.E };

const own = (obj: object, key: string): boolean => Object.prototype.hasOwnProperty.call(obj, key);

export type ExprNode =
  | ["num", number]
  | ["var", string]
  | ["neg", ExprNode]
  | ["bin", "+" | "-" | "*" | "/" | "^", ExprNode, ExprNode]
  | ["call", string, ExprNode[]];

export class ExprError extends Error {}
class Domain extends Error {}

const ALIASES: [string, string][] = [
  ["×", "*"],
  ["·", "*"],
  ["÷", "/"],
  ["−", "-"],
  ["（", "("],
  ["）", ")"],
  ["，", ","],
  ["π", "pi"],
];

type Token = ["num" | "name" | "op", string];

function tokens(text: string): Token[] {
  const out: Token[] = [];
  const re =
    /\s*(?:((?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)|([A-Za-z_][A-Za-z0-9_]*)|(\*\*|[-+*/^(),]))/y;
  text = text.replace(/\s+$/, "");
  let pos = 0;
  while (pos < text.length) {
    re.lastIndex = pos;
    const m = re.exec(text);
    if (!m || re.lastIndex === pos) {
      const bad = text.slice(pos).trim().slice(0, 1) || text[pos];
      throw new ExprError(`看不懂「${bad}」：只能用数字、字母变量、+ - * / ^ 和括号`);
    }
    if (m[1] !== undefined) out.push(["num", m[1]]);
    else if (m[2] !== undefined) out.push(["name", m[2]]);
    else out.push(["op", m[3] === "**" ? "^" : m[3]]);
    pos = re.lastIndex;
  }
  return out;
}

class Parser {
  i = 0;
  nodes = 0;
  constructor(private toks: Token[]) {}

  peek(): Token | null {
    return this.i < this.toks.length ? this.toks[this.i] : null;
  }

  take(value: string): boolean {
    const t = this.peek();
    if (t && t[0] === "op" && t[1] === value) {
      this.i++;
      return true;
    }
    return false;
  }

  node(n: ExprNode, depth: number): ExprNode {
    this.nodes++;
    if (this.nodes > MAX_NODES) throw new ExprError("式子太长了，化简一下再写");
    if (depth > MAX_DEPTH) throw new ExprError("括号嵌套太深了，化简一下再写");
    return n;
  }

  sum(depth: number): ExprNode {
    let left = this.term(depth + 1);
    for (;;) {
      if (this.take("+")) left = this.node(["bin", "+", left, this.term(depth + 1)], depth);
      else if (this.take("-")) left = this.node(["bin", "-", left, this.term(depth + 1)], depth);
      else return left;
    }
  }

  term(depth: number): ExprNode {
    let left = this.unary(depth + 1);
    for (;;) {
      if (this.take("*")) left = this.node(["bin", "*", left, this.unary(depth + 1)], depth);
      else if (this.take("/")) left = this.node(["bin", "/", left, this.unary(depth + 1)], depth);
      else {
        const t = this.peek();
        if (t && (t[0] !== "op" || t[1] === "(")) {
          throw new ExprError("两个量之间要写乘号 *，例如 2*x、kp*e");
        }
        return left;
      }
    }
  }

  unary(depth: number): ExprNode {
    if (depth > MAX_DEPTH) throw new ExprError("括号嵌套太深了，化简一下再写");
    if (this.take("-")) return this.node(["neg", this.unary(depth + 1)], depth);
    if (this.take("+")) return this.unary(depth + 1);
    return this.power(depth + 1);
  }

  power(depth: number): ExprNode {
    const base = this.atom(depth + 1);
    if (this.take("^")) return this.node(["bin", "^", base, this.unary(depth + 1)], depth);
    return base;
  }

  atom(depth: number): ExprNode {
    if (depth > MAX_DEPTH) throw new ExprError("括号嵌套太深了，化简一下再写");
    const t = this.peek();
    if (!t) throw new ExprError("式子没写完");
    const [kind, value] = t;
    if (kind === "num") {
      this.i++;
      const n = Number(value);
      if (!Number.isFinite(n)) throw new ExprError("数字太大了");
      return this.node(["num", n], depth);
    }
    if (kind === "name") {
      this.i++;
      if (this.take("(")) {
        if (!own(FUNCTIONS, value)) throw new ExprError(`不认识函数「${value}」`);
        const args: ExprNode[] = [];
        if (!this.take(")")) {
          args.push(this.sum(depth + 1));
          while (this.take(",")) args.push(this.sum(depth + 1));
          if (!this.take(")")) throw new ExprError("括号没配对");
        }
        const [low, high] = FUNCTIONS[value];
        if (args.length < low || args.length > high) {
          const want = low === high ? String(low) : `${low}~${high}`;
          throw new ExprError(`${value} 要 ${want} 个参数，你写了 ${args.length} 个`);
        }
        return this.node(["call", value, args], depth);
      }
      if (own(FUNCTIONS, value)) throw new ExprError(`${value} 后面要跟括号，例如 ${value}(x)`);
      if (value.startsWith("_")) throw new ExprError(`变量名不能以下划线开头：「${value}」`);
      return this.node(["var", value], depth);
    }
    if (value === "(") {
      this.i++;
      const inner = this.sum(depth + 1);
      if (!this.take(")")) throw new ExprError("括号没配对");
      return inner;
    }
    throw new ExprError(`「${value}」前面少了东西`);
  }
}

export function parse(text: unknown): ExprNode {
  if (typeof text !== "string") throw new ExprError("式子应为文字");
  for (const [src, dst] of ALIASES) text = (text as string).split(src).join(dst);
  const body = (text as string).trim();
  if (!body) throw new ExprError("先写出你的式子");
  if (body.length > MAX_CHARS) throw new ExprError(`式子太长了（上限 ${MAX_CHARS} 个字符）`);
  if (body.includes("=")) throw new ExprError("只写等号右边的式子，不要写「u =」");
  const p = new Parser(tokens(body));
  const tree = p.sum(0);
  const left = p.peek();
  if (left) throw new ExprError(left[1] === ")" ? "括号没配对" : `「${left[1]}」多余`);
  return tree;
}

export function variables(tree: ExprNode): Set<string> {
  switch (tree[0]) {
    case "var":
      return new Set([tree[1]]);
    case "neg":
      return variables(tree[1]);
    case "bin":
      return new Set([...variables(tree[2]), ...variables(tree[3])]);
    case "call": {
      const out = new Set<string>();
      for (const a of tree[2]) for (const n of variables(a)) out.add(n);
      return out;
    }
    default:
      return new Set();
  }
}

type Env = Record<string, number>;
type Fn = (env: Env) => number;

const ok = (x: number): number => {
  if (!Number.isFinite(x)) throw new Domain();
  return x;
};

const UNARY: Record<string, (a: number) => number> = {
  sin: Math.sin,
  cos: Math.cos,
  tan: Math.tan,
  sqrt: (a) => {
    if (a < 0) throw new Domain();
    return Math.sqrt(a);
  },
  abs: Math.abs,
  exp: (a) => {
    if (a > 700) throw new Domain();
    return Math.exp(a);
  },
  log: (a) => {
    if (a <= 0) throw new Domain();
    return Math.log(a);
  },
  sign: (a) => (a > 0 ? 1 : a < 0 ? -1 : 0),
};

function pow(a: number, b: number): number {
  if (a === 0 && b < 0) throw new Domain();
  if (a < 0 && !Number.isInteger(b)) throw new Domain();
  return ok(Math.pow(a, b));
}

function build(tree: ExprNode): Fn {
  switch (tree[0]) {
    case "num": {
      const v = tree[1];
      return () => v;
    }
    case "var": {
      const name = tree[1];
      const fallback = own(CONSTANTS, name) ? CONSTANTS[name] : undefined;
      return (env) => {
        if (own(env, name)) return env[name];
        if (fallback === undefined) throw new Domain();
        return fallback;
      };
    }
    case "neg": {
      const inner = build(tree[1]);
      return (env) => -inner(env);
    }
    case "bin": {
      const op = tree[1];
      const a = build(tree[2]);
      const b = build(tree[3]);
      if (op === "+") return (env) => ok(a(env) + b(env));
      if (op === "-") return (env) => ok(a(env) - b(env));
      if (op === "*") return (env) => ok(a(env) * b(env));
      if (op === "/")
        return (env) => {
          const d = b(env);
          const n = a(env);
          if (d === 0) throw new Domain();
          return ok(n / d);
        };
      return (env) => {
        const base = a(env);
        return pow(base, b(env));
      };
    }
    default: {
      const name = tree[1];
      const args = tree[2].map(build);
      if (own(UNARY, name)) {
        const fn = UNARY[name];
        const a0 = args[0];
        return (env) => ok(fn(a0(env)));
      }
      if (name === "min") return (env) => Math.min(...args.map((f) => f(env)));
      if (name === "max") return (env) => Math.max(...args.map((f) => f(env)));
      const [x, lo, hi] = args;
      return (env) => {
        const xv = x(env);
        let l = lo(env);
        let h = hi(env);
        if (l > h) [l, h] = [h, l];
        return xv < l ? l : xv > h ? h : xv;
      };
    }
  }
}

export interface Compiled {
  text: string;
  tree: ExprNode;
  names: Set<string>;
  /** 求值；算不出来（除零、定义域、溢出）返回 null。 */
  (env: Env): number | null;
}

/** 解析并编译；从不抛异常。 */
export function compileExpr(
  text: unknown,
  allowed?: Iterable<string>,
): { fn: Compiled | null; error: string } {
  let tree: ExprNode;
  try {
    tree = parse(text);
  } catch (e) {
    if (e instanceof ExprError) return { fn: null, error: e.message };
    return { fn: null, error: "括号嵌套太深了，化简一下再写" };
  }
  const names = variables(tree);
  if (allowed !== undefined) {
    const ok = new Set(allowed);
    const unknown = [...names].filter((n) => !ok.has(n) && !own(CONSTANTS, n)).sort();
    if (unknown.length) {
      const usable = [...ok].sort().join("、") || "（无）";
      return { fn: null, error: `不认识变量「${unknown.join("、")}」。这里能用的是：${usable}` };
    }
  }
  const run = build(tree);
  const fn = ((env: Env) => {
    try {
      return run(env);
    } catch {
      return null;
    }
  }) as Compiled;
  fn.text = String(text);
  fn.tree = tree;
  fn.names = names;
  return { fn, error: "" };
}

export function evaluate(text: unknown, env: Env): number | null {
  const { fn } = compileExpr(text);
  return fn ? fn(env) : null;
}

// ---------------------------------------------------------------------------
// LaTeX（实时预览）
// ---------------------------------------------------------------------------

const PREC: Record<string, number> = { "+": 1, "-": 1, "*": 2, "/": 2, "^": 4 };
const GREEK = new Set(
  "alpha beta gamma delta epsilon zeta eta theta lambda mu nu xi rho sigma tau phi chi psi omega pi Delta Theta Lambda Phi Omega".split(
    " ",
  ),
);

function nameTex(name: string): string {
  const cut = name.indexOf("_");
  const base = cut < 0 ? name : name.slice(0, cut);
  const sub = cut < 0 ? "" : name.slice(cut + 1);
  const head = GREEK.has(base) ? `\\${base}` : base.length === 1 ? base : `\\mathrm{${base}}`;
  if (sub) return `${head}_{${GREEK.has(sub) ? `\\${sub}` : sub}}`;
  return head;
}

function numTex(v: number): string {
  if (v === Math.PI) return "\\pi";
  if (v === Math.E) return "e";
  if (Number.isInteger(v) && Math.abs(v) < 1e15) return String(v);
  return String(Number(v.toPrecision(10)));
}

function prec(tree: ExprNode): number {
  if (tree[0] === "bin") return PREC[tree[1]];
  if (tree[0] === "neg") return 3;
  return 5;
}

export function toLatex(tree: ExprNode): string {
  switch (tree[0]) {
    case "num":
      return numTex(tree[1]);
    case "var":
      return tree[1] === "e" ? "e" : nameTex(tree[1]);
    case "neg": {
      const inner = toLatex(tree[1]);
      return prec(tree[1]) < 3 ? `-\\left(${inner}\\right)` : `-${inner}`;
    }
    case "call": {
      const args = tree[2].map(toLatex).join(", ");
      const fn = tree[1];
      if (fn === "sqrt") return `\\sqrt{${args}}`;
      if (fn === "abs") return `\\left|${args}\\right|`;
      if (["sin", "cos", "tan", "exp", "log", "min", "max"].includes(fn)) {
        return `${fn === "log" ? "\\ln" : `\\${fn}`}\\left(${args}\\right)`;
      }
      return `\\operatorname{${fn}}\\left(${args}\\right)`;
    }
    default: {
      const [, op, a, b] = tree;
      if (op === "/") return `\\frac{${toLatex(a)}}{${toLatex(b)}}`;
      if (op === "^") {
        let base = toLatex(a);
        if (prec(a) <= 4) base = `\\left(${base}\\right)`;
        return `{${base}}^{${toLatex(b)}}`;
      }
      let left = toLatex(a);
      let right = toLatex(b);
      if (prec(a) < PREC[op]) left = `\\left(${left}\\right)`;
      if (prec(b) < PREC[op] || (prec(b) === PREC[op] && op === "-")) right = `\\left(${right}\\right)`;
      const sym = op === "*" ? "\\cdot " : op;
      return `${left}${sym}${right}`;
    }
  }
}

/** 学生输入框下方的实时预览：能解析就给 LaTeX，否则给中文错误。 */
export function previewExpr(text: string, allowed?: Iterable<string>): { latex: string; error: string } {
  if (!text.trim()) return { latex: "", error: "" };
  const { fn, error } = compileExpr(text, allowed);
  return fn ? { latex: toLatex(fn.tree), error: "" } : { latex: "", error };
}
