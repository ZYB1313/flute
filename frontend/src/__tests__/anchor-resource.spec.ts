// @vitest-environment jsdom
/**
 * 锚点纯文本提取的**资源不变量**测试（F6 的内存侧）。
 *
 * 为什么需要单独一层
 * ----------------
 * `vault-anchor.spec.ts` 验的是「锚点能不能回找」——它对 269 个真实段落断言
 * 100% 命中。但它**看不见**取锚点时有没有把 DOM 留在内存里：把
 * `anchorPlainText` 末尾的 `box.replaceChildren()` 删掉，那 269 个断言照样全绿
 * （已实测：注入该变异后 markdown-render-f + math-lazy 共 44 项仍全部通过），
 * 只有在真实语料全量跑时才以 OOM 的形式暴露出来。
 *
 * 一个「正确但会耗尽内存」的实现不该算通过。所以这里直接对**节点是否被释放**
 * 断言：反复取锚点后，document 里不该残留上一次解析出的子树。这样删掉释放逻辑
 * 会立刻有一条小测试变红，而不必等几分钟的全量语料跑爆堆。
 */

import { beforeEach, describe, expect, it } from "vitest";

import { anchorPlainText, normalizeAnchor, resolveAnchor } from "@/composables/useAnchor";

/** 一段带公式、表格与嵌套结构的 HTML，足以解析出可观数量的节点。 */
const RICH_HTML = `
<div class="doc">
  <p>设函数 $f(x)=\\frac{1}{x}$ 在 $x>0$ 上连续。</p>
  <table><thead><tr><th>条件</th><th>结论</th></tr></thead>
  <tbody><tr><td>$x\\to 0^+$</td><td>$f(x)\\to+\\infty$</td></tr></tbody></table>
  <blockquote><p>注意：$\\varnothing$ 与 $\\{\\varnothing\\}$ 不同。</p></blockquote>
  <ul><li>第一条</li><li>第二条</li></ul>
</div>`;

/**
 * 造一个挂了标记子树的容器，模拟「上一次取锚点留下的 DOM」。
 *
 * Returns:
 *   HTMLElement: 已挂到 document.body 上的容器。
 */
function attachProbe(): HTMLElement {
  const probe = document.createElement("div");
  probe.setAttribute("data-anchor-probe", "1");
  probe.innerHTML = RICH_HTML;
  document.body.appendChild(probe);
  return probe;
}

beforeEach(() => {
  document.body.replaceChildren();
});

/**
 * 记录实现创建过的容器，供断言检查它们是否被清空。
 *
 * 为什么必须这样测
 * --------------
 * 实现用的是**游离容器**（`createElement` 后不 append 到 document），所以
 * `document.querySelectorAll("*")` 根本查不到它 —— 第一版断言写成「document
 * 节点数不变」，删掉 `replaceChildren()` 后 7 项照样全绿（实测），因为那个计数
 * 从一开始就与游离容器无关。测不到目标的断言等于没有断言。
 *
 * 所以这里包一层 `document.createElement`，把实现建出来的 div 收集下来，
 * 再断言**那些容器自己**在取完文本后是空的。这是唯一能直接观测到该不变量的口径。
 *
 * Returns:
 *   { created: HTMLElement[]; restore: () => void }: 收集到的容器与还原函数。
 */
function trackCreatedDivs(): { created: HTMLElement[]; restore: () => void } {
  const created: HTMLElement[] = [];
  const original = document.createElement.bind(document);
  document.createElement = ((tag: string, ...rest: unknown[]) => {
    const el = original(tag, ...(rest as []));
    if (String(tag).toLowerCase() === "div") {
      created.push(el as HTMLElement);
    }
    return el;
  }) as typeof document.createElement;
  return {
    created,
    restore: () => {
      document.createElement = original;
    },
  };
}

