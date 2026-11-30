/**
 * v1.7 需求4：AI 回复 markdown/数学渲染门禁。
 *
 * 图2/图3 的根因是纯文本插值：`$M_1$`、`\[…\]`、`**加粗**` 原样显示。
 * 这里钉死：行内/块级公式渲染出 .katex、加粗出 strong、流式节流不每 delta
 * 重解析（renderMarkdown 调用次数受节流约束）、终态完整。
 */
import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick, ref } from "vue";

import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import { useAiMarkdown } from "@/composables/useAiMarkdown";
import * as useMarkdownModule from "@/composables/useMarkdown";

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("AiMarkdown 渲染", () => {
  it("行内 $M_1$ 与块级 \\[…\\] 渲染出 KaTeX，不再原样显示源码", () => {
    const wrapper = mount(AiMarkdown, {
      props: { text: "两点 $M_1(x_1,y_1,z_1)$ 的距离公式为 \\[(x-x_0)^2=R^2.\\]" },
    });
    const el = wrapper.element as HTMLElement;
    expect(el.querySelectorAll(".katex").length).toBeGreaterThanOrEqual(2);
    expect(el.textContent).not.toContain("$M_1");
    expect(el.textContent).not.toContain("\\[");
  });

  it("**加粗** 渲染出 strong（图3 费曼提问）", () => {
    const wrapper = mount(AiMarkdown, {
      props: { text: "请用你自己的话讲一讲：**一个点的三个坐标的正负号**关系。" },
    });
    const el = wrapper.element as HTMLElement;
    expect(el.querySelector("strong")).not.toBeNull();
    expect(el.textContent).not.toContain("**");
  });

  it("净化仍生效：脚本不进 DOM", () => {
    const wrapper = mount(AiMarkdown, {
      props: { text: "正文<script>alert(1)</script>" },
    });
    expect((wrapper.element as HTMLElement).querySelector("script")).toBeNull();
  });
});

describe("useAiMarkdown 流式节流", () => {
  it("连续 delta 合并重渲染，终态完整", async () => {
    const spy = vi.spyOn(useMarkdownModule, "renderMarkdown");
    const source = ref("");
    const holder = mount(
      {
        setup() {
          const html = useAiMarkdown(source);
          return { html };
        },
        template: "<div v-html='html'></div>",
      },
      { attachTo: document.body },
    );
    const initialCalls = spy.mock.calls.length;

    // 10 个 delta 在同一个节流窗内到达。
    for (let i = 0; i < 10; i += 1) {
      source.value += `第${i}段 **加粗** $x^2$ `;
      await nextTick();
    }
    // 节流窗内不应逐 delta 重解析。
    expect(spy.mock.calls.length).toBe(initialCalls);

    vi.advanceTimersByTime(150);
    await nextTick();
    // 合并后只重渲染一次，且终态包含全部内容与公式。
    expect(spy.mock.calls.length).toBe(initialCalls + 1);
    const el = holder.element as HTMLElement;
    expect(el.textContent).toContain("第9段");
    expect(el.querySelectorAll(".katex").length).toBe(10);
    expect(el.querySelectorAll("strong").length).toBe(10);
    holder.unmount();
  });
});
