/**
 * AI 胶囊（v2.0.0 视觉重塑）：模式闸 / chip / 渐隐气泡 / 平板适配的接线契约。
 *
 * 与 ai-panel.spec 同一纪律：store 状态机已被各自 spec 钉住，这里测组件有没有
 * 把状态正确映射到 DOM 与既有 action——未选模式输入必须禁用、选模式必须接通
 * 对应 store、命题必须走既有浮窗、气泡必须带渐隐样式、窄屏必须有适配规则。
 *
 * 胶囊刻意不用 naive-ui，因此无需 mock 工厂；SSE 层照旧替身，测试不打真实 HTTP。
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

function src(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf-8");
}

/** 可控 matchMedia（与 ai-rail-layout.spec 同款）：驱动 isCompact/isNarrow。 */
const mediaState = { queries: new Map<string, boolean>() };
function installMatchMedia(): void {
  vi.stubGlobal("matchMedia", (query: string) => ({
    get matches() {
      return mediaState.queries.get(query) ?? false;
    },
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => true,
    onchange: null,
  }));
}
async function setViewport(compact: boolean, narrow = false): Promise<void> {
  mediaState.queries.set("(max-width: 900px)", compact);
  mediaState.queries.set("(max-width: 640px)", narrow);
  const { __resetViewportForTests } = await import("@/composables/useViewport");
  __resetViewportForTests();
}

vi.mock("@/api/aiStream", () => ({ streamChat: vi.fn() }));
vi.mock("@/api/feynman", () => ({
  LEVEL_LABELS: { beginner: "入门", intermediate: "进阶", advanced: "精通" },
  PERSONA_LABELS: { student: "好奇的学生", teacher: "循循善诱的教师" },
  DEFAULT_PERSONA: "student",
  DEFAULT_GUIDE: "exam",
  GUIDE_LABELS: { exam: "备考复习", explore: "深度探索" },
  GUIDE_HINT: "引导档位说明",
  MIN_QUESTIONS: 3,
  MAX_QUESTIONS: 10,
  DEFAULT_QUESTIONS: 6,
  SEVERITY_VALUES: ["错误", "未作答", "讲后仍未通过", "含糊", "部分正确"],
  streamFeynmanTurn: vi.fn(),
  fetchDashboard: vi.fn(),
  fetchReviewDue: vi.fn(),
  signedExportUrl: vi.fn(async () => "/api/v1/learning/export"),
  purgeLearningData: vi.fn(),
}));
vi.mock("@/api/quiz", () => ({
  QUIZ_LEVEL_LABELS: { understand: "概念辨析", apply: "知识应用", integrate: "综合运用" },
  fetchQuizBlueprint: vi.fn(() => Promise.resolve(null)),
  SESSION_TYPE_LABELS: { diagnostic: "诊断", specialized: "专项", review: "复习" },
  streamQuiz: vi.fn(),
  submitQuizAttempt: vi.fn(),
  addToReviewQueue: vi.fn(),
  newSubmissionId: vi.fn(() => "sub-1"),
}));

import { streamChat } from "@/api/aiStream";
import AiCapsule from "@/components/ai/AiCapsule.vue";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import { useAiStore } from "@/stores/ai";
import { useFeynmanStore } from "@/stores/feynman";
import { useQuizStore } from "@/stores/quiz";
import { useUiStore } from "@/stores/ui";

const mockedStreamChat = vi.mocked(streamChat);

function fakeDoneStream(text: string) {
  return (async function* () {
    yield { type: "delta" as const, text };
    yield { type: "done" as const };
  })();
}

beforeEach(async () => {
  mediaState.queries.clear();
  installMatchMedia();
  await setViewport(false);
  setActivePinia(createPinia());
  localStorage.clear();
  vi.clearAllMocks();
});

afterEach(() => vi.unstubAllGlobals());

