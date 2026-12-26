/**
 * v4.0.1 一键更新：后台「系统更新」页，以及网站更新后的「新版本」提示。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NMessageProvider } from "naive-ui";
import { defineComponent, h } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("@/api/adminUpdates", () => ({
  getUpdateOverview: vi.fn(),
  checkForUpdates: vi.fn(),
  cleanupBuildCache: vi.fn(),
  startUpdate: vi.fn(),
  startRollback: vi.fn(),
  getUpdateLog: vi.fn(),
}));

import * as api from "@/api/adminUpdates";
import { ApiError } from "@/api/client";
import NewVersionNotice from "@/components/common/NewVersionNotice.vue";
import AdminUpdateView from "@/views/admin/AdminUpdateView.vue";

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const m = api as unknown as Record<string, ReturnType<typeof vi.fn<(...a: any[]) => any>>>;

/** 与 App.vue 一样包一层消息宿主，页面里的 useMessage 才有地方弹。 */
function mountView() {
  const Host = defineComponent({ render: () => h(NMessageProvider, null, { default: () => h(AdminUpdateView) }) });
  return mount(Host, { attachTo: document.body });
}

function overview(over: Record<string, unknown> = {}) {
  return {
    executor: { installed: true, online: true, age_seconds: 2, version: "4.0.1" },
    status: null,
    check: {
      checked_at: "2026-12-26T10:00:00+0800",
      error: null,
      current: { sha: "a".repeat(40), short: "aaaaaaa", subject: "旧版本", date: "" },
      latest: { sha: "b".repeat(40), short: "bbbbbbb", subject: "新功能", date: "" },
      behind: 2,
      commits: [
        { sha: "b".repeat(40), short: "bbbbbbb", subject: "新功能", date: "" },
        { sha: "c".repeat(40), short: "ccccccc", subject: "修复", date: "" },
      ],
      migrations: ["0058_demo"],
      notices: [],
    },
    version: null,
    history: [],
    pending: [],
    build_sha: null,
    confirm_with: "password",
    ...over,
  };
}

function failed(code = "disk") {
  return {
    id: "upd-1226-aaaaaa",
    action: "update",
    state: "failed",
    requested_by: "admin@example.com",
    started_at: "2026-12-26T10:00:00+0800",
    finished_at: "2026-12-26T10:05:00+0800",
    current_step: "build",
    steps: [
      { key: "preflight", label: "体检", hint: "检查磁盘", status: "done", started_at: null, finished_at: null, note: "" },
      { key: "build", label: "构建新版本", hint: "编译", status: "failed", started_at: null, finished_at: null, note: "（磁盘可能已满）" },
    ],
    recent_log: ["10:01 构建 app …"],
    error: { code, step: "build", title: "服务器磁盘空间不足", advice: "点「清理构建缓存」后再点「重试」。", site_ok: true, detail: "no space left", retryable: true },
    conclusion: "构建失败，网站仍是旧版本、正常运行。",
  };
}

beforeEach(() => {
  Object.values(m).forEach((fn) => fn.mockReset());
  m.startUpdate.mockResolvedValue({ job_id: "upd-2" });
  m.checkForUpdates.mockResolvedValue({ job_id: "che-1" });
  m.cleanupBuildCache.mockResolvedValue({ job_id: "cln-1" });
});

