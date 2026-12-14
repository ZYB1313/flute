/**
 * P3-3 门禁一的前端半边：**DOM 内不存在 Key 与 base_url**。
 *
 * 后端半边在 `test_stage_p3_3_admin_gates.py`（查响应体全文）。两边都要有：
 * 后端不返回但前端从别处拼出来（比如把入参回显到表单）一样是泄漏。
 *
 * 这里用真实 mount + 真实 DOM 文本扫描，而不是查类型定义 —— 类型对了但模板
 * 写了 `{{ row.base_url }}` 照样泄漏，只有渲染后的 DOM 说了算。
 */
import { createPinia, setActivePinia } from "pinia";
import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

const FAKE_KEY = "sk-test-0123456789abcdef0123456789abcdef";
const FAKE_BASE_URL = "https://upstream-secret.example.internal/v1";

const consoleApi = vi.hoisted(() => ({
  listSpaces: vi.fn(),
  createSpace: vi.fn(),
  getSpace: vi.fn(),
  getSpaceTree: vi.fn(),
  softDeleteNode: vi.fn(),
  restoreNode: vi.fn(),
  replaceNode: vi.fn(),
  listVersions: vi.fn(),
  getBatchProgress: vi.fn(),
  getBatchFailures: vi.fn(),
  retryBatch: vi.fn(),
  cleanupTemp: vi.fn(),
  listSpaceTags: vi.fn(),
  createTag: vi.fn(),
  renameTag: vi.fn(),
  deleteTag: vi.fn(),
  listChannels: vi.fn(),
  createChannel: vi.fn(),
  rotateChannelKey: vi.fn(),
  toggleChannel: vi.fn(),
  deleteChannel: vi.fn(),
  listChannelUsage: vi.fn(),
  createCodeBatch: vi.fn(),
  listCodeBatches: vi.fn(),
  listCodes: vi.fn(),
  revokeCode: vi.fn(),
  getSystemStatus: vi.fn(),
}));
vi.mock("@/api/adminConsole", () => consoleApi);

const legacyApi = vi.hoisted(() => ({
  listAdminSpaces: vi.fn(),
  listImportBatches: vi.fn(),
  getImportReport: vi.fn(),
  uploadImportZip: vi.fn(),
}));
vi.mock("@/api/adminApi", () => legacyApi);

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
  NSelect: {
    name: "NSelect",
    props: ["value", "options", "size", "placeholder"],
    emits: ["update:value"],
    template: '<div class="stub-select" />',
  },
  NTag: { name: "NTag", props: ["type", "size"], template: '<span class="stub-tag"><slot /></span>' },
  NProgress: { name: "NProgress", props: ["percentage", "status"], template: '<div class="stub-progress" />' },
  NModal: {
    name: "NModal",
    props: ["show", "preset", "title"],
    template: '<div class="stub-modal"><slot /><slot name="footer" /></div>',
  },
  NPopconfirm: {
    name: "NPopconfirm",
    emits: ["positive-click", "negative-click"],
    template:
      '<div class="stub-popconfirm"><slot name="trigger" />' +
      '<button class="stub-popconfirm-ok" @click="$emit(\'positive-click\')">确认</button>' +
      '<button class="stub-popconfirm-cancel" @click="$emit(\'negative-click\')">取消</button></div>',
  },
  useMessage: () => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() }),
  useDialog: () => ({ warning: vi.fn(), error: vi.fn() }),
}));

function channelRow(over: Record<string, unknown> = {}) {
  return {
    id: "c1",
    name: "GLM-4-Flash",
    provider: "zhipu",
    model: "glm-4-flash",
    key_mask: "sk-****cdef",
    key_configured: true,
    weight: 1,
    tier: "free",
    upstream_max_concurrency: 30,
    upstream_max_rpm: 200,
    upstream_max_tpm: 1000000,
    health_score: 100,
    cooldown_until: null,
    success_count: 12,
    fail_count: 0,
    enabled: true,
    created_at: "2026-11-14T10:00:00+00:00",
    ...over,
  };
}

async function mountView(name: string) {
  const pinia = createPinia();
  setActivePinia(pinia);
  const { createRouter, createMemoryHistory } = await import("vue-router");
  const blank = { template: "<div />" };
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", component: blank },
      { path: "/admin/channels", name: "admin-channels", component: blank },
      { path: "/admin/books", name: "admin-books", component: blank },
      { path: "/admin/codes", name: "admin-codes", component: blank },
      { path: "/admin/system", name: "admin-system", component: blank },
      { path: "/admin/tags", name: "admin-tags", component: blank },
    ],
  });
  await router.push("/");
  await router.isReady();
  const View = (await import(`@/views/admin/${name}.vue`)).default;
  return mount(View, { global: { plugins: [pinia, router] }, attachTo: document.body });
}

