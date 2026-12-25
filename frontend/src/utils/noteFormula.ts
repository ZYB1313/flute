/** 笔记正文里的公式：找到光标所在的那个，和把写好的式子放回去。 */
import { wrapBareCjkForLatex } from "@/composables/formulaLang";
import { formulaLines } from "@/composables/formulaLines";

export interface FormulaSpot {
  from: number;
  to: number;
  tex: string;
  block: boolean;
}

const MATH = /```[\s\S]*?(?:```|$)|`[^`\n]*`|\$\$([\s\S]+?)\$\$|\$([^$\n]+?)\$/g;

/** 光标在公式里面时返回那个公式；代码里的不算。 */
export function formulaAt(body: string, caret: number): FormulaSpot | null {
  for (const m of body.matchAll(MATH)) {
    const to = m.index + m[0].length;
    if (m.index >= caret) return null;
    const tex = m[1] ?? m[2];
    if (caret < to) return tex ? { from: m.index, to, tex: tex.trim(), block: m[1] !== undefined } : null;
  }
  return null;
}

/** 式子变成 Markdown；单独成行时补足前后的空行。一次写了几个就各成一个。 */
export function formulaMarkdown(tex: string, block: boolean, before = "", after = ""): string {
  const items = formulaLines(tex).map((t) => wrapBareCjkForLatex(t).trim());
  if (!block) return items.map((t) => `$${t.replace(/\s*\n\s*/g, " ")}$`).join(" ");
  const head = !before.trim() || /\n[ \t]*\n[ \t]*$/.test(before) ? "" : before.endsWith("\n") ? "\n" : "\n\n";
  const tail = /^[ \t]*\n[ \t]*\n/.test(after) ? "" : after.startsWith("\n") ? "\n" : "\n\n";
  return `${head}${items.map((t) => `$$\n${t}\n$$`).join("\n\n")}${tail}`;
}
