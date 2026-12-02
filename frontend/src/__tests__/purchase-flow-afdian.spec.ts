/**
 * 试用期购买必须走爱发电（1.2.1 任务一）。
 *
 * 要守住的性质：
 * 1. forceAfdian 入口（到期弹窗/药丸/自建库锁页）即使虎皮椒开着也走爱发电，
 *    全程不调用 createOrder（虎皮椒下单接口）。
 * 2. 爱发电步骤：打开主页 → 凭邮箱查码（/site/my-codes）→ 命中发 acquired。
 * 3. 未命中给统一提示，不暗示码存在；渠道未开启给配置提示而非静默换渠道。
 * 4. 非 force 入口保留旧行为：虎皮椒开时仍走虎皮椒（登录页不受影响）。
 */
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "block", "disabled", "loading", "secondary", "text"],
    emits: ["click"],
    template:
      '<button class="stub-button" :disabled="disabled || loading" ' +
      '@click="$emit(\'click\')"><slot /></button>',
  },
  NCheckbox: {
    name: "NCheckbox",
    props: ["checked"],
    emits: ["update:checked"],
    template:
      '<label class="stub-checkbox"><input type="checkbox" :checked="checked" ' +
      '@change="$emit(\'update:checked\', $event.target.checked)" /><slot /></label>',
  },
  NInput: {
    name: "NInput",
    props: ["value", "size", "placeholder"],
    emits: ["update:value"],
    template:
      '<input class="stub-input" :value="value" :placeholder="placeholder" ' +
      '@input="$emit(\'update:value\', $event.target.value)" />',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
}));

vi.mock("@/api/paymentApi", () => ({
  createOrder: vi.fn(),
  getOrderStatus: vi.fn(),
}));

vi.mock("@/api/siteApi", () => ({
  getSiteConfig: vi.fn(),
  getNotice: vi.fn(),
  getMyCodes: vi.fn(),
}));

const CONFIG_AFDIAN = {
  site_name: "Flute",
  afdian_enabled: true,
  afdian_home_url: "https://ifdian.net/a/example",
  afdian_entry_visible: true,
  hupijiao_enabled: true, // 关键：虎皮椒开着，force 入口仍须走爱发电
};

async function mountFlow(props: Record<string, unknown>) {
  const { getSiteConfig } = await import("@/api/siteApi");
  vi.mocked(getSiteConfig).mockResolvedValue(CONFIG_AFDIAN as never);
  const { useSiteStore } = await import("@/stores/site");
  const site = useSiteStore();
  await site.load();
  const PurchaseFlow = (await import("@/components/auth/PurchaseFlow.vue")).default;
  const wrapper = mount(PurchaseFlow, {
    props: { open: false, email: "buyer@example.com", ...props },
    attachTo: document.body,
  });
  // 真实使用是 false→true 切换，watch(open) 才会带入邮箱并重置步骤。
  await wrapper.setProps({ open: true });
  return wrapper;
}

/** 勾选须知并点下一步。 */
async function agreeAndProceed(wrapper: ReturnType<typeof mount>) {
  const checkbox = wrapper.find("[data-test='purchase-agree'] input");
  await checkbox.setValue(true);
  await wrapper.find("[data-test='purchase-next']").trigger("click");
}

describe("试用期购买走爱发电（forceAfdian）", () => {
  beforeEach(() => {
    localStorage.clear();
    setActivePinia(createPinia());
    vi.clearAllMocks();
  });

  it("虎皮椒开着时 force 入口仍进爱发电步骤，不调 createOrder", async () => {
    const { createOrder } = await import("@/api/paymentApi");
    const wrapper = await mountFlow({ forceAfdian: true });
    await agreeAndProceed(wrapper);

    expect(wrapper.find("[data-test='purchase-afdian-open']").exists()).toBe(true);
    expect(wrapper.find("[data-test='purchase-create']").exists()).toBe(false);
    expect(createOrder).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("打开爱发电主页用配置 URL 新标签", async () => {
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    const wrapper = await mountFlow({ forceAfdian: true });
    await agreeAndProceed(wrapper);
    await wrapper.find("[data-test='purchase-afdian-open']").trigger("click");
    expect(openSpy).toHaveBeenCalledWith(
      "https://ifdian.net/a/example",
      "_blank",
      "noopener",
    );
    openSpy.mockRestore();
    wrapper.unmount();
  });

  it("赞助后凭邮箱查码命中 → done 步 + acquired 事件", async () => {
    const { getMyCodes } = await import("@/api/siteApi");
    vi.mocked(getMyCodes).mockResolvedValue({
      email: "buyer@example.com",
      codes: [
        { out_trade_no: "AFD1", code: "FLUTE-AAAA-BBBB", status: "issued", created_at: null },
      ],
    } as never);
    const wrapper = await mountFlow({ forceAfdian: true });
    await agreeAndProceed(wrapper);
    await wrapper.find("[data-test='purchase-afdian-lookup']").trigger("click");
    await vi.waitFor(() =>
      expect(wrapper.find("[data-test='purchase-code']").exists()).toBe(true),
    );
    expect(getMyCodes).toHaveBeenCalledWith("buyer@example.com");
    expect(wrapper.emitted("acquired")?.[0]).toEqual(["FLUTE-AAAA-BBBB"]);
    wrapper.unmount();
  });

  it("未命中给统一提示，不发 acquired、不进 done", async () => {
    const { getMyCodes } = await import("@/api/siteApi");
    vi.mocked(getMyCodes).mockResolvedValue({
      email: "buyer@example.com",
      codes: [],
    } as never);
    const wrapper = await mountFlow({ forceAfdian: true });
    await agreeAndProceed(wrapper);
    await wrapper.find("[data-test='purchase-afdian-lookup']").trigger("click");
    await vi.waitFor(() =>
      expect(wrapper.find("[data-test='purchase-afdian-notice']").exists()).toBe(true),
    );
    expect(wrapper.emitted("acquired")).toBeUndefined();
    expect(wrapper.find("[data-test='purchase-code']").exists()).toBe(false);
    wrapper.unmount();
  });

  it("爱发电渠道未开启时给出配置提示，不换渠道下单", async () => {
    const { getSiteConfig } = await import("@/api/siteApi");
    vi.mocked(getSiteConfig).mockResolvedValue({
      ...CONFIG_AFDIAN,
      afdian_enabled: false,
    } as never);
    const { useSiteStore } = await import("@/stores/site");
    await useSiteStore().load();
    const { createOrder } = await import("@/api/paymentApi");
    const PurchaseFlow = (await import("@/components/auth/PurchaseFlow.vue")).default;
    const wrapper = mount(PurchaseFlow, {
      props: { open: false, email: "buyer@example.com", forceAfdian: true },
      attachTo: document.body,
    });
    await wrapper.setProps({ open: true });
    await agreeAndProceed(wrapper);
    expect(wrapper.text()).toContain("爱发电渠道暂未开启");
    expect(wrapper.find("[data-test='purchase-create']").exists()).toBe(false);
    expect(createOrder).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("非 force 入口且虎皮椒开着时保留虎皮椒流程（登录页不受影响）", async () => {
    const wrapper = await mountFlow({});
    await agreeAndProceed(wrapper);
    // 虎皮椒模式下一步进 pay 步（邮箱验证码表单），不是爱发电步骤。
    expect(wrapper.find("[data-test='purchase-create']").exists()).toBe(true);
    expect(wrapper.find("[data-test='purchase-afdian-open']").exists()).toBe(false);
    wrapper.unmount();
  });
});
