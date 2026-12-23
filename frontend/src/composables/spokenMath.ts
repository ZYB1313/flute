/**
 * V3.5.0 高数口述 → LaTeX 的语法解析器（纯本地、确定性）。
 *
 * 与 useFormulaParse 的分工：这里只认「整句都读得懂」的数学口述，读不懂就返回空，
 * 由旧解析器兜底。难点不在词汇而在范围——「x 加 1 分之 x 减 1」谁除以谁，
 * 所以范围规则集中写在 `sum()` 一处：
 *
 * * 「N 分之」「…分之一」是固定说法，只管紧挨着的那一项（1 加 x 分之一 = 1+1/x）；
 * * 其余「A 分之 B」中 A、B 都尽量取整段和式（1 减 q 分之 a 减 b = (a−b)/(1−q)）；
 * * 前面已经出现过分数时不再往前吞（x 分之 1 加 y 分之 1）。
 *
 * 有歧义处记为「可翻转」，用 flip 再读一遍得到第二候选，不替学生猜死。
 */

class Unreadable extends Error {}

type Kind = "num" | "atom" | "sum" | "prod" | "frac" | "fn" | "group" | "diff" | "neg";

interface Node {
  tex: string;
  kind: Kind;
  /** 函数值的拆解：平方要写到函数名上（sin²x）。 */
  fn?: { name: string; arg: string };
  /** 由「除以 / 比」得到的分数，范围可能要扩大到整段和式。 */
  div?: { num: string; den: string };
}

type TokenType =
  | "num" | "var" | "func" | "diff" | "plus" | "times" | "div" | "neg" | "pm" | "over"
  | "open" | "close" | "paren" | "root" | "under" | "nroot" | "of" | "square" | "power" | "prime"
  | "abs" | "factorial" | "whole" | "extract" | "logbase" | "logof" | "from" | "upto" | "sup"
  | "sub" | "bar" | "partial" | "tex";

interface Token {
  t: TokenType;
  v: string;
  /** 汉字「一」：「…分之一」是固定说法。 */
  cn?: boolean;
}

const FUNCS = [
  "arcsin", "arccos", "arctan", "arccot", "sinh", "cosh", "tanh", "sin", "cos", "tan", "cot", "sec",
  "csc", "ln", "lg", "log", "exp",
];
const GREEK_NAMES = [
  "alpha", "beta", "gamma", "theta", "lambda", "omega", "sigma", "varphi", "phi", "rho", "tau", "mu",
  "xi", "eta", "pi",
];

/** 词表按长度降序匹配；值为 LaTeX 或空。 */
const WORDS: [string, TokenType, string][] = (
  [
    ["正弦", "func", "\\sin"], ["余弦", "func", "\\cos"], ["正切", "func", "\\tan"],
    ["余切", "func", "\\cot"], ["反正切", "func", "\\arctan"], ["反正弦", "func", "\\arcsin"],
    ["反余弦", "func", "\\arccos"], ["自然对数", "func", "\\ln"],
    ["派", "var", "\\pi"], ["π", "var", "\\pi"], ["圆周率", "var", "\\pi"],
    ["阿尔法", "var", "\\alpha"], ["贝塔", "var", "\\beta"], ["伽马", "var", "\\gamma"],
    ["西塔", "var", "\\theta"], ["θ", "var", "\\theta"], ["拉姆达", "var", "\\lambda"],
    ["欧米伽", "var", "\\omega"], ["缪", "var", "\\mu"], ["西格马", "var", "\\sigma"],
    ["克西", "var", "\\xi"], ["ξ", "var", "\\xi"], ["艾普西龙", "var", "\\varepsilon"],
    ["伊普西龙", "var", "\\varepsilon"], ["α", "var", "\\alpha"], ["β", "var", "\\beta"],
    ["λ", "var", "\\lambda"], ["ω", "var", "\\omega"], ["φ", "var", "\\varphi"],
    ["正无穷大", "var", "+\\infty"], ["负无穷大", "var", "-\\infty"], ["正无穷", "var", "+\\infty"],
    ["负无穷", "var", "-\\infty"], ["无穷大", "var", "\\infty"], ["无穷", "var", "\\infty"],
    ["∞", "var", "\\infty"],
    ["加上", "plus", "+"], ["加", "plus", "+"], ["+", "plus", "+"], ["减去", "plus", "-"],
    ["减", "plus", "-"], ["-", "plus", "-"], ["−", "plus", "-"], ["加减", "plus", "\\pm"],
    ["加或减", "plus", "\\pm"], ["±", "plus", "\\pm"], ["一直加到", "upto", ""], ["加到", "upto", ""],
    ["加点点点加到", "upto", ""],
    ["乘以", "times", ""], ["乘上", "times", ""], ["乘", "times", ""], ["*", "times", ""],
    ["×", "times", ""], ["·", "times", ""], ["倍的", "times", ""], ["倍", "times", ""],
    ["除以", "div", ""], ["比上", "div", ""], ["比", "div", ""], ["/", "div", "tight"], ["÷", "div", ""],
    ["负的", "neg", "outer"], ["负", "neg", ""], ["正负", "pm", ""], ["分之", "over", ""],
    ["左括号", "open", ""], ["(", "open", ""], ["[", "open", ""], ["右括号", "close", ""],
    ["反括号", "close", ""], [")", "close", ""], ["]", "close", ""], ["括号", "paren", ""],
    ["次根号", "nroot", ""], ["根号", "root", ""], ["√", "root", ""], ["里面", "under", ""],
    ["底下", "under", ""], ["下面", "under", ""], ["下", "under", ""], ["里", "under", ""],
    ["平方", "square", "2"], ["方", "square", "2"], ["²", "square", "2"], ["立方", "square", "3"],
    ["³", "square", "3"], ["次方", "power", ""], ["次幂", "power", ""], ["的", "of", ""],
    ["一撇", "prime", "'"], ["撇", "prime", "'"], ["'", "prime", "'"], ["′", "prime", "'"],
    ["两撇", "prime", "''"], ["二撇", "prime", "''"], ["三撇", "prime", "'''"],
    ["绝对值", "abs", ""], ["阶乘", "factorial", ""], ["!", "factorial", ""], ["的和的", "whole", ""],
    ["的差的", "whole", ""], ["整体的", "whole", ""], ["的整体", "whole", ""], ["整体", "whole", ""],
    ["开平方", "extract", "2"], ["开根号", "extract", "2"], ["开方", "extract", "2"], ["的算术平方根", "extract", "2"], ["的平方根", "extract", "2"],
    ["的立方根", "extract", "3"],
    ["为底", "logbase", ""], ["的对数", "logof", ""], ["以", "from", ""], ["^", "sup", ""],
    ["_", "sub", ""], ["|", "bar", ""], ["偏", "partial", ""],
    ["零", "num", "0"], ["〇", "num", "0"],
  ] as [string, TokenType, string][]
).sort((a, b) => b[0].length - a[0].length);

