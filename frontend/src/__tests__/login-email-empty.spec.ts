/**
 * 登录页邮箱输入框默认必须为空（本地与线上一致）。
 *
 * 站主要求：不要默认填入任何内容。此前会把上次登录的邮箱从 localStorage
 * 回填进输入框，共享设备上会暴露上一个使用者的邮箱，也容易造成误发码。
 *
 * 要守住的性质：即使 localStorage 里存有历史邮箱，挂载后输入框仍为空。
 */
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("naive-ui", () => ({
  useMessage: () => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() }),
  NInput: {
    name: "NInput",
    props: ["value", "type", "placeholder", "size", "disabled", "maxlength"],
    emits: ["update:value"],
    template:
      '<input class="stub-input" :type="type || \'text\'" :value="value" ' +
      ':placeholder="placeholder" :maxlength="maxlength" ' +
      ':disabled="disabled" @input="$emit(\'update:value\', $event.target.value)" />',
  },
  NButton: {
    name: "NButton",
    props: ["type", "size", "block", "disabled", "loading", "secondary", "attrType"],
    emits: ["click"],
    template:
      '<button class="stub-button" :type="attrType || \'button\'" :disabled="disabled || loading" ' +
      '@click="$emit(\'click\')"><slot /></button>',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
  NTag: { name: "NTag", template: '<span class="stub-tag"><slot /></span>' },
}));

vi.mock("@/components/common/LightfallBackground.vue", () => ({
  default: { name: "LightfallBackground", template: "<div/>" },
}));

vi.mock("@/components/auth/PurchaseFlow.vue", () => ({
  default: { name: "PurchaseFlow", template: "<div/>" },
}));

vi.mock("@/api/auth", () => ({
  sendCode: vi.fn(),
  login: vi.fn(),
  register: vi.fn(),
  registerTrial: vi.fn(),
  adminLogin: vi.fn(),
  logout: vi.fn(),
  me: vi.fn(),
}));

vi.mock("@/api/siteApi", () => ({
  getSiteConfig: vi.fn().mockResolvedValue({
    site_name: "Flute",
    site_logo_url: "",
    registration_enabled: true,
    notice_board: { enabled: false, title: "", body: "", link_url: "", link_text: "" },
    afdian_enabled: false,
    afdian_home_url: "",
  }),
  getNotice: vi.fn(),
  getMyCodes: vi.fn(),
}));

/** 爱发电入口可见的配置（激活码查询面板的显示前提）。 */
const AFDIAN_VISIBLE_CONFIG = {
  site_name: "Flute",
  site_logo_url: "",
  registration_enabled: true,
  notice_board: { enabled: false, title: "", body: "", link_url: "", link_text: "" },
  afdian_enabled: true,
  afdian_home_url: "https://ifdian.net/a/example",
  afdian_entry_visible: true,
  manual_pay_enabled: false,
};

describe("登录页邮箱默认为空", () => {
  beforeEach(() => {
    localStorage.clear();
    setActivePinia(createPinia());
  });

  it("存有历史邮箱时输入框仍为空", async () => {
    localStorage.setItem("kbsite.last_email", "previous@example.com");
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/login", component: { template: "<div/>" } }],
    });
    await router.push("/login");
    await router.isReady();
    const LoginView = (await import("@/views/LoginView.vue")).default;
    const wrapper = mount(LoginView, {
      global: { plugins: [router] },
      attachTo: document.body,
    });
    await new Promise((r) => setTimeout(r, 50));

    const input = wrapper.find('input[placeholder="you@example.com"]');
    expect(input.exists()).toBe(true);
    expect((input.element as HTMLInputElement).value).toBe("");
    wrapper.unmount();
  });
});

