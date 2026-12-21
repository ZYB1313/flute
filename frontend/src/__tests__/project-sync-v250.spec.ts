/** v2.5.0: account sync, conflicts, account isolation and export/import. */

import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/projects", () => ({
  fetchProjectWorkspace: vi.fn(),
  saveProjectWorkspace: vi.fn(),
}));

import { ApiError } from "@/api/client";
import { fetchProjectWorkspace, saveProjectWorkspace } from "@/api/projects";
import { useProjectStore } from "@/stores/project";
import type { Project } from "@/types/project";

const fetchMock = vi.mocked(fetchProjectWorkspace);
const saveMock = vi.mocked(saveProjectWorkspace);

function project(id: string, title: string, withIdea = false): Project {
  return {
    id,
    title,
    source: "课程设计",
    blockers: [
      {
        id: `${id}-b`,
        title: `${title}的卡点`,
        source: "",
        status: "open",
        work: "原来的草稿",
        nextStep: "",
        refs: [],
        createdAt: "2026-12-20T00:00:00Z",
      },
    ],
    ideas: withIdea
      ? [
          {
            id: `${id}-idea`,
            title: "AI 的好想法",
            content: "先验证这个假设",
            blockerId: `${id}-b`,
            createdAt: "2026-12-20T00:00:00Z",
          },
        ]
      : [],
    log: [],
    createdAt: "2026-12-20T00:00:00Z",
  };
}

function server(projects: Project[], revision: number) {
  return { projects, revision, updated_at: revision ? "2026-12-20T12:00:00Z" : null };
}

beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
  vi.clearAllMocks();
  vi.useRealTimers();
});

