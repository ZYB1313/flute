/**
 * V2.0.5 化学命名 → 化学式/结构简式推算。
 *
 * 三条通路（纯本地、确定性、零网络）：
 * * **无机·组合生成**：阳离子价态 × 阴离子根交叉配平（硫酸铝 → Al2(SO4)3），
 *   覆盖「X酸Y / X化Y / 氢氧化X / 氧化X（含前缀数字）/ N水X」，不再靠穷举词表；
 * * **有机·系统命名法解析**：碳数前缀（甲乙丙丁…）＋主链后缀（烷烯炔醇醛酮酸胺）
 *   ＋位次＋取代基 → 逐碳算氢、组装结构简式，并给分子式第二候选；
 * * **有机·习惯命名/俗名**：异丙醇、丙酮、氯仿、乙酸乙酯等显式小词表。
 *
 * 输出都是 KaTeX 可渲染的 LaTeX（trust:false 安全）。
 */

/** 化学元素符号表（全周期表；useFormulaParse 也复用）。 */
export const ELEMENTS = new Set(
  (
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn " +
    "Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La " +
    "Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po " +
    "At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr Rf Db Sg Bh Hs Mt Ds Rg " +
    "Cn Nh Fl Mc Lv Ts Og"
  ).split(" "),
);

/** 有机结构简式里的原子团记法（CH3/CH2/CHO/COOH…）：CH/OH/NH 等组合。 */
const GROUP_TOKENS = new Set([
  "CH", "OH", "NH", "SH", "CO", "CHO", "COOH", "COO", "OC", "ON", "CN", "NO", "SO",
]);

const CN_DIGITS: Record<string, number> = {
  零: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9, 十: 10,
};

function cnSmall(s: string): number | null {
  if (/^[0-9]+$/.test(s)) return Number(s);
  if (s in CN_DIGITS) return CN_DIGITS[s]!;
  // 十一…二十 的简单组合。
  const m = /^十([一二三四五六七八九])$/.exec(s);
  if (m) return 10 + CN_DIGITS[m[1]!]!;
  return null;
}

function gcd(a: number, b: number): number {
  return b === 0 ? a : gcd(b, a % b);
}

/**
 * 平铺化学式（H2SO4 / Al2(SO4)3 / CuSO4·5H2O / CH2=CHCl）→ LaTeX。
 * 数字转下标；含双键/三键记号时整体包 \mathrm；认不出返回 null。
 */
