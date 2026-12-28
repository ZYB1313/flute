/**
 * V2.1.2 昵称体系（用户需求1-4）的接线契约。
 *
 * 钉住 typecheck 看不见的装配细节：
 * * store.setNickname：调 POST /auth/me/nickname → adopt 回显 → localStorage
 *   投影同步；失败（重名 409）抛 ApiError 且 user 不变；
 * * boot/adopt 必须保留 nickname 字段（adopt 是手工逐字段拷贝，漏抄即回归）；
 * * NicknameDialog：简短昵称提示、maxlength=20、保存成功关闭、失败内联文案、
 *   跳过 emit skip；
 * * HomeView 大字「今天做些什么，{昵称}？」：昵称/邮箱虚线按钮点击开浮窗；
 *   无昵称用户首进自动弹；跳过后按账号写 localStorage 键不再弹；
 * * UserSettingsDialog：字体示例改「新的学习」；昵称组＋修改入口。
 *
 * mock 工厂补导出纪律：@/api/auth 工厂覆盖 store 顶层 import * 的全部成员。
 */

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

import { greetingFor } from "@/utils/greeting";

function src(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf-8");
}

vi.mock("@/api/auth", () => ({
  sendCode: vi.fn(),
  login: vi.fn(),
  register: vi.fn(),
  registerTrial: vi.fn(),
  redeemCode: vi.fn(),
  fetchAccess: vi.fn().mockResolvedValue(null),
  adminLogin: vi.fn(),
  adminLoginTotp: vi.fn(),
  adminLoginEnrol: vi.fn(),
  adminLoginEnrolSetup: vi.fn(),
  logout: vi.fn(),
  me: vi.fn(),
  updateNickname: vi.fn(),
}));

vi.mock("@/api/solve", () => ({
  fetchSolveProblems: vi.fn(),
  checkSolveExpressions: vi.fn(),
  createSolveAttempt: vi.fn(),
  submitSolveStep: vi.fn(),
  completeSolveAttempt: vi.fn(),
  fetchSolveErrorItems: vi.fn(),
  solveErrorStep1: vi.fn(),
  solveErrorStep3: vi.fn(),
  restartSolveErrorItem: vi.fn(),
  streamSolveExplanation: vi.fn(),
  fetchSolveTrialQuota: vi.fn(),
  generateSolveCorrection: vi.fn(),
  generateSolveProblem: vi.fn(),
  fetchSolveHint: vi.fn(),
  fetchSolveErrorHint: vi.fn(),
  revealSolveSteps: vi.fn(),
  skipSolveStep: vi.fn(),
  fetchSolveRecent: vi.fn(),
  submitSolveIdea: vi.fn(),
  // V2.2.1（需求③）：改错末步 AI 填写（补导出纪律）。
  fetchSolveCorrectAssist: vi.fn(),
}));

vi.mock("@/api/content", () => ({
  listSpaces: vi.fn().mockResolvedValue([]),
  deleteManagedSpaces: vi.fn(),
  getSpaceTree: vi.fn(),
  getNode: vi.fn(),
  getBacklinks: vi.fn(),
  getNodeTags: vi.fn(),
  setStar: vi.fn(),
  search: vi.fn(),
  listTags: vi.fn(),
  getTagNodes: vi.fn(),
  listStarred: vi.fn(),
  getGraph: vi.fn(),
}));

vi.mock("naive-ui", () => ({
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
}));

import { updateNickname, me, fetchAccess } from "@/api/auth";
import { fetchSolveRecent } from "@/api/solve";
import { listSpaces } from "@/api/content";
import { ApiError } from "@/api/client";
import type { UserOut } from "@/api/types";
import { useAuthStore } from "@/stores/auth";
import NicknameDialog from "@/components/NicknameDialog.vue";
import UserSettingsDialog from "@/components/UserSettingsDialog.vue";
import HomeView from "@/views/HomeView.vue";

const mockedUpdate = vi.mocked(updateNickname);
const mockedMe = vi.mocked(me);

const UID = "22222222-2222-2222-2222-222222222222";

function userOut(nickname: string | null = null): UserOut {
  return {
    id: UID,
    email: "reader@example.com",
    role: "user",
    license_status: "active",
    license_expire_at: null,
    nickname,
  };
}

function makeViewRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", name: "home", component: { template: "<div/>" } },
      { path: "/app/solve", name: "solve", component: { template: "<div/>" } },
      { path: "/app/correct", name: "correct", component: { template: "<div/>" } },
      { path: "/space/:slug", name: "space", component: { template: "<div/>" } },
    ],
  });
}

function seedUser(nickname: string | null): void {
  const auth = useAuthStore();
  auth.user = {
    id: UID,
    email: "reader@example.com",
    role: "user",
    license_status: "active",
    license_expire_at: null,
    nickname,
  };
}