const CN_DIGIT: Record<string, number> = {
  零: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9,
};

function cnNumber(text: string): string {
  const [whole, dec] = text.split("点");
  let total = 0;
  let digit = 0;
  for (const ch of whole!) {
    if (ch in CN_DIGIT) digit = CN_DIGIT[ch]!;
    else {
      total += (digit || 1) * (ch === "十" ? 10 : ch === "百" ? 100 : 1000);
      digit = 0;
    }
  }
  const tail = dec ? `.${[...dec].map((c) => CN_DIGIT[c] ?? "").join("")}` : "";
  return `${total + digit}${tail}`;
}

function tokenize(text: string): Token[] {
  const out: Token[] = [];
  let i = 0;
  const rest = (): string => text.slice(i);
  /** ξ1、alpha2：希腊字母后的数字是下标（π、∞ 除外）。 */
  const greekIndex = (): void => {
    const last = out.at(-1)!;
    const digits = /^\d{1,2}(?!\d|次方|次幂|\.)/.exec(rest())?.[0];
    if (!digits || !/^\\(?!pi$|infty$)[a-z]+$/i.test(last.v) || last.t !== "var") return;
    last.v += `_{${digits}}`;
    i += digits.length;
  };
  while (i < text.length) {
    const word = WORDS.find(([w]) => text.startsWith(w, i));
    const number = /^\d+(?:\.\d+)?/.exec(rest())?.[0];
    if (number) {
      out.push({ t: "num", v: number });
      i += number.length;
      continue;
    }
    const root = /^([二三四五六七八九n\d])次根号/.exec(rest());
    if (root) {
      out.push({ t: "nroot", v: root[1]! in CN_DIGIT ? String(CN_DIGIT[root[1]!]) : root[1]! });
      i += root[0].length;
      continue;
    }
    const extract = /^开([二三四五六七八九n\d])次(?:方|根号?)/.exec(rest());
    if (extract) {
      out.push({ t: "extract", v: extract[1]! in CN_DIGIT ? String(CN_DIGIT[extract[1]!]) : extract[1]! });
      i += extract[0].length;
      continue;
    }
    if (word) {
      out.push({ t: word[1], v: word[2] });
      i += word[0].length;
      greekIndex();
      continue;
    }
    const cn = /^[零一二两三四五六七八九十百千]+(?:点[零一二三四五六七八九]+)?/.exec(rest())?.[0];
    if (cn) {
      out.push({ t: "num", v: cnNumber(cn), cn: cn === "一" });
      i += cn.length;
      continue;
    }
    const lower = rest().toLowerCase();
    const func = FUNCS.find((f) => lower.startsWith(f));
    if (func) {
      out.push({ t: "func", v: `\\${func}` });
      i += func.length;
      continue;
    }
    const delta = /^(?:delta|德尔塔|Δ|△)([a-zA-Z]?)/.exec(rest());
    if (delta) {
      out.push({ t: "var", v: delta[1] ? `\\Delta ${delta[1]}` : "\\delta" });
      i += delta[0].length;
      continue;
    }
    const greek = GREEK_NAMES.find((g) => rest().startsWith(g));
    if (greek) {
      out.push({ t: "var", v: `\\${greek}` });
      i += greek.length;
      greekIndex();
      continue;
    }
    const diff = /^d([xyztuvrsw]|θ)/.exec(rest());
    if (diff) {
      out.push({ t: "diff", v: diff[1] === "θ" ? "\\theta" : diff[1]! });
      i += diff[0].length;
      continue;
    }
    // a1、x0：数字紧跟字母是下标；「x3次方」里的 3 是指数。
    const index = /^([a-zA-Z])(\d{1,2})(?!\d|次方|次幂|\.)/.exec(rest());
    if (index && !/[ef]/.test(index[1]!)) {
      out.push({ t: "var", v: `${index[1]}_{${index[2]}}` });
      i += index[0].length;
      continue;
    }
    // an、sn、xn：数列的通项（前后都不是字母时）。
    const term = /^([asxubcST])n(?![a-zA-Z])/.exec(rest());
    if (term && !/[a-zA-Z]/.test(text[i - 1] ?? "")) {
      out.push({ t: "var", v: `${term[1] === "s" ? "S" : term[1]}_{n}` });
      i += 2;
      continue;
    }
    if (/[a-zA-Z]/.test(text[i]!)) {
      out.push({ t: "var", v: text[i]! });
      i += 1;
      continue;
    }
    throw new Unreadable();
  }
  return out;
}

interface Mode {
  /** 可翻转的范围判断取另一种读法。 */
  flip: boolean;
  /** 极限里的「1 减 cosx 除以 x」几乎总是整段相除。 */
  limit: boolean;
}

class Reader {
  private pos = 0;
  private depth = 0;
  constructor(
    private readonly tokens: Token[],
    private readonly mode: Mode,
  ) {}

