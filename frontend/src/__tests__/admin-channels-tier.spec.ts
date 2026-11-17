/**
 * 通道页「免费/付费」分类的前端门禁。
 *
 * 站主要求：管理员端接入 API 时要分免费模型/付费模型。分类在**新增时**选定，
 * 列表里要能看见（否则运营无从核对路由按什么分配）。这里用真实 mount + DOM
 * 断言，而不是查类型定义 —— 类型对了但模板没渲染，运营照样看不见。
 */
import { createPinia, setActivePinia } from "pinia";
import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

const consoleApi = vi.hoisted(() => ({
  listChannels: vi.fn(),
  createChannel: vi.fn(),
  rotateChannelKey: vi.fn(),
  toggleChannel: vi.fn(),
  listChannelUsage: vi.fn(),
  listChannelBalances: vi.fn(),
  getChannelBalance: vi.fn(),
}));
vi.mock("@/api/adminConsole", () => consoleApi);

vi.mock("naive-ui", () => ({
  NSpin: { name: "NSpin", props: ["show"], template: '<div class="stub-spin"><slot /></div>' },
  NButton: {
    name: "NButton",
    props: ["size", "type", "secondary", "disabled", "loading", "quaternary", "text"],
    emits: ["click"],
    template:
      '<button class="stub-button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  NSwitch: {
    name: "NSwitch",
    props: ["value", "disabled"],
    emits: ["update:value"],
    template:
      '<button class="stub-switch" @click="$emit(\'update:value\', !value)"><slot /></button>',
  },
  NInput: {
    name: "NInput",
    props: ["value", "type", "placeholder", "size"],
    emits: ["update:value"],
    template:
      '<input class="stub-input" :value="value" @input="$emit(\'update:value\', $event.target.value)" />',
  },
  NInputNumber: {
    name: "NInputNumber",
    props: ["value", "min", "max", "size"],
    emits: ["update:value"],
    template:
      '<input class="stub-number" type="number" :value="value" @input="$emit(\'update:value\', Number($event.target.value))" />',
  },
  // 可交互的 select 桩：把 options 渲染成按钮，点击即选中，便于测试驱动。
  NSelect: {
    name: "NSelect",
    props: ["value", "options", "size", "placeholder"],
    emits: ["update:value"],
    template:
      '<div class="stub-select"><button v-for="opt in options" :key="opt.value" ' +
      'class="stub-select-option" :data-value="opt.value" ' +
      '@click="$emit(\'update:value\', opt.value)">{{ opt.label }}</button></div>',
  },
  NTag: { name: "NTag", props: ["type", "size"], template: '<span class="stub-tag"><slot /></span>' },
  useMessage: () => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() }),
  useDialog: () => ({ warning: vi.fn(), error: vi.fn() }),
}));

function channelRow(over: Record<string, unknown> = {}) {
  return {
    id: "c1",
    name: "GLM-4-Flash",
    provider: "zhipu",
    model: "glm-4-flash",
    tier: "free",
    key_mask: "sk-****cdef",
    key_configured: true,
    weight: 1,
    upstream_max_concurrency: 30,
    upstream_max_rpm: 200,
    upstream_max_tpm: 1000000,
    health_score: 100,
    cooldown_until: null,
    success_count: 12,
    fail_count: 0,
    enabled: true,
    auto_disabled_reason: null,
    created_at: "2026-11-14T10:00:00+00:00",
    ...over,
  };
}

async function mountView() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const { createRouter, createMemoryHistory } = await import("vue-router");
  const blank = { template: "<div />" };
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: "/", component: blank }],
  });
  await router.push("/");
  await router.isReady();
  const View = (await import("@/views/admin/AdminChannelsView.vue")).default;
  return mount(View, { global: { plugins: [pinia, router] }, attachTo: document.body });
}

describe("通道页免费/付费分类", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    document.body.replaceChildren();
    consoleApi.listChannels.mockResolvedValue({
      items: [channelRow(), channelRow({ id: "c2", name: "DeepSeek", tier: "paid" })],
    });
    consoleApi.listChannelUsage.mockResolvedValue({ items: [] });
    consoleApi.listChannelBalances.mockResolvedValue({ items: [], floor_cny: "1" });
  });

  it("列表渲染免费/付费标签，运营能看见每条通道的分类", async () => {
    const wrapper = await mountView();
    await vi.waitFor(() => expect(wrapper.findAll("[data-test='channel-row']").length).toBe(2));

    const rows = wrapper.findAll("[data-test='channel-row']");
    expect(rows[0].text()).toContain("免费");
    expect(rows[1].text()).toContain("付费");
    wrapper.unmount();
  });

  it("新增表单默认免费，选付费后提交payload带tier=paid", async () => {
    consoleApi.createChannel.mockResolvedValue(channelRow({ id: "c3", tier: "paid" }));
    const wrapper = await mountView();
    await vi.waitFor(() => expect(wrapper.findAll("[data-test='channel-row']").length).toBe(2));

    await wrapper.find("[data-test='channel-add']").trigger("click");
    await wrapper.find("[data-test='channel-name-input']").setValue("新付费通道");
    await wrapper.find("[data-test='channel-model-input']").setValue("deepseek-flash");
    await wrapper.find("[data-test='channel-url-input']").setValue("https://api.deepseek.com");
    await wrapper.find("[data-test='channel-newkey-input']").setValue("sk-test-tier-abcdef123456");

    // 默认免费：不点选直接提交，payload 的 tier 应是 free。
    const tierSelect = wrapper.find("[data-test='channel-tier-select']");
    expect(tierSelect.exists()).toBe(true);

    await tierSelect.find("[data-value='paid']").trigger("click");
    await wrapper.find("[data-test='channel-create-save']").trigger("click");
    await vi.waitFor(() => expect(consoleApi.createChannel).toHaveBeenCalled());

    const payload = consoleApi.createChannel.mock.calls[0][0];
    expect(payload.tier).toBe("paid");
    wrapper.unmount();
  });

  it("不点选分类直接提交时默认免费（既有运营习惯不被破坏）", async () => {
    consoleApi.createChannel.mockResolvedValue(channelRow({ id: "c4" }));
    const wrapper = await mountView();
    await vi.waitFor(() => expect(wrapper.findAll("[data-test='channel-row']").length).toBe(2));

    await wrapper.find("[data-test='channel-add']").trigger("click");
    await wrapper.find("[data-test='channel-name-input']").setValue("新免费通道");
    await wrapper.find("[data-test='channel-model-input']").setValue("glm-4-flash-250414");
    await wrapper.find("[data-test='channel-url-input']").setValue("https://open.bigmodel.cn");
    await wrapper.find("[data-test='channel-newkey-input']").setValue("sk-test-tier-free123456");
    await wrapper.find("[data-test='channel-create-save']").trigger("click");
    await vi.waitFor(() => expect(consoleApi.createChannel).toHaveBeenCalled());

    expect(consoleApi.createChannel.mock.calls[0][0].tier).toBe("free");
    wrapper.unmount();
  });
});