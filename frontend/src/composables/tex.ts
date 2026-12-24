/**
 * 全站唯一的公式渲染入口：KaTeX + 化学式（\ce、\pu）+ 化学结构式（\chemfig）。
 *
 * 组件不要直接 import katex：少加载 mhchem 就会把 \ce{…} 显示成红色源码，
 * 而 \chemfig 是 KaTeX 永远不支持的命令，要由 chemfig.ts 画成 SVG。
 */
import katex, { type KatexOptions } from "katex";
import "katex/contrib/mhchem";

import { renderChemfig } from "@/composables/chemfig";

export { katex };

/** 式子里是否有化学结构式。 */
export function hasChemfig(tex: string): boolean {
  return /\\chemfig\s*(?:\[[^\]]*\]\s*)*\{/.test(tex);
}

interface Piece {
  tex: string;
  structure: boolean;
}

/** 切出每个 \chemfig{…}；花括号配不上时返回 null。 */
function splitStructures(tex: string): Piece[] | null {
  const pieces: Piece[] = [];
  let rest = tex;
  for (;;) {
    const m = /\\chemfig\s*(?:\[[^\]]*\]\s*)*\{/.exec(rest);
    if (!m) break;
    let depth = 1;
    let end = m.index + m[0].length;
    while (end < rest.length && depth > 0) {
      if (rest[end] === "\\") end += 1;
      else if (rest[end] === "{") depth += 1;
      else if (rest[end] === "}") depth -= 1;
      end += 1;
    }
    if (depth > 0) return null;
    pieces.push({ tex: rest.slice(0, m.index), structure: false });
    pieces.push({ tex: rest.slice(m.index + m[0].length, end - 1), structure: true });
    rest = rest.slice(end);
  }
  pieces.push({ tex: rest, structure: false });
  return pieces;
}

const esc = (s: string): string =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

/**
 * 渲染一个式子。签名与 katex.renderToString 相同，含结构式时把 SVG 与公式片段排在一行。
 *
 * 结构式画不出来时显示源码，不抛错也不显示错误的结构。
 */
export function renderTex(tex: string, options: KatexOptions = {}): string {
  if (!hasChemfig(tex)) return katex.renderToString(tex, options);
  const pieces = splitStructures(tex);
  // 结构式嵌在分数、矩阵里时片段不能单独渲染，整体显示源码。
  const parts = pieces?.map((piece) => {
    if (piece.structure) return renderChemfig(piece.tex) ?? `<code class="math-fallback">${esc(piece.tex)}</code>`;
    if (!piece.tex.trim()) return "";
    try {
      return katex.renderToString(piece.tex, { ...options, displayMode: false, throwOnError: true });
    } catch {
      return null;
    }
  });
  const body =
    !parts || parts.includes(null) ? `<code class="math-fallback">${esc(tex)}</code>` : parts.join("");
  return `<span class="chem-line${options.displayMode ? " chem-line--display" : ""}">${body}</span>`;
}
