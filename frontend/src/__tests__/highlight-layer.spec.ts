/**
 * I1/I3 高亮渲染层：注入、红点徽标、callout 禁划词、定位闪烁（P3-2）。
 *
 * 这一层直接操作真实 DOM（happy-dom），不 mock 渲染器 —— 高亮的正确性完全
 * 取决于「文本节点被怎样切开、包成什么」，用 mock 测等于什么都没测。
 *
 * 门禁一（改字号、切深浅色、刷新后锚点仍准确）在这里以「重复注入结果一致」
 * 与「不含任何内联样式/坐标」两条断言体现：字号与主题只影响 CSS，
 * 只要注入不依赖几何量，它们就不可能影响锚点。
 */
import { beforeEach, describe, expect, it } from "vitest";

import {
  CALLOUT_NO_SELECT,
  applyHighlights,
  clearHighlights,
  collectParagraphText,
  isInsideCallout,
  selectionAnchor,
} from "@/composables/useHighlightLayer";
import { hydrateMath } from "@/composables/useMarkdown";
import type { HighlightItem } from "@/api/types";

function item(over: Partial<HighlightItem> = {}): HighlightItem {
  return {
    id: "h1",
    node_id: "n1",
    space_id: "s1",
    book_slug: "calc",
    book_name: "微积分",
    chapter_path: "第一章/导数",
    anchor_text: "导数刻画变化率",
    context_before: "",
    context_after: "",
    highlighted_text: "导数刻画变化率",
    annotation: "要背",
    status: "active",
    created_at: "2026-11-14T10:00:00+00:00",
    ...over,
  };
}

let root: HTMLElement;

beforeEach(() => {
  document.body.replaceChildren();
  root = document.createElement("div");
  root.className = "prose";
  document.body.append(root);
});

