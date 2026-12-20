// @vitest-environment jsdom
// happy-dom 的 <form>.nextSibling 恒为错值，Vue 卸载含表单的片段会报错；真实浏览器与 jsdom 都正常。
/**
 * V2.3.0 微项目学生端门禁：三幕能走通、画布三种操作等价、求助与收费说清楚、
 * 断网与并发不丢作答。
 */
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter, type Router } from "vue-router";

vi.mock("naive-ui", () => ({ NSpin: { template: "<i class='spin' />" } }));

const api = vi.hoisted(() => ({
  fetchMicro: vi.fn(),
  fetchRun: vi.fn(),
  startRun: vi.fn(),
  savePrediction: vi.fn(),
  saveThread: vi.fn(),
  checkThread: vi.fn(),
  checkStep: vi.fn(),
  revealStepAnswer: vi.fn(),
  deferStep: vi.fn(),
  askHelp: vi.fn(),
  openDemo: vi.fn(),
  deliver: vi.fn(),
  reportMicro: vi.fn(),
  streamCoach: vi.fn(),
  listMicros: vi.fn(),
  fetchFacets: vi.fn(),
  fetchMyPbl: vi.fn(),
  fetchPaths: vi.fn(),
  fetchReviews: vi.fn(),
  rateReview: vi.fn(),
  checkRetry: vi.fn(),
  fetchPath: vi.fn(),
  requestPathReview: vi.fn(),
}));
vi.mock("@/api/pbl", async (original) => ({
  ...(await original<typeof import("@/api/pbl")>()),
  ...api,
}));

import { ApiError } from "@/api/client";
import type { MicroCard, MicroDetail, OpenStep, Run, StepFace } from "@/api/pbl";
import CoachRail from "@/components/pbl/CoachRail.vue";
import PlotBoard from "@/components/pbl/PlotBoard.vue";
import StepAnswerPanel from "@/components/pbl/StepAnswer.vue";
import StepInput from "@/components/pbl/StepInput.vue";
import ThreadCanvas from "@/components/pbl/ThreadCanvas.vue";
import PblLibraryView from "@/views/PblLibraryView.vue";
import PblMicroView from "@/views/PblMicroView.vue";
import PblPathView from "@/views/PblPathView.vue";
import PblReviewView from "@/views/PblReviewView.vue";

const T = (name: string): string => `[data-test="${name}"]`;

const HEAD: MicroDetail = {
  code: "demo",
  title: "奶茶定价",
  hook: "涨一块钱会怎样",
  question: "奶茶涨一块钱，赚得更多还是更少？",
  scenario_md: "店里每天卖 **200** 杯。",
  subject: "高等数学",
  dimension_label: "模型构建",
  difficulty_label: "入门",
  minutes: 20,
  tags: [],
  knowledge: [{ name: "弹性", brief: "涨 1% 时销量跌百分之几" }],
  step_count: 2,
  source: { title: "某竞赛", ref: "2020-C", url: "https://example.org", license: "", tier: "A", attribution: "" },
  active: null,
  last_completed: null,
  completed_count: 0,
  related: [],
  copyright_contact: "copyright@example.org",
};

const CARDS = [
  { id: "aa", title: "量出销量变化", detail: "看两天的数据" },
  { id: "bb", title: "算弹性", detail: "相对变化之比" },
  { id: "cc", title: "查天气", detail: "看看哪天下雨" },
];

function step(over: Partial<OpenStep> = {}): OpenStep {
  return {
    id: "s1",
    kind: "numeric",
    title: "算弹性",
    prompt_md: "弹性是多少？",
    block_title: "算弹性",
    hint_levels: 4,
    fields: [{ id: "e", label: "", unit: "" }],
    locked: false,
    status: "open",
    attempts: 0,
    answer: null,
    hints: [],
    can_defer: false,
    success_md: "",
    ...over,
  };
}

function makeRun(over: Partial<Run> = {}): Run {
  return {
    id: "run-1",
    status: "active",
    act: 2,
    prediction: "会更少",
    self_ratings: {},
    thread: {
      intro: "把卡片排成一条路。",
      cards: CARDS,
      placed: [],
      excluded: [],
      pinned: [],
      checks: 0,
      passed: false,
      whys: [],
    },
    steps: [],
    ready_to_deliver: false,
    delivery_prompt: "一句话说清楚",
    delivery: "",
    delivery_tier: null,
    help_count: 0,
    demo_ready: false,
    demo_after: 3,
    coach_log: [],
    completed_at: null,
    micro: HEAD,
    demo: { unlocked: false, price: 12, free_left: 1 },
    ...over,
  };
}

