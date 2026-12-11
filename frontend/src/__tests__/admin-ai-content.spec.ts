/**
 * 管理端「用户发给 AI 的内容」页接线测试（1.2.1 任务B）。
 *
 * 钉住：三模式内容渲染、模式过滤、导出先签名再浏览器直连（<a> 带不了 Bearer）。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/adminAiContent", () => ({
  listAiContent: vi.fn(),
  signAiContentExport: vi.fn(),
}));

vi.mock("@/api/adminClient", () => ({
  adminHttp: { defaults: { baseURL: "/api/v1" } },
}));

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "disabled", "loading"],
    emits: ["click"],
    template: '<button class="stub-button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  NInput: {
    name: "NInput",
    props: ["value", "size", "placeholder"],
    emits: ["update:value"],
    template: '<input class="stub-input" :value="value" @input="$emit(\'update:value\', $event.target.value)" />',
  },
  NSelect: {
    name: "NSelect",
    props: ["value", "size", "options"],
    emits: ["update:value"],
    template: '<select class="stub-select" :value="value" @change="$emit(\'update:value\', $event.target.value)"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select>',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
  useMessage: () => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn() }),
}));

import AdminAiContentView from "@/views/admin/AdminAiContentView.vue";
import * as api from "@/api/adminAiContent";

const PAGE = {
  items: [
    {
      id: "m1", user_id: "u1", user_email: "reader@example.com", space_id: null, book_name: "",
      mode: "chat", mode_label: "AI 问答", chapter: "", turn_index: 0, round_id: "",
      content: "epsilon 是什么？", reply_content: "epsilon 是任意小的正数。",
      created_at: "2026-12-02T00:00:00+00:00",
    },
    {
      id: "m2", user_id: "u1", user_email: "reader@example.com", space_id: null, book_name: "",
      mode: "feynman", mode_label: "费曼讲解", chapter: "极限", turn_index: 2, round_id: "r1",
      content: "我用自己的话讲一遍极限", created_at: "2026-12-02T00:01:00+00:00",
    },
    {
      id: "m3", user_id: "u1", user_email: "reader@example.com", space_id: null, book_name: "",
      mode: "quiz", mode_label: "命题测验", chapter: "极限", turn_index: 0, round_id: "s1",
      content: "第1题（答对）：题干｜用户选第0项", created_at: "2026-12-02T00:02:00+00:00",
    },
  ],
  total: 3, page: 1, size: 20,
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.listAiContent).mockResolvedValue(PAGE as never);
});

describe("管理端用户 AI 内容页", () => {
  it("渲染三模式用户原话与模式标签", async () => {
    const wrapper = mount(AdminAiContentView);
    await flushPromises();
    const text = wrapper.text();
    expect(text).toContain("epsilon 是什么？");
    expect(text).toContain("我用自己的话讲一遍极限");
    expect(text).toContain("AI 问答");
    expect(text).toContain("费曼讲解");
    expect(text).toContain("命题测验");
    expect(wrapper.findAll(".aic__item").length).toBe(3);
    wrapper.unmount();
  });

  it("v1.2.4：同屏展示 AI 回复；无回复的行不渲染回复块", async () => {
    const wrapper = mount(AdminAiContentView);
    await flushPromises();
    const replies = wrapper.findAll(".aic__reply");
    expect(replies.length).toBe(1);
    expect(replies[0].text()).toContain("epsilon 是任意小的正数。");
    expect(wrapper.text()).toContain("AI 回复");
    wrapper.unmount();
  });

  it("模式过滤传给接口", async () => {
    const wrapper = mount(AdminAiContentView);
    await flushPromises();
    await wrapper.find("[data-test='aic-mode']").setValue("feynman");
    await wrapper.find("[data-test='aic-search']").trigger("click");
    await flushPromises();
    const lastCall = vi.mocked(api.listAiContent).mock.calls.at(-1);
    expect(lastCall?.[0]).toMatchObject({ mode: "feynman" });
    wrapper.unmount();
  });

  it("导出先签名再触发浏览器下载", async () => {
    vi.mocked(api.signAiContentExport).mockResolvedValue({
      url: "/api/v1/admin/ai-content/export?e=1&u=x&n=y&s=z",
      expires_at: 1,
    } as never);
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const wrapper = mount(AdminAiContentView);
    await flushPromises();
    await wrapper.find("[data-test='aic-export']").trigger("click");
    await flushPromises();
    expect(api.signAiContentExport).toHaveBeenCalled();
    expect(clickSpy).toHaveBeenCalled();
    clickSpy.mockRestore();
    wrapper.unmount();
  });
});
