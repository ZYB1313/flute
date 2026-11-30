/**
 * 画线锚点的纯文本提取与归一化（F6 / I2）。
 *
 * 为什么锚点不能取 HTML 或字符位置
 * ------------------------------
 * I2 明令「禁止使用字符位置与 DOM 坐标」。公式一旦渲染，DOM 结构会变成几十个
 * span（KaTeX 的分子分母各一层），字符位置随之彻底失效；而 HTML 里带着 KaTeX 的
 * 版本号类名与样式，换一次 KaTeX 版本就全部失配。所以锚点只能是**纯文本**，
 * 且必须经过归一化，让「同一段话的两种 LaTeX 写法」落到同一个锚点。
 *
 * KaTeX 的双份输出是本模块存在的首要原因
 * ------------------------------------
 * KaTeX 默认同时输出 MathML（给屏幕阅读器）与 HTML（给眼睛）两份，两份的
 * `textContent` 是**同一个公式的两遍字符**。直接取 `textContent` 会让锚点里
 * 每个公式的字符翻倍，于是「渲染后取锚点」与「回找时取文本」只要有一侧走了
 * 不同路径就永远匹配不上。所以这里显式丢掉 MathML 子树，只留可视那份。
 *
 * 归一化做了什么
 * ------------
 * 零宽字符与不换行空格统一、连续空白折叠、LaTeX 的等价写法收敛
 * （`\dfrac`→`\frac`、`\left`/`\right` 与间距命令去掉）。这些都不改变语义，
 * 只消除「同一句话的不同写法」，因此不会把两段不同的话误判成同一段。
 */

import { hydrateMath } from "@/composables/useMarkdown";

/** 一次回找的结果。`mismatch` 是诚实态而非错误态（I2：保留数据不假装在原位）。 */
export interface AnchorHit {
  status: "active" | "mismatch";
  /** 命中位置（归一化后文本的下标）；mismatch 时为 -1。 */
  index: number;
}

/**
 * I2 规定的上下文字数：前后各 50 字。
 *
 * 与后端 `anchor_service.CONTEXT_CHARS` 必须相等。两侧取不同长度会让同一条
 * 画线在「前端判定」与「导入后重定位」里得到不同结论，表现为状态反复横跳。
 */
export const CONTEXT_CHARS = 50;

/**
 * 上下文相似度的接受下限，与后端 `MIN_CONTEXT_SIMILARITY` 同值。
 *
 * 低于它说明候选周围的文字已面目全非，此时「最像的那个」也只是矮子里拔将军。
 */
const MIN_CONTEXT_SIMILARITY = 0.6;

/** 最优与次优的最小差距；小于它算并列，按「无唯一命中」判 mismatch。 */
const TIE_MARGIN = 0.05;

/** 一条画线的锚点四要素（node_id 与 chapter_path 由调用方补）。 */
export interface AnchorParts {
  /** 归一化后的锚点文本，用于匹配。 */
  anchorText: string;
  /** 前上下文，最多 CONTEXT_CHARS 字。 */
  contextBefore: string;
  /** 后上下文，最多 CONTEXT_CHARS 字。 */
  contextAfter: string;
  /** 原样选中文本，展示与导出用。 */
  highlightedText: string;
}

/** 回找时可选的上下文。 */
export interface AnchorContext {
  contextBefore?: string;
  contextAfter?: string;
}

/**
 * 取纯文本时必须整棵丢掉的子树。
 *
 * 三类都要丢，缺一个锚点里就会混进 LaTeX 源码或重复字符：
 * - `.katex-mathml` / `math`：KaTeX 给屏幕阅读器的那份，与可视那份内容重复。
 * - `annotation`：KaTeX 把**原始 LaTeX 源码**存在这里（`encoding="application/x-tex"`）。
 *   它不在 `.katex-mathml` 里的情况也存在（不同 output 模式），所以单列一条。
 *   漏掉它，锚点里就会出现 `\frac{1}{x}` 这种源码 —— 而源码会随书写方式变化，
 *   正是 I2 要避免的脆弱锚点。
 * - `.katex-html` 之外的隐藏结构由上面两条覆盖，无需再列。
 */
const MATHML_SELECTOR = ".katex-mathml, math, annotation";

/**
 * 从渲染后的 HTML 取纯文本锚点。
 *
 * 用游离容器解析而不是正则剥标签：公式渲染出的嵌套 span 用正则剥不干净，
 * 而 DOM 的 `textContent` 天然把嵌套结构摊平。容器不挂到 document 上，
 * 所以不会触发图片加载或脚本执行。
 *
 * Args:
 *   html: 渲染并净化后的 HTML。
 *
 * Returns:
 *   string: 纯文本（未归一化；调用方按需再过 normalizeAnchor）。
 */