function card(code: string, over: Partial<MicroCard> = {}): MicroCard {
  return {
    ...HEAD,
    dimension: "model",
    difficulty: "intro",
    lang: "zh",
    knowledge: ["弹性"],
    source: "",
    progress: "new",
    act: 0,
    mastery: null,
    code,
    question: `问题 ${code}`,
    ...over,
  } as MicroCard;
}

async function makeRouter(at = "/app/project"): Promise<Router> {
  const stub = { template: "<div/>" };
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/app/project", name: "project", component: stub },
      { path: "/app/project/m/:code", name: "pbl-micro", component: stub },
      { path: "/app/project/path/:code", name: "pbl-path", component: stub },
      { path: "/app/project/review", name: "pbl-review", component: stub },
      { path: "/app/project/workbench", name: "project-workbench", component: stub },
      { path: "/subscription", name: "subscription", component: stub },
      { path: "/s/:slug/n/:nodeId", name: "doc", component: stub },
    ],
  });
  await router.push(at);
  return router;
}

async function openMicro(): Promise<VueWrapper> {
  const router = await makeRouter("/app/project/m/demo");
  const wrapper = mount(PblMicroView, {
    props: { code: "demo" },
    global: { plugins: [router], stubs: { Teleport: true } },
  });
  await flushPromises();
  return wrapper;
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.resetAllMocks();
  localStorage.clear();
  api.fetchMicro.mockResolvedValue(structuredClone(HEAD));
  api.saveThread.mockResolvedValue(undefined);
  api.fetchFacets.mockResolvedValue({
    total: 2, subjects: [{ value: "高等数学", label: "高等数学", count: 2 }],
    dimensions: [], difficulties: [], langs: [],
    knowledge: [{ value: "弹性", label: "弹性", count: 2, mastery: "yellow" }],
  });
  api.fetchMyPbl.mockResolvedValue({
    active: [], mastery: [], completed: 0, due_count: 0, retry_count: 0,
  });
  api.fetchPaths.mockResolvedValue({ items: [] });
});