  read(): Node {
    const out = this.sum();
    if (this.pos < this.tokens.length) throw new Unreadable();
    return out;
  }

  private peek(ahead = 0): Token | undefined {
    return this.tokens[this.pos + ahead];
  }

  private take(t: TokenType): Token | null {
    const hit = this.peek();
    if (hit?.t !== t) return null;
    this.pos += 1;
    return hit;
  }

  private attempt<T>(read: () => T | null): T | null {
    const at = this.pos;
    const depth = this.depth;
    try {
      const out = read();
      if (out !== null) return out;
    } catch (err) {
      if (!(err instanceof Unreadable)) throw err;
    }
    this.pos = at;
    this.depth = depth;
    return null;
  }

  // ---- 和式：范围判断都在这里 ----------------------------------------------

  /** scope=root 时遇到非固定说法的「分之」就停，让整个根式当分母。 */
  private sum(scope: "all" | "root" | "tightroot" = "all"): Node {
    let items: { op: string; node: Node }[] = [];
    let fractions = 0;
    // 「负的 A 分之 B」：负号管整个分数，不进分母。
    const outer = this.peek()?.v === "outer";
    let op = this.sign();
    for (;;) {
      let node = this.product();
      const over = this.peek();
      if (over?.t === "over") {
        const next = this.peek(1);
        const numeric = node.kind === "num";
        const fixed = (numeric && node.tex !== "1") || !!next?.cn;
        // 没说「下」的「根号 x 分之一」读作 1/√x；说了「下」才可能是 √(1/x)。
        if (scope === "tightroot" || (scope === "root" && !fixed)) {
          items.push({ op, node });
          return this.join(items);
        }
        this.pos += 1;
        const joined = items.length > 0 && fractions === 0 && !next?.cn && (!numeric || node.tex === "1");
        const wideDen = joined !== (this.mode.flip && items.length > 0 && fractions === 0);
        let den = node.tex;
        if (wideDen) {
          const parts = [...items, { op, node }];
          if (outer) parts[0]!.op = "";
          den = this.join(parts).tex;
          items = [];
          op = outer ? "-" : "";
        }
        let num: Node;
        if (next?.t === "num" && ((numeric && !wideDen) || next.cn)) {
          this.pos += 1;
          num = { tex: next.v, kind: "num" };
          // 「二分之一减 cos2x」：默认 1/2−cos2x，另一种读法是整段作分子。
          if (this.mode.flip && this.peek()?.t === "plus" && !this.overAhead() && !this.constantAhead()) {
            const terms = [{ op: "", node: num }];
            for (let sign = this.take("plus"); sign; sign = this.take("plus")) {
              terms.push({ op: sign.v, node: this.product() });
            }
            num = this.join(terms);
          }
        } else {
          const lead = this.sign();
          num = this.product();
          if (lead) num = { tex: lead + num.tex, kind: "neg" };
          const wide = (wideDen || !numeric) && !this.overAhead() && !this.constantAhead();
          if (wide !== (this.mode.flip && !wideDen && this.peek()?.t === "plus")) {
            const terms = [{ op: "", node: num }];
            for (let sign = this.take("plus"); sign; sign = this.take("plus")) {
              terms.push({ op: sign.v, node: this.product() });
            }
            num = this.join(terms);
          }
        }
        node = this.more({ tex: `\\frac{${num.tex}}{${den}}`, kind: "frac" });
        fractions += 1;
      }
      items.push({ op, node });
      if (this.take("upto")) {
        items.push({ op: "+", node: { tex: "\\cdots", kind: "atom" } });
        op = "+";
        continue;
      }
      // 「根号 n 加 1 减 根号 n」：没说「下」时只把紧跟的常数收进根号。
      if (scope === "tightroot" && !(this.peek()?.t === "plus" && this.peek(1)?.t === "num")) break;
      if (scope === "tightroot" && items.length > 1) break;
      const sign = this.take("plus");
      if (!sign) break;
      op = sign.v;
    }
    return this.suffix(this.widenDivision(items));
  }

  /** 「f(b) 减 f(a) 除以 b 减 a」：除号两侧都是和式时，读作整段相除。 */
  private widenDivision(items: { op: string; node: Node }[]): Node {
    const at = items.findIndex((i) => i.node.div);
    const only = at >= 0 && items.filter((i) => i.node.div || i.node.kind === "frac").length === 1;
    if (only && at > 0) {
      const after = items.length - 1 - at;
      const whole = after > 0 || this.mode.limit;
      if (whole !== this.mode.flip) {
        const { num, den } = items[at]!.node.div!;
        const top = [...items.slice(0, at), { op: items[at]!.op, node: { tex: num, kind: "atom" as Kind } }];
        const bottom = [{ op: "", node: { tex: den, kind: "atom" as Kind } }, ...items.slice(at + 1)];
        return { tex: `\\frac{${this.join(top).tex}}{${this.join(bottom).tex}}`, kind: "frac" };
      }
    }
    return this.join(items);
  }

  private join(items: { op: string; node: Node }[]): Node {
    if (items.length === 1 && !items[0]!.op) return items[0]!.node;
    const tex = items
      .map((i, at) => (at > 0 ? ` ${i.op} ` : i.op + (i.op.startsWith("\\") ? " " : "")) + i.node.tex)
      .join("");
    return { tex, kind: items.length === 1 ? "neg" : "sum" };
  }

  /** 作用于整段和式的后缀：的绝对值、开三次方、的和的平方。 */
  private suffix(node: Node): Node {
    for (;;) {
      if (this.peek()?.t === "of" && this.peek(1)?.t === "abs") {
        this.pos += 2;
        node = { tex: `|${node.tex}|`, kind: "group" };
      } else if (this.peek()?.t === "extract") {
        const n = this.take("extract")!.v;
        node = { tex: `\\sqrt${n === "2" ? "" : `[${n}]`}{${node.tex}}`, kind: "atom" };
      } else if (this.take("whole")) {
        node = this.postfix(node.kind === "group" ? node : wrap(node));
        node = this.more(node);
      } else return node;
    }
  }

