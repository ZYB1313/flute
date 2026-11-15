/**
 * F 组渲染门禁（F2/F3/F4/F6/F7）。
 *
 * 四条验收门禁在这里逐条钉住，且每条都配正对照 —— 「渲染没报错」不等于
 * 「渲染对了」，一个把所有内容都吞掉的渲染器同样不报错。
 *
 * 1. **callout 内嵌表格 + 公式的三层嵌套**（F2/F6）：callout → 表格 → 单元格内公式。
 *    探测报告实测 callout 内表格 224 行、行内公式 488 行，这是真实语料的主形态。
 * 2. **未知 callout 类型不报错不白屏**（F2）：语料有 8 种类型，将来还会有新的。
 *    未知类型必须走中性色兜底并**照常渲染内容**，而不是抛错或整块消失。
 * 3. **frontmatter 不出现在页面上**（F4）：11 个字段、46/75 文件有 frontmatter。
 * 4. **含公式段落的画线锚点回找**（F6）：锚点取纯文本、LaTeX 源码归一化后匹配。
 *
 * 另外钉住 F6 的渲染顺序与 F7 的语法支持（任务列表/表格/代码块/嵌套引用）。
 */

// @vitest-environment jsdom
//
// 本文件必须跑在 jsdom 而不是项目默认的 happy-dom，理由是实测出来的环境缺陷：
//
// happy-dom 15.11.7（以及 21.0.4）下，dompurify 的节点遍历在 DOMParser 产生的
// 文档上会提前停止 —— 表现为 **body 的第一个子元素被整棵删掉**，其余元素则
// 完全没被净化（实测 `onerror`、`javascript:` 原样保留）。也就是说在 happy-dom
// 里，净化既误删内容又漏放危险属性，任何根级结构断言与安全断言都不可信。
//
// 既有测试没暴露它，是因为它们断言的目标都嵌在 `<p>` 里，首元素被剥不影响结果。
// F 组要断言 h1 / details / table 这些根级结构，才把它照出来。
//
// jsdom 下同一份代码行为完全正确（标签保留、脚本与事件属性照剥）。dompurify
// 官方测试也用 jsdom。这里换环境是为了让断言测的是**生产行为**，而不是模拟器的
// 缺陷；生产代码一行都没有为此让步。
import { beforeEach, describe, expect, it } from "vitest";

import { clearRenderCache, renderMarkdown } from "@/composables/useMarkdown";
import { anchorPlainText, normalizeAnchor, resolveAnchor } from "@/composables/useAnchor";

beforeEach(() => {
  clearRenderCache();
});

/**
 * 把渲染出的 HTML 塞进一个游离容器，便于用选择器断言结构。
 *
 * Args:
 *   html: 渲染结果。
 *
 * Returns:
 *   HTMLElement: 容器。
 */
function toDom(html: string): HTMLElement {
  const box = document.createElement("div");
  box.innerHTML = html;
  return box;
}