describe("模式闸：未选模式不能输入", () => {
  it("初始无 chip、输入禁用、placeholder 提示先选模式", () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    expect(wrapper.find("[data-test='capsule-chip']").exists()).toBe(false);
    const input = wrapper.find("[data-test='capsule-input']");
    expect((input.element as HTMLInputElement).disabled).toBe(true);
    expect(input.attributes("placeholder")).toBe("请先选择模式");
    wrapper.unmount();
  });

  it("点胶囊拉出抽屉，标题为「请任意调用一个模式」，含三个模式", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    expect(wrapper.find("[data-test='capsule-drawer']").exists()).toBe(false);
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    const drawer = wrapper.find("[data-test='capsule-drawer']");
    expect(drawer.exists()).toBe(true);
    expect(drawer.text()).toContain("请任意调用一个模式");
    expect(wrapper.find("[data-test='capsule-mode-chat']").exists()).toBe(true);
    expect(wrapper.find("[data-test='capsule-mode-quiz']").exists()).toBe(true);
    expect(wrapper.find("[data-test='capsule-mode-feynman']").exists()).toBe(true);
    wrapper.unmount();
  });

  it("未选模式时回车不发送", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    const input = wrapper.find("[data-test='capsule-input']");
    await input.trigger("keydown", { key: "Enter" });
    expect(mockedStreamChat).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});

describe("问答模式", () => {
  it("选问答出 chip「问答」，输入启用，回车走 ai.send", async () => {
    mockedStreamChat.mockReturnValue(fakeDoneStream("回答"));
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");

    const chip = wrapper.find("[data-test='capsule-chip']");
    expect(chip.exists()).toBe(true);
    expect(chip.text()).toContain("问答");
    const input = wrapper.find("[data-test='capsule-input']");
    expect((input.element as HTMLInputElement).disabled).toBe(false);

    await input.setValue("极限是什么");
    await input.trigger("keydown", { key: "Enter" });
    expect(mockedStreamChat).toHaveBeenCalledTimes(1);
    const ai = useAiStore();
    expect(ai.spaceSlug).toBe("book-a");
    expect(ai.messages.some((m) => m.role === "user" && m.content === "极限是什么")).toBe(true);
    wrapper.unmount();
  });

  it("发送按钮同样触发 ai.send", async () => {
    mockedStreamChat.mockReturnValue(fakeDoneStream("回答"));
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");
    await wrapper.find("[data-test='capsule-input']").setValue("问题");
    await wrapper.find("[data-test='capsule-send']").trigger("click");
    expect(mockedStreamChat).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it("气泡可在输入条内收起/展开，全程不切换模式且保留草稿与历史", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");
    const ai = useAiStore();
    ai.messages.push(
      { role: "user", content: "第一个问题" },
      { role: "assistant", content: "第一条回答" },
    );
    await nextTick();
    const input = wrapper.find("[data-test='capsule-input']");
    await input.setValue("还没发出去的草稿");

    const toggle = () => wrapper.find("[data-test='capsule-bubbles-toggle']");
    expect(wrapper.find("[data-test='capsule-bubbles']").exists()).toBe(true);
    expect(toggle().text()).toBe("收起");
    expect(toggle().attributes("aria-label")).toBe("收起 AI 对话气泡");
    expect(toggle().attributes("aria-expanded")).toBe("true");

    await toggle().trigger("click");
    await nextTick();
    expect(wrapper.find("[data-test='capsule-bubbles']").exists()).toBe(false);
    expect(toggle().text()).toBe("展开");
    expect(toggle().attributes("aria-label")).toBe("展开 AI 对话气泡");
    expect(toggle().attributes("aria-expanded")).toBe("false");
    // 只隐藏气泡：模式 chip、可用输入、草稿和 store 历史都不变。
    expect(wrapper.find("[data-test='capsule-chip']").text()).toContain("问答");
    expect((input.element as HTMLInputElement).disabled).toBe(false);
    expect((input.element as HTMLInputElement).value).toBe("还没发出去的草稿");
    expect(ai.messages.map((message) => message.content)).toEqual(["第一个问题", "第一条回答"]);
    expect(ai.mode).toBe("chat");

    await toggle().trigger("click");
    await nextTick();
    expect(wrapper.find("[data-test='capsule-bubbles']").exists()).toBe(true);
    expect(wrapper.find("[data-test='capsule-bubbles']").text()).toContain("第一条回答");
    expect(toggle().text()).toBe("收起");
    expect(wrapper.find("[data-test='capsule-chip']").text()).toContain("问答");
    expect((input.element as HTMLInputElement).value).toBe("还没发出去的草稿");
    wrapper.unmount();
  });

  it("流式中输入禁用（重入保护可见）", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    mockedStreamChat.mockImplementation(async function* () {
      yield { type: "delta" as const, text: "半截" };
      await gate;
      yield { type: "done" as const };
    });
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");
    await wrapper.find("[data-test='capsule-input']").setValue("问题");
    await wrapper.find("[data-test='capsule-send']").trigger("click");
    await nextTick();
    expect((wrapper.find("[data-test='capsule-input']").element as HTMLInputElement).disabled).toBe(
      true,
    );
    release();
    wrapper.unmount();
  });
});