  private sign(): string {
    if (this.take("pm")) return "\\pm";
    const hit = this.peek();
    if (hit?.t === "neg" || (hit?.t === "plus" && hit.v !== "\\pm")) {
      this.pos += 1;
      return hit.t === "neg" || hit.v === "-" ? "-" : "";
    }
    return "";
  }

  /** 后面还有「分之」：说明加号另起一个分数，分子不能再往后吞。 */
  private overAhead(): boolean {
    let level = 0;
    for (let i = this.pos; i < this.tokens.length; i += 1) {
      const t = this.tokens[i]!.t;
      if (t === "open") level += 1;
      if ((t === "close" || t === "paren") && level-- <= 0) return false;
      if (t === "over") return true;
    }
    return false;
  }

  /** 「…加 C」是积分常数，不属于前面的分子、绝对值。 */
  private constantAhead(): boolean {
    const [sign, c, end] = [this.peek(), this.peek(1), this.peek(2)];
    return sign?.t === "plus" && c?.v === "C" && !end;
  }

  // ---- 乘积 -----------------------------------------------------------------

  private product(): Node {
    return this.more(this.factor());
  }

  private starts(): boolean {
    const t = this.peek()?.t;
    if (t === "paren") return this.depth === 0;
    return !!t && ["num", "var", "func", "diff", "open", "root", "nroot", "abs", "from", "partial"].includes(t)
      || (t === "bar" && !this.inBar);
  }

  private inBar = false;

  /** 把后续因子接到 left 上：并列、乘、除以。 */
  private more(left: Node): Node {
    for (;;) {
      if (this.take("times")) {
        const neg = this.peek()?.t === "neg" && this.take("neg");
        const right = this.factor();
        left = multiply(left, neg ? { tex: `(-${right.tex})`, kind: "group" } : right);
        continue;
      }
      const div = this.peek();
      if (div?.t === "div") {
        this.pos += 1;
        const neg = !!this.take("neg");
        let right = this.factor();
        while (!div.v && this.starts()) right = multiply(right, this.factor());
        const num = strip(left);
        const den = (neg ? "-" : "") + strip(right);
        left = { tex: `\\frac{${num}}{${den}}`, kind: "frac" };
        if (!div.v) left.div = { num, den };
        continue;
      }
      if (!this.starts()) return left;
      // 「二分之一 3」这类数字紧跟数字不是乘法。
      if (this.peek()!.t === "num" && left.kind === "num") throw new Unreadable();
      left = multiply(left, this.factor());
    }
  }

  // ---- 因子与后缀 -------------------------------------------------------------

  private factor(): Node {
    const at = this.peek();
    if (!at) throw new Unreadable();
    this.pos += 1;
    switch (at.t) {
      case "num":
        return this.postfix({ tex: at.v, kind: "num" });
      case "var":
        return this.postfix(this.variable(at.v));
      case "diff":
        return { tex: `\\mathrm{d}${at.v.startsWith("\\") ? "" : ""}${at.v}`, kind: "diff" };
      case "partial": {
        const top = this.take("var");
        if (!top) throw new Unreadable();
        this.take("div");
        if (!this.take("partial")) throw new Unreadable();
        const bottom = this.take("var");
        if (!bottom) throw new Unreadable();
        return { tex: `\\frac{\\partial ${top.v}}{\\partial ${bottom.v}}`, kind: "frac" };
      }
      case "func":
        return this.func(at.v);
      case "open":
      case "paren": {
        this.depth += 1;
        const inner = this.sum();
        this.depth -= 1;
        if (!this.take("close") && !this.take("paren")) throw new Unreadable();
        return this.postfix({ tex: `\\left(${inner.tex}\\right)`, kind: "group" });
      }
      case "bar": {
        this.inBar = true;
        const inner = this.sum();
        this.inBar = false;
        if (!this.take("bar")) throw new Unreadable();
        return this.postfix({ tex: `|${inner.tex}|`, kind: "group" });
      }
      case "abs":
        return this.absolute();
      case "root":
      case "nroot": {
        const under = this.take("under");
        const grouped = this.peek()?.t === "open" || this.peek()?.t === "paren";
        const body = grouped ? this.factor() : this.sum(under ? "root" : "tightroot");
        return { tex: `\\sqrt${at.t === "nroot" ? `[${at.v}]` : ""}{${strip(body)}}`, kind: "atom" };
      }
      case "from": {
        const base = this.sum();
        if (!this.take("logbase")) throw new Unreadable();
        this.take("of");
        const arg = this.sum();
        if (!this.take("logof")) throw new Unreadable();
        return fn(`\\log_{${base.tex}}`, argument(arg));
      }
      default:
        throw new Unreadable();
    }
  }

  private absolute(): Node {
    const items = [{ op: this.sign(), node: this.product() }];
    while (this.peek()?.t === "plus" && !this.constantAhead()) {
      items.push({ op: this.take("plus")!.v, node: this.product() });
    }
    return { tex: `|${this.join(items).tex}|`, kind: "group" };
  }

  /** f(x)、f 撇 x、fx；其余字母只是量。 */
  private variable(name: string): Node {
    const primes = this.take("prime")?.v ?? "";
    if (/^[fgF]$/.test(name)) {
      const next = this.peek();
      if (next?.t === "open" || next?.t === "paren") {
        const inner = this.factor();
        return { tex: `${name}${primes}${inner.tex}`, kind: "atom" };
      }
      if (next && (next.t === "num" || (next.t === "var" && (primes || next.v === "x")))) {
        this.pos += 1;
        return { tex: `${name}${primes}\\left(${next.v}\\right)`, kind: "atom" };
      }
    }
    return { tex: name + primes, kind: "atom" };
  }

