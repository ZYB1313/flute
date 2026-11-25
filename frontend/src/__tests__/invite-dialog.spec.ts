/**
 * 「邀请他人」弹窗（v1.5）：头像下拉入口的装配与内容。
 *
 * 站主要求：醒目显示邀请码、与邮箱绑定、邀请说明浮窗。这些是 typecheck 看不见的
 * 装配细节，只能挂载真实组件断言 DOM。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/invite", () => ({
  getInviteOverview: vi.fn(),
}));

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "secondary", "block", "disabled", "loading"],
    emits: ["click"],
    template: '<button class="stub-button" @click="$emit(\'click\')"><slot /></button>',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
}));

import InviteDialog from "@/components/invite/InviteDialog.vue";
import { getInviteOverview } from "@/api/invite";
import { useAuthStore } from "@/stores/auth";

const OVERVIEW = {
  enabled: true,
  code: "ABCD2345",
  invitee_count: 2,
  converted_count: 1,
  earned_credits: 2000,
  cap_credits: 20000,
  inviter_credits_per_invite: 2000,
  invitee_credits: 2000,
};

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  vi.mocked(getInviteOverview).mockResolvedValue(OVERVIEW as never);
});

describe("邀请他人弹窗", () => {
  it("打开后醒目展示邀请码与绑定邮箱", async () => {
    const auth = useAuthStore();
    auth.user = { email: "me@example.com" } as never;
    const wrapper = mount(InviteDialog, { props: { open: true } });
    await flushPromises();
    const code = document.querySelector('[data-test="invite-code"]');
    expect(code).not.toBeNull();
    expect(code!.textContent).toBe("ABCD2345");
    const bound = document.querySelector('[data-test="invite-bound-email"]');
    expect(bound!.textContent).toContain("me@example.com");
    expect(bound!.textContent).toContain("绑定邮箱");
    wrapper.unmount();
  });

  it("邀请说明浮窗可展开并含首解析门槛与封顶", async () => {
    const wrapper = mount(InviteDialog, { props: { open: true }, attachTo: document.body });
    await flushPromises();
    const infoBtn = Array.from(document.querySelectorAll(".inv-actions .stub-button")).find(
      (b) => b.textContent === "邀请说明",
    ) as HTMLButtonElement;
    infoBtn.click();
    await flushPromises();
    const info = document.querySelector(".inv-info-modal");
    expect(info).not.toBeNull();
    expect(info!.textContent).toContain("首次成功解析");
    expect(info!.textContent).toContain("20000");
    wrapper.unmount();
  });

  it("头像下拉含邀请他人入口并打开弹窗", async () => {
    const source = await import("@/components/layout/AppHeader.vue?raw");
    const text = (source as unknown as { default: string }).default;
    expect(text).toContain('key: "invite", label: "邀请他人"');
    expect(text).toContain("InviteDialog");
    expect(text).toContain("inviteOpen");
  });
});