/** 扫描整个 document 的可见文本与全部属性值。 */
function domContains(needle: string): boolean {
  if (document.body.textContent?.includes(needle)) return true;
  const all = document.body.querySelectorAll("*");
  for (const el of all) {
    for (const attr of Array.from(el.attributes)) {
      if (attr.value.includes(needle)) return true;
    }
    if (el instanceof HTMLInputElement && el.value.includes(needle)) return true;
  }
  return false;
}

describe("门禁一：后台 DOM 内不存在 Key 与 base_url", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    document.body.replaceChildren();
    consoleApi.listChannels.mockResolvedValue({ items: [channelRow()] });
    consoleApi.listChannelUsage.mockResolvedValue({ items: [] });
    consoleApi.listSpaces.mockResolvedValue([]);
    consoleApi.listCodeBatches.mockResolvedValue({ items: [] });
    consoleApi.listCodes.mockResolvedValue({ items: [] });
    legacyApi.listAdminSpaces.mockResolvedValue([]);
  });

  it("通道页渲染后 DOM 里没有明文 Key，也没有 base_url", async () => {
    const wrapper = await mountView("AdminChannelsView");
    await vi.waitFor(() => expect(wrapper.findAll("[data-test='channel-row']").length).toBe(1));

    expect(domContains(FAKE_KEY)).toBe(false);
    expect(domContains(FAKE_BASE_URL)).toBe(false);
    expect(domContains("upstream-secret")).toBe(false);
    // 掩码要真的显示出来，否则运营无从判断哪条通道配过 Key。
    expect(wrapper.text()).toContain("sk-****cdef");
    wrapper.unmount();
  });

  it("即使后端多返回了 base_url 与明文 Key，页面也不渲染它们", async () => {
    // 模拟后端被误改、多吐了敏感字段的情形。前端类型是白名单，
    // 模板只渲染声明过的字段，所以这层必须挡住。
    consoleApi.listChannels.mockResolvedValue({
      items: [channelRow({ base_url: FAKE_BASE_URL, api_key: FAKE_KEY, key_encrypted: "cipher" })],
    });
    const wrapper = await mountView("AdminChannelsView");
    await vi.waitFor(() => expect(wrapper.findAll("[data-test='channel-row']").length).toBe(1));

    expect(domContains(FAKE_KEY)).toBe(false);
    expect(domContains(FAKE_BASE_URL)).toBe(false);
    expect(domContains("cipher")).toBe(false);
    wrapper.unmount();
  });

  it("改 Key 提交后不把新 Key 回显到任何地方", async () => {
    const newKey = "sk-test-rotated-aaaaaaaaaaaaaaaaaaaaaaaa";
    consoleApi.rotateChannelKey.mockResolvedValue({ id: "c1", key_mask: "sk-****aaaa" });
    const wrapper = await mountView("AdminChannelsView");
    await vi.waitFor(() => expect(wrapper.findAll("[data-test='channel-row']").length).toBe(1));

    await wrapper.find("[data-test='channel-rotate']").trigger("click");
    const input = wrapper.find("[data-test='channel-key-input']");
    await input.setValue(newKey);
    await wrapper.find("[data-test='channel-key-save']").trigger("click");
    await vi.waitFor(() => expect(consoleApi.rotateChannelKey).toHaveBeenCalled());

    expect(consoleApi.rotateChannelKey).toHaveBeenCalledWith("c1", newKey);
    expect(domContains(newKey)).toBe(false);
    wrapper.unmount();
  });

  it("新增通道表单里的 base_url 输入框提交后被清空", async () => {
    consoleApi.createChannel.mockResolvedValue(channelRow({ id: "c2" }));
    const wrapper = await mountView("AdminChannelsView");
    await vi.waitFor(() => expect(wrapper.findAll("[data-test='channel-row']").length).toBe(1));

    await wrapper.find("[data-test='channel-add']").trigger("click");
    await wrapper.find("[data-test='channel-name-input']").setValue("新通道");
    await wrapper.find("[data-test='channel-provider-input']").setValue("zhipu");
    await wrapper.find("[data-test='channel-model-input']").setValue("glm-4");
    await wrapper.find("[data-test='channel-url-input']").setValue(FAKE_BASE_URL);
    await wrapper.find("[data-test='channel-newkey-input']").setValue(FAKE_KEY);
    await wrapper.find("[data-test='channel-create-save']").trigger("click");
    await vi.waitFor(() => expect(consoleApi.createChannel).toHaveBeenCalled());

    expect(domContains(FAKE_KEY)).toBe(false);
    expect(domContains(FAKE_BASE_URL)).toBe(false);
    wrapper.unmount();
  });
});