describe("三幕走通", () => {
  it("预判 → 排思路 → 落子 → 交付，最后把预判和交付摆在一起", async () => {
    const solved = makeRun({ act: 3, steps: [step(), { id: "s2", title: "下结论", block_title: "", locked: true }] });
    api.startRun.mockResolvedValue(makeRun({ act: 1, thread: null }));
    api.savePrediction.mockResolvedValue(makeRun());
    api.checkThread
      .mockResolvedValueOnce({ passed: false, code: "gap", ask: "弹性要用到什么数据？", at: 0, card: "bb" })
      .mockResolvedValueOnce({ passed: true, code: "", ask: "", at: null, card: null, session: solved });
    api.checkStep
      .mockResolvedValueOnce({ verdict: "incorrect", passed: false, ask: "分子分母放对了吗？", wrong: ["e"], tier: "", can_defer: false })
      .mockResolvedValueOnce({
        verdict: "correct", passed: true, ask: "", wrong: [], tier: "",
        session: makeRun({ act: 3, ready_to_deliver: true, steps: [step({ status: "done", answer: { e: "-1.6" }, success_md: "涨价会让收入下降" })] }),
      });
    api.deliver
      .mockResolvedValueOnce({ completed: false, tier: "vague", ask: "凭什么这么说？" })
      .mockResolvedValueOnce({
        completed: true, tier: "ok", ask: "", grade: "green",
        session: makeRun({
          status: "completed", act: 4, delivery: "弹性大于 1，所以不该涨", prediction: "会更少",
          summary: {
            knowledge: [{ name: "弹性", brief: "弹性 $E=-\\frac{dQ}{dP}\\frac{P}{Q}$ 衡量敏感程度。", before: "new", after: "green", next_review: "2026-12-20T00:00:00Z", chapters: [{ space: "微积分", slug: "calc", path: "a.md", title: "弹性分析", node_id: "n1" }] }],
            sample: "参考说法", next: [card("next", { reason: "换个场景再用一次" })], path: null,
          },
        }),
      });

    const w = await openMicro();
    expect(w.find(T("pbl-scenario")).text()).toContain("200");
    expect(w.find(T("pbl-start")).attributes("disabled")).toBeDefined();
    await w.find(T("pbl-guess")).setValue("会更少");
    await w.find('input[value="new"]').setValue(true);
    await w.find("form").trigger("submit");
    await flushPromises();
    expect(api.savePrediction).toHaveBeenCalledWith("run-1", { text: "会更少", ratings: { 弹性: "new" } });

    await w.find(T("pbl-append-bb")).trigger("click");
    await w.find(T("pbl-check-thread")).trigger("click");
    await flushPromises();
    expect(w.find(T("pbl-ask")).text()).toContain("弹性要用到什么数据");
    expect(w.find(T("pbl-slot-0")).text()).toContain("这里接不上");
    // 改动画布以后，上一次的判定语不再挂着。
    await w.find(T("pbl-append-aa")).trigger("click");
    expect(w.find(T("pbl-ask")).exists()).toBe(false);
    await w.find(T("pbl-check-thread")).trigger("click");
    await flushPromises();

    expect(w.text()).toContain("下结论");
    await w.find(T("pbl-field-e")).setValue("1.6");
    await w.find(T("pbl-check-step")).trigger("click");
    await flushPromises();
    expect(w.find(T("pbl-ask")).text()).toContain("分子分母");
    expect(w.find(T("pbl-field-e")).attributes("aria-invalid")).toBe("true");
    await w.find(T("pbl-field-e")).setValue("-1.6");
    // 一改就撤掉红标：它说的是上一次的答案。
    expect(w.find(T("pbl-field-e")).attributes("aria-invalid")).toBe("false");
    await w.find(T("pbl-check-step")).trigger("click");
    await flushPromises();
    expect(w.text()).toContain("涨价会让收入下降");

    await w.find(T("pbl-closing")).setValue("不该涨");
    await w.find(T("pbl-deliver")).trigger("submit");
    await flushPromises();
    expect(w.find(T("pbl-ask")).text()).toContain("凭什么");
    await w.find(T("pbl-closing")).setValue("弹性大于 1，所以不该涨");
    await w.find(T("pbl-deliver")).trigger("submit");
    await flushPromises();
    const summary = w.find(T("pbl-summary")).text();
    expect(summary).toContain("会更少");
    expect(summary).toContain("弹性大于 1");
    expect(w.text()).toContain("弹性分析");
    expect(w.find(".gain__brief .katex").exists()).toBe(true);
    expect(w.find(".gain__brief").text()).not.toContain("\\frac");
    const chapterLink = w.find(".gain__links a");
    expect(chapterLink.exists()).toBe(true);
    expect(chapterLink.attributes("href")).toBe("/s/calc/n/n1");
    expect(chapterLink.text()).toContain("弹性分析");
    expect(w.find(T("pbl-card-next")).exists()).toBe(true);
    w.unmount();
  });

  it("没检查的作答留在本机，重新打开还在；通过后清掉", async () => {
    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 3 } });
    api.fetchRun.mockImplementation(() => Promise.resolve(makeRun({ act: 3, steps: [step()] })));
    let w = await openMicro();
    await w.find(T("pbl-field-e")).setValue("3/4");
    w.unmount();
    w = await openMicro();
    expect((w.find(T("pbl-field-e")).element as HTMLInputElement).value).toBe("3/4");
    api.checkStep.mockResolvedValue({
      verdict: "correct", passed: true, ask: "", wrong: [], tier: "",
      session: makeRun({ act: 3, ready_to_deliver: true, steps: [step({ status: "done" })] }),
    });
    await w.find(T("pbl-check-step")).trigger("click");
    await flushPromises();
    expect(Object.keys(localStorage).filter((k) => k.startsWith("kbsite.pbl.draft"))).toEqual([]);
    w.unmount();
  });

  it("另一个窗口已经推进了：提示并对齐到最新进度", async () => {
    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 3 } });
    api.fetchRun
      .mockResolvedValueOnce(makeRun({ act: 3, steps: [step()] }))
      .mockResolvedValueOnce(makeRun({ act: 3, ready_to_deliver: true, steps: [step({ status: "done" })] }));
    api.checkStep.mockRejectedValue(new ApiError("这一步已经完成，进度已更新", 40900, null, 409));
    const w = await openMicro();
    await w.find(T("pbl-field-e")).setValue("1");
    await w.find(T("pbl-check-step")).trigger("click");
    await flushPromises();
    expect(w.find(T("pbl-error")).text()).toContain("进度已更新");
    expect(w.find(T("pbl-closing")).exists()).toBe(true);
    w.unmount();
  });

  it("第二幕求助：先存画布再要提示，落定的卡同步到画布", async () => {
    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 2 } });
    api.fetchRun.mockResolvedValue(makeRun());
    api.askHelp.mockResolvedValue({
      level: 3, text: "帮你落定了一张。", step: null, exhausted: false, card: "aa", at: 0, help_count: 4, demo_ready: true,
      thread: { placed: ["aa"], excluded: [], pinned: ["aa"], checks: 0, passed: false },
    });
    const w = await openMicro();
    await w.find(T("pbl-aside-cc")).trigger("click");
    await w.find(T("pbl-open-coach")).trigger("click");
    await flushPromises();
    await w.find(T("pbl-help")).trigger("click");
    await flushPromises();
    expect(api.saveThread).toHaveBeenCalledWith("run-1", { placed: [], excluded: ["cc"] });
    expect(api.saveThread.mock.invocationCallOrder[0]).toBeLessThan(api.askHelp.mock.invocationCallOrder[0]);
    expect(w.find(T("pbl-placed-aa")).text()).toContain("提示帮你落定的");
    expect(w.find(T("pbl-hints")).text()).toContain("落定了一张");
    w.unmount();
  });

  it("第二幕是单栏全屏工作区，题目概况与问教练为可折叠悬浮面板", async () => {
    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 2 } });
    api.fetchRun.mockResolvedValue(makeRun());
    const w = await openMicro();
    expect(w.find(".micro__rail").exists()).toBe(false);
    expect(w.find(".micro__layout").exists()).toBe(true);
    expect(w.find(T("pbl-floating-scenario")).exists()).toBe(false);

    await w.find(T("pbl-open-scenario")).trigger("click");
    expect(w.find(T("pbl-floating-scenario")).text()).toContain("200");
    await w.find(T("pbl-floating-scenario-collapse")).trigger("click");
    expect(w.find(T("pbl-floating-scenario")).classes()).toContain("pbl-float--collapsed");
    await w.find(T("pbl-floating-scenario-collapse")).trigger("click");
    expect(w.find(T("pbl-floating-scenario")).classes()).not.toContain("pbl-float--collapsed");
    await w.find(T("pbl-floating-scenario-close")).trigger("click");
    expect(w.find(T("pbl-floating-scenario")).exists()).toBe(false);

    await w.find(T("pbl-open-coach")).trigger("click");
    expect(w.find(T("pbl-floating-coach")).exists()).toBe(true);
    expect(w.find(T("pbl-help")).exists()).toBe(true);
    await w.find(T("pbl-floating-coach-close")).trigger("click");
    expect(w.find(T("pbl-floating-coach")).exists()).toBe(false);
    w.unmount();
  });

  it("提交通过后把下一个可作答输入框滚到视口中间", async () => {
    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 3 } });
    const first = step();
    const next = step({ id: "s2", title: "下一步", prompt_md: "下一步怎么算？" });
    api.fetchRun.mockResolvedValue(
      makeRun({ act: 3, steps: [first, { id: "s2", title: "下一步", block_title: "", locked: true }] }),
    );
    api.checkStep.mockResolvedValue({
      verdict: "correct",
      passed: true,
      ask: "",
      wrong: [],
      tier: "",
      session: makeRun({
        act: 3,
        steps: [step({ status: "done", answer: { e: "1.6" }, success_md: "对了" }), next],
      }),
    });
    const spy = vi.fn();
    const original = HTMLElement.prototype.scrollIntoView;
    HTMLElement.prototype.scrollIntoView = spy;
    try {
      const w = await openMicro();
      await w.find(T("pbl-field-e")).setValue("1.6");
      await w.find(T("pbl-check-step")).trigger("click");
      await flushPromises();
      expect(spy).toHaveBeenCalled();
      const target = spy.mock.contexts.at(-1) as HTMLElement | undefined;
      expect(target?.tagName).toBe("INPUT");
      expect(target?.closest('[data-step="s2"]')).not.toBeNull();
      expect(spy.mock.calls.at(-1)?.[0]).toMatchObject({ block: "center" });
      w.unmount();
    } finally {
      HTMLElement.prototype.scrollIntoView = original;
    }
  });

  it("微项目下线时给出去处，不白屏", async () => {
    api.fetchMicro.mockRejectedValue(new ApiError("这个微项目已经下线", 40400, null, 404));
    const w = await openMicro();
    expect(w.find('[role="alert"]').text()).toContain("已经下线");
    expect(w.text()).toContain("回到问题库");
    w.unmount();
  });
});