export function anchorPlainText(html: string): string {
  const box = document.createElement("div");
  box.innerHTML = html || "";

  // 懒渲染占位就地补渲染，让锚点与「滚动后」的状态完全一致。
  //
  // 为什么不能直接丢掉占位：大文档首屏是占位、滚动后才是真公式。若占位被当成
  // 空白，同一段话在「刚打开」与「滚过之后」会算出两个不同锚点，读者刚画的线
  // 一滚动就失配 —— 这是比慢更严重的问题。
  //
  // 为什么补渲染而不是改取源码：门禁要求锚点是**纯文本**（读者选中时看到的
  // 那些字），源码口径会让 `$\frac{1}{x}$` 与读者看到的分数形态对不上。
  // 补渲染只发生在取锚点这一刻的游离容器里，不动页面上的真实 DOM，
  // 也不影响懒渲染带来的首屏收益。
  const pending = Array.from(box.querySelectorAll(".math-pending"));
  if (pending.length > 0) {
    hydrateMath(box, pending);
  }

  // 丢 MathML 与注解 —— 它们与可视那份内容重复，留着会把公式数两遍。
  box.querySelectorAll(MATHML_SELECTOR).forEach((node) => node.remove());
  // 块级元素之间补一个空格，否则「上一段末字」与「下一段首字」会粘成一个词，
  // 让跨段选中的锚点在回找时凭空多出一个不存在的连续片段。
  // v1.7 需求2：块级列表与 useHighlightLayer.BLOCK_TAGS 对齐（补 table/pre/
  // details/summary），否则表格单元格两侧文本粘连，含公式单元格易失配。
  box
    .querySelectorAll("p, div, li, tr, h1, h2, h3, h4, h5, h6, blockquote, details, summary, pre, table")
    .forEach((node) => {
      node.append(" ");
    });
  const text = box.textContent ?? "";

  // 取完即清空容器。
  //
  // 「游离容器」只是不触发图片加载与脚本，**不等于**节点可被回收：createElement
  // 出来的节点仍归当前 document 所有，happy-dom 会把 innerHTML 解析出的每个节点
  // 记在它的内部簿记里。一篇带 8934 处公式的文档能解析出数万节点，全量语料抽样
  // （75 篇 × 每篇多次取锚点）累积到 4GB 直接把 Node 堆打爆 —— 实测 OOM 后
  // 加大 --max-old-space-size 才跑完，那只是把问题推后。
  //
  // 显式 replaceChildren() 断开子树，让这次解析的节点立即可回收。对浏览器同样
  // 有益：长会话里反复画线不会把历史 DOM 攒在内存里。
  box.replaceChildren();
  return text;
}

/**
 * 把纯文本收敛成可比较的锚点形式。
 *
 * Args:
 *   text: 纯文本（通常来自 anchorPlainText）。
 *
 * Returns:
 *   string: 归一化后的锚点。
 */
export function normalizeAnchor(text: string): string {
  let out = text || "";
  // 零宽字符：编辑器与 OCR 常留下这些，肉眼不可见但会让精确匹配失败。
  out = out.replace(/[\u200b-\u200d\ufeff]/g, "");
  // 不换行空格与各类 Unicode 空格统一成普通空格。
  out = out.replace(/[\u00a0\u2000-\u200a\u202f\u205f\u3000]/g, " ");
  // LaTeX 等价写法收敛（只在文本里真的残留源码时才起作用）。
  out = out
    .replace(/\\dfrac/g, "\\frac")
    .replace(/\\tfrac/g, "\\frac")
    .replace(/\\left|\\right/g, "")
    .replace(/\\[,;!:> ]/g, "")
    .replace(/\\quad|\\qquad/g, " ");
  // 连续空白折叠 + 去首尾。
  out = out.replace(/\s+/g, " ").trim();
  return out;
}

/**
 * 从正文纯文本与选区偏移构建锚点四要素。
 *
 * 偏移只是**构建期的输入**，不是落库的锚点：I2 禁止用字符位置做锚点。
 * 落库的是文本与上下文，位置一旦存下来，公式渲染或排版微调就会让它失效。
 *
 * Args:
 *   text: 正文纯文本（通常来自 anchorPlainText）。
 *   start: 选区起点。
 *   end: 选区终点。
 *
 * Returns:
 *   AnchorParts: 四要素。上下文取原始窗口后再归一化，长度可能略短于 50
 *   （空白被折叠）——补空格凑长度等于伪造原文。
 */
export function buildAnchorFromText(text: string, start: number, end: number): AnchorParts {
  const size = text.length;
  const lo = Math.max(0, Math.min(start, size));
  const hi = Math.max(lo, Math.min(end, size));
  return {
    anchorText: normalizeAnchor(text.slice(lo, hi)),
    contextBefore: normalizeAnchor(text.slice(Math.max(0, lo - CONTEXT_CHARS), lo)),
    contextAfter: normalizeAnchor(text.slice(hi, hi + CONTEXT_CHARS)),
    highlightedText: text.slice(lo, hi),
  };
}

