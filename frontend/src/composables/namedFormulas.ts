/**
 * V2.1.1 命名定律/定理/方程词典（C1：口述「牛顿第二定律」直接转写 F=ma）。
 *
 * 设计（与 useFormulaParse 同口径：纯本地、确定性、零网络）：
 * * 每条 = 规范名 + LaTeX + 口述别名；「xxx公式/定律/方程/定理」后缀变体
 *   自动派生（泰勒展开 ↔ 泰勒公式），无需逐条穷举；
 * * 匹配整串（去空白后精确相等），不做子串替换——「用牛顿第二定律求a」
 *   这类整句由调用方分段后再试；
 * * 输出纯公式（与既有化学/物理术语候选风格一致，不带 \text{名称} 前缀）。
 */

export interface NamedFormula {
  /** 规范名（仅用于维护与测试，不参与匹配之外的逻辑）。 */
  name: string;
  /** LaTeX（KaTeX 可渲染，trust:false 安全）。 */
  tex: string;
  /** 口述名与常见别名（含规范名自身；长词优先由查找函数保证）。 */
  keys: string[];
}

/** 词典本体：数学 / 物理 / 化学。 */
export const NAMED_FORMULAS: NamedFormula[] = [
  // ---- 物理：力学 ----------------------------------------------------------
  { name: "牛顿第二定律", tex: "F = ma", keys: ["牛顿第二定律", "牛顿第二运动定律", "牛二"] },
  {
    name: "牛顿第三定律",
    tex: "F = -F^{\\prime}",
    keys: ["牛顿第三定律", "牛顿第三运动定律", "牛三", "作用力与反作用力"],
  },
  { name: "牛顿第一定律", tex: "F_{\\text{合}} = 0", keys: ["牛顿第一定律", "惯性定律", "牛一"] },
  {
    name: "万有引力定律",
    tex: "F = G\\frac{m_1 m_2}{r^{2}}",
    keys: ["万有引力定律", "万有引力公式", "万有引力"],
  },
  {
    name: "动能定理",
    tex: "W = \\frac{1}{2}mv_2^{2} - \\frac{1}{2}mv_1^{2}",
    keys: ["动能定理"],
  },
  { name: "动能公式", tex: "E_k = \\frac{1}{2}mv^{2}", keys: ["动能公式", "动能"] },
  {
    name: "重力势能公式",
    tex: "E_p = mgh",
    keys: ["重力势能公式", "重力势能", "势能公式"],
  },
  { name: "动量定理", tex: "Ft = mv_2 - mv_1", keys: ["动量定理"] },
  {
    name: "动量守恒定律",
    tex: "m_1 v_1 + m_2 v_2 = m_1 v_1^{\\prime} + m_2 v_2^{\\prime}",
    keys: ["动量守恒定律", "动量守恒"],
  },
  {
    name: "机械能守恒定律",
    tex: "E_{k1} + E_{p1} = E_{k2} + E_{p2}",
    keys: ["机械能守恒定律", "机械能守恒"],
  },
  { name: "胡克定律", tex: "F = kx", keys: ["胡克定律"] },
  { name: "功的公式", tex: "W = Fs\\cos\\theta", keys: ["功的公式", "做功公式", "功的计算公式"] },
  { name: "功率公式", tex: "P = \\frac{W}{t}", keys: ["功率公式", "功率定义式"] },
  { name: "密度公式", tex: "\\rho = \\frac{m}{V}", keys: ["密度公式", "密度定义式"] },
  { name: "压强公式", tex: "p = \\frac{F}{S}", keys: ["压强公式", "压强定义式"] },
  { name: "液体压强公式", tex: "p = \\rho gh", keys: ["液体压强公式", "液体压强"] },
  { name: "阿基米德原理", tex: "F_{\\text{浮}} = \\rho_{\\text{液}} g V_{\\text{排}}", keys: ["阿基米德原理", "浮力公式"] },
  { name: "向心力公式", tex: "F = \\frac{mv^{2}}{r}", keys: ["向心力公式", "向心力"] },
  // ---- 物理：电磁学 --------------------------------------------------------
  { name: "欧姆定律", tex: "I = \\frac{U}{R}", keys: ["欧姆定律"] },
  {
    name: "闭合电路欧姆定律",
    tex: "I = \\frac{E}{R + r}",
    keys: ["闭合电路欧姆定律", "全电路欧姆定律"],
  },
  { name: "焦耳定律", tex: "Q = I^{2}Rt", keys: ["焦耳定律"] },
  { name: "电功率公式", tex: "P = UI", keys: ["电功率公式", "电功率"] },
  {
    name: "库仑定律",
    tex: "F = k\\frac{q_1 q_2}{r^{2}}",
    keys: ["库仑定律"],
  },
  {
    name: "电阻定律",
    tex: "R = \\rho\\frac{L}{S}",
    keys: ["电阻定律"],
  },
  {
    name: "法拉第电磁感应定律",
    tex: "E = n\\frac{\\Delta\\Phi}{\\Delta t}",
    keys: ["法拉第电磁感应定律", "电磁感应定律", "法拉第定律"],
  },
  { name: "洛伦兹力公式", tex: "F = qvB", keys: ["洛伦兹力公式", "洛伦兹力"] },
  { name: "安培力公式", tex: "F = BIL", keys: ["安培力公式", "安培力"] },
  {
    name: "电容定义式",
    tex: "C = \\frac{Q}{U}",
    keys: ["电容定义式", "电容公式"],
  },
  // ---- 物理：热学/近代 ------------------------------------------------------
  {
    name: "理想气体状态方程",
    tex: "pV = nRT",
    keys: ["理想气体状态方程", "克拉佩龙方程", "克拉伯龙方程", "理想气体方程"],
  },
  {
    name: "热力学第一定律",
    tex: "\\Delta U = Q + W",
    keys: ["热力学第一定律"],
  },
  { name: "热量公式", tex: "Q = cm\\Delta t", keys: ["热量公式", "比热容公式", "吸热公式"] },
  { name: "爱因斯坦质能方程", tex: "E = mc^{2}", keys: ["爱因斯坦质能方程", "质能方程"] },
  { name: "光子能量公式", tex: "E = h\\nu", keys: ["光子能量公式", "普朗克公式"] },
  { name: "波速公式", tex: "v = \\lambda f", keys: ["波速公式"] },
  {
    name: "单摆周期公式",
    tex: "T = 2\\pi\\sqrt{\\frac{l}{g}}",
    keys: ["单摆周期公式", "单摆公式"],
  },
  // ---- 数学：微积分 --------------------------------------------------------
  {
    name: "拉格朗日中值定理",
    tex: "f(b) - f(a) = f^{\\prime}(\\xi)(b - a)",
    keys: ["拉格朗日中值定理", "拉氏中值定理"],
  },
  { name: "罗尔定理", tex: "f^{\\prime}(\\xi) = 0", keys: ["罗尔定理"] },
  {
    name: "柯西中值定理",
    tex: "\\frac{f(b) - f(a)}{g(b) - g(a)} = \\frac{f^{\\prime}(\\xi)}{g^{\\prime}(\\xi)}",
    keys: ["柯西中值定理"],
  },
  {
    name: "积分中值定理",
    tex: "\\int_a^b f(x)\\,\\mathrm{d}x = f(\\xi)(b - a)",
    keys: ["积分中值定理"],
  },
  {
    name: "泰勒公式",
    tex: "f(x) = \\sum_{k=0}^{n} \\frac{f^{(k)}(x_0)}{k!}(x - x_0)^{k} + R_n(x)",
    keys: ["泰勒公式", "泰勒展开", "泰勒展开式", "泰勒级数"],
  },
  {
    name: "麦克劳林公式",
    tex: "f(x) = \\sum_{k=0}^{n} \\frac{f^{(k)}(0)}{k!}x^{k} + R_n(x)",
    keys: ["麦克劳林公式", "麦克劳林展开", "麦克劳林展开式"],
  },
  {
    name: "e的泰勒展开",
    tex: "e^{x} = 1 + x + \\frac{x^{2}}{2!} + \\frac{x^{3}}{3!} + \\cdots",
    keys: ["e的泰勒展开", "e的麦克劳林展开", "指数函数展开", "e的展开式", "e的幂级数展开"],
  },
  {
    name: "sin的泰勒展开",
    tex: "\\sin x = x - \\frac{x^{3}}{3!} + \\frac{x^{5}}{5!} - \\cdots",
    keys: ["sin的泰勒展开", "正弦的泰勒展开", "sinx的泰勒展开", "正弦展开式"],
  },
  {
    name: "cos的泰勒展开",
    tex: "\\cos x = 1 - \\frac{x^{2}}{2!} + \\frac{x^{4}}{4!} - \\cdots",
    keys: ["cos的泰勒展开", "余弦的泰勒展开", "cosx的泰勒展开", "余弦展开式"],
  },
  {
    name: "ln(1+x)的泰勒展开",
    tex: "\\ln(1 + x) = x - \\frac{x^{2}}{2} + \\frac{x^{3}}{3} - \\cdots",
    keys: ["ln(1+x)的泰勒展开", "ln1+x的泰勒展开", "对数展开式"],
  },
  {
    name: "牛顿-莱布尼茨公式",
    tex: "\\int_a^b f(x)\\,\\mathrm{d}x = F(b) - F(a)",
    keys: ["牛顿-莱布尼茨公式", "牛顿莱布尼茨公式", "牛顿－莱布尼茨公式", "微积分基本定理"],
  },
  {
    name: "导数定义",
    tex: "f^{\\prime}(x) = \\lim_{h \\to 0} \\frac{f(x + h) - f(x)}{h}",
    keys: ["导数定义", "导数定义式", "导数的定义"],
  },
  // ---- 数学：代数/几何/三角 --------------------------------------------------
  { name: "勾股定理", tex: "a^{2} + b^{2} = c^{2}", keys: ["勾股定理", "毕达哥拉斯定理"] },
  {
    name: "余弦定理",
    tex: "c^{2} = a^{2} + b^{2} - 2ab\\cos C",
    keys: ["余弦定理"],
  },
  {
    name: "正弦定理",
    tex: "\\frac{a}{\\sin A} = \\frac{b}{\\sin B} = \\frac{c}{\\sin C} = 2R",
    keys: ["正弦定理"],
  },
  {
    name: "均值不等式",
    tex: "\\frac{a + b}{2} \\geq \\sqrt{ab}",
    keys: ["均值不等式", "基本不等式", "算术几何平均不等式"],
  },
  {
    name: "柯西不等式",
    tex: "(a^{2} + b^{2})(c^{2} + d^{2}) \\geq (ac + bd)^{2}",
    keys: ["柯西不等式", "柯西-施瓦茨不等式", "柯西施瓦茨不等式"],
  },
  {
    name: "二项式定理",
    tex: "(a + b)^{n} = \\sum_{k=0}^{n} \\binom{n}{k} a^{n-k} b^{k}",
    keys: ["二项式定理", "二项式展开"],
  },
  {
    name: "等差数列求和公式",
    tex: "S_n = \\frac{n(a_1 + a_n)}{2}",
    keys: ["等差数列求和公式", "等差数列求和", "等差求和公式", "等差数列前n项和"],
  },
  {
    name: "等比数列求和公式",
    tex: "S_n = \\frac{a_1(1 - q^{n})}{1 - q}",
    keys: ["等比数列求和公式", "等比数列求和", "等比求和公式", "等比数列前n项和"],
  },
  {
    name: "等差数列通项公式",
    tex: "a_n = a_1 + (n - 1)d",
    keys: ["等差数列通项公式", "等差通项公式"],
  },
  {
    name: "等比数列通项公式",
    tex: "a_n = a_1 q^{n-1}",
    keys: ["等比数列通项公式", "等比通项公式"],
  },
  {
    name: "求根公式",
    tex: "x = \\frac{-b \\pm \\sqrt{b^{2} - 4ac}}{2a}",
    keys: ["求根公式", "一元二次方程求根公式", "二次方程求根公式"],
  },
  {
    name: "韦达定理",
    tex: "x_1 + x_2 = -\\frac{b}{a},\\ x_1 x_2 = \\frac{c}{a}",
    keys: ["韦达定理"],
  },
  { name: "欧拉公式", tex: "e^{i\\theta} = \\cos\\theta + i\\sin\\theta", keys: ["欧拉公式"] },
  { name: "欧拉恒等式", tex: "e^{i\\pi} + 1 = 0", keys: ["欧拉恒等式"] },
  {
    name: "棣莫弗定理",
    tex: "(\\cos\\theta + i\\sin\\theta)^{n} = \\cos n\\theta + i\\sin n\\theta",
    keys: ["棣莫弗定理", "棣莫弗公式", "棣美弗定理"],
  },
  {
    name: "重要极限一",
    tex: "\\lim_{x \\to 0} \\frac{\\sin x}{x} = 1",
    keys: ["重要极限一", "第一个重要极限", "第一重要极限", "sinx比x的极限"],
  },
  {
    name: "重要极限二",
    tex: "\\lim_{x \\to \\infty} \\left(1 + \\frac{1}{x}\\right)^{x} = e",
    keys: ["重要极限二", "第二个重要极限", "第二重要极限"],
  },
  {
    name: "两点间距离公式",
    tex: "d = \\sqrt{(x_2 - x_1)^{2} + (y_2 - y_1)^{2}}",
    keys: ["两点间距离公式", "两点距离公式", "距离公式"],
  },
  {
    name: "点到直线距离公式",
    tex: "d = \\frac{|Ax_0 + By_0 + C|}{\\sqrt{A^{2} + B^{2}}}",
    keys: ["点到直线距离公式", "点到直线的距离公式"],
  },
  {
    name: "球的体积公式",
    tex: "V = \\frac{4}{3}\\pi r^{3}",
    keys: ["球的体积公式", "球体积公式"],
  },
  { name: "球的表面积公式", tex: "S = 4\\pi r^{2}", keys: ["球的表面积公式", "球表面积公式"] },
  {
    name: "三角恒等式",
    tex: "\\sin^{2}\\theta + \\cos^{2}\\theta = 1",
    keys: ["三角恒等式", "平方关系", "同角三角函数关系"],
  },
  {
    name: "两角和正弦公式",
    tex: "\\sin(\\alpha + \\beta) = \\sin\\alpha\\cos\\beta + \\cos\\alpha\\sin\\beta",
    keys: ["两角和正弦公式", "两角和的正弦公式", "正弦和角公式"],
  },
  {
    name: "两角和余弦公式",
    tex: "\\cos(\\alpha + \\beta) = \\cos\\alpha\\cos\\beta - \\sin\\alpha\\sin\\beta",
    keys: ["两角和余弦公式", "两角和的余弦公式", "余弦和角公式"],
  },
  {
    name: "二倍角正弦公式",
    tex: "\\sin 2\\theta = 2\\sin\\theta\\cos\\theta",
    keys: ["二倍角正弦公式", "正弦二倍角公式", "正弦倍角公式"],
  },
  {
    name: "二倍角余弦公式",
    tex: "\\cos 2\\theta = \\cos^{2}\\theta - \\sin^{2}\\theta",
    keys: ["二倍角余弦公式", "余弦二倍角公式", "余弦倍角公式"],
  },
  // ---- 化学 ----------------------------------------------------------------
  {
    name: "能斯特方程",
    tex: "E = E^{\\ominus} - \\frac{RT}{nF}\\ln Q",
    keys: ["能斯特方程", "能斯特公式", "奈斯特方程"],
  },
  {
    name: "阿伦尼乌斯方程",
    tex: "k = A e^{-\\frac{E_a}{RT}}",
    keys: ["阿伦尼乌斯方程", "阿伦尼乌斯公式", "阿累尼乌斯方程"],
  },
  {
    name: "克拉佩龙-克劳修斯方程",
    tex: "\\ln\\frac{p_2}{p_1} = -\\frac{\\Delta H_{\\text{vap}}}{R}\\left(\\frac{1}{T_2} - \\frac{1}{T_1}\\right)",
    keys: ["克拉佩龙-克劳修斯方程", "克劳修斯-克拉佩龙方程", "克劳修斯克拉佩龙方程"],
  },
  { name: "亨利定律", tex: "p = k_H x", keys: ["亨利定律"] },
  { name: "稀释定律", tex: "c_1 V_1 = c_2 V_2", keys: ["稀释定律", "稀释公式"] },
  { name: "pH定义", tex: "\\mathrm{pH} = -\\lg c(H^{+})", keys: ["pH定义", "pH定义式", "pH公式", "pH计算公式"] },
  {
    name: "水的离子积",
    tex: "K_w = c(H^{+}) \\cdot c(OH^{-}) = 10^{-14}",
    keys: ["水的离子积", "水的离子积常数", "离子积常数"],
  },
  {
    name: "电离平衡常数",
    tex: "K_a = \\frac{c(H^{+}) \\cdot c(A^{-})}{c(HA)}",
    keys: ["电离平衡常数", "电离平衡常数表达式", "电离常数", "电离常数表达式"],
  },
  {
    name: "化学平衡常数表达式",
    tex: "K = \\frac{c^{c}(C) \\cdot c^{d}(D)}{c^{a}(A) \\cdot c^{b}(B)}",
    keys: ["化学平衡常数表达式", "平衡常数表达式"],
  },
  { name: "物质的量公式", tex: "n = \\frac{m}{M}", keys: ["物质的量公式", "摩尔质量公式"] },
  { name: "气体摩尔体积公式", tex: "n = \\frac{V}{V_m}", keys: ["气体摩尔体积公式", "摩尔体积公式"] },
  { name: "物质的量浓度公式", tex: "c = \\frac{n}{V}", keys: ["物质的量浓度公式", "浓度公式", "摩尔浓度公式"] },
  {
    name: "盖斯定律",
    tex: "\\Delta H = \\Delta H_1 + \\Delta H_2",
    keys: ["盖斯定律"],
  },
  {
    name: "溶度积表达式",
    tex: "K_{sp} = c(A^{+}) \\cdot c(B^{-})",
    keys: ["溶度积表达式", "溶度积公式", "溶度积常数表达式"],
  },
];

