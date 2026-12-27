/**
 * 激活码查询模块 + 赞助页（爱发电模式）。
 *
 * v4.1.1 起查询模块不再是全站浮窗，只出现在赞助页和引导赞助的页面。
 */
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const siteApi = vi.hoisted(() => ({
  getSiteConfig: vi.fn(),
  getNotice: vi.fn(),
  getMyCodes: vi.fn(),
}));
vi.mock("@/api/siteApi", () => siteApi);

vi.mock("@/api/auth", () => ({
  sendCode: vi.fn(),
  login: vi.fn(),
  register: vi.fn(),
  adminLogin: vi.fn(),
  logout: vi.fn(),
  me: vi.fn(),
}));
vi.mock("@/api/paymentApi", () => ({
  createOrder: vi.fn(),
  getOrderStatus: vi.fn(),
}));

vi.mock("naive-ui", () => ({
  useMessage: () => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() }),
  NButton: {
    name: "NButton",
    props: ["type", "size", "block", "disabled", "loading", "secondary", "text", "quaternary"],
    emits: ["click"],
    template: '<button class="stub-button" :disabled="disabled || loading" @click="$emit(\'click\')"><slot /></button>',
  },
  NInput: {
    name: "NInput",
    props: ["value", "type", "placeholder", "size", "disabled"],
    emits: ["update:value"],
    template:
      '<input class="stub-input" :value="value" :placeholder="placeholder" @input="$emit(\'update:value\', $event.target.value)" />',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
  NCheckbox: {
    name: "NCheckbox",
    props: ["checked"],
    emits: ["update:checked"],
    template:
      '<label class="stub-checkbox"><input type="checkbox" :checked="checked" @change="$emit(\'update:checked\', $event.target.checked)" /><slot /></label>',
  },
}));

const AFDIAN_CONFIG = {
  site_name: "Flute",
  site_logo_url: "",
  registration_enabled: true,
  notice_board: { enabled: false, title: "", body: "", link_url: "", link_text: "" },
  afdian_enabled: true,
  afdian_home_url: "https://ifdian.net/a/karlin_0623",
  afdian_entry_visible: true,
  manual_pay_enabled: false,
};

function pinia() {
  const p = createPinia();
  setActivePinia(p);
  return p;
}

async function mountCard(user: unknown = null) {
  const p = pinia();
  const { createRouter, createMemoryHistory } = await import("vue-router");
  const blank = { template: "<div />" };
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", name: "home", component: blank },
      { path: "/login", name: "login", component: blank },
    ],
  });
  const push = vi.spyOn(router, "push");
  const { useAuthStore } = await import("@/stores/auth");
  const auth = useAuthStore();
  auth.user = user as never;
  const Comp = (await import("@/components/common/CodeLookupCard.vue")).default;
  const wrapper = mount(Comp, { global: { plugins: [p, router] }, attachTo: document.body });
  return { wrapper, push };
}

describe("激活码查询模块（只放在赞助相关页面）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    document.body.replaceChildren();
    siteApi.getMyCodes.mockResolvedValue({
      email: "buyer@example.com",
      codes: [{ out_trade_no: "O1", code: "KB-TEST-CODE-1234", status: "issued", created_at: null }],
    });
  });

  it("查到后带着激活码去注册，激活码不进网址", async () => {
    const { wrapper, push } = await mountCard();
    await wrapper.find("input").setValue("Buyer@Example.com");
    await wrapper.find("form").trigger("submit");
    await vi.waitFor(() =>
      expect(wrapper.find("[data-test='code-lookup-value']").text()).toBe("KB-TEST-CODE-1234"),
    );
    expect(siteApi.getMyCodes).toHaveBeenCalledWith("buyer@example.com");
    await wrapper.find("[data-test='code-lookup-use']").trigger("click");
    const target = push.mock.calls[0]![0] as { name: string; query?: unknown; state: object };
    expect(target.name).toBe("login");
    expect(target.query).toBeUndefined();
    expect(target.state).toMatchObject({ activationCode: "KB-TEST-CODE-1234" });
    wrapper.unmount();
  });

  it("没查到给出下一步，不显示激活码", async () => {
    siteApi.getMyCodes.mockResolvedValue({ email: "x@example.com", codes: [] });
    const { wrapper } = await mountCard();
    await wrapper.find("input").setValue("x@example.com");
    await wrapper.find("form").trigger("submit");
    await vi.waitFor(() =>
      expect(wrapper.find("[data-test='code-lookup-empty']").exists()).toBe(true),
    );
    wrapper.unmount();
  });

  it("全站根组件不再挂激活码浮窗", async () => {
    const { readFileSync } = await import("node:fs");
    expect(readFileSync("src/App.vue", "utf-8")).not.toMatch(/CodeLookupCard|CodeFloatingWidget/);
  });
});

describe("购买页爱发电模式", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    document.body.replaceChildren();
    siteApi.getSiteConfig.mockResolvedValue({ ...AFDIAN_CONFIG });
  });

  async function mountPurchase() {
    const p = pinia();
    const { createRouter, createMemoryHistory } = await import("vue-router");
    const blank = { template: "<div />" };
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: "/", component: blank }, { path: "/purchase", name: "purchase", component: blank }, { path: "/login", name: "login", component: blank }] });
    await router.push("/purchase");
    await router.isReady();
    const View = (await import("@/views/PurchaseView.vue")).default;
    return mount(View, { global: { plugins: [p, router] }, attachTo: document.body });
  }

  it("收款码关闭时显示爱发电主页链接（新标签），替代验证码区", async () => {
    const wrapper = await mountPurchase();
    await vi.waitFor(() => expect(wrapper.find("[data-test='purchase-afdian-link']").exists()).toBe(true));
    const link = wrapper.find("[data-test='purchase-afdian-link']");
    expect(link.attributes("href")).toBe("https://ifdian.net/a/karlin_0623");
    expect(link.attributes("target")).toBe("_blank");
    // 文案改赞助口径，合规句与旧口号不再出现。
    expect(wrapper.text()).toContain("让知识真正被看见");
    expect(wrapper.text()).toContain("赞助作者，永久使用");
    expect(wrapper.text()).not.toContain("出于合规考虑");
    expect(wrapper.text()).not.toContain("开通会员");
    // v4.1.1：查询模块就在赞助页里。
    expect(wrapper.find("[data-test='code-lookup']").exists()).toBe(true);
    // 原验证码输入不再出现。
    expect(wrapper.text()).not.toContain("邮箱验证码");
    wrapper.unmount();
  });

  it("赞助须知可弹出，含爱发电发放说明，下一步跳主页", async () => {
    const wrapper = await mountPurchase();
    await vi.waitFor(() => expect(wrapper.find("[data-test='purchase-notice-open']").exists()).toBe(true));
    await wrapper.find("[data-test='purchase-notice-open']").trigger("click");
    await vi.waitFor(() => expect(wrapper.find("[data-test='purchase-notice']").exists()).toBe(true));
    expect(wrapper.text()).toContain("激活码赞助须知");
    expect(wrapper.text()).toContain("18.80");
    expect(wrapper.text()).toContain("自定义信息");
    wrapper.unmount();
  });
});