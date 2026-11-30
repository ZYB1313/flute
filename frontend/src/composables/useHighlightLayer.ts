/**
 * 高亮渲染层：把画线锚点落成 DOM 里的 `<mark>`，并挂红点徽标（I1 / I3 / F6）。
 *
 * 为什么不用字符偏移或 Range 序列化
 * --------------------------------
 * I2 明令禁止字符位置与 DOM 坐标做锚点。但**渲染这一刻**必须知道「哪几个字
 * 要包起来」，所以本模块的做法是：每次注入都从当前 DOM 重新算一遍纯文本，
 * 用 :func:`resolveAnchor` 找到位置，再把归一化下标**映射回**文本节点。
 * 映射表是一次性的临时产物，用完即弃，绝不落库、绝不写进 DOM 属性。
 *
 * 这条设计直接满足门禁一：改字号、切深浅色只影响 CSS，纯文本与映射完全不变；
 * 刷新后重新注入走的也是同一条路径，所以结果必然一致。
 *
 * 归一化映射为什么必须逐字符建立
 * ----------------------------
 * 归一化会折叠空白、删零宽字符、收敛 LaTeX 写法，输出与输入**长度不等**。
 * 若只记一个「起始偏移」再按长度切片，遇到被折叠的空格就会切错位置，
 * 高亮包到隔壁的字上去。所以 :func:`normalizeWithMap` 为输出的每个字符
 * 记下它来自输入的哪个下标。
 *
 * 公式的处理
 * ---------
 * 走文本时整棵丢掉 KaTeX 的 MathML 子树（与 ``useAnchor.anchorPlainText``
 * 同口径），否则同一个公式会被数两遍。但**只是走文本时跳过**，不删除 DOM ——
 * 删了屏幕阅读器就没有公式可读了。
 */
import {
  CONTEXT_CHARS,
  buildAnchorFromText,
  normalizeAnchor,
  resolveAnchor,
} from "@/composables/useAnchor";
import type { AnchorParts } from "@/composables/useAnchor";
import { hydrateMath } from "@/composables/useMarkdown";
import type { HighlightItem } from "@/api/types";

/**
 * 不做划词高亮的区域（I3）。
 *
 * 折叠框内划词会与「点击展开」抢同一个手势：读者想展开却选中了文字，
 * 或者想划词却把框折叠了。答案类 callout 另走整段收藏（见
 * :func:`collectParagraphText`），那是 I3 明确开的例外。
 *
 * 同时用作 CSS 选择器与 `closest()` 参数，保证「禁止选中的区域」在样式与
 * 逻辑两侧永远一致。
 */
export const CALLOUT_NO_SELECT = ".callout";

/** 允许整段收藏的 callout 类型（I3：答案类）。 */
const FAVOURITE_CALLOUT_TYPES = new Set(["answer"]);

/** 走文本时整棵跳过的子树：KaTeX 给屏幕阅读器的那份与可视那份内容重复。 */
const SKIP_SELECTOR = ".katex-mathml, math, annotation, .hl-dot";

/** 块级元素：走文本时在它们之后补一个空格，避免相邻段落首尾粘成一个词。 */
const BLOCK_TAGS = new Set([
  "P",
  "DIV",
  "LI",
  "TR",
  "H1",
  "H2",
  "H3",
  "H4",
  "H5",
  "H6",
  "BLOCKQUOTE",
  "DETAILS",
  "SUMMARY",
  "PRE",
  "TABLE",
]);

/** 一段文本在「拼接后的原始文本」里的位置。`node` 为 null 表示合成的分隔空格。 */
interface Segment {
  node: Text | null;
  raw: string;
  rawStart: number;
  /**
   * 公式原子段（v1.7 需求2）：整棵 KaTeX / 懒渲染占位元素。
   *
   * 非 null 时该段不按文本节点切分，wrapRange 把整个元素包进**单个** mark——
   * KaTeX 可视输出是几十个嵌套 span（strut 空 span 无文本节点），逐节点包
   * 会让背景块高低错落留缝，正是「高亮割裂」的根因。
   */
  atomic?: HTMLElement;
}

/** 公式原子段占位文本缓存（tex+display → 可视文本），游离水合只做一次。 */
const pendingTextCache = new Map<string, string>();

