/**
 * 1.2: notes show their in-book pictures in place.
 *
 * The importer now stores zip pictures as ASSET nodes; the renderer must turn
 * the three reference shapes into authenticated asset URLs:
 *   * standard markdown `![alt](relative.png)` — resolved against the document's
 *     directory (including `../`);
 *   * Obsidian embed `![[pic.png]]` — resolved against the book's asset list;
 *   * external `https://…` — left untouched (renders directly).
 * A reference that resolves to nothing is marked missing, not left as a broken
 * image. These tests mount the REAL renderer with a seeded reader store.
 */
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import MarkdownRenderer from "@/components/doc/MarkdownRenderer.vue";
import { clearRenderCache, renderMarkdown } from "@/composables/useMarkdown";
import { useReaderStore } from "@/stores/reader";
import type { NodeOut } from "@/api/types";

vi.mock("vue-router", () => ({
  useRouter: () => ({ push: vi.fn() }),
}));

function asset(id: string, path: string): NodeOut {
  return {
    id,
    space_id: "space-a",
    parent_id: null,
    path,
    title: path.split("/").pop() ?? path,
    kind: "asset",
    published_status: "published",
    visible_scope: "all",
    sort_order: 0,
    is_starred: false,
    backlink_count: 0,
    updated_at: null,
    properties: {},
  } as NodeOut;
}

function md(id: string, path: string): NodeOut {
  return { ...asset(id, path), kind: "md" } as NodeOut;
}

const SLUG = "pic-book";

beforeEach(() => {
  setActivePinia(createPinia());
  clearRenderCache();
  const store = useReaderStore();
  store.currentSpaceSlug = SLUG;
  store.flatNodes = [
    md("n1", "书/01-章/笔记.md"),
    asset("a1", "书/01-章/pic.png"),
    asset("a2", "书/shared/deep.jpg"),
    asset("a3", "书/01-章/sub/inner.webp"),
  ];
});

async function mountRenderer(body: string, docPath: string | null) {
  const wrapper = mount(MarkdownRenderer, {
    props: { body, sha256: `img-${Math.random()}`, docPath },
  });
  await nextTick();
  await nextTick();
  await new Promise((r) => setTimeout(r, 20));
  return wrapper;
}

describe("笔记图片原位展示（1.2）", () => {
  it("标准相对路径图片按文档目录解析为鉴权地址", async () => {
    const wrapper = await mountRenderer(
      "看图：![示意图](pic.png)",
      "书/01-章/笔记.md",
    );
    const img = wrapper.find("img:not([data-embed])");
    expect(img.exists()).toBe(true);
    expect(img.attributes("src")).toBe(
      `/api/v1/spaces/${SLUG}/asset?path=${encodeURIComponent("书/01-章/pic.png")}`,
    );
    expect(img.attributes("loading")).toBe("lazy");
    expect(img.classes()).not.toContain("md-img--missing");
    wrapper.unmount();
  });

  it("上级目录相对路径（../）正确归一化", async () => {
    const wrapper = await mountRenderer(
      "![跨目录](../shared/deep.jpg)",
      "书/01-章/笔记.md",
    );
    const img = wrapper.find("img:not([data-embed])");
    expect(img.attributes("src")).toBe(
      `/api/v1/spaces/${SLUG}/asset?path=${encodeURIComponent("书/shared/deep.jpg")}`,
    );
    wrapper.unmount();
  });

  it("![[图片]] 嵌入按资产清单解析", async () => {
    const wrapper = await mountRenderer("嵌入：![[pic.png]]", "书/01-章/笔记.md");
    const img = wrapper.find("img[data-embed]");
    expect(img.exists()).toBe(true);
    expect(img.attributes("src")).toBe(
      `/api/v1/spaces/${SLUG}/asset?path=${encodeURIComponent("书/01-章/pic.png")}`,
    );
    // 嵌入语法不得把感叹号漏成正文。
    expect(wrapper.text()).not.toContain("![[");
    wrapper.unmount();
  });

  it("嵌入带别名/尺寸后缀仍按文件部分解析", async () => {
    const wrapper = await mountRenderer("![[inner.webp|300]]", "书/01-章/笔记.md");
    const img = wrapper.find("img[data-embed]");
    expect(img.attributes("src")).toBe(
      `/api/v1/spaces/${SLUG}/asset?path=${encodeURIComponent("书/01-章/sub/inner.webp")}`,
    );
    wrapper.unmount();
  });

  it("外链图片保持直渲不改写", async () => {
    const wrapper = await mountRenderer(
      "![外部](https://cdn.example.com/x.jpg)",
      "书/01-章/笔记.md",
    );
    const img = wrapper.find("img:not([data-embed])");
    expect(img.attributes("src")).toBe("https://cdn.example.com/x.jpg");
    wrapper.unmount();
  });

  it("解析不到的图片标记缺失而非破图", async () => {
    const wrapper = await mountRenderer("![不存在](ghost.png)", "书/01-章/笔记.md");
    const img = wrapper.find("img:not([data-embed])");
    expect(img.classes()).toContain("md-img--missing");
    expect(img.attributes("src")).toBeUndefined();
    expect(img.attributes("alt")).toContain("ghost.png");
    wrapper.unmount();
  });

  it("嵌入语法渲染为 img 占位且净化后保留 data-embed", () => {
    const html = renderMarkdown("![[pic.png]]", "embed-shape");
    expect(html).toContain("data-embed=\"pic.png\"");
    expect(html).toContain("<img");
    expect(html).not.toContain("![[");
  });

  it("资产带签名 URL 时优先用它（img 无头可加载，1.2 修复）", async () => {
    const store = useReaderStore();
    const signed = `/api/v1/spaces/${SLUG}/asset?path=${encodeURIComponent("书/01-章/pic.png")}&key=space-a%2F书%2F01-章%2Fpic.png&e=9999999999&u=uid&n=img&s=SIG`;
    store.flatNodes = [
      md("n1", "书/01-章/笔记.md"),
      { ...asset("a1", "书/01-章/pic.png"), asset_url: signed } as NodeOut,
    ];
    const wrapper = await mountRenderer("![图](pic.png)", "书/01-章/笔记.md");
    const img = wrapper.find("img:not([data-embed])");
    expect(img.attributes("src")).toBe(signed);
    wrapper.unmount();
  });

  it("嵌入同样优先用签名 URL", async () => {
    const store = useReaderStore();
    const signed = `/api/v1/spaces/${SLUG}/asset?path=x&e=9999999999&u=uid&n=img&s=SIG2`;
    store.flatNodes = [
      md("n1", "书/01-章/笔记.md"),
      { ...asset("a1", "书/01-章/pic.png"), asset_url: signed } as NodeOut,
    ];
    const wrapper = await mountRenderer("![[pic.png]]", "书/01-章/笔记.md");
    const img = wrapper.find("img[data-embed]");
    expect(img.attributes("src")).toBe(signed);
    wrapper.unmount();
  });
});