describe("I17 明文一次性展示", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    document.body.replaceChildren();
    consoleApi.listCodeBatches.mockResolvedValue({ items: [] });
    consoleApi.listCodes.mockResolvedValue({ items: [] });
    consoleApi.listSpaces.mockResolvedValue([
      { id: "s1", slug: "calc", name: "微积分", description: null, visibility: "licensed", node_count: 0, is_archived: false, documents: 0, tags: 0, graph_nodes: 0, size_bytes: 0, last_import_at: null },
    ]);
  });

  it("生成后明文上屏，并提供复制全部与下载 txt", async () => {
    consoleApi.createCodeBatch.mockResolvedValue({
      batch: "console:秋季班",
      count: 2,
      codes: ["ABCD1234EFGH5678", "IJKL9012MNOP3456"],
    });
    const wrapper = await mountView("AdminCodesView");
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-generate']").exists()).toBe(true));

    await wrapper.find("[data-test='code-label-input']").setValue("秋季班");
    await wrapper.find("[data-test='code-generate']").trigger("click");
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-plaintext']").exists()).toBe(true));

    expect(wrapper.find("[data-test='code-plaintext']").text()).toContain("ABCD1234EFGH5678");
    expect(wrapper.find("[data-test='code-copy-all']").exists()).toBe(true);
    expect(wrapper.find("[data-test='code-download']").exists()).toBe(true);
    expect(wrapper.text()).toContain("只显示一次");
    wrapper.unmount();
  });

  it("关闭明文面板后再无入口取回（后端也取不回）", async () => {
    consoleApi.createCodeBatch.mockResolvedValue({
      batch: "console:x",
      count: 1,
      codes: ["ZZZZ1234YYYY5678"],
    });
    const wrapper = await mountView("AdminCodesView");
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-generate']").exists()).toBe(true));
    await wrapper.find("[data-test='code-label-input']").setValue("x");
    await wrapper.find("[data-test='code-generate']").trigger("click");
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-plaintext']").exists()).toBe(true));

    await wrapper.find("[data-test='code-plaintext-dismiss']").trigger("click");
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-plaintext']").exists()).toBe(false));
    expect(domContains("ZZZZ1234YYYY5678")).toBe(false);
    wrapper.unmount();
  });
});

describe("I18 系统状态页：纯数字，无阈值编辑框", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    document.body.replaceChildren();
    consoleApi.getSystemStatus.mockResolvedValue({
      disk: {
        total_bytes: 40 * 1024 ** 3,
        used_bytes: 30 * 1024 ** 3,
        free_bytes: 10 * 1024 ** 3,
        used_percent: 75,
        watermarks: [
          { threshold_percent: 70, triggered: true, action: "告警：磁盘占用超过 70%" },
          { threshold_percent: 80, triggered: false, action: "已暂停新增备份并清理日志" },
          { threshold_percent: 90, triggered: false, action: "已停止上传并触发清理任务" },
        ],
      },
      memory: {
        total_mb: 2048,
        available_mb: 280,
        watermarks: [
          { threshold_mb: 300, triggered: true, action: "告警：可用内存低于 300MB" },
          { threshold_mb: 150, triggered: false, action: "已降级" },
        ],
      },
      ai: {
        global_valve: 25, in_flight: 1, queue_length: 0, degraded: false,
        breaker_open_count: 0, alerts: [], enabled_channels: 2,
        requests_ok: 100, requests_429: 2, requests_fail: 1, requests_queued: 3,
        rate_429_percent: 1.94, p95_first_token_ms: 850,
      },
    });
  });

  it("三条磁盘水位线与当前处置动作逐条显示", async () => {
    const wrapper = await mountView("AdminSystemView");
    await vi.waitFor(() => expect(wrapper.findAll("[data-test='disk-line']").length).toBe(3));

    const lines = wrapper.findAll("[data-test='disk-line']");
    expect(lines[0].text()).toContain("70");
    expect(lines[0].text()).toContain("告警");
    expect(lines[0].classes().join(" ")).toContain("triggered");
    expect(lines[1].classes().join(" ")).not.toContain("triggered");
    wrapper.unmount();
  });

  it("页面内没有任何可编辑的阈值输入框（I18 硬约束）", async () => {
    const wrapper = await mountView("AdminSystemView");
    await vi.waitFor(() => expect(wrapper.findAll("[data-test='disk-line']").length).toBe(3));

    expect(wrapper.findAll("input").length).toBe(0);
    expect(wrapper.findAll("textarea").length).toBe(0);
    expect(wrapper.findAll("[data-test='threshold-edit']").length).toBe(0);
    wrapper.unmount();
  });

  it("内存降级状态与 AI 计数以数字呈现", async () => {
    const wrapper = await mountView("AdminSystemView");
    await vi.waitFor(() => expect(wrapper.find("[data-test='mem-available']").exists()).toBe(true));

    expect(wrapper.find("[data-test='mem-available']").text()).toContain("280");
    expect(wrapper.find("[data-test='ai-valve']").text()).toContain("25");
    expect(wrapper.find("[data-test='ai-429-rate']").text()).toContain("1.94");
    wrapper.unmount();
  });
});