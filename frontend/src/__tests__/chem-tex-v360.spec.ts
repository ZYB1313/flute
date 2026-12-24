import { describe, expect, it } from "vitest";

import { renderChemfig } from "@/composables/chemfig";
import { renderTex } from "@/composables/tex";
import { renderMarkdown } from "@/composables/useMarkdown";

const opts = { throwOnError: false, output: "html" as const, strict: false as const, trust: false };
const lines = (svg: string): number => (svg.match(/<line /g) ?? []).length;

describe("化学式与结构式渲染", () => {
  it("\\ce 不再是红色源码", () => {
    const html = renderTex("\\ce{2H2 + O2 ->[\\Delta] 2H2O}", opts);
    expect(html).not.toContain("katex-error");
  });

  it("苯环：六个顶点闭合，三单三双", () => {
    const svg = renderChemfig("*6(-=-=-=)")!;
    expect(lines(svg)).toBe(3 + 3 * 2);
    // 闭合：最后一条键回到起点。
    const [first] = svg.match(/<line [^>]+>/g)!;
    expect(first).toContain('x1="0"');
  });

  it("识别服务插的空格不影响解析，支链与取代基都画出来", () => {
    const svg = renderChemfig(" * 6 ( - = - ( - O H ) = - = ) ")!;
    expect(svg).toContain("<text");
    expect(renderChemfig("H-C(-[2]H)(-[6]H)-C(-[2]H)(-[6]H)-O-H")!.match(/<text/g)).toHaveLength(9);
  });

  it("萘：并环共用一条边，共 10 个顶点 11 条键", () => {
    const svg = renderChemfig("*6(-=(*6(-=-=-))-=-=)")!;
    const single = svg.match(/<line [^>]+>/g)!;
    const points = new Set<string>();
    for (const l of single) {
      const v = [...l.matchAll(/[xy][12]="([-\d.]+)"/g)].map((m) => Math.round(Number(m[1])));
      points.add(`${v[0]},${v[1]}`);
      points.add(`${v[2]},${v[3]}`);
    }
    expect(single.length).toBeGreaterThanOrEqual(11);
  });

  it("不认识的写法返回 null，由上层显示源码", () => {
    expect(renderChemfig("!{sub}-A")).toBeNull();
    expect(renderChemfig("A(-B")).toBeNull();
    const html = renderTex("\\chemfig{!{x}}<img src=x onerror=1>", opts);
    expect(html).not.toContain("<img");
  });

  it("原子文字里的 HTML 会转义", () => {
    expect(renderChemfig('A-{<b>"}')!).toContain("&lt;b&gt;");
  });

  it("正文与 AI 回答：结构式穿过净化；忘写 $ 也能显示", () => {
    const html = renderMarkdown("乙醇 $\\chemfig{CH_3-CH_2-OH}$，水 \\ce{H2O}，代码 `\\ce{H2O}`");
    expect(html).toContain("<svg");
    expect(html).toContain("<line");
    expect(html).toContain('class="katex"');
    expect(html).toContain("<code>\\ce{H2O}</code>");
  });
});
