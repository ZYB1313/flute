/**
 * H3: a wikilink whose target lives in ANOTHER space renders as PLAIN TEXT.
 *
 * The master prompt's H3 has two halves, and only the first was delivered in the
 * backend pass:
 *
 *   「跨 space wikilink：解析阶段遇到指向其他 space 的链接，拒绝建链、**存为纯文本**」
 *
 * "拒绝建链" is enforced server-side (`parse_pipeline` writes no `links` row and
 * records the refused title in `node_contents.cross_space_links`). But without
 * the rendering half, the reader sees the WRONG thing: `MarkdownRenderer` resolves
 * titles against `store.flatNodes`, which holds only the CURRENT book, so a
 * cross-space title fails to resolve and gets `wikilink--dead` -- a struck-through,
 * `cursor: not-allowed` anchor. That is the styling for "this document does not
 * exist", and it invites the reader (or the operator) to go create it, when it
 * already exists in another book.
 *
 * These tests pin the distinction:
 *
 *   * title in `cross_space_links`  -> plain text, no anchor, no dead-link class;
 *   * title matching nothing at all -> still a dead link (that report is useful);
 *   * title resolvable in this book -> still a working link.
 *
 * The middle case is the positive control that keeps the first from passing by
 * breaking every link, and the third keeps it from passing by breaking none.
 */

import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import MarkdownRenderer from "@/components/doc/MarkdownRenderer.vue";
import { clearRenderCache } from "@/composables/useMarkdown";
import { useReaderStore } from "@/stores/reader";
import type { NodeOut } from "@/api/types";

/** The reader store only needs flatNodes for title resolution. */
function nodeOut(id: string, title: string): NodeOut {
  return {
    id,
    space_id: "space-a",
    parent_id: null,
    path: `${title}.md`,
    title,
    kind: "md",
    published_status: "published",
    visible_scope: "all",
    sort_order: 0,
    is_starred: false,
    backlink_count: 0,
    updated_at: null,
    properties: {},
  } as NodeOut;
}

const pushSpy = vi.fn();
vi.mock("vue-router", () => ({
  useRouter: () => ({ push: pushSpy }),
}));

describe("H3 — 跨 space 双链渲染为纯文本", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    clearRenderCache();
    pushSpy.mockClear();
    // Only book A's own document is resolvable; 「动量」 lives in book B.
    const store = useReaderStore();
    store.flatNodes = [nodeOut("node-a", "极限")];
    // The click handler needs a current slug to build the target route, so the
    // same-book navigation control cannot fire without it. Setting it here keeps
    // that control honest: a missing slug would make "no navigation" pass for the
    // wrong reason.
    store.currentSpaceSlug = "book-a";
  });

  it("a cross-space title renders as plain text, not a dead link", async () => {
    const wrapper = mount(MarkdownRenderer, {
      props: {
        body: "参见 [[动量]]。",
        sha256: "h3-cross-space",
        crossSpaceLinks: ["动量"],
      },
    });
    await nextTick();
    await nextTick();

    const anchors = wrapper.findAll("a[data-wikilink]");
    const crossAnchor = anchors.filter((a) => a.attributes("data-wikilink") === "动量");
    expect(crossAnchor.length).toBe(0);

    // The literal title must still be readable -- H3 says plain TEXT, not removed.
    expect(wrapper.text()).toContain("动量");
    // And it must carry the plain-text marker rather than the dead-link styling.
    const plain = wrapper.findAll(".wikilink-plain");
    expect(plain.length).toBe(1);
    expect(plain[0].text()).toBe("动量");
    expect(wrapper.find("a.wikilink--dead").exists()).toBe(false);
  });

  it("a title matching nothing anywhere is STILL a dead link (positive control)", async () => {
    const wrapper = mount(MarkdownRenderer, {
      props: {
        body: "参见 [[不存在的文档]]。",
        sha256: "h3-truly-missing",
        crossSpaceLinks: ["动量"],
      },
    });
    await nextTick();
    await nextTick();

    const dead = wrapper.findAll("a.wikilink--dead");
    expect(dead.length).toBe(1);
    expect(dead[0].attributes("data-wikilink")).toBe("不存在的文档");
    // The broken-link affordance must survive: this one really is missing.
    expect(wrapper.findAll(".wikilink-plain").length).toBe(0);
  });

  it("an intra-book title is still a working link (positive control)", async () => {
    const wrapper = mount(MarkdownRenderer, {
      props: {
        body: "参见 [[极限]]。",
        sha256: "h3-same-book",
        crossSpaceLinks: ["动量"],
      },
    });
    await nextTick();
    await nextTick();

    const live = wrapper.findAll("a[data-wikilink]");
    expect(live.length).toBe(1);
    expect(live[0].attributes("data-wikilink")).toBe("极限");
    expect(live[0].classes()).not.toContain("wikilink--dead");
    expect(live[0].attributes("data-node-id")).toBe("node-a");
  });

  it("a cross-space title cannot be clicked into another book", async () => {
    const wrapper = mount(MarkdownRenderer, {
      props: {
        body: "参见 [[动量]] 与 [[极限]]。",
        sha256: "h3-click",
        crossSpaceLinks: ["动量"],
      },
    });
    await nextTick();
    await nextTick();

    await wrapper.find(".wikilink-plain").trigger("click");
    expect(pushSpy).not.toHaveBeenCalled();

    // Control: the same-book link DOES navigate, so the assertion above is about
    // the cross-space link and not about a broken click handler.
    await wrapper.find("a[data-wikilink]").trigger("click");
    expect(pushSpy).toHaveBeenCalledTimes(1);
  });

  it("omitting crossSpaceLinks leaves today's behaviour unchanged", async () => {
    const wrapper = mount(MarkdownRenderer, {
      props: { body: "参见 [[动量]]。", sha256: "h3-no-prop" },
    });
    await nextTick();
    await nextTick();

    // Without the field the component cannot know the title lives elsewhere, so
    // it falls back to the existing dead-link treatment. The prop is additive.
    expect(wrapper.findAll("a.wikilink--dead").length).toBe(1);
    expect(wrapper.findAll(".wikilink-plain").length).toBe(0);
  });
});
