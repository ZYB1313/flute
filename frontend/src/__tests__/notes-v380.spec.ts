import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  createFolder: vi.fn(), updateFolder: vi.fn(), deleteFolder: vi.fn(), moveNote: vi.fn(),
  searchNotes: vi.fn(),
  listTrash: vi.fn(),
  restoreNote: vi.fn(async () => ({})),
  purgeNote: vi.fn(async () => ({})),
  emptyTrash: vi.fn(async () => ({})),
  listNoteVersions: vi.fn(async () => [{ id: "v1", created_at: "2026-12-25T06:05:00Z" }]),
  getNoteVersion: vi.fn(async () => ({ id: "v1", created_at: "", body: "旧的内容", images: {} })),
}));
vi.mock("@/api/notes", () => api);
vi.mock("vue-router", () => ({ useRouter: () => ({ push: vi.fn() }) }));

import NoteHistory from "@/components/notes/NoteHistory.vue";
import NotePreview from "@/components/notes/NotePreview.vue";
import NoteShelf from "@/components/notes/NoteShelf.vue";
import NoteTrash from "@/components/notes/NoteTrash.vue";
import { imageMarkdown, imagesIn } from "@/utils/noteImage";

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

describe("图片", () => {
  it("只认图片文件，单独成段，空行只补缺的", () => {
    const files = [new File(["a"], "a.png", { type: "image/png" }), new File(["b"], "b.txt", { type: "text/plain" })];
    expect(imagesIn({ files } as unknown as DataTransfer).map((f) => f.name)).toEqual(["a.png"]);
    expect(imageMarkdown(["assets/x.png"])).toBe("![图片](assets/x.png)");
    expect(imageMarkdown(["a", "b"], "前", "后")).toBe("\n\n![图片](a)\n\n![图片](b)\n\n");
    expect(imageMarkdown(["a"], "前\n\n", "\n\n后")).toBe("![图片](a)");
  });
  it("预览换成签名地址，链接更新后跟着换；找不到的说明原因", async () => {
    const wrapper = mount(NotePreview, {
      props: { body: "![图](assets/x.png)\n\n![外](https://a.b/c.png)", titles: new Map(), images: { "assets/x.png": "/api/one" } },
    });
    await flushPromises();
    const [own, web] = wrapper.findAll("img");
    expect(own!.attributes("src")).toBe("/api/one");
    expect(web!.attributes("src")).toBe("https://a.b/c.png");
    await wrapper.setProps({ images: { "assets/x.png": "/api/two" } });
    await flushPromises();
    expect(wrapper.find("img").attributes("src")).toBe("/api/two");
    await wrapper.setProps({ images: {} });
    await flushPromises();
    expect(wrapper.find("img").attributes("src")).toBeUndefined();
    expect(wrapper.find("img").attributes("alt")).toBe("图片不存在");
  });
});

describe("回收站", () => {
  const gone = { id: "t1", title: "极限", excerpt: "", word_count: 3, deleted_at: "2026-12-24T01:00:00Z" };
  it("恢复一点就行；彻底删除和清空都要再确认一次", async () => {
    api.listTrash.mockResolvedValue([gone]);
    const wrapper = mount(NoteTrash);
    await flushPromises();
    await wrapper.find("[data-test='trash-purge']").trigger("click");
    await wrapper.find("[data-test='trash-empty']").trigger("click");
    expect(api.purgeNote).not.toHaveBeenCalled();
    expect(api.emptyTrash).not.toHaveBeenCalled();
    await wrapper.find("[data-test='trash-empty-ok']").trigger("click");
    await flushPromises();
    expect(api.emptyTrash).toHaveBeenCalledTimes(1);
    await wrapper.find("[data-test='trash-restore']").trigger("click");
    await flushPromises();
    expect(api.restoreNote).toHaveBeenCalledWith("t1");
    expect(wrapper.emitted("changed")).toHaveLength(2);
  });
});

describe("历史版本与查找", () => {
  it("先看内容，再恢复", async () => {
    const wrapper = mount(NoteHistory, { props: { noteId: "n", sha: "s", titles: new Map(), busy: false } });
    await flushPromises();
    expect(wrapper.find("[data-test='note-version-restore']").exists()).toBe(false);
    await wrapper.find("[data-test='note-version']").trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("旧的内容");
    await wrapper.find("[data-test='note-version-restore']").trigger("click");
    expect(wrapper.emitted("restore")).toEqual([["v1"]]);
  });
  it("正文深处的内容也能找到，并显示命中的那段；慢回来的旧结果不覆盖新的", async () => {
    vi.useFakeTimers();
    const notes = Array.from({ length: 6 }, (_, i) => ({
      id: `${i}`, title: `笔记${i}`, folder_id: null, excerpt: "", word_count: 0, backlink_count: 0, updated_at: null,
    }));
    let slow: (v: unknown) => void = () => undefined;
    api.searchNotes
      .mockReturnValueOnce(new Promise((r) => (slow = r)))
      .mockResolvedValueOnce([{ id: "3", title: "笔记3", snippet: "…夹逼准则…" }]);
    const wrapper = mount(NoteShelf, { props: { folders: [], notes, folderId: null, loading: false } });
    await wrapper.find("input[type='search']").setValue("夹");
    await vi.advanceTimersByTimeAsync(300);
    await wrapper.find("input[type='search']").setValue("夹逼");
    await vi.advanceTimersByTimeAsync(300);
    slow([{ id: "1", title: "笔记1", snippet: "旧" }]);
    await vi.advanceTimersByTimeAsync(1);
    const items = wrapper.findAll("[data-test='note-item']");
    expect(items).toHaveLength(1);
    expect(items[0]!.text()).toContain("夹逼准则");
    vi.useRealTimers();
  });
});
