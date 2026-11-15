// @vitest-environment jsdom
/**
 * F6 门禁：LaTeX 写法归一化后仍能回找（真实语料）。
 *
 * 独立成文件的原因见 vault-anchor.spec.ts 的说明：同文件内多项共享 jsdom
 * document，真实语料的 DOM 簿记跨项叠加会打爆默认堆。
 *
 * 这一项验的是「等价改写不该让锚点失配」：`\frac`→`\dfrac`、去掉 `\,` 间距，
 * 公式的**可视文本**不变，所以读者先前画的线必须还能回找。
 */

import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

import { anchorPlainText, normalizeAnchor, resolveAnchor } from "@/composables/useAnchor";
import { stripFrontmatter } from "@/composables/useFrontmatter";
import { renderMarkdown } from "@/composables/useMarkdown";

import { LONG, available, files } from "./_vaultFixture";

describe.skipIf(!available)("F6 LaTeX 写法归一化后仍能回找", () => {
  it("\\dfrac 与间距差异不影响锚点命中", () => {
    // 用真实语料里的公式段落，做等价改写后回找，验证归一化不是只对样例有效。
    const candidates: string[] = [];
    for (const file of files) {
      const body = stripFrontmatter(readFileSync(file, "utf8"));
      for (const para of body.split(/\n\s*\n/)) {
        // 排除 \left…\right 伸缩定界符：改写 \frac→\dfrac 会改变公式高度，
        // KaTeX 随之选出不同尺寸的大括号字形（⎩⎨⎧ vs {），可视文本**真的**变了。
        // 那不是归一化能力不足，而是内容确实不同，锚点报 mismatch 才是诚实的。
        if (
          para.includes("\\frac") &&
          para.length < 400 &&
          !para.includes(">") &&
          !/\\left|\\right/.test(para)
        ) {
          candidates.push(para);
        }
        if (candidates.length >= 30) break;
      }
      if (candidates.length >= 30) break;
    }

    let checked = 0;
    let ok = 0;
    for (const para of candidates) {
      const original = normalizeAnchor(anchorPlainText(renderMarkdown(para)));
      const rewritten = para.replace(/\\frac/g, "\\dfrac").replace(/\\,/g, "");
      const haystack = normalizeAnchor(anchorPlainText(renderMarkdown(rewritten)));
      if (!original) continue;
      checked += 1;
      if (resolveAnchor(original, haystack).status === "active") ok += 1;
    }
    console.log(`ANCHOR_NORMALISED checked=${checked} ok=${ok}`);
    expect(checked).toBeGreaterThan(5);
    expect(ok).toBe(checked);
  }, LONG);
});