/**
 * 取公式元素的可视文本（丢 MathML/annotation，与 useAnchor 同口径）。
 *
 * 懒渲染占位本身无文本：在游离容器里水合一次再取，保证「刚打开」与
 * 「滚过之后」算出同一个锚点（与 anchorPlainText 的占位补渲染同决策）。
 *
 * @param el KaTeX 根或 .math-pending 占位。
 * @returns 可视纯文本（未归一化）。
 */
function atomicText(el: HTMLElement): string {
  if (el.classList.contains("math-pending")) {
    const tex = el.getAttribute("data-tex") ?? "";
    const display = el.getAttribute("data-display") === "1";
    const key = `${display ? "D" : "I"}${tex}`;
    const cached = pendingTextCache.get(key);
    if (cached !== undefined) return cached;
    const holder = document.createElement("div");
    holder.append(el.cloneNode(true));
    hydrateMath(holder);
    const text = visibleTextOf(holder);
    holder.replaceChildren();
    pendingTextCache.set(key, text);
    return text;
  }
  return visibleTextOf(el);
}

/** 丢 MathML/annotation 后取可视文本（不改动传入元素，先克隆）。 */
function visibleTextOf(el: HTMLElement): string {
  const clone = el.cloneNode(true) as HTMLElement;
  clone.querySelectorAll(SKIP_SELECTOR).forEach((n) => n.remove());
  const text = clone.textContent ?? "";
  clone.replaceChildren();
  return text;
}

/** 归一化结果与逐字符回溯表。 */
interface NormalisedText {
  text: string;
  /** `map[i]` = 归一化后第 i 个字符来自原始文本的下标。 */
  map: number[];
}

/** LaTeX 等价写法收敛表，与 `normalizeAnchor` 保持一致。 */
const LATEX_REWRITES: [RegExp, string][] = [
  [/\\dfrac/g, "\\frac"],
  [/\\tfrac/g, "\\frac"],
  [/\\left|\\right/g, ""],
  [/\\[,;!:> ]/g, ""],
  [/\\qquad/g, " "],
  [/\\quad/g, " "],
];

/**
 * 归一化并建立逐字符回溯表。
 *
 * @param raw 原始拼接文本。
 * @returns 归一化文本与 `map`；`map.length === text.length`。
 */
function normalizeWithMap(raw: string): NormalisedText {
  // 第一步：LaTeX 序列替换，同步维护回溯表。
  let stage = raw;
  let stageMap = Array.from({ length: raw.length }, (_, i) => i);
  for (const [pattern, replacement] of LATEX_REWRITES) {
    let out = "";
    const outMap: number[] = [];
    let cursor = 0;
    stage.replace(pattern, (match: string, offset: number) => {
      out += stage.slice(cursor, offset);
      for (let i = cursor; i < offset; i += 1) outMap.push(stageMap[i]);
      for (let j = 0; j < replacement.length; j += 1) {
        // 替换后的字符映射到匹配串内的对应位置；长度变短时夹到末字符。
        // 公式源码的边界精度不影响划词——读者选中的是渲染后的可视字符，
        // 源码只出现在降级 fallback 里。
        outMap.push(stageMap[offset + Math.min(j, match.length - 1)]);
      }
      out += replacement;
      cursor = offset + match.length;
      return match;
    });
    out += stage.slice(cursor);
    for (let i = cursor; i < stage.length; i += 1) outMap.push(stageMap[i]);
    stage = out;
    stageMap = outMap;
  }

  // 第二步：逐字符处理零宽、Unicode 空格与空白折叠。
  let text = "";
  const map: number[] = [];
  let pendingSpace = false;
  for (let i = 0; i < stage.length; i += 1) {
    const ch = stage[i];
    if (/[\u200b-\u200d\ufeff]/.test(ch)) continue;
    const isSpace = /\s/.test(ch) || /[\u00a0\u2000-\u200a\u202f\u205f\u3000]/.test(ch);
    if (isSpace) {
      // 折叠：先记下「这里有过空白」，等遇到下一个非空白字符再落一个空格。
      // 这样首尾空白自然被丢弃，不需要额外 trim（trim 会让回溯表错位）。
      pendingSpace = text.length > 0;
      continue;
    }
    if (pendingSpace) {
      text += " ";
      map.push(stageMap[i]);
      pendingSpace = false;
    }
    text += ch;
    map.push(stageMap[i]);
  }
  return { text, map };
}

/**
 * 深度优先走 DOM，收集文本段并拼出原始文本。
 *
 * @param root 正文容器。
 * @returns 文本段列表与拼接后的原始文本。
 */
