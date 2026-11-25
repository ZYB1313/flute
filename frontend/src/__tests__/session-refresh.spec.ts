/**
 * 1.1 登录态回归：刷新页面不再因为一次瞬时故障而登出。
 *
 * 根因有两层，这里各钉一层：
 * - 后端 Cookie 的 Secure 属性曾按 APP_ENV 推断，HTTP 部署下浏览器拒收刷新
 *   Cookie（后端测试 test_hybrid_session_cookies.py 钉住）；
 * - 前端把「刷新请求没得到结论」（超时/5xx/429）与「服务端拒绝会话」混为一谈，
 *   一律清登录态。本文件钉住：瞬时故障保留会话，明确拒绝才登出。
 */
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// 不 mock @/api/auth：boot → me() → 拦截器 → doRefresh 全走真实代码，
// 网络由下面的适配器桩接管。mock 掉接口层会把被测的拦截器链路整个绕过。

import { http } from "@/api/client";
import { clearTokens, getAccessToken, getStoredUser, setSession } from "@/api/token";
import type { AxiosRequestConfig } from "axios";

const STORED = {
  id: "u1",
  email: "reader@example.com",
  role: "user",
  license_status: "active",
  license_expire_at: null,
};

/**
 * 用适配器桩驱动**真实**的 axios 实例与拦截器：每个请求按 URL 返回预设响应。
 * 这样 doRefresh / tryRefresh / 拦截器重放全走生产代码，而不是被 mock 绕过。
 */
function stubAdapter(routes: (config: AxiosRequestConfig) => { status: number; data?: unknown } | "network-error") {
  const calls: string[] = [];
  http.defaults.adapter = async (config) => {
    const url = config.url ?? "";
    calls.push(url);
    const route = routes(config);
    if (route === "network-error") {
      const err = new Error("network down") as Error & {
        isAxiosError: boolean;
        config: AxiosRequestConfig;
      };
      err.isAxiosError = true;
      err.config = config;
      throw err;
    }
    const response = {
      data: route.data ?? {},
      status: route.status,
      statusText: "",
      headers: {},
      config,
    };
    if (route.status >= 400) {
      const err = new Error(`HTTP ${route.status}`) as Error & {
        isAxiosError: boolean;
        response: typeof response;
        config: AxiosRequestConfig;
      };
      err.isAxiosError = true;
      err.response = response;
      err.config = config;
      throw err;
    }
    return response;
  };
  return calls;
}

const REFRESH_OK = {
  status: 200,
  data: {
    code: 0,
    data: { access_token: "fresh-access", expires_in: 900, user: STORED },
  },
};

beforeEach(() => {
  localStorage.clear();
  clearTokens();
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

afterEach(() => {
  vi.restoreAllMocks();
  clearTokens();
  localStorage.clear();
});

describe("boot：瞬时故障不登出（1.1）", () => {
  it("me() 401 且刷新超时无结论时，保留本地会话并重试一次", async () => {
    setSession("stale-access", STORED);
    const calls = stubAdapter((config) => {
      if (config.url === "/auth/me") return { status: 401, data: { code: 40100 } };
      return "network-error"; // 刷新请求：超时/断网，无结论
    });

    const { useAuthStore } = await import("@/stores/auth");
    const auth = useAuthStore();
    await auth.boot();

    expect(auth.isSignedIn).toBe(true);
    expect(getStoredUser()?.email).toBe("reader@example.com");
    // boot 探测对瞬时失败重试了一次刷新（me 一次 + refresh 两次）。
    expect(calls.filter((u) => u === "/auth/refresh").length).toBe(2);
  });

  it("刷新被服务端明确拒绝（401）时才清除会话", async () => {
    setSession("stale-access", STORED);
    stubAdapter(() => ({ status: 401, data: { code: 40103 } }));

    const { useAuthStore } = await import("@/stores/auth");
    const auth = useAuthStore();
    await auth.boot();

    expect(auth.isSignedIn).toBe(false);
    expect(getStoredUser()).toBeNull();
  });

  it("首次刷新瞬时失败、重试成功后重放 me() 恢复会话", async () => {
    setSession("stale-access", STORED);
    let refreshCount = 0;
    const calls = stubAdapter((config) => {
      if (config.url === "/auth/refresh") {
        refreshCount += 1;
        return refreshCount === 1 ? { status: 503 } : REFRESH_OK;
      }
      // me()：带着新令牌的重放成功。
      if (config.headers?.Authorization === "Bearer fresh-access") {
        return { status: 200, data: { code: 0, data: STORED } };
      }
      return { status: 401, data: { code: 40100 } };
    });

    const { useAuthStore } = await import("@/stores/auth");
    const auth = useAuthStore();
    await auth.boot();

    expect(auth.isSignedIn).toBe(true);
    expect(getAccessToken()).toBe("fresh-access");
    expect(calls.filter((u) => u === "/auth/refresh").length).toBe(2);
    expect(calls.filter((u) => u === "/auth/me").length).toBe(2);
  });
});