describe("费曼模式", () => {
  it("选费曼进入 setup 态并自动展开边栏，胶囊条渐隐收起（需求10）", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-feynman']").trigger("click");
    const feynman = useFeynmanStore();
    expect(feynman.status).toBe("setup");
    expect(feynman.spaceSlug).toBe("book-a");
    // 宽屏：展开费曼边栏写让位旗标，胶囊条收起（不占交互）。
    expect(useUiStore().aiRailOpen).toBe(true);
    expect(wrapper.find("[data-test='capsule-bar']").exists()).toBe(false);
    wrapper.unmount();
  });

  it("setup 态首次输入触发开轮（章节来自文档广播）", async () => {
    const { streamFeynmanTurn } = await import("@/api/feynman");
    vi.mocked(streamFeynmanTurn).mockReturnValue(
      (async function* () {
        yield { type: "delta" as const, text: "第一题" };
        yield { type: "done" as const, turn_index: 0 };
      })(),
    );
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    // 章节广播在挂载后到达（DocView 在 open() 完成后补发，见视图侧接线）。
    window.dispatchEvent(new CustomEvent("kbsite:doc-chapter", { detail: { chapter: "极限" } }));
    await nextTick();
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-feynman']").trigger("click");
    // 需求10：选费曼即展开边栏，胶囊条渐隐收起——输入改在边栏进行。
    // submit 通路本身不变：边栏关闭胶囊返回后，setup 态首输仍触发开轮。
    expect(wrapper.find("[data-test='capsule-input']").exists()).toBe(false);
    useUiStore().setAiRailOpen(false);
    window.dispatchEvent(new CustomEvent("kbsite:dock-open", { detail: { open: false } }));
    await nextTick();
    await wrapper.find("[data-test='capsule-input']").setValue("我来讲讲");
    await wrapper.find("[data-test='capsule-input']").trigger("keydown", { key: "Enter" });
    expect(vi.mocked(streamFeynmanTurn)).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it("awaiting 态输入走 submitAnswer", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-feynman']").trigger("click");
    const feynman = useFeynmanStore();
    const spy = vi.spyOn(feynman, "submitAnswer").mockResolvedValue(undefined);
    // 直接摆到 awaiting：状态机本身由 feynman-store.spec 钉住。
    feynman.status = "awaiting";
    // 需求10：选费曼后胶囊收起；边栏关闭（dock-open:false）胶囊渐显返回。
    useUiStore().setAiRailOpen(false);
    window.dispatchEvent(new CustomEvent("kbsite:dock-open", { detail: { open: false } }));
    await nextTick();
    await wrapper.find("[data-test='capsule-input']").setValue("我的讲述");
    await wrapper.find("[data-test='capsule-input']").trigger("keydown", { key: "Enter" });
    expect(spy).toHaveBeenCalledWith("我的讲述");
    wrapper.unmount();
  });
});