describe("ThreadCanvas", () => {
  const thread = makeRun().thread!;
  function canvas(placed: string[], excluded: string[] = [], pinned: string[] = []) {
    return mount(ThreadCanvas, { props: { thread: { ...thread, pinned }, placed, excluded } });
  }
  const last = (w: VueWrapper): unknown => w.emitted("change")?.at(-1);

  it("点卡再点落点、按钮、拖放，三种操作结果一致", async () => {
    const tap = canvas(["aa", "bb"]);
    await tap.find(`${T("pbl-tray-cc")} .canvas__face`).trigger("click");
    expect(tap.find('[role="status"]').text()).toContain("查天气");
    await tap.find(T("pbl-slot-1")).trigger("click");
    expect(last(tap)).toEqual([["aa", "cc", "bb"], []]);

    const drag = canvas(["aa", "bb"]);
    await drag.find(T("pbl-tray-cc")).trigger("dragstart");
    await drag.find(T("pbl-slot-1")).trigger("drop");
    expect(last(drag)).toEqual([["aa", "cc", "bb"], []]);

    const button = canvas(["aa", "bb"]);
    await button.find(T("pbl-append-cc")).trigger("click");
    expect(last(button)).toEqual([["aa", "bb", "cc"], []]);
  });

  it("往后挪一张卡，落点不差一位", async () => {
    const w = canvas(["aa", "bb", "cc"]);
    await w.find(`${T("pbl-placed-aa")} .canvas__face`).trigger("click");
    await w.find(T("pbl-slot-2")).trigger("click");
    expect(last(w)).toEqual([["bb", "aa", "cc"], []]);
  });

  it("从「用不上」拿回来再放进思路，不会同时出现在两处", async () => {
    const w = canvas(["aa"], ["cc"]);
    expect(w.find(T("pbl-tray-cc")).exists()).toBe(false);
    await w.find('button[aria-label*="拿回来"]').trigger("click");
    expect(last(w)).toEqual([["aa"], []]);
  });

  it("提示落定的卡拿不走；页面上不透露哪张是干扰项", () => {
    const w = canvas(["aa"], [], ["aa"]);
    expect(w.find(T("pbl-placed-aa")).text()).not.toContain("取下");
    expect(w.html()).not.toMatch(/decoy|干扰/);
  });

  it("拖到滚动容器下边缘时自动向下滚动，结束拖动后停止", async () => {
    const scroller = document.createElement("div");
    scroller.style.height = "200px";
    scroller.style.overflowY = "auto";
    document.body.appendChild(scroller);
    Object.defineProperty(scroller, "scrollHeight", { configurable: true, value: 1200 });
    Object.defineProperty(scroller, "clientHeight", { configurable: true, value: 200 });
    scroller.getBoundingClientRect = () =>
      ({ top: 0, bottom: 200, left: 0, right: 500, width: 500, height: 200, x: 0, y: 0, toJSON() {} }) as DOMRect;
    const w = mount(ThreadCanvas, {
      props: { thread: thread, placed: [], excluded: [] },
      attachTo: scroller,
    });
    try {
      await w.find(T("pbl-tray-cc")).trigger("dragstart", { clientY: 196 });
      await new Promise((resolve) => setTimeout(resolve, 40));
      expect(scroller.scrollTop).toBeGreaterThan(0);
      const afterDrag = scroller.scrollTop;
      await w.find(T("pbl-tray-cc")).trigger("dragend");
      await new Promise((resolve) => setTimeout(resolve, 40));
      expect(scroller.scrollTop).toBe(afterDrag);
    } finally {
      w.unmount();
      scroller.remove();
    }
  });
});

