/**
 * 目录分组与索引面板：
 * - 《学习导引》仍为置顶合成文件夹（v1.6 需求13 保留部分）；
 * - 测试类笔记**不再**归入置顶《测试题》合成文件夹，改为所在章节内排序置底；
 * - 平板索引拉出面板改为感知实际内容容器宽度（ResizeObserver），不再按视口。
 */
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/content", () => ({
  listSpaces: vi.fn(),
  getSpaceTree: vi.fn(),
  getNode: vi.fn(),
  getBacklinks: vi.fn(),
  getNodeTags: vi.fn(),
  setStar: vi.fn(),
  search: vi.fn(),
  listTags: vi.fn(),
  getTagNodes: vi.fn(),
  listStarred: vi.fn(),
}));

vi.mock("@/api/highlights", () => ({
  create: vi.fn(),
  list: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  patch: vi.fn(),
  remove: vi.fn(),
  bulkDelete: vi.fn(),
  resolve: vi.fn(),
  counts: vi.fn().mockResolvedValue({}),
  signedExportUrl: vi.fn(async () => "/x?e=1&u=x&n=y&s=z"),
}));

vi.mock("@/composables/useViewport", () => ({
  useViewport: () => ({ isCompact: { value: false } }),
}));

import * as contentApi from "@/api/content";
import { STUDY_GUIDE_KEY, useReaderStore } from "@/stores/reader";

function node(id: string, title: string, kind: "md" | "folder", parentId: string | null, path: string) {
  return {
    id,
    title,
    kind,
    parent_id: parentId,
    path,
    sort_order: 0,
    is_starred: false,
    backlink_count: 0,
    published_status: "published",
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

describe("目录分组：学习导引置顶保留，测试笔记章内置底", () => {
  it("学习导引仍置顶折叠；不再合成《测试题》文件夹，根级测试笔记排在正文后", async () => {
    vi.mocked(contentApi.getSpaceTree).mockResolvedValue({
      space: { id: "s1", slug: "calc", name: "微积分" },
      nodes: [
        node("f-dash", "00-Dashboard", "folder", null, "00-Dashboard"),
        node("n-map", "微积分上学习地图", "md", "f-dash", "00-Dashboard/微积分上学习地图.md"),
        node("n-trap", "易错陷阱", "md", null, "易错陷阱.md"),
        node("n-test", "04-限时自测卷", "md", null, "90-考前急救/04-限时自测卷.md"),
        node("n-body", "极限与连续", "md", null, "数学/极限.md"),
      ],
    } as never);
    const store = useReaderStore();
    await store.loadTree("calc");

    const titles = store.tree.map((n) => n.title);
    expect(titles[0]).toBe("学习导引");
    expect(titles).not.toContain("测试题");
    const guide = store.tree.find((n) => n.key === STUDY_GUIDE_KEY);
    expect(guide?.children.map((c) => c.title)).toEqual(
      expect.arrayContaining(["00-Dashboard", "易错陷阱"]),
    );
    // 测试笔记留在根级，且排在正文之后（章内置底同样作用于根级）。
    expect(titles.indexOf("04-限时自测卷")).toBeGreaterThan(titles.indexOf("极限与连续"));
    // 默认折叠：学习导引不在展开列表。
    expect(store.expandedKeys).not.toContain(STUDY_GUIDE_KEY);
  });

  it("章节文件夹内：题目/测试笔记排在该章内容最后（即使 sort_order 靠前）", async () => {
    vi.mocked(contentApi.getSpaceTree).mockResolvedValue({
      space: { id: "s1", slug: "calc", name: "微积分" },
      nodes: [
        node("f-ch", "第一章", "folder", null, "第一章"),
        node("n-quiz", "第一章自测", "md", "f-ch", "第一章/第一章自测.md"),
        node("n-a", "极限", "md", "f-ch", "第一章/极限.md"),
        node("n-b", "连续", "md", "f-ch", "第一章/连续.md"),
      ],
    } as never);
    // 自测的 sort_order 最小：旧排序会把它排在正文前面。
    const store = useReaderStore();
    await store.loadTree("calc");
    const ch = store.tree.find((n) => n.key === "f-ch");
    expect(ch?.children.map((c) => c.title)).toEqual(["极限", "连续", "第一章自测"]);
  });

  it("revealNode 打开测试笔记时只展开真实祖先，不再引用合成文件夹 key", async () => {
    vi.mocked(contentApi.getSpaceTree).mockResolvedValue({
      space: { id: "s1", slug: "calc", name: "微积分" },
      nodes: [
        node("f-ch", "90-考前急救", "folder", null, "90-考前急救"),
        node("n-test", "04-限时自测卷", "md", "f-ch", "90-考前急救/04-限时自测卷.md"),
      ],
    } as never);
    const store = useReaderStore();
    await store.loadTree("calc");
    store.revealNode("n-test");
    expect(store.expandedKeys).toContain("f-ch");
    expect(store.expandedKeys).not.toContain("__test_papers__");
  });
});

describe("v1.6 需求14：平板索引拉出面板", () => {
  it("拉出按钮/虚化遮罩/圆角面板与动画接线齐全", async () => {
    const source = (await import("@/views/DocView.vue?raw")).default as string;
    expect(source).toContain('data-test="toc-pull"');
    expect(source).toContain('data-test="toc-overlay"');
    expect(source).toContain('data-test="toc-panel"');
    expect(source).toContain("tocPanelOpen");
    expect(source).toContain("backdrop-filter: blur(6px)");
    expect(source).toContain("toc-slide-enter-active");
    expect(source).toContain("(min-width: 901px) and (max-width: 1180px)");
  });
});