function walkText(root: HTMLElement): { segments: Segment[]; raw: string } {
  const segments: Segment[] = [];
  let raw = "";

  const push = (node: Text | null, value: string): void => {
    if (!value) return;
    segments.push({ node, raw: value, rawStart: raw.length });
    raw += value;
  };

  const visit = (node: Node): void => {
    if (node.nodeType === 3) {
      push(node as Text, (node as Text).data);
      return;
    }
    if (node.nodeType !== 1) return;
    const el = node as HTMLElement;
    if (el.matches?.(SKIP_SELECTOR)) return;
    // v1.7 需求2：公式整棵作为原子段，不下钻——逐字符收集 KaTeX 可视 span
    // 会让 wrapRange 逐节点包 mark，背景高低错落形成割裂。
    if (el.matches?.(".katex, .katex-html, .math-pending")) {
      const value = atomicText(el);
      if (value) segments.push({ node: null, raw: value, rawStart: raw.length, atomic: el });
      raw += value;
      return;
    }
    for (const child of Array.from(el.childNodes)) visit(child);
    if (BLOCK_TAGS.has(el.tagName)) push(null, " ");
  };

  for (const child of Array.from(root.childNodes)) visit(child);
  return { segments, raw };
}

/**
 * 把一段原始区间落成 `<mark>`。
 *
 * 倒序处理各文本段：先切靠后的，靠前的节点引用不受影响。
 *
 * @param segments 文本段列表。
 * @param rawStart 区间起点（原始文本下标）。
 * @param rawEnd 区间终点（不含）。
 * @param item 画线条目。
 * @returns 实际插入的 mark 元素。
 */
function wrapRange(
  segments: Segment[],
  rawStart: number,
  rawEnd: number,
  item: HighlightItem,
): HTMLElement[] {
  const marks: HTMLElement[] = [];
  const touched = segments
    .filter(
      (seg) =>
        (seg.node || seg.atomic) &&
        seg.rawStart < rawEnd &&
        seg.rawStart + seg.raw.length > rawStart,
    )
    .reverse();

  const newMark = (): HTMLElement => {
    const mark = document.createElement("mark");
    mark.className = "hl-mark";
    mark.setAttribute("data-highlight-id", item.id);
    mark.setAttribute("data-status", item.status);
    mark.setAttribute("data-color", item.color ?? "yellow");
    if (item.pending) mark.setAttribute("data-pending", "true");
    return mark;
  };

  for (const seg of touched) {
    // v1.7 需求2：公式原子段整包单个 mark（部分选中也整包，锚点语义不变），
    // 公式两侧文本 mark 与它靠统一色带 CSS 视觉连续。
    if (seg.atomic) {
      const el = seg.atomic;
      if (!el.parentNode) continue;
      const mark = newMark();
      el.parentNode.insertBefore(mark, el);
      mark.append(el);
      marks.push(mark);
      continue;
    }
    const node = seg.node as Text;
    const from = Math.max(0, rawStart - seg.rawStart);
    const to = Math.min(seg.raw.length, rawEnd - seg.rawStart);
    if (to <= from) continue;
    // v1.6 需求15：区间内的纯空白段（字符间空格/换行）也要包进 mark，
    // 否则相邻 mark 之间露出未着色的缝隙，不像真实荧光笔的连续画线。
    // 块级合成空格（node=null）不在 segments 的 node 里，天然跳过。

    // splitText 两次把目标片段单独摘出来，不动前后文字。
    const middle = from > 0 ? node.splitText(from) : node;
    if (to - from < middle.data.length) middle.splitText(to - from);

    const mark = newMark();
    middle.parentNode?.insertBefore(mark, middle);
    mark.append(middle);
    marks.push(mark);
  }
  return marks;
}

/**
 * 给带批注的高亮所在块级元素挂红点与条数徽标（I1）。
 *
 * 红点本身**不含文本**：它若带文字，下一轮走文本时就会把自己的字符算进正文，
 * 让锚点凭空多出一段不存在的内容。数字与预览全部走 data 属性 + CSS。
 *
 * @param root 正文容器。
 * @param items 本轮成功注入的画线。
 */