  /** 函数参数：数字、字母连写，或一个括号/根式/绝对值；遇到运算或下一个函数即止。 */
  private func(name: string): Node {
    let power = "";
    if (this.peek()?.t === "of" && this.peek(1)?.t === "square") this.pos += 1;
    const square = this.take("square");
    if (square) power = square.v;
    else {
      power =
        this.attempt(() => {
          this.take("of");
          const n = this.take("num") ?? this.take("var");
          return n && this.take("power") ? n.v : null;
        }) ?? (this.take("sup") ? (this.take("num")?.v ?? "") : "");
    }
    this.take("of");
    const first = this.peek();
    if (!first) throw new Unreadable();
    const head = `${name}${power ? `^{${power}}` : ""}`;
    if (["open", "paren", "abs", "root", "nroot", "bar"].includes(first.t)) {
      let arg: Node;
      if (first.t === "abs") {
        this.pos += 1;
        arg = { tex: `|${this.factor().tex}|`, kind: "group" };
      } else arg = this.factorNoOf();
      return this.powered(fn(head, arg.kind === "atom" ? arg.tex : arg.tex));
    }
    let arg: Node | null = null;
    for (;;) {
      const t = this.peek();
      const chain = t && (t.t === "num" || (t.t === "var" && !(arg && t.v === "e")));
      if (!chain) break;
      if (arg && t.t === "num") break;
      const piece = t.v === "e" ? this.factor() : this.factorNoOf();
      arg = arg ? multiply(arg, piece) : piece;
    }
    if (!arg) throw new Unreadable();
    // sin 二分之 x、arctan x 分之一：固定说法的分数收进参数；cosx 分之 sinx 则不收。
    const next = this.peek(1);
    if (this.peek()?.t === "over" && (arg.kind === "num" || next?.cn)) {
      this.pos += 1;
      const num =
        next?.t === "num" && (next.cn || arg.kind === "num") && this.peek(1)?.t !== "var"
          ? { tex: this.take("num")!.v }
          : this.factorNoOf();
      arg = { tex: `\\frac{${num.tex}}{${arg.tex}}`, kind: "frac" };
    }
    return this.powered(fn(head, argument(arg)));
  }

  /** 「sinx 的平方」作用于函数值；「sin x 平方」只作用于 x。 */
  private powered(node: Node): Node {
    if (this.peek()?.t !== "of") return node;
    return this.postfix(node);
  }

  private noOf = false;
  private factorNoOf(): Node {
    this.noOf = true;
    try {
      return this.factor();
    } finally {
      this.noOf = false;
    }
  }

  private postfix(node: Node): Node {
    const noOf = this.noOf;
    this.noOf = false;
    for (;;) {
      const at = this.peek();
      if (!at) return node;
      if (at.t === "square") {
        this.pos += 1;
        node = raise(node, at.v);
      } else if (at.t === "factorial") {
        this.pos += 1;
        node = { tex: `${node.tex}!`, kind: "atom" };
      } else if (at.t === "prime" && node.kind === "group") {
        this.pos += 1;
        node = { tex: node.tex + at.v, kind: "atom" };
      } else if (at.t === "sup" || at.t === "sub") {
        this.pos += 1;
        const neg = this.take("plus")?.v === "-" ? "-" : "";
        const e = this.peek();
        if (!e || !["num", "var", "open"].includes(e.t)) throw new Unreadable();
        this.pos += 1;
        let tex = e.v;
        if (e.t === "open") {
          tex = this.sum().tex;
          if (!this.take("close")) throw new Unreadable();
        }
        node = at.t === "sup" ? raise(node, neg + tex) : { tex: `${node.tex}_{${neg}${tex}}`, kind: "atom" };
      } else if (at.t === "of" && !noOf) {
        const next = this.peek(1);
        if (next?.t === "square" || next?.t === "factorial") {
          this.pos += 1;
          continue;
        }
        const exponent = this.exponent(true);
        if (exponent === null) return node;
        node = raise(node, exponent);
      } else {
        const exponent = at.t === "num" || node.tex === "e" ? this.exponent(false) : null;
        if (exponent === null) return node;
        node = raise(node, exponent);
      }
    }
  }

  /** 「的 n 减 1 次方」「三次方」。 */
  private exponent(of: boolean): string | null {
    return this.attempt(() => {
      if (of && !this.take("of")) return null;
      const depth = this.depth;
      const body = this.sum();
      this.depth = depth;
      return this.take("power") ? strip(body) : null;
    });
  }
}

function wrap(node: Node): Node {
  return { tex: `\\left(${node.tex}\\right)`, kind: "group" };
}

/** 去掉单独一组括号：分数线、根号、指数位置本身就有括号的作用。 */
function strip(node: Node): string {
  const inner = /^\\left\((.*)\\right\)$/s.exec(node.tex)?.[1];
  return node.kind === "group" && inner !== undefined && !inner.includes("\\right)") ? inner : node.tex;
}

function fn(name: string, arg: string): Node {
  return { tex: `${name}${/^[a-zA-Z0-9\\]/.test(arg) && !arg.startsWith("\\") ? " " : ""}${arg}`, kind: "fn", fn: { name, arg } };
}

function argument(node: Node): string {
  return ["sum", "neg", "frac"].includes(node.kind) ? wrap(node).tex : node.tex;
}

function raise(base: Node, exponent: string): Node {
  if (base.fn && !base.fn.name.includes("^") && !base.fn.name.startsWith("\\log_")) {
    return fn(`${base.fn.name}^{${exponent}}`, base.fn.arg);
  }
  const body = ["num", "atom", "group"].includes(base.kind) ? base : wrap(base);
  return { tex: `${body.tex}^{${exponent}}`, kind: "atom" };
}