describe("高亮注入", () => {
  it("命中的文字被包成高亮元素，原文一字不改", () => {
    root.innerHTML = "<p>前言。导数刻画变化率。后记。</p>";
    const hits = applyHighlights(root, [item()]);

    const marks = root.querySelectorAll("mark[data-highlight-id]");
    expect(marks).toHaveLength(1);
    expect(marks[0].textContent).toBe("导数刻画变化率");
    expect(root.textContent).toBe("前言。导数刻画变化率。后记。");
    expect(hits.get("h1")).toBe("active");
  });

  it("v1.6 需求15：跨加粗边界与字符间空白连续覆盖，无未着色缝隙", () => {
    root.innerHTML = "<p>前言。导数 <strong>刻画</strong> 变化率。后记。</p>";
    const hits = applyHighlights(root, [
      item({ anchor_text: "导数 刻画 变化率", highlighted_text: "导数 刻画 变化率" }),
    ]);
    expect(hits.get("h1")).toBe("active");

    const marks = [...root.querySelectorAll("mark[data-highlight-id]")];
    expect(marks.length).toBeGreaterThan(1); // 跨节点多段 mark
    // 所有 mark 拼起来必须等于完整选中文本（含中间空白），证明空白也被覆盖。
    expect(marks.map((m) => m.textContent).join("")).toBe("导数 刻画 变化率");
    // 选区内部不允许残留未包裹的文本节点（缝隙的根因）。
    const p = root.querySelector("p") as HTMLElement;
    const uncovered = [...p.childNodes].filter(
      (n) => n.nodeType === 3 && (n.textContent ?? "").trim().length > 0 &&
        !n.parentElement?.closest("mark"),
    );
    // 「前言。」与「。后记。」在选区外，允许未包裹；选区内（导数/刻画/变化率）必须全在 mark 里。
    for (const node of uncovered) {
      expect(["前言。", "。后记。"]).toContain(node.textContent);
    }
  });

  it("v1.6 需求6：颜色落到 data-color，缺省 yellow", () => {
    root.innerHTML = "<p>导数刻画变化率。</p>";
    applyHighlights(root, [item({ color: "green" })]);
    expect(
      (root.querySelector("mark[data-highlight-id]") as HTMLElement).getAttribute("data-color"),
    ).toBe("green");

    clearHighlights(root);
    applyHighlights(root, [item()]);
    expect(
      (root.querySelector("mark[data-highlight-id]") as HTMLElement).getAttribute("data-color"),
    ).toBe("yellow");
  });

  it("找不到原文时标 mismatch 且不注入任何标记（不假装在原位）", () => {
    root.innerHTML = "<p>完全不相干的正文。</p>";
    const hits = applyHighlights(root, [item()]);

    expect(root.querySelectorAll("mark[data-highlight-id]")).toHaveLength(0);
    expect(hits.get("h1")).toBe("mismatch");
  });

  it("注入不写任何内联样式或坐标（门禁一：改字号/切主题不影响锚点）", () => {
    root.innerHTML = "<p>导数刻画变化率。</p>";
    applyHighlights(root, [item()]);

    const mark = root.querySelector("mark[data-highlight-id]") as HTMLElement;
    expect(mark.getAttribute("style")).toBeNull();
    expect(mark.getAttribute("data-offset")).toBeNull();
    expect(mark.getAttribute("data-top")).toBeNull();
  });

  it("重复注入结果一致（门禁一：刷新后锚点仍准确）", () => {
    root.innerHTML = "<p>前言。导数刻画变化率。后记。</p>";
    applyHighlights(root, [item()]);
    const first = root.innerHTML;

    clearHighlights(root);
    applyHighlights(root, [item()]);

    expect(root.innerHTML).toBe(first);
  });

  it("清除高亮后正文恢复原样，不留空壳元素", () => {
    const original = "<p>前言。导数刻画变化率。后记。</p>";
    root.innerHTML = original;
    applyHighlights(root, [item()]);
    clearHighlights(root);

    expect(root.querySelectorAll("mark[data-highlight-id]")).toHaveLength(0);
    expect(root.textContent).toBe("前言。导数刻画变化率。后记。");
  });

  it("同一句话出现两次时靠上下文选中正确的一处", () => {
    root.innerHTML =
      "<p>第一章讲背景。导数刻画变化率。给出几何解释。</p>" +
      "<p>第二章讲应用。导数刻画变化率。给出物理意义。</p>";
    applyHighlights(root, [
      item({ context_before: "第二章讲应用。", context_after: "给出物理意义。" }),
    ]);

    const mark = root.querySelector("mark[data-highlight-id]") as HTMLElement;
    expect(mark.closest("p")).toBe(root.querySelectorAll("p")[1]);
  });

  it("跨元素的高亮各自包一段，不破坏原有标签结构", () => {
    root.innerHTML = "<p>前半<strong>后半</strong>收尾</p>";
    applyHighlights(root, [item({ anchor_text: "前半后半", highlighted_text: "前半后半" })]);

    expect(root.querySelectorAll("mark[data-highlight-id]").length).toBeGreaterThan(0);
    expect(root.querySelector("strong")).not.toBeNull();
    expect(root.textContent).toBe("前半后半收尾");
  });

  it("公式渲染后的段落仍能取纯文本命中（F6）", () => {
    root.innerHTML =
      '<p>设 <span class="katex"><span class="katex-mathml"><math><annotation>x</annotation></math></span>' +
      '<span class="katex-html">x</span></span> 为正，导数刻画变化率。</p>';
    const hits = applyHighlights(root, [item()]);

    expect(hits.get("h1")).toBe("active");
    // KaTeX 的 MathML 那份必须还在，注入不能把它删掉。
    expect(root.querySelector(".katex-mathml")).not.toBeNull();
  });

  it("v1.7 需求2：跨公式选区整包公式为单个 mark，公式不被逐节点割裂", () => {
    root.innerHTML =
      '<p>柱面：<span class="katex"><span class="katex-html"><span class="base">F(x,y)</span></span></span>＝0→母线平行。</p>';
    const anchor = selectionAnchorFor("F(x,y)＝0→母线平行");
    const hits = applyHighlights(root, [item(anchor)]);
    expect(hits.get("h1")).toBe("active");

    const formulaMarks = [...root.querySelectorAll("mark.hl-mark")].filter((m) =>
      [...m.children].some((c) => c.classList.contains("katex")),
    );
    expect(formulaMarks).toHaveLength(1);
    // 公式内部不允许再嵌套 mark（割裂根因）。
    expect(formulaMarks[0].querySelectorAll("mark").length).toBe(0);
    // 所有 mark 拼起来等于完整选中文本，证明连续覆盖。
    expect([...root.querySelectorAll("mark.hl-mark")].map((m) => m.textContent).join("")).toBe(
      "F(x,y)＝0→母线平行",
    );
  });

  it("v1.7 需求2：懒公式占位与真公式同口径，水合后重画仍命中且整包", () => {
    const placeholder =
      '<span class="math-pending" data-tex="x^2" data-display="0" style="--math-w:3ch"></span>';
    root.innerHTML = `<p>设 ${placeholder} 为正。</p>`;
    const before = selectionAnchorFor("设 x2 为正");
    expect(before.anchor_text).toContain("x2");

    // 真实水合：占位换入 KaTeX 渲染结果（与生产同一条 hydrateMath 路径）。
    hydrateMath(root);
    const hits = applyHighlights(root, [item(before)]);
    expect(hits.get("h1")).toBe("active");
    const formulaMark = [...root.querySelectorAll("mark.hl-mark")].find((m) =>
      [...m.children].some(
        (c) => c.classList.contains("katex") || c.classList.contains("katex-html"),
      ),
    );
    expect(formulaMark).toBeTruthy();
  });

  it("v1.7 需求2：表格单元格内公式高亮连续（块级口径对齐）", () => {
    root.innerHTML =
      '<table><tr><td>柱面</td><td>方程缺哪个变量：<span class="katex"><span class="katex-html">F(x,y)</span></span>＝0</td></tr></table>';
    const anchor = selectionAnchorFor("方程缺哪个变量：F(x,y)＝0");
    const hits = applyHighlights(root, [item(anchor)]);
    expect(hits.get("h1")).toBe("active");
    expect(
      [...root.querySelectorAll("mark.hl-mark")].some((m) =>
        [...m.children].some((c) => c.classList.contains("katex")),
      ),
    ).toBe(true);
  });
});

