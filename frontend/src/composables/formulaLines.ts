/**
 * 一个作答框里写了多个式子时怎么分开。约定：**一行一个式子**，判分时逐个判定。
 */
import { parseFormulaTree } from "@/composables/formulaTree";

/**
 * 把框里的内容拆成单个式子；不是「多行、且每行都是完整式子」时原样返回一项。
 *
 * 带中文的多行文字是思路而不是式子，换行写的 \begin…\end 是一个整体，都不拆。
 */
export function formulaLines(text: string): string[] {
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const separate =
    lines.length > 1 && lines.every((l) => !/[㐀-鿿]/.test(l) && !/\\(?:begin|end)\b/.test(l) && parseFormulaTree(l));
  return separate ? lines : [text.trim()];
}

/** 识别结果若整体是一个多行对齐环境，返回各行；分段函数、矩阵不算。 */
export function formulaRows(latex: string): string[] {
  const m = /^\\begin\s*\{(aligned|align\*?|gathered|gather\*?|split|eqnarray\*?|array)\}(?:\s*\{[^{}]*\})?([\s\S]*)\\end\s*\{\1\}$/.exec(
    latex.trim(),
  );
  if (!m) return [];
  const rows: string[] = [];
  let current = "";
  let depth = 0;
  for (const token of m[2]!.match(/\\begin\b|\\end\b|\\\\(?:\[[^\]]*\])?|\\.|[\s\S]/g) ?? []) {
    if (token === "{" || token === "\\begin") depth += 1;
    if (token === "}" || token === "\\end") depth -= 1;
    if (depth === 0 && token.startsWith("\\\\")) {
      rows.push(current);
      current = "";
    } else if (!(depth === 0 && token === "&")) current += token;
  }
  rows.push(current);
  const clean = rows.map((r) => r.replace(/^\s*\{\s*\}/, "").trim()).filter(Boolean);
  // 有一行单独不成立（例如用竖线拼出来的结构式），说明它本来就是一个整体。
  return clean.length > 1 && clean.every((r) => parseFormulaTree(r) && /[=<>]|\\(?:leq?|geq?|neq?|approx|to|Rightarrow|ce)\b/.test(r)) ? clean : [];
}
