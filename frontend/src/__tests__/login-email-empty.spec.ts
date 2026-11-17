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
