/**
 * P3-2 四条验收门禁的前端两条（门禁一 / 门禁二）。
 *
 * 门禁三（导出峰值 RSS）与门禁四（越权 403）在后端
 * `test_stage_p3_2_highlights_api.py`，那里能量到真实进程内存与 HTTP 状态码。
 *
 * 门禁一「改字号、切深浅色、刷新后锚点仍准确」的可测化
 * ------------------------------------------------
 * 字号与主题都是纯 CSS 变量，happy-dom 不做布局，直接改它们不会改变任何
 * 可断言的东西 —— 那样写出来的测试是假绿。真正要证明的是**注入过程不依赖
 * 任何几何量与样式**，所以这里：
 *   1. 在注入前后翻转 data-theme 与 font-size，断言注入结果逐字一致；
 *   2. 断言注入产物里没有任何 style / 坐标类属性；
 *   3. 模拟「刷新」：销毁容器、用同一份 HTML 重建、重新注入，结果必须一致。
 * 只要这三条成立，改字号与切主题在真实浏览器里就不可能影响锚点。
 */
import { beforeEach, describe, expect, it } from "vitest";

import { renderMarkdown } from "@/composables/useMarkdown";
import { applyHighlights, clearHighlights } from "@/composables/useHighlightLayer";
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
    // 这句话在正文、提示框、表格里各出现一次（共 3 次）。不给上下文时
    // I2 要求判 mismatch —— 那是对的，不是 bug。这里给的上下文把它钉在
    // 正文那一处，正是消歧该做的事。
    context_before: "为正数，",
    context_after: "，这是本章的核心。",
    highlighted_text: "导数刻画变化率",
    annotation: "要背",
    status: "active",
    created_at: "2026-11-14T10:00:00+00:00",
    ...over,
  };
}

/** 一段带公式、折叠框、表格的真实风格正文。 */
const SOURCE = [
  "---",
  "part: 第一章",
  "keywords: [导数]",
  "---",
  "",
  "# 导数",
  "",
  "设 $\\frac{a}{b}$ 为正数，导数刻画变化率，这是本章的核心。",
  "",
  "> [!hint]- 提示",
  "> 框内的导数刻画变化率不该被划词高亮。",
  "",
  "| 概念 | 说明 |",
  "| --- | --- |",
  "| 导数 | 导数刻画变化率 |",
  "",
].join("\n");

let root: HTMLElement;

beforeEach(() => {
  document.body.replaceChildren();
  document.documentElement.removeAttribute("data-theme");
  document.documentElement.removeAttribute("style");
  root = document.createElement("div");
  root.className = "prose";
  root.innerHTML = renderMarkdown(SOURCE);
  document.body.append(root);
});

describe("门禁一：改字号 / 切深浅色 / 刷新后锚点仍准确", () => {
  it("切深浅色主题后注入结果逐字一致", () => {
    document.documentElement.setAttribute("data-theme", "light");
    applyHighlights(root, [item()]);
    const light = root.innerHTML;

    clearHighlights(root);
    document.documentElement.setAttribute("data-theme", "dark");
    applyHighlights(root, [item()]);

    expect(root.innerHTML).toBe(light);
  });

  it("改根字号后注入结果逐字一致", () => {
    document.documentElement.style.fontSize = "15px";
    applyHighlights(root, [item()]);
    const small = root.innerHTML;

    clearHighlights(root);
    document.documentElement.style.fontSize = "27px";
    applyHighlights(root, [item()]);

    expect(root.innerHTML).toBe(small);
  });

  it("注入产物不含任何内联样式或坐标属性（锚点与几何无关）", () => {
    applyHighlights(root, [item()]);

    root.querySelectorAll("mark[data-highlight-id], .hl-dot").forEach((el) => {
      expect(el.getAttribute("style")).toBeNull();
      for (const name of ["data-offset", "data-top", "data-left", "data-range", "data-xpath"]) {
        expect(el.getAttribute(name)).toBeNull();
      }
    });
  });

  it("刷新（销毁重建容器）后锚点仍准确", () => {
    applyHighlights(root, [item()]);
    const before = root.innerHTML;
    const marksBefore = root.querySelectorAll("mark[data-highlight-id]").length;

    // 模拟刷新：整个容器丢掉，用同一份源码重新渲染。
    root.remove();
    root = document.createElement("div");
    root.className = "prose";
    root.innerHTML = renderMarkdown(SOURCE);
    document.body.append(root);
    const hits = applyHighlights(root, [item()]);

    expect(hits.get("h1")).toBe("active");
    expect(root.querySelectorAll("mark[data-highlight-id]").length).toBe(marksBefore);
    expect(root.innerHTML).toBe(before);
  });

  it("公式改写（\\frac → \\dfrac）后锚点仍准确（F6）", () => {
    const hits = applyHighlights(root, [item()]);
    expect(hits.get("h1")).toBe("active");

    root.remove();
    root = document.createElement("div");
    root.className = "prose";
    root.innerHTML = renderMarkdown(SOURCE.replace("\\frac{a}{b}", "\\dfrac{a}{b}"));
    document.body.append(root);

    expect(applyHighlights(root, [item()]).get("h1")).toBe("active");
  });

  it("表格内的同名句子靠上下文定位到正确位置", () => {
    const tableItem = item({
      id: "h-table",
      anchor_text: "导数刻画变化率",
      // 表格那处的前文是表头与首列：「概念 说明 导数 导数刻画变化率」。
      context_before: "概念 说明 导数 ",
      context_after: "",
    });
    const hits = applyHighlights(root, [tableItem]);
    expect(hits.get("h-table")).toBe("active");

    const mark = root.querySelector('mark[data-highlight-id="h-table"]');
    expect(mark?.closest("table")).not.toBeNull();
  });
});

describe("门禁二：改文档后标灰且数据保留", () => {
  it("原文被改写后判 mismatch，且不注入任何标记", () => {
    const original = item();
    expect(applyHighlights(root, [original]).get("h1")).toBe("active");

    // 文档被替换：那句话没了。
    root.remove();
    root = document.createElement("div");
    root.className = "prose";
    root.innerHTML = renderMarkdown("# 导数\n\n本章内容已整体重写，不再包含原来的表述。\n");
    document.body.append(root);

    const hits = applyHighlights(root, [original]);
    expect(hits.get("h1")).toBe("mismatch");
    expect(root.querySelectorAll("mark[data-highlight-id]")).toHaveLength(0);

    // 数据保留：条目本身的四个字段一个字都没被动过。
    expect(original.anchor_text).toBe("导数刻画变化率");
    expect(original.highlighted_text).toBe("导数刻画变化率");
    expect(original.annotation).toBe("要背");
    expect(original.chapter_path).toBe("第一章/导数");
  });

  it("标灰后再改回原文，自动恢复 active", () => {
    const stored = item();
    applyHighlights(root, [stored]);

    root.innerHTML = renderMarkdown("# 导数\n\n临时改写。\n");
    expect(applyHighlights(root, [stored]).get("h1")).toBe("mismatch");

    root.innerHTML = renderMarkdown(SOURCE);
    expect(applyHighlights(root, [stored]).get("h1")).toBe("active");
    expect(root.querySelectorAll("mark[data-highlight-id]")).toHaveLength(1);
  });

  it("失配条目不产生红点（找不到位置就不该显示可点击的定位入口）", () => {
    root.innerHTML = renderMarkdown("# 导数\n\n完全不相干的新内容。\n");
    applyHighlights(root, [item()]);
    expect(root.querySelector(".hl-dot")).toBeNull();
  });
});