/** 查找表：键（含派生后缀变体）→ LaTeX；构建一次，长词优先。 */
const LOOKUP: [string, string][] = (() => {
  const map = new Map<string, string>();
  const add = (key: string, tex: string): void => {
    const k = key.replace(/\s+/g, "");
    if (k && !map.has(k)) map.set(k, tex);
  };
  for (const entry of NAMED_FORMULAS) {
    for (const key of entry.keys) {
      add(key, entry.tex);
      // 「xxx公式/定律/方程/定理」口述后缀变体（泰勒展开 ↔ 泰勒公式）。
      const stem = key.replace(/(?:公式|定律|方程|定理|展开式|展开|恒等式|原理|定义式|定义|表达式|不等式)$/, "");
      if (stem && stem !== key && stem.length >= 2) {
        for (const suffix of ["公式", "定律", "方程", "定理"]) add(stem + suffix, entry.tex);
      }
    }
  }
  return [...map.entries()].sort((a, b) => b[0].length - a[0].length);
})();

/**
 * 整串命名公式匹配：去空白后精确命中词典键 → LaTeX；否则 null。
 * （不做子串替换：命名词条嵌在长句里时由分段器切段后再试。）
 */
export function namedFormulaTex(raw: string): string | null {
  const input = raw.trim().replace(/\s+/g, "");
  if (!input) return null;
  for (const [key, tex] of LOOKUP) {
    if (input === key) return tex;
  }
  return null;
}

/**
 * 整句里查找最长命名词条（子串命中）：返回命中的键与 LaTeX；无命中 null。
 * 长词优先，避免「动能」抢在「动能定理」之前。供分段器把命名定律从整句剥出。
 */
export function namedFormulaInText(raw: string): { key: string; tex: string } | null {
  const input = raw.replace(/\s+/g, "");
  if (!input) return null;
  for (const [key, tex] of LOOKUP) {
    if (key.length >= 2 && input.includes(key)) return { key, tex };
  }
  return null;
}