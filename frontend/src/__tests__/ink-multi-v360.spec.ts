import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

const recognize = vi.hoisted(() => vi.fn());
vi.mock("@/api/solve", () => ({
  recognizeSolveInk: recognize,
  fetchSolveInkQuote: () => Promise.resolve({ enabled: true, price: 45, balance: 500, trial_left: null }),
}));

import InkPad from "@/components/solve/InkPad.vue";
import TapFormulaEditor from "@/components/solve/TapFormulaEditor.vue";
import { formulaLines, formulaRows } from "@/composables/formulaLines";
import { insertAt, parseFormulaTree, splitAt } from "@/composables/formulaTree";
import { groupStrokes, regroup, strokesUnder } from "@/composables/inkGroups";

const stroke = (x: number, y: number, w = 20, h = 24): { x: number; y: number }[] => [
  { x, y }, { x: x + w / 2, y: y + h / 2 }, { x: x + w, y: y + h },
];

describe("笔画分组", () => {
  it("上下两行分成两个式子", () => {
    expect(groupStrokes([stroke(10, 10), stroke(40, 12), stroke(10, 90), stroke(40, 92)])).toEqual([0, 0, 1, 1]);
  });
  it("分数的分子、分数线、分母不会拆开", () => {
    expect(groupStrokes([stroke(20, 10), stroke(5, 48, 60, 1), stroke(20, 62)])).toEqual([0, 0, 0]);
  });
  it("圈住的笔画归成一个新式子", () => {
    const s = [stroke(10, 10), stroke(200, 10)];
    expect(groupStrokes(s)).toEqual([0, 0]);
    const loop = [{ x: 190, y: 0 }, { x: 230, y: 0 }, { x: 230, y: 50 }, { x: 190, y: 50 }];
    expect(regroup([0, 0], strokesUnder(loop, s), s)).toEqual([0, 1]);
  });
});

describe("式子分行", () => {
  it("一行一个式子才拆；思路文字与多行环境不拆", () => {
    expect(formulaLines("x=1\ny=2")).toEqual(["x=1", "y=2"]);
    expect(formulaLines("先换元\nu=1-x")).toHaveLength(1);
    expect(formulaLines("\\begin{cases}a\n\\end{cases}")).toHaveLength(1);
  });
  it("识别成对齐环境时能按行拆开，分段函数不拆", () => {
    expect(formulaRows("\\begin{aligned} x &= 1 \\\\ y &= \\frac{1}{2} \\end{aligned}")).toEqual(["x = 1", "y = \\frac{1}{2}"]);
    expect(formulaRows("\\begin{cases} x=1 \\\\ y=2 \\end{cases}")).toEqual([]);
  });
});