describe("步骤看答案", () => {
  it("先点看答案只出现二次确认；取消不请求，确认后才请求并展开", async () => {
    const w = mount(StepAnswerPanel, {
      props: { runId: "run-1", step: step(), price: 2 },
    });
    api.revealStepAnswer.mockResolvedValue({
      answer_md: "**参考答案**\n\n- 弹性是 -1.6",
      credits: 2,
      session: makeRun(),
    });
    await w.find(T("pbl-answer-s1")).trigger("click");
    expect(api.revealStepAnswer).not.toHaveBeenCalled();
    expect(w.find(T("pbl-answer-confirm-s1")).text()).toContain("2 Credits");
    expect(w.find(T("pbl-answer-confirm-s1")).text()).toContain("不会替你提交作答");
    await w.find(T("pbl-answer-cancel-s1")).trigger("click");
    expect(w.find(T("pbl-answer-confirm-s1")).exists()).toBe(false);

    await w.find(T("pbl-answer-s1")).trigger("click");
    await w.find(T("pbl-answer-confirm-btn-s1")).trigger("click");
    await flushPromises();
    expect(api.revealStepAnswer).toHaveBeenCalledWith("run-1", "s1");
    expect(w.emitted("revealed")).toBeTruthy();
    await w.setProps({
      step: step({ answer_viewed: true, answer_md: "**参考答案**\n\n- 弹性是 -1.6" }),
    });
    expect(w.find(T("pbl-answer-md-s1")).text()).toContain("弹性是 -1.6");
    await w.find(T("pbl-answer-s1")).trigger("click");
    expect(w.find(T("pbl-answer-md-s1")).exists()).toBe(false);
    w.unmount();
  });

  it("确认后请求失败就在确认框内说明，不展开空答案", async () => {
    api.revealStepAnswer.mockRejectedValue(
      new ApiError("查看这一步的答案需要 2 Credits，余额不足", 40314, null, 403),
    );
    const w = mount(StepAnswerPanel, {
      props: { runId: "run-1", step: step(), price: 2 },
    });
    await w.find(T("pbl-answer-s1")).trigger("click");
    await w.find(T("pbl-answer-confirm-btn-s1")).trigger("click");
    await flushPromises();
    expect(w.find(".step-answer__error").text()).toContain("余额不足");
    expect(w.emitted("error")?.[0]?.[0]).toContain("余额不足");
    expect(w.find(T("pbl-answer-md-s1")).exists()).toBe(false);
    w.unmount();
  });

  it("微项目当前步骤：首次确认后展示答案，未来步骤没有看答案按钮", async () => {
    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 3 } });
    const current = step();
    const locked = { id: "s2", title: "未来的步骤", block_title: "", locked: true as const };
    api.fetchRun.mockResolvedValue(makeRun({ act: 3, steps: [current, locked] }));
    const revealed = step({
      answer_viewed: true,
      answer_md: "**参考答案**\n\n- 弹性是 -1.6",
    });
    api.revealStepAnswer.mockResolvedValue({
      answer_md: revealed.answer_md,
      credits: 0,
      session: makeRun({ act: 3, steps: [revealed, locked] }),
    });
    const w = await openMicro();
    expect(w.find(T("pbl-answer-s2")).exists()).toBe(false);
    await w.find(T("pbl-answer-s1")).trigger("click");
    expect(api.revealStepAnswer).not.toHaveBeenCalled();
    await w.find(T("pbl-answer-confirm-btn-s1")).trigger("click");
    await flushPromises();
    expect(w.find(T("pbl-answer-md-s1")).text()).toContain("弹性是 -1.6");
    w.unmount();
  });
});

