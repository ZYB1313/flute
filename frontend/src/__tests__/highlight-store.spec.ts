/**
 * I1/I4 画线状态机：乐观更新、失败回滚、两级分组与批量勾选（P3-2）。
 *
 * 乐观更新是本组最容易写成「假乐观」的地方：先 await 后端再上屏，看起来也有
 * 高亮，但断网时什么都不出现。所以这里用**可控的 deferred promise** 卡住请求，
 * 在请求尚未 resolve 时就断言高亮已在列表里 —— 只有真正的乐观实现能过。
 */
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { HighlightItem } from "@/api/types";

const api = vi.hoisted(() => ({
  create: vi.fn(),
  list: vi.fn(),
  patch: vi.fn(),
  remove: vi.fn(),
  bulkDelete: vi.fn(),
  resolve: vi.fn(),
  counts: vi.fn(),
}));

vi.mock("@/api/highlights", () => api);

function item(over: Partial<HighlightItem> = {}): HighlightItem {
  return {
    id: "h1",
    node_id: "n1",
    space_id: "s1",
    book_slug: "calc",
    book_name: "微积分",
    chapter_path: "第一章/导数",
    anchor_text: "导数刻画变化率。",
    context_before: "第二节讲应用。",
    context_after: "这里给出物理意义。",
    highlighted_text: "导数刻画变化率。",
    annotation: "要背",
    status: "active",
    created_at: "2026-11-14T10:00:00+00:00",
    ...over,
  };
}

/** 一个可以手动 resolve / reject 的 promise，用来卡住「在途」状态。 */
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const draft = {
  nodeId: "n1",
  anchorText: "导数刻画变化率。",
  contextBefore: "第二节讲应用。",
  contextAfter: "这里给出物理意义。",
  highlightedText: "导数刻画变化率。",
  annotation: "要背",
};