describe("补漏字", () => {
  it("两个运算符中间能插入，命令旁自动补空格", () => {
    const tree = parseFormulaTree("a+-b")!;
    const minus = tree.root.children[2]!;
    expect(insertAt(tree, minus.start, "3x")!.source).toBe("a+3x-b");
    expect(insertAt(parseFormulaTree("\\sin+1")!, 4, "x")!.source).toBe("\\sin x+1");
    expect(insertAt(tree, 1, "^2")!.source).toBe("a^2+-b");
  });
  it("只在最外层切开", () => {
    const tree = parseFormulaTree("x=1y=2")!;
    expect(splitAt(tree, 3)).toEqual(["x=1", "y=2"]);
    expect(splitAt(tree, 0)).toBeNull();
  });

  const mountTap = (value: string, extra = {}): VueWrapper => {
    const w: VueWrapper = mount(TapFormulaEditor, {
      props: { modelValue: value, "onUpdate:modelValue": (v: string) => w.setProps({ modelValue: v }), ...extra },
    });
    return w;
  };

  it("点空位输入，结果写回原位置；清空则还原", async () => {
    const w = mountTap("a+-b");
    await w.find('[data-test="tap-gaps"]').trigger("click");
    await w.find('[data-g="2"]').trigger("click");
    const input = w.find('[data-test="tap-input"]');
    await input.setValue("5");
    expect((w.props() as { modelValue: string }).modelValue).toBe("a+5-b");
    await input.setValue("5c");
    expect((w.props() as { modelValue: string }).modelValue).toBe("a+5c-b");
    await input.setValue("");
    expect((w.props() as { modelValue: string }).modelValue).toBe("a+-b");
  });

  it("选中运算符后也能在它后面补", async () => {
    const w = mountTap("a+-b");
    const plus = parseFormulaTree("a+-b")!.root.children[1]!;
    await w.find(`[data-n="${plus.id}"]`).trigger("click");
    await w.find('[data-test="tap-after"]').trigger("click");
    await w.find('[data-test="tap-input"]').setValue("7");
    expect((w.props() as { modelValue: string }).modelValue).toBe("a+7-b");
  });

  it("可以从空位切成两个式子", async () => {
    const w = mountTap("x=1y=2", { splittable: true });
    await w.find('[data-test="tap-gaps"]').trigger("click");
    await w.find('[data-g="3"]').trigger("click");
    await w.find('[data-test="tap-split"]').trigger("click");
    expect(w.emitted("split")).toEqual([[["x=1", "y=2"]]]);
  });
});

describe("InkPad 多个式子", () => {
  beforeEach(() => {
    recognize.mockReset();
    const ctx = new Proxy({}, { get: () => () => undefined, set: () => true });
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as never);
    vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/png;base64,AAAA");
  });

  async function draw(w: VueWrapper, x: number, y: number): Promise<void> {
    const c = w.find('[data-test="ink-canvas"]');
    const at = (dx: number, dy: number) => ({ pointerId: 1, pointerType: "mouse", button: 0, clientX: x + dx, clientY: y + dy });
    await c.trigger("pointerdown", at(0, 0));
    await c.trigger("pointermove", at(20, 24));
    await c.trigger("pointerup", at(20, 24));
  }
  const reply = (latex: string) => ({
    latex, confidence: 0.9, doubtful: false, charged: 45,
    quote: { enabled: true, price: 45, balance: 400, trial_left: null },
  });

  it("两行各识别一次，合起来一行一个；没动过的不重复收费", async () => {
    recognize.mockResolvedValueOnce(reply("x=1")).mockResolvedValueOnce(reply("y=2")).mockResolvedValueOnce(reply("z=3"));
    const w = mount(InkPad, { props: { multi: true } });
    await flushPromises();
    await draw(w, 10, 10);
    await draw(w, 10, 100);
    const run = w.find('[data-test="ink-run"]');
    expect(run.text()).toContain("2 个式子");
    expect(run.text()).toContain("90 Credits");
    await run.trigger("click");
    await flushPromises();
    expect(w.findAll('[data-test="ink-read"]')).toHaveLength(2);
    await draw(w, 10, 200);
    expect(run.text()).toContain("45 Credits");
    await run.trigger("click");
    await flushPromises();
    expect(recognize).toHaveBeenCalledTimes(3);
    await w.find('[data-test="ink-use"]').trigger("click");
    expect(w.emitted("use")).toEqual([["x=1\ny=2\nz=3"]]);
  });

  it("结构式画不成点选编辑时，仍显示图和可改的源码", async () => {
    recognize.mockResolvedValueOnce(reply("\\chemfig{*6(-=-=-=)}"));
    const w = mount(InkPad, { props: { multi: true } });
    await flushPromises();
    await draw(w, 10, 10);
    await w.find('[data-test="ink-run"]').trigger("click");
    await flushPromises();
    expect(w.find('[data-test="ink-preview"] svg').exists()).toBe(true);
    expect((w.find('[data-test="ink-source"]').element as HTMLTextAreaElement).value).toContain("chemfig");
  });
});
