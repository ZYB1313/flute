import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h } from "vue";

const api = vi.hoisted(() => ({ get: vi.fn(), save: vi.fn(), create: vi.fn() }));
vi.mock("@/api/notes", () => ({ getNote: api.get, saveNote: api.save, createNote: api.create }));

import { parseFrame } from "@/api/aiStream";
import { ApiError } from "@/api/client";
import type { NoteDetail } from "@/api/notes";
import { renderMarkdown } from "@/composables/useMarkdown";
import { useNoteEditor } from "@/composables/useNoteEditor";
import { findQuote } from "@/composables/useSourceJump";
import { addLink, insertAfter, moduleBlock } from "@/utils/noteText";

const ID = "11111111-2222-3333-4444-555555555555";
const target = { title: "极限", markup: "[[极限]]" };

describe("笔记文本操作", () => {
  it("插到选中内容所在段落之后，原文一字不动", () => {
    expect(insertAfter("甲段。\n\n乙段。", "甲段", "新的")).toBe("甲段。\n\n新的\n\n乙段。");
    expect(insertAfter("甲段。", "没有这句", "新的")).toBe("甲段。\n\n新的\n");
    expect(insertAfter("", "", "新的")).toBe("新的\n");
  });
  it("关联：正文提到就地变链接，公式、标题和代码里的不动", () => {
    expect(addLink("先学极限再学导数", target)).toBe("先学[[极限]]再学导数");
    expect(addLink("# 极限\n`极限` $极限$ 说极限", target)).toBe("# 极限\n`极限` $极限$ 说[[极限]]");
    expect(addLink("见 [[极限]]，极限", target)).toBe("见 [[极限]]，极限");
  });
  it("没提到就记进文末小节，再关联一篇接在后面", () => {
    const once = addLink("正文", target);
    expect(once).toBe("正文\n\n## 相关笔记\n\n- [[极限]]\n");
    expect(addLink(once, { title: "导数", markup: "[[导数]]" })).toBe("正文\n\n## 相关笔记\n\n- [[极限]]\n- [[导数]]\n");
  });
  it("互动模块渲染成占位；编号不合法的按普通代码显示", () => {
    expect(renderMarkdown(`前文\n\n${moduleBlock(ID, '斜率"演示')}`)).toContain(`data-note-module="${ID}"`);
    expect(renderMarkdown("```flute-module\n<img src=x onerror=1>\n```")).not.toContain("<img");
  });
});

describe("出处", () => {
  it("解析 sources 帧，坏数据丢掉", () => {
    const ok = { node_id: "n", title: "极限", quote: "…" };
    expect(parseFrame(`data: ${JSON.stringify({ type: "sources", items: [ok, { node_id: 1 }] })}`)).toEqual({ type: "sources", items: [ok] });
  });
  it("按摘录找到正文里的那一段；完全不像就不跳", () => {
    const root = document.createElement("div");
    root.innerHTML = "<p>导数是变化率。</p><ul><li>收敛数列必有界，但有界数列未必收敛</li></ul>";
    expect(findQuote(root, "…收敛数列**必有界**，但有界数列未必收敛…")?.tagName).toBe("LI");
    expect(findQuote(root, "量子色动力学的渐近自由")).toBeNull();
  });
});

describe("自动保存", () => {
  const base: NoteDetail = {
    id: "n1", slug: "notes-x", title: "旧", body: "旧文", body_sha256: "s1", updated_at: null, links: [], backlinks: [],
  };
  let editor: ReturnType<typeof useNoteEditor>;
  let wrapper: ReturnType<typeof mount>;
  beforeEach(async () => {
    vi.useFakeTimers();
    localStorage.clear();
    api.get.mockReset().mockResolvedValue(base);
    api.save.mockReset().mockImplementation((_id, title, body) => Promise.resolve({ ...base, title, body, body_sha256: "s2" }));
    api.create.mockReset().mockResolvedValue({ ...base, id: "n2" });
    wrapper = mount(defineComponent({ setup() { editor = useNoteEditor(() => undefined); return () => h("i"); } }));
    await editor.open("n1");
  });
  afterEach(() => { wrapper.unmount(); vi.useRealTimers(); });

  it("停笔后保存一次，带着基准版本，存好即清草稿", async () => {
    editor.body.value = "新";
    editor.body.value = "新文";
    expect(localStorage.getItem("kbsite.note.n1")).toContain("新文");
    await vi.advanceTimersByTimeAsync(1300);
    expect(api.save.mock.calls).toEqual([["n1", "旧", "新文", "s1"]]);
    expect(editor.status.value).toBe("saved");
    expect(localStorage.getItem("kbsite.note.n1")).toBeNull();
  });
  it("别处改过：停止自动保存，不覆盖；选那边的会另存自己的", async () => {
    api.save.mockRejectedValueOnce(new ApiError("改过了", 40900, null, 409));
    editor.body.value = "我的";
    await vi.advanceTimersByTimeAsync(1300);
    expect(editor.status.value).toBe("conflict");
    editor.body.value = "我的继续写";
    await vi.advanceTimersByTimeAsync(5000);
    expect(api.save).toHaveBeenCalledTimes(1);
    await editor.takeTheirs();
    expect(api.create).toHaveBeenCalledWith("旧（我的版本）", "我的继续写");
    expect(editor.body.value).toBe("旧文");
  });
  it("没存上就关掉，下次打开接着写", async () => {
    localStorage.setItem("kbsite.note.n1", JSON.stringify({ title: "旧", body: "没存上的", base: "s1" }));
    await editor.open("n1");
    expect(editor.body.value).toBe("没存上的");
    await vi.advanceTimersByTimeAsync(1300);
    expect(api.save).toHaveBeenCalledTimes(1);
  });
});
