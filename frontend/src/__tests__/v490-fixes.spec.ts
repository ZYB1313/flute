/**
 * v4.9.0：客户反馈的几处显示问题。
 *
 * * 阅读页可折叠提示框（callout）标题里有加粗和公式时，被 flex 拆成一列一列；`**` 原样露出。
 * * AI 回复整段包在 ```markdown 里或整体缩进时，被当成代码显示。
 * * 骨架作答里 AI 补的行带 **加粗**、\(…\) 时原样露出。
 * * 骨架作答页底部的参考答案默认折叠，展开前不进 DOM。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { defineComponent, h } from "vue";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { SkeletonLine, SkeletonState } from "@/api/solve";

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, apiGet: vi.fn(), apiPost: vi.fn(), apiPut: vi.fn() };
});

import { apiGet } from "@/api/client";
import SkeletonSheet from "@/components/solve/SkeletonSheet.vue";
import { tidyAiText } from "@/composables/useAiMarkdown";
import { clearRenderCache, renderMarkdown } from "@/composables/useMarkdown";
import { SKELETON_ONLY } from "@/constants/solveModes";

describe("callout 标题", () => {
  beforeEach(() => clearRenderCache());

  it("标题里的加粗和公式按行内渲染，整体包在一个 span 里", () => {
    // 前面垫一段正文：happy-dom 下 DOMPurify 会误删根级第一个元素（见 markdown-render-f.spec）。
    const html = renderMarkdown(
      "前言\n\n> [!tip]- 定理4 常用于**证明极限不存在**：找两个趋于 $x_0$ 的数列\n> 正文",
    );
    const doc = document.createElement("div");
    doc.innerHTML = html;
    const summary = doc.querySelector("summary.callout__title")!;
    expect(summary.children.length).toBe(1);
    const text = summary.querySelector(".callout__title-text")!;
    expect(text.querySelector("strong")?.textContent).toBe("证明极限不存在");
    expect(text.querySelector(".katex")).not.toBeNull();
    expect(summary.textContent).not.toContain("**");
    // 默认折叠的标记照旧生效
    expect(doc.querySelector(".callout details")!.hasAttribute("open")).toBe(false);
  });
});

describe("tidyAiText", () => {
  it("拆掉整段包裹的 ```markdown 围栏（流式时结尾围栏还没到也一样）", () => {
    expect(tidyAiText("```markdown\n**由** $x=1$ 得\n```")).toBe("**由** $x=1$ 得\n");
    expect(tidyAiText("```md\n第一步：**求导**")).toBe("第一步：**求导**");
  });

  it("真正的代码块原样保留；围栏后还有正文时不拆", () => {
    const code = "```python\nprint(1)\n```";
    expect(tidyAiText(code)).toBe(code);
    const mixed = "```\nx\n```\n\n后面还有话";
    expect(tidyAiText(mixed)).toBe(mixed);
  });

  it("整段缩进和段落前的 4 个空格去掉，列表续行缩进保留", () => {
    expect(tidyAiText("    第一行\n    第二行")).toBe("第一行\n第二行");
    expect(tidyAiText("说明：\n\n    所以 $a=1$")).toBe("说明：\n\n所以 $a=1$");
    expect(tidyAiText("1. 第一步\n    接着写")).toBe("1. 第一步\n    接着写");
  });

  it("包在 ```latex 里的纯公式按行间公式排", () => {
    expect(tidyAiText("```latex\n\\int_0^1 x\\,dx\n```")).toBe("$$\n\\int_0^1 x\\,dx\n$$");
  });

  it("渲染后不再出现代码块", () => {
    const html = renderMarkdown(tidyAiText("```markdown\n    **结论**：$f(x)=x^2$\n```"));
    expect(html).not.toContain("<pre");
    expect(html).toContain("<strong>结论</strong>");
  });
});

function line(latex: string, extra: Partial<SkeletonLine> = {}): SkeletonLine {
  return {
    latex,
    verdict: "ok",
    by: "model",
    hints: [],
    skipped: false,
    exam_required: false,
    note: "",
    points: 0,
    ai: false,
    was_wrong: false,
    shown: false,
    appealed: false,
    ...extra,
  };
}

function state(lines: SkeletonLine[], extra: Partial<SkeletonState> = {}): SkeletonState {
  return {
    lines,
    checks: 1,
    assists: 0,
    appeals: 0,
    refunded: false,
    finished: false,
    checks_left: 39,
    assists_left: 24,
    appeals_left: 3,
    ...extra,
  };
}

const ComposerStub = defineComponent({
  setup: () => () => h("div", { "data-test": "composer-stub" }),
});

function mountSheet() {
  return mount(SkeletonSheet, {
    props: { attemptId: "att-1" },
    global: {
      stubs: {
        StepComposer: ComposerStub,
        AiMarkdown: { props: ["text"], template: "<div class='md'>{{ text }}</div>" },
        NButton: { template: "<button v-bind='$attrs'><slot /></button>" },
      },
    },
  });
}

describe("骨架作答 v4.9.0", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.mocked(apiGet).mockReset();
  });

  it("大题只保留骨架作答", () => {
    expect(SKELETON_ONLY).toBe(true);
  });

  it("AI 补的行里的 **加粗**、\\(…\\) 按 Markdown 渲染，纯式子仍按公式排", async () => {
    vi.mocked(apiGet).mockResolvedValueOnce(
      state([
        line("f'(x)=2x"),
        line("**由** \\(f'(x)>0\\) 得单调递增", { ai: true }),
        line("$$x^2+1$$", { ai: true }),
      ]),
    );
    const wrapper = mountSheet();
    await flushPromises();
    const ai = wrapper.find("[data-test='skeleton-line-1']");
    expect(ai.html()).toContain("<strong>由</strong>");
    expect(ai.text()).not.toContain("**");
    expect(ai.text()).not.toContain("\\(");
    expect(ai.find(".katex").exists()).toBe(true);
    const display = wrapper.find("[data-test='skeleton-line-2']");
    expect(display.text()).not.toContain("$$");
    expect(display.find(".katex").exists()).toBe(true);
  });

  it("参考答案在最底部默认折叠，展开前不进 DOM", async () => {
    vi.mocked(apiGet).mockResolvedValueOnce({
      ...state([line("a")]),
      answer: [
        { ordinal: 1, kind: "key", step_md: "秘密参考一" },
        { ordinal: 2, kind: "routine", step_md: "秘密参考二" },
      ],
    });
    const wrapper = mountSheet();
    await flushPromises();
    const details = wrapper.find("[data-test='skeleton-answer']");
    expect(details.exists()).toBe(true);
    expect((details.element as HTMLDetailsElement).open).toBe(false);
    expect(details.text()).toContain("2 步");
    expect(wrapper.text()).not.toContain("秘密参考一");
    // 在整张作答单的最后
    const section = wrapper.find("[data-test='skeleton-sheet']").element;
    expect(section.lastElementChild).toBe(details.element);
    (details.element as HTMLDetailsElement).open = true;
    await details.trigger("toggle");
    await flushPromises();
    expect(wrapper.text()).toContain("秘密参考一");
    expect(wrapper.text()).toContain("秘密参考二");
  });
});