beforeEach(() => {
  localStorage.clear();
  document.body.innerHTML = "";
  setActivePinia(createPinia());
  vi.clearAllMocks();
  vi.mocked(fetchAccess).mockResolvedValue(null as never);
  vi.mocked(listSpaces).mockResolvedValue([] as never);
  vi.mocked(fetchSolveRecent).mockResolvedValue({
    problems: [],
    attempts: [],
    error_items: [],
  } as never);
});

describe("auth store：昵称绑定账号（需求4）", () => {
  it("setNickname 成功：调 API、adopt 回显、localStorage 投影同步", async () => {
    seedUser(null);
    mockedUpdate.mockResolvedValue(userOut("小明"));
    const auth = useAuthStore();

    const out = await auth.setNickname("小明");

    expect(mockedUpdate).toHaveBeenCalledWith("小明");
    expect(out.nickname).toBe("小明");
    expect(auth.user?.nickname).toBe("小明");
    const stored = JSON.parse(localStorage.getItem("kbsite.user") ?? "{}");
    expect(stored.nickname).toBe("小明");
    // 其余投影字段不被昵称更新冲掉。
    expect(auth.user?.email).toBe("reader@example.com");
    expect(auth.user?.license_status).toBe("active");
  });

  it("setNickname 服务端失败：抛 ApiError，user 不变，error 给服务端文案", async () => {
    // V2.2.0 起昵称可共用，不再有撞名 409；这里验证通用错误透传路径。
    seedUser("旧名");
    mockedUpdate.mockRejectedValue(new ApiError("服务暂时不可用，请稍后再试", 50300, null, 503));
    const auth = useAuthStore();

    await expect(auth.setNickname("新名字")).rejects.toBeInstanceOf(ApiError);
    expect(auth.user?.nickname).toBe("旧名");
    expect(auth.error).toBe("服务暂时不可用，请稍后再试");
  });

  it("boot/adopt 保留 nickname：手工逐字段拷贝不能漏抄新字段", async () => {
    localStorage.setItem(
      "kbsite.user",
      JSON.stringify({ ...userOut(null), license_status: "active" }),
    );
    mockedMe.mockResolvedValue(userOut("阿明"));
    const auth = useAuthStore();

    await auth.boot();

    expect(auth.user?.nickname).toBe("阿明");
  });
});

