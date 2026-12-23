/**
 * V2.0.1 自然语言公式解析器（前端 D 组，重点：响应速度）。
 *
 * 设计约束
 * --------
 * * **零网络、纯本地、确定性**：同一输入永远得到同一候选序列；解析在
 *   debounce（≤120ms）后同步完成，用户敲字不被任何请求阻塞。
 * * **歧义给多候选**：口述式「括号a方加5减b立方除以3」有至少三种读法，
 *   按「括号语义优先」排序给 ≤5 个候选，学生点选而不是被机器猜死。
 * * **失败兜底不报错**：认不出的输入返回空候选，编辑器提示「继续用符号
 *   面板」，绝不抛异常、绝不把用户的半成品输入改掉。
 *
 * 支持口述记号：括号/中括号/大括号、加减乘除/除以/分之、平方/立方/方/次方、
 * 根号/开方、a分之b、sin cos tan ln log、pi/π、无穷、下标 a_n、常见希腊字母、
 * 等于/不等号、积分/求和简单式、化学式（H2SO4 → 数字下标）。
 */

import { onScopeDispose, ref, watch, type Ref } from "vue";

import { ELEMENTS, namedChemTex } from "./chemNomenclature";
import {
  cnToNumber,
  extendMathNotation,
  physchemTex,
  splitMathSegments,
  stripMathFillers,
  wrapBareCjkForLatex,
} from "./formulaLang";
import { namedFormulaInText, namedFormulaTex } from "./namedFormulas";
import { parseSpokenMath } from "./spokenMath";

export { ELEMENTS };
export { splitMathSegments, stripMathFillers } from "./formulaLang";

/** 候选上限：V2.0.5 提到 8——函数记法/乘积等歧义要给足猜测（用户要求更多候选）。 */
export const FORMULA_MAX_CANDIDATES = 8;

/** debounce 上限（用户极在意响应速度：≤120ms）。 */
export const FORMULA_DEBOUNCE_MS = 100;

/** 希腊字母口述名 → LaTeX 命令。 */
const GREEK: Record<string, string> = {
  // V2.1.1 大写口述（长词在前，防被同名小写口述误切）。
  大写伽马: "\\Gamma ",
  大写德尔塔: "\\Delta ",
  大写西塔: "\\Theta ",
  大写拉姆达: "\\Lambda ",
  大写克西: "\\Xi ",
  大写派: "\\Pi ",
  大写西格马: "\\Sigma ",
  大写宇普西龙: "\\Upsilon ",
  大写斐: "\\Phi ",
  大写普西: "\\Psi ",
  大写欧米伽: "\\Omega ",
  艾普西龙: "\\varepsilon ",
  宇普西龙: "\\upsilon ",
  欧米伽: "\\omega ",
  阿尔法: "\\alpha ",
  贝塔: "\\beta ",
  伽马: "\\gamma ",
  德尔塔: "\\delta ",
  泽塔: "\\zeta ",
  艾塔: "\\eta ",
  西塔: "\\theta ",
  约塔: "\\iota ",
  卡帕: "\\kappa ",
  拉姆达: "\\lambda ",
  克西: "\\xi ",
  西格马: "\\sigma ",
  缪: "\\mu ",
  纽: "\\nu ",
  派: "\\pi ",
  柔: "\\rho ",
  陶: "\\tau ",
  斐: "\\varphi ",
  希: "\\chi ",
  普西: "\\psi ",
  // V2.1.1 英文口述名（alpha…omega；与解析器函数名族不冲突）。
  alpha: "\\alpha ",
  beta: "\\beta ",
  gamma: "\\gamma ",
  delta: "\\delta ",
  epsilon: "\\varepsilon ",
  zeta: "\\zeta ",
  eta: "\\eta ",
  theta: "\\theta ",
  iota: "\\iota ",
  kappa: "\\kappa ",
  lambda: "\\lambda ",
  mu: "\\mu ",
  nu: "\\nu ",
  xi: "\\xi ",
  omicron: "o ",
  rho: "\\rho ",
  sigma: "\\sigma ",
  tau: "\\tau ",
  upsilon: "\\upsilon ",
  phi: "\\varphi ",
  chi: "\\chi ",
  psi: "\\psi ",
  omega: "\\omega ",
};

/** V2.1.1b 裸 Unicode 希腊字母 → LaTeX 命令（ξ1→\xi_1 的 ξ 来源）。 */
const GREEK_UNICODE: Record<string, string> = {
  α: "\\alpha ", β: "\\beta ", γ: "\\gamma ", δ: "\\delta ", ε: "\\varepsilon ",
  ζ: "\\zeta ", η: "\\eta ", θ: "\\theta ", ι: "\\iota ", κ: "\\kappa ",
  λ: "\\lambda ", μ: "\\mu ", ν: "\\nu ", ξ: "\\xi ", ο: "o ",
  π: "\\pi ", ρ: "\\rho ", σ: "\\sigma ", τ: "\\tau ", υ: "\\upsilon ",
  φ: "\\varphi ", χ: "\\chi ", ψ: "\\psi ", ω: "\\omega ", ς: "\\varsigma ",
  Γ: "\\Gamma ", Δ: "\\Delta ", Θ: "\\Theta ", Λ: "\\Lambda ", Ξ: "\\Xi ",
  Π: "\\Pi ", Σ: "\\Sigma ", Υ: "\\Upsilon ", Φ: "\\Phi ", Ψ: "\\Psi ", Ω: "\\Omega ",
};

/** 单词级替换表：中文口述词 → 中间记号（长词在前防误切）。 */
const WORD_MAP: [string, string][] = [
  ["自然对数", "ln "],
  ["反正弦", "arcsin "],
  ["反余弦", "arccos "],
  ["反正切", "arctan "],
  ["双曲正弦", "sinh "],
  ["双曲余弦", "cosh "],
  ["双曲正切", "tanh "],
  ["余切", "cot "],
  ["正割", "sec "],
  ["余割", "csc "],
  ["不小于", " \\geq "],
  ["不大于", " \\leq "],
  ["不等于", " \\neq "],
  ["远小于", " \\ll "],
  ["远大于", " \\gg "],
  ["正比于", " \\propto "],
  ["相似于", " \\sim "],
  ["平行于", " \\parallel "],
  ["垂直于", " \\perp "],
  ["大于等于", " \\geq "],
  ["小于等于", " \\leq "],
  ["不等于", " \\neq "],
  ["不小于", " \\geq "],
  ["不大于", " \\leq "],
  ["约等于", " \\approx "],
  ["恒等于", " \\equiv "],
  ["无穷大", " \\infty "],
  ["无穷", " \\infty "],
  // V2.1.1 逻辑/集合口述（长词在前防误切）。
  ["因为", " \\because "],
  ["所以", " \\therefore "],
  ["推出", " \\Rightarrow "],
  ["欲证明", " \\text{欲证} "],
  ["欲证", " \\text{欲证} "],
  ["只需证明", " \\text{只需证} "],
  ["只需证", " \\text{只需证} "],
  ["并集", " \\cup "],
  ["交集", " \\cap "],
  ["对所有", " \\forall "],
  ["任意", " \\forall "],
  ["存在", " \\exists "],
  ["故", " \\Rightarrow "],
  ["比上", " / "],
  ["并", " \\cup "],
  ["交", " \\cap "],
  ["正负", " \\pm "],
  ["加减", " \\pm "],
  ["趋于", " \\to "],
  ["趋向", " \\to "],
  ["不属于", " \\notin "],
  ["属于", " \\in "],
  ["真包含于", " \\subset "],
  ["包含于", " \\subseteq "],
  ["空集", " \\emptyset "],
  ["叉乘", " \\times "],
  ["点乘", " \\cdot "],
  ["乘以", " \\times "],
  ["乘", " \\times "],
  ["倍", " \\times "],
  ["除以", " / "],
  ["除", " / "],
  ["加上", " + "],
  ["加", " + "],
  ["减去", " - "],
  ["减", " - "],
  ["负", " -"],
  ["等于", " = "],
  ["大于", " > "],
  ["小于", " < "],
  ["中括号", "("],
  ["大括号", "("],
  ["左括号", "("],
  ["右括号", ")"],
  ["反括号", ")"],
  ["闭括号", ")"],
  ["括号", "("],
  ["根号下", "√("],
  ["根号", "√("],
  ["开平方", "√("],
  ["平方根", "√("],
  ["开方", "√("],
  ["不定积分", "∫ "],
  ["积分", "∫ "],
  ["求和", "∑ "],
  ["极限", "lim "],
  ["正弦", "sin "],
  ["余弦", "cos "],
  ["正切", "tan "],
  ["对数", "log "],
  ...Object.entries(GREEK).map(([k, v]): [string, string] => [k, v]),
];

/**
 * 归一化：中文口述词 → 中间记号串。
 *
 * 中间记号：数字、拉丁字母、+ - * / ^ ( ) [ ] { } = < > √ ∫ ∑ _ ² ³ %，
 * 以及 LaTeX 命令（希腊字母等，原样透传）。平方/立方/次方在此转成 ^/²/³。
 */
export function normalizeFormulaInput(raw: string, keepLeading = false): string {
  let text = raw.trim();
  if (!text) return "";
  // V2.0.6 引导词剥离：「令a=h的t次幂」的「令」不是数学记号，先剥掉
  // （与 stripMathFillers 同口径；只剥前缀，绝不碰式子内部）。
  // V2.1.1 keepLeading：混写通路保留「令/则」等口述词，交给 \text{…} 包裹。
  if (!keepLeading && /[㐀-鿿]/.test(text)) {
    // V2.2.0：「解得」整体剥（先于「解」），避免残留「得」并入公式（需求⑩）。
    text = text.replace(/^(?:设函数|设|令|已知|若|当|求(?!和|导)|计算|证明|解得|解[:：]?|由题意(?:可得)?)+/, "").trim();
    if (!text) return "";
  }
  // 尾部残留除号（「a/b/」「a除以」）：学生还没写分母，先去掉尾除号给出
  // 完整表达式候选，绝不产出缺分母的 \frac 或语法错误。
  text = text.replace(/(?:\/|\\div|除以|除)\s*$/, "").trim();
  if (!text) return "";
  // pi/π 无论有无中文都映射；已是 \pi 命令的不再二次替换。
  text = text.replace(/π/g, " \\pi ").replace(/(?<!\\)\bpi\b/g, " \\pi ");
  const hasCjk = /[\u3400-\u9fff]/.test(text);
  // 裸 % 统一转义为 LaTeX 的 \%（后缀语义；透传与解析两条路都认）。
  text = text.replace(/(?<!\\)%/g, "\\%");
  // 已是 LaTeX（含反斜杠命令）或没有中文口述特征：不翻译，原样交回。
  // V2.0.5：|…| 绝对值、! 阶乘、∂ 偏导、dz/dt 导数记号也进转写通路。
  const hasNotation =
    /[（）［］【】｛｝²³√∫∑→∂|!÷×＝∞－＋−∈∉∪∩∅∀∃∵∴⇒⇔⊆⊇⊂⊃]/.test(text) ||
    /\bd[A-Za-z]\s*\/\s*d[A-Za-z]\b/.test(text) ||
    // 组合/排列的纯 ASCII 写法：C(5,2)、A_n^k（无中文也要进转写通路）。
    /[CA]\s*\(\s*[A-Za-z0-9]+\s*[,，]\s*[A-Za-z0-9]+\s*\)/.test(text) ||
    /[CA]_[A-Za-z0-9]+\^[A-Za-z0-9]+/.test(text) ||
    // V2.1.1 英文希腊口述名（alpha…omega）整词出现也要进转写通路。
    /\b(?:alpha|beta|gamma|delta|epsilon|zeta|eta|theta|iota|kappa|lambda|mu|nu|xi|omicron|rho|sigma|tau|upsilon|phi|chi|psi|omega)\b/.test(text) ||
    // V2.1.1b 裸 Unicode 希腊字母（ξ1/α加β…）也要进转写通路。
    /[αβγδεζηθικλμνξορστυφχψωςΓΔΘΛΞΠΣΥΦΨΩ]/.test(text);
  if (!hasCjk && !hasNotation) return text.trim();

  // 全角括号/运算符 → 半角。
  text = text
    .replace(/（/g, "(")
    .replace(/）/g, ")")
    .replace(/［|【/g, "[")
    .replace(/］|】/g, "]")
    .replace(/｛/g, "{")
    .replace(/｝/g, "}")
    .replace(/＋/g, "+")
    .replace(/－|—|−/g, "-")
    .replace(/×/g, "*")
    .replace(/÷/g, "/")
    .replace(/＝/g, "=")
    .replace(/∞/g, " \\infty ");

  // V2.1.1 数学 Unicode 符号 → LaTeX 命令（无论有无中文都归一）。
  text = text
    .replace(/∈/g, " \\in ")
    .replace(/∉/g, " \\notin ")
    .replace(/∪/g, " \\cup ")
    .replace(/∩/g, " \\cap ")
    .replace(/∅/g, " \\emptyset ")
    .replace(/∀/g, " \\forall ")
    .replace(/∃/g, " \\exists ")
    .replace(/∵/g, " \\because ")
    .replace(/∴/g, " \\therefore ")
    .replace(/⇒/g, " \\Rightarrow ")
    .replace(/⇔/g, " \\Leftrightarrow ")
    .replace(/⊆/g, " \\subseteq ")
    .replace(/⊇/g, " \\supseteq ")
    .replace(/⊂/g, " \\subset ")
    .replace(/⊃/g, " \\supset ");

  // V2.0.5 数学语言层：后置积分、定积分上下限、导数/偏导/微分、极限、
  // 求和上下限、n 次根、绝对值、阶乘、组合/排列、对数底、向量。
  text = extendMathNotation(text);

  // 「N次方/次幂」→ ^N；V2.0.6 扩到字母/括号指数（h的t次幂、2的(n+1)次方）。
  text = text.replace(/的?\s*(\([^()]*\)|[A-Za-z0-9.]+)\s*次(?:方|幂)/g, (_m, e: string) => {
    const inner = e.startsWith("(") && e.endsWith(")") ? e.slice(1, -1) : e;
    return `^{${inner}}`;
  });
  // 平方/立方 → 上标标记（主解析里按项收尾）。
  text = text.replace(/的平方|平方/g, "²");
  text = text.replace(/的立方|立方/g, "³");
  text = text.replace(/的方(?![程式面])/g, "²");
  // 「a方」单字「方」：仅在紧跟字母/数字/右括号时视为平方，避免吃掉「方程」。
  text = text.replace(/([A-Za-z0-9)\]²³])方(?![程式面法向])/g, "$1²");

  // 百分数：「百分之五十」→ 50%（中文数字先转阿拉伯）；「百分之百/百分之一百」同口径。
  text = text.replace(
    /百分之([0-9]+(?:\.[0-9]+)?|[零一二两三四五六七八九十百千]+(?:点[零一二两三四五六七八九]+)?)/g,
    (_m, n: string) => `${cnToNumber(n)}%`,
  );

  // a分之b → (b)/(a)：分子/分母各取一个括号块、LaTeX 命令或字母数字项。
  // V2.2.1 分子额外允许「函数名+项」（2分之sin T / 2分之余弦x）：函数词留在
  // 括号内交词表/解析器处理，整个函数做分子。分母不吸收函数前缀——
  // 「sin 2分之T」的 sin 在分数外（分母只是 2），「sin T分之2」同理。
  const fracTerm = String.raw`(?:\([^()]*\)|\\[A-Za-z]+|[A-Za-z0-9.²³]+)`;
  const fnWord = String.raw`(?:arcsinh|arccosh|arctanh|arcsin|arccos|arctan|sinh|cosh|tanh|sin|cos|tan|cot|sec|csc|ln|log|lim|exp|双曲正弦|双曲余弦|双曲正切|自然对数|反正弦|反余弦|反正切|正弦|余弦|正切|余切|正割|余割|对数)`;
  const fracNum = String.raw`(?:${fnWord}\s*${fracTerm}|${fracTerm})`;
  const fracPair = new RegExp(String.raw`(${fracTerm})\s*分之\s*(${fracNum})`, "g");
  text = text.replace(fracPair, (_m, den: string, num: string) => `(${num})/(${den})`);
  // 「a分之b+c」的整和辖域歧义在 parseFormula 里给多候选（见 fracSumVariants），
  // 这里保持字面读法：分子只取首项。
  // 尾随「X分之」没接分子：按 1/X 兜底（学生接着写分子）。
  text = text.replace(new RegExp(String.raw`(${fracTerm})\s*分之\s*`, "g"), "1/($1)*");

  // 词表替换（长词优先）。英文键（alpha…omega）只按整词边界替换，且跳过
  // 反斜杠命令内部（\beta 不能被 beta→\beta 二次展开成 \b\eta）。
  for (const [zh, rep] of WORD_MAP) {
    if (/^[A-Za-z]+$/.test(zh)) {
      text = text.replace(new RegExp(`(?<![\\\\A-Za-z])${zh}(?![A-Za-z])`, "g"), rep);
    } else if (text.includes(zh)) {
      // V2.1.1：反斜杠命令内部（\xrightarrow{\text{…}} 等）不做中文词替换，
      // 防「\text{硫}」里的单质键二次误切；命令外的口述照常替换。
      text = text.replace(/(\\[A-Za-z]+(?:\{[^{}]*\})?)|([^\\]+)/g, (_m, cmd: string | undefined, plain: string | undefined) =>
        cmd ?? (plain ? plain.split(zh).join(rep) : ""),
      );
    }
  }

  // 下标：a下标n / a下n。
  text = text.replace(/下标\s*/g, "_");

  // V2.1.1b 裸 Unicode 希腊字母 → LaTeX 命令；紧跟数字猜下标（ξ1 → \xi_1）。
  // π 已在前面映射成 \pi，这里只处理其余裸字符；反斜杠命令内部不受影响。
  text = text.replace(
    /[αβγδεζηθικλμνξοπρστυφχψωςΓΔΘΛΞΠΣΥΦΨΩ]([0-9]+)?/g,
    (m, digits: string | undefined) => {
      const base = GREEK_UNICODE[m.charAt(0)];
      if (!base) return m;
      const cmd = base.trim();
      return digits ? `${cmd}_{${digits}} ` : `${cmd} `;
    },
  );

  return text.replace(/\s+/g, " ").trim();
}

