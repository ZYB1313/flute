/**
 * 全屏欢迎动画的触发判定。
 *
 * 需求：新用户注册成功 → 播放；本地测试时 demo@example.com 登录 → 播放；
 * 其他账号登录 → 不播放。这里断言的是 store 的 welcomePending 标记，
 * 它是 App.vue 挂 WelcomeOverlay 的唯一依据。
 *
 * 为什么测 store 而不是组件：动画本身是 SVG/CSS，jsdom 量不出字形；
 * 而「什么时候该弹」是纯逻辑，必须钉死，否则要么该弹不弹、要么人人乱弹。
 */
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as authApi from "@/api/auth";
import { clearTokens } from "@/api/token";
import type { SessionOut } from "@/api/types";

vi.mock("@/api/auth", () => ({
  sendCode: vi.fn(),
  login: vi.fn(),
  register: vi.fn(),
  adminLogin: vi.fn(),
  logout: vi.fn(),
  me: vi.fn(),
}));

function sessionFor(email: string): SessionOut {
  return {
    access_token: "access-token-abc",
    token_type: "bearer",
    expires_in: 900,
    user: {
      id: "11111111-1111-1111-1111-111111111111",
      email,
      role: "user",
      license_status: "active",
      license_expire_at: null,
    },
  };
}

describe("欢迎动画触发判定", () => {
  beforeEach(() => {
    localStorage.clear();
    clearTokens();
    setActivePinia(createPinia());
    vi.mocked(authApi.me).mockRejectedValue(new Error("no session"));
  });

  it("新用户注册成功后 welcomePending 为真", async () => {
    vi.mocked(authApi.register).mockResolvedValue(sessionFor("new-reader@example.com"));
    const { useAuthStore } = await import("@/stores/auth");
    const auth = useAuthStore();

    await auth.registerWithCode("new-reader@example.com", "123456", "KB-AAAA-BBBB-CCCC-DDDD");

    expect(auth.welcomePending).toBe(true);
  });

  it("本地 demo 账号登录后 welcomePending 为真", async () => {
    vi.mocked(authApi.login).mockResolvedValue(sessionFor("demo@example.com"));
    const { useAuthStore } = await import("@/stores/auth");
    const auth = useAuthStore();

    await auth.loginWithCode("demo@example.com", "123456");

    // 测试环境主机名为 localhost，对应本地测试场景。
    expect(auth.welcomePending).toBe(true);
  });

  it("普通账号登录不触发欢迎", async () => {
    vi.mocked(authApi.login).mockResolvedValue(sessionFor("someone@example.com"));
    const { useAuthStore } = await import("@/stores/auth");
    const auth = useAuthStore();

    await auth.loginWithCode("someone@example.com", "123456");

    expect(auth.welcomePending).toBe(false);
  });

  it("clearWelcome 后标记复位，动画只播一次", async () => {
    vi.mocked(authApi.register).mockResolvedValue(sessionFor("new-reader@example.com"));
    const { useAuthStore } = await import("@/stores/auth");
    const auth = useAuthStore();

    await auth.registerWithCode("new-reader@example.com", "123456", "KB-AAAA-BBBB-CCCC-DDDD");
    expect(auth.welcomePending).toBe(true);

    auth.clearWelcome();
    expect(auth.welcomePending).toBe(false);
  });
});
