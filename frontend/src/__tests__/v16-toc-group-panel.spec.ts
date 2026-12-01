/**
 * v1.6 需求13/14：目录《学习导引》《测试题》置顶折叠分组；平板右侧索引拉出面板。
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
import { STUDY_GUIDE_KEY, TEST_PAPERS_KEY, useReaderStore } from "@/stores/reader";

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

describe("v1.6 需求13：学习导引/测试题分组", () => {
  it("非正文归入两个置顶文件夹，正文在后，默认不展开合成文件夹", async () => {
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
    expect(titles[1]).toBe("测试题");
    expect(titles).toContain("极限与连续");
    const guide = store.tree.find((n) => n.key === STUDY_GUIDE_KEY);
    expect(guide?.children.map((c) => c.title)).toEqual(
      expect.arrayContaining(["00-Dashboard", "易错陷阱"]),
    );
    const test = store.tree.find((n) => n.key === TEST_PAPERS_KEY);
    expect(test?.children.map((c) => c.title)).toContain("04-限时自测卷");
    // 默认折叠：合成文件夹不在展开列表。
    expect(store.expandedKeys).not.toContain(STUDY_GUIDE_KEY);
    expect(store.expandedKeys).not.toContain(TEST_PAPERS_KEY);
  });

  it("revealNode 打开被归组文档时展开对应合成文件夹", async () => {
    vi.mocked(contentApi.getSpaceTree).mockResolvedValue({
      space: { id: "s1", slug: "calc", name: "微积分" },
      nodes: [node("n-test", "04-限时自测卷", "md", null, "90/04-限时自测卷.md")],
    } as never);
    const store = useReaderStore();
    await store.loadTree("calc");
    store.revealNode("n-test");
    expect(store.expandedKeys).toContain(TEST_PAPERS_KEY);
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