describe("门禁一：callout 内嵌表格 + 公式三层嵌套（F2/F6）", () => {
  const NESTED = [
    "> [!summary]- 展开：本章题型与套路",
    "> | 题型 | 关键式 |",
    "> | --- | --- |",
    "> | 极限 | $\\lim_{x \\to 0} \\frac{\\sin x}{x} = 1$ |",
    "> | 导数 | $f'(x_0)$ |",
  ].join("\n");

  it("callout 容器存在且默认折叠（结尾减号）", () => {
    const box = toDom(renderMarkdown(NESTED));
    const callout = box.querySelector(".callout");
    expect(callout).not.toBeNull();
    expect(callout?.getAttribute("data-callout-type")).toBe("summary");
    // 结尾减号 = 默认折叠：details 不带 open。
    const details = callout?.querySelector("details");
    expect(details).not.toBeNull();
    expect(details?.hasAttribute("open")).toBe(false);
  });

  it("第二层：callout 内的表格被渲染成 table 而非源码", () => {
    const box = toDom(renderMarkdown(NESTED));
    const table = box.querySelector(".callout table");
    expect(table).not.toBeNull();
    expect(table?.querySelectorAll("tbody tr").length).toBe(2);
    // 表格语法不能以纯文本泄漏出来。
    expect(box.textContent).not.toContain("| --- |");
  });

  it("第三层：表格单元格内的公式被 KaTeX 渲染", () => {
    const box = toDom(renderMarkdown(NESTED));
    const cellMath = box.querySelectorAll(".callout table td .katex");
    expect(cellMath.length).toBeGreaterThanOrEqual(2);
    // 原始 LaTeX 不应作为**可见文本**留在单元格里。
    //
    // 这里必须用 anchorPlainText 而不是 textContent：KaTeX 会把 LaTeX 源码存进
    // <annotation>（给屏幕阅读器与复制用），它在页面上不可见但计入 textContent。
    // 用 textContent 断言等于要求删掉可访问性数据，那是错的验收口径。
    const cells = Array.from(box.querySelectorAll(".callout table td"));
    const mathCell = cells.find((c) => c.querySelector(".katex"));
    expect(mathCell).not.toBeUndefined();
    const cellBox = document.createElement("div");
    cellBox.appendChild(mathCell!.cloneNode(true));
    expect(anchorPlainText(cellBox.innerHTML)).not.toContain("\\frac");
  });

  it("无减号的 callout 默认展开（正对照：折叠不是恒定行为）", () => {
    const box = toDom(renderMarkdown("> [!note] 标题\n> 内容 $x^2$\n"));
    const details = box.querySelector(".callout details");
    expect(details?.hasAttribute("open")).toBe(true);
  });

  it("块级公式在 callout 内跨行不被截断（F6：cases 环境）", () => {
    const src = [
      "> [!hint]- 分段函数",
      "> $$f(x) = \\begin{cases}",
      "> x^2 & x \\ge 0 \\\\",
      "> -x & x < 0",
      "> \\end{cases}$$",
    ].join("\n");
    const box = toDom(renderMarkdown(src));
    expect(box.querySelectorAll(".callout .katex").length).toBeGreaterThanOrEqual(1);
    // 环境命令不能残留成**可见文本**（残留即说明被逐行截断）。
    // 同上：annotation 里的源码是无障碍数据，不算可见文本。
    expect(anchorPlainText(box.innerHTML)).not.toContain("\\begin{cases}");
    expect(box.querySelector(".katex-error")).toBeNull();
  });
});

