// @vitest-environment jsdom
/**
 * 公式懒渲染门禁（F6 的性能与正确性边界）。
 *
 * 懒渲染是为了让 200KB 教材的首屏从 10 秒降到 1 秒而引入的，但它带来三个
 * 必须钉住的风险，每一个都会变成用户可见的缺陷：
 *
 * 1. **公式最终一定要出现** —— 优化不能变成内容丢失。
 * 2. **懒渲染与全量渲染的锚点必须一致** —— 否则读者刚画的线一滚动就失配。
 * 3. **折叠框展开即渲染** —— 折叠内容几何尺寸为零，视口观察永远不触发，
 *    不主动补渲染的话答案框展开后是一片骨架（直接违反 F3）。
 */

import { beforeEach, describe, expect, it } from "vitest";

import { anchorPlainText, normalizeAnchor, resolveAnchor } from "@/composables/useAnchor";
import { clearRenderCache, hydrateMath, renderMarkdown } from "@/composables/useMarkdown";

beforeEach(() => {
  clearRenderCache();
});

/**
 * 把 HTML 塞进游离容器。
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

const SRC = "极限 $\\lim_{x \\to 0} \\frac{\\sin x}{x} = 1$ 成立，且 $x^2 \\ge 0$。";

describe("懒渲染的基本契约", () => {
  it("启用后先出占位，不出公式", () => {
    const box = toDom(renderMarkdown(SRC, null, { lazyMath: true }));
    expect(box.querySelectorAll(".math-pending").length).toBe(2);
    expect(box.querySelectorAll(".katex").length).toBe(0);
    // 占位不能把 LaTeX 源码显示给读者。
    expect(box.textContent).not.toContain("\\frac");
  });

  it("默认不启用懒渲染（小文档直出，正对照）", () => {
    const box = toDom(renderMarkdown(SRC));
    expect(box.querySelectorAll(".math-pending").length).toBe(0);
    expect(box.querySelectorAll(".katex").length).toBe(2);
  });

  it("hydrate 后公式全部就位，占位清零", () => {
    const box = toDom(renderMarkdown(SRC, null, { lazyMath: true }));
    const done = hydrateMath(box);
    expect(done).toBe(2);
    expect(box.querySelectorAll(".math-pending").length).toBe(0);
    expect(box.querySelectorAll(".katex").length).toBe(2);
  });

  it("hydrate 幂等：重复调用不二次渲染", () => {
    const box = toDom(renderMarkdown(SRC, null, { lazyMath: true }));
    expect(hydrateMath(box)).toBe(2);
    expect(hydrateMath(box)).toBe(0);
    expect(box.querySelectorAll(".katex").length).toBe(2);
  });

  it("懒渲染与全量渲染的最终 DOM 等价", () => {
    const lazy = toDom(renderMarkdown(SRC, null, { lazyMath: true }));
    hydrateMath(lazy);
    const eager = toDom(renderMarkdown(SRC));
    expect(lazy.innerHTML).toBe(eager.innerHTML);
  });

  it("块级公式占位带 display 标记，hydrate 后仍是块级", () => {
    const src = "$$\\int_0^1 x^2 \\, dx = \\frac{1}{3}$$";
    const box = toDom(renderMarkdown(src, null, { lazyMath: true }));
    const placeholder = box.querySelector(".math-pending");
    expect(placeholder?.getAttribute("data-display")).toBe("1");
    expect(placeholder?.classList.contains("math-pending--display")).toBe(true);
    hydrateMath(box);
    expect(box.querySelector(".katex-display")).not.toBeNull();
  });

  it("两种模式的缓存互不污染", () => {
    const sha = "same-digest";
    const lazyHtml = renderMarkdown(SRC, sha, { lazyMath: true });
    const eagerHtml = renderMarkdown(SRC, sha);
    expect(lazyHtml).toContain("math-pending");
    expect(eagerHtml).not.toContain("math-pending");
    expect(eagerHtml).toContain("katex");
    // 再取一次懒渲染，仍应是占位（没被全量产物覆盖）。
    expect(renderMarkdown(SRC, sha, { lazyMath: true })).toContain("math-pending");
  });

  it("写错的公式在懒渲染下也不炸，hydrate 后是错误态而非骨架", () => {
    const box = toDom(renderMarkdown("$\\frac{1}{$", null, { lazyMath: true }));
    expect(() => hydrateMath(box)).not.toThrow();
    expect(box.querySelectorAll(".math-pending").length).toBe(0);
  });
});

describe("懒渲染下的锚点一致性（门禁四的延伸）", () => {
  it("占位态与已渲染态算出同一个锚点", () => {
    const lazyHtml = renderMarkdown(SRC, null, { lazyMath: true });
    const eagerHtml = renderMarkdown(SRC);
    const a = normalizeAnchor(anchorPlainText(lazyHtml));
    const b = normalizeAnchor(anchorPlainText(eagerHtml));
    expect(a).toBe(b);
    expect(a.length).toBeGreaterThan(0);
  });

  it("在占位态画的线，能在渲染后的正文里回找", () => {
    const anchor = normalizeAnchor(anchorPlainText(renderMarkdown(SRC, null, { lazyMath: true })));
    const haystack = normalizeAnchor(anchorPlainText(renderMarkdown(SRC)));
    expect(resolveAnchor(anchor, haystack).status).toBe("active");
  });

  it("反过来也成立：渲染后画的线能在占位态回找", () => {
    const anchor = normalizeAnchor(anchorPlainText(renderMarkdown(SRC)));
    const haystack = normalizeAnchor(anchorPlainText(renderMarkdown(SRC, null, { lazyMath: true })));
    expect(resolveAnchor(anchor, haystack).status).toBe("active");
  });

  it("取锚点不改动页面上的真实 DOM（补渲染只发生在游离容器）", () => {
    const box = toDom(renderMarkdown(SRC, null, { lazyMath: true }));
    anchorPlainText(box.innerHTML);
    // 页面容器里的占位应当原样保留，等视口观察去渲染。
    expect(box.querySelectorAll(".math-pending").length).toBe(2);
    expect(box.querySelectorAll(".katex").length).toBe(0);
  });

  it("callout 内表格公式：占位态与渲染态锚点一致", () => {
    const src = [
      "> [!summary]- 公式表",
      "> | 名称 | 式子 |",
      "> | --- | --- |",
      "> | 重要极限 | $\\lim_{x \\to 0} \\frac{\\sin x}{x} = 1$ |",
    ].join("\n");
    const a = normalizeAnchor(anchorPlainText(renderMarkdown(src, null, { lazyMath: true })));
    const b = normalizeAnchor(anchorPlainText(renderMarkdown(src)));
    expect(a).toBe(b);
    expect(resolveAnchor(a, b).status).toBe("active");
  });
});

describe("公式缓存", () => {
  it("同一公式重复出现只渲染一次，结果一致", () => {
    const src = "$x^2$ 与 $x^2$ 与 $x^2$";
    const box = toDom(renderMarkdown(src));
    const all = Array.from(box.querySelectorAll(".katex"));
    expect(all.length).toBe(3);
    expect(all[0].outerHTML).toBe(all[1].outerHTML);
    expect(all[1].outerHTML).toBe(all[2].outerHTML);
  });

  it("clearRenderCache 后公式重新渲染（不读旧产物）", () => {
    const first = renderMarkdown("$x^2$");
    clearRenderCache();
    const second = renderMarkdown("$x^2$");
    expect(first).toBe(second);
    expect(second).toContain("katex");
  });

  it("行内与块级的同一源码不共用缓存（显示形态不同）", () => {
    const box = toDom(renderMarkdown("$x^2$\n\n$$x^2$$"));
    expect(box.querySelector(".katex-display")).not.toBeNull();
    // 行内那个不应当变成 display。
    const inline = box.querySelector("p .katex");
    expect(inline?.classList.contains("katex-display")).toBe(false);
  });
});
