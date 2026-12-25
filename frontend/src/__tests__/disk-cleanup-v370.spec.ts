import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ getCleanup: vi.fn(), startCleanup: vi.fn() }));
vi.mock("@/api/diskCleanup", () => api);

import DiskCleanup from "@/components/admin/DiskCleanup.vue";

const GB = 1024 ** 3;
const result = (action: string, extra = {}) => ({
  id: "p1", action, state: "done", at: 1, before: { used: 30 * GB, total: 40 * GB }, after: { used: 12 * GB, total: 40 * GB },
  items: [
    { key: "backups", state: "ok", bytes: 7 * GB, note: "" },
    { key: "cache", state: "fail", bytes: 5 * GB, note: "" },
  ],
  files: [{ name: "db_old.dump", bytes: GB }], checks: [], ...extra,
});
const idle = (r: unknown = null) => ({ online: true, busy: false, pending: null, result: r });

describe("后台一键清理", () => {
  beforeEach(() => vi.clearAllMocks());

  it("服务器端没装时给出安装命令，不给按钮", async () => {
    api.getCleanup.mockResolvedValue({ ...idle(), online: false });
    const w = mount(DiskCleanup);
    await flushPromises();
    expect(w.find("[data-test='cleanup-install']").text()).toContain("disk_cleaner.sh --install");
    expect(w.find("[data-test='cleanup-start']").exists()).toBe(false);
  });

  it("先检查、看清单，确认后才清理；没清成的不算进总数", async () => {
    vi.useFakeTimers();
    api.getCleanup.mockResolvedValueOnce(idle());
    const w = mount(DiskCleanup);
    await flushPromises();
    expect(w.find("[data-test='cleanup-confirm']").exists()).toBe(false);

    api.startCleanup.mockResolvedValue({ ...idle(), busy: true, pending: "preview" });
    api.getCleanup.mockResolvedValueOnce({ ...idle(), busy: true, pending: "preview" }).mockResolvedValue(idle(result("preview")));
    await w.find("[data-test='cleanup-start']").trigger("click");
    await flushPromises();
    expect(w.text()).toContain("一分钟内开始");
    await vi.advanceTimersByTimeAsync(4000);
    expect(w.text()).toContain("最多可以释放 7.0 GB");
    expect(w.text()).toContain("db_old.dump");
    expect(api.startCleanup).toHaveBeenCalledTimes(1);

    api.startCleanup.mockResolvedValue({ ...idle(), busy: true });
    api.getCleanup.mockResolvedValue(idle(result("clean", { checks: [{ key: "database", ok: false }] })));
    await w.find("[data-test='cleanup-confirm']").trigger("click");
    await flushPromises();
    expect(api.startCleanup).toHaveBeenLastCalledWith("clean", "p1");
    expect(w.text()).toContain("释放 18.0 GB");
    expect(w.text()).toContain("数据库异常");
    expect(w.emitted("cleaned")).toHaveLength(1);
    vi.useRealTimers();
  });

  it("上一次的检查结果不能直接拿来清理", async () => {
    api.getCleanup.mockResolvedValue(idle(result("preview")));
    const w = mount(DiskCleanup);
    await flushPromises();
    expect(w.find("[data-test='cleanup-confirm']").exists()).toBe(false);
    expect(w.find("[data-test='cleanup-start']").text()).toBe("一键清理");
  });
});