describe("登录页激活码查询默认收起（1.1）", () => {
  beforeEach(() => {
    localStorage.clear();
    setActivePinia(createPinia());
  });

  async function mountLogin() {
    const { getSiteConfig } = await import("@/api/siteApi");
    vi.mocked(getSiteConfig).mockResolvedValue(AFDIAN_VISIBLE_CONFIG as never);
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/login", component: { template: "<div/>" } }],
    });
    await router.push("/login");
    await router.isReady();
    const LoginView = (await import("@/views/LoginView.vue")).default;
    const wrapper = mount(LoginView, {
      global: { plugins: [router] },
      attachTo: document.body,
    });
    await new Promise((r) => setTimeout(r, 50));
    return wrapper;
  }

  it("查询面板默认收起，只留一个展开入口", async () => {
    const wrapper = await mountLogin();
    const toggle = wrapper.find(".login__lookup-toggle");
    expect(toggle.exists()).toBe(true);
    expect(toggle.text()).toContain("查询激活码");
    // 面板本体不渲染 —— 默认收起。
    expect(wrapper.find(".login__lookup-panel").exists()).toBe(false);
    wrapper.unmount();
  });

  it("点入口展开面板，再点收起", async () => {
    const wrapper = await mountLogin();
    await wrapper.find(".login__lookup-toggle").trigger("click");
    expect(wrapper.find(".login__lookup-panel").exists()).toBe(true);
    await wrapper.find(".login__lookup-toggle").trigger("click");
    expect(wrapper.find(".login__lookup-panel").exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("注册区邀请说明（1.5）", () => {
  beforeEach(() => {
    localStorage.clear();
    setActivePinia(createPinia());
  });

  async function mountRegister() {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/login", component: { template: "<div/>" } }],
    });
    await router.push("/login");
    await router.isReady();
    const LoginView = (await import("@/views/LoginView.vue")).default;
    const wrapper = mount(LoginView, {
      global: { plugins: [router] },
      attachTo: document.body,
    });
    await new Promise((r) => setTimeout(r, 50));
    // 切到注册标签（v1.9 三 Tab：登录/试用/注册，末位）。
    const tabs = wrapper.findAll(".login__tab");
    await tabs[tabs.length - 1].trigger("click");
    return wrapper;
  }

  it("登录/注册切换有高度平滑容器，随模式开合", async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/login", component: { template: "<div/>" } }],
    });
    await router.push("/login");
    await router.isReady();
    const LoginView = (await import("@/views/LoginView.vue")).default;
    const wrapper = mount(LoginView, {
      global: { plugins: [router] },
      attachTo: document.body,
    });
    await new Promise((r) => setTimeout(r, 50));
    const mode = wrapper.find(".login__mode");
    expect(mode.exists()).toBe(true);
    expect(mode.classes()).not.toContain("login__mode--open");
    await wrapper.findAll(".login__tab")[1].trigger("click");
    expect(wrapper.find(".login__mode").classes()).toContain("login__mode--open");
    await wrapper.findAll(".login__tab")[0].trigger("click");
    expect(wrapper.find(".login__mode").classes()).not.toContain("login__mode--open");
    wrapper.unmount();
  });

  it("注册Tab名为「注册」，试用↔注册切换有高度衔接（1.2.1 需求1/2）", async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/login", component: { template: "<div/>" } }],
    });
    await router.push("/login");
    await router.isReady();
    const LoginView = (await import("@/views/LoginView.vue")).default;
    const wrapper = mount(LoginView, {
      global: { plugins: [router] },
      attachTo: document.body,
    });
    await new Promise((r) => setTimeout(r, 50));
    const tabs = wrapper.findAll(".login__tab");
    expect(tabs[tabs.length - 1].text()).toBe("注册");
    // 试用→注册：容器保持展开，且交叉淡化与行高过渡都在。
    await tabs[1].trigger("click");
    await tabs[2].trigger("click");
    expect(wrapper.find(".login__mode").classes()).toContain("login__mode--open");
    expect(wrapper.find(".login__mode-inner").exists()).toBe(true);
    const css = (await import("@/views/LoginView.vue?raw")).default as unknown as string;
    expect(css).toContain("transition: grid-template-rows");
    expect(css).toContain("grid-template-rows: 0px");
    expect(css).toContain("align-items: start");
    wrapper.unmount();
  });

  it("邀请码旁有邀请说明按钮，浮窗默认不渲染", async () => {
    const wrapper = await mountRegister();
    const btn = wrapper.find('[data-test="invite-info"]');
    expect(btn.exists()).toBe(true);
    expect(btn.text()).toContain("邀请说明");
    // 按钮在邀请码字段内（而非激活码字段）。
    expect(btn.element.closest(".login__field")!.textContent).toContain("邀请码（可选）");
    expect(document.querySelector('[data-test="invite-overlay"]')).toBeNull();
    wrapper.unmount();
  });

  it("点按钮弹出浮窗（Teleport 到 body），含规则与关闭", async () => {
    const wrapper = await mountRegister();
    await wrapper.find('[data-test="invite-info"]').trigger("click");
    const overlay = document.querySelector('[data-test="invite-overlay"]');
    expect(overlay).not.toBeNull();
    expect(overlay!.textContent).toContain("邀请规则");
    expect(overlay!.textContent).toContain("首次成功解析");
    expect(overlay!.textContent).toContain("累计上限");
    expect(overlay!.textContent).toContain("2000");
    // 点「知道了」关闭。
    (overlay!.querySelector(".login__invite-close") as HTMLButtonElement).click();
    await new Promise((r) => setTimeout(r, 30));
    expect(document.querySelector('[data-test="invite-overlay"]')).toBeNull();
    wrapper.unmount();
  });
});

