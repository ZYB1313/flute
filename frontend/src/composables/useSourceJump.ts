/** 从「出处」跳到笔记，并在正文里找到那一段闪一下。 */
import type { Router } from "vue-router";

import type { AiSource } from "@/utils/sources";

/** 摘录放在浏览历史状态里，不进网址：它是书里的原文。 */
export function openSource(router: Router, slug: string, source: AiSource): void {
  void router.push({ name: "doc", params: { slug, nodeId: source.node_id }, state: { quote: source.quote } });
}

export function pendingQuote(): string {
  const quote: unknown = (window.history.state as { quote?: unknown } | null)?.quote;
  return typeof quote === "string" ? quote : "";
}

const plain = (text: string): string => text.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");

function grams(text: string): Set<string> {
  const clean = plain(text);
  const out = new Set<string>();
  for (let i = 0; i + 4 <= clean.length; i += 1) out.add(clean.slice(i, i + 4));
  return out;
}

/**
 * 摘录来自 Markdown 源码，页面上是渲染后的文字，逐字对不上；按共有的四字片段
 * 找最像的那一段。太不像就不跳，免得把人带到无关的地方。
 */
export function findQuote(root: HTMLElement, quote: string): HTMLElement | null {
  const wanted = grams(quote);
  if (wanted.size === 0) return null;
  let best: HTMLElement | null = null;
  let bestScore = Math.min(3, wanted.size) - 0.5;
  for (const el of root.querySelectorAll<HTMLElement>("p, li, td, blockquote, h1, h2, h3, h4, pre")) {
    const own = grams(el.textContent ?? "");
    let shared = 0;
    for (const g of own) if (wanted.has(g)) shared += 1;
    // 外层列表包含内层文字，同分取更小的那块。
    const score = shared - own.size / 1000;
    if (score > bestScore) [best, bestScore] = [el, score];
  }
  return best;
}

export function flashQuote(root: HTMLElement, quote: string): boolean {
  const el = findQuote(root, quote);
  if (!el) return false;
  for (let p: Element | null = el; p && p !== root; p = p.parentElement) {
    if (p instanceof HTMLDetailsElement) p.open = true;
  }
  el.scrollIntoView({ block: "center" });
  el.classList.add("source-flash");
  window.setTimeout(() => el.classList.remove("source-flash"), 2600);
  return true;
}
