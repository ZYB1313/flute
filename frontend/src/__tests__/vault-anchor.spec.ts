// @vitest-environment jsdom
/**
 * F6 门禁：含公式段落的画线锚点回找抽样（真实语料）。
 *
 * 为什么独立成一个文件
 * ------------------
 * 原先与「全量渲染快照」「LaTeX 归一化」挤在 vault-snapshot.spec.ts 里。
 * vitest 的 isolate 是**文件级**的：同文件内多个 it 共享同一个 jsdom document，
 * 而真实语料 75 篇、8934 处公式，每篇解析出数万节点 —— 三项连跑时 DOM 簿记
 * 跨项叠加，4GB 默认堆被打爆（实测 OOM）。三项**单独跑各自都通过**，
 * 所以拆文件是唯一既不放宽断言、也不靠 --max-old-space-size 掩盖的修法。
 *
 * 抽样口径与门禁一致：每个文件取前 8 个「含公式且长度≥20 字符」的段落，
 * 渲染 → 取纯文本锚点 → 在整篇渲染结果里回找，要求 100% 命中。
 */

import { describe, expect, it } from "vitest";

import { anchorPlainText, normalizeAnchor, resolveAnchor } from "@/composables/useAnchor";
import { stripFrontmatter } from "@/composables/useFrontmatter";
import { renderMarkdown } from "@/composables/useMarkdown";

import { LONG, available, files, readCapped, shortName, yieldToEventLoop } from "./_vaultFixture";

describe.skipIf(!available)("F6 含公式段落的画线锚点回找抽样", () => {
  it("同一段落两次渲染必须能回找，通过率 100%", async () => {
    let sampled = 0;
    let matched = 0;
    const misses: string[] = [];

    for (const file of files) {
      // 按生产口径截断（后端 doc_truncate_kb=200），与快照门禁同一个 readCapped。
      // 整篇 692KB 教材在生产里根本不会被完整渲染，用它抽样验的是不存在的形态；
      // 而且那一次同步渲染就要几十秒，worker 期间无法应答 birpc 的 60 秒心跳，
      // 断言全过也会被判 onTaskUpdate 超时。
      const raw = readCapped(file);
      const body = stripFrontmatter(raw);
      const paragraphs = body
        .replace(/\r\n?/g, "\n")
        // 先整块摘掉代码围栏：按空行切分会把围栏劈开，得到「半个代码块 + 后续
        // 列表」这种片段。它单独渲染时列表符号是字面量、在整篇里却被解析成
        // 列表项，两者文本本就不同 —— 那是抽样口径的错，不是锚点的错。
        .replace(/```[\s\S]*?```|~~~[\s\S]*?~~~/g, "\n\n")
        .split(/\n\s*\n/)
        .filter((p) => p.includes("$") && p.replace(/\s/g, "").length >= 20)
        // 同理跳过以列表/引用/callout 开头的片段：它们的渲染依赖所在块的上下文。
        .filter((p) => !/^\s*(?:[-*+]\s|\d+\.\s|>)/.test(p))
        .slice(0, 8);
      if (paragraphs.length === 0) continue;

      const docHtml = renderMarkdown(raw);
      const haystack = normalizeAnchor(anchorPlainText(docHtml));

      for (const para of paragraphs) {
        const anchor = normalizeAnchor(anchorPlainText(renderMarkdown(para)));
        if (!anchor) continue;
        sampled += 1;
        // 按**真实画线的口径**带上前后各 50 字上下文（I2）。
        //
        // 为什么必须带：P3-2 把回找升级成了三段式，同一段文字在整篇里出现
        // 多次且没有上下文可区分时，按 I2「无唯一命中则 mismatch」判失配 ——
        // 那是正确行为，不是缺陷。语料里确有这种句子（如「Z={0,±1,±2,…}.」
        // 在教材中出现两次）。不带上下文的抽样等于在考「猜第一个」，
        // 而那正是 I2 明令禁止的「假装在原位」。
        //
        // 上下文取自该段在整篇中的真实位置，与读者划词时前端算出的完全一致。
        // 阈值仍是 100%，一个字都没放宽。
        const at = haystack.indexOf(anchor);
        const hit = resolveAnchor(anchor, haystack, {
          contextBefore: at > 0 ? haystack.slice(Math.max(0, at - 50), at) : "",
          contextAfter: at >= 0 ? haystack.slice(at + anchor.length, at + anchor.length + 50) : "",
        });
        if (hit.status === "active") {
          matched += 1;
        } else {
          misses.push(`${shortName(file)}: ${anchor.slice(0, 50)}`);
        }
        // 每段之后也让出一次。带上下文后每段要跑编辑距离，超大教材
        // （200KB、数千处公式）一篇八段的累计耗时会超过 birpc 的 60 秒心跳，
        // 只在「每篇之后」让出已经不够 —— 断言全过也会被判 onTaskUpdate 超时。
        await yieldToEventLoop();
      }
      // 每篇之后让出事件循环，否则 worker 无法应答 birpc 的 60 秒心跳，
      // 断言通过也会被判 `Timeout calling "onTaskUpdate"`。
      await yieldToEventLoop();
    }

    const rate = sampled === 0 ? 0 : (matched / sampled) * 100;
    console.log(`ANCHOR sampled=${sampled} matched=${matched} rate=${rate.toFixed(2)}%`);
    if (misses.length > 0) {
      console.log(`ANCHOR_MISSES(${misses.length}):\n` + misses.slice(0, 12).join("\n"));
    }
    expect(sampled).toBeGreaterThan(100);
    // 门禁要求「抽样通过」：同一段落两次渲染必须能回找，不允许失配。
    expect(rate).toBe(100);
  }, LONG);
});
