// @vitest-environment jsdom
/**
 * F 组真实语料渲染快照（全量 75 个文件）。
 *
 * 为什么必须有这一层
 * ----------------
 * markdown-render-f.spec.ts 用的是手写最小样例，它证明「规则写对了」；
 * 但真实语料里有上万处行内公式、数百处 array 环境、692KB 的单文件教材原文。
 * 规则在样例上成立不代表在这些形态上不炸。
 *
 * 本文件对**解压后的全量语料**逐个渲染，检查三件事：
 * 1. 不抛异常（任何一本书里的一处笔误都不该让整页失败）
 * 2. frontmatter 字段值不出现在可见文本里（F4）
 * 3. callout 全部转成容器、表格与公式都被解析（F2/F6/F7）
 *
 * 锚点抽样与 LaTeX 归一化两项门禁**已拆到独立文件**
 * （vault-anchor.spec.ts / vault-normalise.spec.ts）。原因：vitest 的 isolate 是
 * 文件级的，同文件内多个 it 共享同一个 jsdom document，真实语料每篇解析出数万
 * 节点，三项连跑时 DOM 簿记跨项叠加把 4GB 默认堆打爆（实测 OOM，而三项单独跑
 * 各自都通过）。拆文件是唯一既不放宽断言、也不靠加大堆掩盖问题的修法。
 *
 * 语料目录由 scripts 侧解压到 .tmp-f-probe/vault；不存在时整体跳过，
 * 而不是静默变成 0 断言的假通过。
 */

import { describe, expect, it } from "vitest";

import { hydrateMath, renderMarkdown } from "@/composables/useMarkdown";

import { LONG, available, files, readCapped, shortName, yieldToEventLoop } from "./_vaultFixture";

describe.skipIf(!available)("真实语料全量渲染快照", () => {
  it("75 个文件全部渲染不抛异常，且无 frontmatter 泄漏", async () => {
    expect(files.length).toBe(75);

    const failures: string[] = [];
    const leaks: string[] = [];
    let calloutTotal = 0;
    let katexTotal = 0;
    let tableTotal = 0;
    /**
     * 逐文件渲染清单（交付要求的「文件名 + 是否异常」）。
     *
     * 汇总数字能证明「整体没炸」，但答不出「哪一篇有问题」。所以每篇都记一行，
     * 异常时把原因带上 —— 这样门禁失败时不必再跑一遍去猜是哪个文件。
     */
    const roster: string[] = [];

    for (const file of files) {
      const short = shortName(file);
      // 按生产口径截断（后端 doc_truncate_kb=200），并用懒渲染避免把
      // 整册公式一次性渲染进内存 —— 全量渲染 75 个文件会打爆堆。
      let html = "";
      try {
        html = renderMarkdown(readCapped(file), `snap-${short}`, { lazyMath: true });
      } catch (error) {
        failures.push(`${short}: ${String(error).slice(0, 80)}`);
        roster.push(`${short}\tABNORMAL\trender threw: ${String(error).slice(0, 60)}`);
        continue;
      }

      const box = document.createElement("div");
      box.innerHTML = html;
      // 逐个文件补渲染后立即统计并释放，避免累积 64 万节点。
      hydrateMath(box);

      calloutTotal += box.querySelectorAll(".callout").length;
      katexTotal += box.querySelectorAll(".katex").length;
      tableTotal += box.querySelectorAll("table").length;

      // 可见文本直接从**已建好的这棵树**取，不再 `anchorPlainText(box.innerHTML)`。
      //
      // 后者会把整篇 HTML 二次解析成一棵全新的树：一篇带数千公式的文档单次解析
      // 就是数万节点，两棵树同时在世，75 篇累积下来把 4GB 默认堆打爆（实测 OOM）。
      // 而这里要的只是「同一棵树的纯文本」，二次解析纯属浪费。
      //
      // 口径与 anchorPlainText 保持一致：丢 MathML/annotation（与可视那份重复）、
      // 块级元素间补空格。少了这步会让跨段文本粘连，把「泄漏检查」判错。
      box.querySelectorAll(".katex-mathml, math, annotation").forEach((n) => n.remove());
      box
        .querySelectorAll("p, div, li, tr, h1, h2, h3, h4, h5, h6, blockquote")
        .forEach((n) => n.append(" "));
      const visible = box.textContent ?? "";

      // frontmatter 的字段名绝不该作为可见文本出现。
      for (const field of ["source_pdf:", "weight_basis:", "source_lines:", "keywords:", "part:"]) {
        if (visible.includes(field)) {
          leaks.push(`${short}: ${field}`);
        }
      }
      // 原始 callout 声明不该泄漏成文本。
      //
      // 但要排除 code/pre 里的：语料有一处**行内代码**写着
      // `> [!answer]- 查看答案` 作为写法示例，那本来就该原样显示。
      // 不排除会把正确行为误判成缺陷。
      //
      // 就地摘 code/pre 而不是 cloneNode：克隆整篇会再建一棵数万节点的树，
      // 正是 OOM 的来源之一。摘完不影响后续检查（后面只用 visible 字符串）。
      box.querySelectorAll("code, pre").forEach((n) => n.remove());
      if (/\[!(answer|hint|tip|summary|warning|danger|note|important)\]/.test(box.textContent ?? "")) {
        leaks.push(`${short}: callout 声明泄漏`);
      }
      // 表格分隔行不该泄漏成文本（说明表格没被解析）。
      if (/^\s*\|\s*-{3,}/m.test(visible)) {
        leaks.push(`${short}: 表格源码泄漏`);
      }
      // 这一篇是否有泄漏（leaks 里以 `short: ` 开头的条目即属于它）。
      const own = leaks.filter((item) => item.startsWith(`${short}: `));
      roster.push(
        own.length === 0
          ? `${short}\tOK`
          : `${short}\tABNORMAL\t${own.map((s) => s.slice(short.length + 2)).join("; ")}`,
      );
      // 全部检查做完**再**断开引用，让 GC 能回收这一篇的大 DOM。
      // 顺序很重要：先清空会让上面的 callout 检查对着空树做，永远通不出问题。
      box.replaceChildren();
      // 每篇之后让出事件循环：一是让 GC 有机会跑，二是让 worker 能应答
      // birpc 的 60 秒心跳（否则断言通过也会被判 onTaskUpdate 超时）。
      await yieldToEventLoop();
    }

    console.log(
      `SNAPSHOT files=${files.length} callouts=${calloutTotal} katex=${katexTotal} tables=${tableTotal}`,
    );
    // 交付要求的「渲染快照清单（文件名 + 是否异常）」，逐行输出便于直接贴回。
    const abnormal = roster.filter((line) => line.includes("\tABNORMAL\t")).length;
    console.log(`SNAPSHOT_ROSTER begin (abnormal=${abnormal}/${roster.length})`);
    for (const line of roster) {
      console.log(`SNAPSHOT_ROW ${line}`);
    }
    console.log("SNAPSHOT_ROSTER end");
    expect(failures, failures.join("\n")).toEqual([]);
    expect(leaks, leaks.join("\n")).toEqual([]);
    // 正对照：报告实测 231 个 callout、上万处公式，渲染结果不能是空的。
    expect(calloutTotal).toBeGreaterThanOrEqual(200);
    expect(katexTotal).toBeGreaterThanOrEqual(5000);
    expect(tableTotal).toBeGreaterThanOrEqual(150);
  }, LONG);
});
