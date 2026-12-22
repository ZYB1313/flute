import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/welfare", () => ({
  fetchWelfareStatus: vi.fn(),
  claimWelfare: vi.fn(),
}));

import { claimWelfare, fetchWelfareStatus } from "@/api/welfare";
import WelfareClaimDialog from "@/components/common/WelfareClaimDialog.vue";
import { useAuthStore } from "@/stores/auth";

const mockedStatus = vi.mocked(fetchWelfareStatus);
const mockedClaim = vi.mocked(claimWelfare);

function signIn(): void {
  const auth = useAuthStore();
  auth.booting = false;
  auth.welcomePending = false;
  auth.user = {
    id: "u-welfare",
    email: "welfare@example.com",
    role: "user",
    license_status: "active",
    license_expire_at: null,
    nickname: null,
  } as never;
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

describe("发福利弹窗", () => {
  it("打开站点提示领取，点击领取后显示到账并刷新余额事件", async () => {
    signIn();
    mockedStatus.mockResolvedValue({
      active: true,
      campaign_id: "round-1",
      title: "新福利",
      message: "来领 Credits",
      button_text: "马上领",
      credits: 321,
      claimed: false,
    });
    mockedClaim.mockResolvedValue({
      claimed: true,
      already_claimed: false,
      credits: 321,
      balance: 15321,
      reason: "welfare_grant",
    });
    let refreshed = 0;
    const listener = () => {
      refreshed += 1;
    };
    window.addEventListener("flute:credits-changed", listener);
    const wrapper = mount(WelfareClaimDialog);
    await flushPromises();
    expect(wrapper.find('[data-test="welfare-dialog"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("新福利");
    expect(wrapper.text()).toContain("来领 Credits");
    expect(wrapper.text()).toContain("321");
    await wrapper.find('[data-test="welfare-claim"]').trigger("click");
    await flushPromises();
    expect(mockedClaim).toHaveBeenCalledWith("round-1");
    expect(refreshed).toBe(1);
    expect(wrapper.text()).toContain("福利已到账");
    await wrapper.find('[data-test="welfare-dismiss"]').trigger("click");
    expect(wrapper.find('[data-test="welfare-dialog"]').exists()).toBe(false);
    window.removeEventListener("flute:credits-changed", listener);
    wrapper.unmount();
  });

  it("已领取、无活动或未登录时不打扰用户", async () => {
    mockedStatus.mockResolvedValue({
      active: true,
      campaign_id: "round-1",
      credits: 321,
      claimed: true,
    });
    const guest = mount(WelfareClaimDialog);
    await flushPromises();
    expect(mockedStatus).not.toHaveBeenCalled();
    expect(guest.find('[data-test="welfare-dialog"]').exists()).toBe(false);
    guest.unmount();

    signIn();
    const signedIn = mount(WelfareClaimDialog);
    await flushPromises();
    expect(mockedStatus).toHaveBeenCalled();
    expect(signedIn.find('[data-test="welfare-dialog"]').exists()).toBe(false);
    signedIn.unmount();
  });
});