function multiply(a: Node, b: Node): Node {
  const right = b.kind === "sum" || b.kind === "neg" ? wrap(b) : b;
  const digits = /\d$/.test(a.tex) && /^\d/.test(right.tex);
  const glue = digits ? " \\times " : b.kind === "diff" ? "\\," : /\\[a-zA-Z]+$/.test(a.tex) ? " " : "";
  return { tex: `${a.tex}${glue}${right.tex}`, kind: a.kind === "diff" ? "diff" : "prod" };
}

// ---------------------------------------------------------------------------
// 句式：积分 / 极限 / 求和 / 导数
// ---------------------------------------------------------------------------

const TO = "(?:趋近于|趋向于|趋于|趋向|→|->)";
const POINT = "(?:正无穷大?|负无穷大?|无穷大?|∞|\\d+|[零一二三]|负[一1]|[a-zA-Z]0?|派)";

function expression(text: string, mode: Mode): string {
  if (!text) throw new Unreadable();
  return new Reader(tokenize(text), mode).read().tex;
}

/** 从 text 开头取一个「界」：能让剩余部分也读得通的最短前缀。 */
function bound(
  text: string,
  mode: Mode,
  body: (rest: string) => string,
): { value: string; rest: string } {
  for (let cut = 1; cut <= text.length; cut += 1) {
    if (/\d$/.test(text.slice(0, cut)) && /^[\d.]/.test(text.slice(cut))) continue;
    if (/^(?:分之|平方|次方|立方|的|大)/.test(text.slice(cut))) continue;
    try {
      return { value: expression(text.slice(0, cut), mode), rest: body(text.slice(cut)) };
    } catch (err) {
      if (!(err instanceof Unreadable)) throw err;
    }
  }
  throw new Unreadable();
}

function integrand(text: string, mode: Mode): string {
  const own = /^(.*?)d([a-zA-Zθ])$/.exec(text);
  if (own) {
    const body = own[1] ? expression(own[1], mode) : "";
    return `${term(body)}\\,\\mathrm{d}${own[2] === "θ" ? "\\theta" : own[2]}`;
  }
  const body = expression(text, mode);
  const letters = body.replace(/\\[a-zA-Z]+/g, " ");
  const variable = [..."xtuyrsvz"].find((v) => letters.includes(v)) ?? (body.includes("\\theta") ? "\\theta" : "x");
  return `${term(body)}\\,\\mathrm{d}${variable}`;
}

/** 大型运算符后面跟和式要加括号。 */
function term(tex: string): string {
  let level = 0;
  for (let i = 0; i < tex.length; i += 1) {
    const ch = tex[i]!;
    if ("{(".includes(ch)) level += 1;
    else if ("})".includes(ch)) level -= 1;
    else if (level === 0 && i > 0 && "+-".includes(ch)) return `\\left(${tex}\\right)`;
  }
  return tex;
}

/** 「二分之一乘」「uv 减」：大型运算符前面的部分。 */
function lead(text: string, mode: Mode): string {
  if (!text) return "";
  const m = /^(.*?)(加上?|减去?|乘以?|\+|-)?$/.exec(text)!;
  if (!m[1]) return m[2]?.startsWith("减") || m[2] === "-" ? "-" : "";
  const head = m[1] === "负" ? "-" : expression(m[1], mode);
  if (m[2]?.startsWith("加") || m[2] === "+") return `${head}+`;
  if (m[2]?.startsWith("减") || m[2] === "-") return `${head}-`;
  return head === "-" ? "-" : term(head);
}

