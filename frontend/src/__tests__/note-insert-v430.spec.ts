/** V4.3.0 插入位置模式：分段与按位置插入。 */
import { describe, expect, it } from "vitest";

import { blockLabel, insertAtSlot, splitBlocks } from "@/utils/noteBlocks";

const BODY = "## 标题\n\n第一段\n接着一行\n\n```js\na\n\nb\n```\n\n$$\nx\n\ny\n$$\n\n- 一\n- 二\n";

describe("splitBlocks", () => {
  it("空行分段，代码块和公式块里的空行不拆", () => {
    const blocks = splitBlocks(BODY);
    expect(blocks.map((b) => b.kind)).toEqual(["heading", "text", "code", "math", "list"]);
    expect(blocks[2]!.text).toBe("```js\na\n\nb\n```");
    expect(blocks[1]!.text).toBe("第一段\n接着一行");
  });

  it("空正文没有段", () => {
    expect(splitBlocks("  \n\n")).toEqual([]);
  });

  it("段落标签去掉 Markdown 记号", () => {
    expect(blockLabel(splitBlocks("## **重点** [[极限]]")[0]!)).toBe("重点 极限");
    expect(blockLabel(splitBlocks("![](a.png)")[0]!)).toBe("［图片］");
  });
});

describe("insertAtSlot", () => {
  const body = "甲\n\n乙\n\n丙\n";

  it("插到最前、中间、最后", () => {
    expect(insertAtSlot(body, 0, "新")).toBe("新\n\n甲\n\n乙\n\n丙\n");
    expect(insertAtSlot(body, 1, "新")).toBe("甲\n\n新\n\n乙\n\n丙\n");
    expect(insertAtSlot(body, 3, "新")).toBe("甲\n\n乙\n\n丙\n\n新\n");
  });

  it("空笔记直接成为正文；空内容不改", () => {
    expect(insertAtSlot("", 0, " 新 ")).toBe("新\n");
    expect(insertAtSlot(body, 1, "  ")).toBe(body);
  });

  it("不会插进代码块中间", () => {
    const out = insertAtSlot(BODY, 3, "新");
    expect(out).toContain("```js\na\n\nb\n```\n\n新\n\n$$");
  });
});