describe("作答输入", () => {
  const face = (over: Partial<StepFace>): StepFace => ({
    id: "s", kind: "choice", title: "题", prompt_md: "", block_title: "", hint_levels: 0, ...over,
  });

  it("单选换选、多选累加", async () => {
    const options = [{ id: "x", text: "甲" }, { id: "y", text: "乙" }];
    const single = mount(StepInput, { props: { step: face({ options }), modelValue: ["x"] } });
    await single.find(T("pbl-option-y")).trigger("change");
    expect(single.emitted("update:modelValue")?.[0]).toEqual([["y"]]);
    const multi = mount(StepInput, { props: { step: face({ options, multi: true }), modelValue: ["x"] } });
    await multi.find(T("pbl-option-y")).trigger("change");
    expect(multi.emitted("update:modelValue")?.[0]).toEqual([["x", "y"]]);
  });

  it("表格只有挖空的格子能填，键是「行-列」", async () => {
    const w = mount(StepInput, {
      props: {
        step: face({
          kind: "table", corner: "", columns: ["一", "二"],
          rows: [{ label: "甲", cells: [{ given: 3 }, { blank: true }] }],
        }),
        modelValue: null,
      },
    });
    expect(w.findAll("input")).toHaveLength(1);
    await w.find(T("pbl-cell-0-1")).setValue("7");
    expect(w.emitted("update:modelValue")?.[0]).toEqual([{ "0-1": "7" }]);
  });

  it("图表点可用方向键移动：吸附步长、不越界、锁定的轴不动", async () => {
    const plot = face({
      kind: "plot",
      x: { min: 0, max: 10, step: 0.5, label: "天" },
      y: { min: 0, max: 4, step: 1, label: "量" },
      handles: [
        { id: "p", label: "P", start: [1, 4], lock: "" },
        { id: "q", label: "Q", start: [2, 0], lock: "x" },
      ],
    });
    const w = mount(PlotBoard, { props: { step: plot, modelValue: {} } });
    await w.find(T("pbl-handle-p")).trigger("keydown", { key: "ArrowRight" });
    expect(w.emitted("update:modelValue")?.[0]).toEqual([{ p: [1.5, 4], q: [2, 0] }]);
    await w.find(T("pbl-handle-p")).trigger("keydown", { key: "ArrowUp" });
    expect(w.emitted("update:modelValue")?.[1]).toEqual([{ p: [1, 4], q: [2, 0] }]);
    await w.find(T("pbl-handle-q")).trigger("keydown", { key: "ArrowLeft" });
    expect(w.emitted("update:modelValue")?.[2]).toEqual([{ p: [1, 4], q: [2, 0] }]);
    expect(w.find(T("pbl-plot-x-q")).exists()).toBe(false);
    await w.find(T("pbl-plot-y-q")).setValue("2.4");
    expect(w.emitted("update:modelValue")?.at(-1)).toEqual([{ p: [1, 4], q: [2, 2] }]);
  });
});

