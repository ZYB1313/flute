/**
 * Activation-code floating widget + Afdian purchase mode.
 *
 * Pins the owner's requirements: the code is highlighted and copyable while the
 * buyer is unregistered, survives a refresh via localStorage, and NEVER shows
 * once a session exists; the purchase page shows the Afdian homepage link in
 * place of the email-verification-code area when the own-QR channel is disabled.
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

async function mountWidget(routeName = "home") {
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
  await router.push(routeName === "login" ? "/login" : "/");
  await router.isReady();
  const { useSiteStore } = await import("@/stores/site");
  const { useAuthStore } = await import("@/stores/auth");
  const site = useSiteStore();
  site.config = { ...AFDIAN_CONFIG } as never;
  const auth = useAuthStore();
  const Comp = (await import("@/components/common/CodeFloatingWidget.vue")).default;
  const wrapper = mount(Comp, { global: { plugins: [p, router] }, attachTo: document.body });
  return { wrapper, auth };
}

describe("激活码常驻浮窗", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    document.body.replaceChildren();
    // happy-dom exposes clipboard as a getter-only property; redefine it.
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
      configurable: true,
    });
    siteApi.getMyCodes.mockResolvedValue({ email: "buyer@example.com", codes: [{ out_trade_no: "O1", code: "KB-TEST-CODE-1234", status: "issued", created_at: null }] });
  });

  it("未注册时高亮显示激活码并自动复制", async () => {
    localStorage.setItem("kbsite.afdian.widget", JSON.stringify({ email: "buyer@example.com", code: "KB-TEST-CODE-1234" }));
    const { wrapper } = await mountWidget();
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-widget']").exists()).toBe(true));
    expect(wrapper.find("[data-test='code-widget-value']").text()).toContain("KB-TEST-CODE-1234");
    await vi.waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith("KB-TEST-CODE-1234"));
    wrapper.unmount();
  });

  it("手动复制按钮可用", async () => {
    localStorage.setItem("kbsite.afdian.widget", JSON.stringify({ email: "buyer@example.com", code: "KB-TEST-CODE-1234" }));
    const { wrapper } = await mountWidget();
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-widget-copy']").exists()).toBe(true));
    await wrapper.find("[data-test='code-widget-copy']").trigger("click");
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith("KB-TEST-CODE-1234");
    wrapper.unmount();
  });

  it("登录成功后浮窗永不再显示并清除本地存储", async () => {
    localStorage.setItem("kbsite.afdian.widget", JSON.stringify({ email: "buyer@example.com", code: "KB-TEST-CODE-1234" }));
    const { wrapper, auth } = await mountWidget();
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-widget']").exists()).toBe(true));
    auth.user = { id: "u1", email: "buyer@example.com", role: "user" } as never;
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-widget']").exists()).toBe(false));
    expect(localStorage.getItem("kbsite.afdian.widget")).toBeNull();
    wrapper.unmount();
  });

  it("后端返回空（已兑换）时不显示死码", async () => {
    siteApi.getMyCodes.mockResolvedValue({ email: "buyer@example.com", codes: [] });
    localStorage.setItem("kbsite.afdian.widget", JSON.stringify({ email: "buyer@example.com", code: "KB-OLD" }));
    const { wrapper } = await mountWidget();
    await vi.waitFor(() => expect(siteApi.getMyCodes).toHaveBeenCalled());
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-widget']").exists()).toBe(false));
    wrapper.unmount();
  });

  it("登录页查询浮窗默认收起为小入口，不遮挡表单；点开可展开", async () => {
    const { wrapper } = await mountWidget("login");
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-widget-pill']").exists()).toBe(true));
    expect(wrapper.find("[data-test='code-widget-lookup']").exists()).toBe(false);
    await wrapper.find("[data-test='code-widget-pill']").trigger("click");
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-widget-lookup']").exists()).toBe(true));
    // 展开后仍可收起。
    await wrapper.find("[data-test='code-widget-lookup-tuck']").trigger("click");
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-widget-pill']").exists()).toBe(true));
    wrapper.unmount();
  });

  it("购买页查询浮窗默认展开（常驻）", async () => {
    const { wrapper } = await mountWidget("home");
    await vi.waitFor(() => expect(wrapper.find("[data-test='code-widget-lookup']").exists()).toBe(true));
    wrapper.unmount();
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