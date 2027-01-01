/**
 * v4.6.0：「你写骨架，AI 补间隙」作答单、新计费（每日免费、通行证）、手写识别含在题价里。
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

import { apiGet, apiPost, apiPut } from "@/api/client";
import { recognizeSolveInk } from "@/api/solve";
import SkeletonSheet from "@/components/solve/SkeletonSheet.vue";
import { inkIncludedLeft, setInkAttempt } from "@/composables/inkAllowance";
import { useSolveStore } from "@/stores/solve";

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

/** 陪写输入框很重（公式、手写、口述），这里只替身「写好一行、提交」。 */
const ComposerStub = defineComponent({
  props: { modelValue: { type: String, default: "" }, submitLabel: { type: String, default: "" } },
  emits: ["update:modelValue", "submit", "hint"],
  setup(props, { emit }) {
    return () =>
      h("div", { "data-test": "composer-stub" }, [
        h("span", { "data-test": "composer-label" }, props.submitLabel),
        h("button", {
          "data-test": "composer-write",
          onClick: () => emit("update:modelValue", "x = 3"),
        }),
        h("button", { "data-test": "composer-submit", onClick: () => emit("submit") }),
        h("button", { "data-test": "composer-hint", onClick: () => emit("hint") }),
      ]);
  },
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

const WRONG = line("\\lim \\cos 3x", {
  verdict: "wrong",
  hints: ["问题在求导这部分", "公式用错条件", "代 x=0 进去两边对不上"],
  was_wrong: true,
});

describe("SkeletonSheet", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.mocked(apiGet).mockReset();
    vi.mocked(apiPost).mockReset();
    vi.mocked(apiPut).mockReset();
    localStorage.removeItem("kbsite.solve.examMode");
  });

  it("每行一个点：绿成立、红推不出来、黄没看明白；空解答先讲怎么写", async () => {
    vi.mocked(apiGet).mockResolvedValueOnce(state([]));
    const empty = mountSheet();
    await flushPromises();
    expect(empty.find("[data-test='skeleton-empty']").text()).toContain("用你自己的方法写");
    empty.unmount();

    vi.mocked(apiGet).mockResolvedValueOnce(
      state([line("a"), WRONG, line("b", { verdict: "unsure", note: "这一行我没把握，先不算错" })]),
    );
    const wrapper = mountSheet();
    await flushPromises();
    expect(vi.mocked(apiGet)).toHaveBeenLastCalledWith("/solve/attempts/att-1/skeleton");
    const dots = wrapper.findAll(".skel__dot").map((d) => d.classes().find((c) => c.startsWith("skel__dot--")));
    expect(dots).toEqual(["skel__dot--ok", "skel__dot--wrong", "skel__dot--unsure"]);
    expect(wrapper.find("[data-test='skeleton-line-2']").text()).toContain("不算错");
  });

  it("v4.8.0 思路行：空心点、标「思路」、AI 回一句；不亮黄点、不给「补过程」", async () => {
    vi.mocked(apiGet).mockResolvedValueOnce(
      state([
        line("f(x)=2-\\frac{3}{x+2}"),
        line("然后判断单调性", { verdict: "idea", reply: "方向对。可以求导，也可以直接看分式怎么随 x 变。" }),
        line("求导吗？", { verdict: "idea", reply: "不求导也行：x 变大时，3/(x+2) 会怎样？" }),
        line("变小，会让整个分式变大", { exam_required: true, note: "考试要写清：x 增大时 x+2 增大，3/(x+2) 减小" }),
        line("看不懂的一行", { verdict: "unsure", reply: "这里我没看明白。可以写清楚是谁在变、怎么变，我再看。" }),
      ]),
    );
    const wrapper = mountSheet();
    await flushPromises();
    const dots = wrapper.findAll(".skel__dot").map((d) => d.classes().find((c) => c.startsWith("skel__dot--")));
    expect(dots).toEqual(["skel__dot--ok", "skel__dot--idea", "skel__dot--idea", "skel__dot--ok", "skel__dot--unsure"]);
    const idea = wrapper.find("[data-test='skeleton-line-2']");
    expect(idea.text()).toContain("思路");
    expect(idea.text()).not.toContain("不算错");
    expect(wrapper.find("[data-test='skeleton-reply-2']").text()).toContain("3/(x+2) 会怎样");
    expect(wrapper.find("[data-test='skeleton-expand-1']").exists()).toBe(false);
    expect(wrapper.find("[data-test='skeleton-expand-2']").exists()).toBe(false);
    expect(wrapper.find("[data-test='skeleton-expand-3']").exists()).toBe(true); // 推导行往上跳过思路行找到第 1 行
    expect(wrapper.find("[data-test='skeleton-reply-3']").exists()).toBe(false); // 成立的行不啰嗦
    expect(wrapper.find("[data-test='skeleton-reply-4']").text()).toContain("没看明白");
  });

  it("红点先给三级提示，看完才能看示范；用示范的写法替换这一行", async () => {
    vi.mocked(apiGet).mockResolvedValueOnce(state([line("a"), WRONG]));
    vi.mocked(apiPost).mockResolvedValueOnce({
      action: "fix",
      latex: "3\\cos 3x",
      why: "链式法则漏了 3",
      state: state([line("a"), { ...WRONG, shown: true }]),
    });
    vi.mocked(apiPut).mockResolvedValueOnce(state([line("a"), line("3\\cos 3x", { was_wrong: true, shown: true })]));
    const wrapper = mountSheet();
    await flushPromises();
    expect(wrapper.find("[data-test='skeleton-fix-1']").exists()).toBe(false);
    for (let i = 0; i < 3; i += 1) await wrapper.find("[data-test='skeleton-hint-1']").trigger("click");
    expect(wrapper.find("[data-test='skeleton-help-1']").text()).toContain("代 x=0 进去两边对不上");
    await wrapper.find("[data-test='skeleton-fix-1']").trigger("click");
    await flushPromises();
    expect(vi.mocked(apiPost)).toHaveBeenCalledWith(
      "/solve/attempts/att-1/skeleton/assist",
      { action: "fix", index: 1 },
      expect.anything(),
    );
    expect(wrapper.find("[data-test='skeleton-fixed-1']").text()).toContain("链式法则漏了 3");
    await wrapper.find("[data-test='skeleton-fixed-1'] button").trigger("click");
    await flushPromises();
    expect(vi.mocked(apiPut)).toHaveBeenCalledWith(
      "/solve/attempts/att-1/skeleton",
      { lines: ["a", "3\\cos 3x"] },
      expect.anything(),
    );
    expect(wrapper.find("[data-test='skeleton-notice']").text()).toContain("不算自己改对");
    expect(wrapper.find("[data-test='skeleton-count']").text()).not.toContain("自己改对");
  });

  it("写一行就交上整份解答；改一行时替换那一行", async () => {
    vi.mocked(apiGet).mockResolvedValueOnce(state([line("a")]));
    vi.mocked(apiPut)
      .mockResolvedValueOnce(state([line("a"), line("x = 3")]))
      .mockResolvedValueOnce(state([line("x = 3"), line("x = 3")]));
    const wrapper = mountSheet();
    await flushPromises();
    expect(wrapper.find("[data-test='composer-label']").text()).toBe("写下这一行");
    await wrapper.find("[data-test='composer-write']").trigger("click");
    await wrapper.find("[data-test='composer-submit']").trigger("click");
    await flushPromises();
    expect(vi.mocked(apiPut)).toHaveBeenLastCalledWith(
      "/solve/attempts/att-1/skeleton",
      { lines: ["a", "x = 3"] },
      expect.anything(),
    );
    await wrapper.find("[data-test='skeleton-edit-0']").trigger("click");
    expect(wrapper.find("[data-test='composer-label']").text()).toBe("改好第 1 行");
    await wrapper.find("[data-test='composer-write']").trigger("click");
    await wrapper.find("[data-test='composer-submit']").trigger("click");
    await flushPromises();
    expect(vi.mocked(apiPut)).toHaveBeenLastCalledWith(
      "/solve/attempts/att-1/skeleton",
      { lines: ["x = 3", "x = 3"] },
      expect.anything(),
    );
  });

  it("考场标准：标出期末要写的跳步；可以让 AI 补上", async () => {
    const jump = line("= 3", { skipped: true, exam_required: true, note: "要写出洛必达的求导过程", points: 2 });
    vi.mocked(apiGet).mockResolvedValueOnce(state([line("a"), jump]));
    vi.mocked(apiPost).mockResolvedValueOnce({
      action: "expand",
      inserted: 1,
      state: state([line("a"), line("3 \\cos 3x", { ai: true, by: "ai" }), { ...jump, exam_required: false }]),
    });
    const wrapper = mountSheet();
    await flushPromises();
    expect(wrapper.find("[data-test='skeleton-exam-1']").exists()).toBe(false);
    await wrapper.find("[data-test='skeleton-exam-toggle'] input").setValue(true);
    const band = wrapper.find("[data-test='skeleton-exam-1']");
    expect(band.text()).toContain("要写出洛必达的求导过程");
    expect(band.text()).toContain("约扣 2 分");
    expect(localStorage.getItem("kbsite.solve.examMode")).toBe("1");
    await band.findAll("button")[0]!.trigger("click");
    await flushPromises();
    expect(vi.mocked(apiPost)).toHaveBeenCalledWith(
      "/solve/attempts/att-1/skeleton/assist",
      { action: "expand", index: 1 },
      expect.anything(),
    );
    expect(wrapper.find("[data-test='skeleton-line-1']").text()).toContain("AI 补写");
    expect(wrapper.find("[data-test='skeleton-count']").text()).toContain("AI 补 1 行");
  });

  it("我觉得我是对的：复核改判就说清楚，并告诉退了多少", async () => {
    vi.mocked(apiGet).mockResolvedValueOnce(state([line("a"), WRONG]));
    vi.mocked(apiPost).mockResolvedValueOnce({
      overturned: true,
      reason: "用等价无穷小也成立。",
      refunded: 165,
      state: state([line("a"), { ...WRONG, verdict: "ok", by: "appeal" }], { refunded: true, appeals: 1 }),
    });
    const wrapper = mountSheet();
    await flushPromises();
    await wrapper.find("[data-test='skeleton-appeal-1']").trigger("click");
    await wrapper.find("[data-test='skeleton-appeal-form-1'] textarea").setValue("我用了等价无穷小");
    await wrapper.find("[data-test='skeleton-appeal-send']").trigger("click");
    await flushPromises();
    expect(vi.mocked(apiPost)).toHaveBeenCalledWith(
      "/solve/attempts/att-1/skeleton/appeal",
      { index: 1, reason: "我用了等价无穷小" },
      expect.anything(),
    );
    const notice = wrapper.find("[data-test='skeleton-notice']").text();
    expect(notice).toContain("是我判错了");
    expect(notice).toContain("165 Credits");
  });

  it("给个方向只问一个问题；交卷后显示汇总并通知外层", async () => {
    const two = state([line("a"), line("b", { was_wrong: true })]);
    vi.mocked(apiGet).mockResolvedValueOnce(two);
    vi.mocked(apiPost)
      .mockResolvedValueOnce({ action: "direction", text: "分子分母都趋于 0，你想到什么？", state: two })
      .mockResolvedValueOnce({
        summary: {
          own_lines: 2,
          ai_lines: 0,
          self_fixed: 1,
          wrong_left: 0,
          exam_notes: [{ line: 2, note: "写出求导过程", points: 2 }],
          keys: [],
          comment_md: "写得好。",
          graded: true,
        },
        complete: { attempt_id: "att-1", steps_total: 1, correct: 1, incorrect: 0, uncertain: 0, already_completed: false },
      });
    const wrapper = mountSheet();
    await flushPromises();
    await wrapper.find("[data-test='composer-hint']").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test='skeleton-direction']").text()).toContain("你想到什么");
    await wrapper.find("[data-test='skeleton-finish']").trigger("click");
    await flushPromises();
    const summary = wrapper.find("[data-test='skeleton-summary']").text();
    expect(summary).toContain("自己改对了 1 处");
    expect(summary).toContain("写出求导过程");
    expect(wrapper.emitted("finished")).toHaveLength(1);
    expect(wrapper.find("[data-test='composer-stub']").exists()).toBe(false);
    expect(wrapper.find("[data-test='skeleton-direction']").exists()).toBe(false);
    await wrapper.find("[data-test='skeleton-next']").trigger("click");
    expect(wrapper.emitted("next")).toHaveLength(1);
    expect(wrapper.find("[data-test='skeleton-go-correct']").exists()).toBe(false);
  });

  it("中文只在 \\text{} 里的行按公式排；整句中文当文字，$…$ 照样排成公式，不露 LaTeX 源码", async () => {
    vi.mocked(apiGet).mockResolvedValueOnce(
      state([
        line("\\text{仍是 } \\tfrac{0}{0} \\text{ 型}", { ai: true, by: "ai" }),
        line("两边对 $x$ 求导"),
      ]),
    );
    const wrapper = mountSheet();
    await flushPromises();
    const first = wrapper.find("[data-test='skeleton-line-0'] .skel__tex");
    expect(first.html()).toContain("katex");
    expect(first.text()).not.toContain("\\text");
    const second = wrapper.find("[data-test='skeleton-line-1'] .skel__tex");
    expect(second.text()).toContain("两边对");
    expect(second.html()).toContain("katex");
    expect(second.text()).not.toContain("$");
  });

  it("自己把红点改绿：明确告诉学生「改对了」", async () => {
    vi.mocked(apiGet).mockResolvedValueOnce(state([WRONG]));
    vi.mocked(apiPut).mockResolvedValueOnce(state([line("x = 3", { was_wrong: true })]));
    const wrapper = mountSheet();
    await flushPromises();
    expect(wrapper.find("[data-test='skeleton-line-0']").text()).toContain("推不出来");
    expect(wrapper.find("[data-test='skeleton-finish-warn']").text()).toContain("还有 1 行红点");
    await wrapper.find("[data-test='skeleton-edit-0']").trigger("click");
    await wrapper.find("[data-test='composer-write']").trigger("click");
    await wrapper.find("[data-test='composer-submit']").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test='skeleton-notice']").text()).toContain("改对了");
    expect(wrapper.find("[data-test='skeleton-count']").text()).toContain("自己改对 1 处");
    expect(wrapper.find("[data-test='skeleton-finish-warn']").exists()).toBe(false);
  });

  it("重新打开交过卷的题：说清楚已经交卷，给「再来一道」和「去改错题」", async () => {
    vi.mocked(apiGet).mockResolvedValueOnce(state([line("a"), WRONG], { finished: true }));
    const wrapper = mountSheet();
    await flushPromises();
    expect(wrapper.find("[data-test='skeleton-finished']").text()).toContain("已经交卷");
    expect(wrapper.find("[data-test='composer-stub']").exists()).toBe(false);
    await wrapper.find("[data-test='skeleton-next']").trigger("click");
    await wrapper.find("[data-test='skeleton-go-correct']").trigger("click");
    expect(wrapper.emitted("next")).toHaveLength(1);
    expect(wrapper.emitted("correct")).toHaveLength(1);
  });
});