describe("求助栏", () => {
  async function rail(run: Run): Promise<VueWrapper> {
    const router = await makeRouter();
    return mount(CoachRail, {
      props: { run, hints: [], exhausted: false, helping: false },
      global: { plugins: [router] },
    });
  }

  it("示范要先自己试过；花 Credits 前先报价再确认", async () => {
    const early = await rail(makeRun());
    expect(early.find(T("pbl-demo-wait")).text()).toContain("再看 3 次提示");
    expect(early.find(T("pbl-demo")).exists()).toBe(false);

    api.openDemo.mockResolvedValue({ demo_md: "另一家店的例子", free: false, credits: 12 });
    const w = await rail(makeRun({ demo_ready: true, demo: { unlocked: false, price: 12, free_left: 0 } }));
    expect(w.find(T("pbl-demo-price")).text()).toContain("12 Credits");
    await w.find(T("pbl-demo")).trigger("click");
    expect(api.openDemo).not.toHaveBeenCalled();
    await w.find(T("pbl-demo")).trigger("click");
    await flushPromises();
    expect(api.openDemo).toHaveBeenCalledTimes(1);
    expect(w.find(T("pbl-demo-text")).text()).toContain("另一家店的例子");
    // 再点只是收起 / 展开，不会再请求一次。
    await w.find(T("pbl-demo")).trigger("click");
    await w.find(T("pbl-demo")).trigger("click");
    expect(api.openDemo).toHaveBeenCalledTimes(1);
  });

  it("教练没答成：说明原因，并把问题还给输入框", async () => {
    api.streamCoach.mockImplementation(async function* () {
      throw new ApiError("这个微项目里已经问了 20 次", 42900, null, 429);
    });
    const w = await rail(makeRun());
    await w.find(T("pbl-coach-input")).setValue("为什么先算这个？");
    await w.find("form").trigger("submit");
    await flushPromises();
    expect(w.text()).toContain("已经问了 20 次");
    expect((w.find(T("pbl-coach-input")).element as HTMLTextAreaElement).value).toBe("为什么先算这个？");
  });

  it("教练逐字回答", async () => {
    api.streamCoach.mockImplementation(async function* () {
      yield { type: "delta", text: "你觉得" };
      yield { type: "delta", text: "分母是谁？" };
      yield { type: "done" };
    });
    const w = await rail(makeRun());
    await w.find(T("pbl-coach-input")).setValue("卡住了");
    await w.find("form").trigger("submit");
    await flushPromises();
    await new Promise((r) => setTimeout(r, 160)); // 渲染有约 100ms 节流
    expect(w.text()).toContain("你觉得分母是谁？");
  });
});

describe("问题库", () => {
  async function library(at = "/app/project"): Promise<{ w: VueWrapper; router: Router }> {
    const router = await makeRouter(at);
    const w = mount(PblLibraryView, { global: { plugins: [router] } });
    await flushPromises();
    return { w, router };
  }

  it("筛选进地址栏并重新取数；清空回到全部", async () => {
    api.listMicros.mockResolvedValue({ items: [card("a"), card("b")], meta: { page: 1, size: 24, total: 2, pages: 1 } });
    const { w, router } = await library();
    expect(w.findAll(".micro-card")).toHaveLength(2);
    await w.find(T("pbl-filter-subject")).setValue("高等数学");
    await flushPromises();
    expect(router.currentRoute.value.query).toEqual({ subject: "高等数学" });
    expect(api.listMicros.mock.calls.at(-1)?.[0]).toMatchObject({ subject: "高等数学" });
    await w.find(T("pbl-clear")).trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.query).toEqual({});
  });

  it("从带条件的链接打开就是那一屏；没有结果时给出路", async () => {
    api.listMicros.mockResolvedValue({ items: [], meta: { page: 1, size: 24, total: 0, pages: 1 } });
    const { w } = await library("/app/project?q=火箭");
    expect((w.find(T("pbl-search")).element as HTMLInputElement).value).toBe("火箭");
    expect(w.find(T("pbl-empty")).text()).toContain("换个说法");
  });

  it("周边数据取不到不影响问题列表", async () => {
    api.listMicros.mockResolvedValue({ items: [card("a")], meta: { page: 1, size: 24, total: 1, pages: 1 } });
    api.fetchMyPbl.mockRejectedValue(new Error("x"));
    api.fetchPaths.mockRejectedValue(new Error("x"));
    api.fetchFacets.mockRejectedValue(new Error("x"));
    const { w } = await library();
    expect(w.findAll(".micro-card")).toHaveLength(1);
  });

  it("有没做完的、有到期的，都摆在最前面", async () => {
    api.listMicros.mockResolvedValue({ items: [card("a")], meta: { page: 1, size: 24, total: 1, pages: 1 } });
    api.fetchMyPbl.mockResolvedValue({
      active: [{ session_id: "r", code: "a", title: "", question: "问题 a", act: 3, steps_done: 1, step_count: 4, updated_at: "" }],
      mastery: [], completed: 1, due_count: 2, retry_count: 1,
    });
    const { w } = await library();
    expect(w.find(T("pbl-resume-a")).text()).toContain("第 2 步");
    expect(w.find(T("pbl-review-entry")).text()).toContain("3 项");
  });
});