/** 用锚点文本构造一条画线（上下文留空，单候选精确命中）。 */
function selectionAnchorFor(text: string): Partial<HighlightItem> {
  return { anchor_text: text, highlighted_text: text, context_before: "", context_after: "" };
}

describe("I1 红点与条数徽标", () => {
  it("带批注的高亮所在行首插入红点，并标出条数", () => {
    root.innerHTML = "<p>导数刻画变化率。</p>";
    applyHighlights(root, [item()]);

    const dot = root.querySelector(".hl-dot") as HTMLElement;
    expect(dot).not.toBeNull();
    expect(dot.getAttribute("data-count")).toBe("1");
    expect(dot.closest("p")).toBe(root.querySelector("p"));
  });

  it("同一段多条批注时红点计数累加", () => {
    root.innerHTML = "<p>甲句子。乙句子。</p>";
    applyHighlights(root, [
      item({ id: "a", anchor_text: "甲句子", highlighted_text: "甲句子" }),
      item({ id: "b", anchor_text: "乙句子", highlighted_text: "乙句子" }),
    ]);

    const dots = root.querySelectorAll(".hl-dot");
    expect(dots).toHaveLength(1);
    expect(dots[0].getAttribute("data-count")).toBe("2");
  });

  it("无批注的收藏不产生红点（I5：收藏不是批注）", () => {
    root.innerHTML = "<p>导数刻画变化率。</p>";
    applyHighlights(root, [item({ annotation: null })]);

    expect(root.querySelector("mark[data-highlight-id]")).not.toBeNull();
    expect(root.querySelector(".hl-dot")).toBeNull();
  });

  it("红点带批注全文供悬浮预览", () => {
    root.innerHTML = "<p>导数刻画变化率。</p>";
    applyHighlights(root, [item({ annotation: "第一行\n第二行" })]);

    const dot = root.querySelector(".hl-dot") as HTMLElement;
    expect(dot.getAttribute("data-preview")).toContain("第一行");
    expect(dot.getAttribute("data-preview")).toContain("第二行");
  });

  it("清除高亮时红点一并移除", () => {
    root.innerHTML = "<p>导数刻画变化率。</p>";
    applyHighlights(root, [item()]);
    clearHighlights(root);

    expect(root.querySelector(".hl-dot")).toBeNull();
  });
});