function side(text: string, mode: Mode): string {
  let m = /^(.+?)的?不定积分$/.exec(text);
  if (m) return `\\int ${integrand(m[1]!, mode)}`;

  // 从 a 到 b（对）F（的）积分
  m = /^(.*?)从?([^从]+?)到(.+?)的?定?积分$/.exec(text.includes("从") ? "" : text);
  const spanned = /^(.*)从([^从到]+)到(.+)$/.exec(text) ?? (m ? /^()(.+?)到(.+)$/.exec(text) : null);
  // 从 a 到 b 的积分 F dx
  const early = /^从(.+?)到(.+?)的?定?积分(.+d[a-zθ])$/.exec(text);
  if (early) return side(`积分从${early[1]}到${early[2]}${early[3]}`, mode);
  const inside = /^(.+)在(.+?)到(.+?)上?的?定?积分$/.exec(text);
  if (inside) {
    return `\\int_{${expression(inside[2]!, mode)}}^{${expression(inside[3]!, mode)}}${integrand(inside[1]!, mode)}`;
  }
  if (spanned && /积分$/.test(text)) {
    const [, before, low, after] = spanned as unknown as [string, string, string, string];
    const tail = after.replace(/(?:上|区间)?的?定?积分$/, "");
    const lower = expression(low, mode);
    if (!tail.includes("对")) {
      // F 从 a 到 b 的积分
      if (before && !/(?:乘以?|加|减|负|倍)$/.test(before)) {
        const f = before.replace(/[在的]$/, "");
        return `\\int_{${lower}}^{${expression(tail, mode)}}${integrand(f, mode)}`;
      }
    }
    const { value, rest } = bound(tail, mode, (r) => integrand(r.replace(/^[上对]+/, ""), mode));
    return `${lead(before, mode)}\\int_{${lower}}^{${value}}${rest}`;
  }

  // 积分（从 a 到 b）F dx
  m = /^(.*?)(?:积分|∫)(.+)$/.exec(text);
  if (m) {
    const head = lead(m[1]!, mode);
    const limits = /^从?(.+?)到(.+)$/.exec(m[2]!);
    if (limits) {
      const lower = expression(limits[1]!, mode);
      const { value, rest } = bound(limits[2]!, mode, (r) => integrand(r.replace(/^[上对]+/, ""), mode));
      return `${head}\\int_{${lower}}^{${value}}${rest}`;
    }
    if (!/d[a-zA-Zθ]/.test(m[2]!)) throw new Unreadable();
    const body = /^(.*?d[a-zA-Zθ])(.*)$/.exec(m[2]!)!;
    return `${head}\\int ${integrand(body[1]!, mode)}${body[2] ? sideTail(body[2], mode) : ""}`;
  }

  // 求和
  m = /^(?:求和|对)?([a-z])从(.+?)到(.+?)(?:的?求和|的和)?$/.exec(text);
  if (m && /求和|的和$/.test(text)) {
    const lower = expression(m[2]!, mode);
    const { value, rest } = bound(m[3]!, mode, (r) => term(expression(r, mode)));
    return `\\sum_{${m[1]}=${lower}}^{${value}}${rest}`;
  }
  m = /^(.+?)[，,]?([a-z])从(.+?)到(.+?)的?(?:求和|的和)$/.exec(text);
  if (m) {
    const [low, high] = [expression(m[3]!, mode), expression(m[4]!, mode)];
    return `\\sum_{${m[2]}=${low}}^{${high}}${term(expression(m[1]!, mode))}`;
  }

  // 导数
  m = /^(.+?)在(.+?)(?:处|点|时)的?导数$/.exec(text);
  if (m) {
    const name = /^([a-zA-Z])(?:\(x\)|x)?$/.exec(m[1]!)?.[1];
    if (!name) throw new Unreadable();
    return `${name}'\\left(${expression(m[2]!, mode)}\\right)`;
  }
  m = /^(.+?)对([a-zθ])的?求?(偏)?([一二三两])?阶?(偏)?(?:导数?|微分)$/.exec(text);
  if (m) {
    const d = m[3] || m[5] ? "\\partial " : "\\mathrm{d}";
    const n = m[4] && m[4] !== "一" ? `^{${CN_DIGIT[m[4]]}}` : "";
    const v = m[2] === "θ" ? "\\theta" : m[2];
    const f = expression(m[1]!, mode);
    return /^[a-zA-Z]$/.test(f)
      ? `\\frac{${d.trim()}${n}${d.startsWith("\\p") ? " " : ""}${f}}{${d}${v}${n}}`
      : `\\frac{${d.trim()}${n}}{${d}${v}${n}}\\left(${f}\\right)`;
  }
  m = /^(.+?)的(?:([一二三两])阶)?导数?$/.exec(text);
  if (m) {
    const primes = "'".repeat(m[2] ? CN_DIGIT[m[2]]! : 1);
    const f = expression(m[1]!, mode);
    const call = /^([a-zA-Z])(\\left\(.*\\right\))$/.exec(f);
    if (call) return `${call[1]}${primes}${call[2]}`;
    const order = primes.length > 1 ? `^{${primes.length}}` : "";
    return /^[a-zA-Z]$/.test(f)
      ? `\\frac{\\mathrm{d}${order}${f}}{\\mathrm{d}x${order}}`
      : `\\left(${f}\\right)${primes}`;
  }
  return expression(text, mode);
}

/** 积分写完后接着的「加 C」「减 …」。 */
function sideTail(text: string, mode: Mode): string {
  const m = /^(加上?|减去?|\+|-)(.+)$/.exec(text);
  if (!m) throw new Unreadable();
  return `${/^(?:加|\+)/.test(m[1]!) ? "+" : "-"}${side(m[2]!, mode)}`;
}

const RELATIONS: [RegExp, string][] = [
  [/^(?:大于或?等于|不小于|≥|>=)/, " \\geq "],
  [/^(?:小于或?等于|不大于|≤|<=)/, " \\leq "],
  [/^(?:不等于|≠)/, " \\neq "],
  [/^(?:约等于|≈)/, " \\approx "],
  [/^(?:恒等于|等于|=)/, " = "],
  [/^(?:大于|>)/, " > "],
  [/^(?:小于|<)/, " < "],
  [new RegExp(`^${TO}`), " \\to "],
];

function relation(text: string, mode: Mode, first: (s: string) => string = (s) => side(s, mode)): string {
  const interval = /^(.+?)属于(.+?)到(.+?)的?(闭|开|左闭右开|左开右闭)区间$/.exec(text);
  if (interval) {
    const kind = interval[4]!;
    const open = kind === "闭" || kind === "左闭右开" ? "[" : "(";
    const close = kind === "闭" || kind === "左开右闭" ? "]" : ")";
    const ends = `${expression(interval[2]!, mode)},${expression(interval[3]!, mode)}`;
    return `${expression(interval[1]!, mode)}\\in\\left${open}${ends}\\right${close}`;
  }
  let out = "";
  let start = 0;
  let index = 0;
  const flush = (end: number): void => {
    const part = text.slice(start, end);
    if (!part && index === 0) return;
    out += index === 0 ? first(part) : side(part, mode);
  };
  for (let i = 0; i < text.length; ) {
    const hit = RELATIONS.find(([re]) => re.test(text.slice(i)));
    if (!hit) {
      i += 1;
      continue;
    }
    flush(i);
    out += hit[1];
    i += hit[0].exec(text.slice(i))![0].length;
    start = i;
    index += 1;
  }
  flush(text.length);
  return out;
}