describe("复习与路径", () => {
  it("回想卡先想后看；评完换下一张；答案不提前出现", async () => {
    api.fetchReviews.mockResolvedValue({
      cards: [{ id: "c1", knowledge: "弹性", state: "yellow", stage: 1, question: "弹性大于 1 说明什么？", answer: "机密答案", micro: { code: "demo", title: "奶茶定价" } }],
      retries: [], upcoming: [],
    });
    api.rateReview.mockResolvedValue({});
    const w = mount(PblReviewView, { global: { plugins: [await makeRouter()] } });
    await flushPromises();
    expect(w.html()).not.toContain("机密答案");
    await w.find(T("pbl-reveal")).trigger("click");
    expect(w.find(T("pbl-recall-answer")).text()).toContain("机密答案");
    await w.find(T("pbl-rate-fuzzy")).trigger("click");
    await flushPromises();
    expect(api.rateReview).toHaveBeenCalledWith("c1", "fuzzy");
    expect(w.find(T("pbl-review-done")).text()).toContain("回想了 1 项");
  });

  it("错步回练：没对给追问，对了收尾", async () => {
    api.fetchReviews.mockResolvedValue({
      cards: [], upcoming: [],
      retries: [{ session_id: "r", micro: { code: "demo", title: "奶茶定价" }, question: "？", step: step() }],
    });
    api.checkRetry
      .mockResolvedValueOnce({ verdict: "incorrect", passed: false, ask: "符号呢？", wrong: ["e"], tier: "" })
      .mockResolvedValueOnce({ verdict: "correct", passed: true, ask: "", wrong: [], tier: "" });
    const w = mount(PblReviewView, { global: { plugins: [await makeRouter()] } });
    await flushPromises();
    await w.find(T("pbl-field-e")).setValue("1.6");
    await w.find(".retry .review__main").trigger("click");
    await flushPromises();
    expect(w.text()).toContain("符号呢？");
    await w.find(T("pbl-field-e")).setValue("-1.6");
    await w.find(".retry .review__main").trigger("click");
    await flushPromises();
    expect(w.text()).toContain("这次走通了");
  });

  it("结项评审：没走完不出现；走完先报价再确认", async () => {
    const base = {
      code: "p", title: "开店定价", intro: "", items: [card("a")], done: 0, total: 1, minutes: 20,
      knowledge: ["弹性"], completed: false,
      checklist: [{ knowledge: "弹性", state: null, chapters: [] }],
      reviews: [], review_price: 60, review_left: 3,
    };
    api.fetchPath.mockResolvedValue(structuredClone(base));
    const plugins = [await makeRouter()];
    let w = mount(PblPathView, { props: { code: "p" }, global: { plugins } });
    await flushPromises();
    expect(w.find(T("pbl-path-review")).exists()).toBe(false);
    expect(w.find(T("pbl-checklist")).text()).toContain("还没遇到");

    api.fetchPath.mockResolvedValue({ ...structuredClone(base), done: 1, completed: true });
    api.requestPathReview.mockResolvedValue({ seq: 1, content_md: "你想得很清楚", at: "" });
    w = mount(PblPathView, { props: { code: "p" }, global: { plugins } });
    await flushPromises();
    await w.find(T("pbl-path-review")).trigger("click");
    expect(api.requestPathReview).not.toHaveBeenCalled();
    expect(w.find(T("pbl-path-review")).text()).toContain("确认花费 60 Credits");
    await w.find(T("pbl-path-review")).trigger("click");
    await flushPromises();
    expect(w.text()).toContain("你想得很清楚");
    expect(w.text()).toContain("还可以写 2 次");
  });
});