export function formulaToTex(raw: string): string | null {
  const input = raw.trim();
  if (!input || /[㐀-鿿]/.test(input)) return null;
  const segments = input.split(/[·•]/);
  const rendered: string[] = [];
  let unsat = false;
  for (const seg of segments) {
    let body = seg;
    let coeff = "";
    const cm = /^([0-9]+)(?=[A-Z(])/.exec(body);
    if (cm) {
      coeff = cm[1]!;
      body = body.slice(cm[1]!.length);
    }
    if (!/^[A-Z(][A-Za-z0-9()=]*$/.test(body) && !/^n$/.test(body)) return null;
    let out = "";
    let i = 0;
    while (i < body.length) {
      const two = body.slice(i, i + 2);
      const one = body.slice(i, i + 1);
      if (/^[A-Z][a-z]$/.test(two) && ELEMENTS.has(two)) {
        out += two;
        i += 2;
      } else if (/^[A-Z]{2}$/.test(two) && GROUP_TOKENS.has(two)) {
        out += two;
        i += 2;
      } else if (/^[A-Z]$/.test(one) && ELEMENTS.has(one)) {
        out += one;
        i += 1;
      } else if (one === "(" || one === ")") {
        out += one === "(" ? "\\left(" : "\\right)";
        i += 1;
        // 聚合物重复单元下标 n：(C6H10O5)n。
        if (one === ")" && body[i] === "n") {
          out += "_{n}";
          i += 1;
        }
      } else if (/[0-9]/.test(one)) {
        const m = /^[0-9]+/.exec(body.slice(i));
        if (!m) return null;
        out += `_{${m[0]}}`;
        i += m[0].length;
      } else if (one === "=") {
        out += "=";
        unsat = true;
        i += 1;
      } else {
        return null;
      }
    }
    rendered.push(coeff + out);
  }
  const joined = rendered.join(" \\cdot ");
  return unsat ? `\\mathrm{${joined}}` : joined;
}

// ---------------------------------------------------------------------------
// 无机：价态交叉配平
// ---------------------------------------------------------------------------

interface Cation {
  sym: string;
  charge: number;
  poly?: boolean;
}

/** 阳离子：中文名片 → 符号/价态（「亚」= 低价）。 */
const CATIONS: Record<string, Cation> = {
  铵: { sym: "NH4", charge: 1, poly: true },
  钾: { sym: "K", charge: 1 },
  钠: { sym: "Na", charge: 1 },
  锂: { sym: "Li", charge: 1 },
  银: { sym: "Ag", charge: 1 },
  亚铜: { sym: "Cu", charge: 1 },
  铜: { sym: "Cu", charge: 2 },
  镁: { sym: "Mg", charge: 2 },
  钙: { sym: "Ca", charge: 2 },
  钡: { sym: "Ba", charge: 2 },
  锌: { sym: "Zn", charge: 2 },
  亚铁: { sym: "Fe", charge: 2 },
  铁: { sym: "Fe", charge: 3 },
  铝: { sym: "Al", charge: 3 },
  锰: { sym: "Mn", charge: 2 },
  铬: { sym: "Cr", charge: 3 },
  铅: { sym: "Pb", charge: 2 },
  锡: { sym: "Sn", charge: 2 },
  镍: { sym: "Ni", charge: 2 },
  钴: { sym: "Co", charge: 2 },
  汞: { sym: "Hg", charge: 2 },
  氢: { sym: "H", charge: 1 },
};

interface Anion {
  body: string;
  charge: number;
  poly?: boolean;
}

/** 含氧酸根/有机酸根：长名在前（碳酸氢 先于 碳酸）。 */
const ANIONS: [string, Anion][] = [
  ["磷酸二氢", { body: "H2PO4", charge: 1, poly: true }],
  ["磷酸氢", { body: "HPO4", charge: 2, poly: true }],
  ["碳酸氢", { body: "HCO3", charge: 1, poly: true }],
  ["重铬酸", { body: "Cr2O7", charge: 2, poly: true }],
  ["高锰酸", { body: "MnO4", charge: 1, poly: true }],
  ["高氯酸", { body: "ClO4", charge: 1, poly: true }],
  ["次氯酸", { body: "ClO", charge: 1, poly: true }],
  ["亚硝酸", { body: "NO2", charge: 1, poly: true }],
  ["亚硫酸", { body: "SO3", charge: 2, poly: true }],
  ["硫氰酸", { body: "SCN", charge: 1, poly: true }],
  ["锰酸", { body: "MnO4", charge: 2, poly: true }],
  ["氯酸", { body: "ClO3", charge: 1, poly: true }],
  ["铬酸", { body: "CrO4", charge: 2, poly: true }],
  ["硅酸", { body: "SiO3", charge: 2, poly: true }],
  ["磷酸", { body: "PO4", charge: 3, poly: true }],
  ["碳酸", { body: "CO3", charge: 2, poly: true }],
  ["硫酸", { body: "SO4", charge: 2, poly: true }],
  ["硝酸", { body: "NO3", charge: 1, poly: true }],
  ["醋酸", { body: "CH3COO", charge: 1, poly: true }],
  ["乙酸", { body: "CH3COO", charge: 1, poly: true }],
  ["甲酸", { body: "HCOO", charge: 1, poly: true }],
  ["草酸", { body: "C2O4", charge: 2, poly: true }],
  ["氰", { body: "CN", charge: 1, poly: true }],
];

/** 单原子阴离子（X化Y 通路）。 */
const MONO_ANIONS: Record<string, Anion> = {
  氯: { body: "Cl", charge: 1 },
  溴: { body: "Br", charge: 1 },
  碘: { body: "I", charge: 1 },
  氟: { body: "F", charge: 1 },
  硫: { body: "S", charge: 2 },
  氮: { body: "N", charge: 3 },
  磷: { body: "P", charge: 3 },
  硒: { body: "Se", charge: 2 },
  氢: { body: "H", charge: 1 },
};

/** 非金属氧化物中心元素。 */
const NONMETAL_OXIDE: Record<string, string> = {
  碳: "C", 硫: "S", 磷: "P", 氮: "N", 硅: "Si", 氢: "H",
  氯: "Cl", 溴: "Br", 碘: "I", 锰: "Mn", 铬: "Cr", 钒: "V", 硒: "Se",
};

/** 交叉配平组装盐：阳离子数 = 阴离子价/gcd，反之亦然；多原子根加括号。 */
function saltFormula(cat: Cation, an: Anion): string {
  const g = gcd(cat.charge, an.charge);
  const nc = an.charge / g;
  const na = cat.charge / g;
  const catPart = nc === 1 ? cat.sym : cat.poly ? `(${cat.sym})${nc}` : `${cat.sym}${nc}`;
  const anPart = na === 1 ? an.body : an.poly ? `(${an.body})${na}` : `${an.body}${na}`;
  return catPart + anPart;
}

/** 必须显式记忆的特例（混合价态/过氧/俗名）。 */
const INORGANIC_SPECIALS: [string, string][] = [
  ["四氧化三铁", "Fe3O4"],
  ["过氧化氢", "H2O2"],
  ["过氧化钠", "Na2O2"],
  ["过氧化钙", "CaO2"],
  ["过氧化钡", "BaO2"],
  ["超氧化钾", "KO2"],
  ["臭氧", "O3"],
  ["氨气", "NH3"],
  ["氨", "NH3"],
  ["一水合氨", "NH3·H2O"],
  ["氢氧化铵", "NH3·H2O"],
  ["碳化钙", "CaC2"],
  ["碳化硅", "SiC"],
  ["氮化硅", "Si3N4"],
  ["磷酸氢二钠", "Na2HPO4"],
  ["磷酸二氢钠", "NaH2PO4"],
  ["磷酸二氢钾", "KH2PO4"],
  ["磷酸氢二钾", "K2HPO4"],
  ["硫代硫酸钠", "Na2S2O3"],
  ["连二亚硫酸钠", "Na2S2O4"],
  ["盐酸", "HCl"],
  ["氢氟酸", "HF"],
  ["氢溴酸", "HBr"],
  ["氢碘酸", "HI"],
  ["氢硫酸", "H2S"],
  ["氢氰酸", "HCN"],
  ["王水", ""],
];

/**
 * 无机中文名 → 平铺化学式（认不出返回 null）。
 * 通路：特例 → N水结晶水 → 氢氧化X → 氧化X（前缀数字/价态）→ X酸Y/酸 → X化Y。
 */
export function inorganicFormula(raw: string): string | null {
  const name = raw.trim().replace(/\s+/g, "");
  if (!name || !/[㐀-鿿]/.test(name)) return null;
  for (const [zh, f] of INORGANIC_SPECIALS) {
    if (name === zh) return f || null;
  }
  // 结晶水：五水硫酸铜 → CuSO4·5H2O。
  const hydrate = /^([一二三四五六七八九十两0-9]+)水(.+)$/.exec(name);
  if (hydrate) {
    const n = cnSmall(hydrate[1]!);
    const base = inorganicFormula(hydrate[2]!);
    if (n && base) return `${base}·${n}H2O`;
    return null;
  }
  // 氢氧化X。
  const hydroxide = /^氢氧化(.+)$/.exec(name);
  if (hydroxide) {
    const cat = CATIONS[hydroxide[1]!];
    if (cat) return saltFormula(cat, { body: "OH", charge: 1, poly: true });
    return null;
  }
  // 氧化X：带前缀数字按字面组装（四氧化三铁 Fe3O4）；不带前缀按价态/非金属。
  const oxide = /^(?:([一二三四五六七八九十两0-9]+)氧化(?:([一二三四五六七八九十两0-9]+)?)|氧化)(.+)$/.exec(name);
  if (oxide) {
    const central = oxide[3]!;
    const nO = oxide[1] ? cnSmall(oxide[1]) : null;
    const nX = oxide[2] ? cnSmall(oxide[2]) : null;
    if (nO) {
      const sym = NONMETAL_OXIDE[central] ?? CATIONS[central]?.sym;
      if (!sym) return null;
      const k = nX ?? 1;
      return `${sym}${k === 1 ? "" : k}O${nO === 1 ? "" : nO}`;
    }
    const cat = CATIONS[central];
    if (cat) return saltFormula(cat, { body: "O", charge: 2 });
    const sym = NONMETAL_OXIDE[central];
    if (sym) return `${sym}O2`;
    return null;
  }
  // X酸Y / X酸（无阳离子 = 酸本身）。
  for (const [anName, an] of ANIONS) {
    if (name.endsWith(anName)) {
      const head = name.slice(0, name.length - anName.length);
      if (!head) return `H${an.charge === 1 ? "" : an.charge}${an.body}`;
      const cat = CATIONS[head];
      if (cat) return saltFormula(cat, an);
      return null;
    }
    // 「X酸」前缀形式（硫酸铜 = 硫酸 + 铜）：anName 在中间。
    if (name.startsWith(anName) && name.length > anName.length) {
      const cat = CATIONS[name.slice(anName.length)];
      if (cat) return saltFormula(cat, an);
    }
  }
  // X化Y（氯化钠/硫化亚铁/氮化镁）。
  const halide = /^(.+?)化(.+)$/.exec(name);
  if (halide) {
    const an = MONO_ANIONS[halide[1]!];
    const cat = CATIONS[halide[2]!];
    if (an && cat) return saltFormula(cat, an);
  }
  return null;
}

// ---------------------------------------------------------------------------
// 有机：习惯命名/俗名小词表
// ---------------------------------------------------------------------------

const COMMON_ORGANIC: [string, string][] = [
  ["乙酸乙酯", "CH3COOC2H5"],
  ["乙酸甲酯", "CH3COOCH3"],
  ["甲酸甲酯", "HCOOCH3"],
  ["甲酸乙酯", "HCOOC2H5"],
  ["丙三醇", "C3H8O3"],
  ["乙二醇", "HOCH2CH2OH"],
  ["异丙醇", "(CH3)2CHOH"],
  ["叔丁醇", "(CH3)3COH"],
  ["仲丁醇", "CH3CH(OH)C2H5"],
  ["异丁醇", "(CH3)2CHCH2OH"],
  ["正丁醇", "CH3CH2CH2CH2OH"],
  ["异丁烷", "(CH3)3CH"],
  ["异戊烷", "(CH3)2CHCH2CH3"],
  ["新戊烷", "C(CH3)4"],
  ["环己烷", "C6H12"],
  ["环戊烷", "C5H10"],
  ["环丁烷", "C4H8"],
  ["环丙烷", "C3H6"],
  ["苯乙烯", "C6H5CH=CH2"],
  ["氯乙烯", "CH2=CHCl"],
  ["乙炔", "C2H2"],
  ["乙烯", "C2H4"],
  ["丙烯", "C3H6"],
  ["丙炔", "C3H4"],
  ["丙烷", "C3H8"],
  ["丁烷", "C4H10"],
  ["戊烷", "C5H12"],
  ["己烷", "C6H14"],
  ["庚烷", "C7H16"],
  ["辛烷", "C8H18"],
  ["甲醇", "CH3OH"],
  ["丙醇", "C3H7OH"],
  ["丁醇", "C4H9OH"],
  ["甘油", "C3H8O3"],
  ["甲醛", "HCHO"],
  ["乙醛", "CH3CHO"],
  ["丙醛", "C2H5CHO"],
  ["苯甲醛", "C6H5CHO"],
  ["苯甲醇", "C6H5CH2OH"],
  ["苯乙酮", "C6H5COCH3"],
  ["丙酮", "CH3COCH3"],
  ["丁酮", "CH3COC2H5"],
  ["甲酸", "HCOOH"],
  ["丙酸", "C2H5COOH"],
  ["丁酸", "C3H7COOH"],
  ["草酸", "HOOCCOOH"],
  ["乙醚", "C2H5OC2H5"],
  ["甲醚", "CH3OCH3"],
  ["甲胺", "CH3NH2"],
  ["乙胺", "C2H5NH2"],
  ["尿素", "CO(NH2)2"],
  ["氯仿", "CHCl3"],
  ["三氯甲烷", "CHCl3"],
  ["四氯化碳", "CCl4"],
  ["二氯甲烷", "CH2Cl2"],
  ["硝基苯", "C6H5NO2"],
  ["氯苯", "C6H5Cl"],
  ["溴苯", "C6H5Br"],
  ["乙苯", "C6H5C2H5"],
  ["邻二甲苯", "C6H4(CH3)2"],
  ["间二甲苯", "C6H4(CH3)2"],
  ["对二甲苯", "C6H4(CH3)2"],
  ["二甲苯", "C6H4(CH3)2"],
  ["萘", "C10H8"],
  ["蒽", "C14H10"],
  ["蔗糖", "C12H22O11"],
  ["麦芽糖", "C12H22O11"],
  ["果糖", "C6H12O6"],
  ["淀粉", "(C6H10O5)n"],
  ["纤维素", "(C6H10O5)n"],
  ["甘氨酸", "NH2CH2COOH"],
  ["丙氨酸", "CH3CH(NH2)COOH"],
];

// ---------------------------------------------------------------------------
// 有机：系统命名法解析（逐碳算氢 → 结构简式 + 分子式）
// ---------------------------------------------------------------------------

const CARBON_PREFIX: Record<string, number> = {
  甲: 1, 乙: 2, 丙: 3, 丁: 4, 戊: 5, 己: 6, 庚: 7, 辛: 8, 壬: 9, 癸: 10,
  十一: 11, 十二: 12,
};
const MULTI: Record<string, number> = { 二: 2, 三: 3, 四: 4, 五: 5, 六: 6 };

interface SubGroup {
  tex: string;
  c: number;
  h: number;
  o?: number;
  n?: number;
  cl?: number;
  br?: number;
}

const SUB_GROUPS: Record<string, SubGroup> = {
  甲基: { tex: "CH_{3}", c: 1, h: 3 },
  乙基: { tex: "C_{2}H_{5}", c: 2, h: 5 },
  丙基: { tex: "C_{3}H_{7}", c: 3, h: 7 },
  氯: { tex: "Cl", c: 0, h: 0, cl: 1 },
  溴: { tex: "Br", c: 0, h: 0, br: 1 },
  羟基: { tex: "OH", c: 0, h: 1, o: 1 },
  氨基: { tex: "NH_{2}", c: 0, h: 2, n: 1 },
  硝基: { tex: "NO_{2}", c: 0, h: 0, n: 1, o: 2 },
};

/** 系统命名解析结果：结构简式 LaTeX + 分子式 LaTeX（去重）。 */
function parseOrganicName(name: string): string[] | null {
  let rest = name.replace(/^正/, "");
  const subs: { loc: number; g: string }[] = [];
  const subRe = /^([0-9]+(?:[,，][0-9]+)*)-([二三四五六])?(甲基|乙基|丙基|氯|溴|羟基|氨基|硝基)-?/;
  let m: RegExpExecArray | null;
  while ((m = subRe.exec(rest)) !== null) {
    const locs = m[1]!.split(/[,，]/).map(Number);
    const mult = m[2] ? (MULTI[m[2]] ?? 1) : 1;
    if (mult > 1 && locs.length !== mult) return null;
    for (const loc of locs) subs.push({ loc, g: m[3]! });
    rest = rest.slice(m[0].length);
  }
  const coreRe =
    /^([0-9]+(?:[,，][0-9]+)*-)?(十一|十二|[甲乙丙丁戊己庚辛壬癸])(?:-([0-9]+(?:[,，][0-9]+)*))?-?(二|三)?(烷|烯|炔|醇|醛|酮|酸|胺)$/;
  const cm = coreRe.exec(rest);
  if (!cm) return null;
  const n = CARBON_PREFIX[cm[2]!]!;
  const suffix = cm[5]!;
  const unsatMult = cm[4] ? (MULTI[cm[4]] ?? 1) : 1;
  const locStr = (cm[1] ?? cm[3] ?? "").replace(/-$/, "");
  let locs = locStr ? locStr.split(/[,，]/).map(Number) : [];
  if (suffix === "烯" || suffix === "炔") {
    if (locs.length === 0) locs = [1];
    if (locs.length !== unsatMult) return null;
  } else if (suffix === "醇" || suffix === "胺") {
    if (locs.length === 0) locs = [1];
  } else if (suffix === "酮") {
    if (locs.length === 0) locs = [2];
  } else if (suffix === "醛" || suffix === "酸") {
    locs = [n];
  }

  // 主链键级：bonds[i] 连接碳 i+1 与 i+2。
  const bonds: number[] = new Array(Math.max(0, n - 1)).fill(1);
  if (suffix === "烯" || suffix === "炔") {
    for (const p of locs) {
      if (p < 1 || p >= n) return null;
      bonds[p - 1] = suffix === "烯" ? 2 : 3;
    }
  }
  const attach: string[][] = Array.from({ length: n }, () => []);
  for (const s of subs) {
    if (s.loc < 1 || s.loc > n || !(s.g in SUB_GROUPS)) return null;
    attach[s.loc - 1]!.push(s.g);
  }
  const oxo: number[] = new Array(n).fill(0);
  const oh: boolean[] = new Array(n).fill(false);
  const nh2: boolean[] = new Array(n).fill(false);
  let acidC = -1;
  let aldC = -1;
  if (suffix === "醇") {
    const p = locs[0]!;
    if (p < 1 || p > n) return null;
    oh[p - 1] = true;
  } else if (suffix === "胺") {
    const p = locs[0]!;
    if (p < 1 || p > n) return null;
    nh2[p - 1] = true;
  } else if (suffix === "酮") {
    const p = locs[0]!;
    if (p < 2 || p >= n) return null;
    oxo[p - 1] = 1;
  } else if (suffix === "醛") {
    aldC = n - 1;
    oxo[n - 1] = 1;
  } else if (suffix === "酸") {
    acidC = n - 1;
    oxo[n - 1] = 1;
    oh[n - 1] = true;
  }

  // 逐碳算氢：4 − 链键级 − 取代基数 − 2×羰基 − 羟基/氨基。
  const hs: number[] = [];
  for (let i = 0; i < n; i += 1) {
    const used =
      (i > 0 ? bonds[i - 1]! : 0) +
      (i < n - 1 ? bonds[i]! : 0) +
      attach[i]!.length +
      2 * oxo[i]! +
      (oh[i] ? 1 : 0) +
      (nh2[i] ? 1 : 0);
    const h = 4 - used;
    if (h < 0) return null;
    hs.push(h);
  }

  // 结构简式逐碳渲染。
  const tokens: string[] = [];
  for (let i = 0; i < n; i += 1) {
    if (i === acidC) {
      tokens.push("COOH");
      continue;
    }
    if (i === aldC) {
      tokens.push("CHO");
      continue;
    }
    if (oxo[i]) {
      tokens.push("CO");
      continue;
    }
    let t = "C";
    if (hs[i] === 1) t += "H";
    else if (hs[i]! > 1) t += `H_{${hs[i]}}`;
    for (const g of attach[i]!) t += `(${SUB_GROUPS[g]!.tex})`;
    if (oh[i]) t += i === n - 1 ? "OH" : "(OH)";
    if (nh2[i]) t += i === n - 1 ? "NH_{2}" : "(NH_{2})";
    tokens.push(t);
  }
  let structural = tokens[0]!;
  for (let i = 1; i < n; i += 1) {
    const b = bonds[i - 1]!;
    structural += (b === 2 ? "=" : b === 3 ? "\\equiv " : "") + tokens[i];
  }
  const structuralTex = `\\mathrm{${structural}}`;

  // 分子式（Hill 顺序：C、H，其余按字母）。
  let cC = n;
  // 羟基/氨基自带的 H 不在逐碳 hs 里（碳上少算一个键），分子式要补回。
  let cH = hs.reduce((a, b) => a + b, 0) + oh.filter(Boolean).length + 2 * nh2.filter(Boolean).length;
  let cO = oxo.reduce((a, b) => a + b, 0) + oh.filter(Boolean).length;
  let cN = nh2.filter(Boolean).length;
  let cCl = 0;
  let cBr = 0;
  for (const s of subs) {
    const g = SUB_GROUPS[s.g]!;
    cC += g.c;
    cH += g.h;
    cO += g.o ?? 0;
    cN += g.n ?? 0;
    cCl += g.cl ?? 0;
    cBr += g.br ?? 0;
  }
  const parts: string[] = [];
  const put = (sym: string, count: number): void => {
    if (count > 0) parts.push(count === 1 ? sym : `${sym}${count}`);
  };
  put("C", cC);
  put("H", cH);
  put("Br", cBr);
  put("Cl", cCl);
  put("N", cN);
  put("O", cO);
  const molecularTex = formulaToTex(parts.join(""));
  const out = [structuralTex];
  if (molecularTex && molecularTex !== structuralTex) out.push(molecularTex);
  return out;
}

/**
 * 化学命名总入口：中文名 → LaTeX 候选（结构简式优先，分子式其次）。
 * 认不出返回 []（交回既有词表/化学式/数学解析兜底）。
 */
export function namedChemTex(raw: string): string[] {
  const input = raw.trim().replace(/\s+/g, "");
  if (!input || !/[㐀-鿿]/.test(input)) return [];
  for (const [zh, f] of COMMON_ORGANIC) {
    if (input === zh) {
      const tex = formulaToTex(f);
      return tex ? [tex] : [];
    }
  }
  const inorg = inorganicFormula(input);
  if (inorg) {
    const tex = formulaToTex(inorg);
    if (tex) return [tex];
  }
  const organic = parseOrganicName(input);
  if (organic) return organic;
  return [];
}