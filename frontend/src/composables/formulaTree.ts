/**
 * V3.5.0 点选改公式的底座：LaTeX 源码 ⇄ 可点选的结构树。
 *
 * 源码字符串是唯一真相。树上每个节点只记「它在源码里的起止位置」，修改就是
 * 替换那一段再重新解析——不存在树与源码不一致的可能，认不出的命令也原样保留。
 *
 * 渲染时给每个节点包一层 KaTeX 的 \htmlData{n=编号}，点到哪个元素就能反查节点。
 */
import { katex } from "@/composables/tex";

export type NodeKind =
  | "row"
  | "atom"
  | "operator"
  | "relation"
  | "frac"
  | "sqrt"
  | "script"
  | "group"
  | "bigop"
  | "opaque";

/** 节点在父结构里的位置名，直接用作界面文案。 */
export type SlotName =
  | "分子"
  | "分母"
  | "根号里"
  | "开方次数"
  | "指数"
  | "下标"
  | "上限"
  | "下限"
  | "底数"
  | "括号里";

export interface FormulaNode {
  id: number;
  kind: NodeKind;
  start: number;
  end: number;
  children: FormulaNode[];
  parent: FormulaNode | null;
  slot?: SlotName;
  /** 参数没有花括号（\frac12、x^2）：换成更长的内容时要补上。 */
  bare?: boolean;
  /** 分数线、括号等不能点的外壳：渲染时怎么拼回去。 */
  render: (inner: (node: FormulaNode) => string) => string;
}

export interface FormulaTree {
  source: string;
  root: FormulaNode;
  nodes: FormulaNode[];
}

const BIG_OPS = new Set(["int", "iint", "iiint", "oint", "sum", "prod", "lim", "max", "min"]);
const RELATIONS = new Set([
  "leq", "geq", "le", "ge", "lt", "gt", "neq", "ne", "approx", "equiv", "to", "in", "notin",
  "subset", "subseteq", "Rightarrow", "Leftrightarrow", "rightarrow", "longrightarrow",
  "rightleftharpoons", "therefore", "because", "sim", "propto",
]);
const OPERATORS = new Set(["pm", "mp", "times", "div", "cdot", "cup", "cap", "ast"]);
const FUNCTIONS = new Set([
  "sin", "cos", "tan", "cot", "sec", "csc", "arcsin", "arccos", "arctan", "sinh", "cosh", "tanh",
  "ln", "log", "lg", "exp",
]);
const SPACES = new Set([",", ";", ":", "!", " ", "quad", "qquad", "displaystyle", "textstyle", "limits", "nolimits"]);
/** 整块当一个原子的命令（内部是文字或排版，拆开没有意义）。 */
const WRAPPED = new Set([
  "mathrm", "text", "operatorname", "mathbf", "mathbb", "mathcal", "boldsymbol", "rm", "vec", "hat",
  "bar", "dot", "ddot", "overline", "underline", "overrightarrow", "tilde", "xrightarrow", "ce",
]);
const MAX_LENGTH = 2000;
const MAX_DEPTH = 24;

class Unparsable extends Error {}