afterEach(() => {
  document.body.innerHTML = "";
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("系统更新页", () => {
  it("执行器没装时给出安装步骤，所有操作按钮不可点", async () => {
    m.getUpdateOverview.mockResolvedValue(
      overview({ executor: { installed: false, online: false, age_seconds: null, version: null } }),
    );
    const wrapper = mountView();
    await flushPromises();
    expect(wrapper.text()).toContain("还没有安装一键更新执行器");
    expect(wrapper.text()).toContain("sudo bash scripts/install_updater.sh");
    const update = wrapper.findAll("button").find((b) => b.text() === "一键更新");
    expect(update?.attributes("disabled")).toBeDefined();
    wrapper.unmount();
  });

  it("显示有几个新提交、数据库变化和更新日志", async () => {
    m.getUpdateOverview.mockResolvedValue(overview());
    const wrapper = mountView();
    await flushPromises();
    expect(wrapper.text()).toContain("有 2 个新提交可以更新");
    expect(wrapper.text()).toContain("1 处（只新增，不删数据）");
    expect(wrapper.text()).toContain("修复");
    wrapper.unmount();
  });

  it("出错时说明网站是否正常，重试要先输密码再提交", async () => {
    m.getUpdateOverview.mockResolvedValue(overview({ status: failed() }));
    const wrapper = mountView();
    await flushPromises();
    expect(wrapper.text()).toContain("服务器磁盘空间不足");
    expect(wrapper.text()).toContain("网站目前正常运行，数据完好");
    expect(wrapper.findAll("button").some((b) => b.text() === "清理构建缓存")).toBe(true);

    await wrapper.findAll("button").find((b) => b.text() === "重试")!.trigger("click");
    await flushPromises();
    expect(document.body.textContent).toContain("请输入管理员登录密码确认");
    const input = document.body.querySelector<HTMLInputElement>('input[type="password"]')!;
    input.value = "secret-pass";
    input.dispatchEvent(new Event("input"));
    await flushPromises();
    const start = [...document.body.querySelectorAll("button")].find((b) => b.textContent?.includes("开始更新"))!;
    start.click();
    await flushPromises();
    expect(m.startUpdate).toHaveBeenCalledWith({ password: "secret-pass" });
    wrapper.unmount();
  });

  it("开了两步验证的管理员用动态码确认", async () => {
    m.getUpdateOverview.mockResolvedValue(overview({ confirm_with: "code" }));
    const wrapper = mountView();
    await flushPromises();
    await wrapper.findAll("button").find((b) => b.text() === "一键更新")!.trigger("click");
    await flushPromises();
    expect(document.body.textContent).toContain("两步验证动态码");
    const input = document.body.querySelector<HTMLInputElement>('input[placeholder*="6 位数字"]')!;
    input.value = " 123456 ";
    input.dispatchEvent(new Event("input"));
    await flushPromises();
    [...document.body.querySelectorAll("button")].find((b) => b.textContent?.includes("开始更新"))!.click();
    await flushPromises();
    expect(m.startUpdate).toHaveBeenCalledWith({ code: "123456" });
    wrapper.unmount();
  });

  it("切换版本期间接口返回 503：安静等待，不弹错误", async () => {
    m.getUpdateOverview.mockResolvedValueOnce(overview({ status: { ...failed(), state: "running", error: null } }));
    m.getUpdateOverview.mockRejectedValue(new ApiError("网站正在升级", 50300, null, 503));
    vi.useFakeTimers();
    const wrapper = mountView();
    await flushPromises();
    await vi.advanceTimersByTimeAsync(2100);
    await flushPromises();
    expect(wrapper.text()).toContain("网站正在切换到新版本");
    vi.useRealTimers();
    wrapper.unmount();
  });
});

describe("新版本提示", () => {
  function router() {
    const r = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", component: { template: "<div />" } },
        { path: "/next", component: { template: "<div />" } },
      ],
    });
    return r;
  }

  it("本地开发版本（dev）不检测", async () => {
    vi.stubEnv("VITE_BUILD_SHA", "dev");
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const r = router();
    await r.push("/");
    mount(NewVersionNotice, { global: { plugins: [r] } });
    await flushPromises();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("服务器版本号变了：出现提示，下一次切页整页刷新到目标地址", async () => {
    vi.stubEnv("VITE_BUILD_SHA", "aaaaaaa");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ sha: "bbbbbbb" }) }));
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign, reload: vi.fn(), pathname: "/", search: "", hash: "" });
    const r = router();
    await r.push("/");
    const wrapper = mount(NewVersionNotice, { global: { plugins: [r] } });
    await flushPromises();
    expect(wrapper.find('[data-test="new-version"]').exists()).toBe(true);
    await r.push("/next").catch(() => undefined);
    expect(assign).toHaveBeenCalledWith("/next");
    expect(r.currentRoute.value.path).toBe("/");
  });

  it("版本号相同：什么都不显示", async () => {
    vi.stubEnv("VITE_BUILD_SHA", "aaaaaaa");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ sha: "aaaaaaa" }) }));
    const r = router();
    await r.push("/");
    const wrapper = mount(NewVersionNotice, { global: { plugins: [r] } });
    await flushPromises();
    expect(wrapper.find('[data-test="new-version"]').exists()).toBe(false);
  });
});
