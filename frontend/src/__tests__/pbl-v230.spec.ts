// @vitest-environment jsdom
// happy-dom 的 <form>.nextSibling 恒为错值，Vue 卸载含表单的片段会报错；真实浏览器与 jsdom 都正常。
/**
 * V2.3.0 微项目学生端门禁：三幕能走通、画布三种操作等价、求助与收费说清楚、
 * 断网与并发不丢作答。
 */
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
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
import ThreadCanvas, {
  columnLayout,
  snakeColumns,
  snakeLayout,
  snakeLinkPath,
  snakeLinkSides,
} from "@/components/pbl/ThreadCanvas.vue";
import PblLibraryView from "@/views/PblLibraryView.vue";
import PblMicroView from "@/views/PblMicroView.vue";
import PblPathView from "@/views/PblPathView.vue";
import PblReviewView from "@/views/PblReviewView.vue";

const T = (name: string): string => `[data-test="${name}"]`;
const src = (rel: string): string =>
  readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf8");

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

describe("ThreadCanvas 蛇形折返布局", () => {
  const thread = makeRun().thread!;
  const ids = ["a", "b", "c", "d", "e"];
  const cards = ids.map((id, index) => ({
    id,
    title: `步骤 ${index + 1}`,
    detail: `第 ${index + 1} 步的完整说明`,
  }));
  const fiveCards = { ...thread, cards, placed: [], excluded: [], pinned: [], whys: [] };

  function domRect(left: number, top: number, width: number, height: number): DOMRect {
    return {
      left,
      top,
      width,
      height,
      right: left + width,
      bottom: top + height,
      x: left,
      y: top,
      toJSON: () => ({}),
    } as DOMRect;
  }

  /** 在 jsdom 里给画布网格一个可用宽度，模拟真实浏览器里测到的内容宽度。 */
  function withFlowWidth(width: number, task: () => Promise<void>): Promise<void> {
    Object.defineProperty(HTMLElement.prototype, "clientWidth", {
      configurable: true,
      get(this: HTMLElement) {
        return this.classList?.contains("canvas__flow") ? width : 0;
      },
    });
    return task().finally(() => {
      Reflect.deleteProperty(HTMLElement.prototype, "clientWidth");
    });
  }

  it("列数：桌面最多 4 列，5 张卡用 3 列，平板 3 列，手机 1 列", () => {
    expect(snakeColumns(4, 1200)).toBe(4);
    expect(snakeColumns(5, 1200)).toBe(3);
    expect(snakeColumns(6, 1200)).toBe(3);
    expect(snakeColumns(8, 1200)).toBe(4);
    expect(snakeColumns(9, 1200)).toBe(3);
    expect(snakeColumns(13, 1200)).toBe(4);
    expect(snakeColumns(5, 700)).toBe(3);
    expect(snakeColumns(8, 700)).toBe(3);
    expect(snakeColumns(5, 360)).toBe(1);
    expect(snakeColumns(5, 0)).toBe(1);
    expect(snakeColumns(0, 1200)).toBe(1);
  });

  it("强制竖向：columnLayout 每张卡独占一行、列恒为 1", () => {
    expect(columnLayout(4)).toEqual({
      columns: 1,
      rows: 4,
      cells: [
        { row: 0, col: 0 },
        { row: 1, col: 0 },
        { row: 2, col: 0 },
        { row: 3, col: 0 },
      ],
    });
    expect(columnLayout(0)).toEqual({ columns: 1, rows: 0, cells: [] });
  });

  it("坐标：逐行蛇形，奇数行反向，末行不满时从同侧接入", () => {
    const layout = snakeLayout(5, 1200);
    expect(layout.columns).toBe(3);
    expect(layout.rows).toBe(2);
    expect(layout.cells).toEqual([
      { row: 0, col: 0 },
      { row: 0, col: 1 },
      { row: 0, col: 2 },
      { row: 1, col: 2 },
      { row: 1, col: 1 },
    ]);
    const seven = snakeLayout(7, 1200);
    expect(seven.columns).toBe(4);
    expect(seven.cells.slice(4)).toEqual([
      { row: 1, col: 3 },
      { row: 1, col: 2 },
      { row: 1, col: 1 },
    ]);
  });

  it("重排：增删卡片或可用宽度改变后按新列数重新落格", () => {
    const five = snakeLayout(5, 1200);
    const six = snakeLayout(6, 1200);
    expect(six.columns).toBe(3);
    expect(six.cells.slice(0, 5)).toEqual(five.cells);
    expect(six.cells[5]).toEqual({ row: 1, col: 0 });

    const four = snakeLayout(4, 1200);
    expect(four.columns).toBe(4);
    expect(four.cells.map((cell) => [cell.row, cell.col])).toEqual([
      [0, 0],
      [0, 1],
      [0, 2],
      [0, 3],
    ]);

    const tablet = snakeLayout(8, 700);
    expect(tablet.columns).toBe(3);
    expect(tablet.cells[3]).toEqual({ row: 1, col: 2 });
    expect(tablet.cells[5]).toEqual({ row: 1, col: 0 });
    expect(tablet.cells[6]).toEqual({ row: 2, col: 0 });
    expect(tablet.cells[7]).toEqual({ row: 2, col: 1 });

    const desktop = snakeLayout(8, 1200);
    expect(desktop.columns).toBe(4);
    expect(desktop.cells[7]).toEqual({ row: 1, col: 0 });

    const phone = snakeLayout(5, 360);
    expect(phone.columns).toBe(1);
    expect(phone.cells).toEqual([0, 1, 2, 3, 4].map((row) => ({ row, col: 0 })));
  });

  it("端点：行内从右进左，行尾在左右外侧 U 形折返，单列左右交替", () => {
    expect(snakeLinkSides(0, 3)).toEqual({ kind: "across", exit: "right", entry: "left" });
    expect(snakeLinkSides(1, 3)).toEqual({ kind: "across", exit: "right", entry: "left" });
    expect(snakeLinkSides(2, 3)).toEqual({ kind: "turn", exit: "right", entry: "right" });
    expect(snakeLinkSides(3, 3)).toEqual({ kind: "across", exit: "left", entry: "right" });
    expect(snakeLinkSides(5, 3)).toEqual({ kind: "turn", exit: "left", entry: "left" });
    expect(snakeLinkSides(6, 3)).toEqual({ kind: "across", exit: "right", entry: "left" });
    expect(snakeLinkSides(0, 1)).toEqual({ kind: "turn", exit: "right", entry: "right" });
    expect(snakeLinkSides(1, 1)).toEqual({ kind: "turn", exit: "left", entry: "left" });
  });

  it("路径：从实际卡片边缘中点进出，折返线向外鼓出 U 形", () => {
    const first = { left: 16, top: 4, width: 200, height: 80 };
    const second = { left: 238, top: 4, width: 200, height: 80 };
    const across = snakeLinkPath(first, second, snakeLinkSides(0, 3));
    expect(across.start).toEqual({ x: 216, y: 44 });
    expect(across.end).toEqual({ x: 238, y: 44 });
    expect(across.d).toBe("M 216 44 C 227 44, 227 44, 238 44");

    const third = { left: 454, top: 4, width: 200, height: 80 };
    const fourth = { left: 454, top: 104, width: 200, height: 80 };
    const turn = snakeLinkPath(third, fourth, snakeLinkSides(2, 3));
    expect(turn.start).toEqual({ x: 654, y: 44 });
    expect(turn.end).toEqual({ x: 654, y: 144 });
    expect(turn.control1).toEqual({ x: 670, y: 44 });
    expect(turn.control2).toEqual({ x: 670, y: 144 });
    expect(turn.d).toBe("M 654 44 C 670 44, 670 144, 654 144");

    const leftTurn = snakeLinkPath(
      { left: 16, top: 4, width: 200, height: 80 },
      { left: 16, top: 104, width: 200, height: 80 },
      { kind: "turn", exit: "left", entry: "left" },
    );
    expect(leftTurn.start).toEqual({ x: 16, y: 44 });
    expect(leftTurn.end).toEqual({ x: 16, y: 144 });
    expect(leftTurn.control1).toEqual({ x: 0, y: 44 });
    expect(leftTurn.control2).toEqual({ x: 0, y: 144 });
  });

  it("组件：按实测宽度摆成蛇形网格，DOM 顺序与 data-test 不变", async () => {
    await withFlowWidth(1200, async () => {
      const w = mount(ThreadCanvas, {
        props: { thread: fiveCards, placed: ids, excluded: [] },
      });
      await nextTick();
      await nextTick();
      const steps = w.findAll(".canvas__flow > li.canvas__step:not(.canvas__step--tail)");
      expect(steps).toHaveLength(5);
      expect(steps.map((step) => step.attributes("data-row"))).toEqual(["0", "0", "0", "1", "1"]);
      expect(steps.map((step) => step.attributes("data-col"))).toEqual(["0", "1", "2", "2", "1"]);
      expect(steps.map((step) => step.find(".canvas__card--placed").attributes("data-test"))).toEqual(
        ids.map((id) => `pbl-placed-${id}`),
      );
      expect(w.findAll("[data-test^='pbl-slot-']").map((slot) => slot.attributes("data-test"))).toEqual([
        "pbl-slot-0",
        "pbl-slot-1",
        "pbl-slot-2",
        "pbl-slot-3",
        "pbl-slot-4",
        "pbl-slot-end",
      ]);
      for (const card of cards) {
        const text = w.find(T(`pbl-placed-${card.id}`)).text();
        expect(text).toContain(card.title);
        expect(text).toContain(card.detail);
      }
      w.unmount();
    });
  });

  it("组件：按实际卡片矩形画连线，断点入边用虚线并保留可访问说明", async () => {
    const boxes: Record<string, [number, number, number, number]> = {
      aa: [16, 4, 200, 80],
      bb: [238, 4, 200, 80],
      cc: [460, 4, 200, 80],
    };
    const original = Element.prototype.getBoundingClientRect;
    Object.defineProperty(HTMLElement.prototype, "getBoundingClientRect", {
      configurable: true,
      value(this: HTMLElement): DOMRect {
        if (this.classList?.contains("canvas__flow-wrap")) return domRect(0, 0, 700, 300);
        const name = this.getAttribute("data-test") ?? "";
        const key = name.startsWith("pbl-placed-") ? name.slice("pbl-placed-".length) : "";
        const box = boxes[key];
        return box ? domRect(...box) : original.call(this);
      },
    });
    try {
      await withFlowWidth(1200, async () => {
        const w = mount(ThreadCanvas, {
          props: { thread, placed: ["aa", "bb", "cc"], excluded: [], at: 2 },
        });
        await nextTick();
        await new Promise((resolve) => setTimeout(resolve, 25));
        await nextTick();
        const paths = w.findAll(".canvas__link");
        expect(paths).toHaveLength(2);
        expect(paths[0].attributes("d")).toBe("M 216 44 C 227 44, 227 44, 238 44");
        expect(paths[1].attributes("d")).toBe("M 438 44 C 449 44, 449 44, 460 44");
        expect(paths[0].classes()).not.toContain("canvas__link--broken");
        expect(paths[1].classes()).toContain("canvas__link--broken");
        expect(w.find(".canvas__links").attributes("aria-hidden")).toBe("true");
        expect(w.find(T("pbl-thread-links")).text()).toContain("第 3 张前面接不上");
        expect(w.find(T("pbl-thread-links")).text()).toContain("虚线");
        w.unmount();
      });
    } finally {
      Reflect.deleteProperty(HTMLElement.prototype, "getBoundingClientRect");
      Object.defineProperty(Element.prototype, "getBoundingClientRect", {
        configurable: true,
        value: original,
      });
    }
  });

  it("组件：宽度变窄后按单列重排", async () => {
    let width = 1200;
    Object.defineProperty(HTMLElement.prototype, "clientWidth", {
      configurable: true,
      get(this: HTMLElement) {
        return this.classList?.contains("canvas__flow") ? width : 0;
      },
    });
    try {
      const w = mount(ThreadCanvas, {
        props: { thread: fiveCards, placed: ids, excluded: [] },
      });
      await nextTick();
      await nextTick();
      const steps = () => w.findAll(".canvas__flow > li.canvas__step:not(.canvas__step--tail)");
      expect(steps().map((step) => step.attributes("data-col"))).toEqual(["0", "1", "2", "2", "1"]);

      width = 360;
      window.dispatchEvent(new Event("resize"));
      await vi.waitFor(() => {
        expect(steps().map((step) => step.attributes("data-col"))).toEqual(["0", "0", "0", "0", "0"]);
      });
      expect(steps().map((step) => step.attributes("data-row"))).toEqual(["0", "1", "2", "3", "4"]);
      w.unmount();
    } finally {
      Reflect.deleteProperty(HTMLElement.prototype, "clientWidth");
    }
  });

  it("组件：mode=column 无视宽度强制竖向，切回 snake 恢复按宽折回", async () => {
    await withFlowWidth(1200, async () => {
      const w = mount(ThreadCanvas, {
        props: { thread: fiveCards, placed: ids, excluded: [], mode: "column" },
      });
      await nextTick();
      await nextTick();
      const steps = () =>
        w.findAll(".canvas__flow > li.canvas__step:not(.canvas__step--tail)");
      expect(w.find(".canvas").classes()).toContain("canvas--rail");
      expect(steps().map((step) => step.attributes("data-col"))).toEqual([
        "0",
        "0",
        "0",
        "0",
        "0",
      ]);
      expect(steps().map((step) => step.attributes("data-row"))).toEqual(["0", "1", "2", "3", "4"]);
      expect(w.find(T("pbl-thread-line")).attributes("style")).toContain(
        "repeat(1, minmax(0, 1fr))",
      );
      expect(w.find(T("pbl-thread-links")).text()).toContain("从上到下");

      await w.setProps({ mode: "snake" });
      await nextTick();
      expect(w.find(".canvas").classes()).not.toContain("canvas--rail");
      expect(steps().map((step) => step.attributes("data-col"))).toEqual([
        "0",
        "1",
        "2",
        "2",
        "1",
      ]);
      w.unmount();
    });
  });

  it("只读回看：主线与用不上的卡都保留全文，没有操作按钮", () => {
    const longTitle = "把题目给出的每一个条件先翻译成数学对象再逐一核对是否用得上";
    const longDetail =
      "这段说明故意写得很长，用来确认只读回看时不会出现省略号或行数上限：" + "前后衔接的条件还要逐个检查。".repeat(4);
    const richThread = {
      ...thread,
      cards: [
        { id: "aa", title: longTitle, detail: longDetail },
        { id: "bb", title: "算弹性", detail: "相对变化之比" },
        { id: "cc", title: "查天气", detail: longDetail },
      ],
    };
    const w = mount(ThreadCanvas, {
      props: { thread: richThread, placed: ["aa", "bb"], excluded: ["cc"], readonly: true },
    });
    const placed = w.find(T("pbl-placed-aa")).text();
    expect(placed).toContain(longTitle);
    expect(placed).toContain(longDetail);
    expect(w.find(".canvas__aside").text()).toContain(longDetail);
    expect(w.find(T("pbl-tray-cc")).exists()).toBe(false);
    expect(w.find(T("pbl-slot-0")).exists()).toBe(false);
    expect(w.findAll("button")).toHaveLength(0);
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

describe("PBL 布局与入口", () => {
  it("按幕约束头与正文列宽：第一幕/完成页 46rem，第三幕 60rem，第二幕保持宽画布", async () => {
    const source = src("../views/PblMicroView.vue");
    expect(source).toMatch(
      /\.micro--reading\s+\.micro__head,\s*\.micro--reading\s+\.micro__layout\s*\{[^}]*max-width:\s*var\(--prose-max\)/,
    );
    expect(source).toMatch(
      /\.micro--steps\s+\.micro__head,\s*\.micro--steps\s+\.micro__layout\s*\{[^}]*max-width:\s*60rem/,
    );
    expect(source).toMatch(/\.micro__layout\s*\{[^}]*max-width:\s*1520px/);

    const act1 = await openMicro();
    expect(act1.find(".micro").classes()).toContain("micro--reading");
    expect(act1.find(".micro").classes()).not.toContain("micro--steps");
    act1.unmount();

    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 2 } });
    api.fetchRun.mockResolvedValue(makeRun());
    const act2 = await openMicro();
    expect(act2.find(".micro").classes()).not.toContain("micro--reading");
    expect(act2.find(".micro").classes()).not.toContain("micro--steps");
    act2.unmount();

    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 3 } });
    api.fetchRun.mockResolvedValue(makeRun({ act: 3, steps: [step()] }));
    const act3 = await openMicro();
    expect(act3.find(".micro").classes()).toContain("micro--steps");
    expect(act3.find(".micro").classes()).not.toContain("micro--reading");
    act3.unmount();

    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 4 } });
    api.fetchRun.mockResolvedValue(
      makeRun({
        status: "completed",
        act: 4,
        delivery: "结论",
        summary: { knowledge: [], sample: "", next: [], path: null },
      }),
    );
    const completed = await openMicro();
    expect(completed.find(".micro").classes()).toContain("micro--reading");
    expect(completed.find(".micro").classes()).not.toContain("micro--steps");
    expect(completed.find(T("pbl-summary")).exists()).toBe(true);
    completed.unmount();
  });

  it("第三幕宽容器两栏：当前步在左列跨行，其余步骤按索引进右列且内容只渲染一次", async () => {
    const first = step({
      id: "s1",
      title: "已完成的第一步",
      status: "done",
      answer: { e: "1" },
      success_md: "第一步回顾",
    });
    const open = step({
      id: "s2",
      title: "正在作答的第二步",
      prompt_md: "请写出推导。",
      fields: [{ id: "x", label: "", unit: "" }],
    });
    const locked = { id: "s3", title: "未来才解锁的第三步", block_title: "", locked: true as const };
    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 3 } });
    api.fetchRun.mockResolvedValue(makeRun({ act: 3, steps: [first, open, locked] }));

    const w = await openMicro();
    expect(w.find(".micro").classes()).toContain("micro--steps");
    const steps = w.find(".steps");
    expect(steps.classes()).toContain("steps--split");
    expect(steps.attributes("style")).toContain("--step-count: 3");
    expect(w.findAll(".steps__item")).toHaveLength(3);
    expect(w.findAll(".steps__item--now")).toHaveLength(1);
    expect(w.find(".steps__item--now").attributes("data-step")).toBe("s2");
    expect(w.find('[data-step="s1"]').attributes("style")).toContain("--step-row: 1");
    expect(w.find('[data-step="s3"]').attributes("style")).toContain("--step-row: 2");

    // 双栏只改摆放：已完成、当前、未来步骤和思路概览都还在，且各出现一次。
    expect(w.find('[data-step="s1"]').text()).toContain("已完成的第一步");
    expect(w.find('[data-step="s1"]').text()).toContain("第一步回顾");
    expect(w.find('[data-step="s2"]').text()).toContain("正在作答的第二步");
    expect(w.find('[data-step="s2"]').text()).toContain("请写出推导");
    expect(w.find('[data-step="s2"]').find(T("pbl-field-x")).exists()).toBe(true);
    expect(w.find('[data-step="s3"]').text()).toContain("未来才解锁的第三步");
    expect(w.findAll(".micro__recap summary").map((el) => el.text())).toContain("看看我的思路");

    const source = src("../views/PblMicroView.vue");
    expect(source).toMatch(/\.micro--steps \.micro__layout\s*\{[^}]*container-type:\s*inline-size/);
    expect(source).toMatch(
      /@container \(min-width: 900px\)\s*\{[\s\S]*?\.steps--split\s*\{[^}]*display:\s*grid[^}]*grid-template-columns:\s*minmax\(0,\s*1\.6fr\)\s*minmax\(15rem,\s*1fr\)/,
    );
    expect(source).toMatch(
      /\.steps--split\s*>\s*\.steps__item--now\s*\{[^}]*grid-column:\s*1;[^}]*grid-row:\s*1\s*\/\s*-1/,
    );
    expect(source).toMatch(
      /\.steps--split\s*>\s*\.steps__item:not\(\.steps__item--now\)\s*\{[^}]*grid-column:\s*2;[^}]*grid-row:\s*var\(--step-row\)/,
    );
    const defaultSteps = source.match(/\.steps\s*\{([^}]*)\}/)?.[1] ?? "";
    expect(defaultSteps).not.toContain("display: grid");
    w.unmount();
  });

  it("单步或没有当前开放步骤时不启用双栏，避免留下空的右侧列", async () => {
    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 3 } });
    api.fetchRun.mockResolvedValue(makeRun({ act: 3, steps: [step()] }));
    const single = await openMicro();
    expect(single.find(".steps").classes()).not.toContain("steps--split");
    expect(single.find(".steps__item--now").exists()).toBe(true);
    single.unmount();

    const done = step({ id: "s1", status: "done", answer: { e: "1" }, success_md: "完成回顾" });
    api.fetchRun.mockResolvedValue(
      makeRun({ act: 3, steps: [done], ready_to_deliver: true }),
    );
    const finished = await openMicro();
    expect(finished.find(".steps__item--now").exists()).toBe(false);
    expect(finished.find(".steps").classes()).not.toContain("steps--split");
    expect(finished.find('[data-step="s1"]').text()).toContain("完成回顾");
    expect(finished.find(T("pbl-closing")).exists()).toBe(true);
    finished.unmount();
  });

  it("顶部工具条的透明外层只包按钮群，按钮仍能打开悬浮面板", async () => {
    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 2 } });
    api.fetchRun.mockResolvedValue(makeRun());
    const w = await openMicro();
    const tools = w.find(".micro__tools");
    const group = w.find(".micro__tools > .micro__tools-group");
    expect(tools.exists()).toBe(true);
    expect(group.exists()).toBe(true);
    expect(tools.findAll(":scope > button")).toHaveLength(0);
    expect(group.findAll("button").map((b) => b.attributes("data-test"))).toEqual([
      "pbl-open-scenario",
      "pbl-open-coach",
    ]);

    const source = src("../views/PblMicroView.vue");
    expect(source).toMatch(
      /\.micro__tools\s*\{[^}]*position:\s*sticky[^}]*background:\s*transparent[^}]*pointer-events:\s*none/s,
    );
    expect(source).toMatch(
      /\.micro__tools-group\s*\{[^}]*flex-wrap:\s*wrap[^}]*width:\s*fit-content[^}]*margin-left:\s*auto[^}]*background:[^;]+;[^}]*backdrop-filter:\s*blur[^}]*pointer-events:\s*auto/s,
    );
    await w.find(T("pbl-open-scenario")).trigger("click");
    expect(w.find(T("pbl-floating-scenario")).exists()).toBe(true);
    w.unmount();
  });

  it("第二幕带 micro--thread 标记并强制竖向画布；第三幕回看仍是默认蛇形", async () => {
    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 2 } });
    api.fetchRun.mockResolvedValue(makeRun());
    const act2 = await openMicro();
    expect(act2.find(".micro").classes()).toContain("micro--thread");
    expect(act2.find(".micro").classes()).not.toContain("micro--steps");
    const canvas = act2.findComponent(ThreadCanvas);
    expect(canvas.props("mode")).toBe("column");
    expect(act2.find(".canvas").classes()).toContain("canvas--rail");
    act2.unmount();

    api.fetchMicro.mockResolvedValue({ ...HEAD, active: { id: "run-1", act: 3 } });
    api.fetchRun.mockResolvedValue(makeRun({ act: 3, steps: [step()] }));
    const act3 = await openMicro();
    expect(act3.find(".micro").classes()).not.toContain("micro--thread");
    const recap = act3.find(".micro__recap .canvas");
    expect(recap.exists()).toBe(true);
    expect(recap.classes()).not.toContain("canvas--rail");
    act3.unmount();

    const viewSource = src("../views/PblMicroView.vue");
    expect(viewSource).toMatch(
      /\.micro--thread\s*\{[^}]*display:\s*flex[^}]*flex-direction:\s*column/s,
    );
    expect(viewSource).toMatch(
      /\.micro--thread \.micro__layout\s*\{[^}]*flex:\s*1 0 auto[^}]*container-type:\s*inline-size/s,
    );
    expect(viewSource).toMatch(/\.micro--thread \.micro__main\s*\{[^}]*flex:\s*1 0 auto/s);
    const canvasSource = src("../components/pbl/ThreadCanvas.vue");
    expect(canvasSource).toMatch(/\.canvas\s*\{[^}]*flex:\s*1 0 auto/s);
    expect(canvasSource).toMatch(
      /@container \(min-width: 640px\)\s*\{[\s\S]*?\.canvas--rail\s*\{[^}]*flex-direction:\s*row[^}]*flex-wrap:\s*wrap/s,
    );
  });

  it("问题库的项目本入口紧跟头部，位于筛选、列表、加载和空态之前并保留跳转", async () => {
    let release!: (value: unknown) => void;
    api.listMicros.mockReturnValue(
      new Promise((resolve) => {
        release = resolve;
      }),
    );
    const router = await makeRouter("/app/project?q=火箭");
    const w = mount(PblLibraryView, { global: { plugins: [router] } });
    await flushPromises();

    expect(w.find(".library__loading").exists()).toBe(true);
    const children = Array.from(w.find(".library").element.children);
    const headerAt = children.findIndex((el) => el.matches("header.library__head"));
    const ownAt = children.findIndex((el) => el.matches("section.library__own"));
    const allAt = children.findIndex((el) => el.matches('section[aria-label="全部问题"]'));
    expect(headerAt).toBeGreaterThanOrEqual(0);
    expect(ownAt).toBe(headerAt + 1);
    expect(ownAt).toBeLessThan(allAt);

    const link = w.find(T("pbl-own-workbench"));
    expect(w.find(".library__own").element.tagName).toBe("SECTION");
    expect(link.text()).toBe("打开我的项目本");
    expect(link.attributes("href")).toBe("/app/project/workbench");

    release({ items: [], meta: { page: 1, size: 24, total: 0, pages: 1 } });
    await flushPromises();
    expect(w.find(T("pbl-empty")).exists()).toBe(true);
    const linkEl = link.element;
    for (const selector of [
      ".library__bar",
      T("pbl-filter-subject"),
      T("pbl-empty"),
    ]) {
      const target = w.find(selector).element;
      expect(
        Boolean(linkEl.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_FOLLOWING),
      ).toBe(true);
    }

    await link.trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.name).toBe("project-workbench");
    w.unmount();
  });

  it("项目本入口是紧凑但醒目的卡片，原底部页脚入口已移走", () => {
    const source = src("../views/PblLibraryView.vue");
    expect(source).not.toContain('<footer class="library__own"');
    expect(source).toMatch(
      /\.library__own\s*\{[^}]*display:\s*flex[^}]*flex-wrap:\s*wrap[^}]*border-left:\s*4px solid var\(--c-project\)/s,
    );
    expect(source).toMatch(
      /\.library__own-action\s*\{[^}]*min-height:\s*44px[^}]*background:\s*var\(--c-project\)/s,
    );
  });
});
