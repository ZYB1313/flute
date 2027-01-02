/**
 * Markdown rendering: markdown-it for syntax, DOMPurify for trust (B9).
 *
 * The server sends markdown **source**, never HTML, so sanitisation happens in
 * the browser on exactly the bytes an admin stored. Two layers, both needed:
 *
 * 1. `html: false` in markdown-it means raw HTML in a document body is escaped
 *    at parse time. A note containing `<script>` renders as visible text.
 * 2. DOMPurify then cleans the generated HTML anyway. Layer 1 covers the body
 *    an admin wrote; layer 2 covers everything else that can reach `v-html` --
 *    including the server's search snippets, which legitimately contain
 *    `<mark>` and are produced by a different code path.
 *
 * Rendering is cached by `body_sha256` (G9). The digest is the server's own
 * render-cache key, so re-opening a document, or paging back to one already
 * read, costs a Map lookup rather than a full parse of a 200KB body.
 */

import DOMPurify from "dompurify";
import { renderTex } from "@/composables/tex";
import MarkdownIt, { type MarkdownIt as MarkdownItInstance, type RendererRule } from "markdown-it";
import taskLists from "markdown-it-task-lists";

import { stripFrontmatter } from "@/composables/useFrontmatter";

/** Bounded so a pathological session cannot grow the cache without limit. */
const CACHE_LIMIT = 60;

const cache = new Map<string, string>();

/**
 * callout 类型 → 色调档（F2）。
 *
 * 键集来自《语法探测报告》§1 的**实测** 8 种类型，不是凭印象列的：
 * answer 113 / warning 31 / tip 30 / danger 27 / summary 21 / hint 7 /
 * important 1 / note 1。总纲只点名 hint/answer/summary，其余 5 种是语料里
 * 真实存在的，不映射就会有一多半 callout 落到兜底色。
 *
 * 分档而不是给 8 个颜色：色调表达的是「这块内容的性质」（答案/警示/提示/归纳），
 * 同性质共用一档，读者不必记 8 种颜色。未知类型走 neutral（F2 兜底）。
 */
const CALLOUT_TONES: Record<string, string> = {
  answer: "answer",
  hint: "hint",
  tip: "hint",
  summary: "summary",
  note: "summary",
  important: "notice",
  warning: "notice",
  danger: "danger",
};

/** 未知类型的兜底档（F2：中性色，不报错不白屏）。 */
const NEUTRAL_TONE = "neutral";

/**
 * 匹配一行 callout 声明：`> [!type]± 标题`。
 *
 * 结尾的 `-` 表示默认折叠、`+` 表示默认展开、无标记按展开（报告实测折叠 196 /
 * 展开 35）。类型允许为空（语料里有 `[!]` 这种畸形写法），空类型走中性档而不是
 * 抛错 —— 一本书里有一处笔误不该让整页渲染失败。
 */
const CALLOUT_HEAD = /^>\s*\[!([^\]]*)\]([+-]?)\s*(.*)$/;

/** 公式占位符的哨兵：用私有区字符，正文里不可能自然出现。 */
const MATH_SENTINEL = "\ue000";

/**
 * 公式级渲染缓存：同一条 LaTeX 只渲染一次。
 *
 * 为什么值得单独做一层（文档级 cache 之外）
 * --------------------------------------
 * 实测最大的教材原文含 8,461 处行内公式，其中**只有 4,194 条不同**——重复率
 * 50.4%。KaTeX 渲染是整条管线里最贵的一步（该书 52 秒），去掉一半重复调用是
 * 数量级级别的收益，而代价只是一个有上限的 Map。
 *
 * 跨文档共享是安全的：键是 (LaTeX 源码 + 是否块级)，同一条公式在任何文档里
 * 渲染结果都相同，不依赖上下文。
 *
 * 上限 4096 条：按实测唯一公式的规模，一本书装得下；超出后按插入序淘汰最旧，
 * 避免长期阅读把内存吃满（部署只有 2GB）。
 */
