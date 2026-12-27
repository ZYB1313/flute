/**
 * 试用期购买必须走爱发电（1.2.1 任务一）。
 *
 * 要守住的性质：
 * 1. forceAfdian 入口（到期弹窗/药丸/自建库锁页）即使收款码开着也走爱发电，
 *    全程不调用 createOrder（收款码下单接口）。
 * 2. 爱发电步骤：打开主页 → 凭邮箱查码（/site/my-codes）→ 命中发 acquired。
 * 3. 未命中给统一提示，不暗示码存在。
 * 3b. 后台切到收款码（爱发电关闭）后，站内入口改走扫码，全程没有爱发电字句（v4.1.2）。
 * 4. 非 force 入口：收款码开时走站内扫码流程（登录页不受影响）。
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
  manual_pay_enabled: true, // 关键：收款码开着，force 入口仍须走爱发电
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

  it("收款码开着时 force 入口仍进爱发电步骤，不调 createOrder", async () => {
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

  async function mountForced(config: Record<string, unknown>) {
    const { getSiteConfig } = await import("@/api/siteApi");
    vi.mocked(getSiteConfig).mockResolvedValue({ ...CONFIG_AFDIAN, ...config } as never);
    const { useSiteStore } = await import("@/stores/site");
    await useSiteStore().load();
    const PurchaseFlow = (await import("@/components/auth/PurchaseFlow.vue")).default;
    const wrapper = mount(PurchaseFlow, {
      props: { open: false, email: "buyer@example.com", forceAfdian: true },
      attachTo: document.body,
    });
    await wrapper.setProps({ open: true });
    return wrapper;
  }

  it("切到收款码后站内入口走扫码，付款确认直接解锁、不再兑换", async () => {
    vi.useFakeTimers();
    try {
      const { createOrder, getOrderStatus } = await import("@/api/paymentApi");
      vi.mocked(createOrder).mockResolvedValue({ out_trade_no: "M1", qrcode_url: "/qr.png" } as never);
      vi.mocked(getOrderStatus).mockResolvedValue({ status: "paid", activation_code: "FLUTE-USED" } as never);
      const { useAuthStore } = await import("@/stores/auth");
      const refresh = vi.spyOn(useAuthStore(), "refreshUser").mockResolvedValue();
      const wrapper = await mountForced({ afdian_enabled: false });
      expect(wrapper.text()).not.toContain("爱发电");
      await agreeAndProceed(wrapper);
      expect(wrapper.text()).not.toContain("爱发电");
      await wrapper.findAll("input.stub-input")[1]!.setValue("123456");
      await wrapper.find("[data-test='purchase-create']").trigger("click");
      await vi.advanceTimersByTimeAsync(6100);
      expect(refresh).toHaveBeenCalled();
      expect(wrapper.emitted("activated")).toHaveLength(1);
      await wrapper.find("[data-test='purchase-use']").trigger("click");
      // 码在确认到账时已用掉，再触发兑换只会报错。
      expect(wrapper.emitted("acquired")).toBeUndefined();
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("两个渠道都没开时给中性提示，不下单", async () => {
    const { createOrder } = await import("@/api/paymentApi");
    const wrapper = await mountForced({ afdian_enabled: false, manual_pay_enabled: false });
    await agreeAndProceed(wrapper);
    expect(wrapper.text()).toContain("购买渠道暂未开启");
    expect(wrapper.text()).not.toContain("爱发电");
    expect(createOrder).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("非 force 入口且收款码开着时走站内扫码流程（登录页不受影响）", async () => {
    const wrapper = await mountFlow({});
    await agreeAndProceed(wrapper);
    // 收款码模式下一步进 pay 步（邮箱验证码表单），不是爱发电步骤。
    expect(wrapper.find("[data-test='purchase-create']").exists()).toBe(true);
    expect(wrapper.find("[data-test='purchase-afdian-open']").exists()).toBe(false);
    wrapper.unmount();
  });
});