/** 解析；写到一半或含不支持的结构时返回 null，由界面退回整行输入。 */
export function parseFormulaTree(source: string): FormulaTree | null {
  // \html…、\href 等会产生属性或链接；带 $ 的是整段正文，不是一个式子。
  if (!source.trim() || source.length > MAX_LENGTH || /\\(?:html|href|url|include)|[$#%]/.test(source)) {
    return null;
  }
  const nodes: FormulaNode[] = [];
  let pos = 0;
  let depth = 0;

  function make(kind: NodeKind, start: number, end: number, children: FormulaNode[], render: FormulaNode["render"]): FormulaNode {
    const node: FormulaNode = { id: nodes.length, kind, start, end, children, parent: null, render };
    for (const child of children) child.parent = node;
    nodes.push(node);
    return node;
  }
  const leaf = (kind: NodeKind, start: number, end: number): FormulaNode => {
    const text = source.slice(start, end);
    return make(kind, start, end, [], () => text);
  };
  const skipSpace = (): void => {
    while (/\s/.test(source[pos] ?? "")) pos += 1;
  };

  function braced(close: "}" | "]", slot: SlotName): FormulaNode {
    pos += 1;
    const inner = row(close);
    if (source[pos] !== close) throw new Unparsable();
    pos += 1;
    inner.slot = slot;
    return inner;
  }

  /** 一个命令参数：{…} 或单个记号。 */
  function argument(slot: SlotName): FormulaNode {
    skipSpace();
    if (source[pos] === "{") return braced("}", slot);
    const start = pos;
    if (source[pos] === "\\") pos += /^\\(?:[a-zA-Z]+|.)/.exec(source.slice(pos))?.[0].length ?? 1;
    else if (/[A-Za-z0-9+\-*∞′']/.test(source[pos] ?? "")) pos += 1;
    else throw new Unparsable();
    const node = leaf("atom", start, pos);
    node.slot = slot;
    node.bare = true;
    return node;
  }

  function matchingFence(open: string): string | null {
    return { "(": ")", "[": "]", "|": "|" }[open] ?? null;
  }

  function command(): FormulaNode | null {
    const start = pos;
    const name = /^\\([a-zA-Z]+|.)/s.exec(source.slice(pos))?.[1];
    if (!name) throw new Unparsable();
    pos += name.length + 1;
    if (SPACES.has(name)) return null;
    if (["frac", "dfrac", "tfrac"].includes(name)) {
      const num = argument("分子");
      const den = argument("分母");
      return make("frac", start, pos, [num, den], (r) => `\\${name}{${r(num)}}{${r(den)}}`);
    }
    if (name === "sqrt") {
      skipSpace();
      const index = source[pos] === "[" ? braced("]", "开方次数") : null;
      const body = argument("根号里");
      return make("sqrt", start, pos, index ? [index, body] : [body], (r) =>
        `\\sqrt${index ? `[{${r(index)}}]` : ""}{${r(body)}}`,
      );
    }
    if (name === "left") {
      const open = /^\s*(\\[{|]|\\[a-zA-Z]+|.)/s.exec(source.slice(pos));
      if (!open) throw new Unparsable();
      pos += open[0].length;
      const inner = row("\\right");
      const close = /^\\right\s*(\\[}|]|\\[a-zA-Z]+|.)/s.exec(source.slice(pos));
      if (!close) throw new Unparsable();
      pos += close[0].length;
      inner.slot = "括号里";
      return make("group", start, pos, [inner], (r) => `\\left${open[1]}${r(inner)}\\right${close[1]}`);
    }
    if (name === "right" || name === "\\" || name === "&") throw new Unparsable();
    if (name === "begin") {
      const env = /^\{([a-z]+\*?)\}/.exec(source.slice(pos))?.[1];
      const tail = env ? `\\end{${env}}` : "";
      const end = env ? source.indexOf(tail, pos) : -1;
      if (end < 0) throw new Unparsable();
      pos = end + tail.length;
      return leaf("opaque", start, pos);
    }
    if (BIG_OPS.has(name)) return leaf("bigop", start, pos);
    if (RELATIONS.has(name)) return leaf("relation", start, pos);
    if (OPERATORS.has(name)) return leaf("operator", start, pos);
    if (WRAPPED.has(name) || source[pos] === "{") {
      for (;;) {
        const open = source[pos];
        if (open !== "{" && open !== "[") break;
        let level = 0;
        const from = pos;
        do {
          if (source[pos] === "\\") pos += 1;
          else if (source[pos] === open) level += 1;
          else if (source[pos] === (open === "{" ? "}" : "]")) level -= 1;
          pos += 1;
        } while (level > 0 && pos < source.length);
        if (level > 0 || pos <= from) throw new Unparsable();
      }
      return leaf("opaque", start, pos);
    }
    return leaf(FUNCTIONS.has(name) ? "opaque" : "atom", start, pos);
  }

  function base(): FormulaNode | null {
    const start = pos;
    const ch = source[pos]!;
    if (ch === "\\") return command();
    if (ch === "{") {
      const inner = braced("}", "括号里");
      delete inner.slot;
      return make("group", start, pos, [inner], (r) => `{${r(inner)}}`);
    }
    const close = matchingFence(ch);
    if (close) {
      // 括号配得上才成组；区间 [a,b) 或孤立的 | 按普通符号处理。
      const mark = nodes.length;
      pos += 1;
      try {
        const inner = row(close);
        if (source[pos] === close && inner.children.length > 0) {
          pos += 1;
          inner.slot = "括号里";
          return make("group", start, pos, [inner], (r) => `${ch}${r(inner)}${close}`);
        }
      } catch (err) {
        if (!(err instanceof Unparsable)) throw err;
      }
      nodes.length = mark;
      pos = start + 1;
      return leaf("opaque", start, pos);
    }
    const number = /^\d+(?:\.\d+)?/.exec(source.slice(pos));
    if (number) {
      pos += number[0].length;
      return leaf("atom", start, pos);
    }
    const cjk = /^[㐀-鿿，。；：、]+/.exec(source.slice(pos));
    if (cjk) {
      pos += cjk[0].length;
      return leaf("opaque", start, pos);
    }
    pos += 1;
    if ("=<>".includes(ch)) return leaf("relation", start, pos);
    if ("+-*/·×÷".includes(ch)) return leaf("operator", start, pos);
    if ("}^_&".includes(ch)) throw new Unparsable();
    return leaf(/[,.;:!)\]]/.test(ch) ? "opaque" : "atom", start, pos);
  }

  function scripted(node: FormulaNode): FormulaNode {
    const parts: { mark: "_" | "^"; node: FormulaNode }[] = [];
    for (;;) {
      const before = pos;
      skipSpace();
      const mark = source[pos];
      if (mark === "'") {
        pos += 1;
        const prime = leaf("opaque", pos - 1, pos);
        node = make("script", node.start, pos, [node, prime], ((inner) => (r) => `${r(inner)}'`)(node));
        continue;
      }
      if ((mark !== "_" && mark !== "^") || parts.some((p) => p.mark === mark)) {
        pos = before;
        break;
      }
      pos += 1;
      const big = node.kind === "bigop";
      parts.push({ mark, node: argument(mark === "^" ? (big ? "上限" : "指数") : big ? "下限" : "下标") });
    }
    if (parts.length === 0) return node;
    if (node.kind !== "bigop") node.slot = "底数";
    const inner = node;
    return make("script", node.start, pos, [node, ...parts.map((p) => p.node)], (r) =>
      // 大运算符不能再包一层花括号，否则 KaTeX 不把上下限放到正上正下。
      (inner.kind === "bigop" ? r(inner) : `{${r(inner)}}`) +
      parts.map((p) => `${p.mark}{${r(p.node)}}`).join(""),
    );
  }

  function row(stop: string | null): FormulaNode {
    if (++depth > MAX_DEPTH) throw new Unparsable();
    skipSpace();
    const start = pos;
    let end = pos;
    const children: FormulaNode[] = [];
    for (;;) {
      skipSpace();
      if (pos >= source.length || (stop && source.startsWith(stop, pos))) break;
      const item = base();
      if (item) children.push(scripted(item));
      end = pos;
    }
    depth -= 1;
    return make("row", start, end, children, (r) => children.map(r).join(" "));
  }

  try {
    const root = row(null);
    if (pos < source.length || root.children.length === 0) return null;
    return { source, root, nodes };
  } catch (err) {
    if (err instanceof Unparsable) return null;
    throw err;
  }
}

/**
 * 渲染成带节点编号的 KaTeX HTML；KaTeX 不认时返回 null。
 *
 * slots 为真时，在每两个相邻符号之间（以及每一行首尾）放一个可点的小空位，
 * 带 data-g=源码位置——识别漏掉的内容从这里补进去。
 */
export function renderFormulaTree(tree: FormulaTree, slots = false): string | null {
  const slot = (at: number): string => `\\htmlData{g=${at}}{\\scriptstyle\\square}`;
  const inside = (node: FormulaNode): string =>
    slots && node.kind === "row"
      ? node.children.map((c) => `${slot(c.start)} ${wrap(c)}`).join(" ") + ` ${slot(node.end)}`
      : node.render(wrap);
  const wrap = (node: FormulaNode): string => {
    const body = inside(node) || "\\square";
    const tagged = `\\htmlData{n=${node.id}}{${body}}`;
    // 包了一层后 KaTeX 看不出这是运算符，间距要显式补回来。
    if (node.kind === "relation") return `\\mathrel{${tagged}}`;
    if (node.kind === "operator" && !isSign(node)) return `\\mathbin{${tagged}}`;
    if (node.kind === "bigop") return `\\mathop{${tagged}}${/int$/.test(body) ? "\\nolimits" : "\\limits"} `;
    if (isFunctionName(tree, node)) return `\\mathop{${tagged}}\\nolimits `;
    return tagged;
  };
  try {
    return katex.renderToString(inside(tree.root), {
      displayMode: true,
      throwOnError: true,
      output: "html",
      strict: false,
      // 源码里的 \html… 在解析时已拒绝；这里只放行我们自己生成的编号。
      trust: (ctx) => ctx.command === "\\htmlData",
    });
  } catch {
    return null;
  }
}

function isFunctionName(tree: FormulaTree, node: FormulaNode): boolean {
  return node.kind === "opaque" && FUNCTIONS.has(tree.source.slice(node.start + 1, node.end));
}

/** 行首或紧跟在关系符后的 +/- 是正负号，不是二元运算。 */
function isSign(node: FormulaNode): boolean {
  const siblings = node.parent?.children ?? [];
  const before = siblings[siblings.indexOf(node) - 1];
  return !before || before.kind === "relation" || before.kind === "operator";
}

/** 从小到大：点到的记号 → 它所在的位置（分子、指数…）→ 外层结构。 */
function ancestry(node: FormulaNode): FormulaNode[] {
  const chain: FormulaNode[] = [];
  for (let cur: FormulaNode | null = node; cur?.parent; cur = cur.parent) {
    // 只有一个孩子的行与孩子范围相同，留外层（它带位置名）。
    const last = chain.at(-1);
    if (last && last.start === cur.start && last.end === cur.end) chain.pop();
    chain.push(cur);
  }
  return chain;
}

/**
 * 决定一次点击选中什么：先选中整个「位置」（点分子里的字母 → 整个分子），
 * 在已选中的范围里再点一次才缩小到里面那一块。
 */
export function pickNode(tree: FormulaTree, tappedId: number, selected: FormulaNode | null): FormulaNode | null {
  const tapped = tree.nodes[tappedId];
  if (!tapped) return null;
  const chain = ancestry(tapped);
  if (chain.length === 0) return tapped.children[0] ?? null;
  const at = selected
    ? chain.findIndex((n) => n.start === selected.start && n.end === selected.end)
    : -1;
  if (at > 0) return chain[at - 1]!;
  if (at === 0) return chain[0]!;
  return chain.find((n) => n.slot && n.slot !== "底数" && n.slot !== "括号里") ?? chain[0]!;
}

/** 「选大一点」：外面一层；已经是最外层时返回 null。 */
export function widerNode(node: FormulaNode): FormulaNode | null {
  let cur = node.parent;
  while (cur?.parent && cur.start === node.start && cur.end === node.end) cur = cur.parent;
  return cur?.parent ? cur : null;
}

const KIND_LABEL: Record<NodeKind, string> = {
  row: "这一段",
  atom: "这个符号",
  operator: "运算符",
  relation: "关系符号",
  frac: "整个分数",
  sqrt: "整个根式",
  script: "这一项",
  group: "整个括号",
  bigop: "运算符号",
  opaque: "这一块",
};

export function nodeLabel(node: FormulaNode): string {
  return node.slot ?? KIND_LABEL[node.kind];
}

export interface Replacement {
  source: string;
  start: number;
  end: number;
}

/** 把一个节点换成新内容；必要的花括号、括号和空格自动补上。 */
export function replaceNode(tree: FormulaTree, node: FormulaNode, text: string): Replacement {
  let tex = text.trim();
  let lead = 0;
  const pieces = parseFormulaTree(tex)?.root.children ?? [];
  const isSum = pieces.some((p, i) => i > 0 && (p.kind === "operator" || p.kind === "relation"));
  if (node.slot === "底数" && node.kind !== "group" && (pieces.length > 1 || pieces[0]?.kind === "frac")) {
    tex = `\\left(${tex}\\right)`;
    lead = 6;
  } else if (node.bare && tex.length !== 1) {
    tex = `{${tex}}`;
    lead = 1;
  } else if (node.kind !== "row" && !node.slot && isSum && needsParens(node)) {
    tex = `\\left(${tex}\\right)`;
    lead = 6;
  }
  let before = tree.source.slice(0, node.start);
  let after = tree.source.slice(node.end);
  if (/\\[a-zA-Z]+$/.test(before) && /^[a-zA-Z]/.test(tex)) before += " ";
  if (/\\[a-zA-Z]+$/.test(tex) && /^[a-zA-Z]/.test(after)) after = ` ${after}`;
  const start = before.length + (lead === 6 ? 0 : lead);
  return { source: before + tex + after, start, end: before.length + tex.length - (lead === 1 ? 1 : 0) };
}

/** 在源码的某个空位插入内容；与两侧命令粘连时补空格。式子因此不成立则返回 null。 */
export function insertAt(tree: FormulaTree, at: number, text: string): Replacement | null {
  const tex = text.trim();
  if (!tex) return null;
  let before = tree.source.slice(0, at);
  let after = tree.source.slice(at);
  if (/\\[a-zA-Z]+$/.test(before) && /^[a-zA-Z]/.test(tex)) before += " ";
  if (/\\[a-zA-Z]+$/.test(tex) && /^[a-zA-Z]/.test(after)) after = ` ${after}`;
  const source = before + tex + after;
  return parseFormulaTree(source) ? { source, start: before.length, end: before.length + tex.length } : null;
}

/** 从最外层的某个空位切成两个式子；切在结构里面或两端时返回 null。 */
export function splitAt(tree: FormulaTree, at: number): [string, string] | null {
  if (!tree.root.children.slice(1).some((c) => c.start === at)) return null;
  const [left, right] = [tree.source.slice(0, at).trim(), tree.source.slice(at).trim()];
  return parseFormulaTree(left) && parseFormulaTree(right) ? [left, right] : null;
}

/** 换进来的是和式，而旁边是乘法或减号：不加括号意思就变了。 */
function needsParens(node: FormulaNode): boolean {
  const siblings = node.parent?.children ?? [];
  const at = siblings.indexOf(node);
  const before = siblings[at - 1];
  const after = siblings[at + 1];
  const joins = (n: FormulaNode | undefined): boolean =>
    n !== undefined && n.kind !== "operator" && n.kind !== "relation";
  return joins(before) || joins(after) || isTight(before) || isTight(after);
}

function isTight(node: FormulaNode | undefined): boolean {
  if (node?.kind !== "operator") return false;
  return !["+", "\\pm", "\\mp"].includes(node.render(() => ""));
}

/** 按源码范围找回节点（重新解析后编号会变，范围不变）。 */
export function nodeAt(tree: FormulaTree, start: number, end: number): FormulaNode | null {
  const hits = tree.nodes.filter((n) => n.start === start && n.end === end && n !== tree.root);
  return hits.find((n) => n.slot) ?? hits[0] ?? null;
}