const MATH_CACHE_LIMIT = 4096;
const mathCache = new Map<string, string>();

/**
 * 把 callout 块重写成 `<details>` 容器 + 原始 Markdown 正文。
 *
 * 为什么先整块提取再交给 markdown-it（F6 的顺序要求）
 * ------------------------------------------------
 * 报告实测 callout 内有 224 行表格、488 行行内公式。若逐行处理，表格会被
 * 拆成互不相邻的行、`cases` 这类跨行环境会被截断。所以这里把整块的 `> ` 前缀
 * 一次性剥掉，让内部内容作为**完整的 Markdown 块**进入后续解析，表格与公式
 * 才有机会被正确识别。
 *
 * 用 `<details>` 而不是自造 div + JS：折叠是浏览器原生能力，键盘可达、
 * 无脚本依赖，且净化后仍然工作。内容始终在 DOM 里，所以 F3「展开即显示」
 * 不需要再发请求。
 *
 * Args:
 *   body: 已剥离 frontmatter 的正文。
 *
 * Returns:
 *   string: callout 已转成 details 容器的正文。
 */
function transformCallouts(body: string): string {
  // 先统一行尾。语料实测是 CRLF（Windows 上编辑过的 Obsidian 库），按 "\n"
  // 切分会让每行末尾残留 "\r"，CALLOUT_HEAD 的 `$` 因此匹配不上 —— 表现为
  // **整册 callout 一个都不解析**，声明原样泄漏成正文。这是全量语料快照抓出来的，
  // 手写样例用 LF 所以测不到。
  const lines = body.replace(/\r\n?/g, "\n").split("\n");
  const out: string[] = [];
  let inFence = false;

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    // 代码围栏内的 callout 语法是**被引用的源文本**，不是真 callout。
    if (/^\s*(```|~~~)/.test(line)) {
      inFence = !inFence;
      out.push(line);
      continue;
    }
    const head = inFence ? null : CALLOUT_HEAD.exec(line);
    if (!head) {
      out.push(line);
      continue;
    }

    const rawType = (head[1] ?? "").trim().toLowerCase();
    const type = rawType || "note";
    const tone = CALLOUT_TONES[type] ?? NEUTRAL_TONE;
    const folded = head[2] === "-";
    const title = (head[3] ?? "").trim() || type;

    // 收集属于这个 callout 的后续引用行。
    const inner: string[] = [];
    let j = i + 1;
    while (j < lines.length) {
      const next = lines[j];
      // 遇到新的 callout 声明就收手：语料里「小测」一节是
      //   > 1. 题干 / 空行 / > [!answer]- 查看答案 / 空行 / > 2. 题干 / …
      // 这种紧邻排列，若不在这里断开，第一个框会把后面所有题和答案全吞进去，
      // 页面上就只剩一个框、其余声明原样泄漏成正文。
      if (CALLOUT_HEAD.test(next)) break;
      if (/^>\s?/.test(next)) {
        inner.push(next.replace(/^>\s?/, ""));
        j += 1;
        continue;
      }
      // 空行后若仍是**普通**引用行，属于同一个 callout（Obsidian 常见写法）。
      if (
        next.trim() === "" &&
        j + 1 < lines.length &&
        /^>\s?/.test(lines[j + 1]) &&
        !CALLOUT_HEAD.test(lines[j + 1])
      ) {
        inner.push("");
        j += 1;
        continue;
      }
      break;
    }
    i = j - 1;

    // 前后留空行，让 markdown-it 把内部当独立块解析（表格必须如此）。
    out.push("");
    out.push(
      `<div class="callout" data-callout-type="${escapeAttr(type)}" data-callout-tone="${tone}">`,
    );
    out.push(`<details${folded ? "" : " open"}>`);
    // v4.9.0：标题按行内 Markdown 渲染（加粗、公式、双链），并包在一个 span 里。
    // summary 是 flex 容器，直接放文字 + 公式会让每段文字、每个公式各占一列（截图里的竖排乱序）。
    out.push(
      `<summary class="callout__title"><span class="callout__title-text">${renderCalloutTitle(title)}</span></summary>`,
    );
    out.push("");
    out.push('<div class="callout__body" markdown="1">');
    out.push("");
    out.push(...inner);
    out.push("");
    out.push("</div>");
    out.push("</details>");
    out.push("</div>");
    out.push("");
  }
  return out.join("\n");
}

/** callout 标题的行内渲染；markdown-it 异常时退回纯文本，绝不让整页失败。 */
function renderCalloutTitle(title: string): string {
  try {
    return md.renderInline(title).trim() || escapeHtml(title);
  } catch {
    return escapeHtml(title);
  }
}

/**
 * 转义 HTML 文本。
 *
 * Args:
 *   value: 原始文本。
 *
 * Returns:
 *   string: 可安全插入 HTML 的文本。
 */
function escapeHtml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/**
 * 转义属性值（类型名来自书里的文本，不能让它突破引号）。
 *
 * Args:
 *   value: 原始属性值。
 *
 * Returns:
 *   string: 可安全放进双引号属性的值。
 */
function escapeAttr(value: string): string {
  return escapeHtml(value).replace(/'/g, "&#39;");
}

/**
 * 把公式先抽出来换成占位符，渲染完再放回 KaTeX 结果。
 *
 * 为什么必须先抽后放（F6 的核心）
 * ----------------------------
 * 公式里含 `|`（表格分隔符）、`[[`（wikilink）、`_`（强调）、`\`（转义）。
 * 若让 markdown-it 先跑，这些字符会被当成 Markdown 语法：`$A[[1,2]]$` 会变成
 * 一个 wikilink、`$\begin{vmatrix}a|b\end{vmatrix}$` 会被切成表格单元格。
 * 所以公式必须在**所有** Markdown 规则之前离开文本，最后才回来。
 *
 * 这也是渲染顺序里「公式渲染」排在 wikilink/标签替换之后的实现方式：
 * 替换阶段看到的是一个不透明占位符，永远不会误伤公式内部。
 *
 * Args:
 *   body: 正文。
 *
 * Returns:
 *   { text, blocks }: 占位化后的文本与抽出的公式列表。
 */
function extractMath(body: string): { text: string; blocks: string[] } {
  const blocks: string[] = [];
  const stash = (tex: string, display: boolean): string => {
    blocks.push(JSON.stringify({ tex, display }));
    return `${MATH_SENTINEL}${blocks.length - 1}${MATH_SENTINEL}`;
  };

  // 先保护代码围栏与行内代码：里面的 $ 是字面量，不是公式。
  const codeGuard: string[] = [];
  let text = body.replace(/```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]*`/g, (match) => {
    codeGuard.push(match);
    return `\ue001${codeGuard.length - 1}\ue001`;
  });

  // 块级 $$…$$（可跨行）优先于行内 $…$，否则 $$ 会被当成两个空行内公式。
  text = text.replace(/\$\$([\s\S]+?)\$\$/g, (_m, tex: string) => stash(tex, true));
  // \[…\] 也是块级（报告实测语料里有这种写法）。
  text = text.replace(/\\\[([\s\S]+?)\\\]/g, (_m, tex: string) => stash(tex, true));
  // 行内 $…$：不跨行。允许 `\X` 形式的转义序列整体参与匹配，否则 `\frac` 的
  // 反斜杠会让懒惰匹配在错误位置收尾（实测 `$\frac{1}{x}$` 会整段漏渲染）。
  //
  // 前置守卫用「不是 $ 也不是数字」避免把「$5 和 $10」当公式；这里**不能**用
  // 后视断言 (?<![\d$]) —— 相邻两个公式 `$a$ 在 $b$` 时，第二个公式的起始 $
  // 前一个字符是空格没问题，但同一段里 `$a$$b$` 这类紧邻写法会失配。改用捕获
  // 前一个字符再原样放回，语义等价而对紧邻情形稳定。
  text = text.replace(
    /(^|[^$\d\\])\$(?!\s)((?:\\.|[^$\n\\])+?)(?<!\s)\$(?!\d)/g,
    (_m, lead: string, tex: string) => `${lead}${stash(tex, false)}`,
  );
  // \(…\) 行内。
  text = text.replace(/\\\(([\s\S]+?)\\\)/g, (_m, tex: string) => stash(tex, false));

  // 模型常忘了给化学式加 $：裸写的 \ce{…}、\chemfig{…} 也按行内公式渲染。
  text = text.replace(
    /\\(?:ce|pu|chemfig)\s*\{(?:[^{}\n]|\{(?:[^{}\n]|\{[^{}\n]*\})*\})*\}/g,
    (tex) => stash(tex, false),
  );

  // 放回代码原文（此时公式已离开，代码里的 $ 不会再被误认）。
  text = text.replace(/\ue001(\d+)\ue001/g, (_m, index: string) => codeGuard[Number(index)]);
  return { text, blocks };
}

/**
 * 把占位符换回 KaTeX 渲染结果。
 *
 * `throwOnError: false` 是刻意的：一条写错的公式应当就地显示成红色源码
 * （KaTeX 的 katex-error），而不是让整页渲染抛异常 —— 那才是「白屏」。
 * `output: "htmlAndMathml"` 保留可访问性；锚点侧由 useAnchor 丢掉 MathML 那份。
 *
 * Args:
 *   html: 含占位符的已渲染 HTML。
 *   blocks: extractMath 抽出的公式。
 *
 * Returns:
 *   string: 公式已就位的 HTML。
 */
function restoreMath(html: string, blocks: string[], lazy: boolean): string {
  return html.replace(new RegExp(`${MATH_SENTINEL}(\\d+)${MATH_SENTINEL}`, "g"), (_m, i: string) => {
    const raw = blocks[Number(i)];
    if (raw === undefined) {
      return "";
    }
    const { tex, display } = JSON.parse(raw) as { tex: string; display: boolean };

    if (lazy) {
      // 懒渲染：先放一个占位骨架，进入视口附近再由 hydrateMath 换成真公式。
      //
      // 为什么必须有这一档：生产正文上限 200KB，实测该规模含 4,155 处公式，
      // 一次性全渲染要 10 秒、产出 7MB HTML / 17 万节点 —— 首屏会白屏十几秒。
      // 占位后首屏只剩几百个节点，公式在滚动到时才付费。
      //
      // 占位宽度按源码长度估算，让排版在 hydration 前后不发生大幅跳动；
      // 不显示 LaTeX 源码，避免读者看到一闪而过的 `\frac{...}`。
      const width = Math.max(1.2, Math.min(tex.length * 0.52, 34)).toFixed(1);
      const cls = display ? "math-pending math-pending--display" : "math-pending";
      return (
        `<span class="${cls}" data-tex="${escapeAttr(tex)}"` +
        ` data-display="${display ? "1" : "0"}" style="--math-w:${width}ch"` +
        ` aria-hidden="true"></span>`
      );
    }

    const cacheKey = `${display ? "D" : "I"}${tex}`;
    const cached = mathCache.get(cacheKey);
    if (cached !== undefined) {
      return cached;
    }
    try {
      // output 只用 html，**不用** htmlAndMathml。这是实测后的决定：
      // 语料最大的教材原文 553KB 含 9,944 处公式，双份输出会产出 23.4MB HTML /
      // 64 万 DOM 节点，渲染 72 秒、解析 43 秒 —— 在 2GB 内存的部署上打开这本书
      // 就会把标签页拖死。MathML 那份让体积与节点数几乎翻倍，收益却有限。
      //
      // 可访问性不因此丢失：下面把 LaTeX 源码挂成 aria-label，屏幕阅读器读到的
      // 是公式原文而不是 KaTeX 拆出来的一串单字符，实际比 MathML 更可用。
      const rendered = renderTex(tex, {
        displayMode: display,
        throwOnError: false,
        output: "html",
        strict: false,
        trust: false,
      });
      // KaTeX 的根 span 上补 aria-label；源码要转义，公式里可能有引号与尖括号。
      const labelled = rendered.replace(
        /^<span class="katex(-display)?">/,
        (_m, displaySuffix: string | undefined) =>
          `<span class="katex${displaySuffix ?? ""}" role="math" aria-label="${escapeAttr(tex)}">`,
      );
      return rememberMath(cacheKey, labelled);
    } catch {
      // KaTeX 在 throwOnError:false 下仍可能对极端输入抛错（如超长嵌套）。
      // 兜底成可见源码，绝不把整页拖崩。
      return rememberMath(cacheKey, `<code class="math-fallback">${escapeHtml(tex)}</code>`);
    }
  });
}

/**
 * 写入公式缓存并按插入序淘汰最旧项。
 *
 * Args:
 *   key: 缓存键（含块级标记 + LaTeX 源码）。
 *   html: 渲染结果。
 *
 * Returns:
 *   string: 原样返回 html，便于在 return 处直接调用。
 */
function rememberMath(key: string, html: string): string {
  mathCache.set(key, html);
  while (mathCache.size > MATH_CACHE_LIMIT) {
    const oldest = mathCache.keys().next();
    if (oldest.done) break;
    mathCache.delete(oldest.value);
  }
  return html;
}

/**
 * 净化配置：全量渲染与按需渲染共用同一份，避免两条路径的安全口径漂移。
 *
 * 不用 `as const`：DOMPurify 的 Config 要求可变数组，冻结成 readonly 元组会
 * 类型不兼容。这里靠「只在一处定义、两处引用」来防漂移，而不是靠类型冻结。
 */
const SANITIZE_OPTIONS = {
  USE_PROFILES: { html: true, mathMl: true, svg: true },
  ADD_TAGS: ["details", "summary", "semantics", "annotation", "mrow", "mi", "mo", "mn", "msup", "msub", "mfrac", "msqrt", "mtext", "mspace", "mtable", "mtr", "mtd", "mover", "munder"],
  ADD_ATTR: ["open", "style", "class", "mathvariant", "encoding", "aria-hidden", "role", "aria-label", "data-callout-type", "data-callout-tone", "data-wikilink", "data-node-id", "data-tex", "data-display", "loading", "data-embed"],
};

/**
 * 把容器内的公式占位换成真实渲染结果。
 *
 * 由调用方在「占位进入视口附近」时触发（见 MarkdownRenderer 的 IntersectionObserver）。
 * 就地替换 DOM 而不是重渲染整篇：重渲染会把读者已展开的 callout 折回去、
 * 把滚动位置打乱，那比慢更糟。
 *
 * 幂等：已处理的节点不再带 .math-pending 类，重复调用不会二次渲染。
 *
 * Args:
 *   root: 承载渲染结果的容器。
 *   nodes: 要处理的占位节点；省略则处理 root 内全部占位。
 *
 * Returns:
 *   number: 本次实际渲染的公式数量（用于观测与测试）。
 */
export function hydrateMath(root: HTMLElement, nodes?: Element[]): number {
  const targets = nodes ?? Array.from(root.querySelectorAll(".math-pending"));
  let done = 0;
  for (const node of targets) {
    if (!node.classList.contains("math-pending")) continue;
    const tex = node.getAttribute("data-tex");
    if (tex === null) continue;
    const display = node.getAttribute("data-display") === "1";

    // 复用与全量渲染同一条 restoreMath 路径，保证两种模式产出完全一致。
    const holder = document.createElement("div");
    holder.innerHTML = DOMPurify.sanitize(
      restoreMath(`${MATH_SENTINEL}0${MATH_SENTINEL}`, [JSON.stringify({ tex, display })], false),
      SANITIZE_OPTIONS,
    );
    const rendered = holder.firstElementChild;
    if (rendered) {
      node.replaceWith(rendered);
      done += 1;
    } else {
      // 渲染不出东西也要摘掉占位，否则骨架会永远留在页面上。
      node.remove();
    }
  }
  return done;
}

/**
 * Teach markdown-it the `[[wikilink]]` syntax.
 *
 * Emitted as an anchor carrying `data-wikilink` rather than a real `href`:
 * the target may not exist (a dangling link is recorded server-side but never
 * gets a placeholder node -- decision Q1), and only the reader store can
 * resolve a title to a visible node id. Click handling lives in the document
 * view, which has the tree to resolve against.
 *
 * Args:
 *   md: the markdown-it instance to extend.
 */
function wikilinkPlugin(md: MarkdownItInstance): void {
  // Passed as an inline arrow so contextual typing supplies StateInline;
  // importing that type by path is version-fragile and buys nothing here.
  md.inline.ruler.before("link", "wikilink", (state, silent) => {
    const src = state.src;
    const start = state.pos;
    if (src.charCodeAt(start) !== 0x5b /* [ */) return false;
    if (src.charCodeAt(start + 1) !== 0x5b) return false;
    const end = src.indexOf("]]", start + 2);
    if (end < 0) return false;
    const label = src.slice(start + 2, end).trim();
    if (!label) return false;
    if (!silent) {
      const token = state.push("wikilink", "", 0);
      token.content = label;
      token.markup = "[[" + label + "]]";
    }
    state.pos = end + 2;
    return true;
  });

  const renderWikilink: RendererRule = (tokens, idx) => {
    const label = md.utils.escapeHtml(tokens[idx].content);
    return `<a class="wikilink" data-wikilink="${label}" href="#">${label}</a>`;
  };
  md.renderer.rules.wikilink = renderWikilink;
}

/**
 * Teach markdown-it the `![[picture.png]]` embed syntax (1.2).
 *
 * Obsidian-style embeds reference a file in the same vault. The rule runs
 * BEFORE wikilink so the leading `!` is consumed here instead of leaking into
 * prose as a literal exclamation mark. The target may carry a display alias
 * (`![[图.png|说明]]`) or a size suffix (`![[图.png|300]]`) — only the file part
 * is kept; the rest is ignored for resolution.
 *
 * Emitted as an `<img>` with `data-embed` and NO usable src: only the renderer
 * component knows the current book's asset list, and it fills the real URL in
 * after sanitisation (same division of labour as wikilinks). A target that
 * resolves to nothing is marked missing there rather than silently dropped.
 *
 * Args:
 *   md: the markdown-it instance to extend.
 */
function embedPlugin(md: MarkdownItInstance): void {
  md.inline.ruler.before("wikilink", "embed", (state, silent) => {
    const src = state.src;
    const start = state.pos;
    if (src.charCodeAt(start) !== 0x21 /* ! */) return false;
    if (src.charCodeAt(start + 1) !== 0x5b /* [ */) return false;
    if (src.charCodeAt(start + 2) !== 0x5b) return false;
    const end = src.indexOf("]]", start + 3);
    if (end < 0) return false;
    const raw = src.slice(start + 3, end).trim();
    if (!raw) return false;
    if (!silent) {
      const token = state.push("embed", "", 0);
      token.content = raw.split("|")[0].trim();
      token.markup = "![[" + raw + "]]";
    }
    state.pos = end + 2;
    return true;
  });

  const renderEmbed: RendererRule = (tokens, idx) => {
    const target = md.utils.escapeHtml(tokens[idx].content);
    return `<img class="md-embed" data-embed="${target}" alt="${target}" loading="lazy" />`;
  };
  md.renderer.rules.embed = renderEmbed;
}

/** 互动模块：```flute-module 围栏里写「编号 标题」，渲染成占位，由 useNoteModules 换成组件。 */
export const MODULE_FENCE = "flute-module";

function modulePlugin(md: MarkdownItInstance): void {
  const fence = md.renderer.rules.fence;
  const rule: RendererRule = (tokens, idx, options, env, self) => {
    const token = tokens[idx]!;
    const m = token.info.trim() === MODULE_FENCE ? /^([0-9a-f-]{36})\s*(.*)/i.exec(token.content.trim()) : null;
    if (!m) return fence ? fence(tokens, idx, options, env, self) : self.renderToken(tokens, idx, options);
    return `<div class="note-module" data-note-module="${m[1]}" data-title="${escapeAttr(m[2] ?? "")}"></div>`;
  };
  md.renderer.rules.fence = rule;
}

const md: MarkdownItInstance = new MarkdownIt({
  // F7：语料里混有原始 HTML 表格（探测报告 §9 实测 7 个 `<table>` / 22 `<tr>` /
  // 131 `<td>`，全在 OCR 教材原文里）。`html: false` 会把它们当源码显示在页面上。
  //
  // 改为 true **不是**放宽安全：净化仍然由 DOMPurify 兜底（见 renderMarkdown），
  // 脚本、事件属性、危险协议一律被剥掉，并由测试钉住。这里放行的只是排版标签。
  // callout 的 details/summary 容器也依赖这条 —— 它们是本模块生成的 HTML。
  html: true,
  // `[[x]]` becomes <br>, and `-`/`"` get typographic quotes. Disabled:
  // these notes are maths-heavy and a literal `--` in prose must survive.
  breaks: false,
  linkify: true,
  typographer: false,
});
// wikilink first: embedPlugin inserts its rule BEFORE "wikilink", so that rule
// must already exist when the embed plugin registers.
md.use(wikilinkPlugin);
md.use(embedPlugin);
md.use(modulePlugin);
// F7 任务列表：语料有 15 处 `- [ ]`（报告 §2.9）。enabled 让复选框可点 ——
// 它是阅读清单而非判分题（F5 不触发），勾选状态不入库、刷新即复位。
md.use(taskLists, { enabled: true, label: true });

// External links must not silently navigate the reader away from a document,
// and a bare `target="_blank"` without `rel="noopener"` leaks `window.opener`.
const fallbackLinkOpen: RendererRule = (tokens, idx, options, _env, self) =>
  self.renderToken(tokens, idx, options);
const defaultLinkOpen: RendererRule = md.renderer.rules.link_open ?? fallbackLinkOpen;

const linkOpenRule: RendererRule = (tokens, idx, options, env, self) => {
  const token = tokens[idx];
  const hrefIndex = token.attrIndex("href");
  const hrefAttr = hrefIndex >= 0 ? token.attrs?.[hrefIndex]?.[1] : undefined;
  const href = hrefAttr === undefined ? "" : String(hrefAttr);
  if (/^https?:\/\//i.test(href)) {
    token.attrSet("target", "_blank");
    token.attrSet("rel", "noopener noreferrer");
    token.attrJoin("class", "external-link");
  }
  return defaultLinkOpen(tokens, idx, options, env, self);
};
md.renderer.rules.link_open = linkOpenRule;

// 1.2: every picture loads lazily — a textbook chapter can carry hundreds of
// images, and fetching them all at once would stall the first paint. The src
// itself is untouched here: relative references are resolved against the book's
// asset list by MarkdownRenderer after sanitisation.
const fallbackImage: RendererRule = (tokens, idx, options, _env, self) =>
  self.renderToken(tokens, idx, options);
const defaultImage: RendererRule = md.renderer.rules.image ?? fallbackImage;
md.renderer.rules.image = (tokens, idx, options, env, self) => {
  tokens[idx].attrSet("loading", "lazy");
  return defaultImage(tokens, idx, options, env, self);
};

/**
 * Render markdown source to sanitised HTML, cached by content digest.
 *
 * 渲染顺序（F6 钉死，顺序错了就会截断公式或误伤公式内的 Markdown 字符）：
 *
 * 1. **frontmatter 剥离** —— 元数据不进页面（F4）。
 * 2. **公式先抽出**占位化 —— 公式里的 `|`、`[[`、`_` 从此对 Markdown 不可见。
 * 3. **callout 整块解析** —— 剥掉 `> ` 前缀让内部表格/公式作为完整块进入解析。
 * 4. **markdown-it 跑 wikilink 与标签替换** —— 此时看到的是不透明占位符。
 * 5. **公式放回**（KaTeX 本地渲染，无 CDN）。
 * 6. **DOMPurify 净化** —— 放行 KaTeX/details 所需标签，仍剥脚本与事件属性。
 *
 * Args:
 *   body: markdown source.
 *   sha256: the server's `body_sha256`, used as the cache key. When absent
 *     (a locally edited draft) the body itself is not cached.
 *
 * Returns:
 *   string: HTML safe to bind with `v-html`.
 */
export function renderMarkdown(
  body: string,
  sha256?: string | null,
  options?: { lazyMath?: boolean },
): string {
  const lazy = options?.lazyMath === true;
  // 懒渲染与非懒渲染的产物不同，缓存键必须区分，否则先懒后全（或反之）会读到
  // 另一种形态的 HTML：占位永远不 hydrate，或全量产物被当成占位再处理一遍。
  const key = sha256 ? `${lazy ? "L:" : "E:"}${sha256}` : "";
  if (key) {
    const hit = cache.get(key);
    if (hit !== undefined) {
      // Re-insert to keep the Map in insertion order, so eviction below really
      // does drop the least-recently-used entry.
      cache.delete(key);
      cache.set(key, hit);
      return hit;
    }
  }

  // 行尾统一放在管线最前面，而不是各步各自处理：callout 的行匹配、行内公式的
  // 「不跨行」判据、markdown-it 的块切分都依赖 LF。语料是 CRLF，漏掉这一步会让
  // callout 整体不解析、公式尾部混进 \r。
  const normalised = (body || "").replace(/\r\n?/g, "\n");
  const withoutFrontmatter = stripFrontmatter(normalised);
  const { text, blocks } = extractMath(withoutFrontmatter);
  const withCallouts = transformCallouts(text);
  // 净化配置与 hydrateMath 共用 SANITIZE_OPTIONS：两条路径若各写一份，
  // 迟早出现「全量渲染放行、按需渲染剥掉」的偏差，公式会在滚动后突然变形。
  const html = DOMPurify.sanitize(
    restoreMath(md.render(withCallouts), blocks, lazy),
    SANITIZE_OPTIONS,
  );
  if (key) {
    cache.set(key, html);
    while (cache.size > CACHE_LIMIT) {
      const oldest = cache.keys().next();
      if (oldest.done) break;
      cache.delete(oldest.value);
    }
  }
  return html;
}

/**
 * Sanitise a server-produced search snippet (B9).
 *
 * Stricter than body rendering: a snippet is plain text with at most one
 * `<mark>` per hit, so everything else -- including attributes and links --
 * is stripped. This is the path most likely to carry attacker-influenced
 * content, since a snippet quotes whatever the search matched.
 *
 * Args:
 *   snippet: the escaped, `<mark>`-annotated excerpt from `/search`.
 *
 * Returns:
 *   string: HTML containing only text and `<mark>`.
 */
export function sanitizeSnippet(snippet: string): string {
  return DOMPurify.sanitize(snippet || "", {
    ALLOWED_TAGS: ["mark", "br"],
    ALLOWED_ATTR: [],
  });
}

/**
 * Discard the render cache, e.g. after signing out or switching accounts.
 *
 * Documents are licence-scoped, so a stale entry from a previous principal
 * would be a real leak; clearing on sign-out is cheaper than reasoning about
 * which entries are safe to keep.
 */
export function clearRenderCache(): void {
  cache.clear();
  // 公式缓存也要清：否则改了渲染规则后，测试会读到上一版规则的公式产物，
  // 断言看起来通过但测的是旧代码。
  mathCache.clear();
}
