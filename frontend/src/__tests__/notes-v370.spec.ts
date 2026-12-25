import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  createFolder: vi.fn(async () => ({ id: "n" })),
  updateFolder: vi.fn(async () => ({})),
  deleteFolder: vi.fn(async () => ({})),
  moveNote: vi.fn(async () => ({})),
}));
vi.mock("@/api/notes", () => api);

import NoteShelf from "@/components/notes/NoteShelf.vue";
import { countIn, pathOf, places } from "@/utils/noteFolders";
import { formulaAt, formulaMarkdown } from "@/utils/noteFormula";

const folders = [
  { id: "a", name: "高数", parent_id: null },
  { id: "b", name: "极限", parent_id: "a" },
  { id: "c", name: "英语", parent_id: null },
];
const row = (id: string, folder_id: string | null) => ({
  id, title: `笔记${id}`, folder_id, excerpt: "", word_count: 0, backlink_count: 0, updated_at: null,
});
const notes = [row("1", null), row("2", "a"), row("3", "b")];

describe("公式放进笔记", () => {
  it("找到光标所在的公式；代码里和公式外面的不算", () => {
    const body = "设 $x^2$ 和\n$$\n\\frac{1}{2}\n$$\n`$a$`";
    expect(formulaAt(body, 4)).toEqual({ from: 2, to: 7, tex: "x^2", block: false });
    expect(formulaAt(body, 14)).toMatchObject({ tex: "\\frac{1}{2}", block: true });
    expect(formulaAt(body, 2)).toBeNull();
    expect(formulaAt(body, 7)).toBeNull();
    expect(formulaAt(body, body.length - 2)).toBeNull();
  });
  it("文字中间与单独一行；多个式子各成一个；空行只补缺的", () => {
    expect(formulaMarkdown("x^2", false)).toBe("$x^2$");
    expect(formulaMarkdown("a=1\nb=2", false)).toBe("$a=1$ $b=2$");
    expect(formulaMarkdown("x", true, "设", "则")).toBe("\n\n$$\nx\n$$\n\n");
    expect(formulaMarkdown("x", true, "设\n\n", "\n\n则")).toBe("$$\nx\n$$");
    expect(formulaMarkdown("a=1\nb=2", true, "", "\n\n")).toBe("$$\na=1\n$$\n\n$$\nb=2\n$$");
  });
});

describe("笔记夹", () => {
  beforeEach(() => vi.clearAllMocks());
  const show = (folderId: string | null) =>
    mount(NoteShelf, { props: { folders, notes, folderId, loading: false } });

  it("层级、篇数、可移动的位置", () => {
    expect(pathOf(folders, "b")).toBe("我的笔记 / 高数 / 极限");
    expect(countIn(folders, notes, "a")).toBe(2);
    expect(places(folders, "a").map((p) => p.id)).toEqual([null, "c"]);
  });
  it("只列当前这一层；新建文件夹建在当前位置", async () => {
    const root = show(null);
    expect(root.findAll("[data-test='folder-item']")).toHaveLength(2);
    expect(root.findAll("[data-test='note-item']")).toHaveLength(1);
    expect(root.find("[data-test='folder-delete']").exists()).toBe(false);

    const inside = show("a");
    expect(inside.findAll("[data-test='folder-item']")).toHaveLength(1);
    await inside.find("[data-test='folder-new']").trigger("click");
    await inside.find("[data-test='folder-name']").setValue("导数");
    await inside.find("form").trigger("submit");
    await flushPromises();
    expect(api.createFolder).toHaveBeenCalledWith("导数", "a");
    expect(inside.emitted("changed")).toHaveLength(1);
  });
  it("移动笔记；删除文件夹先确认，之后回到上一级", async () => {
    const wrapper = show("b");
    await wrapper.find("[data-test='note-item-move']").trigger("click");
    await wrapper.find("[data-test='note-move-to']").setValue("c");
    await wrapper.find("[data-test='note-move-form']").trigger("submit");
    await flushPromises();
    expect(api.moveNote).toHaveBeenCalledWith("3", "c");

    await wrapper.find("[data-test='folder-delete']").trigger("click");
    expect(api.deleteFolder).not.toHaveBeenCalled();
    await wrapper.find("[data-test='folder-delete-ok']").trigger("click");
    await flushPromises();
    expect(api.deleteFolder).toHaveBeenCalledWith("b");
    expect(wrapper.emitted("enter")).toEqual([["a"]]);
  });
});