describe("门禁二：未知 callout 类型中性色兜底（F2）", () => {
  it("未知类型不抛错、内容照常渲染、走中性色", () => {
    const src = "> [!totally-unknown-type] 标题\n> 内容仍然要显示 $a+b$\n";
    let html = "";
    expect(() => {
      html = renderMarkdown(src);
    }).not.toThrow();

    const box = toDom(html);
    const callout = box.querySelector(".callout");
    expect(callout).not.toBeNull();
    // 未知类型归一到中性档，而不是原样透传成一个没有样式的类名。
    expect(callout?.getAttribute("data-callout-tone")).toBe("neutral");
    // 关键：内容不能消失（白屏的实质是内容丢了）。
    expect(box.textContent).toContain("内容仍然要显示");
    expect(box.querySelectorAll(".katex").length).toBeGreaterThanOrEqual(1);
  });

  it("探测报告实测的 8 种类型全部有映射，且 hint/answer/summary 覆盖", () => {
    const types = ["answer", "warning", "tip", "danger", "summary", "hint", "important", "note"];
    for (const type of types) {
      const box = toDom(renderMarkdown(`> [!${type}] 标题\n> 正文\n`));
      const callout = box.querySelector(".callout");
      expect(callout, `type=${type}`).not.toBeNull();
      expect(callout?.getAttribute("data-callout-type")).toBe(type);
      // 已知类型不应落到中性档。
      expect(callout?.getAttribute("data-callout-tone"), `type=${type}`).not.toBe("neutral");
    }
  });

  it("answer 类型默认折叠（F3：答案框展开即显示）", () => {
    const box = toDom(renderMarkdown("> [!answer]- 查看答案\n> B。可导必连续。\n"));
    const details = box.querySelector('.callout[data-callout-type="answer"] details');
    expect(details?.hasAttribute("open")).toBe(false);
    // 折叠只是 CSS 层面的收起，内容仍在 DOM 里（展开即显示，不需再请求）。
    expect(box.textContent).toContain("可导必连续");
  });

  it("紧邻的多个 callout 各自成框，后者不被前者吞掉", () => {
    // 语料「小测」一节的真实排布：题干 / 空行 / 答案框 / 空行 / 下一题干 …
    // 变异测试证明：去掉边界判定后本条会红，而其余 25 条全绿 —— 也就是说
    // 没有这一条，「整册只剩一个框、其余声明泄漏成正文」的缺陷根本测不出来。
    const src = [
      "> 1. 说出本章第一项必背内容。",
      "",
      "> [!answer]- 查看答案",
      "> 函数是定义域上每个自变量对应唯一函数值的对应关系。",
      "",
      "> 2. 说明复合函数的定义域怎样推出来。",
      "",
      "> [!answer]- 查看答案",
      "> 先让内函数有意义，再要求其值落入外函数定义域。",
      "",
      "> 3. 求 $f(x)=\\ln(1-x^2)$ 的定义域。",
      "",
      "> [!answer]- 查看答案",
      "> 由 $1-x^2>0$ 得 $(-1,1)$。",
    ].join("\n");
    const box = toDom(renderMarkdown(src));
    const callouts = box.querySelectorAll(".callout");
    expect(callouts.length).toBe(3);
    // 每个框只装自己的答案，不能把下一题也收进来。
    const bodies = Array.from(box.querySelectorAll(".callout__body")).map(
      (n) => n.textContent ?? "",
    );
    expect(bodies[0]).toContain("唯一函数值");
    expect(bodies[0]).not.toContain("内函数");
    expect(bodies[1]).toContain("内函数");
    expect(bodies[1]).not.toContain("唯一函数值");
    expect(bodies[2]).not.toContain("内函数");
    // 声明不得泄漏成正文。
    const withoutCode = box.cloneNode(true) as HTMLElement;
    withoutCode.querySelectorAll("code, pre").forEach((n) => n.remove());
    expect(withoutCode.textContent).not.toContain("[!answer]");
    // 三个答案框都应默认折叠。
    box.querySelectorAll(".callout details").forEach((d) => {
      expect(d.hasAttribute("open")).toBe(false);
    });
  });

  it("CRLF 行尾的 callout 与公式照常解析（语料实测是 Windows 行尾）", () => {
    // 全量语料是 CRLF。按 \n 切分会让每行残留 \r，callout 正则的 $ 匹配不上，
    // 表现为**整册一个框都不解析**。手写样例用 LF 测不到，故单列一条。
    const src = [
      "---",
      "part: 第一章",
      "---",
      "",
      "> [!summary]- 展开：本章题型",
      "> | 题型 | 关键式 |",
      "> | --- | --- |",
      "> | 极限 | $\\frac{1}{x}$ |",
      "",
      "正文 $x^2$ 收尾。",
    ].join("\r\n");
    const box = toDom(renderMarkdown(src));
    expect(box.querySelectorAll(".callout").length).toBe(1);
    expect(box.querySelector(".callout table td .katex")).not.toBeNull();
    expect(box.textContent).not.toContain("[!summary]");
    expect(box.textContent).not.toContain("part:");
    expect(anchorPlainText(box.innerHTML)).not.toContain("\r");
  });

  it("行内代码里的 callout 写法示例保持原样（不被当成真框）", () => {
    const box = toDom(renderMarkdown("答案一律藏在 `> [!answer]- 查看答案` 折叠块内。\n"));
    expect(box.querySelectorAll(".callout").length).toBe(0);
    expect(box.querySelector("code")?.textContent).toContain("[!answer]");
  });

  it("畸形 callout 声明不炸渲染（无类型 / 空标题）", () => {
    // 每条输入配自己的期望文本：三条共用一个断言词会让「内容没丢」变成假检查。
    const cases: Array<[string, string]> = [
      ["> [!] 无类型\n> 甲段落\n", "甲段落"],
      ["> [!tip]\n> 乙段落\n", "乙段落"],
      ["> [!]\n> 丙段落\n", "丙段落"],
    ];
    for (const [src, expected] of cases) {
      expect(() => renderMarkdown(src)).not.toThrow();
      const box = toDom(renderMarkdown(src));
      expect(box.textContent, src).toContain(expected);
      expect(box.querySelector(".callout"), src).not.toBeNull();
    }
  });
});