describe("命题测验模式", () => {
  it("选命题调 quiz.open 打开既有浮窗，chip 显示但输入禁用", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    const quiz = useQuizStore();
    const spy = vi.spyOn(quiz, "open");
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-quiz']").trigger("click");
    expect(spy).toHaveBeenCalledWith("book-a", "");
    expect(wrapper.find("[data-test='capsule-chip']").text()).toContain("命题测验");
    expect((wrapper.find("[data-test='capsule-input']").element as HTMLInputElement).disabled).toBe(
      true,
    );
    wrapper.unmount();
    quiz.reset();
  });

  it("需求7：会话存在时显示「答题窗口」，隐藏后点击 showWindow 恢复", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    const quiz = useQuizStore();
    expect(wrapper.find("[data-test='capsule-quiz-window']").exists()).toBe(false);
    quiz.open("book-a", "极限");
    await nextTick();
    const btn = wrapper.find("[data-test='capsule-quiz-window']");
    expect(btn.exists()).toBe(true);
    // 隐藏浮窗（会话保留）：按钮仍在，点击走 showWindow。
    quiz.hideWindow();
    await nextTick();
    expect(quiz.visible).toBe(false);
    const spy = vi.spyOn(quiz, "showWindow");
    await wrapper.find("[data-test='capsule-quiz-window']").trigger("click");
    expect(spy).toHaveBeenCalledTimes(1);
    expect(quiz.visible).toBe(true);
    wrapper.unmount();
    quiz.reset();
  });
});

describe("V2.0.1 需求10：费曼边栏开合与胶囊收放", () => {
  it("关闭边栏胶囊渐显返回；有可恢复轮次时显示「回到费曼模式」并 resumeRound", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-feynman']").trigger("click");
    const feynman = useFeynmanStore();
    // 摆一个有内容的 awaiting 轮：close 会留快照（hasResumableRound）。
    feynman.history.push({ role: "assistant", content: "第一题" });
    feynman.status = "awaiting";
    feynman.close();
    expect(feynman.hasResumableRound).toBe(true);
    // 边栏关闭：dock-open:false + 旗标复位 → 胶囊返回 + 恢复按钮出现。
    useUiStore().setAiRailOpen(false);
    window.dispatchEvent(new CustomEvent("kbsite:dock-open", { detail: { open: false } }));
    await nextTick();
    expect(wrapper.find("[data-test='capsule-bar']").exists()).toBe(true);
    const resume = wrapper.find("[data-test='capsule-resume-feynman']");
    expect(resume.exists()).toBe(true);
    // v2.0.5 需求2：按钮必须在对话条内（与「答题窗口」同构），不再是 bar 外浮按钮。
    expect(resume.element.closest(".ai-capsule__bar")).not.toBeNull();
    // 点击：resumeRound 恢复轮次并广播既有开面板事件；胶囊再次收起。
    const events: string[] = [];
    window.addEventListener("kbsite:capsule-open-panel", () => events.push("expand"));
    await resume.trigger("click");
    expect(feynman.status).toBe("awaiting");
    expect(feynman.hasResumableRound).toBe(false);
    expect(events).toEqual(["expand"]);
    expect(useUiStore().aiRailOpen).toBe(true);
    expect(wrapper.find("[data-test='capsule-bar']").exists()).toBe(false);
    wrapper.unmount();
    feynman.reset();
  });

  it("v2.0.5 需求2：恢复按钮样式与「答题窗口」同构（条内胶囊，无独立浮层）", () => {
    const capsule = src("../components/ai/AiCapsule.vue");
    const block = capsule.slice(
      capsule.indexOf(".ai-capsule__resume {"),
      capsule.indexOf(".ai-capsule__resume:hover"),
    );
    expect(block).toContain("background: var(--c-accent-soft)");
    expect(block).toContain("border: 1px solid var(--c-accent)");
    expect(block).toContain("flex: none");
    expect(block).toContain("white-space: nowrap");
    // 不再自带玻璃底/阴影/独立居中（原 bar 外浮按钮样式已移除）。
    expect(block).not.toContain("backdrop-filter");
    expect(block).not.toContain("box-shadow");
    expect(block).not.toContain("align-self");
    // 模板中按钮位于 bar 内（quiz-window 之后、send 之前）。
    const tpl = capsule.slice(capsule.indexOf("<template>"), capsule.indexOf("<style"));
    expect(tpl.indexOf("capsule-resume-feynman")).toBeGreaterThan(tpl.indexOf("capsule-quiz-window"));
    expect(tpl.indexOf("capsule-resume-feynman")).toBeLessThan(tpl.indexOf("capsule-send"));
  });

  it("需求9：切书真中止在途 SSE（ai.cancel + feynman.close + quiz.reset）", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    const ai = useAiStore();
    const feynman = useFeynmanStore();
    const quiz = useQuizStore();
    const cancelSpy = vi.spyOn(ai, "cancel");
    const closeSpy = vi.spyOn(feynman, "close");
    const resetSpy = vi.spyOn(quiz, "reset");
    await wrapper.setProps({ slug: "book-b" });
    expect(cancelSpy).toHaveBeenCalledTimes(1);
    expect(closeSpy).toHaveBeenCalledTimes(1);
    // quiz.close 已改为只隐藏——切书必须 reset 真中止。
    expect(resetSpy).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it("需求9：从命题切走模式时 quiz.reset 真中止（close 只隐藏不够）", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    const quiz = useQuizStore();
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-quiz']").trigger("click");
    const resetSpy = vi.spyOn(quiz, "reset");
    // 胶囊已选命题：chip 重开抽屉换问答。
    await wrapper.find("[data-test='capsule-chip']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");
    expect(resetSpy).toHaveBeenCalled();
    wrapper.unmount();
    quiz.reset();
  });
});