function attachDots(root: HTMLElement, items: HighlightItem[]): void {
  const byBlock = new Map<HTMLElement, HighlightItem[]>();
  for (const item of items) {
    if (!item.annotation) continue; // I5：无批注的收藏不产生红点
    const mark = root.querySelector(`mark[data-highlight-id="${CSS.escape(item.id)}"]`);
    if (!mark) continue;
    const block = (mark.parentElement?.closest("p, li, td, th, h1, h2, h3, h4, h5, h6, pre") ??
      mark.parentElement) as HTMLElement | null;
    if (!block) continue;
    const list = byBlock.get(block) ?? [];
    list.push(item);
    byBlock.set(block, list);
  }

  for (const [block, list] of byBlock) {
    const dot = document.createElement("span");
    dot.className = "hl-dot";
    dot.setAttribute("data-count", String(list.length));
    dot.setAttribute("data-highlight-ids", list.map((i) => i.id).join(","));
    dot.setAttribute("data-preview", list.map((i) => i.annotation ?? "").join("\n———\n"));
    dot.setAttribute("role", "button");
    dot.setAttribute("tabindex", "0");
    dot.setAttribute("aria-label", `${list.length} 条批注，回车定位`);
    block.insertBefore(dot, block.firstChild);
  }
}

/**
 * 清除本模块注入的一切（高亮与红点），把正文恢复成渲染后的原样。
 *
 * 解包而不是重渲染整篇：重渲染会把读者已展开的 callout 折回去、把懒渲染的
 * 公式打回骨架态，滚动位置也会跳。
 *
 * @param root 正文容器。
 */
export function clearHighlights(root: HTMLElement): void {
  root.querySelectorAll(".hl-dot").forEach((dot) => dot.remove());
  root.querySelectorAll("mark[data-highlight-id]").forEach((mark) => {
    const parent = mark.parentNode;
    if (!parent) return;
    while (mark.firstChild) parent.insertBefore(mark.firstChild, mark);
    parent.removeChild(mark);
    // 解包会把一个文本节点拆成三个相邻文本节点，合并回去，
    // 否则下一次 splitText 的偏移口径与本次不同，重复注入结果就不一致了。
    (parent as Element).normalize?.();
  });
}

/**
 * 把一批画线注入正文，返回每条的回找状态（I2）。
 *
 * 每条独立重算文本映射：上一条注入后 DOM 结构变了，旧的文本节点引用已失效。
 * 纯文本内容不变，所以判定结果与注入顺序无关。
 *
 * @param root 正文容器。
 * @param items 该文档上的画线。
 * @returns `{highlight_id: "active" | "mismatch"}`。
 */
export function applyHighlights(
  root: HTMLElement,
  items: HighlightItem[],
): Map<string, "active" | "mismatch"> {
  clearHighlights(root);
  const result = new Map<string, "active" | "mismatch">();
  const injected: HighlightItem[] = [];

  for (const item of items) {
    const { segments, raw } = walkText(root);
    const { text, map } = normalizeWithMap(raw);
    const hit = resolveAnchor(item.anchor_text, text, {
      contextBefore: item.context_before,
      contextAfter: item.context_after,
    });
    result.set(item.id, hit.status);
    if (hit.status !== "active" || hit.index < 0) continue;

    const endNorm = hit.index + normalizeAnchor(item.anchor_text).length;
    const rawStart = map[hit.index];
    const rawEnd = map[Math.min(endNorm, map.length) - 1] + 1;
    if (rawStart === undefined || rawEnd === undefined || rawEnd <= rawStart) continue;

    if (wrapRange(segments, rawStart, rawEnd, item).length > 0) injected.push(item);
  }

  attachDots(root, injected);
  return result;
}

/**
 * 判断节点是否落在禁止划词的区域内（I3）。
 *
 * @param node 任意节点。
 * @returns 在 callout 内返回 true。
 */
export function isInsideCallout(node: Node | null): boolean {
  if (!node) return false;
  const el = node.nodeType === 1 ? (node as HTMLElement) : node.parentElement;
  return Boolean(el?.closest?.(CALLOUT_NO_SELECT));
}

/**
 * 取当前选区的锚点四要素（I1 / I3）。
 *
 * 三种情况返回 null：空选区、选区不在正文容器内、选区落在 callout 内。
 * 最后一条是 I3 的硬要求 —— 折叠框内划词会与展开点击抢手势。
 *
 * @param root 正文容器。
 * @returns 锚点四要素，或 null。
 */