function sentence(text: string, mode: Mode): string {
  const either = /^(.+?)(?:或者|或(?!等|减))(.+)$/.exec(text);
  if (either) return `${relation(either[1]!, mode)}\\text{ 或 }${relation(either[2]!, mode)}`;
  const reals = /^(.+?)属于(?:全体)?实数(?:集)?$/.exec(text);
  if (reals) return `${expression(reals[1]!, mode)} \\in \\mathbb{R}`;
  // F 从 a 代到 b：牛顿–莱布尼茨的代入线。
  const evaluated = /^(.*?)([^=等于]+)从(.+?)(?:代|代入)到(.+)$/.exec(text);
  if (evaluated && !evaluated[1]) {
    const [f, a, b] = [evaluated[2]!, evaluated[3]!, evaluated[4]!].map((s) => expression(s, mode));
    return `\\left.${f}\\right|_{${a}}^{${b}}`;
  }
  // x 趋于 0 时 … 的极限（等于 A）
  const limit = new RegExp(
    `^(?:当|在)?(极限|lim)?(?:当)?([a-zA-Z]|delta[a-z]|德尔塔[a-z])${TO}(${POINT})(正|负|\\+|-)?(时候?|的时候)?[，,]?(.+)$`,
  ).exec(text);
  if (limit && (limit[1] || (limit[5] && limit[6]!.includes("极限")))) {
    const inner = { ...mode, limit: true };
    const side1 = limit[4] ? `^{${/负|-/.test(limit[4]) ? "-" : "+"}}` : "";
    const head = `\\lim_{${expression(limit[2]!, mode)} \\to ${expression(limit[3]!, mode)}${side1}}`;
    return relation(limit[6]!, inner, (s) => head + spaced(term(side(s.replace(/[，,]?的?极限(?:值|是|为)?$/, ""), inner))));
  }
  return relation(text, mode);
}

const spaced = (tex: string): string => (/^[a-zA-Z]/.test(tex) ? ` ${tex}` : tex);

/** 同一个意思的不同说法，先统一成句式里认得的那一种。 */
const SYNONYMS: [RegExp, string][] = [
  [/(?:无限)?(?:趋近|趋向|接近)(?:于|到)?|无限趋于/g, "趋于"],
  [/(?:求积分|积分号|积分符号|作积分|做积分)/g, "积分"],
  [/^(?:求|计算|算|化简)?(?:这个|一下|下面)?(?:极限|lim)[，,]?/, "极限"],
  [/^(?:求|计算|算)(?!和|导|极)/, ""],
  [/^(?:级数|求级数)/, "求和"],
  [/^(?:求)?(?:定积分|不定积分)/, "积分"],
  [/上限(?:是|为)?(.+?)[，,]?下限(?:是|为)?(\d+|[a-z]|负?无穷大?|[零一二]|派|π)/g, "从$2到$1"],
  [/下限(?:是|为)?(.+?)[，,]?上限(?:是|为)?/g, "从$1到"],
  [/^对(.+?)从(.+?)积到(.+?)(?=等于|=|$)/, "从$2到$3对$1积分"],
  [/从(.+?)积到(.+?)(?=等于|=|$)/, "从$1到$2的积分"],
  [/^在(.+?)到(.+?)(?:之间|区间)?上?对/, "从$1到$2对"],
  [/的导数在(.+?)(处|点)/g, "在$1$2的导数"],
  [/(?<!对[a-zθ])(?:求导|求导数|的导函数)(?:后|之后|以后)?(?=等于|是|=|$)/g, "的导数"],
  [/log以?(\d+|[a-z])为底(.+?)(?:的对数)?(?=等于|=|加|减|乘|除|$)/g, "以$1为底$2的对数"],
  [/([a-z]) ?n ?(加|减) ?(\d)(?=等于|=)/g, "$1n$2$3"],
  [/的时候/g, "时"],
  [/(?<!还|就|但)是(?!否)/g, "等于"],
  [/(?<!以[^为]{1,4})为(?!底)/g, "等于"],
  [/([a-z])大于(等于)?(.+?)[，,]?(?:并)?且(?:\1)?小于(等于)?(.+)$/, "$3小于$2$1小于$4$5"],
];

const FILLER =
  /^(?:面积|体积|斜率|函数|曲线|直线|切线方程|极值点|驻点|最大值|最小值|通解|特解|答案|结果|所以|因此|因为|于是|那么|从而|即|则|故|又|令|设|记|解得|求得|可得|得到|得|原式|左边|右边)+/;

/** 口述高数 → LaTeX 候选（最多 2 个，按把握排序）；整句读不懂时返回空。 */
export function parseSpokenMath(raw: string): string[] {
  // 已经是 LaTeX 或含化学箭头等记号的输入不归这里管。
  if (!raw.trim() || raw.length > 200 || /[\\{}$#%&]|百分之/.test(raw)) return [];
  // 「a n加1」：n 与字母之间特意停顿，读作下一项 a_{n+1}。
  let text = raw
    .replace(/(^|[^a-zA-Z])([a-z]) n ?([加减+-]) ?(\d)/g, (_, pre: string, v: string, op: string, k: string) =>
      `${pre}${v}_(n${/[加+]/.test(op) ? "+" : "-"}${k})`)
    .replace(/[（【［]/g, "(").replace(/[）】］]/g, ")").replace(/＝/g, "=").replace(/＋/g, "+")
    .replace(/[。；;\s]+/g, "")
    .replace(/从?([a-z])(?:等于|=)(\d+|[零一二])到/g, "$1从$2到");
  for (const [from, to] of SYNONYMS) text = text.replace(from, to);
  text = text.replace(/从?([a-z])从(\d+|[零一二])到/g, "$1从$2到");
  const joined = text.replace(/[，,]/g, "");
  const clauses: string[] = [];
  // 前半句若是条件（C 是常数）可以略去；若是积分、极限的范围，丢掉就变了意思，宁可不转。
  const head = text.slice(0, Math.max(0, text.search(/[，,][^，,]*$/)));
  if (head && !/从|到|趋于|积分|极限|求和|当|时/.test(head)) {
    clauses.push(text.split(/[，,]/).at(-1)!);
  } else clauses.push(joined);
  for (const clause of clauses) {
    const body = clause.replace(FILLER, "");
    const out: string[] = [];
    for (const flip of [false, true]) {
      try {
        const tex = sentence(body, { flip, limit: false }).replace(/\s+/g, " ").trim();
        if (tex && !out.includes(tex)) out.push(tex);
      } catch (err) {
        if (!(err instanceof Unreadable)) throw err;
      }
    }
    if (out.length > 0) return out;
  }
  return [];
}