describe("anchorPlainText：取完即释放解析出的 DOM", () => {
  it("提取后解析用的容器被清空", () => {
    const track = trackCreatedDivs();
    let text = "";
    try {
      text = anchorPlainText(RICH_HTML);
    } finally {
      track.restore();
    }

    // 正对照：真的取到了内容，不是靠「什么都没解析」通过。
    expect(text).toContain("设函数");
    expect(text).toContain("第一条");

    // 核心不变量：实现建出的容器已被清空。
    // 删掉实现里的 box.replaceChildren() 会让这条立刻变红。
    expect(track.created.length).toBeGreaterThan(0);
    for (const box of track.created) {
      expect(box.childNodes.length).toBe(0);
    }
  });

  it("反复取锚点，每个容器都被清空（长会话里反复画线的形态）", () => {
    const track = trackCreatedDivs();
    try {
      for (let i = 0; i < 40; i += 1) {
        anchorPlainText(RICH_HTML);
      }
    } finally {
      track.restore();
    }

    expect(track.created.length).toBeGreaterThanOrEqual(40);
    // 40 次之后没有任何一个容器还挂着子树。
    const leftovers = track.created.filter((box) => box.childNodes.length > 0);
    expect(leftovers.length).toBe(0);
  });

  it("释放不影响调用方自己持有的 DOM", () => {
    const probe = attachProbe();
    const ownedBefore = probe.querySelectorAll("*").length;
    expect(ownedBefore).toBeGreaterThan(5);

    const track = trackCreatedDivs();
    try {
      anchorPlainText(RICH_HTML);
    } finally {
      track.restore();
    }

    // 只清自己新建的容器，绝不动页面上真实存在的节点 ——
    // 否则读者正在看的正文会被取锚点这个动作抹掉。
    expect(document.body.contains(probe)).toBe(true);
    expect(probe.querySelectorAll("*").length).toBe(ownedBefore);
  });

  it("空输入与纯空白不抛异常，容器同样被清空", () => {
    const track = trackCreatedDivs();
    try {
      expect(anchorPlainText("")).toBe("");
      // 空白原样返回是**正确**的：本函数按契约返回未归一化文本，
      // 收敛空白是 normalizeAnchor 的职责（它的 docstring 写明了这一点）。
      // 在这里断言 '' 会把正确行为判成缺陷。
      expect(normalizeAnchor(anchorPlainText("   "))).toBe("");
    } finally {
      track.restore();
    }

    for (const box of track.created) {
      expect(box.childNodes.length).toBe(0);
    }
  });
});

describe("anchorPlainText：纯文本口径（释放改动不得影响语义）", () => {
  it("丢掉 MathML 与 annotation，公式不数两遍", () => {
    const html =
      '<p><span class="katex">' +
      '<span class="katex-mathml"><math><annotation>x</annotation></math></span>' +
      '<span class="katex-html">x</span>' +
      "</span></p>";

    const text = anchorPlainText(html);

    // 可视那份留下、重复那份丢掉：只出现一个 x。
    expect(text.trim()).toBe("x");
  });

  it("块级元素之间补空格，跨段文本不粘连", () => {
    const text = anchorPlainText("<p>上一段末字</p><p>下一段首字</p>");

    expect(text).toContain("上一段末字");
    expect(text).toContain("下一段首字");
    // 两段之间必须有分隔，否则回找时会凭空多出一个不存在的连续片段。
    expect(text).not.toContain("上一段末字下一段首字");
  });

  it("取出的锚点仍能被 resolveAnchor 回找（释放不破坏匹配）", () => {
    const anchor = normalizeAnchor(anchorPlainText("<p>设函数在 x 大于零时连续。</p>"));
    const haystack = normalizeAnchor(
      anchorPlainText("<h1>标题</h1><p>设函数在 x 大于零时连续。</p><p>后记</p>"),
    );

    expect(anchor).toBeTruthy();
    expect(resolveAnchor(anchor, haystack).status).toBe("active");
  });
});
