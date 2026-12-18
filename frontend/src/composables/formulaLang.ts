/**
 * V2.0.5 自然语言 → LaTeX 转写引擎·数学语言层。
 *
 * 职责（纯字符串变换，零网络、确定性）：
 * * 过滤多步推理里没有数学含义的填充词（设/已知/其中/求/当…时/的值…）；
 * * 把微积分口述（定积分上下限、导数/偏导/微分、极限、求和上下限、n 次根、
 *   绝对值、组合/排列、阶乘、向量、对数底、反三角/双曲函数）归一化成
 *   useFormulaParse 递归下降解析器认识的中间记号；
 * * 把长文本按标点/连接词切成「可转写段」（保留原文索引，供编辑器高亮）；
 * * 物理化学术语（标准吉布斯自由能/标准电极电势/活化能…）→ 标准符号 LaTeX。
 *
 * 中间记号约定（与 useFormulaParse 对齐）：
 * * ∫_{a}^{b} / ∑_{n=1}^{\infty}：带上下限的积分/求和；
 * * lim_{x \to 0}：带趋向的极限；
 * * √[3](：n 次根号；|…|：绝对值；
 * * 𝕕(y,x[,n]) / 𝕡(y,x[,n])：导数/偏导数（n 为阶数）；
 * * ⅆx：微分算子 d x；ℂ(n,k) / ℙ(n,k)：组合/排列。
 */

import { formulaToTex, namedChemTex } from "./chemNomenclature";

/** 中文数字 → 阿拉伯数字（支持到千位与「点」小数；认不出原样交回）。 */
export function cnToNumber(s: string): string {
  if (/^[0-9]+(?:\.[0-9]+)?$/.test(s)) return s;
  const digits: Record<string, number> = {
    零: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9,
  };
  const units: Record<string, number> = { 十: 10, 百: 100, 千: 1000 };
  const [intPart, decPart] = s.split("点");
  if (!intPart || ![...intPart].every((c) => c in digits || c in units)) return s;
  let section = 0;
  let num = 0;
  for (const ch of intPart) {
    if (ch in digits) num = digits[ch]!;
    else {
      section += (num || 1) * units[ch]!;
      num = 0;
    }
  }
  let out = String(section + num);
  if (decPart !== undefined) {
    const dec = [...decPart].map((c) => (c in digits ? String(digits[c]) : "")).join("");
    if (!dec) return s;
    out += `.${dec}`;
  }
  return out;
}

/**
 * 剥离无数学含义的填充词。
 *
 * 只剥「设/令/已知/若/当/求/计算/证明/解」等引导词与「时/的值/处」等收尾词；
 * 「求和/求导」是数学术语，绝不剥。段内连接词（其中/则/所以…）由分段器处理。
 */
export function stripMathFillers(raw: string): string {
  let t = raw.trim();
  // V2.2.0：「解得」整体剥（先于「解」匹配），残留的单字「得」也剥——
  // 否则「解得x=2」剩「得x=2」，「得」被并入公式造成语法错误（需求⑩）。
  t = t.replace(/^(?:设函数|设|令|已知|若|当|求(?!和|导)|计算|证明|解得|解[:：]?|由题意(?:可得)?)+/g, "");
  // V2.1.1：「所以」改走符号映射（\therefore），不再当填充词剥掉。
  t = t.replace(/^(?:函数|其中|并且|且|则|于是|因此|可得|得到|得|有)+/g, "");
  t = t.replace(/(?:时的值|时的取值|时的结果|时的解|的值|处的值|处|时)$/g, "");
  return t.trim();
}

/** 积分/求和/极限的「界」：数字、字母、π、无穷（统一转成解析器记号）。 */
function bound(s: string): string {
  const t = s.trim();
  if (t === "无穷" || t === "无穷大" || t === "∞") return "\\infty";
  if (t === "π" || t === "pi" || t === "\\pi") return "\\pi";
  return t;
}

/** 求和下界紧凑化：n=1（去空格，等号两侧不加空格）。 */
function sumLower(s: string): string {
  return s.replace(/\s+/g, "").replace(/=/g, "=");
}