describe("NicknameDialog：简短昵称浮窗（需求2/3/4）", () => {
  it("打开即见简短提示；输入 maxlength=20；保存成功调 store 并关闭", async () => {
    seedUser(null);
    mockedUpdate.mockResolvedValue(userOut("小明"));
    const wrapper = mount(NicknameDialog, { props: { open: true } });
    await flushPromises();

    const hint = document.body.querySelector('[data-test="nickname-hint"]');
    expect(hint).not.toBeNull();
    expect(hint!.textContent).toContain("简短");
    const input = document.body.querySelector(
      '[data-test="nickname-input"]',
    ) as HTMLInputElement;
    expect(input).not.toBeNull();
    expect(input.maxLength).toBe(20);

    input.value = "小明";
    input.dispatchEvent(new Event("input"));
    await flushPromises();
    (document.body.querySelector('[data-test="nickname-save"]') as HTMLElement).click();
    await flushPromises();

    expect(mockedUpdate).toHaveBeenCalledWith("小明");
    expect(wrapper.emitted("update:open")?.at(-1)).toEqual([false]);
    wrapper.unmount();
  });

  it("已有昵称时输入框预填当前昵称", async () => {
    seedUser("旧名");
    const wrapper = mount(NicknameDialog, { props: { open: true } });
    await flushPromises();
    const input = document.body.querySelector(
      '[data-test="nickname-input"]',
    ) as HTMLInputElement;
    expect(input.value).toBe("旧名");
    wrapper.unmount();
  });

  it("保存失败：内联显示服务端文案，浮窗不关闭", async () => {
    seedUser(null);
    mockedUpdate.mockRejectedValue(new ApiError("服务暂时不可用，请稍后再试", 50300, null, 503));
    const wrapper = mount(NicknameDialog, { props: { open: true } });
    await flushPromises();
    const input = document.body.querySelector(
      '[data-test="nickname-input"]',
    ) as HTMLInputElement;
    input.value = "新名字";
    input.dispatchEvent(new Event("input"));
    await flushPromises();
    (document.body.querySelector('[data-test="nickname-save"]') as HTMLElement).click();
    await flushPromises();

    const err = document.body.querySelector('[data-test="nickname-error"]');
    expect(err).not.toBeNull();
    expect(err!.textContent).toContain("服务暂时不可用");
    expect(document.body.querySelector('[data-test="nickname-dialog"]')).not.toBeNull();
    wrapper.unmount();
  });

  it("跳过：emit skip 并关闭", async () => {
    seedUser(null);
    const wrapper = mount(NicknameDialog, { props: { open: true } });
    await flushPromises();
    (document.body.querySelector('[data-test="nickname-skip"]') as HTMLElement).click();
    await flushPromises();
    expect(wrapper.emitted("skip")).toBeTruthy();
    expect(wrapper.emitted("update:open")?.at(-1)).toEqual([false]);
    expect(mockedUpdate).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});

describe("HomeView：大字称呼与快捷修改（需求1/4）", () => {
  function mountHome() {
    const router = makeViewRouter();
    return { wrapper: mount(HomeView, { global: { plugins: [router] } }), router };
  }

  it("有昵称：大字「{按时问候}，小明」；虚线按钮点击开浮窗；不自动弹", async () => {
    seedUser("小明");
    const { wrapper } = mountHome();
    await flushPromises();

    // v4.2.0：称呼搬到首屏大问题舞台。
    const hero = wrapper.find('[data-test="home-big"]');
    expect(hero.text()).toContain(`${greetingFor()}，`);
    const name = wrapper.find('[data-test="home-hero-nickname"]');
    expect(name.exists()).toBe(true);
    expect(name.text()).toBe("小明");
    // 未点之前不自动弹。
    expect(document.body.querySelector('[data-test="nickname-dialog"]')).toBeNull();

    await name.trigger("click");
    await flushPromises();
    expect(document.body.querySelector('[data-test="nickname-dialog"]')).not.toBeNull();
    wrapper.unmount();
  });

  it("无昵称：大字用邮箱兜底；首进自动弹设置浮窗", async () => {
    seedUser(null);
    const { wrapper } = mountHome();
    await flushPromises();

    const name = wrapper.find('[data-test="home-hero-nickname"]');
    expect(name.text()).toBe("reader@example.com");
    expect(document.body.querySelector('[data-test="nickname-dialog"]')).not.toBeNull();
    wrapper.unmount();
  });

  it("跳过后按账号写 localStorage 键；再次进入不再自动弹", async () => {
    seedUser(null);
    const first = mountHome();
    await flushPromises();
    const skip = document.body.querySelector(
      '[data-test="nickname-skip"]',
    ) as HTMLElement;
    expect(skip).not.toBeNull();
    skip.click();
    await flushPromises();
    expect(localStorage.getItem(`kbsite.nickname.skipped.${UID}`)).toBeTruthy();
    first.wrapper.unmount();
    document.body.innerHTML = "";

    const second = mountHome();
    await flushPromises();
    expect(document.body.querySelector('[data-test="nickname-dialog"]')).toBeNull();
    // 虚线按钮仍在，随时可手动改。
    expect(second.wrapper.find('[data-test="home-hero-nickname"]').exists()).toBe(true);
    second.wrapper.unmount();
  });

  it("未登录：大字只剩问候语，无昵称按钮不弹浮窗", async () => {
    const { wrapper } = mountHome();
    await flushPromises();
    const hero = wrapper.find('[data-test="home-big"]');
    expect(hero.find("h1").text()).toBe(greetingFor());
    expect(wrapper.find('[data-test="home-hero-nickname"]').exists()).toBe(false);
    expect(document.body.querySelector('[data-test="nickname-dialog"]')).toBeNull();
    wrapper.unmount();
  });

  it("源码契约：昵称按钮虚线下划线（邮箱与昵称同等待遇）", () => {
    const stage = src("../components/pbl/BigProblemStage.vue");
    expect(stage).toContain("stage__name");
    expect(stage).toContain("dashed");
  });
});

describe("UserSettingsDialog：昵称入口与字体示例（需求3）", () => {
  it("字体示例改「新的学习」；昵称组显示当前昵称，修改入口开浮窗", async () => {
    seedUser("小明");
    const wrapper = mount(UserSettingsDialog, { props: { open: true } });
    await flushPromises();

    expect(document.body.textContent).toContain("新的学习");
    expect(document.body.textContent).not.toContain("知识被看见");

    const nick = document.body.querySelector('[data-test="settings-nickname"]');
    expect(nick).not.toBeNull();
    expect(nick!.textContent).toContain("小明");

    (
      document.body.querySelector('[data-test="settings-nickname-edit"]') as HTMLElement
    ).click();
    await flushPromises();
    expect(document.body.querySelector('[data-test="nickname-dialog"]')).not.toBeNull();
    wrapper.unmount();
  });

  it("未设置昵称：昵称组显示「未设置」提示", async () => {
    seedUser(null);
    const wrapper = mount(UserSettingsDialog, { props: { open: true } });
    await flushPromises();
    const nick = document.body.querySelector('[data-test="settings-nickname"]');
    expect(nick!.textContent).toContain("未设置");
    wrapper.unmount();
  });
});