describe("project account sync (v2.5.0)", () => {
  it("new account uploads existing local project once and becomes synced", async () => {
    const store = useProjectStore();
    const pid = store.createProject("电赛电源设计", "课程设计");
    store.addBlocker(pid, "输出纹波偏大");
    fetchMock.mockResolvedValueOnce(server([], 0));
    saveMock.mockImplementationOnce(async (projects, revision) => server(projects, revision + 1));

    await store.loadFromCloud("user-a");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(saveMock).toHaveBeenCalledTimes(1);
    expect(saveMock.mock.calls[0]?.[1]).toBe(0);
    expect(saveMock.mock.calls[0]?.[0][0]?.title).toBe("电赛电源设计");
    expect(store.cloudState).toBe("synced");
    expect(store.cloudRevision).toBe(1);
    expect(localStorage.getItem("kbsite.projects.owner")).toBe("user-a");
  });

  it("empty device adopts the account snapshot, including AI idea cards", async () => {
    const store = useProjectStore();
    fetchMock.mockResolvedValueOnce(server([project("p-remote", "平板上的项目", true)], 3));
    await store.loadFromCloud("user-a");
    expect(store.projects[0]?.title).toBe("平板上的项目");
    expect(store.projects[0]?.ideas[0]?.content).toBe("先验证这个假设");
    expect(store.cloudRevision).toBe(3);
    expect(store.cloudState).toBe("synced");
    expect(saveMock).not.toHaveBeenCalled();
  });

  it("switching browser accounts never uploads the previous account's cache", async () => {
    const store = useProjectStore();
    store.createProject("甲同学的私有项目");
    store.prepareAccount("user-a");
    fetchMock.mockResolvedValueOnce(server([project("p-b", "乙同学的项目")], 7));

    store.prepareAccount("user-b");
    expect(store.projects).toEqual([]);
    expect(localStorage.getItem("kbsite.projects")).toBeNull();
    await store.loadFromCloud("user-b");
    expect(store.projects.map((item) => item.title)).toEqual(["乙同学的项目"]);
    expect(saveMock).not.toHaveBeenCalled();
  });

  it("local and cloud edits become an explicit conflict; user can choose cloud or local", async () => {
    const store = useProjectStore();
    fetchMock.mockResolvedValueOnce(server([project("p-remote", "云端版本")], 5));
    store.createProject("本机版本");
    await store.loadFromCloud("user-a");
    expect(store.cloudState).toBe("conflict");
    expect(store.projects[0]?.title).toBe("本机版本");
    expect(store.cloudConflict?.revision).toBe(5);

    await store.resolveCloudConflict("cloud");
    expect(store.projects[0]?.title).toBe("云端版本");
    expect(store.cloudState).toBe("synced");
  });

  it("choosing local explicitly overwrites only after fetching the newer cloud revision", async () => {
    const store = useProjectStore();
    store.createProject("本机版本");
    fetchMock.mockResolvedValueOnce(server([project("p-remote", "云端版本")], 5));
    await store.loadFromCloud("user-a");
    saveMock.mockImplementationOnce(async (projects, revision) => server(projects, revision + 1));
    await store.resolveCloudConflict("local");
    expect(saveMock.mock.calls[0]?.[1]).toBe(5);
    expect(saveMock.mock.calls[0]?.[0][0]?.title).toBe("本机版本");
    expect(store.cloudRevision).toBe(6);
    expect(store.cloudState).toBe("synced");
  });

  it("typing is debounced; a 409 keeps local words and exposes the newer remote snapshot", async () => {
    vi.useFakeTimers();
    const store = useProjectStore();
    const pid = store.createProject("电赛电源设计");
    const bid = store.addBlocker(pid, "输出纹波偏大");
    fetchMock.mockResolvedValueOnce(server([], 0));
    saveMock.mockResolvedValueOnce(server(store.projects, 1));
    await store.loadFromCloud("user-a");
    expect(store.cloudRevision).toBe(1);

    store.updateBlockerWork(pid, bid, "本机刚写下的新草稿");
    saveMock.mockRejectedValueOnce(new ApiError("云端项目本已有更新", 40901, null, 409));
    fetchMock.mockResolvedValueOnce(server([project("p-remote", "另一台设备的更新")], 2));
    await vi.advanceTimersByTimeAsync(950);
    await vi.runAllTimersAsync();
    expect(saveMock).toHaveBeenCalledTimes(2);
    expect(store.cloudState).toBe("conflict");
    expect(store.cloudConflict?.revision).toBe(2);
    expect(store.projects[0]?.blockers[0]?.work).toBe("本机刚写下的新草稿");
    vi.useRealTimers();
  });

  it("export includes blockers and ideas; import merges by id without deleting other books", async () => {
    const store = useProjectStore();
    const pid = store.createProject("导出项目");
    const bid = store.addBlocker(pid, "一个卡点");
    store.updateBlockerWork(pid, bid, "关键演算");
    store.addIdea(pid, { content: "先验证低频纹波", blockerId: bid });
    const exported = store.exportBackup();
    const envelope = JSON.parse(exported);
    expect(envelope.format).toBe("flute.project-book");
    expect(envelope.version).toBe(1);
    expect(envelope.projects[0].ideas[0].content).toBe("先验证低频纹波");
    expect(envelope.projects[0].blockers[0].work).toBe("关键演算");

    store.createProject("本机另一本");
    const backup = project("p-backup", "备份项目", true);
    const result = store.importBackup(
      JSON.stringify({ format: "flute.project-book", version: 1, projects: [backup] }),
    );
    expect(result).toEqual({ added: 1, updated: 0, total: 1 });
    expect(store.projects.map((item) => item.title)).toContain("导出项目");
    expect(store.projects.find((item) => item.id === "p-backup")?.ideas).toHaveLength(1);

    const changed = { ...backup, title: "备份里的新版项目" };
    const replaced = store.importBackup(JSON.stringify({ format: "flute.project-book", version: 1, projects: [changed] }));
    expect(replaced).toEqual({ added: 0, updated: 1, total: 1 });
    expect(store.projects.find((item) => item.id === "p-backup")?.title).toBe("备份里的新版项目");
    expect(() => store.importBackup("{}")).toThrow("不是 Flute 项目本备份文件");
    expect(() => store.importBackup("not json")).toThrow("有效的项目本备份");
  });
});