describe("气泡渐隐与笔记可读性", () => {
  it("问答历史渲染成气泡，旧消息透明度更低", async () => {
    mockedStreamChat.mockReturnValue(fakeDoneStream("回答"));
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");
    const ai = useAiStore();
    ai.messages.push(
      { role: "user", content: "第一问" },
      { role: "assistant", content: "第一答" },
      { role: "user", content: "第二问" },
      { role: "assistant", content: "第二答" },
    );
    await nextTick();
    const bubbles = wrapper.findAll("[data-test^='capsule-bubble-']");
    expect(bubbles.length).toBe(4);
    const first = Number(bubbles[0].attributes("style")?.match(/opacity:\s*([\d.]+)/)?.[1]);
    const last = Number(bubbles[3].attributes("style")?.match(/opacity:\s*([\d.]+)/)?.[1]);
    expect(first).toBeLessThan(last);
    expect(last).toBe(1);
    wrapper.unmount();
  });

  it("气泡容器可滚动、仅顶部小条渐隐、底色加深（源码契约，需求4）", () => {
    const capsule = src("../components/ai/AiCapsule.vue");
    expect(capsule).toContain("mask-image: linear-gradient");
    // 只有最顶部一小条渐隐（12% 即全显），其余清晰。
    expect(capsule).toContain("transparent 0%, #000 12%");
    // 浮层可上下滚动，滚轮不再穿透到笔记。
    expect(capsule).toContain("overflow-y: auto");
    expect(capsule).toContain("pointer-events: auto");
    expect(capsule).toContain("max-height: 40vh");
    // 气泡底色加深提高可读性（58% → 82%）。
    expect(capsule).toContain("var(--c-bg-elev) 82%, transparent");
    // 液态玻璃配方与项目既有一致。
    expect(capsule).toContain("backdrop-filter: blur(28px) saturate(1.6)");
  });

  it("点气泡广播展开事件并写右栏旗标（宽屏）", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");
    const ai = useAiStore();
    ai.messages.push({ role: "assistant", content: "回答" });
    await nextTick();
    const events: string[] = [];
    window.addEventListener("kbsite:capsule-open-panel", () => events.push("expand"));
    await wrapper.find("[data-test='capsule-bubble-assistant']").trigger("click");
    expect(events).toEqual(["expand"]);
    expect(useUiStore().aiRailOpen).toBe(true);
    wrapper.unmount();
  });

  it("需求5：助手气泡渲染 markdown/公式，用户气泡保持纯文本", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");
    const ai = useAiStore();
    ai.messages.push(
      { role: "user", content: "什么是 $x^2$？" },
      { role: "assistant", content: "公式 $x^2$ 与 **重点**" },
    );
    await nextTick();
    // 流式渲染节流 ~100ms，等一拍再断言净化后的 HTML。
    await new Promise((r) => setTimeout(r, 180));
    await nextTick();
    const md = wrapper.find("[data-test='capsule-bubble-assistant']").findComponent(AiMarkdown);
    expect(md.exists()).toBe(true);
    expect(md.find(".katex").exists()).toBe(true);
    expect(md.find("strong").exists()).toBe(true);
    // 用户输入不做 markdown 解析（与面板同纪律），原文直显。
    const userText = wrapper.find("[data-test='capsule-bubble-user']").find(".ai-capsule__bubble-text");
    expect(userText.text()).toContain("$x^2$");
    expect(userText.find(".katex").exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("平板 / 窄屏适配", () => {
  it("compact 视口挂适配类，气泡展开不写右栏让位旗标", async () => {
    await setViewport(true);
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    expect(wrapper.find("[data-test='ai-capsule']").classes()).toContain("ai-capsule--compact");
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");
    const ai = useAiStore();
    ai.messages.push({ role: "assistant", content: "回答" });
    await nextTick();
    await wrapper.find("[data-test='capsule-bubble-assistant']").trigger("click");
    expect(useUiStore().aiRailOpen).toBe(false);
    wrapper.unmount();
  });

  it("窄屏断点与触控目标规则真实存在于样式源", () => {
    const capsule = src("../components/ai/AiCapsule.vue");
    expect(capsule).toContain("@media (max-width: 900px)");
    expect(capsule).toContain("@media (max-width: 640px)");
    expect(capsule).toContain("env(safe-area-inset-bottom");
    // 模式卡触控目标 ≥44px。
    expect(capsule).toContain("min-height: 44px");
    expect(capsule).toContain("min-height: 48px");
  });

  it("换书复位模式闸（防串味）", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");
    expect(wrapper.find("[data-test='capsule-chip']").exists()).toBe(true);
    await wrapper.setProps({ slug: "book-b" });
    await nextTick();
    expect(wrapper.find("[data-test='capsule-chip']").exists()).toBe(false);
    expect((wrapper.find("[data-test='capsule-input']").element as HTMLInputElement).disabled).toBe(
      true,
    );
    wrapper.unmount();
  });

  it("无 slug 时胶囊整体不渲染", () => {
    const wrapper = mount(AiCapsule, { props: { slug: "" } });
    expect(wrapper.find("[data-test='ai-capsule']").exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("悬浮模式抽屉与气泡滚轮断链修复", () => {
  /** 从 SFC 源码抠出某条 CSS 规则的声明体（只匹配精确选择器）。 */
  function cssRule(selector: string): string {
    const capsule = src("../components/ai/AiCapsule.vue");
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const match = capsule.match(new RegExp(`${escaped}\\s*\\{([\\s\\S]*?)\\}`));
    expect(match, `缺少 ${selector} 规则`).not.toBeNull();
    return match![1];
  }

  it("抽屉为 absolute 悬浮层：锚定输入条 composer 上方、不占布局高度、层级高于气泡", () => {
    const rule = cssRule(".ai-capsule__drawer");
    // absolute/fixed 悬浮定位，不再是 relative 占位撑高 flex 列。
    expect(rule).toMatch(/position:\s*(absolute|fixed)/);
    expect(rule).not.toMatch(/position:\s*relative/);
    // bottom:100% 相对 composer（高度=输入条），而不是含气泡列表的整个胶囊。
    expect(rule).toMatch(/bottom:\s*calc\(100%\s*\+\s*var\(--sp-2\)\)/);
    // 层级高于气泡浮层（气泡无独立 z-index）。
    expect(rule).toMatch(/z-index:\s*3/);
    // 圆角卡片 + 阴影 + tokens 配色（深浅色随主题变量）。
    expect(rule).toContain("border-radius: var(--r-lg)");
    expect(rule).toContain("box-shadow: var(--shadow-3)");
    expect(rule).toContain("var(--c-bg-elev)");
  });

  it("抽屉与胶囊条同属 composer 包裹层，气泡列表在包裹层之前", async () => {
    // 新锚点：composer 必须建立 positioned containing block。
    expect(cssRule(".ai-capsule__composer")).toMatch(/position:\s*relative/);

    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    const composer = wrapper.find(".ai-capsule__composer");
    expect(composer.exists()).toBe(true);
    // Transition 在 @vue/test-utils 里默认是 stub 包裹层，因此用「是否在
    // composer 内」判断真实 DOM 的归属（真实浏览器里 Transition 不生成节点）。
    expect(composer.find("[data-test='capsule-drawer']").exists()).toBe(true);
    expect(composer.find("[data-test='capsule-bar']").exists()).toBe(true);
    expect(wrapper.find("[data-test='capsule-drawer']").element.closest(".ai-capsule__composer")).toBe(
      composer.element,
    );

    // 选问答并放两条历史：气泡列表在 composer 之前，且不在 composer 里。
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");
    useAiStore().messages.push(
      { role: "user", content: "第一问" },
      { role: "assistant", content: "第一答" },
    );
    await nextTick();
    const bubbles = wrapper.find("[data-test='capsule-bubbles']").element;
    expect(composer.find("[data-test='capsule-bubbles']").exists()).toBe(false);
    expect(
      bubbles.compareDocumentPosition(composer.element) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();

    // 从 chip 重开抽屉：抽屉仍挂在 composer 上，不进入气泡列表。
    await wrapper.find("[data-test='capsule-chip']").trigger("click");
    const drawer = wrapper.find("[data-test='capsule-drawer']").element;
    expect(composer.find("[data-test='capsule-drawer']").exists()).toBe(true);
    expect(bubbles.contains(drawer)).toBe(false);
    wrapper.unmount();
  });

  it("从气泡展开完整面板时收起模式抽屉，输入条收起后不留孤立浮层", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");
    useAiStore().messages.push({ role: "assistant", content: "回答" });
    await nextTick();
    await wrapper.find("[data-test='capsule-chip']").trigger("click");
    expect(wrapper.find("[data-test='capsule-drawer']").exists()).toBe(true);

    await wrapper.find("[data-test='capsule-bubble-assistant']").trigger("click");
    expect(wrapper.find("[data-test='capsule-drawer']").exists()).toBe(false);
    expect(wrapper.find("[data-test='capsule-bar']").exists()).toBe(false);
    wrapper.unmount();
  });

  it("气泡内层不再是 contain 滚动器：限高截断，滚动统一交给外层历史容器", () => {
    const inner = cssRule(".ai-capsule__bubble-text");
    expect(inner).not.toContain("overscroll-behavior");
    expect(inner).not.toMatch(/overflow-y:\s*auto/);
    expect(inner).toContain("overflow: hidden");
    expect(inner).toContain("max-height: 32vh");
    // 外层历史容器仍是唯一纵向滚动器（悬浮气泡上滚轮可滚历史）。
    const outer = cssRule(".ai-capsule__bubbles");
    expect(outer).toContain("overflow-y: auto");
    expect(outer).toContain("overscroll-behavior: contain");
  });

  it("有气泡历史时打开抽屉：两者共存，抽屉浮在气泡之上且外点收起不变", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");
    const ai = useAiStore();
    ai.messages.push(
      { role: "user", content: "第一问" },
      { role: "assistant", content: "第一答" },
    );
    await nextTick();
    expect(wrapper.find("[data-test='capsule-bubbles']").exists()).toBe(true);
    // chip 重开抽屉：气泡列表仍在 DOM（抽屉不挤占布局）。
    await wrapper.find("[data-test='capsule-chip']").trigger("click");
    expect(wrapper.find("[data-test='capsule-drawer']").exists()).toBe(true);
    expect(wrapper.find("[data-test='capsule-bubbles']").exists()).toBe(true);
    // 外点收起逻辑不变：点到胶囊之外抽屉关闭。
    const outside = document.createElement("div");
    document.body.appendChild(outside);
    outside.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    await nextTick();
    expect(wrapper.find("[data-test='capsule-drawer']").exists()).toBe(false);
    outside.remove();
    wrapper.unmount();
  });
});

describe("阅读外壳接线", () => {
  it("ReaderLayout 只在 doc 路由挂载胶囊，slug 取路由参数", () => {
    const layout = src("../views/ReaderLayout.vue");
    expect(layout).toContain('import AiCapsule from "@/components/ai/AiCapsule.vue"');
    expect(layout).toContain('<AiCapsule :slug="capsuleSlug" />');
    expect(layout).toContain('route.name === "doc"');
  });

  it("DocView 广播当前章节、卸载清空，并接收胶囊展开事件", () => {
    const doc = src("../views/DocView.vue");
    expect(doc).toContain("kbsite:doc-chapter");
    expect(doc).toContain("kbsite:capsule-open-panel");
    expect(doc).toContain('ref="aiDockRef"');
    // 正文底部补偿胶囊高度，末段笔记不被遮。
    expect(doc).toContain("calc(var(--sp-6) + 76px)");
  });
});

describe("v2.1.2 未选模式整条可点（需求5）", () => {
  /** 从 SFC 源码抠出某条 CSS 规则的声明体（只匹配精确选择器）。 */
  function cssRule(selector: string): string {
    const capsule = src("../components/ai/AiCapsule.vue");
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const match = capsule.match(new RegExp(`${escaped}\\s*\\{([\\s\\S]*?)\\}`));
    expect(match, `缺少 ${selector} 规则`).not.toBeNull();
    return match![1];
  }

  it("禁用输入框与发送按钮让点击穿透到胶囊条（pointer-events:none）", () => {
    // 真实浏览器里 disabled 控件不冒泡 click：点输入框区域会落空。
    // pointer-events:none 让点击直接命中 bar 的 onCapsuleClick → 拉抽屉。
    expect(cssRule(".ai-capsule__input:disabled")).toMatch(/pointer-events:\s*none/);
    expect(cssRule(".ai-capsule__send:disabled")).toMatch(/pointer-events:\s*none/);
  });

  it("未选模式整条呈可点手型（pick 修饰类），选定后移除", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    const bar = wrapper.find("[data-test='capsule-bar']");
    expect(bar.classes()).toContain("ai-capsule__bar--pick");
    expect(cssRule(".ai-capsule__bar--pick")).toMatch(/cursor:\s*pointer/);
    await bar.trigger("click");
    await wrapper.find("[data-test='capsule-mode-chat']").trigger("click");
    expect(wrapper.find("[data-test='capsule-bar']").classes()).not.toContain(
      "ai-capsule__bar--pick",
    );
    expect(
      (wrapper.find("[data-test='capsule-input']").element as HTMLInputElement).disabled,
    ).toBe(false);
    wrapper.unmount();
  });

  it("未选模式点胶囊条任意处（穿透后命中 bar）拉出三模式抽屉", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    expect(wrapper.find("[data-test='capsule-drawer']").exists()).toBe(false);
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    const drawer = wrapper.find("[data-test='capsule-drawer']");
    expect(drawer.exists()).toBe(true);
    expect(wrapper.find("[data-test='capsule-mode-chat']").exists()).toBe(true);
    expect(wrapper.find("[data-test='capsule-mode-feynman']").exists()).toBe(true);
    expect(wrapper.find("[data-test='capsule-mode-quiz']").exists()).toBe(true);
    wrapper.unmount();
  });
});
