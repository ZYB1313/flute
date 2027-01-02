// @vitest-environment jsdom
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  getAllConfig: vi.fn(),
  putConfig: vi.fn(),
  listChannels: vi.fn(),
}));

vi.mock("@/api/adminApi", () => ({
  getAllConfig: api.getAllConfig,
  putConfig: api.putConfig,
}));
vi.mock("@/api/adminConsole", () => ({
  listChannels: api.listChannels,
}));

import PblSettingsPanel from "@/components/admin/pbl/PblSettingsPanel.vue";

const CONFIG = {
  items: [
    { key: "pbl_enabled", value: true },
    { key: "pbl_trial_enabled", value: true },
    { key: "pbl_ai_channel_id", value: "channel-a" },
    {
      key: "pbl_credit_prices",
      value: { step_answer: 2, l4_demo: 4, path_review: 15, card_draft: 9 },
    },
    {
      key: "pbl_access_rules",
      value: {
        hint: { trial_allowed: false, trial_limit: 3 },
        step_answer: { trial_allowed: true, trial_limit: 5 },
      },
    },
  ],
  notice_board: {},
};

const CHANNELS = {
  items: [
    { id: "channel-a", name: "PBL 专用", model: "model-a", tier: "paid", enabled: true },
    { id: "channel-b", name: "免费备用", model: "model-b", tier: "free", enabled: false },
  ],
};

const T = (name: string): string => `[data-test="${name}"]`;

beforeEach(() => {
  vi.resetAllMocks();
  api.getAllConfig.mockResolvedValue(structuredClone(CONFIG));
  api.listChannels.mockResolvedValue(structuredClone(CHANNELS));
  api.putConfig.mockResolvedValue({ written: [], public: {} });
});

describe("PblSettingsPanel", () => {
  it("回填通道、逐项价格和试用规则", async () => {
    const wrapper = mount(PblSettingsPanel);
    await flushPromises();
    expect((wrapper.find(T("pbl-settings-pool-channel-a")).element as HTMLInputElement).checked).toBe(
      true,
    );
    expect((wrapper.find(T("pbl-settings-pool-channel-b")).element as HTMLInputElement).checked).toBe(
      false,
    );
    expect((wrapper.find(T("pbl-settings-price-step_answer")).element as HTMLInputElement).value).toBe(
      "2",
    );
    expect((wrapper.find(T("pbl-settings-price-l4_demo")).element as HTMLInputElement).value).toBe(
      "4",
    );
    expect(wrapper.find(T("pbl-settings-price-card_draft")).exists()).toBe(false);
    expect((wrapper.find(T("pbl-settings-allowed-hint")).element as HTMLInputElement).checked).toBe(
      false,
    );
    expect((wrapper.find(T("pbl-settings-limit-hint")).element as HTMLInputElement).value).toBe(
      "3",
    );
    expect(wrapper.text()).toContain("PBL 专用");
    wrapper.unmount();
  });

  it("保存将五个 pbl_* 配置合并成一个批量请求", async () => {
    const wrapper = mount(PblSettingsPanel);
    await flushPromises();
    await wrapper.find(T("pbl-settings-pool-channel-b")).setValue(true);
    await wrapper.find(T("pbl-settings-price-step_answer")).setValue("6");
    await wrapper.find(T("pbl-settings-allowed-coach")).setValue(false);
    await wrapper.find(T("pbl-settings-limit-coach")).setValue("4");
    await wrapper.find(T("pbl-settings-trial-enabled")).setValue(false);
    await wrapper.find(T("pbl-settings-save")).trigger("click");
    await flushPromises();

    expect(api.putConfig).toHaveBeenCalledTimes(1);
    const payload = api.putConfig.mock.calls[0]![0] as Record<string, unknown>;
    expect(payload.pbl_enabled).toBe(true);
    expect(payload.pbl_trial_enabled).toBe(false);
    expect(payload.pbl_model_pool).toEqual(["channel-a", "channel-b"]);
    expect(payload.pbl_ai_channel_id).toBe("");
    expect((payload.pbl_credit_prices as Record<string, number>).step_answer).toBe(6);
    expect((payload.pbl_credit_prices as Record<string, number>).card_draft).toBe(9);
    const rules = payload.pbl_access_rules as Record<string, { trial_allowed: boolean; trial_limit: number }>;
    expect(rules.coach).toEqual({ trial_allowed: false, trial_limit: 4 });
    expect(rules.hint).toEqual({ trial_allowed: false, trial_limit: 3 });
    expect(rules.step_answer).toEqual({ trial_allowed: true, trial_limit: 5 });
    expect(wrapper.find(T("pbl-settings-saved")).exists()).toBe(true);
    wrapper.unmount();
  });

  it("接口失败时在页面内展示错误而非假成功", async () => {
    api.getAllConfig.mockRejectedValueOnce(new Error("配置读取失败"));
    const wrapper = mount(PblSettingsPanel);
    await flushPromises();
    expect(wrapper.find(T("pbl-settings-error")).text()).toContain("配置读取失败");
    expect(wrapper.find(T("pbl-settings-save")).exists()).toBe(false);
    wrapper.unmount();
  });
});