describe("门禁三：frontmatter 不出现在页面上（F4）", () => {
  const WITH_FM = [
    "---",
    "part: 第三章 导数与微分",
    "keywords: 导数, 微分, 求导法则",
    "source_pdf: 微积分上.pdf",
    "type: 急救卡",
    "chapter: 03",
    "weight: 5",
    "weight_basis: 高频",
    "minutes: 25",
    "source_lines: 120-180",
    "tags:",
    "  - 概念笔记",
    "---",
    "",
    "# 导数的概念",
    "",
    "正文里的 $f'(x)$ 要正常渲染。",
  ].join("\n");

  it("11 个字段的值都不作为正文文本出现", () => {
    const box = toDom(renderMarkdown(WITH_FM));
    const text = box.textContent ?? "";
    for (const leak of [
      "source_pdf",
      "weight_basis",
      "source_lines",
      "微积分上.pdf",
      "急救卡",
      "高频",
      "120-180",
    ]) {
      expect(text, `leak=${leak}`).not.toContain(leak);
    }
    // 正对照：真正的正文必须在。
    expect(text).toContain("导数的概念");
    expect(box.querySelectorAll(".katex").length).toBeGreaterThanOrEqual(1);
  });

  it("frontmatter 不被渲染成表格或分隔线（--- 不应变成 hr）", () => {
    const box = toDom(renderMarkdown(WITH_FM));
    expect(box.querySelector("hr")).toBeNull();
    expect(box.querySelector("table")).toBeNull();
  });

  it("无 frontmatter 的文档照常渲染（正对照：剥离不是无条件砍首段）", () => {
    const box = toDom(renderMarkdown("# 标题\n\n第一段正文。\n"));
    expect(box.textContent).toContain("第一段正文");
    expect(box.querySelector("h1")?.textContent).toBe("标题");
  });

  it("正文中间的 --- 仍是合法分隔线（只剥离开头那一段）", () => {
    const box = toDom(renderMarkdown("上段\n\n---\n\n下段\n"));
    expect(box.querySelector("hr")).not.toBeNull();
    expect(box.textContent).toContain("上段");
    expect(box.textContent).toContain("下段");
  });
});

