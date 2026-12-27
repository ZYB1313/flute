/** v4.1.2 售卖渠道一键切换：四个开关一次写入；缺配置时不给切。 */
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  getAllConfig: vi.fn(),
  getCodePoolStatus: vi.fn(),
  putConfig: vi.fn(),
}));
vi.mock("@/api/adminApi", () => api);
vi.mock("naive-ui", () => ({
  NAlert: { template: "<div><slot /></div>" },
  NButton: { template: "<button><slot /></button>" },
  NPopconfirm: {
    emits: ["positive-click"],
    template:
      '<div><slot name="trigger" /><slot /><button data-test="confirm" @click="$emit(\'positive-click\')" /></div>',
  },
  useMessage: () => ({ success: vi.fn(), error: vi.fn() }),
}));

import SalesChannelSwitch from "@/components/admin/SalesChannelSwitch.vue";

const BASE = {
  afdian_enabled: true,
  manual_pay_enabled: false,
  manual_pay_qr_url: "https://pay.example.com/qr.png",
  manual_pay_price: "19.90",
  afdian_home_url: "https://afdian.example/a/x",
};
async function mountWith(config: Record<string, unknown>, available = 5) {
  const items = Object.entries({ ...BASE, ...config }).map(([key, value]) => ({ key, value }));
  api.getAllConfig.mockResolvedValue({ items });
  api.getCodePoolStatus.mockResolvedValue({ available });
  const wrapper = mount(SalesChannelSwitch);
  await flushPromises();
  return wrapper;
}

describe("售卖渠道一键切换", () => {
  beforeEach(() => vi.clearAllMocks());

  it("爱发电 → 收款码：四个开关一起写", async () => {
    const wrapper = await mountWith({});
    expect(wrapper.find("[data-test='sales-channel-switch']").text()).toContain("切换到收款码");
    await wrapper.find("[data-test='confirm']").trigger("click");
    await flushPromises();
    expect(api.putConfig).toHaveBeenCalledWith({
      manual_pay_enabled: true,
      manual_pay_entry_visible: true,
      afdian_enabled: false,
      afdian_entry_visible: false,
    });
    expect(wrapper.emitted("changed")).toHaveLength(1);
  });

  it("收款码 → 可切回爱发电", async () => {
    const wrapper = await mountWith({ afdian_enabled: false, manual_pay_enabled: true });
    expect(wrapper.find("[data-test='sales-channel-switch']").text()).toContain("切换到爱发电");
  });

  it("缺二维码、售价或激活码时不给切，并说明缺什么", async () => {
    const wrapper = await mountWith({ manual_pay_qr_url: "", manual_pay_price: "" }, 0);
    expect(wrapper.find("[data-test='sales-channel-switch']").exists()).toBe(false);
    const text = wrapper.find("[data-test='sales-channel-missing']").text();
    for (const word of ["收款二维码", "售价", "可用激活码"]) expect(text).toContain(word);
  });
});