export function selectionAnchor(root: HTMLElement): AnchorParts | null {
  const selection = window.getSelection();
  if (!selection || selection.rangeCount === 0 || selection.isCollapsed) return null;
  const range = selection.getRangeAt(0);
  if (!root.contains(range.startContainer) || !root.contains(range.endContainer)) return null;
  if (isInsideCallout(range.startContainer) || isInsideCallout(range.endContainer)) return null;

  const { segments, raw } = walkText(root);
  const start = offsetOf(segments, range.startContainer, range.startOffset);
  const end = offsetOf(segments, range.endContainer, range.endOffset);
  if (start === null || end === null || end <= start) return null;
  return buildAnchorFromText(raw, start, end);
}

/**
 * 把 DOM 位置换算成拼接文本里的下标。
 *
 * @param segments 文本段列表。
 * @param container Range 的容器节点。
 * @param offset Range 在容器内的偏移。
 * @returns 原始文本下标，或 null（容器不在收集范围内）。
 */
function offsetOf(segments: Segment[], container: Node, offset: number): number | null {
  if (container.nodeType === 3) {
    const seg = segments.find((s) => s.node === container);
    if (seg) return seg.rawStart + Math.min(offset, seg.raw.length);
    // v1.7 需求2：选区端点落在公式内部文本节点时，吸附到原子段边界
    // （部分选中公式按整公式计，与 wrapRange 整包语义一致）。
    const owner = segments.find((s) => s.atomic?.contains(container));
    return owner ? owner.rawStart : null;
  }
  // 元素容器：offset 是子节点序号，换算成该子节点在拼接文本里的起点。
  const el = container as HTMLElement;
  const self = segments.find((s) => s.atomic === el);
  if (self) return self.rawStart;
  const child = el.childNodes[offset];
  if (child) {
    const seg = segments.find(
      (s) => s.node === child || s.node?.parentElement === child || s.atomic === child,
    );
    if (seg) return seg.rawStart;
    const inner = segments.find((s) => s.atomic?.contains(child));
    if (inner) return inner.rawStart;
  }
  const last = segments.filter((s) => s.node && el.contains(s.node)).pop();
  return last ? last.rawStart + last.raw.length : null;
}

/**
 * 答案类 callout 的整段收藏（I3 例外 / I5）。
 *
 * 只有 `data-callout-type="answer"` 允许：答案框里的内容本就是给读者对照的，
 * 整段收藏是自然需求；提示框与摘要框不给这个入口，避免与展开手势冲突。
 *
 * @param block callout 内的块级元素。
 * @returns 该段纯文本；不在答案框内则返回 null。
 */
export function collectParagraphText(block: HTMLElement): string | null {
  const callout = block.closest(CALLOUT_NO_SELECT) as HTMLElement | null;
  if (!callout) return null;
  const type = (callout.getAttribute("data-callout-type") ?? "").toLowerCase();
  if (!FAVOURITE_CALLOUT_TYPES.has(type)) return null;
  const { raw } = walkText(block);
  const text = normalizeAnchor(raw);
  return text || null;
}

/**
 * 滚动定位到某条画线并闪烁 2 秒（I1）。
 *
 * 时长写死 2000ms 而不是「一会儿」：总纲点名 2 秒，测试按 1999/2001 两个
 * 边界断言。用 class 而不是内联样式做闪烁，这样深浅色主题各有一套配色，
 * 且不会在 DOM 上留下与几何相关的属性（I2 禁止坐标锚点）。
 *
 * 目标不存在时静默返回：失配条目在画线栏里仍可点击，点了不该抛异常。
 *
 * @param root 正文容器。
 * @param highlightId 目标画线 id。
 */
export function flashHighlight(root: HTMLElement, highlightId: string): void {
  const marks = root.querySelectorAll<HTMLElement>(
    `mark[data-highlight-id="${CSS.escape(highlightId)}"]`,
  );
  if (marks.length === 0) return;

  marks[0].scrollIntoView({ behavior: "smooth", block: "center" });
  marks.forEach((mark) => {
    mark.classList.remove("hl-flash");
    // 强制重排后再加，连续点同一条时动画能重新播而不是「已经在闪所以不动」。
    void mark.offsetWidth;
    mark.classList.add("hl-flash");
    window.setTimeout(() => mark.classList.remove("hl-flash"), FLASH_MS);
  });
}

/** I1 规定的闪烁时长。 */
const FLASH_MS = 2000;

export { CONTEXT_CHARS };