describe("门禁四：含公式段落的画线锚点回找（F6）", () => {
  it("锚点取纯文本：LaTeX 源码不进锚点，渲染文本进锚点", () => {
    const html = renderMarkdown("设 $\\frac{1}{x}$ 在 $x \\to 0$ 时发散。");
    const plain = anchorPlainText(html);
    expect(plain).not.toContain("\\frac");
    expect(plain).not.toContain("$");
    // KaTeX 会同时输出 MathML 与 HTML 两份，纯文本只能取一份，否则字符翻倍。
    expect(plain).toContain("设");
    expect(plain).toContain("发散");
  });

  it("同一段落两次渲染得到同一锚点（归一化幂等）", () => {
    const src = "极限 $\\lim_{x\\to 0}\\frac{\\sin x}{x}=1$ 成立。";
    const a = normalizeAnchor(anchorPlainText(renderMarkdown(src)));
    const b = normalizeAnchor(anchorPlainText(renderMarkdown(src)));
    expect(a).toBe(b);
    expect(a.length).toBeGreaterThan(0);
  });

  it("LaTeX 写法差异归一化后仍能回找（\\dfrac vs \\frac、空格差异）", () => {
    const original = "由 $\\frac{\\sin x}{x}$ 可得结论。";
    const edited = "由 $\\dfrac{\\sin x}{x}$ 可得结论。";
    const anchor = normalizeAnchor(anchorPlainText(renderMarkdown(original)));
    const haystack = normalizeAnchor(anchorPlainText(renderMarkdown(edited)));
    const hit = resolveAnchor(anchor, haystack);
    expect(hit.status).toBe("active");
  });

  it("原文变动导致找不到时返回 mismatch，不假装在原位（I2 精神）", () => {
    const anchor = normalizeAnchor(anchorPlainText(renderMarkdown("$x^2+y^2=z^2$ 是勾股关系。")));
    const haystack = normalizeAnchor(anchorPlainText(renderMarkdown("完全无关的一段话。")));
    const hit = resolveAnchor(anchor, haystack);
    expect(hit.status).toBe("mismatch");
  });

  it("callout 内表格里的公式段落也能取到锚点并回找", () => {
    const src = [
      "> [!summary]- 公式表",
      "> | 名称 | 式子 |",
      "> | --- | --- |",
      "> | 重要极限 | $\\lim_{x \\to 0} \\frac{\\sin x}{x} = 1$ |",
    ].join("\n");
    const html = renderMarkdown(src);
    const plain = anchorPlainText(html);
    expect(plain).toContain("重要极限");
    expect(plain).not.toContain("\\lim");
    const anchor = normalizeAnchor(plain);
    expect(resolveAnchor(anchor, normalizeAnchor(anchorPlainText(renderMarkdown(src)))).status).toBe(
      "active",
    );
  });
});

describe("F6 渲染顺序与 F7 语法支持", () => {
  it("callout 内的 wikilink 仍被解析（顺序：callout → wikilink）", () => {
    const box = toDom(renderMarkdown("> [!tip] 提示\n> 参见 [[导数的概念]]。\n"));
    expect(box.querySelector(".callout a[data-wikilink]")).not.toBeNull();
  });

  it("公式内的 [[x]] 不被当成 wikilink（顺序：公式先于链接替换的保护）", () => {
    const box = toDom(renderMarkdown("矩阵 $A[[1,2],[3,4]]$ 的写法。\n"));
    expect(box.querySelector("a[data-wikilink]")).toBeNull();
  });

  it("代码块内的 $x$ 与 callout 语法都不被渲染", () => {
    const src = ["```text", "> [!tip] 这不是 callout", "$x^2$ 也不是公式", "```"].join("\n");
    const box = toDom(renderMarkdown(src));
    expect(box.querySelector(".callout")).toBeNull();
    expect(box.querySelector(".katex")).toBeNull();
    expect(box.querySelector("pre code")).not.toBeNull();
    expect(box.textContent).toContain("[!tip]");
  });

  it("任务列表渲染成复选框（F7）", () => {
    const box = toDom(renderMarkdown("- [ ] 先写适用条件\n- [x] 已完成项\n"));
    const boxes = box.querySelectorAll('input[type="checkbox"]');
    expect(boxes.length).toBe(2);
    expect((boxes[1] as HTMLInputElement).checked).toBe(true);
  });

  it("嵌套引用层级保留（F7）", () => {
    const box = toDom(renderMarkdown("> 外层\n> > 内层\n"));
    expect(box.querySelector("blockquote blockquote")).not.toBeNull();
  });

  it("语料里的原始 HTML 表格能透传（F7：OCR 教材有 7 个 <table>）", () => {
    const box = toDom(renderMarkdown("<table><tr><td>$x$</td></tr></table>\n"));
    expect(box.querySelector("table td")).not.toBeNull();
    expect(box.textContent).not.toContain("<table>");
  });

  it("HTML 透传不等于放行脚本（B9 净化仍在）", () => {
    const box = toDom(renderMarkdown('<img src=x onerror="alert(1)">\n<script>alert(2)</script>\n'));
    expect(box.querySelector("script")).toBeNull();
    expect(box.querySelector("img")?.getAttribute("onerror")).toBeNull();
  });
});
