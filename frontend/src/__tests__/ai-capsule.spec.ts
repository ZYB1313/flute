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
  SESSION_TYPE_LABELS: { diagnostic: "诊断", specialized: "专项", review: "复习" },
  streamQuiz: vi.fn(),
  submitQuizAttempt: vi.fn(),
  addToReviewQueue: vi.fn(),
  newSubmissionId: vi.fn(() => "sub-1"),
}));

import { streamChat } from "@/api/aiStream";
import AiCapsule from "@/components/ai/AiCapsule.vue";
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
  it("选费曼出 chip「费曼模式」，进入 setup 态", async () => {
    const wrapper = mount(AiCapsule, { props: { slug: "book-a" } });
    await wrapper.find("[data-test='capsule-bar']").trigger("click");
    await wrapper.find("[data-test='capsule-mode-feynman']").trigger("click");
    expect(wrapper.find("[data-test='capsule-chip']").text()).toContain("费曼模式");
    const feynman = useFeynmanStore();
    expect(feynman.status).toBe("setup");
    expect(feynman.spaceSlug).toBe("book-a");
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

  it("气泡容器带渐隐 mask 与穿透滚动样式（源码契约）", () => {
    const capsule = src("../components/ai/AiCapsule.vue");
    expect(capsule).toContain("mask-image: linear-gradient");
    expect(capsule).toContain("pointer-events: none");
    expect(capsule).toContain("pointer-events: auto");
    expect(capsule).toContain("max-height: 40vh");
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