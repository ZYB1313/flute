/**
 * 1.2.1 任务七：边栏加宽 + 主区让位的接线契约。
 *
 * happy-dom 不做布局，这里钉住「类名/令牌/旗标通路」这些装配面：
 * - 右栏宽度用 --w-ai-rail 令牌（加宽），不再是写死的 420px；
 * - AiDock 开合（宽屏）写 ui.aiRailOpen，小屏恒 false；
 * - ReaderLayout 主区按旗标挂 --ai-open 类（padding-right 让位）；
 * - 令牌与让位规则真实存在于样式源（纯几何由 e2e 真机量）。
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { createPinia, setActivePinia } from "pinia";
import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

function src(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf-8");
}

/** 可控 matchMedia（与 responsive-shell.spec 同款）：驱动 isCompact。 */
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
async function setCompact(compact: boolean): Promise<void> {
  mediaState.queries.set("(max-width: 900px)", compact);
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
  GUIDE_HINT: "深度探索模式下，AI 会更多地引导用户理解概念；备考复习模式下，AI 会更多地引导用户练习解题",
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
vi.mock("naive-ui", () => ({
  useMessage: () => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() }),
  NButton: { name: "NButton", props: ["type", "size", "disabled", "loading", "secondary", "quaternary", "text"], emits: ["click"], template: '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>' },
  NInput: { name: "NInput", props: ["value", "type", "placeholder", "autosize", "disabled"], emits: ["update:value"], template: '<textarea :value="value" @input="$emit(\'update:value\', $event.target.value)"></textarea>' },
  NInputNumber: { name: "NInputNumber", props: ["value", "min", "max"], emits: ["update:value"], template: '<input type="number" :value="value" />' },
  NSelect: { name: "NSelect", props: ["value", "options", "placeholder", "filterable", "tag", "consistentMenuWidth", "maxTagCount"], emits: ["update:value"], template: '<select :value="value"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select>' },
  NSpin: { name: "NSpin", props: ["size", "show"], template: '<div class="stub-spin" />' },
}));

describe("边栏加宽与让位（1.2.1 任务七）", () => {
  beforeEach(() => {
    mediaState.queries.clear();
    installMatchMedia();
    setActivePinia(createPinia());
    vi.clearAllMocks();
  });
  afterEach(() => vi.unstubAllGlobals());

  it("右栏宽度用 --w-ai-rail 令牌，令牌上限大于旧 420px", () => {
    const dock = src("../components/ai/AiDock.vue");
    expect(dock).toContain("width: min(var(--w-ai-rail), 100vw)");
    const tokens = src("../styles/tokens.css");
    expect(tokens).toContain("--w-ai-rail: clamp(420px, 42vw, 560px)");
  });

  it("主区让位规则存在且带过渡与 reduced-motion 降级", () => {
    const layout = src("../views/ReaderLayout.vue");
    expect(layout).toContain("reader-layout__main--ai-open");
    expect(layout).toContain("padding-right: var(--w-ai-rail)");
    expect(layout).toContain("transition: padding-right");
    expect(layout).toContain("prefers-reduced-motion");
    expect(layout).toContain(":class=\"{ 'reader-layout__main--ai-open': ui.aiRailOpen }\"");
  });

  it("AiDock 宽屏展开写旗标，收起清旗标", async () => {
    await setCompact(false);
    const { useUiStore } = await import("@/stores/ui");
    const AiDock = (await import("@/components/ai/AiDock.vue")).default;
    const wrapper = mount(AiDock, { props: { slug: "book-a", chapter: "极限" } });
    const ui = useUiStore();
    expect(ui.aiRailOpen).toBe(false);

    await wrapper.find("[data-test='dock-chat']").trigger("click");
    expect(ui.aiRailOpen).toBe(true);

    await wrapper.find("[data-test='dock-rail-close']").trigger("click");
    expect(ui.aiRailOpen).toBe(false);
    wrapper.unmount();
  });

  it("小屏（底部抽屉）展开不写让位旗标", async () => {
    await setCompact(true);
    const { useUiStore } = await import("@/stores/ui");
    const AiDock = (await import("@/components/ai/AiDock.vue")).default;
    const wrapper = mount(AiDock, { props: { slug: "book-a", chapter: "极限" } });
    const ui = useUiStore();
    await wrapper.find("[data-test='dock-chat']").trigger("click");
    expect(ui.aiRailOpen).toBe(false);
    wrapper.unmount();
  });
});
