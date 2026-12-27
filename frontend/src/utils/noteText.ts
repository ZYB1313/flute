/** 笔记源码的纯文本操作。 */
import type { LinkTarget } from "@/api/notes";
import { MODULE_FENCE } from "@/composables/useMarkdown";

/** 把一段内容插到选中内容所在段落之后；找不到那段就放到文末。 */
export function insertAfter(body: string, anchor: string, addition: string): string {
  const block = addition.trim();
  const at = anchor.trim() ? body.indexOf(anchor.trim()) : -1;
  if (at < 0) return `${body.trimEnd()}${body.trim() ? "\n\n" : ""}${block}\n`;
  const end = at + anchor.trim().length;
  const stop = body.indexOf("\n\n", end);
  const cut = stop < 0 ? body.length : stop;
  const rest = body.slice(cut).trim();
  return `${body.slice(0, cut).trimEnd()}\n\n${block}\n${rest ? `\n${body.slice(cut).replace(/^\n+/, "")}` : ""}`;
}

const HEADING = "## 相关笔记";

/** 代码块、公式和已有链接里的文字不能改成链接。 */
const PROTECTED = /```[\s\S]*?(?:```|$)|`[^`\n]*`|\$\$[\s\S]*?\$\$|\$[^$\n]+\$|!?\[\[[^\]]*\]\]|!?\[[^\]\n]*\]\([^)\n]*\)|^#{1,6} .*$/gm;

/**
 * 一键关联：正文里已经提到对方标题，就把第一次提到的地方变成链接；
 * 没提到就记进文末的「相关笔记」。
 */
export function addLink(body: string, target: Pick<LinkTarget, "title" | "markup">): string {
  if (body.includes(target.markup)) return body;
  const spans = [...body.matchAll(PROTECTED)].map((m) => [m.index, m.index + m[0].length] as const);
  const length = target.title.length;
  for (let at = body.indexOf(target.title); at >= 0 && length > 1; at = body.indexOf(target.title, at + 1)) {
    if (spans.some(([from, to]) => at < to && at + length > from)) continue;
    return body.slice(0, at) + target.markup + body.slice(at + length);
  }
  const line = `- ${target.markup}`;
  const lines = body.split("\n");
  const head = lines.findIndex((l) => l.trim() === HEADING);
  if (head < 0) return `${body.trimEnd()}${body.trim() ? "\n\n" : ""}${HEADING}\n\n${line}\n`;
  let end = head + 1;
  while (end < lines.length && !/^#{1,2} /.test(lines[end]!)) end += 1;
  while (end > head + 1 && !lines[end - 1]!.trim()) end -= 1;
  if (end === head + 1) lines.splice(end, 0, "", line);
  else lines.splice(end, 0, line);
  return lines.join("\n");
}

export function moduleBlock(id: string, title: string): string {
  return `\`\`\`${MODULE_FENCE}\n${id} ${title.replace(/\s+/g, " ").trim()}\n\`\`\``;
}

/**
 * 页面上选中的内容还原成可用的文字：公式取回 LaTeX 源码，
 * 否则复制出来的是散开的一个个符号。
 */
export function selectedText(root: HTMLElement): string {
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed || selection.rangeCount === 0) return "";
  const range = selection.getRangeAt(0);
  if (!root.contains(range.commonAncestorContainer)) return "";
  const holder = document.createElement("div");
  holder.append(range.cloneContents());
  // 选区整个落在一个公式里面。
  const outer = (range.commonAncestorContainer instanceof Element
    ? range.commonAncestorContainer
    : range.commonAncestorContainer.parentElement)?.closest('.katex[role="math"]');
  if (outer) return `$${outer.getAttribute("aria-label") ?? ""}$`;
  for (const el of holder.querySelectorAll('[role="math"]')) {
    el.replaceWith(`$${el.getAttribute("aria-label") ?? el.textContent ?? ""}$`);
  }
  for (const el of holder.querySelectorAll("p, li, h1, h2, h3, h4, tr, blockquote")) el.append("\n");
  return (holder.textContent ?? "").replace(/\n{3,}/g, "\n\n").trim();
}

/** 是不是「我的笔记」这本书。笔记不允许导出，导出入口据此隐藏。 */
export const isNotesSlug = (slug: string | null | undefined): boolean => /^notes-[0-9a-f]{32}$/.test(slug ?? "");

/** 「今天 14:05」「3月2日 09:10」；隔年的带上年份。 */
export function whenText(iso: string | null, now = new Date()): string {
  if (!iso) return "";
  const at = new Date(iso);
  const time = at.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
  if (at.toDateString() === now.toDateString()) return `今天 ${time}`;
  const year = at.getFullYear() === now.getFullYear() ? "" : `${at.getFullYear()}年`;
  return `${year}${at.getMonth() + 1}月${at.getDate()}日 ${time}`;
}

/** 回车后下一行该接什么：列表符号；空串表示这一项是空的、该结束列表；null 表示不在列表里。 */
export function nextListPrefix(line: string): string | null {
  const hit = /^(\s*)(?:([-*+]|>)|(\d{1,3})\.) (\[[ xX]\] )?(.*)$/.exec(line);
  if (!hit) return null;
  const [, indent, bullet, number, box, rest] = hit;
  if (!rest!.trim()) return "";
  return `${indent}${bullet ?? `${Number(number) + 1}.`} ${box ? "[ ] " : ""}`;
}