// ---------------------------------------------------------------------------
// 中间记号 → LaTeX 的递归下降解析（无 eval、无第三方依赖）
// ---------------------------------------------------------------------------

interface ParseCtx {
  src: string;
  pos: number;
  /** V2.1.1 混写模式：允许把裸中文读成 \text{…} 原子（纯中文输入仍返回空）。 */
  allowText?: boolean;
}

type Node =
  | { t: "atom"; tex: string }
  | { t: "group"; inner: Node | null; closed: boolean; open?: string; close?: string; parts?: Node[] }
  | { t: "bin"; op: string; l: Node; r: Node; explicit?: boolean }
  | { t: "frac"; num: Node; den: Node }
  | { t: "sqrt"; body: Node }
  | { t: "pow"; base: Node; exp: string }
  | { t: "fn"; name: string; arg: Node | null };

function peek(ctx: ParseCtx): string {
  // 按完整码点读：𝕕/𝕡/𝔸 等是增补平面字符（代理对），src[pos] 只给半个。
  const cp = ctx.src.codePointAt(ctx.pos);
  return cp === undefined ? "" : String.fromCodePoint(cp);
}

function skipSpace(ctx: ParseCtx): void {
  // V2.1.1：兼容全角空格/不间断空格等 Unicode 空白（混写输入常见）。
  while (/\s/.test(peek(ctx))) ctx.pos += 1;
}

/** V2.1.1 裸数学符号 → LaTeX 命令（parseRelation/parseAtom 共用）。 */
const BARE_SYMBOLS: Record<string, string> = {
  "∈": "\\in",
  "∉": "\\notin",
  "∪": "\\cup",
  "∩": "\\cap",
  "∅": "\\emptyset",
  "∀": "\\forall",
  "∃": "\\exists",
  "∵": "\\because",
  "∴": "\\therefore",
  "⇒": "\\Rightarrow",
  "⇔": "\\Leftrightarrow",
  "⊆": "\\subseteq",
  "⊇": "\\supseteq",
  "⊂": "\\subset",
  "⊃": "\\supset",
};