describe("画线 store", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.clearAllMocks();
    api.list.mockResolvedValue({ items: [], total: 0 });
    api.counts.mockResolvedValue({});
    api.resolve.mockResolvedValue({ changed: 0 });
    api.bulkDelete.mockResolvedValue({ removed: 0 });
    api.remove.mockResolvedValue({ removed: 1 });
    api.patch.mockResolvedValue({ id: "h1", annotation: "改过了" });
  });

  describe("I1 乐观更新", () => {
    it("后端还没返回，高亮就已经在列表里", async () => {
      const gate = deferred<HighlightItem>();
      api.create.mockReturnValue(gate.promise);
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();

      const pending = store.create("calc", draft);

      // 关键断言：请求仍在途，条目已可见。先 await 再上屏的实现会在这里失败。
      expect(store.items).toHaveLength(1);
      expect(store.items[0].highlighted_text).toBe("导数刻画变化率。");
      expect(store.items[0].pending).toBe(true);

      gate.resolve(item({ id: "server-id" }));
      await pending;

      expect(store.items).toHaveLength(1);
      expect(store.items[0].id).toBe("server-id");
      expect(store.items[0].pending).toBe(false);
    });

    it("后端失败时回滚，并留下人话错误供视图 toast", async () => {
      api.create.mockRejectedValue(new Error("网络请求失败"));
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();

      await store.create("calc", draft);

      expect(store.items).toHaveLength(0);
      expect(store.error).toBeTruthy();
      expect(store.error).not.toContain("Error:");
    });

    it("失败回滚只撤掉自己那条，不动已有画线", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [item({ id: "existing" })] as never;
      api.create.mockRejectedValue(new Error("失败"));

      await store.create("calc", draft);

      expect(store.items.map((i) => i.id)).toEqual(["existing"]);
    });

    it("乐观项用临时 id，绝不占用服务端 id 空间", async () => {
      const gate = deferred<HighlightItem>();
      api.create.mockReturnValue(gate.promise);
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();

      const pending = store.create("calc", draft);
      expect(store.items[0].id.startsWith("tmp-")).toBe(true);
      gate.resolve(item());
      await pending;
    });
  });

  describe("I2 状态与数据保留", () => {
    it("标灰只改 status，批注与语句原样保留", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [item()] as never;

      store.markResolution([{ id: "h1", status: "mismatch" }]);

      expect(store.items[0].status).toBe("mismatch");
      expect(store.items[0].annotation).toBe("要背");
      expect(store.items[0].highlighted_text).toBe("导数刻画变化率。");
    });

    it("没有变化时不调上报接口（避免每次打开文档都写一次库）", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [item()] as never;

      await store.reportResolution([{ id: "h1", status: "active" }]);

      expect(api.resolve).not.toHaveBeenCalled();
    });

    it("状态真的变了才上报", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [item()] as never;

      await store.reportResolution([{ id: "h1", status: "mismatch" }]);

      expect(api.resolve).toHaveBeenCalledWith({
        results: [{ id: "h1", status: "mismatch" }],
      });
    });
  });

  describe("I4 两级分组", () => {
    it("按书 → 章节归并，且书目在前章节在后", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [
        item({ id: "a", book_slug: "calc", book_name: "微积分", chapter_path: "第一章/导数" }),
        item({ id: "b", book_slug: "calc", book_name: "微积分", chapter_path: "第二章/积分" }),
        item({ id: "c", book_slug: "la", book_name: "线性代数", chapter_path: "第一章/矩阵" }),
      ] as never;

      const groups = store.grouped;
      expect(groups.map((g) => g.bookName)).toEqual(["微积分", "线性代数"]);
      expect(groups[0].chapters.map((c) => c.chapterPath)).toEqual([
        "第一章/导数",
        "第二章/积分",
      ]);
      expect(groups[0].chapters[0].items.map((i) => i.id)).toEqual(["a"]);
    });

    it("关键词过滤同时命中语句与批注", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [
        item({ id: "by-text", highlighted_text: "导数刻画变化率。", annotation: "随便" }),
        item({ id: "by-note", highlighted_text: "别的句子", annotation: "注意变化率" }),
        item({ id: "miss", highlighted_text: "无关", annotation: "也无关" }),
      ] as never;

      store.keyword = "变化率";

      expect(store.filtered.map((i) => i.id)).toEqual(["by-text", "by-note"]);
    });

    it("按书筛选后只剩该书", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [item({ id: "a" }), item({ id: "b", book_slug: "la" })] as never;

      store.bookFilter = "la";

      expect(store.filtered.map((i) => i.id)).toEqual(["b"]);
    });

    it("失配项默认仍然显示（保留数据不藏起来）", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [item({ status: "mismatch" })] as never;

      expect(store.filtered).toHaveLength(1);
    });
  });

  describe("I4 批量勾选", () => {
    it("全选只覆盖当前筛选结果，不是整库", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [item({ id: "a" }), item({ id: "b", book_slug: "la" })] as never;
      store.bookFilter = "calc";

      store.selectAllFiltered();

      expect([...store.selected]).toEqual(["a"]);
    });

    it("批量删除后立即从列表移除，失败则还原", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [item({ id: "a" }), item({ id: "b" })] as never;
      store.toggleSelect("a");
      api.bulkDelete.mockRejectedValue(new Error("失败"));

      await store.deleteSelected();

      expect(store.items.map((i) => i.id)).toEqual(["a", "b"]);
      expect(store.error).toBeTruthy();
    });

    it("批量删除成功后清空勾选", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [item({ id: "a" }), item({ id: "b" })] as never;
      store.toggleSelect("a");
      api.bulkDelete.mockResolvedValue({ removed: 1 });

      await store.deleteSelected();

      expect(store.items.map((i) => i.id)).toEqual(["b"]);
      expect(store.selected.size).toBe(0);
    });
  });

  describe("批注编辑", () => {
    it("保存批注后本地同步更新", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [item()] as never;

      await store.saveAnnotation("h1", "改过了");

      expect(store.items[0].annotation).toBe("改过了");
    });

    it("保存失败时保留原批注，不把用户写的字丢掉", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [item()] as never;
      api.patch.mockRejectedValue(new Error("失败"));

      await store.saveAnnotation("h1", "新写的");

      expect(store.items[0].annotation).toBe("要背");
    });
  });

  describe("徽标计数", () => {
    it("按文档给出带批注的条数", async () => {
      api.counts.mockResolvedValue({ n1: 3 });
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();

      await store.loadCounts("calc");

      expect(store.annotationCounts.n1).toBe(3);
    });
  });

  describe("切换书或账号时清空", () => {
    it("reset 清掉条目、勾选与错误", async () => {
      const { useHighlightStore } = await import("@/stores/highlight");
      const store = useHighlightStore();
      store.items = [item()] as never;
      store.toggleSelect("h1");
      store.error = "旧错误";

      store.reset();

      expect(store.items).toHaveLength(0);
      expect(store.selected.size).toBe(0);
      expect(store.error).toBeNull();
    });
  });
});