/**
 * I2 前端锚点回找：上下文消歧与 mismatch（P3-2）。
 *
 * 与后端 `test_stage_p3_2_anchor.py` 是**同一套契约的两半**。两侧口径必须一致：
 * 前端判定 active 而后端判 mismatch（或反之），会让画线状态在「打开文档」与
 * 「重新导入」之间反复横跳，用户看到的就是画线时有时无。
 *
 * 这里只测纯函数，不挂组件——组件行为由 highlight-panel / doc-highlight 两个
 * spec 覆盖。
 */
import { describe, expect, it } from "vitest";

import {
  CONTEXT_CHARS,
  buildAnchorFromText,
  normalizeAnchor,
  resolveAnchor,
} from "@/composables/useAnchor";

describe("上下文长度契约", () => {
  it("前后各取 50 字（I2）", () => {
    expect(CONTEXT_CHARS).toBe(50);
    const body = "前".repeat(120) + "被划中的句子" + "后".repeat(120);
    const start = body.indexOf("被划中的句子");
    const anchor = buildAnchorFromText(body, start, start + "被划中的句子".length);

    expect(anchor.anchorText).toBe("被划中的句子");
    expect(anchor.contextBefore).toBe("前".repeat(50));
    expect(anchor.contextAfter).toBe("后".repeat(50));
  });

  it("句首句尾不补空格凑长度（补出来的是伪造原文）", () => {
    const anchor = buildAnchorFromText("开头的句子", 0, 5);
    expect(anchor.contextBefore).toBe("");
  });

  it("原样文本与归一化锚点分开保存", () => {
    const body = "前言 极限  的\n定义 后记";
    const start = body.indexOf("极限");
    const end = body.indexOf("定义") + 2;
    const anchor = buildAnchorFromText(body, start, end);
    expect(anchor.highlightedText).toBe("极限  的\n定义");
    expect(anchor.anchorText).toBe("极限 的 定义");
  });
});

describe("精确匹配（向后兼容双参调用）", () => {
  it("唯一命中返回 active 与下标", () => {
    const body = "数列极限的定义与 epsilon 论证。";
    const hit = resolveAnchor("epsilon 论证", body);
    expect(hit.status).toBe("active");
    expect(hit.index).toBe(body.indexOf("epsilon 论证"));
  });

  it("空锚点是 mismatch，绝不落到位置 0", () => {
    expect(resolveAnchor("", "任意正文").status).toBe("mismatch");
  });

  it("找不到时 index 为 -1", () => {
    const hit = resolveAnchor("不存在的句子", "完全不同的正文");
    expect(hit.status).toBe("mismatch");
    expect(hit.index).toBe(-1);
  });
});

describe("上下文编辑距离消歧（I2 第二段）", () => {
  const body =
    "第一章介绍导数的背景。" +
    "导数刻画变化率。" +
    "本节给出几何解释与切线。" +
    "第二章讨论积分。" +
    "导数刻画变化率。" +
    "此处强调物理意义与速度。";
  const target = "导数刻画变化率。";

  it("同一句出现两次时靠上下文选中第二处", () => {
    const hit = resolveAnchor(target, body, {
      contextBefore: "第二章讨论积分。",
      contextAfter: "此处强调物理意义与速度。",
    });
    expect(hit.status).toBe("active");
    expect(hit.index).toBe(body.lastIndexOf(target));
  });

  it("多候选且无上下文 → mismatch（不许取第一个）", () => {
    const repeated = "重复的句子。中间隔了很多别的内容。重复的句子。";
    const hit = resolveAnchor("重复的句子。", repeated);
    expect(hit.status).toBe("mismatch");
    expect(hit.index).toBe(-1);
  });

  it("上下文被小幅改写仍能认出（编辑距离而非逐字相等）", () => {
    const hit = resolveAnchor(target, body, {
      contextBefore: "第二章讨论积分!",
      contextAfter: "此处强调物理意义与速度",
    });
    expect(hit.status).toBe("active");
    expect(hit.index).toBe(body.lastIndexOf(target));
  });

  it("所有候选上下文都差得很远 → mismatch，不强行挑最像的", () => {
    const hit = resolveAnchor(target, body, {
      contextBefore: "这是一段完全不相干的历史上下文内容",
      contextAfter: "另一段完全不相干的历史上下文内容",
    });
    expect(hit.status).toBe("mismatch");
  });

  it("两个候选得分完全相同 → 无唯一命中 → mismatch", () => {
    const tie = "同样的前文。重复句。同样的后文。同样的前文。重复句。同样的后文。";
    const hit = resolveAnchor("重复句。", tie, {
      contextBefore: "同样的前文。",
      contextAfter: "同样的后文。",
    });
    expect(hit.status).toBe("mismatch");
  });

  it("唯一候选时即便没有上下文也 active", () => {
    const single = "唯一的一句话在这里。";
    expect(resolveAnchor("唯一的一句话", single).status).toBe("active");
  });
});

describe("公式写法漂移（F6 + I2）", () => {
  it("\\frac 改成 \\dfrac 后仍命中", () => {
    const stored = normalizeAnchor("由 $\\frac{a}{b}$ 可得结论");
    const current = normalizeAnchor("由 $\\dfrac{a}{b}$ 可得结论");
    expect(resolveAnchor(stored, current).status).toBe("active");
  });
});