/** 读一个原子：数字、字母（含下标）、LaTeX 命令、函数名。 */
function parseAtom(ctx: ParseCtx): Node | null {
  skipSpace(ctx);
  const ch = peek(ctx);
  if (!ch) return null;
  if (ch === "\\") {
    const m = /^\\[A-Za-z]+/.exec(ctx.src.slice(ctx.pos));
    if (!m) return null;
    ctx.pos += m[0].length;
    // V2.1.1：\text{…}/\mathrm{…} 等带花括号组的命令整体消费（欲证/只需证口述）。
    if (peek(ctx) === "{") {
      const g = ctx.src.slice(ctx.pos);
      const bm = /^\{(?:[^{}]|\{[^{}]*\})*\}/.exec(g);
      if (bm) {
        ctx.pos += bm[0].length;
        skipSpace(ctx);
        return { t: "atom", tex: `${m[0]}${bm[0]}` };
      }
    }
    // V2.1.1 前缀逻辑/量词命令（\because x、\forall x…）：消费其后的和式
    // 作为论元，避免被隐式乘法吞成「\because \cdot x」。
    if (/^\\(?:because|therefore|forall|exists)$/.test(m[0])) {
      skipSpace(ctx);
      const body = parseSum(ctx);
      return { t: "atom", tex: `${m[0]} ${body ? nodeTex(body) : ""}`.trim() };
    }
    // 命令自带尾随空格（\times ）：吃掉空白，防止被隐式乘法再乘一次。
    skipSpace(ctx);
    return { t: "atom", tex: `${m[0]} ` };
  }
  // V2.1.1 裸集合/逻辑符号（归一化漏网或符号面板直插）→ LaTeX 命令原子。
  const bareSym = BARE_SYMBOLS[ch];
  if (bareSym) {
    ctx.pos += ch.length;
    skipSpace(ctx);
    return { t: "atom", tex: `${bareSym} ` };
  }
  if (/[0-9]/.test(ch)) {
    const m = /^[0-9]+(?:\.[0-9]+)?/.exec(ctx.src.slice(ctx.pos));
    if (!m) return null;
    ctx.pos += m[0].length;
    return { t: "atom", tex: m[0] };
  }
  if (/[A-Za-z]/.test(ch)) {
    const rest = ctx.src.slice(ctx.pos);
    // 允许「sinx」连写（无空格）：函数名后直接跟自变量也认。
    // V2.0.5：反三角/双曲/余切等全函数族；长名在前防误切。
    const fn = /^(arcsinh|arccosh|arctanh|arcsin|arccos|arctan|sinh|cosh|tanh|sin|cos|tan|cot|sec|csc|ln|log|lim|exp)/.exec(rest);
    if (fn) {
      ctx.pos += fn[0].length;
      skipSpace(ctx);
      // log_2(x)：对数底作为下标渲染。
      let baseTex = "";
      if (fn[1] === "log" && peek(ctx) === "_") {
        ctx.pos += 1;
        skipSpace(ctx);
        const bm = /^[A-Za-z0-9]+/.exec(ctx.src.slice(ctx.pos));
        if (bm) {
          ctx.pos += bm[0].length;
          baseTex = bm[0].length > 1 ? `_{${bm[0]}}` : `_${bm[0]}`;
        }
      }
      const arg = parseUnary(ctx);
      return { t: "fn", name: `\\${fn[1]}${baseTex}`, arg };
    }
    // V2.0.5 函数记法：h(t)、f(x,y) 显式括号 → 函数调用而非隐式乘法。
    const call = /^([A-Za-z](?:_\{?[A-Za-z0-9]+\}?)?)\s*\(/.exec(rest);
    if (call) {
      ctx.pos += call[0].length;
      // 逗号分隔的多实参：f(x,y) 逐个解析，避免在逗号处截断。
      const args: string[] = [];
      const first = parseRelation(ctx);
      if (first) args.push(nodeTex(first));
      skipSpace(ctx);
      while (peek(ctx) === ",") {
        ctx.pos += 1;
        const a = parseRelation(ctx);
        if (a) args.push(nodeTex(a));
        skipSpace(ctx);
      }
      const closed = peek(ctx) === ")";
      if (closed) ctx.pos += 1;
      let name = call[1]!;
      const sub = /_([A-Za-z0-9]+)$/.exec(name);
      if (sub && sub[1] && sub[1].length > 1) name = name.replace(/_[A-Za-z0-9]+$/, `_{${sub[1]}}`);
      return { t: "atom", tex: `${name}\\left(${args.join(", ")}\\right)` };
    }
    const m = /^[A-Za-z](?:_\{?[A-Za-z0-9]+\}?)?/.exec(rest);
    if (!m) return null;
    ctx.pos += m[0].length;
    let tex = m[0];
    const sub = /_([A-Za-z0-9]+)$/.exec(tex);
    if (sub && sub[1] && sub[1].length > 1) tex = tex.replace(/_[A-Za-z0-9]+$/, `_{${sub[1]}}`);
    // 撇号导数：f' / f'' → f^{\prime}；f'(x) 整体是导函数调用。
    const primes = /^'+/.exec(ctx.src.slice(ctx.pos));
    if (primes) {
      ctx.pos += primes[0].length;
      tex = `${tex}^{${primes[0].length === 1 ? "\\prime" : "\\prime\\prime"}}`;
      skipSpace(ctx);
      if (peek(ctx) === "(") {
        ctx.pos += 1;
        const args: string[] = [];
        const first = parseRelation(ctx);
        if (first) args.push(nodeTex(first));
        skipSpace(ctx);
        while (peek(ctx) === ",") {
          ctx.pos += 1;
          const a = parseRelation(ctx);
          if (a) args.push(nodeTex(a));
          skipSpace(ctx);
        }
        if (peek(ctx) === ")") ctx.pos += 1;
        tex = `${tex}\\left(${args.join(", ")}\\right)`;
      }
    }
    return { t: "atom", tex };
  }
  // V2.1.1 混写模式：裸中文串读成 \text{…} 原子（令/则 等口述连接词）。
  if (ctx.allowText) {
    const cm = /^[㐀-鿿，。；、：！？]+/.exec(ctx.src.slice(ctx.pos));
    if (cm) {
      ctx.pos += cm[0].length;
      skipSpace(ctx);
      return { t: "atom", tex: `\\text{${cm[0]}}` };
    }
  }
  return null;
}

/** 括号组：显式闭合记 closed=true；口述「括号…」没闭合时在输入末尾隐式闭合。
 * V2.1.1：半开区间允许 [ 配 )、( 配 ]；顶层逗号 → 区间 \left[ a, b \right)。 */
function parseGroup(ctx: ParseCtx): Node | null {
  skipSpace(ctx);
  const open = peek(ctx);
  const closeMap: Record<string, string> = { "(": ")", "[": "]", "{": "}" };
  const close = closeMap[open];
  if (!close) return null;
  ctx.pos += 1;
  // 组内按完整关系式解析：f(x,y) 逗号项、∑_{n=1} 的等号、lim_{x \to 0} 都能消费。
  const inner = parseRelation(ctx);
  skipSpace(ctx);
  // 顶层逗号：区间读法 (a,b) / [a,b] / [a,b) / (a,b]。
  const parts: Node[] = inner ? [inner] : [];
  while (peek(ctx) === ",") {
    ctx.pos += 1;
    const p = parseRelation(ctx);
    if (p) parts.push(p);
    skipSpace(ctx);
  }
  const nxt = peek(ctx);
  const mismatched = (open === "[" && nxt === ")") || (open === "(" && nxt === "]");
  const closed = nxt === close || mismatched;
  const closeCh = closed ? nxt : close;
  if (closed) ctx.pos += 1;
  if (parts.length > 1) {
    return { t: "group", inner, closed, open, close: closeCh, parts };
  }
  return { t: "group", inner, closed, open, close: closeCh };
}

function parseUnary(ctx: ParseCtx): Node | null {
  skipSpace(ctx);
  const ch = peek(ctx);
  if (ch === "-") {
    ctx.pos += 1;
    const body = parseUnary(ctx);
    return body ? { t: "atom", tex: `-${nodeTex(body)}` } : null;
  }
  if (ch === "+") {
    ctx.pos += 1;
    return parseUnary(ctx);
  }
  if (ch === "√") {
    ctx.pos += 1;
    skipSpace(ctx);
    // n 次根：√[3](…)。
    let index = "";
    if (peek(ctx) === "[") {
      const close = ctx.src.indexOf("]", ctx.pos);
      if (close > ctx.pos) {
        index = ctx.src.slice(ctx.pos + 1, close).trim();
        ctx.pos = close + 1;
        skipSpace(ctx);
      }
    }
    const body =
      peek(ctx) === "(" || peek(ctx) === "[" || peek(ctx) === "{"
        ? parseGroup(ctx)
        : parseUnary(ctx);
    if (!body) return null;
    return index
      ? { t: "atom", tex: `\\sqrt[${index}]{${groupInnerTex(body)}}` }
      : { t: "sqrt", body };
  }
  if (ch === "∫" || ch === "∑") {
    ctx.pos += 1;
    let cmd = ch === "∫" ? "\\int" : "\\sum";
    // 上下限：∫_{a}^{b} / ∑_{n=1}^{\infty}（花括号组）。
    skipSpace(ctx);
    if (peek(ctx) === "_") {
      ctx.pos += 1;
      skipSpace(ctx);
      if (peek(ctx) === "{") {
        const g = parseGroup(ctx);
        cmd += `_{${groupInnerTex(g ?? { t: "atom", tex: "" }).replace(/ = /g, "=").trim()}}`;
      } else {
        const m = /^[A-Za-z0-9]+/.exec(ctx.src.slice(ctx.pos));
        if (m) {
          ctx.pos += m[0].length;
          cmd += `_{${m[0]}}`;
        }
      }
    }
    skipSpace(ctx);
    if (peek(ctx) === "^") {
      ctx.pos += 1;
      skipSpace(ctx);
      if (peek(ctx) === "{") {
        const g = parseGroup(ctx);
        cmd += `^{${groupInnerTex(g ?? { t: "atom", tex: "" }).trim()}}`;
      } else {
        const m = /^[A-Za-z0-9]+/.exec(ctx.src.slice(ctx.pos));
        if (m) {
          ctx.pos += m[0].length;
          cmd += `^{${m[0]}}`;
        }
      }
    }
    const body = parseSum(ctx);
    return { t: "atom", tex: `${cmd} ${body ? nodeTex(body) : ""}`.trim() };
  }
  // 极限趋向：lim_{x \to 0}（花括号组内是关系式）。
  if (ctx.src.slice(ctx.pos).startsWith("lim_{")) {
    ctx.pos += 4; // "lim_" 四字符，左花括号留给 parseGroup 消费。
    const g = parseGroup(ctx);
    const inner = g ? groupInnerTex(g) : "";
    const body = parseSum(ctx);
    return { t: "atom", tex: `\\lim_{${inner}} ${body ? nodeTex(body) : ""}`.trim() };
  }
  // 绝对值 |…|（成对扫描，避免内层把右竖线当新绝对值起点）。
  if (ch === "|") {
    const close = ctx.src.indexOf("|", ctx.pos + 1);
    if (close > ctx.pos) {
      const innerSrc = ctx.src.slice(ctx.pos + 1, close);
      const sub: ParseCtx = { src: innerSrc, pos: 0 };
      const inner = parseRelation(sub);
      ctx.pos = close + 1;
      return { t: "atom", tex: `\\left|${inner ? nodeTex(inner) : ""}\\right|` };
    }
    ctx.pos += 1;
    const inner = parseSum(ctx);
    return { t: "atom", tex: `\\left|${inner ? nodeTex(inner) : ""}\\right|` };
  }
  // 成对绝对值记号 𝔸(…)（「x的绝对值」归一化产物）。
  if (ch === "𝔸") {
    ctx.pos += ch.length;
    skipSpace(ctx);
    if (peek(ctx) !== "(") return null;
    const g = parseGroup(ctx);
    return { t: "atom", tex: `\\left|${g ? groupInnerTex(g) : ""}\\right|` };
  }
  // 微分算子 ⅆy → \mathrm{d}y；导数 𝕕(y,x[,n]) / 偏导 𝕡。
  if (ch === "ⅆ") {
    ctx.pos += 1;
    skipSpace(ctx);
    const v = parseUnary(ctx);
    return { t: "atom", tex: `\\mathrm{d}${v ? nodeTex(v) : ""}` };
  }
  if (ch === "𝕕" || ch === "𝕡") {
    const partial = ch === "𝕡";
    ctx.pos += ch.length;
    skipSpace(ctx);
    if (peek(ctx) !== "(") return null;
    ctx.pos += 1;
    const y = parseSum(ctx);
    skipSpace(ctx);
    if (peek(ctx) !== ",") return null;
    ctx.pos += 1;
    const x = parseSum(ctx);
    skipSpace(ctx);
    let order = "";
    if (peek(ctx) === ",") {
      ctx.pos += 1;
      const om = /^[0-9n]+/.exec(ctx.src.slice(ctx.pos).trim());
      if (om) {
        ctx.pos = ctx.src.indexOf(om[0], ctx.pos) + om[0].length;
        order = om[0];
      }
    }
    skipSpace(ctx);
    if (peek(ctx) === ")") ctx.pos += 1;
    const d = partial ? "\\partial " : "\\mathrm{d}";
    const yTex = y ? nodeTex(y) : "";
    const xTex = x ? nodeTex(x) : "";
    if (!yTex) return { t: "atom", tex: `\\frac{${d}}{${d}${xTex}}` };
    return {
      t: "atom",
      tex: `\\frac{${d}${order ? `^{${order}}` : ""}${yTex}}{${d}${xTex}${order ? `^{${order}}` : ""}}`,
    };
  }
  // 组合 ℂ(n,k) / 排列 ℙ(n,k)。
  if (ch === "ℂ" || ch === "ℙ") {
    const binom = ch === "ℂ";
    ctx.pos += 1;
    skipSpace(ctx);
    if (peek(ctx) !== "(") return null;
    ctx.pos += 1;
    const nn = parseSum(ctx);
    skipSpace(ctx);
    if (peek(ctx) === ",") ctx.pos += 1;
    const kk = parseSum(ctx);
    skipSpace(ctx);
    if (peek(ctx) === ")") ctx.pos += 1;
    const nTex = nn ? nodeTex(nn) : "n";
    const kTex = kk ? nodeTex(kk) : "k";
    return {
      t: "atom",
      tex: binom ? `\\binom{${nTex}}{${kTex}}` : `A_{${nTex}}^{${kTex}}`,
    };
  }
  if (ch === "\\" && /^\\(vec|hat|bar|overline|dot|tilde)\b/.test(ctx.src.slice(ctx.pos))) {
    return parseAccent(ctx);
  }
  if (ch === "(" || ch === "[" || ch === "{") {
    const g = parseGroup(ctx);
    return g ? applyPostfix(ctx, g) : null;
  }
  const atom = parseAtom(ctx);
  return atom ? applyPostfix(ctx, atom) : null;
}

/** 后缀：²/³/^N/^(组)/%（百分号转义为 LaTeX 的 \%）。 */
function applyPostfix(ctx: ParseCtx, base: Node): Node {
  let node = base;
  for (;;) {
    skipSpace(ctx);
    const ch = peek(ctx);
    if (ch === "%") {
      ctx.pos += 1;
      node = { t: "atom", tex: `${nodeTex(node)}\\%` };
      continue;
    }
    if (ch === "\\" && ctx.src.slice(ctx.pos).startsWith("\\%")) {
      ctx.pos += 2;
      node = { t: "atom", tex: `${nodeTex(node)}\\%` };
      continue;
    }
    if (ch === "²" || ch === "³") {
      ctx.pos += 1;
      node = { t: "pow", base: node, exp: ch === "²" ? "2" : "3" };
      continue;
    }
    if (ch === "!") {
      ctx.pos += 1;
      node = { t: "atom", tex: `${nodeTex(node)}!` };
      continue;
    }
    if (ch === "^") {
      ctx.pos += 1;
      skipSpace(ctx);
      if (peek(ctx) === "(" || peek(ctx) === "{") {
        const g = parseGroup(ctx);
        node = { t: "pow", base: node, exp: g ? groupInnerTex(g) : "" };
      } else {
        const m = /^-?[0-9]+(?:\.[0-9]+)?|^-?[A-Za-z]/.exec(ctx.src.slice(ctx.pos));
        if (m) {
          ctx.pos += m[0].length;
          node = { t: "pow", base: node, exp: m[0] };
        }
      }
      continue;
    }
    break;
  }
  return node;
}

function parseProduct(ctx: ParseCtx): Node | null {
  let left = parseUnary(ctx);
  if (!left) return null;
  for (;;) {
    skipSpace(ctx);
    const ch = peek(ctx);
    if (ch === "*") {
      const mark = ctx.pos;
      ctx.pos += 1;
      const right = parseUnary(ctx);
      if (!right) {
        // 尾部残留乘号：回退到运算符之前，保留完整左式。
        ctx.pos = mark;
        break;
      }
      left = { t: "bin", op: "*", l: left, r: right, explicit: true };
      continue;
    }
    if (ch === "/") {
      const mark = ctx.pos;
      ctx.pos += 1;
      const right = parseUnary(ctx);
      if (!right) {
        // 尾部残留除号：不生成缺分母的 frac，回退保留完整左式。
        ctx.pos = mark;
        break;
      }
      left = { t: "frac", num: left, den: right };
      continue;
    }
    // 显式 LaTeX 二元运算符（口述「乘/除以」词表替换的产物）。
    const opMatch = /^\\(?:times|cdot|div|pm)\b ?/.exec(ctx.src.slice(ctx.pos));
    if (opMatch) {
      const mark = ctx.pos;
      ctx.pos += opMatch[0].length;
      const right = parseUnary(ctx);
      if (!right) {
        ctx.pos = mark;
        break;
      }
      const op = opMatch[0].trim();
      left =
        op === "\\div"
          ? { t: "frac", num: left, den: right }
          : { t: "bin", op: `${op} `, l: left, r: right, explicit: true };
      continue;
    }
    // 关系/箭头命令（\to \leq…）不是因子：留给 parseRelation 消费，
    // 否则 lim_{x \to 0} 组内的箭头会被隐式乘法吞成 x·(→0)。
    if (/^\\(?:to|neq|leq|geq|approx|equiv|pm|notin|subseteq|supseteq|subset|supset|in|cup|cap|forall|exists|because|therefore|Rightarrow|Leftrightarrow|emptyset|ll|gg|propto|sim|parallel|perp)\b/.test(ctx.src.slice(ctx.pos))) {
      break;
    }
    // V2.1.1 前缀逻辑/量词命令（\because x、\forall x）不是乘数：
    // 左侧是这类原子时停止隐式乘法，交给 parseRelation 消费右侧。
    if (left.t === "atom" && /^\\(?:because|therefore|forall|exists)\b/.test(left.tex)) {
      break;
    }
    // 隐式乘法：2x、3(a+b)、(a)(b)；V2.0.5 追加微分算子 ⅆ 与绝对值 |。
    if (ch && /[0-9A-Za-z\\(√\[|ⅆ𝔸]/.test(ch)) {
      const right = parseUnary(ctx);
      if (!right) break;
      // V2.1.1 中文文本原子（令/则/欲证…）不是乘数——并置衔接
      // （op 为空串，渲染只留空格），避免「\text{令} \cdot t」。
      if (
        (right.t === "atom" && right.tex.startsWith("\\text{")) ||
        (left.t === "atom" && left.tex.startsWith("\\text{"))
      ) {
        left = { t: "bin", op: "", l: left, r: right };
        continue;
      }
      left = { t: "bin", op: "*", l: left, r: right };
      continue;
    }
    break;
  }
  return left;
}

/** 向量/上箭头修饰：\vec a → \vec{a}（作为乘积项参与运算）。 */
function parseAccent(ctx: ParseCtx): Node | null {
  const m = /^\\(vec|hat|bar|overline|dot|tilde)\b ?/.exec(ctx.src.slice(ctx.pos));
  if (!m) return null;
  ctx.pos += m[0].length;
  skipSpace(ctx);
  const arg = parseUnary(ctx);
  if (!arg) return null;
  return applyPostfix(ctx, { t: "atom", tex: `\\${m[1]}{${nodeTex(arg)}}` });
}

function parseSum(ctx: ParseCtx): Node | null {
  let left = parseProduct(ctx);
  if (!left) return null;
  for (;;) {
    skipSpace(ctx);
    const ch = peek(ctx);
    if (ch === "+" || ch === "-") {
      ctx.pos += 1;
      const right = parseProduct(ctx);
      if (!right) break;
      left = { t: "bin", op: ch, l: left, r: right };
      continue;
    }
    break;
  }
  return left;
}

function parseRelation(ctx: ParseCtx): Node | null {
  let left = parseSum(ctx);
  if (!left) return null;
  for (;;) {
    skipSpace(ctx);
    const rest = ctx.src.slice(ctx.pos);
    // V2.1.1：命令后允许无尾随空格（符号面板直插 \in[0,1) 也认）。
    const m = /^(<=|>=|!=|=|<|>|\\(?:neq|leq|geq|approx|equiv|to|pm|notin|subseteq|supseteq|subset|supset|in|cup|cap|forall|exists|because|therefore|Rightarrow|Leftrightarrow|ll|gg|propto|sim|parallel|perp)(?![A-Za-z]) ?)/.exec(rest);
    // V2.1.1 裸符号关系（∈∉∪∩⇒…）：归一化漏网时也认。
    const bare = m ? null : BARE_SYMBOLS[peek(ctx)];
    // V2.1.1 混写：中文连接词（，则/且/故…归一化后剩余的裸中文）作为
    // 顺承连接符消费，右侧接着解析关系式（整句「令…，则…」不断链）。
    if (!m && !bare && ctx.allowText) {
      const cm = /^[㐀-鿿，。；、：！？]+/.exec(rest);
      if (cm) {
        ctx.pos += cm[0].length;
        skipSpace(ctx);
        const right = parseSum(ctx);
        if (!right) break;
        left = { t: "bin", op: `\\text{${cm[0]}} `, l: left, r: right };
        continue;
      }
    }
    if (!m && !bare) break;
    const matched = m ? m[0] : peek(ctx);
    ctx.pos += matched.length;
    const right = parseSum(ctx);
    if (!right) break;
    const opTex = bare
      ? `${bare} `
      : matched === "<=" ? "\\leq " : matched === ">=" ? "\\geq " : matched === "!=" ? "\\neq " : matched;
    left = { t: "bin", op: opTex, l: left, r: right };
  }
  return left;
}

/** 组内容（不带外层括号）。V2.2.1 去尾空格：\pi 命令自带尾空格，
 * 做分子/分母/函数参数时不能把空格带进 \frac{…}（\frac{\pi }{2}）。 */
function groupInnerTex(node: Node): string {
  if (node.t !== "group") return nodeTex(node).trim();
  return node.inner ? nodeTex(node.inner).trim() : "";
}

/** 节点 → LaTeX（括号语义读法：含运算符的分组显式带括号）。 */
function nodeTex(node: Node): string {
  switch (node.t) {
    case "atom":
      return node.tex;
    case "group": {
      const open = node.open ?? "(";
      const close = node.close ?? ")";
      const ldelim = open === "[" ? "\\left[" : open === "{" ? "\\left\\{" : "\\left(";
      const rdelim = close === "]" ? "\\right]" : close === "}" ? "\\right\\}" : "\\right)";
      // V2.1.1：顶层逗号区间 [a,b)、(a,b]、[a,b] 按实际定界符渲染。
      if (node.parts && node.parts.length > 1) {
        return `${ldelim}${node.parts.map((p) => nodeTex(p)).join(", ")}${rdelim}`;
      }
      const inner = node.inner;
      if (!inner) return "";
      const tex = nodeTex(inner);
      // 非圆括号边界按实际定界符渲染。
      if (open !== "(" || close !== ")") {
        return `${ldelim}${tex}${rdelim}`;
      }
      return inner.t === "bin" || inner.t === "frac" ? `\\left(${tex}\\right)` : tex;
    }
    case "pow":
      return `${nodeTex(node.base)}^{${node.exp}}`;
    case "sqrt":
      return `\\sqrt{${groupInnerTex(node.body)}}`;
    case "frac":
      return `\\frac{${groupInnerTex(node.num)}}{${groupInnerTex(node.den)}}`;
    case "fn": {
      const a = node.arg;
      const inner = a ? (a.t === "group" ? groupInnerTex(a) : nodeTex(a)) : "{}";
      return `${node.name}\\left(${inner}\\right)`;
    }
    case "bin": {
      const l = nodeTex(node.l);
      const r = nodeTex(node.r);
      if (node.op === "*") return `${l} \\cdot ${r}`;
      return `${l} ${node.op}${node.op.length > 1 ? "" : " "}${r}`;
    }
  }
}

/** 节点 → 平铺读法（去掉不改变运算次序的冗余括号）。 */
function flatTex(node: Node): string {
  switch (node.t) {
    case "atom":
      return node.tex;
    case "group": {
      if (node.parts && node.parts.length > 1) {
        const open = node.open ?? "(";
        const close = node.close ?? ")";
        const ldelim = open === "[" ? "\\left[" : open === "{" ? "\\left\\{" : "\\left(";
        const rdelim = close === "]" ? "\\right]" : close === "}" ? "\\right\\}" : "\\right)";
        return `${ldelim}${node.parts.map((p) => flatTex(p)).join(", ")}${rdelim}`;
      }
      return node.inner ? flatTex(node.inner) : "";
    }
    case "pow":
      return `${flatTex(node.base)}^{${node.exp}}`;
    case "sqrt":
      return `\\sqrt{${flatTex(node.body)}}`;
    case "frac":
      return `\\frac{${groupInnerTex(node.num)}}{${groupInnerTex(node.den)}}`;
    case "fn": {
      const a = node.arg;
      const inner = a ? (a.t === "group" ? groupInnerTex(a) : flatTex(a)) : "{}";
      return `${node.name}\\left(${inner}\\right)`;
    }
    case "bin": {
      const l = flatTex(node.l);
      const r = flatTex(node.r);
      if (node.op === "*") return `${l} \\cdot ${r}`;
      return `${l} ${node.op}${node.op.length > 1 ? "" : " "}${r}`;
    }
  }
}

/** 把和链最右的 frac 提出：A ± (B/C) → (A ± B)/C。 */
function liftRightmostFrac(sum: Node): Node | null {
  if (sum.t !== "bin" || (sum.op !== "+" && sum.op !== "-")) return null;
  if (sum.r.t === "frac") {
    return {
      t: "frac",
      num: { t: "bin", op: sum.op, l: sum.l, r: sum.r.num },
      den: sum.r.den,
    };
  }
  if (sum.r.t === "bin") {
    const inner = liftRightmostFrac(sum.r);
    if (inner) return { t: "bin", op: sum.op, l: sum.l, r: inner };
  }
  return null;
}

/**
 * 除法作用域歧义：`A + B / C` 的「除以」可能只管最后一项，也可能管整个
 * 前面的和。枚举把除法提升到更外层的读法，与字面读法一起构成候选序列。
 */
function divisionVariants(node: Node): Node[] {
  const out: Node[] = [];
  const walk = (n: Node): void => {
    if (n.t === "group" && n.inner) {
      walk(n.inner);
      return;
    }
    if (n.t === "bin" && (n.op === "+" || n.op === "-")) {
      const lifted = liftRightmostFrac(n);
      if (lifted) out.push(lifted);
      walk(n.l);
      walk(n.r);
    }
  };
  walk(node);
  return out;
}

/** 隐式乘积的左结合因子链（bin* 左链展开；显式乘号不算隐式链）。 */
function productFactors(node: Node): Node[] | null {
  if (node.t === "bin" && node.op === "*") {
    if (node.explicit) return [node];
    const left = productFactors(node.l);
    const right = productFactors(node.r);
    if (!left || !right) return null;
    return [...left, ...right];
  }
  return [node];
}

/** 因子链 → 左结合乘积树（单因子原样返回）。 */
function chainProduct(factors: Node[]): Node {
  let acc = factors[0]!;
  for (let i = 1; i < factors.length; i += 1) {
    acc = { t: "bin", op: "*", l: acc, r: factors[i]! };
  }
  return acc;
}

/** 替换树中某个节点（引用相等定位），返回新树。 */
function replaceNode(node: Node, target: Node, replacement: Node): Node {
  if (node === target) return replacement;
  switch (node.t) {
    case "bin": {
      const l = replaceNode(node.l, target, replacement);
      const r = replaceNode(node.r, target, replacement);
      return l === node.l && r === node.r
        ? node
        : { t: "bin", op: node.op, l, r, ...(node.explicit ? { explicit: true } : {}) };
    }
    case "group": {
      if (!node.inner) return node;
      const inner = replaceNode(node.inner, target, replacement);
      return inner === node.inner
        ? node
        : { t: "group", inner, closed: node.closed, open: node.open, close: node.close };
    }
    case "frac": {
      const num = replaceNode(node.num, target, replacement);
      const den = replaceNode(node.den, target, replacement);
      return num === node.num && den === node.den ? node : { t: "frac", num, den };
    }
    case "sqrt": {
      const body = replaceNode(node.body, target, replacement);
      return body === node.body ? node : { t: "sqrt", body };
    }
    case "pow": {
      const base = replaceNode(node.base, target, replacement);
      return base === node.base ? node : { t: "pow", base, exp: node.exp };
    }
    case "fn": {
      if (!node.arg) return node;
      const arg = replaceNode(node.arg, target, replacement);
      return arg === node.arg ? node : { t: "fn", name: node.name, arg };
    }
    default:
      return node;
  }
}

/**
 * V2.0.6 除法 × 隐式乘积的全辖域歧义（用户核心诉求：10-Y÷4Y 不能只给一种读法）。
 *
 * 解析器里「/」「÷」只吃单个因子做分母，尾部隐式乘因子留在分数外面，
 * 字面树形如 (Y/4)·Y。这里把「A ÷ B·C」的除法辖域歧义补全：分母可以
 * 继续吸收隐式乘积链的前 k 个尾因子（k=1…n-1），剩余因子留在外面乘；
 * 再对每个变体走和式除法提升，把「(10-Y)/(4Y)」这类读法也带上。
 * 显式乘号（*、×、\cdot）不构成隐式链，不造歧义。
 */
function implicitDenVariants(root: Node): Node[] {
  type Chain = { node: Node; factors: Node[]; host: Node | null };
  const chains: Chain[] = [];
  const collect = (n: Node, parent: Node | null): void => {
    if (n.t === "bin" && n.op === "*" && !n.explicit) {
      const parentIsImplicit =
        parent !== null && parent.t === "bin" && parent.op === "*" && !parent.explicit;
      if (!parentIsImplicit) {
        const factors = productFactors(n);
        if (factors && factors.length >= 2) chains.push({ node: n, factors, host: parent });
      }
    }
    switch (n.t) {
      case "bin":
        collect(n.l, n);
        collect(n.r, n);
        break;
      case "frac":
        collect(n.num, n);
        collect(n.den, n);
        break;
      case "group":
        if (n.inner) collect(n.inner, n);
        break;
      case "sqrt":
        collect(n.body, n);
        break;
      case "pow":
        collect(n.base, n);
        break;
      default:
        break;
    }
  };
  collect(root, null);
  const out: Node[] = [];
  for (const { node, factors, host } of chains) {
    const first = factors[0]!;
    // 沿首因子右脊找 frac（首因子本身是 frac 最常见：a÷2b → (a/2)·b）。
    let frac: Extract<Node, { t: "frac" }> | null = null;
    let cur: Node = first;
    for (;;) {
      if (cur.t === "frac") {
        frac = cur;
        break;
      }
      if (cur.t === "bin" && cur.op === "*" && !cur.explicit) {
        cur = cur.r;
        continue;
      }
      break;
    }
    if (!frac) continue;
    const f = frac;
    // V2.1.3 和式提升读法优先：链是和式右支且首因子即 frac 时，
    // 口述「t方减6除以5t」更常意在 (t²−6)/(5t) / (t²−6)/5·t，
    // 先给这两类，再给字面吸收读法，防重要读法被 8 上限挤掉。
    if (
      host &&
      host.t === "bin" &&
      (host.op === "+" || host.op === "-") &&
      host.r === node &&
      first === f
    ) {
      const liftedSum: Node = {
        t: "frac",
        num: { t: "bin", op: host.op, l: host.l, r: f.num },
        den: f.den,
      };
      const tail = factors.slice(1);
      const v2: Node =
        tail.length > 0 ? { t: "bin", op: "*", l: liftedSum, r: chainProduct(tail) } : liftedSum;
      const full2 = replaceNode(root, host, v2);
      out.push(full2);
      for (const lifted of divisionVariants(full2)) out.push(lifted);
    }
    for (let k = 1; k < factors.length; k += 1) {
      const absorbed = factors.slice(1, k + 1);
      const rest = factors.slice(k + 1);
      const newF: Node = { t: "frac", num: f.num, den: chainProduct([f.den, ...absorbed]) };
      const variant = rest.length > 0 ? chainProduct([newF, ...rest]) : newF;
      const full = replaceNode(root, node, variant);
      out.push(full);
      // 吸收后的树再走和式除法提升：10-Y/(4Y) → (10-Y)/(4Y)。
      for (const lifted of divisionVariants(full)) out.push(lifted);
      // V2.1.3 吸收后还要走分数辖域：ht=t²−6/5·t → (t²−6)/5·t，
      // 否则「(T²−6)/5T」这类分子吸收左侧和项的读法会被漏掉。
      for (const lifted of fracBoundaryVariants(full)) out.push(lifted);
      if (out.length >= FORMULA_MAX_CANDIDATES * 2) return out;
    }
  }
  return out;
}

/** 常见物质中文小词表 → 化学式（长词在前防误切）。 */
const CHEM_WORDS: [string, string][] = [
  // V2.1.1b 化学全面：更多常见物质口述名（长词在前，不抢既有键）。
  ["氢氧化钾", "KOH"],
  ["氢氧化钡", "Ba(OH)2"],
  ["二氧化硫", "SO2"],
  ["三氧化硫", "SO3"],
  ["二氧化氮", "NO2"],
  ["一氧化氮", "NO"],
  ["五氧化二磷", "P2O5"],
  ["氧化镁", "MgO"],
  ["氧化铝", "Al2O3"],
  ["氧化铜", "CuO"],
  ["氯化钠", "NaCl"],
  ["氯化钾", "KCl"],
  ["氯化钙", "CaCl2"],
  ["氯化钡", "BaCl2"],
  ["氯化银", "AgCl"],
  ["氯化铵", "NH4Cl"],
  ["硫化氢", "H2S"],
  ["碳酸钾", "K2CO3"],
  ["碳酸钡", "BaCO3"],
  ["硝酸钾", "KNO3"],
  ["硝酸钠", "NaNO3"],
  ["硝酸钡", "Ba(NO3)2"],
  ["氨水", "NH3·H2O"],
  ["氨气", "NH3"],
  ["生石灰", "CaO"],
  ["熟石灰", "Ca(OH)2"],
  ["消石灰", "Ca(OH)2"],
  ["石灰石", "CaCO3"],
  ["大理石", "CaCO3"],
  ["纯碱", "Na2CO3"],
  ["小苏打", "NaHCO3"],
  ["苏打", "Na2CO3"],
  ["烧碱", "NaOH"],
  ["火碱", "NaOH"],
  ["苛性钠", "NaOH"],
  ["食盐", "NaCl"],
  ["双氧水", "H2O2"],
  ["过氧化氢", "H2O2"],
  ["臭氧", "O3"],
  ["碳酸氢钠", "NaHCO3"],
  ["氢氧化钠", "NaOH"],
  ["氢氧化钙", "Ca(OH)2"],
  ["氢氧化铜", "Cu(OH)2"],
  ["高锰酸钾", "KMnO4"],
  ["二氧化碳", "CO2"],
  ["一氧化碳", "CO"],
  ["硫酸亚铁", "FeSO4"],
  ["硫酸铜", "CuSO4"],
  ["硫酸钡", "BaSO4"],
  ["硫酸钠", "Na2SO4"],
  ["硫酸锌", "ZnSO4"],
  ["硫酸镁", "MgSO4"],
  ["硫酸钙", "CaSO4"],
  ["硫酸铝", "Al2(SO4)3"],
  ["硫酸铁", "Fe2(SO4)3"],
  ["碳酸钙", "CaCO3"],
  ["碳酸钠", "Na2CO3"],
  ["硝酸银", "AgNO3"],
  ["硝酸铜", "Cu(NO3)2"],
  ["氯化亚铁", "FeCl2"],
  ["氯化铁", "FeCl3"],
  ["葡萄糖", "C6H12O6"],
  ["氧化钙", "CaO"],
  // V2.1.3 补齐常见分解反应产物/反应物（氢氧化铜受热、氯酸钾制氧）。
  ["氧化铜", "CuO"],
  ["氯酸钾", "KClO3"],
  ["苯甲酸", "C6H5COOH"],
  ["苯酚", "C6H5OH"],
  ["苯胺", "C6H5NH2"],
  ["甲苯", "C6H5CH3"],
  ["乙酸", "CH3COOH"],
  ["硫酸", "H2SO4"],
  ["盐酸", "HCl"],
  ["硝酸", "HNO3"],
  ["甲烷", "CH4"],
  ["乙醇", "C2H5OH"],
  ["氧气", "O2"],
  ["氢气", "H2"],
  ["氮气", "N2"],
  ["氯气", "Cl2"],
  ["水", "H2O"],
  ["苯", "C6H6"],
  // V2.1.1 单质：中文元素名 → 符号（放在化合物词之后，长词优先不抢切）。
  ["硫", "S"],
  ["铁", "Fe"],
  ["铜", "Cu"],
  ["碳", "C"],
  ["磷", "P"],
  ["钠", "Na"],
  ["镁", "Mg"],
  ["铝", "Al"],
  ["硅", "Si"],
];

/** 反应条件口述词 → 箭头上方文案（长词在前）。 */
const CHEM_CONDITIONS: [string, string][] = [
  ["MnO2催化", "MnO_{2}"],
  ["二氧化锰催化", "MnO_{2}"],
  // V2.1.1b 更多条件口述（长词在前，「二氧化锰」单独出现也作条件）。
  ["二氧化锰作催化剂", "MnO_{2}"],
  ["浓硫酸催化", "浓H_{2}SO_{4}"],
  ["二氧化锰", "MnO_{2}"],
  ["电解", "通电"],
  ["催化剂", "催化剂"],
  ["催化", "催化剂"],
  ["点燃", "点燃"],
  ["加热", "\\triangle "],
  ["△", "\\triangle "],
  // V2.1.3 组合条件长词在前，防被「高温」「高压」拆成两条。
  ["高温高压催化剂", "高温、高压、催化剂"],
  ["高温高压", "高温、高压"],
  ["高温", "高温"],
  ["高压", "高压"],
  ["通电", "通电"],
  ["光照", "光照"],
  // V2.1.3 更多条件口述（长词在前；浓硫酸催化已在上文）。
  ["铂催化", "Pt"],
  ["镍催化", "Ni"],
  ["铁催化", "Fe"],
  ["浓硫酸", "浓H_{2}SO_{4}"],
  ["稀硫酸", "稀H_{2}SO_{4}"],
  ["水浴加热", "水浴\\triangle "],
  ["放电", "放电"],
];

/** 多原子离子根：结尾数字属于下标而不是电荷数（NH4+ 的 4 不是电荷）。 */
const ION_ROOTS = ["NH4", "HCO3", "MnO4", "ClO3", "SO4", "SO3", "NO3", "NO2", "CO3", "PO4", "OH"];

/**
 * V2.1.1b 离子中文口述名 → LaTeX（长词在前：碳酸氢根 先于 碳酸根）。
 * 「铁离子」默认三价（亚铁离子二价）；「xx根」按常见酸根电荷。
 */
const ION_CN_WORDS: [string, string][] = [
  ["碳酸氢根离子", "\\mathrm{HCO_{3}}^{-}"],
  ["硫酸氢根离子", "\\mathrm{HSO_{4}}^{-}"],
  ["磷酸二氢根离子", "\\mathrm{H_{2}PO_{4}}^{-}"],
  ["高锰酸根离子", "\\mathrm{MnO_{4}}^{-}"],
  ["碳酸氢根", "\\mathrm{HCO_{3}}^{-}"],
  ["硫酸氢根", "\\mathrm{HSO_{4}}^{-}"],
  ["磷酸二氢根", "\\mathrm{H_{2}PO_{4}}^{-}"],
  ["高锰酸根", "\\mathrm{MnO_{4}}^{-}"],
  ["氢氧根离子", "\\mathrm{OH}^{-}"],
  ["铵根离子", "\\mathrm{NH_{4}}^{+}"],
  ["硝酸根离子", "\\mathrm{NO_{3}}^{-}"],
  ["硫酸根离子", "\\mathrm{SO_{4}}^{2-}"],
  ["亚硫酸根离子", "\\mathrm{SO_{3}}^{2-}"],
  ["碳酸根离子", "\\mathrm{CO_{3}}^{2-}"],
  ["磷酸根离子", "\\mathrm{PO_{4}}^{3-}"],
  ["氯酸根离子", "\\mathrm{ClO_{3}}^{-}"],
  ["次氯酸根离子", "\\mathrm{ClO}^{-}"],
  ["硅酸根离子", "\\mathrm{SiO_{3}}^{2-}"],
  ["锰酸根离子", "\\mathrm{MnO_{4}}^{2-}"],
  ["醋酸根离子", "\\mathrm{CH_{3}COO}^{-}"],
  ["乙酸根离子", "\\mathrm{CH_{3}COO}^{-}"],
  ["硫氰酸根离子", "\\mathrm{SCN}^{-}"],
  ["氢氧根", "\\mathrm{OH}^{-}"],
  ["铵根", "\\mathrm{NH_{4}}^{+}"],
  ["硝酸根", "\\mathrm{NO_{3}}^{-}"],
  ["硫酸根", "\\mathrm{SO_{4}}^{2-}"],
  ["亚硫酸根", "\\mathrm{SO_{3}}^{2-}"],
  ["碳酸根", "\\mathrm{CO_{3}}^{2-}"],
  ["磷酸根", "\\mathrm{PO_{4}}^{3-}"],
  ["氯酸根", "\\mathrm{ClO_{3}}^{-}"],
  ["次氯酸根", "\\mathrm{ClO}^{-}"],
  ["硅酸根", "\\mathrm{SiO_{3}}^{2-}"],
  ["锰酸根", "\\mathrm{MnO_{4}}^{2-}"],
  ["醋酸根", "\\mathrm{CH_{3}COO}^{-}"],
  ["乙酸根", "\\mathrm{CH_{3}COO}^{-}"],
  ["硫氰酸根", "\\mathrm{SCN}^{-}"],
  ["亚铁离子", "\\mathrm{Fe}^{2+}"],
  ["铁离子", "\\mathrm{Fe}^{3+}"],
  ["亚铜离子", "\\mathrm{Cu}^{+}"],
  ["铜离子", "\\mathrm{Cu}^{2+}"],
  ["铝离子", "\\mathrm{Al}^{3+}"],
  ["镁离子", "\\mathrm{Mg}^{2+}"],
  ["钙离子", "\\mathrm{Ca}^{2+}"],
  ["钡离子", "\\mathrm{Ba}^{2+}"],
  ["锌离子", "\\mathrm{Zn}^{2+}"],
  ["钠离子", "\\mathrm{Na}^{+}"],
  ["钾离子", "\\mathrm{K}^{+}"],
  ["银离子", "\\mathrm{Ag}^{+}"],
  ["氢离子", "\\mathrm{H}^{+}"],
  ["氯离子", "\\mathrm{Cl}^{-}"],
  ["溴离子", "\\mathrm{Br}^{-}"],
  ["碘离子", "\\mathrm{I}^{-}"],
  ["氟离子", "\\mathrm{F}^{-}"],
  ["硫离子", "\\mathrm{S}^{2-}"],
  ["氧离子", "\\mathrm{O}^{2-}"],
];

/** 元素+计数序列 → 下标化学式（允许前置系数；无计数且无其他化学标记时返回 null）。 */
function chemBody(text: string): { tex: string; sawCount: boolean } | null {
  let body = text;
  let coeff = "";
  const cm = /^([0-9]+)(?=[A-Z(])/.exec(body);
  if (cm) {
    coeff = cm[1]!;
    body = body.slice(cm[1]!.length);
  }
  if (!/^[A-Z(][A-Za-z0-9()]*$/.test(body)) return null;
  let out = "";
  let i = 0;
  let sawCount = false;
  while (i < body.length) {
    const two = body.slice(i, i + 2);
    const one = body.slice(i, i + 1);
    if (/^[A-Z][a-z]$/.test(two) && ELEMENTS.has(two)) {
      out += two;
      i += 2;
    } else if (/^[A-Z]$/.test(one) && ELEMENTS.has(one)) {
      out += one;
      i += 1;
    } else if (one === "(" || one === ")") {
      out += one === "(" ? "\\left(" : "\\right)";
      i += 1;
    } else if (/[0-9]/.test(one)) {
      const m = /^[0-9]+/.exec(body.slice(i));
      if (!m) return null;
      out += `_{${m[0]}}`;
      sawCount = true;
      i += m[0].length;
    } else {
      return null;
    }
  }
  return { tex: coeff + out, sawCount };
}

/**
 * 单个化学物种：中文俗名/离子电荷/结晶水/物态后缀 → LaTeX。
 * 例：Na+ → \mathrm{Na}^{+}；Ca2+ → \mathrm{Ca}^{2+}；SO4^2- → \mathrm{SO_{4}}^{2-}；
 * CuSO4·5H2O → CuSO_{4} \cdot 5H_{2}O；CO2气体 → CO_{2}\uparrow。
 */
function chemSpecies(raw: string): string | null {
  let text = raw.trim().replace(/\s+/g, "");
  if (!text) return null;
  // V2.1.1b 离子中文口述（铁离子/硫酸根/氢氧根…）：整词精确命中直接给电荷上标。
  for (const [zh, tex] of ION_CN_WORDS) {
    if (text === zh) return tex;
  }
  // V2.1.2 化合价口述「二价铁离子/3价铁/二价硫离子」：价数→电荷上标。
  // 金属默认正价，非金属（硫/氧/氯/溴/碘/氟）默认负价；「离子」二字可省。
  const valence = /^([一二三四五六七八九]|[0-9]+)价(.+?)(?:离子)?$/.exec(text);
  if (valence) {
    const CN_NUM: Record<string, number> = {
      一: 1, 二: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9,
    };
    const mag = CN_NUM[valence[1]!] ?? Number(valence[1]);
    let root = valence[2]!;
    for (const [zh, formula] of CHEM_WORDS) {
      if (root.includes(zh)) root = root.split(zh).join(formula);
    }
    // 卤族单质不在 CHEM_WORDS（只有氯气等双原子分子）：价数口述按原子符号。
    const ATOM_CN: Record<string, string> = { 氯: "Cl", 溴: "Br", 碘: "I", 氟: "F" };
    if (ATOM_CN[root]) root = ATOM_CN[root]!;
    if (mag >= 1 && /^[A-Z][a-z]?$/.test(root) && ELEMENTS.has(root)) {
      const sign = "硫氧氯溴碘氟".includes(valence[2]!) ? "-" : "+";
      return `\\mathrm{${root}}^{${mag === 1 ? "" : mag}${sign}}`;
    }
  }
  // V2.1.1 态前缀双序：「固态的硫/固态硫」→「硫固态」（后缀通路统一渲染）。
  const preState = /^(固态|液态|气态)的?/.exec(text);
  if (preState && text.length > preState[0].length) {
    text = `${text.slice(preState[0].length)}${preState[1]}`;
  }
  // V2.1.1b「水溶液」先整体归一成 (aq)：否则 CHEM_WORDS 的「水」→H2O
  // 会把它拆成「H2O溶液」，物态后缀认不出。
  text = text.replace(/水溶液$/, "(aq)");
  let hitWord = false;
  // V2.1.3 长词优先：数组序里短词可能先命中长词的子串（「氧化铜」抢切
  // 「氢氧化铜」→ 氢CuO），按词长降序替换，长物种名永远先被整体认走。
  const wordsByLen = [...CHEM_WORDS].sort((a, b) => b[0].length - a[0].length);
  for (const [zh, formula] of wordsByLen) {
    if (text.includes(zh)) {
      text = text.split(zh).join(formula);
      hitWord = true;
    }
  }
  // 物态后缀。
  let stateTex = "";
  const stateMatch = /(气体|沉淀|固态|液态|气态|水溶液|\(s\)|\(l\)|\(g\)|\(aq\)|↑|↓)$/.exec(text);
  if (stateMatch) {
    const s = stateMatch[1]!;
    text = text.slice(0, text.length - s.length);
    if (s === "气体" || s === "↑") stateTex = "\\uparrow ";
    else if (s === "沉淀" || s === "↓") stateTex = "\\downarrow ";
    else if (s === "固态" || s === "(s)") stateTex = "_{\\mathrm{(s)}}";
    else if (s === "液态" || s === "(l)") stateTex = "_{\\mathrm{(l)}}";
    else if (s === "气态" || s === "(g)") stateTex = "_{\\mathrm{(g)}}";
    else stateTex = "_{\\mathrm{(aq)}}";
  }
  // 离子电荷：尾随 +/-（可带 ^n 或裸数字）。
  let chargeTex = "";
  const chargeMatch = /(?:\^([0-9]+)|([0-9]+))?([+-])$/.exec(text);
  if (chargeMatch && /[A-Za-z)]/.test(text.slice(0, text.length - chargeMatch[0].length))) {
    const explicit = chargeMatch[1];
    const bare = chargeMatch[2];
    const sign = chargeMatch[3]!;
    let head = text.slice(0, text.length - chargeMatch[0].length);
    let mag = explicit ?? "";
    if (!explicit && bare) {
      // NH4+ 类：数字补全离子根下标；Ca2+ / SO42- 类：数字是电荷数。
      const belongsToRoot = ION_ROOTS.some(
        (r) => (head + bare).endsWith(r) && !head.endsWith(r),
      );
      if (belongsToRoot) head += bare;
      else mag = bare;
    }
    if (head) {
      text = head;
      chargeTex = `^{${mag}${sign}}`;
    }
  }
  // 结晶水：· 分段，各段独立渲染（段首系数保留）。
  const parts = text.split(/[·•]/);
  const rendered: string[] = [];
  let sawCount = false;
  for (const part of parts) {
    const r = chemBody(part);
    if (!r) return null;
    rendered.push(r.tex);
    sawCount = sawCount || r.sawCount;
  }
  if (!sawCount && !hitWord && !chargeTex && !stateTex && parts.length === 1) return null;
  let body = rendered.join(" \\cdot ");
  if (chargeTex) body = `\\mathrm{${body}}${chargeTex}`;
  return `${body}${stateTex}`.trim();
}

/** 化学式启发（兼容旧入口）：整串单物种时给下标读法。 */
function chemistryTex(raw: string): string | null {
  return chemSpecies(raw);
}

/**
 * 化学反应式：反应物 + 条件 + 生成箭头 + 产物（含物态）。
 * 「氢气加氧气点燃生成水」→ H_{2} + O_{2} \xrightarrow{\text{点燃}} H_{2}O（不自动配平）。
 * 任一物种认不出即返回 null，交回数学解析兜底。
 */
function chemistryReaction(raw: string): string | null {
  let text = raw.trim();
  if (!text) return null;
  // 已是 LaTeX 箭头（符号面板插入）且无未识别中文：原样透传。
  if (/\\(?:xrightarrow|longrightarrow|xrightleftharpoons|rightleftharpoons)/.test(text)) {
    let probe = text.replace(/\\text\{[^{}]*\}/g, "").replace(/\\[A-Za-z]+/g, "");
    for (const [zh] of CHEM_CONDITIONS) probe = probe.split(zh).join("");
    for (const [zh] of CHEM_WORDS) probe = probe.split(zh).join("");
    if (!/[㐀-鿿]/.test(probe)) return text.replace(/\s+/g, " ").trim();
    return null;
  }
  // V2.1.3 条件框架剥离：「在加热条件下/在二氧化锰催化下/高温高压下」
  // 的框架字（在/条件下/下）不是物种，先摘掉框架再收条件词，否则残留
  // 中文会让整句认不出（氢氧化铜在加热条件下生成氧化铜和水）。
  const conds: string[] = [];
  const addCond = (tex: string): void => {
    if (!conds.includes(tex)) conds.push(tex);
  };
  // 短语只允许条件词与连接字（和/与/作/的…），物种名不可能命中，
  // 避免把「氢氧化铜在加热」整段当条件吞掉。
  const condAlt = CHEM_CONDITIONS.map(([zh]) => zh.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
  const phraseCore = `(?:${condAlt}|和|与|及|跟|、|并|作|的)+?`;
  // 按短语内出现顺序收条件（加热和二氧化锰催化 → \triangle 在前）。
  const collectPhrase = (phrase: string): void => {
    let rest = phrase;
    while (rest) {
      let best: { idx: number; zh: string; tex: string } | null = null;
      for (const [zh, tex] of CHEM_CONDITIONS) {
        const idx = rest.indexOf(zh);
        if (idx >= 0 && (!best || idx < best.idx || (idx === best.idx && zh.length > best.zh.length))) {
          best = { idx, zh, tex };
        }
      }
      if (!best) break;
      addCond(best.tex);
      rest = rest.slice(0, best.idx) + rest.slice(best.idx + best.zh.length);
    }
  };
  const frameRe = new RegExp(
    // 第一分支带「在」锚点，裸「下」安全（高温下/加热下）；第二分支
    // 无锚点必须带明确后缀（条件下/催化下…），避免误吞物种。
    `在(${phraseCore})(?:的条件下|条件下|的情况?下|作用下|存在下|环境中|催化下|加热下|光照下|点燃下|下)|(${phraseCore})(?:条件下|作用下|存在下|催化下)`,
    "g",
  );
  text = text.replace(frameRe, (_m, p1: string | undefined, p2: string | undefined) => {
    collectPhrase(p1 ?? p2 ?? "");
    return " ";
  });
  // 条件词先摘出来（可能紧贴箭头前后）。
  for (const [zh, tex] of CHEM_CONDITIONS) {
    if (text.includes(zh)) {
      text = text.split(zh).join(" ");
      addCond(tex);
    }
  }
  // V2.1.1b 可逆反应：⇌ 或口述「可逆生成/可逆反应生成」→ \rightleftharpoons。
  let reversible = false;
  if (text.includes("⇌")) {
    reversible = true;
    text = text.split("⇌").join("→");
  } else if (/可逆(?:反应)?生成/.test(text)) {
    reversible = true;
    text = text.replace(/可逆(?:反应)?生成/g, "生成");
  }
  // 反应箭头：生成/反应生成（已被上面拆词）/→/＝/=。
  const sides = text.split(/反应生成|生成|→|＝|=/);
  if (sides.length !== 2) return null;
  const renderSide = (side: string): string | null => {
    // V2.1.3 两侧都允许「和/与/及/跟」连接（氮气和氢气 / 氧化铜和水）。
    // CHEM_WORDS 无含连接字的整词物种，切分不会拆散物种名；认不出的
    // 组合仍整体返回 null 交回数学解析兜底。
    const terms = side
      .split(/[+＋]|加|和|与|及|跟/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (terms.length === 0) return null;
    const parts: string[] = [];
    for (const term of terms) {
      const tex = chemSpecies(term);
      if (!tex) return null;
      parts.push(tex);
    }
    return parts.join(" + ");
  };
  const left = renderSide(sides[0]!);
  const right = renderSide(sides[1]!);
  if (!left || !right) return null;
  let arrow: string;
  if (conds.length > 0) {
    const label = conds
      .map((c) => (/[㐀-鿿]/.test(c) ? `\\text{${c}}` : c.trim()))
      .join("\\,");
    arrow = reversible
      ? `\\xrightleftharpoons{${label}}`
      : `\\xrightarrow{${label}}`;
  } else {
    arrow = reversible ? "\\rightleftharpoons " : "\\longrightarrow ";
  }
  return `${left} ${arrow} ${right}`.replace(/\s+/g, " ").trim();
}

/**
 * 「a分之b+c」整和辖域候选：把最左 frac 的分子扩到它右侧的和链。
 * 返回改写后的树；没有可扩的 frac 返回 null（字面读法仍保留）。
 */
function fracSumVariants(node: Node): Node | null {
  if (node.t !== "bin" || (node.op !== "+" && node.op !== "-")) return null;
  // 找最左的 frac（沿左链下钻）。
  const chain: Node[] = [];
  let cur: Node = node;
  while (cur.t === "bin" && (cur.op === "+" || cur.op === "-")) {
    chain.push(cur);
    cur = cur.l;
  }
  if (cur.t !== "frac") return null;
  // 把该 frac 右侧的所有和项收进分子。
  const idx = chain.length - 1;
  const fracHost = chain[idx]! as Extract<Node, { t: "bin" }>;
  let numerator: Node = { t: "bin", op: fracHost.op, l: cur.num, r: fracHost.r };
  for (let i = idx - 1; i >= 0; i -= 1) {
    const host = chain[i]! as Extract<Node, { t: "bin" }>;
    numerator = { t: "bin", op: host.op, l: numerator, r: host.r };
  }
  return { t: "frac", num: numerator, den: cur.den };
}

/**
 * V2.1.1 分数辖域歧义（fracBoundaryVariants）：和链里的 frac，分子可以吸收
 * 左侧的和项、分母可以吸收右侧的和项。覆盖口述「1−t 比上 1+t」→ (1−t)/(1+t)。
 * 字面读法（frac 只占一个项）仍保留在候选首位。
 */
function fracBoundaryVariants(root: Node): Node[] {
  const out: Node[] = [];
  const isSum = (n: Node): n is Extract<Node, { t: "bin" }> =>
    n.t === "bin" && (n.op === "+" || n.op === "-");
  // 把和链展平成 [项0, op1, 项1, op2, 项2, …]（左结合）。
  const flatten = (n: Node): { terms: Node[]; ops: string[] } => {
    const terms: Node[] = [];
    const ops: string[] = [];
    const rec = (x: Node): void => {
      if (isSum(x)) {
        rec(x.l);
        ops.push(x.op);
        terms.push(x.r);
      } else {
        terms.push(x);
      }
    };
    rec(n);
    return { terms, ops };
  };
  const build = (terms: Node[], ops: string[]): Node => {
    let acc = terms[0]!;
    for (let i = 1; i < terms.length; i += 1) {
      acc = { t: "bin", op: ops[i - 1]!, l: acc, r: terms[i]! };
    }
    return acc;
  };
  const visit = (n: Node): void => {
    if (isSum(n)) {
      const { terms, ops } = flatten(n);
      for (let i = 0; i < terms.length; i += 1) {
        const f = terms[i]!;
        if (f.t !== "frac") continue;
        // 分子吸收左侧全部和项（保持原运算符）。
        if (i > 0) {
          const numTerms = [...terms.slice(0, i), f.num];
          const numOps = ops.slice(0, i);
          const newF: Node = { t: "frac", num: build(numTerms, numOps), den: f.den };
          const rest = terms.slice(i + 1);
          const variant =
            rest.length > 0
              ? build([newF, ...rest], ops.slice(i))
              : newF;
          out.push(replaceNode(root, n, variant));
        }
        // 分母吸收右侧全部和项。
        if (i < terms.length - 1) {
          const denTerms = [f.den, ...terms.slice(i + 1)];
          const denOps = ops.slice(i);
          const newF: Node = { t: "frac", num: f.num, den: build(denTerms, denOps) };
          const left = terms.slice(0, i);
          const variant =
            left.length > 0 ? build([...left, newF], ops.slice(0, i)) : newF;
          out.push(replaceNode(root, n, variant));
        }
        // 分子吸收左侧 + 分母吸收右侧（整段和式做分数）。
        if (i > 0 && i < terms.length - 1) {
          const numTerms = [...terms.slice(0, i), f.num];
          const denTerms = [f.den, ...terms.slice(i + 1)];
          const newF: Node = {
            t: "frac",
            num: build(numTerms, ops.slice(0, i)),
            den: build(denTerms, ops.slice(i)),
          };
          out.push(replaceNode(root, n, newF));
        }
      }
    }
    // 递归进子树（含函数参数、分组、分数、根式、幂）。
    switch (n.t) {
      case "bin":
        visit(n.l);
        visit(n.r);
        break;
      case "group":
        if (n.inner) visit(n.inner);
        break;
      case "frac":
        visit(n.num);
        visit(n.den);
        break;
      case "sqrt":
        visit(n.body);
        break;
      case "pow":
        visit(n.base);
        break;
      case "fn":
        if (n.arg) visit(n.arg);
        break;
      default:
        break;
    }
  };
  visit(root);
  return out;
}

/**
 * V2.1.1 函数 argument 辖域：ln/sin 等无括号函数的 arg 吞到关系符/逗号/区间
 * 边界前的整个加减链。把「fn(单项) ± 后续项」改写成「fn(单项 ± 后续项)」。
 */
function fnSumVariants(root: Node): Node[] {
  const out: Node[] = [];
  const isSum = (n: Node): n is Extract<Node, { t: "bin" }> =>
    n.t === "bin" && (n.op === "+" || n.op === "-");
  const visit = (n: Node): void => {
    // 和链最左项是 fn：把右侧整条和链收进函数 argument。
    if (isSum(n)) {
      const chain: Extract<Node, { t: "bin" }>[] = [];
      let cur: Node = n;
      while (isSum(cur)) {
        chain.push(cur);
        cur = cur.l;
      }
      if (cur.t === "fn" && cur.arg) {
        let arg: Node = cur.arg.t === "group" && cur.arg.inner ? cur.arg.inner : cur.arg;
        for (let i = chain.length - 1; i >= 0; i -= 1) {
          arg = { t: "bin", op: chain[i]!.op, l: arg, r: chain[i]!.r };
        }
        out.push(replaceNode(root, n, { t: "fn", name: cur.name, arg }));
      }
    }
    switch (n.t) {
      case "bin":
        visit(n.l);
        visit(n.r);
        break;
      case "group":
        if (n.inner) visit(n.inner);
        break;
      case "frac":
        visit(n.num);
        visit(n.den);
        break;
      case "sqrt":
        visit(n.body);
        break;
      case "pow":
        visit(n.base);
        break;
      case "fn":
        if (n.arg) visit(n.arg);
        break;
      default:
        break;
    }
  };
  visit(root);
  return out;
}

/** 深查树中是否含分数（fn 辖域组合变体的门控：纯加减口述不造歧义）。 */
function containsFrac(node: Node): boolean {
  switch (node.t) {
    case "frac":
      return true;
    case "bin":
      return containsFrac(node.l) || containsFrac(node.r);
    case "group":
      return node.inner ? containsFrac(node.inner) : false;
    case "sqrt":
      return containsFrac(node.body);
    case "pow":
      return containsFrac(node.base);
    case "fn":
      return node.arg ? containsFrac(node.arg) : false;
    default:
      return false;
  }
}

/**
 * V2.1.3 函数辖域 × 除法提升的组合歧义（用户核心诉求：「ln t方减6÷5」
 * 必须猜出 ln((t²−6)/5) 与 ln(t²−6)/5，而不是只有字面读法）。
 *
 * 和链最左项是 fn 且链内含分数时给三类读法：
 * 1. 整条和链收进 fn 参数（除法保持字面）：ln(t² − 6/5)；
 * 2. 收进参数后再做参数内的除法提升/隐式分母吸收：ln((t²−6)/5)；
 * 3. 除法提升到 fn 外面（fn 参数吸收分数的分子）：ln(t²−6)/5。
 * 不含分数的纯加减链（sin x 加 cos x、cosx加1）不产候选，保护单候选契约。
 */
function fnScopeDivisionVariants(root: Node): Node[] {
  const out: Node[] = [];
  const isSum = (n: Node): n is Extract<Node, { t: "bin" }> =>
    n.t === "bin" && (n.op === "+" || n.op === "-");
  const visit = (n: Node): void => {
    if (isSum(n) && containsFrac(n)) {
      const chain: Extract<Node, { t: "bin" }>[] = [];
      let cur: Node = n;
      while (isSum(cur)) {
        chain.push(cur);
        cur = cur.l;
      }
      if (cur.t === "fn" && cur.arg) {
        const baseArg = cur.arg.t === "group" && cur.arg.inner ? cur.arg.inner : cur.arg;
        // terms[0] 是 fn 本身；ops[k-1] 连接 terms[k-1] 与 terms[k]。
        const terms: Node[] = [cur];
        const ops: string[] = [];
        for (let i = chain.length - 1; i >= 0; i -= 1) {
          ops.push(chain[i]!.op);
          terms.push(chain[i]!.r);
        }
        // 整条和链收进 fn 参数（字面除法读法，排在整体除法读法之后）。
        let arg: Node = baseArg;
        for (let k = 1; k < terms.length; k += 1) {
          arg = { t: "bin", op: ops[k - 1]!, l: arg, r: terms[k]! };
        }
        // 读法 2：参数内做除法提升与隐式分母吸收——ln((t²−6)/5) 优先。
        for (const v of divisionVariants(arg)) {
          out.push(replaceNode(root, n, { t: "fn", name: cur.name, arg: v }));
        }
        for (const v of implicitDenVariants(arg)) {
          out.push(replaceNode(root, n, { t: "fn", name: cur.name, arg: v }));
        }
        // 读法 3：最右分数的除法提升到 fn 外——ln(t²−6)/5 优先。
        // 尾项可能是隐式乘积链（1/2·x）：沿首因子右脊找 frac，尾因子
        // 先留在分数外乘，再给分母吸收读法 ln(t²−6)/(5t)。
        for (let j = terms.length - 1; j >= 1; j -= 1) {
          const term = terms[j]!;
          let f: Extract<Node, { t: "frac" }> | null = null;
          let tailFactors: Node[] = [];
          if (term.t === "frac") {
            f = term;
          } else {
            const factors = productFactors(term);
            if (factors && factors.length >= 2) {
              let cur2: Node = factors[0]!;
              for (;;) {
                if (cur2.t === "frac") {
                  f = cur2;
                  break;
                }
                if (cur2.t === "bin" && cur2.op === "*" && !cur2.explicit) {
                  cur2 = cur2.r;
                  continue;
                }
                break;
              }
              tailFactors = factors.slice(1);
            }
          }
          if (!f) continue;
          const frac = f;
          let a: Node = baseArg;
          for (let k = 1; k < j; k += 1) {
            a = { t: "bin", op: ops[k - 1]!, l: a, r: terms[k]! };
          }
          a = { t: "bin", op: ops[j - 1]!, l: a, r: frac.num };
          const fnNode: Node = { t: "fn", name: cur.name, arg: a };
          const attachTail = (base: Node, tail: Node[]): Node => {
            let v = base;
            for (const tf of tail) v = { t: "bin", op: "*", l: v, r: tf };
            for (let k = j + 1; k < terms.length; k += 1) {
              v = { t: "bin", op: ops[k - 1]!, l: v, r: terms[k]! };
            }
            return v;
          };
          out.push(replaceNode(root, n, attachTail({ t: "frac", num: fnNode, den: frac.den }, tailFactors)));
          // 分母吸收尾因子：ln(t²−6)/(5t)、ln(x+1)/(2x)。
          for (let k = 1; k <= tailFactors.length; k += 1) {
            const absorbed = chainProduct([frac.den, ...tailFactors.slice(0, k)]);
            const rest = tailFactors.slice(k);
            out.push(replaceNode(root, n, attachTail({ t: "frac", num: fnNode, den: absorbed }, rest)));
          }
          break;
        }
        // 读法 1：字面除法读法 ln(t² − 6/5) 兜底。
        out.push(replaceNode(root, n, { t: "fn", name: cur.name, arg }));
      }
    }
    switch (n.t) {
      case "bin":
        visit(n.l);
        visit(n.r);
        break;
      case "group":
        if (n.inner) visit(n.inner);
        break;
      case "frac":
        visit(n.num);
        visit(n.den);
        break;
      case "sqrt":
        visit(n.body);
        break;
      case "pow":
        visit(n.base);
        break;
      case "fn":
        if (n.arg) visit(n.arg);
        break;
      default:
        break;
    }
  };
  visit(root);
  return out;
}

/**
 * V2.2.1 函数 × 分式绑定（用户核心诉求：「sin 2分之T」「sin T/2」必须猜出
 * sin(T/2)，cos/tan/cot/ln/exp/arcsin… 全函数族同口径）。
 *
 * 解析器里函数 arg 只吃一个一元项，「/」「分之」把整个 fn 当分子，字面树
 * 形如 frac(fn, den)。这里给「分式收进函数参数」的读法：frac(fn(arg), d)
 * → fn(frac(arg, d))；分子是隐式乘积链（2x sin T / 3）时逐 fn 因子给读法，
 * 其余因子留在分数外。显式括号组（frac(group, d)）是「任意函数记法」
 * f(x)/2 → f(x/2) 的读法来源。字面读法仍由主通路保留。
 */
function fnFracVariants(root: Node): Node[] {
  const out: Node[] = [];
  const visit = (n: Node): void => {
    if (n.t === "frac") {
      const den = n.den;
      const num = n.num;
      const emit = (replacement: Node): void => {
        out.push(replaceNode(root, n, replacement));
      };
      if (num.t === "fn" && num.arg) {
        const arg = num.arg.t === "group" && num.arg.inner ? num.arg.inner : num.arg;
        emit({ t: "fn", name: num.name, arg: { t: "frac", num: arg, den } });
      } else if (num.t === "group" && num.inner) {
        // 口述「2分之sin T」归一化成 (sin T)/(2)：分子是括号包函数。
        // 仅 inner 恰为 fn 时触发；(a^2+5-b^3)/3 的 inner 是 bin，不受影响。
        const inner = num.inner;
        if (inner.t === "fn" && inner.arg) {
          const innerArg = inner.arg;
          const arg = innerArg.t === "group" && innerArg.inner ? innerArg.inner : innerArg;
          emit({ t: "fn", name: inner.name, arg: { t: "frac", num: arg, den } });
        }
      } else if (
        num.t === "atom" &&
        /^[A-Za-z](?:_\{?[A-Za-z0-9]+\}?)?\\left\((.*)\\right\)$/.test(num.tex)
      ) {
        // 函数调用原子 f(x)：整个分式收进参数 → f(x/2)。
        const m = /^([A-Za-z](?:_\{?[A-Za-z0-9]+\}?)?)\\left\((.*)\\right\)$/.exec(num.tex)!;
        emit({ t: "atom", tex: `${m[1]}\\left(\\frac{${m[2]}}{${groupInnerTex(den)}}\\right)` });
      } else {
        // 隐式乘积链做分子（2x sin T / 3）：每个 fn 因子给分式入参读法，
        // 其余因子留在分数外乘（字面读法已由主通路保留）。
        const factors = productFactors(num);
        if (factors && factors.length >= 2) {
          for (let i = 0; i < factors.length; i += 1) {
            const f = factors[i]!;
            if (f.t !== "fn" || !f.arg) continue;
            const arg = f.arg.t === "group" && f.arg.inner ? f.arg.inner : f.arg;
            const newF: Node = { t: "fn", name: f.name, arg: { t: "frac", num: arg, den } };
            const rest = [...factors.slice(0, i), ...factors.slice(i + 1)];
            emit(rest.length > 0 ? chainProduct([newF, ...rest]) : newF);
          }
        }
      }
    }
    switch (n.t) {
      case "bin":
        visit(n.l);
        visit(n.r);
        break;
      case "group":
        if (n.inner) visit(n.inner);
        break;
      case "frac":
        visit(n.num);
        visit(n.den);
        break;
      case "sqrt":
        visit(n.body);
        break;
      case "pow":
        visit(n.base);
        break;
      case "fn":
        if (n.arg) visit(n.arg);
        break;
      default:
        break;
    }
  };
  visit(root);
  return out;
}

/** 递归收集「隐式乘积」节点（显式 ×/· 不算歧义）。 */
function collectImplicitProducts(node: Node, out: Extract<Node, { t: "bin" }>[]): void {
  switch (node.t) {
    case "bin":
      if (node.op === "*") out.push(node);
      collectImplicitProducts(node.l, out);
      collectImplicitProducts(node.r, out);
      break;
    case "group":
      if (node.inner) collectImplicitProducts(node.inner, out);
      break;
    case "frac":
      collectImplicitProducts(node.num, out);
      collectImplicitProducts(node.den, out);
      break;
    case "sqrt":
      collectImplicitProducts(node.body, out);
      break;
    case "pow":
      collectImplicitProducts(node.base, out);
      break;
    case "fn":
      if (node.arg) collectImplicitProducts(node.arg, out);
      break;
    default:
      break;
  }
}

/** 把树中某个乘积节点换成函数调用读法（返回新树，不改原树）。 */
function mapProductToCall(node: Node, target: Node, dir: "right" | "left"): Node {
  if (node === target && node.t === "bin") {
    const name = dir === "right" ? node.l : node.r;
    const arg = dir === "right" ? node.r : node.l;
    return { t: "atom", tex: `${nodeTex(name)}\\left(${nodeTex(arg)}\\right)` };
  }
  switch (node.t) {
    case "bin": {
      const l = mapProductToCall(node.l, target, dir);
      const r = mapProductToCall(node.r, target, dir);
      return l === node.l && r === node.r ? node : { t: "bin", op: node.op, l, r };
    }
    case "group": {
      if (!node.inner) return node;
      const inner = mapProductToCall(node.inner, target, dir);
      return inner === node.inner
        ? node
        : { t: "group", inner, closed: node.closed, open: node.open, close: node.close };
    }
    case "frac": {
      const num = mapProductToCall(node.num, target, dir);
      const den = mapProductToCall(node.den, target, dir);
      return num === node.num && den === node.den ? node : { t: "frac", num, den };
    }
    case "sqrt": {
      const body = mapProductToCall(node.body, target, dir);
      return body === node.body ? node : { t: "sqrt", body };
    }
    case "pow": {
      const base = mapProductToCall(node.base, target, dir);
      return base === node.base ? node : { t: "pow", base, exp: node.exp };
    }
    case "fn": {
      if (!node.arg) return node;
      const arg = mapProductToCall(node.arg, target, dir);
      return arg === node.arg ? node : { t: "fn", name: node.name, arg };
    }
    default:
      return node;
  }
}

/**
 * 函数记法歧义候选（用户核心诉求：Y=H×T 很可能想表达 Y=H(T)）。
 * 每个隐式乘积给「右因子当函数自变量」与「左因子当函数名」两种读法。
 */
function functionCallVariants(root: Node): string[] {
  const prods: Extract<Node, { t: "bin" }>[] = [];
  collectImplicitProducts(root, prods);
  const single = /^[A-Za-z](?:_\{?[A-Za-z0-9]+\}?)?$/;
  const out: string[] = [];
  for (const p of prods) {
    if (p.l.t === "atom" && single.test(p.l.tex.trim())) {
      out.push(nodeTex(mapProductToCall(root, p, "right")));
    }
    if (p.r.t === "atom" && single.test(p.r.tex.trim())) {
      out.push(nodeTex(mapProductToCall(root, p, "left")));
    }
    if (out.length >= 4) break;
  }
  return out;
}

/**
 * 解析入口：中文口述式/化学式/LaTeX 混写 → LaTeX 候选（≤8，按括号语义优先）。
 *
 * 失败（认不出、空输入）返回 []，调用方展示「继续用符号面板」兜底。
 */
export function parseFormula(raw: string): string[] {
  // V3.5.0：高数口述先走语法解析器；整句读得懂时排在前面，旧候选补在后面。
  // 不含汉字的输入仍走旧通路，只有「sin3x」除外——旧规则会读成 sin(3)·x。
  const spoken = /[\u3400-\u9fff]|(?:sin|cos|tan|cot|sec|csc|ln)\s*\d+\s*[a-z]/.test(raw) && !namedFormulaTex(raw.trim()) ? parseSpokenMath(raw) : [];
  const rules = parseFormulaRules(raw);
  if (spoken.length === 0) return rules;
  // 只差空格、点乘、括号写法的视为同一式子，沿用规则通路的排版，候选不重复。
  const key = (tex: string): string =>
    tex
      .replace(/\\cdot(?![a-z])|\\,|\\left|\\right|\s/g, "")
      .replace(/([_^])\{(\w)\}/g, "$1$2")
      .replace(/(\\(?:sin|cos|tan|cot|sec|csc|ln|lg|log|exp|arc[a-z]+)(?:[\^_]\w)?)\((\w+)\)(?![\w\\^])/g, "$1$2");
  const styled = new Map(rules.map((tex) => [key(tex), tex] as const));
  if (rules[0] && key(rules[0]) === key(spoken[0]!)) return rules;
  const merged = [...spoken.map((tex) => styled.get(key(tex)) ?? tex), ...rules];
  return [...new Set(merged)].slice(0, FORMULA_MAX_CANDIDATES);
}

/** V2.0.1 起的规则通路：化学、命名公式、长句混写与各种短写法。 */
function parseFormulaRules(raw: string): string[] {
  const input = raw.trim();
  if (!input) return [];

  // V2.1.1 命名定律/定理/方程（C1）：整串精确命中直接给公式——
  // 「牛顿第二定律」→ F=ma、「能斯特方程」「拉格朗日中值定理」同理。
  const namedHit = namedFormulaTex(input);
  if (namedHit) return [namedHit];

  // 句内命名词条（「由动能定理得W等于…」）：最长词条替换成公式后走混合管线，
  // 剩余口述中文由 \text{…} 包裹；替换失败不影响其余通路。
  let work = input;
  const inText = namedFormulaInText(input);
  if (inText) {
    const compact = input.replace(/\s+/g, "");
    const idx = compact.indexOf(inText.key);
    if (idx >= 0) {
      work = `${compact.slice(0, idx)} ${inText.tex} ${compact.slice(idx + inText.key.length)}`.trim();
    }
  }

  // 化学反应式优先（含条件/物态；任一物种认不出即交回数学解析）。
  const reaction = chemistryReaction(work);
  if (reaction) return [reaction];

  // 纯化学式优先（H2SO4 在数学读法里是 H*2*S*O*4，必须先拦下）。
  const chem = chemistryTex(work);
  if (chem) return [chem];

  // 命名化学（无机组合生成/有机系统命名/俗名）：硫酸铝、2-甲基丁烷…
  const named = namedChemTex(work);
  if (named.length > 0) return named;

  // V2.0.6 动词前缀：「生成硫酸铜」→ 先给保留动词的整句读法，再给纯化学式。
  // chemistryReaction 要求箭头两侧都有物种，空左支（只有产物）在这里兜住。
  const verb = /^(生成|得到|产生|析出|沉淀出)(.+)$/.exec(work);
  if (verb) {
    const tailNamed = namedChemTex(verb[2]!);
    const tailSpecies = chemSpecies(verb[2]!);
    const tailTex = tailNamed[0] ?? tailSpecies;
    if (tailTex) {
      const out = [`\\text{${verb[1]}}${tailTex}`];
      if (tailNamed.length === 0) out.push(tailTex);
      else out.push(...tailNamed);
      return [...new Set(out)].slice(0, FORMULA_MAX_CANDIDATES);
    }
  }

  // 物理化学术语：反应1的标准吉布斯自由能 → ΔrGm,1⊖。
  const phys = physchemTex(work);
  if (phys) return [phys];

  // V2.1.1 混合 LaTeX+中文：先 normalizeFormulaInput 把口述词（等于/比上/
  // 属于…）转成记号，再让解析器把剩余裸中文读成 \text{…}（令/则 保留口述感）。
  // 解析失败才回退整体 \text 包裹（绝不掉进解析器报红色源码）。
  // V2.1.1：裸数学符号（√∈−…）+中文也算混写——整句「令 t= √x∈[0,1)，则…」
  // 没有反斜杠命令，但必须走 keepLeading+allowText 管线，而不是剥词后硬解析。
  const mixed =
    /[㐀-鿿]/.test(work) &&
    (/\\[A-Za-z]+/.test(work) || /[√∈∉∪∩∅∀∃∵∴⇒⇔⊆⊇⊂⊃−]/.test(work));
  if (mixed) {
    const normMixed = normalizeFormulaInput(work, true);
    if (normMixed) {
      const mctx: ParseCtx = { src: normMixed, pos: 0, allowText: true };
      let mroot: Node | null = null;
      try {
        mroot = parseRelation(mctx);
      } catch {
        mroot = null;
      }
      if (mroot) {
        skipSpace(mctx);
        if (mctx.pos >= normMixed.length) {
          const mcands: string[] = [];
          const mpush = (tex: string): void => {
            const clean = tex.replace(/\s+/g, " ").trim();
            if (clean && !mcands.includes(clean)) mcands.push(clean);
          };
          mpush(nodeTex(mroot));
          // V2.2.1 函数×分式绑定读法（sin 2分之T → sin(T/2)）。
          for (const v of fnFracVariants(mroot)) mpush(nodeTex(v));
          // 函数 argument 辖域读法优先：口述「ln （1−t/1+t）」意在整段做自变量，
          // 比「ln(1)−…」的字面读法更符合直觉，排在分数辖域变体之前。
          for (const v of fnSumVariants(mroot)) mpush(nodeTex(v));
          const msum = fracSumVariants(mroot);
          if (msum) mpush(nodeTex(msum));
          for (const v of fracBoundaryVariants(mroot)) mpush(nodeTex(v));
          for (const v of divisionVariants(mroot)) mpush(nodeTex(v));
          for (const v of implicitDenVariants(mroot)) mpush(nodeTex(v));
          mpush(flatTex(mroot));
          return mcands.slice(0, FORMULA_MAX_CANDIDATES);
        }
      }
    }
    const wrapped = wrapBareCjkForLatex(work);
    if (wrapped) return [wrapped];
  }

  const normalized = normalizeFormulaInput(work);
  if (!normalized) return [];

  // 已是成熟 LaTeX（含命令且无中文/口述残留）：原样单候选。
  // 口述归一化产物（lim_{x \to 0} 体、ⅆ/𝕕/𝕡/𝔸 记号）不算成熟，必须进解析器。
  if (
    /\\[A-Za-z]+/.test(normalized) &&
    !/[\u3400-\u9fff²³√∫∑|ⅆ𝕕𝕡𝔸]/.test(normalized) &&
    !/^(?:\\lim|lim)_\{/.test(normalized) &&
    // V2.2.1：裸函数名（sin π/2 这类 ASCII 函数式）不算成熟 LaTeX——
    // 必须进解析器给函数×分式绑定候选（\sin 已带反斜杠的不受影响）。
    !/(?<![\\A-Za-z])(?:arcsinh|arccosh|arctanh|arcsin|arccos|arctan|sinh|cosh|tanh|sin|cos|tan|cot|sec|csc|ln|log|lim|exp)\b/.test(normalized) &&
    // V2.1.1：含顶层逗号的区间括号（[0,1)、(a,b]…）要进解析器渲染定界符。
    !/[\[(][^\[\]()]*,[^\[\]()]*[\])]/.test(normalized) &&
    // V2.2.1：口述「X分之Y」的归一化产物 (num)/(den)（如 (\pi)/(2)）
    // 不是用户手写的成熟 LaTeX，必须进解析器渲染成 \frac。
    !/\)\/\(/.test(normalized)
  ) {
    return [normalized.replace(/\s+/g, " ").trim()];
  }

  const ctx: ParseCtx = { src: normalized, pos: 0 };
  let root: Node | null = null;
  try {
    root = parseRelation(ctx);
  } catch {
    return [];
  }
  if (!root) return [];
  skipSpace(ctx);
  // 没吃干净说明有认不出的记号：给兜底而不是猜一半。
  if (ctx.pos < normalized.length) return [];

  const candidates: string[] = [];
  const push = (tex: string): void => {
    const clean = tex.replace(/\s+/g, " ").trim();
    if (clean && !candidates.includes(clean)) candidates.push(clean);
  };

  // 口述「括号…」未闭合 + 尾部除法：括号语义优先读作「整个括号除以…」，
  // 其次字面读法（除法只管最后一项）、提前闭括号读法、平铺读法。
  if (
    root.t === "group" &&
    !root.closed &&
    root.inner &&
    root.inner.t === "bin" &&
    (root.inner.op === "+" || root.inner.op === "-")
  ) {
    const inner = root.inner;
    const lifted = liftRightmostFrac(inner);
    if (lifted) push(nodeTex(lifted));
    push(nodeTex(root));
    if (inner.r.t === "frac") {
      push(
        nodeTex({
          t: "bin",
          op: inner.op,
          l: { t: "group", inner: inner.l, closed: true },
          r: inner.r,
        }),
      );
    }
  } else {
    // ⓪ V2.2.1 函数×分式绑定：根就是 frac 且分子是函数（sin 2分之T /
    // sin T/2）时，「分式收进函数参数」读法排首位——用户口述意在 sin(T/2)；
    // 字面读法 sin(T)/2 紧随其后作歧义候选。其余位置（和式/关系式里）
    // 字面优先不变，绑定读法在 ③a 补。
    const fnFracRoot =
      root.t === "frac" &&
      (root.num.t === "fn" ||
        (root.num.t === "atom" && /^[A-Za-z](?:_\{?[A-Za-z0-9]+\}?)?\\left\(/.test(root.num.tex)));
    if (fnFracRoot) {
      for (const variant of fnFracVariants(root)) push(nodeTex(variant));
    }
    // ① 字面/括号语义读法。
    push(nodeTex(root));
    // ② 「根号x加1」的辖域歧义：√(x+1) 与 √x + 1（根号未显式闭合时）。
    if (root.t === "sqrt" && root.body.t === "group" && !root.body.closed && root.body.inner?.t === "bin") {
      const inner = root.body.inner;
      push(
        nodeTex({
          t: "bin",
          op: inner.op,
          l: { t: "sqrt", body: inner.l },
          r: inner.r,
        }),
      );
    }
    // ③ 「a分之b+c」：分子辖域盖住右侧整段和式的读法（字面读法已在①）。
    const sumVar = fracSumVariants(root);
    if (sumVar) push(nodeTex(sumVar));
    // ③a V2.2.1 函数×分式绑定（非根位置）：y=sin T/2、sin T/2 加 1 等
    // 语境里「分式收进函数参数」读法不丢；根位置已在 ⓪ 给过，去重兜住。
    for (const variant of fnFracVariants(root)) {
      if (candidates.length >= FORMULA_MAX_CANDIDATES - 1) break;
      push(nodeTex(variant));
    }
    // ③b V2.1.3 函数辖域×除法组合：「ln t方减6÷5」给 ln((t²−6)/5)、
    // ln(t²−6)/5 等读法。只对含分数的和链产候选，纯加减（cosx加1、
    // sin x 加 cos x）保持既有单候选契约；排在分数辖域变体之前。
    // 槽位放到 MAX-1：整体除法读法（含隐式分母吸收）优先于字面兜底。
    for (const variant of fnScopeDivisionVariants(root)) {
      if (candidates.length >= FORMULA_MAX_CANDIDATES - 1) break;
      push(nodeTex(variant));
    }
    // ③c V2.1.1 分数辖域：分子吸收左侧和项、分母吸收右侧和项（1−t 比上 1+t）。
    // 函数 argument 吞和链（fnSumVariants）只在混写通路给候选，避免破坏
    // 「cosx加1」「sin x 加 cos x」等既有单候选契约。
    for (const variant of fracBoundaryVariants(root)) {
      if (candidates.length >= FORMULA_MAX_CANDIDATES - 2) break;
      push(nodeTex(variant));
    }
    // ④ 除法作用域提升的歧义读法。
    for (const variant of divisionVariants(root)) {
      if (candidates.length >= FORMULA_MAX_CANDIDATES - 2) break;
      push(nodeTex(variant));
    }
    // ④b V2.0.6 除法×隐式乘积全辖域：10-Y÷4Y 给 (10-Y)/(4Y)、10-(Y/4)·Y、
    // (10-Y)/4·Y 等多种猜测，而不是只给「Y分之四再乘Y」一种。
    for (const variant of implicitDenVariants(root)) {
      if (candidates.length >= FORMULA_MAX_CANDIDATES - 1) break;
      push(nodeTex(variant));
    }
  }
  // ⑤ 平铺读法（去掉不改变次序的冗余括号）。
  push(flatTex(root));
  // ⑥ 函数记法歧义：Y=H·T 也给 Y=H(T)（用户可能把 H 当函数名）。
  for (const v of functionCallVariants(root)) push(v);
  return candidates.slice(0, FORMULA_MAX_CANDIDATES);
}

// ---------------------------------------------------------------------------
// 长文本分段提取：供编辑器高亮「可转写段」
// ---------------------------------------------------------------------------

export interface FormulaSegment {
  start: number;
  end: number;
  text: string;
  kind: "math" | "chem";
  candidates: string[];
}

/** 化学物种判定（与 parseFormula 同口径，但不跑数学解析）。 */
function isChemSpecies(text: string): boolean {
  return Boolean(chemistryReaction(text) || chemistryTex(text) || namedChemTex(text).length > 0);
}

/**
 * 从整段自然语言推理里提取可转写的数学/化学段（保留原文索引）。
 *
 * * 按标点/连接词切段，剥掉「设/求/其中/当…时」等无数学含义的填充词；
 * * 每段先试化学（物种/反应/命名），再试数学；认不出的段丢弃；
 * * 返回顺序即原文顺序，编辑器据此渲染高亮块并支持点击切换。
 */
export function extractFormulaSegments(raw: string): FormulaSegment[] {
  if (!raw.trim()) return [];
  const out: FormulaSegment[] = [];
  const pushSeg = (seg: { start: number; end: number; text: string }): void => {
    const cands = parseFormula(seg.text);
    if (cands.length > 0) {
      out.push({ ...seg, kind: isChemSpecies(seg.text) ? "chem" : "math", candidates: cands });
    }
  };
  // 整段先试化学命名/反应：化学名里的连接字（溶/反应…）不该被切分规则拆散。
  const whole = stripMathFillers(raw.trim());
  if (whole && isChemSpecies(whole)) {
    const off = raw.indexOf(whole);
    pushSeg({ start: off >= 0 ? off : 0, end: (off >= 0 ? off : 0) + whole.length, text: whole });
    return out;
  }
  for (const seg of splitMathSegments(raw)) {
    // 含中文的段先试命名化学（硫酸铜溶于水这类带尾缀的整段）。
    if (/[㐀-鿿]/.test(seg.text)) {
      const named = namedChemTex(seg.text);
      if (named.length > 0) {
        out.push({ ...seg, kind: "chem", candidates: named });
        continue;
      }
      // 整段认不出 → 从长到短试前缀，把「硫酸铜」从「硫酸铜溶于水」里剥出来。
      let hit = false;
      for (let len = seg.text.length - 1; len >= 2 && !hit; len -= 1) {
        const head = seg.text.slice(0, len);
        const cands = namedChemTex(head);
        if (cands.length === 0) continue;
        out.push({ start: seg.start, end: seg.start + len, text: head, kind: "chem", candidates: cands });
        hit = true;
      }
      if (hit) continue;
    }
    pushSeg(seg);
  }
  // V2.0.6 文本兜底：已有可转写段的混排句里，认不出的中文段也给 \text{…}
  // 文本候选（不再整段丢弃）；纯文字句（无任何可转写段）仍按原契约返回空。
  if (out.length > 0) {
    for (const seg of splitMathSegments(raw)) {
      if (out.some((s) => s.start === seg.start && s.end === seg.end)) continue;
      if (!/[㐀-鿿]/.test(seg.text) || /\\[A-Za-z]+/.test(seg.text)) continue;
      const wrapped = wrapBareCjkForLatex(seg.text);
      if (wrapped) out.push({ ...seg, kind: "math", candidates: [wrapped] });
    }
    out.sort((a, b) => a.start - b.start);
  }
  return out;
}

/**
 * 编辑器接线：watch 输入（debounce ≤120ms）→ 本地解析 → 候选 ref。
 *
 * 不做任何网络请求；组件卸载（effect scope 销毁）时清掉挂起的定时器。
 */
export function useFormulaParse(source: Ref<string>): {
  candidates: Ref<string[]>;
  parseNow: () => void;
} {
  const candidates = ref<string[]>([]);
  let timer: ReturnType<typeof setTimeout> | null = null;

  const run = (): void => {
    timer = null;
    try {
      candidates.value = parseFormula(source.value);
    } catch {
      // 解析器理论上不抛；真抛了也走「无候选」兜底，不打断输入。
      candidates.value = [];
    }
  };

  const parseNow = (): void => {
    if (timer !== null) clearTimeout(timer);
    run();
  };

  watch(source, () => {
    if (timer !== null) clearTimeout(timer);
    if (!source.value.trim()) {
      candidates.value = [];
      return;
    }
    timer = setTimeout(run, FORMULA_DEBOUNCE_MS);
  });

  onScopeDispose(() => {
    if (timer !== null) clearTimeout(timer);
  });

  return { candidates, parseNow };
}