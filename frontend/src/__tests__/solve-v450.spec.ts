/**
 * v4.5.0：书写过程记录、出题弹窗的题源 / 题型选项、作答框带上书写过程。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import GeneratePicker from "@/components/solve/GeneratePicker.vue";
import StepComposer from "@/components/solve/StepComposer.vue";
import { createWritingTracer, PAUSE_MS } from "@/composables/writingTrace";

vi.mock("@/api/content", () => ({
  getSpaceTree: vi.fn(async () => ({
    space: { slug: "book-a" },
    nodes: [
      { id: "n1", kind: "md", title: "第一章 极限", path: "a.md" },
      { id: "n2", kind: "md", title: "第三周作业", path: "作业/3.md" },
      { id: "f1", kind: "folder", title: "作业", path: "作业" },
    ],
  })),
}));

describe("writingTrace", () => {
  it("记思考时间、停顿、擦改；没有输入时不给数据", () => {
    let t = 0;
    const tracer = createWritingTracer(() => t);
    expect(tracer.snapshot()).toBeUndefined();
    t = 30_000;
    tracer.input("stroke");
    t = 31_000;
    tracer.input("stroke");
    t = 31_000 + PAUSE_MS + 2_000;
    tracer.input("stroke");
    tracer.erase(2);
    tracer.rewrite();
    const out = tracer.snapshot()!;
    expect(out.think_ms).toBe(30_000);
    expect(out.pauses).toBe(1);
    expect(out.longest_pause_ms).toBe(PAUSE_MS + 2_000);
    expect(out.strokes).toBe(3);
    expect(out.erases).toBe(2);
    expect(out.rewrites).toBe(1);
    expect(out.source).toBe("ink");
    tracer.dispose();
  });

  it("没轮到的步骤先写也不算思考时间", () => {
    let t = 0;
    const tracer = createWritingTracer(() => t, { armed: false });
    t = 50_000;
    tracer.input("key");
    expect(tracer.snapshot()!.think_ms).toBe(0);
    tracer.dispose();
  });
});

describe("GeneratePicker", () => {
  beforeEach(() => setActivePinia(createPinia()));

  async function picker() {
    return mount(GeneratePicker, {
      props: {
        spaces: [{ slug: "book-a", name: "高数", node_count: 3 } as never],
        testPrefix: "solve-pick",
      },
    });
  }

  it("默认点书直接出题，不带选项（与旧调用一致）", async () => {
    const wrapper = await picker();
    await wrapper.find('[data-test="solve-pick-book-a"]').trigger("click");
    expect(wrapper.emitted("generate")?.[0]).toEqual(["book-a", undefined]);
  });

  it("选了题型、难度就带上", async () => {
    const wrapper = await picker();
    await wrapper.find('[data-test="gp-type-proof"]').trigger("click");
    await wrapper.find('[data-test="gp-level-hard"]').trigger("click");
    await wrapper.find('[data-test="solve-pick-book-a"]').trigger("click");
    expect(wrapper.emitted("generate")?.[0]).toEqual([
      "book-a",
      { problem_type: "proof", difficulty: "hard" },
    ]);
  });

  it("粘贴题目：出同类新题", async () => {
    const wrapper = await picker();
    await wrapper.find('[data-test="gp-origin-paste"]').trigger("click");
    await wrapper.find('[data-test="gp-paste"]').setValue("设 f(x)=x^3-3x，求单调区间");
    await wrapper.find('[data-test="gp-kind-variant"]').trigger("click");
    await wrapper.find('[data-test="solve-pick-book-a"]').trigger("click");
    expect(wrapper.emitted("generate")?.[0]).toEqual([
      "book-a",
      { origin: "variant", source_text: "设 f(x)=x^3-3x，求单调区间" },
    ]);
  });

  it("作业 / 试卷：选书、选页，像作业的页排前面", async () => {
    const wrapper = await picker();
    await wrapper.find('[data-test="gp-origin-page"]').trigger("click");
    await wrapper.find('[data-test="solve-pick-book-a"]').trigger("click");
    await flushPromises();
    const pages = wrapper.findAll(".gp__page-title").map((n) => n.text());
    expect(pages).toEqual(["第三周作业", "第一章 极限"]);
    await wrapper.find('[data-test="gp-page-n2"]').trigger("click");
    await wrapper.find('[data-test="gp-pick"]').setValue("第 2 题");
    await wrapper.find('[data-test="gp-page-generate"]').trigger("click");
    expect(wrapper.emitted("generate")?.[0]).toEqual([
      "book-a",
      { origin: "original", source_node_id: "n2", source_pick: "第 2 题" },
    ]);
  });
});

describe("StepComposer 带上书写过程", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("有按键时提交带 trace，没有输入时不带", async () => {
    const wrapper = mount(StepComposer, {
      props: {
        modelValue: "x=1",
        attemptId: "a1",
        ordinal: 2,
        lines: [],
        submitLabel: "提交",
        hintLabel: "提示",
      },
    });
    await wrapper.find('[data-test="solve-submit-2"]').trigger("click");
    expect(wrapper.emitted("submit")?.[0]).toEqual([undefined]);
    const root = wrapper.find('[data-test="solve-composer-2"]');
    await root.trigger("keydown", { key: "x" });
    await root.trigger("keydown", { key: "Backspace" });
    await wrapper.find('[data-test="solve-submit-2"]').trigger("click");
    const trace = wrapper.emitted("submit")?.[1]?.[0] as { keys: number; deletes: number; source: string };
    expect(trace.keys).toBe(1);
    expect(trace.deletes).toBe(1);
    expect(trace.source).toBe("keyboard");
  });
});