/**
 * 两段文本的归一化编辑距离相似度，落在 [0, 1]。
 *
 * 两行滚动数组的 Levenshtein，空间 O(min(n, m))。上下文最长 50 字，
 * 单次比较最多 2500 格；**不能**改成保存整个 n×m 矩阵：一篇文档几十条画线
 * 各算两次，全量矩阵在长文档上是可观的常驻内存。
 *
 * Args:
 *   left: 一段文本。
 *   right: 另一段文本。
 *
 * Returns:
 *   number: 1 完全相同，0 毫无共同字符；两个空串视为 1（都「没有上下文」
 *   是一致状态，不是差异）。
 */
function similarity(left: string, right: string): number {
  if (left === right) return 1;
  if (!left || !right) return 0;
  let a = left;
  let b = right;
  if (a.length < b.length) [a, b] = [b, a];

  let previous = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i += 1) {
    const current = [i];
    for (let j = 1; j <= b.length; j += 1) {
      current.push(
        Math.min(
          previous[j] + 1,
          current[j - 1] + 1,
          previous[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1),
        ),
      );
    }
    previous = current;
  }
  return 1 - previous[b.length] / a.length;
}

/**
 * 一个候选位置的上下文得分。
 *
 * 比较**等长窗口**：拿落库上下文的长度去截当前正文紧邻锚点的那一段。
 * 用固定 50 字窗口去比 8 字上下文，会因长度差本身就产生巨大距离，
 * 让所有候选一律低分，消歧彻底失效。
 *
 * Args:
 *   haystack: 归一化后的当前正文。
 *   start: 候选起点。
 *   end: 候选终点。
 *   before: 落库前上下文。
 *   after: 落库后上下文。
 *
 * Returns:
 *   number: 两侧相似度均值；只给一侧取那一侧；都空返回 0。
 */
function contextScore(
  haystack: string,
  start: number,
  end: number,
  before: string,
  after: string,
): number {
  const scores: number[] = [];
  if (before) {
    scores.push(similarity(before, haystack.slice(Math.max(0, start - before.length), start)));
  }
  if (after) {
    scores.push(similarity(after, haystack.slice(end, end + after.length)));
  }
  return scores.length ? scores.reduce((sum, v) => sum + v, 0) / scores.length : 0;
}

/**
 * 在正文里回找锚点（I2 三段式）。
 *
 * 1. **精确匹配**：找出全部出现位置，唯一命中直接 active。
 * 2. **上下文消歧**：多候选时用前后上下文的编辑距离打分，最优者须达到
 *    MIN_CONTEXT_SIMILARITY 且领先次优 TIE_MARGIN 以上。
 * 3. **仍无唯一命中** → mismatch，index=-1，调用方标灰并保留数据。
 *
 * 不做「模糊找一段最像的文字」：那会在原文被整段替换后仍返回 active，
 * 正是 I2 禁止的「假装在原位」。锚点本身必须精确出现，编辑距离只用于在
 * **已经精确命中的多个位置**之间做选择。
 *
 * 第三参可选，保持既有双参调用（F 组语料门禁）行为不变。
 *
 * Args:
 *   anchor: 锚点文本（内部会再归一化一次）。
 *   haystack: 当前正文纯文本（同样内部归一化，不依赖调用方自觉）。
 *   context: 可选的前后上下文。
 *
 * Returns:
 *   AnchorHit: active + 归一化正文中的下标，或 mismatch + -1。
 */
export function resolveAnchor(
  anchor: string,
  haystack: string,
  context?: AnchorContext,
): AnchorHit {
  const needle = normalizeAnchor(anchor);
  if (!needle) {
    // 空锚点绝不能匹配到位置 0：那会把批注挂到文档开头，是最坏的假命中。
    return { status: "mismatch", index: -1 };
  }
  const hay = normalizeAnchor(haystack);

  const candidates: number[] = [];
  for (let at = hay.indexOf(needle); at !== -1; at = hay.indexOf(needle, at + 1)) {
    candidates.push(at);
  }

  if (candidates.length === 0) return { status: "mismatch", index: -1 };
  if (candidates.length === 1) return { status: "active", index: candidates[0] };

  const before = normalizeAnchor(context?.contextBefore ?? "");
  const after = normalizeAnchor(context?.contextAfter ?? "");
  if (!before && !after) {
    // 多候选且无上下文可依 → 无唯一命中。取第一个就是「假装在原位」。
    return { status: "mismatch", index: -1 };
  }

  const scored = candidates
    .map((pos) => ({ score: contextScore(hay, pos, pos + needle.length, before, after), pos }))
    .sort((x, y) => y.score - x.score);

  if (scored[0].score < MIN_CONTEXT_SIMILARITY) return { status: "mismatch", index: -1 };
  if (scored[0].score - scored[1].score < TIE_MARGIN) return { status: "mismatch", index: -1 };
  return { status: "active", index: scored[0].pos };
}
