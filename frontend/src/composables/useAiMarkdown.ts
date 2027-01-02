/**
 * AI 回复文本的 markdown/数学渲染（v1.7 需求4）。
 *
 * 问答/费曼/命题的回复 previously 是纯文本插值，`$M_1$`、`\[…\]`、`**加粗**`
 * 原样显示。这里复用阅读器同一条 renderMarkdown 管线（KaTeX + DOMPurify +
 * 公式缓存），保证 AI 文本与正文的公式形态一致。
 *
 * 流式节流：delta 每帧累加会触发组件更新，若每帧全量重解析长回复会卡。
 * 用 ~100ms trailing 节流合并重渲染；文本不再变化（done/重试清空）时立即
 * flush，保证终态完整。内容缓存让「文本没变」的更新零成本。
 */
import { onBeforeUnmount, ref, watch, type Ref } from "vue";

import { renderMarkdown } from "@/composables/useMarkdown";

/** 整段 AI 回复被包成代码块时认得出来的语言标记（这些写的都是正文，不是程序）。 */
const PROSE_FENCE = /^(?:markdown|md|text|txt|plain|latex|tex|math)?$/i;
const LIST_ITEM = /^\s*(?:[-*+]|\d+[.)])\s/;

/**
 * v4.9.0：AI 回复在交给 Markdown 之前先整理一下，免得正文被当成代码显示。
 *
 * * 模型常把整段回答包进 ```markdown … ```（流式时结尾的围栏还没到）：拆掉外层围栏。
 * * 整段统一缩进，或段落前面多了 4 个空格：Markdown 会把它当代码块；去掉这种缩进
 *   （列表项下面的续行缩进保留）。
 * 真正的代码块（```python 之类）原样保留。
 */
export function tidyAiText(text: string): string {
  let body = (text || "").replace(/\r\n?/g, "\n");
  const open = /^\s*(```|~~~)\s*([\w-]*)\s*\n/.exec(body);
  if (open && PROSE_FENCE.test(open[2] ?? "")) {
    const rest = body.slice(open[0].length);
    const close = rest.lastIndexOf(open[1]!);
    const inner = close === -1 ? rest : rest.slice(0, close);
    const after = close === -1 ? "" : rest.slice(close + open[1]!.length);
    // 只有围栏后面没有别的正文时才是「整段被包起来」。
    if (!after.trim() || close === -1) {
      // 包在 ```latex 里的纯公式：按行间公式排，而不是露出反斜杠。
      const mathOnly = /^(?:latex|tex|math)$/i.test(open[2] ?? "") && !/[$\u4e00-\u9fff]|\\\(|\\\[/.test(inner);
      body = mathOnly && inner.trim() ? `$$\n${inner.trim()}\n$$` : inner;
    }
  }
  const lines = body.split("\n").map((l) => l.replace(/^\t+/, (m) => "    ".repeat(m.length)));
  const indents = lines.filter((l) => l.trim()).map((l) => /^ */.exec(l)![0].length);
  const common = indents.length ? Math.min(...indents) : 0;
  let inFence = false;
  let prev = "";
  const out = lines.map((raw) => {
    let line = raw.slice(Math.min(common, /^ */.exec(raw)![0].length));
    if (/^\s*(```|~~~)/.test(line)) {
      inFence = !inFence;
      prev = line;
      return line;
    }
    if (!inFence && line.trim() && /^ {4,}/.test(line)) {
      const continuation = prev.trim() !== "" && (LIST_ITEM.test(prev) || /^\s+\S/.test(prev));
      if (!continuation) line = line.trimStart();
    }
    if (line.trim()) prev = line;
    return line;
  });
  return out.join("\n");
}

/** 流式重渲染节流间隔（ms）。 */
const THROTTLE_MS = 100;

/**
 * 把响应式文本渲染成净化后的 HTML。
 *
 * @param source 文本 ref（store 的累加缓冲）。
 * @returns html ref，可直接 v-html（已 DOMPurify）。
 */
export function useAiMarkdown(source: Ref<string>): Ref<string> {
  const html = ref(renderMarkdown(tidyAiText(source.value || "")));
  let last = source.value;
  let timer: number | null = null;

  const flush = (): void => {
    timer = null;
    const text = source.value;
    if (text === last) return;
    last = text;
    html.value = renderMarkdown(tidyAiText(text || ""));
  };

  watch(source, () => {
    if (timer !== null) return; // 已有待执行的 trailing flush
    timer = window.setTimeout(flush, THROTTLE_MS);
  });

  onBeforeUnmount(() => {
    if (timer !== null) window.clearTimeout(timer);
    timer = null;
  });

  return html;
}

/**
 * 非流式短文本（题干/选项/讲解）的直接渲染：内容相同直接命中缓存。
 *
 * @param text markdown 文本。
 * @returns 净化后的 HTML。
 */
export function renderAiText(text: string): string {
  return renderMarkdown(tidyAiText(text || ""));
}