describe("计费与手写识别", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.mocked(apiGet).mockReset();
    vi.mocked(apiPost).mockReset();
    setInkAttempt(null);
  });

  it("store：拉今天的免费题、买通行证、骨架交卷写进汇总", async () => {
    const billing = {
      trial: false,
      daily_free: 2,
      free_left: 1,
      prices: { practice: 165, correction: 165, ink: 46 },
      ink_included: 5,
      balance: 20000,
      pass: null,
      pass_offer: { enabled: true, days: 14, daily_cap: 20, price: 9000 },
    };
    vi.mocked(apiGet).mockResolvedValueOnce(billing);
    const store = useSolveStore();
    await store.loadBilling();
    expect(vi.mocked(apiGet)).toHaveBeenCalledWith("/solve/billing");
    expect(store.billing?.free_left).toBe(1);
    vi.mocked(apiPost).mockResolvedValueOnce({
      bought: { expires_at: "2027-01-14T00:00:00+00:00", days: 14, daily_cap: 20, credits: 9000 },
      billing: { ...billing, balance: 11000, pass: { expires_at: "2027-01-14T00:00:00+00:00", daily_cap: 20, days: 14, used_today: 0, left_today: 20 } },
    });
    expect(await store.buyPass()).toBe(true);
    expect(vi.mocked(apiPost)).toHaveBeenCalledWith("/solve/pass", {});
    expect(store.billing?.pass?.left_today).toBe(20);
    store.applySkeletonFinish({
      attempt_id: "att-1",
      steps_total: 1,
      correct: 1,
      incorrect: 0,
      uncertain: 0,
      already_completed: false,
    });
    expect(store.summary?.correct).toBe(1);
  });

  it("做题时的手写识别带上 attempt_id，并记下这道题还剩几次赠送", async () => {
    vi.mocked(apiPost).mockResolvedValue({
      latex: "x",
      confidence: 0.9,
      doubtful: false,
      charged: 0,
      included_left: 4,
      quote: { enabled: true, price: 46, balance: 100, trial_left: null },
    });
    setInkAttempt("att-9");
    await recognizeSolveInk("data:image/png;base64,AAAA");
    expect(vi.mocked(apiPost)).toHaveBeenLastCalledWith(
      "/solve/ink",
      { image: "data:image/png;base64,AAAA", attempt_id: "att-9" },
      expect.anything(),
    );
    expect(inkIncludedLeft.value).toBe(4);
    setInkAttempt(null);
    await recognizeSolveInk("data:image/png;base64,AAAA");
    expect(vi.mocked(apiPost)).toHaveBeenLastCalledWith(
      "/solve/ink",
      { image: "data:image/png;base64,AAAA" },
      expect.anything(),
    );
  });
});