describe("I3 callout 内不做划词", () => {
  it("识别出 callout 容器内的节点", () => {
    root.innerHTML =
      '<div class="callout" data-callout-type="hint"><details><summary>提示</summary>' +
      '<div class="callout__body"><p>框内文字</p></div></details></div>';
    const inside = root.querySelector(".callout__body p") as HTMLElement;

    expect(isInsideCallout(inside)).toBe(true);
    expect(CALLOUT_NO_SELECT).toContain("callout");
  });

  it("callout 外的普通段落不受限制", () => {
    root.innerHTML = "<p>框外文字</p>";
    expect(isInsideCallout(root.querySelector("p") as HTMLElement)).toBe(false);
  });

  it("选区落在 callout 内时不产出锚点", () => {
    root.innerHTML =
      '<div class="callout" data-callout-type="answer"><details open><summary>答案</summary>' +
      '<div class="callout__body"><p>答案正文</p></div></details></div>';
    const text = (root.querySelector(".callout__body p") as HTMLElement).firstChild as Text;

    const range = document.createRange();
    range.setStart(text, 0);
    range.setEnd(text, 4);
    const selection = window.getSelection();
    selection?.removeAllRanges();
    selection?.addRange(range);

    expect(selectionAnchor(root)).toBeNull();
  });

  it("答案类 callout 可整段收藏（I3 例外）", () => {
    root.innerHTML =
      '<div class="callout" data-callout-type="answer"><details open><summary>答案</summary>' +
      '<div class="callout__body"><p>答案第一段。答案第二段。</p></div></details></div>';
    const block = root.querySelector(".callout__body p") as HTMLElement;

    const text = collectParagraphText(block);
    expect(text).toBe("答案第一段。答案第二段。");
  });

  it("非答案类 callout 不允许整段收藏", () => {
    root.innerHTML =
      '<div class="callout" data-callout-type="hint"><details open><summary>提示</summary>' +
      '<div class="callout__body"><p>提示正文</p></div></details></div>';
    const block = root.querySelector(".callout__body p") as HTMLElement;

    expect(collectParagraphText(block)).toBeNull();
  });
});

describe("选区取锚点", () => {
  it("普通段落划词产出四要素，含前后上下文", () => {
    root.innerHTML = "<p>" + "前".repeat(80) + "被划中的句子" + "后".repeat(80) + "</p>";
    const text = (root.querySelector("p") as HTMLElement).firstChild as Text;
    const start = 80;
    const range = document.createRange();
    range.setStart(text, start);
    range.setEnd(text, start + "被划中的句子".length);
    const selection = window.getSelection();
    selection?.removeAllRanges();
    selection?.addRange(range);

    const anchor = selectionAnchor(root);
    expect(anchor).not.toBeNull();
    expect(anchor?.anchorText).toBe("被划中的句子");
    expect(anchor?.contextBefore.length).toBe(50);
    expect(anchor?.contextAfter.length).toBe(50);
  });

  it("空选区不产出锚点", () => {
    root.innerHTML = "<p>正文</p>";
    window.getSelection()?.removeAllRanges();
    expect(selectionAnchor(root)).toBeNull();
  });

  it("选区不在正文容器内时不产出锚点", () => {
    const outside = document.createElement("p");
    outside.textContent = "容器外的文字";
    document.body.append(outside);
    const range = document.createRange();
    range.selectNodeContents(outside);
    const selection = window.getSelection();
    selection?.removeAllRanges();
    selection?.addRange(range);

    expect(selectionAnchor(root)).toBeNull();
  });
});