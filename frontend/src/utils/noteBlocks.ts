/**
 * V4.3.0 插入位置模式：把笔记正文切成「段」，段与段之间就是可以插入的位置。
 *
 * 空行分段；代码块（含互动模块）和 $$ 公式块里的空行不算分段，整块算一段。
 */
import { MODULE_FENCE } from "@/composables/useMarkdown";

export interface NoteBlock {
  /** 这一段在正文里的起止（不含两边空行）。 */
  from: number;
  to: number;
  text: string;
  kind: "heading" | "list" | "quote" | "code" | "math" | "image" | "text";
}

function kindOf(text: string): NoteBlock["kind"] {
  if (/^#{1,6}\s/.test(text)) return "heading";
  if (/^(```|~~~)/.test(text)) return "code";
  if (/^\$\$/.test(text)) return "math";
  if (/^!\[[^\]]*\]\([^)]*\)\s*$/.test(text)) return "image";
  if (/^>/.test(text)) return "quote";
  if (/^\s*([-*+]|\d+[.)])\s/.test(text)) return "list";
  return "text";
}

export function splitBlocks(body: string): NoteBlock[] {
  const blocks: NoteBlock[] = [];
  const lines = body.split("\n");
  let offset = 0;
  let start = -1;
  let end = 0;
  let fence: string | null = null;
  let math = false;
  const close = (): void => {
    if (start < 0) return;
    const text = body.slice(start, end);
    blocks.push({ from: start, to: end, text, kind: kindOf(text) });
    start = -1;
  };
  for (const line of lines) {
    const lineEnd = offset + line.length;
    const trimmed = line.trim();
    if (!fence && !math && trimmed === "") {
      close();
    } else {
      if (start < 0) start = offset;
      end = lineEnd;
      const mark = /^(```|~~~)/.exec(trimmed)?.[1];
      if (fence) {
        if (mark === fence && trimmed.replace(/[`~]/g, "") === "") fence = null;
      } else if (mark) fence = mark;
      else if (trimmed.startsWith("$$")) {
        // 一行之内开合（$$x$$）不算进入公式块。
        const rest = trimmed.slice(2);
        if (math) math = false;
        else if (!rest.includes("$$")) math = true;
      } else if (math && trimmed.endsWith("$$")) math = false;
    }
    offset = lineEnd + 1;
  }
  close();
  return blocks;
}

/**
 * 在第 slot 个位置插入（0 = 最前面，blocks.length = 最后面），前后各留一个空行。
 */
export function insertAtSlot(body: string, slot: number, addition: string): string {
  const block = addition.trim();
  if (!block) return body;
  const blocks = splitBlocks(body);
  if (!blocks.length) return `${block}\n`;
  const at = slot <= 0 ? 0 : slot >= blocks.length ? body.length : blocks[slot - 1]!.to;
  const before = body.slice(0, at).replace(/\s+$/, "");
  const after = body.slice(at).replace(/^\s+/, "");
  return `${[before, block, after.replace(/\s+$/, "")].filter(Boolean).join("\n\n")}\n`;
}

/** 段落在选位置时的简短样子：去掉 Markdown 记号，图片和模块换成一个词。 */
export function blockLabel(block: NoteBlock): string {
  if (block.kind === "image") return "［图片］";
  if (block.kind === "code") return block.text.startsWith(`\`\`\`${MODULE_FENCE}`) ? "［互动模块］" : "［代码］";
  return block.text
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "［图片］")
    .replace(/\[\[([^\]|]+)(\|[^\]]*)?\]\]/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/^#{1,6}\s+|^>\s?|\*\*|__/gm, "")
    .replace(/\s+/g, " ")
    .trim();
}
