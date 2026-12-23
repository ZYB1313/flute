import { describe, expect, it } from "vitest";

import {
  nodeLabel,
  parseFormulaTree,
  pickNode,
  renderFormulaTree,
  replaceNode,
  widerNode,
  type FormulaNode,
  type FormulaTree,
} from "@/composables/formulaTree";

function tree(source: string): FormulaTree {
  const out = parseFormulaTree(source);
  expect(out, source).not.toBeNull();
  return out!;
}
/** 点源码里某段文字对应的最小节点。 */
function tap(t: FormulaTree, text: string, selected: FormulaNode | null = null, nth = 0): FormulaNode {
  let at = -1;
  for (let i = 0; i <= nth; i += 1) at = t.source.indexOf(text, at + 1);
  const hit = t.nodes.filter((n) => n.start <= at && n.end >= at + text.length)
    .sort((a, b) => a.end - a.start - (b.end - b.start))[0]!;
  return pickNode(t, hit.id, selected)!;
}
const text = (t: FormulaTree, n: FormulaNode): string => t.source.slice(n.start, n.end);

describe("点选：点哪里选中哪里", () => {
  const t = tree("y=\\frac{x+1}{x-1}");

  it("点分子里的字母先选中整个分子，再点一次缩小到该字母", () => {
    const first = tap(t, "x");
    expect([nodeLabel(first), text(t, first)]).toEqual(["分子", "x+1"]);
    const second = tap(t, "x", first);
    expect(text(t, second)).toBe("x");
    expect(text(t, tap(t, "1", first))).toBe("1");
  });

  it("点分母只选中分母；「选大一点」逐层放大", () => {
    const den = tap(t, "-");
    expect([nodeLabel(den), text(t, den)]).toEqual(["分母", "x-1"]);
    const frac = widerNode(den)!;
    expect(nodeLabel(frac)).toBe("整个分数");
    expect(widerNode(frac)).toBeNull();
  });

  it("最外层的符号直接选中自己", () => {
    expect(text(t, tap(t, "y"))).toBe("y");
    expect(nodeLabel(tap(t, "="))).toBe("关系符号");
  });

  it.each([
    ["\\int_{0}^{1}x\\,dx", "0", "下限"],
    ["\\int_{0}^{1}x\\,dx", "1", "上限"],
    ["e^{-2x}", "2", "指数"],
    ["a_{n+1}", "n", "下标"],
    ["\\sqrt[3]{x+1}", "3", "开方次数"],
    ["\\sqrt{x+1}", "x", "根号里"],
  ])("%s 点 %s → %s", (source, hit, label) => {
    expect(nodeLabel(tap(tree(source), hit))).toBe(label);
  });
});

describe("替换：只动选中的那一段", () => {
  function edit(source: string, hit: string, to: string, deeper = false, nth = 0): string {
    const t = tree(source);
    let node = tap(t, hit, null, nth);
    if (deeper) node = tap(t, hit, node, nth);
    return replaceNode(t, node, to).source;
  }
  it.each([
    ["\\frac{x+1}{x-1}", "x", "2x", false, "\\frac{2x}{x-1}"],
    ["\\frac{x+1}{x-1}", "+", "-", true, "\\frac{x-1}{x-1}"],
    ["\\frac12", "1", "x+1", false, "\\frac{x+1}2"],
    ["x^2", "2", "n+1", false, "x^{n+1}"],
    ["x^2", "x", "x+1", false, "\\left(x+1\\right)^2"],
    ["2x", "x", "x+1", false, "2\\left(x+1\\right)"],
    ["a-b", "b", "b+c", false, "a-\\left(b+c\\right)"],
    ["a+b", "b", "b+c", false, "a+b+c"],
    ["2\\cdot3", "3", "x", false, "2\\cdot x"],
    ["2ab", "a", "\\pi", false, "2\\pi b"],
  ])("%s：点 %s 换成 %s", (source, hit, to, deeper, expected) => {
    expect(edit(source, hit, to, deeper)).toBe(expected);
  });

  it("返回的范围正好圈住新内容，便于继续修改", () => {
    const t = tree("x^2");
    const out = replaceNode(t, tap(t, "2"), "n+1");
    expect(out.source.slice(out.start, out.end)).toBe("n+1");
  });
});

describe("解析与渲染的边界", () => {
  it.each([
    "\\left(x+1\\right)^{2}", "\\sin^{2}x+\\cos^{2}x=1", "\\lim_{x \\to 0}\\frac{\\sin x}{x}",
    "\\sum_{n=1}^{\\infty}\\frac{1}{n^{2}}", "f'(x)=2x", "|x|\\leq 1", "\\mathrm{Cu}+2\\mathrm{Ag}^{+}",
    "\\begin{pmatrix}1&2\\\\3&4\\end{pmatrix}", "[0,1)", "x_{1}^{2}", "解得 x=1", "\\int_0^1 x\\,\\mathrm{d}x",
  ])("%s 能渲染且每个可点元素都能反查", (source) => {
    const t = tree(source);
    const html = renderFormulaTree(t);
    expect(html).toContain('data-n="');
    for (const [, id] of html!.matchAll(/data-n="(\d+)"/g)) expect(t.nodes[Number(id)]).toBeDefined();
  });

  it.each(["\\frac{1}{", "x^", "}", "", "由 $x$ 得", "\\htmlData{n=1}{x}", "\\href{javascript:alert(1)}{x}"])(
    "写到一半或不安全的「%s」返回 null",
    (source) => {
      expect(parseFormulaTree(source)).toBeNull();
    },
  );
});
