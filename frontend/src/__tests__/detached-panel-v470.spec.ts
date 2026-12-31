/**
 * v4.7.0「未归属的学习数据」面板。
 *
 * - 没有未归属数据（或接口失败）时整块不显示，不打扰「我的学习」；
 * - 列出已删除的库、各类数据数量和未归属划线；
 * - 选一本库后手动指定，成功提示搬了什么并刷新列表，失败显示原因；
 * - 「我的笔记」不出现在可指定的库里。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/content", () => ({
  listDetachedSpaces: vi.fn(),
  assignDetachedSpace: vi.fn(),
}));

import * as contentApi from "@/api/content";
import DetachedDataPanel from "@/components/common/DetachedDataPanel.vue";
import type { DetachedSpaceOut, SpaceOut } from "@/api/types";

const SPACES: SpaceOut[] = [
  { id: "s1", slug: "calc", name: "高数（新版）", description: null, visibility: "licensed", node_count: 3 },
  {
    id: "s-notes",
    slug: `notes-${"a".repeat(32)}`,
    name: "我的笔记",
    description: null,
    visibility: "private",
    node_count: 1,
  },
];

const ITEM: DetachedSpaceOut = {
  id: "d1",
  name: "高数（旧版）",
  deleted_at: "2026-12-30T10:00:00+00:00",
  matched_space: null,
  counts: { highlights: 2, learning: 5, feynman: 1, attempts: 0, errors: 0 },
  highlights: [
    { id: "h1", text: "导数是变化率", chapter: "第一章", annotation: "重点", color: "yellow" },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
});

describe("v4.7.0 未归属学习数据面板", () => {
  it("没有数据或接口失败时不显示", async () => {
    vi.mocked(contentApi.listDetachedSpaces).mockResolvedValue([]);
    const empty = mount(DetachedDataPanel, { props: { spaces: SPACES } });
    await flushPromises();
    expect(empty.find('[data-test="detached-panel"]').exists()).toBe(false);

    vi.mocked(contentApi.listDetachedSpaces).mockRejectedValue(new Error("boom"));
    const failed = mount(DetachedDataPanel, { props: { spaces: SPACES } });
    await flushPromises();
    expect(failed.find('[data-test="detached-panel"]').exists()).toBe(false);
  });

  it("列出已删库、数量和划线；我的笔记不在可选库里", async () => {
    vi.mocked(contentApi.listDetachedSpaces).mockResolvedValue([ITEM]);
    const wrapper = mount(DetachedDataPanel, { props: { spaces: SPACES } });
    await flushPromises();
    const text = wrapper.find('[data-test="detached-item"]').text();
    expect(text).toContain("高数（旧版）");
    expect(text).toContain("2 条划线");
    expect(text).toContain("5 条学习记录");
    expect(text).toContain("导数是变化率");
    expect(text).toContain("批注：重点");
    const options = wrapper.findAll('[data-test="detached-target"] option').map((o) => o.text());
    expect(options).toContain("高数（新版）");
    expect(options).not.toContain("我的笔记");
    expect(wrapper.find('[data-test="detached-assign"]').attributes("disabled")).toBeDefined();
  });

  it("手动指定：调接口、提示结果、刷新列表并通知父组件", async () => {
    vi.mocked(contentApi.listDetachedSpaces).mockResolvedValueOnce([ITEM]).mockResolvedValueOnce([
      { ...ITEM, counts: { ...ITEM.counts, learning: 0, feynman: 0 } },
    ]);
    vi.mocked(contentApi.assignDetachedSpace).mockResolvedValue({
      detached_id: "d1",
      name: "高数（旧版）",
      space_id: "s1",
      claimed: true,
      highlights: 0,
      highlights_mismatch: 0,
      learning: 5,
      feynman: 1,
      attempts: 0,
      errors: 0,
      problems_moved: 0,
      nodes_matched: {},
    });
    const wrapper = mount(DetachedDataPanel, { props: { spaces: SPACES } });
    await flushPromises();
    await wrapper.find('[data-test="detached-target"]').setValue("s1");
    await wrapper.find('[data-test="detached-assign"]').trigger("click");
    await flushPromises();
    expect(contentApi.assignDetachedSpace).toHaveBeenCalledWith("d1", "s1");
    expect(wrapper.find('[data-test="detached-msg"]').text()).toContain("5 条学习记录");
    expect(wrapper.find('[data-test="detached-msg"]').text()).toContain("高数（新版）");
    expect(contentApi.listDetachedSpaces).toHaveBeenCalledTimes(2);
    expect(wrapper.emitted("assigned")).toHaveLength(1);
  });

  it("指定失败显示原因", async () => {
    vi.mocked(contentApi.listDetachedSpaces).mockResolvedValue([ITEM]);
    vi.mocked(contentApi.assignDetachedSpace).mockRejectedValue(new Error("知识库不存在或无权访问"));
    const wrapper = mount(DetachedDataPanel, { props: { spaces: SPACES } });
    await flushPromises();
    await wrapper.find('[data-test="detached-target"]').setValue("s1");
    await wrapper.find('[data-test="detached-assign"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="detached-error"]').exists()).toBe(true);
    expect(wrapper.emitted("assigned")).toBeUndefined();
  });
});
