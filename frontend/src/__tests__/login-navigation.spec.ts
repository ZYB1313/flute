/**
 * Regression tests for the sign-in navigation bug.
 *
 * Reported symptom: after clicking 登录 the user stays on the login screen and
 * only reaches the library once the page is manually reloaded. A reload working
 * proves the tokens were stored correctly, so the defect is in the in-app
 * navigation that follows a successful login -- not in the credential exchange.
 *
 * naive-ui is stubbed rather than imported for real: pulling the whole library
 * into a test run costs seconds per file, and these tests care about routing and
 * store state, not about how a button paints. The stubs keep the two things the
 * view depends on -- `v-model:value` on the input and a native `submit` from the
 * button -- so the click path stays honest.
 */

import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia, type Pinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import * as authApi from "@/api/auth";
import { clearTokens } from "@/api/token";
import type { SessionOut } from "@/api/types";

/** Toast calls, captured instead of rendered. */
const messageApi = {
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
};

vi.mock("naive-ui", () => ({
  useMessage: () => messageApi,
  // `placeholder` is rendered, not just declared: the real NInput puts it on the
  // underlying <input>, and these tests need it as a STABLE selector. Locating
  // fields by index ("the 2nd input") breaks the moment a field is added above
  // them, which is exactly what happened when the buyer code-lookup panel moved
  // to the top of the card and its own email input became inputs[0].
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
  NTag: { name: "NTag", template: "<span class=\"stub-tag\"><slot /></span>" },
  NAvatar: { name: "NAvatar", template: '<span class="stub-avatar"><slot /></span>' },
  NDropdown: { name: "NDropdown", template: '<div class="stub-dropdown"><slot /></div>' },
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

// LoginView now loads the public site config on mount (notice board + afdian
// entry point) through the site store. Without this stub the store's `load()`
// would fire a real `/site/config` request; the store swallows the failure so the
// routing assertions still pass, but a hermetic test must not touch the network.
vi.mock("@/api/siteApi", () => ({
  getSiteConfig: vi.fn().mockResolvedValue({
    site_name: "KB Site",
    site_logo_url: "",
    registration_enabled: true,
    notice_board: { enabled: false, title: "", body: "", link_url: "", link_text: "" },
    afdian_enabled: false,
    afdian_home_url: "",
  }),
  getNotice: vi.fn(),
  getMyCodes: vi.fn(),
}));

/** A session response for `licenseStatus`, the field the A6 gate reads. */
function sessionFor(licenseStatus = "active"): SessionOut {
  return {
    access_token: "access-token-abc",
    token_type: "bearer",
    expires_in: 900,
    user: {
      id: "11111111-1111-1111-1111-111111111111",
      email: "demo@example.com",
      role: "user",
      license_status: licenseStatus,
      license_expire_at: null,
    },
  };
}

describe("登录后立即进入站点（无需刷新）", () => {
  let pinia: Pinia;
  let router: typeof import("@/router")["router"];
  /** Navigation failures, surfaced so a rejected replace is not silently eaten. */
  let routerErrors: unknown[];

  beforeEach(async () => {
    localStorage.clear();
    clearTokens();
    pinia = createPinia();
    setActivePinia(pinia);

    vi.mocked(authApi.login).mockResolvedValue(sessionFor());
    vi.mocked(authApi.register).mockResolvedValue(sessionFor());
    vi.mocked(authApi.sendCode).mockResolvedValue({
      sent: true,
      resend_after: 60,
      dev_code: null,
    });
    vi.mocked(authApi.logout).mockResolvedValue({ revoked: true });
    vi.mocked(authApi.me).mockRejectedValue(new Error("no session"));

    routerErrors = [];
    router = (await import("@/router")).router;
    router.onError((err) => routerErrors.push(err));

    // Boot the store explicitly rather than relying on the guard to do it.
    // A `push("/login")` is deduplicated when the previous test already ended
    // there, and vue-router skips the guard entirely for a duplicate
    // navigation -- which would leave `booting` true and let the guard re-run
    // boot() at an arbitrary later moment, mid-test.
    const { useAuthStore } = await import("@/stores/auth");
    await useAuthStore().boot();

    await router.push("/login");
    await router.isReady();
  });

  afterEach(() => {
    localStorage.clear();
    vi.clearAllMocks();
  });

  it("store 登录成功后 isSignedIn 立即为真，无需重新 boot", async () => {
    const { useAuthStore } = await import("@/stores/auth");
    const auth = useAuthStore();
    expect(auth.isSignedIn).toBe(false);

    let thrown: unknown = null;
    try {
      await auth.loginWithCode("demo@example.com", "123456");
    } catch (err) {
      thrown = err;
    }
    // Surface the underlying failure rather than a bare assertion diff: when
    // the login call itself throws, `isSignedIn` being false says nothing.
    expect(thrown).toBeNull();
    expect(auth.error).toBeNull();

    expect(auth.isSignedIn).toBe(true);
    expect(auth.canReadContent).toBe(true);
    expect(auth.booting).toBe(false);
  });

  it("登录成功后 router.replace('/app') 落在首页而不是弹回登录页", async () => {
    const { useAuthStore } = await import("@/stores/auth");
    const auth = useAuthStore();

    await auth.loginWithCode("demo@example.com", "123456");
    await router.replace("/app");
    await nextTick();

    expect(routerErrors).toEqual([]);
    expect(router.currentRoute.value.name).toBe("home");
    expect(router.currentRoute.value.path).toBe("/app");
  });

  it("许可过期时登录后落在到期页，而不是弹回登录页", async () => {
    vi.mocked(authApi.login).mockResolvedValue(sessionFor("expired"));
    const { useAuthStore } = await import("@/stores/auth");
    const auth = useAuthStore();

    await auth.loginWithCode("demo@example.com", "123456");
    await router.replace("/app");
    await nextTick();

    expect(router.currentRoute.value.name).toBe("expired");
  });

  it("点击登录按钮后界面进入首页，不需要刷新", async () => {
    const LoginView = (await import("@/views/LoginView.vue")).default;

    const wrapper: VueWrapper = mount(LoginView, {
      global: { plugins: [pinia, router] },
      attachTo: document.body,
    });

    // Selected by placeholder, never by index. The buyer code-lookup panel sits
    // at the TOP of the card and renders its own email input, so positional
    // indexing silently points at the wrong field the moment that panel exists.
    await wrapper.find('input[placeholder="you@example.com"]').setValue("demo@example.com");
    await wrapper.find('input[placeholder="6 位数字"]').setValue("123456");
    await nextTick();

    await wrapper.find("form").trigger("submit");
    await vi.waitFor(() => {
      expect(router.currentRoute.value.name).toBe("home");
    });
    await nextTick();

    expect(authApi.login).toHaveBeenCalledTimes(1);
    expect(messageApi.success).toHaveBeenCalled();
    expect(messageApi.error).not.toHaveBeenCalled();
    expect(routerErrors).toEqual([]);

    wrapper.unmount();
  });

  it("带 redirect 参数登录后回到原目标页", async () => {
    await router.push("/login?redirect=/tags");
    await router.isReady();
    const LoginView = (await import("@/views/LoginView.vue")).default;

    const wrapper: VueWrapper = mount(LoginView, {
      global: { plugins: [pinia, router] },
      attachTo: document.body,
    });
    await wrapper.find('input[placeholder="you@example.com"]').setValue("demo@example.com");
    await wrapper.find('input[placeholder="6 位数字"]').setValue("123456");
    await wrapper.find("form").trigger("submit");

    await vi.waitFor(() => {
      expect(router.currentRoute.value.path).toBe("/tags");
    });
    wrapper.unmount();
  });

  it("注册成功后同样立即进入首页", async () => {
    const LoginView = (await import("@/views/LoginView.vue")).default;

    const wrapper: VueWrapper = mount(LoginView, {
      global: { plugins: [pinia, router] },
      attachTo: document.body,
    });

    // Switch to the register tab (v4.1.1 两个标签：登录/注册).
    const tabs = wrapper.findAll("button.login__tab");
    await tabs[tabs.length - 1]!.trigger("click");
    await nextTick();
    await wrapper.find('[data-test="toggle-code"]').trigger("click");

    await wrapper.find('input[placeholder="you@example.com"]').setValue("new@example.com");
    await wrapper.find('input[placeholder="6 位数字"]').setValue("654321");
    await wrapper.find('[data-test="agree"]').setValue(true);
    await wrapper
      .find('input[placeholder^="站长发放的激活码"]')
      .setValue("KB-AAAA-BBBB-CCCC-DDDD");
    await nextTick();

    await wrapper.find("form").trigger("submit");
    await vi.waitFor(() => {
      expect(router.currentRoute.value.name).toBe("home");
    });

    expect(authApi.register).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it("注册遇已注册邮箱(40115)自动切回登录并保留邮箱（1.2.1 需求3）", async () => {
    const { ApiError } = await import("@/api/client");
    vi.mocked(authApi.register).mockRejectedValue(
      new ApiError("该邮箱已注册，请直接登录", 40115, null, 409),
    );
    const LoginView = (await import("@/views/LoginView.vue")).default;
    const wrapper: VueWrapper = mount(LoginView, {
      global: { plugins: [pinia, router] },
      attachTo: document.body,
    });
    const tabs = wrapper.findAll("button.login__tab");
    await tabs[tabs.length - 1]!.trigger("click");
    await nextTick();
    await wrapper.find('[data-test="toggle-code"]').trigger("click");
    await wrapper.find('input[placeholder="you@example.com"]').setValue("dup@example.com");
    await wrapper.find('input[placeholder="6 位数字"]').setValue("111222");
    await wrapper.find('[data-test="agree"]').setValue(true);
    await wrapper
      .find('input[placeholder^="站长发放的激活码"]')
      .setValue("KB-AAAA-BBBB-CCCC-DDDD");
    await nextTick();
    await wrapper.find("form").trigger("submit");
    await vi.waitFor(() => {
      expect(wrapper.findAll("button.login__tab")[0]!.classes()).toContain(
        "login__tab--active",
      );
    });
    // 邮箱保留（填充），注册用途旧码清空。
    expect(
      (wrapper.find('input[placeholder="you@example.com"]').element as HTMLInputElement).value,
    ).toBe("dup@example.com");
    expect(
      (wrapper.find('input[placeholder="6 位数字"]').element as HTMLInputElement).value,
    ).toBe("");
    wrapper.unmount();
  });

  it("试用注册遇已注册邮箱同样自动切回登录（1.2.1 需求3）", async () => {
    const { ApiError } = await import("@/api/client");
    vi.mocked(authApi.registerTrial).mockRejectedValue(
      new ApiError("该邮箱已注册，请直接登录", 40115, null, 409),
    );
    const LoginView = (await import("@/views/LoginView.vue")).default;
    const wrapper: VueWrapper = mount(LoginView, {
      global: { plugins: [pinia, router] },
      attachTo: document.body,
    });
    await wrapper.find('[data-test="tab-register"]').trigger("click");
    await nextTick();
    await wrapper.find('[data-test="agree"]').setValue(true);
    await wrapper.find('input[placeholder="you@example.com"]').setValue("dup@example.com");
    await wrapper.find('input[placeholder="6 位数字"]').setValue("111222");
    await nextTick();
    await wrapper.find("form").trigger("submit");
    await vi.waitFor(() => {
      expect(wrapper.findAll("button.login__tab")[0]!.classes()).toContain(
        "login__tab--active",
      );
    });
    expect(
      (wrapper.find('input[placeholder="you@example.com"]').element as HTMLInputElement).value,
    ).toBe("dup@example.com");
    wrapper.unmount();
  });

  it("只有登录、注册两个标签；不填激活码注册即免费试用，未同意协议不提交（v4.1.1）", async () => {
    vi.mocked(authApi.registerTrial).mockResolvedValue(sessionFor());
    const LoginView = (await import("@/views/LoginView.vue")).default;
    const wrapper: VueWrapper = mount(LoginView, {
      global: { plugins: [pinia, router] },
      attachTo: document.body,
    });
    expect(wrapper.findAll("[role='tab']").map((t) => t.text())).toEqual(["登录", "注册"]);
    expect(wrapper.text()).not.toContain("查询激活码");
    await wrapper.find('[data-test="tab-register"]').trigger("click");
    await wrapper.find('input[placeholder="you@example.com"]').setValue("new@example.com");
    // 验证码用途随是否填激活码变化，后端按用途校验。
    await wrapper.find("#login-send-code").trigger("click");
    await vi.waitFor(() => expect(authApi.sendCode).toHaveBeenCalled());
    expect(vi.mocked(authApi.sendCode).mock.calls[0]).toContain("trial");

    await wrapper.find('input[placeholder="6 位数字"]').setValue("123456");
    await wrapper.find("form").trigger("submit");
    await nextTick();
    expect(authApi.registerTrial).not.toHaveBeenCalled();
    expect(wrapper.find("[data-test='login-toast']").text()).toContain("同意");

    await wrapper.find('[data-test="agree"]').setValue(true);
    await wrapper.find("form").trigger("submit");
    await vi.waitFor(() => expect(authApi.registerTrial).toHaveBeenCalledTimes(1));
    expect(authApi.register).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("切换注册方式后旧验证码作废，要求重新获取（v4.1.1）", async () => {
    const LoginView = (await import("@/views/LoginView.vue")).default;
    const wrapper: VueWrapper = mount(LoginView, {
      global: { plugins: [pinia, router] },
      attachTo: document.body,
    });
    await wrapper.find('[data-test="tab-register"]').trigger("click");
    const codeInput = wrapper.find('input[placeholder="6 位数字"]');
    await codeInput.setValue("123456");
    await wrapper.find('[data-test="toggle-code"]').trigger("click");
    await nextTick();
    expect((codeInput.element as HTMLInputElement).value).toBe("");
    wrapper.unmount();
  });
});