const BOUND = "(?:无穷大?|∞|π|\\\\pi|[A-Za-z0-9.]+)";
const SUM_BOUND = "(?:无穷大?|∞|π|\\\\pi|[A-Za-z0-9]+)";

/**
 * 数学口述扩展归一化（在全角转半角之后、词表替换之前调用）。
 * 输入输出都是中间记号串；认不出的部分原样保留，交给解析器兜底。
 */
export function extendMathNotation(raw: string): string {
  let text = raw;

  // ---- 导数 / 偏导 / 微分 -------------------------------------------------
  // 「y对x的(二阶)导数/偏导数」→ 𝕕(y,x[,n]) / 𝕡(y,x[,n])。
  const orderCn: Record<string, string> = { 二阶: "2", 三阶: "3", 四阶: "4", n阶: "n" };
  text = text.replace(
    /([A-Za-z][A-Za-z0-9]*)\s*(?:对|关于)\s*([A-Za-z][A-Za-z0-9]*)\s*的\s*(二阶|三阶|四阶|n阶)?\s*(偏导数|偏导|导数)/g,
    (_m, y: string, x: string, order: string | undefined, kind: string) =>
      `${kind.startsWith("偏") ? "𝕡" : "𝕕"}(${y},${x}${order ? `,${orderCn[order] ?? ""}` : ""})`,
  );
  // V2.1.1 「y的导数/y的二阶导数」：未指明自变量时默认对 x 求导
  // （「y对x的导数」已在上面消费，这里只兜省略语序）。
  text = text.replace(
    /([A-Za-z][A-Za-z0-9]*)\s*的\s*(二阶|三阶|四阶|n阶)?\s*导数/g,
    (_m, y: string, order: string | undefined) =>
      `𝕕(${y},x${order ? `,${orderCn[order] ?? ""}` : ""})`,
  );
  // 「对x求导/求偏导」→ 算子形式 𝕕(,x)。
  text = text.replace(/对\s*([A-Za-z][A-Za-z0-9]*)\s*(?:求)?(偏导|偏导数|求导|导数)/g,
    (_m, x: string, kind: string) => `${kind.startsWith("偏") ? "𝕡" : "𝕕"}(,${x})`);
  // 「dz/dt」「∂z/∂x」→ 分式导数记号。
  // 不用 \b：JS 的 \b 只认 ASCII 单词字符，「求dz/dt」里 求→d 没有边界。
  text = text.replace(/(?<![A-Za-z])d([A-Za-z])\s*\/\s*d([A-Za-z])(?![A-Za-z])/g, "𝕕($1,$2)");
  text = text.replace(/∂\s*([A-Za-z])\s*\/\s*∂\s*([A-Za-z])/g, "𝕡($1,$2)");
  // 「y的微分」→ ⅆy；「dy」单独出现交给上面/解析器。
  text = text.replace(/([A-Za-z])\s*的\s*微分/g, "ⅆ$1");
  // 撇号导数 f′(x) → f'(x)（解析器按 ^{\prime} 收尾）。
  text = text.replace(/′/g, "'");

  // ---- 积分 ---------------------------------------------------------------
  // 「上限b下限a的积分」→ ∫_{a}^{b}。必须先于后置积分重排，
  // 否则「上限π下限0的积分」会被 /(.*?)的积分/ 抢先拆散。
  text = text.replace(
    new RegExp(`上限\\s*(${BOUND})\\s*下限\\s*(${BOUND})\\s*的?\\s*(?:定积分|积分)`, "g"),
    (_m, b: string, a: string) => `∫_{${bound(a)}}^{${bound(b)}} `,
  );
  // 后置积分：「sin(x)的不定积分」→「积分sin(x)」（复用 ∫ 前缀通路）。
  text = text.replace(/(.*?)的(不定积分|积分)/g, "积分$1");
  // 「从a到b的(定)积分」「a到b上的积分」→ ∫_{a}^{b}。
  text = text.replace(
    new RegExp(`(?:从\\s*)?(${BOUND})\\s*(?:到|至)\\s*(${BOUND})\\s*(?:上|区间)?\\s*的?\\s*(?:定积分|积分)`, "g"),
    (_m, a: string, b: string) => `∫_{${bound(a)}}^{${bound(b)}} `,
  );
  // 「(定)积分从a到b」→ ∫_{a}^{b}。
  text = text.replace(
    new RegExp(`(?:定积分|积分)\\s*(?:从|在)?\\s*(${BOUND})\\s*(?:到|至)\\s*(${BOUND})`, "g"),
    (_m, a: string, b: string) => `∫_{${bound(a)}}^{${bound(b)}} `,
  );
  // ---- 求和 ---------------------------------------------------------------
  // 「从n=1到无穷(的)求和」「求和从n=1到无穷」→ ∑_{n=1}^{\infty}。
  const sumRange = new RegExp(
    `(?:从\\s*)?([A-Za-z](?:_[A-Za-z0-9]+)?\\s*=\\s*[A-Za-z0-9]+)\\s*(?:到|至)\\s*(${SUM_BOUND})\\s*(?:的)?\\s*(?:求和|累加|的和)`,
    "g",
  );
  text = text.replace(sumRange, (_m, a: string, b: string) => `∑_{${sumLower(a)}}^{${bound(b)}} `);
  text = text.replace(
    new RegExp(`求和\\s*(?:从\\s*)?([A-Za-z](?:_[A-Za-z0-9]+)?\\s*=\\s*[A-Za-z0-9]+)\\s*(?:到|至)\\s*(${SUM_BOUND})`, "g"),
    (_m, a: string, b: string) => `∑_{${sumLower(a)}}^{${bound(b)}} `,
  );

  // ---- 极限 ---------------------------------------------------------------
  // 「[body]当x趋于a时的极限」→ lim_{x \to a} body。
  text = text.replace(
    new RegExp(`(.*?)\\s*(?:当|在)\\s*([A-Za-z])\\s*(?:趋于|趋向|→)\\s*(${BOUND})\\s*时\\s*的?\\s*极限`, "g"),
    (_m, body: string, v: string, a: string) => `lim_{${v} \\to ${bound(a)}} ${body}`,
  );
  // 「x趋于a时[body]的极限」→ lim_{x \to a} body。
  text = text.replace(
    new RegExp(`(?:当|在)?\\s*([A-Za-z])\\s*(?:趋于|趋向|→)\\s*(${BOUND})\\s*时\\s*(.*?)\\s*的?\\s*极限`, "g"),
    (_m, v: string, a: string, body: string) => `lim_{${v} \\to ${bound(a)}} ${body}`,
  );
  // 「极限x趋于a」「lim x→a」前缀形式。
  text = text.replace(
    new RegExp(`(?:极限|lim)\\s*\\(?\\s*([A-Za-z])\\s*(?:趋于|趋向|→)\\s*(${BOUND})\\s*\\)?`, "g"),
    (_m, v: string, a: string) => `lim_{${v} \\to ${bound(a)}} `,
  );

  // ---- 根式 / 绝对值 / 阶乘 / 组合 ----------------------------------------
  // 「三次根号下x」「3次根号x」「开三次方」→ √[3](。
  text = text.replace(/([0-9]+|[一二两三四五六七八九十]+)\s*次\s*(?:根号下?|方根)/g,
    (_m, n: string) => `√[${cnToNumber(n)}](`);
  text = text.replace(/开\s*([0-9]+|[一二两三四五六七八九十]+)\s*次方/g,
    (_m, n: string) => `√[${cnToNumber(n)}](`);
  // 「x的绝对值」→ 𝔸(x)（成对记号，避免裸竖线被隐式乘法吞掉）。
  text = text.replace(/([^，。；]+?)的绝对值/g, "𝔸($1)");
  // 「n的阶乘」→ n!。
  text = text.replace(/([A-Za-z0-9]+)\s*的\s*阶乘/g, "$1!");
  // 组合/排列：C(n,k)、C_n^k、n选k → ℂ(n,k)；A(n,k)、A_n^k → ℙ(n,k)。
  text = text.replace(/C\s*\(\s*([A-Za-z0-9]+)\s*[,，]\s*([A-Za-z0-9]+)\s*\)/g, "ℂ($1,$2)");
  text = text.replace(/C_([A-Za-z0-9]+)\^([A-Za-z0-9]+)/g, "ℂ($1,$2)");
  text = text.replace(/([A-Za-z0-9]+)\s*选\s*([A-Za-z0-9]+)/g, "ℂ($1,$2)");
  text = text.replace(/A\s*\(\s*([A-Za-z0-9]+)\s*[,，]\s*([A-Za-z0-9]+)\s*\)/g, "ℙ($1,$2)");
  text = text.replace(/A_([A-Za-z0-9]+)\^([A-Za-z0-9]+)/g, "ℙ($1,$2)");

  // ---- 对数底 / 向量 / 箭头 ------------------------------------------------
  // 「以2为底x的对数」→ log_2(x)；「log2(x)」→ log_2(x)。
  text = text.replace(/以\s*([A-Za-z0-9]+)\s*为底\s*(?:的)?\s*([A-Za-z0-9]+)?\s*的?对数/g,
    (_m, b: string, x: string | undefined) => `log_${b}(${x ?? ""})`);
  text = text.replace(/\blog\s*([0-9]+)\s*\(/g, "log_$1(");
  // 「向量a」→ \vec a（解析器按accent包裹）。
  text = text.replace(/向量\s*([A-Za-z])/g, "\\vec $1");
  // 数学箭头 →（化学反应用 → 的通路在更早的化学分支已消费）。
  text = text.replace(/→/g, " \\to ");

  return text;
}

// ---------------------------------------------------------------------------
// 长文本分段：保留原文索引，供编辑器高亮可转写段
// ---------------------------------------------------------------------------

export interface RawSegment {
  start: number;
  end: number;
  text: string;
}

/**
 * 把整段自然语言推理切成候选段：按标点（括号内不切）、连接词（其中/求/当）
 * 与「空格+新等式」切分；每段剥填充词后保留非空段及其原文索引。
 */
export function splitMathSegments(raw: string): RawSegment[] {
  if (!raw.trim()) return [];
  // 每个字符的括号深度（ASCII 逗号/分号只在深度 0 处切，f(x,y) 不被拆散）。
  const depth: number[] = [];
  let d = 0;
  for (const ch of raw) {
    if (ch === "(" || ch === "（" || ch === "[" || ch === "［") d += 1;
    depth.push(d);
    if (ch === ")" || ch === "）" || ch === "]" || ch === "］") d = Math.max(0, d - 1);
  }
  // 「溶/反应/生成/加热/沉淀/催化」是化学语境动词，不作为切分点（保化学名完整）。
  // V2.2.0：「解得」是段间连接词，切开而不是并进公式（需求⑩）。
  const sep = /[，。；、！？\n]|解得|其中|求(?!和|导|溶|反应|生成)|当(?=[A-Za-z0-9])|[,;]|\s+(?=[A-Za-z]\s*=)/g;
  const cuts: number[] = [];
  let m: RegExpExecArray | null;
  while ((m = sep.exec(raw)) !== null) {
    const ch = m[0];
    // ASCII 逗号/分号/空白只在括号外作为分隔符。
    if ((ch === "," || ch === ";" || /^\s+$/.test(ch)) && (depth[m.index] ?? 0) > 0) continue;
    cuts.push(m.index, m.index + ch.length);
    if (ch.length === 0) sep.lastIndex += 1;
  }
  const bounds = [0, ...cuts, raw.length].sort((a, b) => a - b);
  const out: RawSegment[] = [];
  for (let i = 0; i < bounds.length - 1; i += 1) {
    const s = bounds[i]!;
    const e = bounds[i + 1]!;
    if (e <= s) continue;
    const piece = raw.slice(s, e);
    const text = stripMathFillers(piece);
    if (!text) continue;
    const off = piece.indexOf(text);
    out.push({ start: s + off, end: s + off + text.length, text });
  }
  // 去掉被包含的重复段（同一文本只保留首次出现）。
  const seen = new Set<string>();
  return out.filter((s) => (seen.has(s.text) ? false : (seen.add(s.text), true)));
}

// ---------------------------------------------------------------------------
// 物理化学术语 → 标准符号
// ---------------------------------------------------------------------------

/** 术语表：长词在前；value 为 LaTeX 主体（反应序号另行拼入下标）。 */
const PHYSCHEM_TERMS: [string, string][] = [
  ["标准摩尔生成吉布斯自由能", "\\Delta_{f}G_{m}^{\\ominus}"],
  ["标准摩尔吉布斯自由能变", "\\Delta_{r}G_{m}^{\\ominus}"],
  ["标准吉布斯自由能变", "\\Delta_{r}G_{m}^{\\ominus}"],
  ["标准吉布斯自由能", "\\Delta_{r}G_{m}^{\\ominus}"],
  ["吉布斯自由能", "\\Delta G"],
  ["标准摩尔燃烧焓", "\\Delta_{c}H_{m}^{\\ominus}"],
  ["标准摩尔生成焓", "\\Delta_{f}H_{m}^{\\ominus}"],
  ["标准生成焓", "\\Delta_{f}H_{m}^{\\ominus}"],
  ["标准摩尔熵", "S_{m}^{\\ominus}"],
  ["标准熵", "S_{m}^{\\ominus}"],
  ["标准焓变", "\\Delta H^{\\ominus}"],
  ["标准电极电势", "E^{\\ominus}"],
  ["标准电极电位", "E^{\\ominus}"],
  ["电极电势", "E"],
  ["标准平衡常数", "K^{\\ominus}"],
  ["平衡常数", "K"],
  ["活化能", "E_{a}"],
  ["半衰期", "t_{1/2}"],
  ["标准电动势", "E_{\\mathrm{cell}}^{\\ominus}"],
  ["电动势", "E_{\\mathrm{cell}}"],
];

/**
 * 物种名 → LaTeX 符号：已知元素中文名 → \mathrm{符号}；
 * 可命名化合物 → 化学式；认不出 → \text{原名}（保证 KaTeX 可渲染）。
 */
export function speciesTex(name: string): string {
  const ELEMENT_CN: Record<string, string> = {
    氢: "H", 氦: "He", 锂: "Li", 铍: "Be", 硼: "B", 碳: "C", 氮: "N", 氧: "O",
    氟: "F", 氖: "Ne", 钠: "Na", 镁: "Mg", 铝: "Al", 硅: "Si", 磷: "P", 硫: "S",
    氯: "Cl", 氩: "Ar", 钾: "K", 钙: "Ca", 钪: "Sc", 钛: "Ti", 钒: "V", 铬: "Cr",
    锰: "Mn", 铁: "Fe", 钴: "Co", 镍: "Ni", 铜: "Cu", 锌: "Zn", 溴: "Br", 银: "Ag",
    锡: "Sn", 碘: "I", 钡: "Ba", 铂: "Pt", 金: "Au", 汞: "Hg", 铅: "Pb", 铀: "U",
  };
  const sym = ELEMENT_CN[name];
  if (sym) return `\\mathrm{${sym}}`;
  const named = namedChemTex(name);
  if (named.length > 0) return named[0]!;
  const flat = formulaToTex(name);
  if (flat) return flat;
  return `\\text{${name}}`;
}

/**
 * 整串物理化学术语转写：「反应1的标准吉布斯自由能」→ \Delta_{r}G_{m,1}^{\ominus}。
 * 允许「反应N的」或「<物种>的」前缀（碳的/水的/铁的…）：物种渲染为下标符号
 * （已知元素 → \mathrm{C}，化合物 → 化学式，认不出 → \text{物种}）。
 * 混在算式里的术语交给分段器。
 */
export function physchemTex(raw: string): string | null {
  const input = raw.trim().replace(/\s+/g, "");
  if (!input) return null;
  const m = /^(?:反应([0-9一二三四五六七八九十]+)的)?(.+)$/.exec(input);
  if (!m) return null;
  const idx = m[1] ? cnToNumber(m[1]) : "";
  let term = m[2]!;
  // 「<物种>的<术语>」前缀（反应N的 已在上面消费；物种名不含「的」）。
  let species = "";
  const sm = /^([^的]{1,12})的(.+)$/.exec(term);
  if (!idx && sm) {
    const head = sm[1]!;
    const tail = sm[2]!;
    if (PHYSCHEM_TERMS.some(([zh]) => tail === zh || tail === `${zh}变`)) {
      species = speciesTex(head);
      term = tail;
    }
  }
  for (const [zh, tex] of PHYSCHEM_TERMS) {
    if (term === zh || term === `${zh}变`) {
      let body = tex;
      if (species) {
        // 物种拼入下标：\Delta_{r}G_{m} → \Delta_{r}G_{m}(\mathrm{C})；
        // 用括号注记而不是改写热力学下标语义（生成焓 ≠ 反应焓）。
        body = `${tex}\\left(${species}\\right)`;
      } else if (idx) {
        // 反应序号拼入下标：G_{m} → G_{m,1}；E^{\ominus} → E_{1}^{\ominus}。
        if (tex.includes("_{m}")) body = tex.replace("_{m}", `_{m,${idx}}`);
        else if (tex.includes("^{\\ominus}")) body = tex.replace("^{\\ominus}", `_{${idx}}^{\\ominus}`);
        else body = `${tex}_{${idx}}`;
      }
      return body;
    }
  }
  return null;
}

/**
 * 混合 LaTeX+中文净化：把 \text{…}/\mathrm{…} 等文本组之外的裸中文串
 * 包进 \text{…}，让「碳的…\longrightarrow \xrightarrow{\text{催化剂}}」
 * 这类混写能直接过 KaTeX，而不是掉进递归下降解析器报错。
 *
 * 规则（确定性、幂等）：
 * * 已在 \text/\textrm/\textbf/\textit/\mathrm/\operatorname 花括号内的中文原样保留；
 * * 其余连续中文（含中文标点）包成 \text{…}，前后补空格与命令隔开；
 * * 无反斜杠命令的纯中文句子也整段包 \text{…}（优雅文本候选，绝不红色报错）。
 */
export function wrapBareCjkForLatex(raw: string): string {
  const CJK = "[\\u3400-\\u9fff\\u3000-\\u303f\\uff00-\\uffef]";
  const cjkRun = new RegExp(`${CJK}+`, "g");
  // 先标出受保护文本组（\text{…} 等，含一层嵌套花括号）的区间。
  const protectedRanges: [number, number][] = [];
  const groupRe = /\\(?:text|textrm|textbf|textit|mathrm|operatorname)\s*\{(?:[^{}]|\{[^{}]*\})*\}/g;
  let gm: RegExpExecArray | null;
  while ((gm = groupRe.exec(raw)) !== null) {
    protectedRanges.push([gm.index, gm.index + gm[0].length]);
  }
  const isProtected = (i: number): boolean =>
    protectedRanges.some(([s, e]) => i >= s && i < e);
  let out = "";
  let last = 0;
  let m: RegExpExecArray | null;
  cjkRun.lastIndex = 0;
  while ((m = cjkRun.exec(raw)) !== null) {
    if (isProtected(m.index)) continue;
    out += raw.slice(last, m.index);
    // 与前文命令/字符隔开（KaTeX 中 \alpha 后直接跟 \text 没问题，但空格更稳）。
    const needSpaceBefore = out.length > 0 && !/\s$/.test(out);
    out += `${needSpaceBefore ? " " : ""}\\text{${m[0]}}`;
    last = m.index + m[0].length;
  }
  out += raw.slice(last);
  // 中文串后面紧跟字母命令时补空格（\text{碳}\longrightarrow 已自带反斜杠边界）。
  return out.replace(/\}(?=[A-Za-z0-9])/g, "} ").replace(/\s+/g, " ").trim();
}