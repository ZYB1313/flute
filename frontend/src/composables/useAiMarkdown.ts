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

/** 流式重渲染节流间隔（ms）。 */
const THROTTLE_MS = 100;

/**
 * 把响应式文本渲染成净化后的 HTML。
 *
 * @param source 文本 ref（store 的累加缓冲）。
 * @returns html ref，可直接 v-html（已 DOMPurify）。
 */
export function useAiMarkdown(source: Ref<string>): Ref<string> {
  const html = ref(renderMarkdown(source.value || ""));
  let last = source.value;
  let timer: number | null = null;

  const flush = (): void => {
    timer = null;
    const text = source.value;
    if (text === last) return;
    last = text;
    html.value = renderMarkdown(text || "");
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
  return renderMarkdown(text || "");
}