describe("V2.0.4：产品亮点对齐官网＋窄屏不再隐藏亮点/告示板", () => {
  beforeEach(() => {
    localStorage.clear();
    setActivePinia(createPinia());
  });

  async function mountWithBoard() {
    const { getSiteConfig } = await import("@/api/siteApi");
    vi.mocked(getSiteConfig).mockResolvedValue({
      site_name: "Flute",
      site_logo_url: "",
      registration_enabled: true,
      notice_board: {
        enabled: true,
        title: "站点公告",
        body: "新版本已上线",
        link_url: "",
        link_text: "",
      },
      afdian_enabled: false,
      afdian_home_url: "",
    } as never);
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/login", component: { template: "<div/>" } }],
    });
    await router.push("/login");
    await router.isReady();
    const LoginView = (await import("@/views/LoginView.vue")).default;
    const wrapper = mount(LoginView, {
      global: { plugins: [router] },
      attachTo: document.body,
    });
    await new Promise((r) => setTimeout(r, 50));
    return wrapper;
  }

  it("亮点为官网核心功能四条，替换旧三条", async () => {
    const wrapper = await mountWithBoard();
    const items = wrapper.findAll(".login__features li");
    expect(items.length).toBe(4);
    const text = items.map((li) => li.text()).join("|");
    expect(text).toContain("资料一键入库");
    expect(text).toContain("费曼对话树");
    expect(text).toContain("AI 大题陪写");
    expect(text).toContain("改错题训练");
    // 过时文案不再出现。
    expect(text).not.toContain("PDF 一键建库");
    expect(text).not.toContain("关系图谱");
    wrapper.unmount();
  });

  it("告示板开启时正常渲染（标题＋正文）", async () => {
    const wrapper = await mountWithBoard();
    const notice = wrapper.find(".login__notice");
    expect(notice.exists()).toBe(true);
    expect(notice.text()).toContain("站点公告");
    expect(notice.text()).toContain("新版本已上线");
    wrapper.unmount();
  });

  it("窄屏/矮屏媒体查询不再隐藏亮点与告示板，放不下时滚动兜底", async () => {
    // happy-dom 不做布局绘制：按本文件既有范式对组件源码断言 CSS 契约。
    const css = (await import("@/views/LoginView.vue?raw")).default as unknown as string;
    // 任何规则都不得把亮点/告示板整块隐藏。
    expect(css).not.toMatch(/\.login__features\s*\{[^}]*display:\s*none/);
    expect(css).not.toMatch(/\.login__features,[^}]*display:\s*none/);
    expect(css).not.toMatch(/\.login__notice\s*\{[^}]*display:\s*none/);
    expect(css).not.toMatch(/\.login__notice,[^}]*display:\s*none/);
    // 窄屏与极矮视口改紧凑排版；极矮时开纵向滚动兜底。
    expect(css).toContain("grid-template-columns: repeat(2, minmax(0, 1fr))");
    const short = css.slice(css.indexOf("@media (max-height: 620px)"));
    expect(short.slice(0, short.indexOf("@media (max-width: 860px)"))).toContain(
      "overflow-y: auto",
    );
  });
});
