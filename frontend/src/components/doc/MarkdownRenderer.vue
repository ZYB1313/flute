<script setup lang="ts">
/**
 * Renders a document body and resolves its `[[wikilinks]]` (B2/B4).
 *
 * The HTML here has already been sanitised by `renderMarkdown` (DOMPurify), so
 * `v-html` is safe on it -- this component adds NO new untrusted markup. Its one
 * job beyond display is wikilink resolution: a `[[title]]` was emitted as an
 * anchor with `data-wikilink` and no real target, because only the reader store
 * knows whether that title maps to a document the user may see.
 *
 * Clicking is handled with a delegated listener on the container rather than a
 * per-anchor handler: the body can contain hundreds of links, and delegation
 * means one listener regardless. A resolvable title navigates; an unresolvable
 * one is a no-op (the styling already marks it as a dead link, decision Q1).
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

import { hydrateMath, renderMarkdown } from "@/composables/useMarkdown";
import { useNoteModules } from "@/composables/useNoteModules";
import { useReaderStore } from "@/stores/reader";

const props = defineProps<{
  /** Markdown source. */
  body: string;
  /** Server digest, used as the render-cache key (G9). */
  sha256?: string | null;
  /** True when the stored body was truncated at the size ceiling (G3). */
  truncated?: boolean;
  /**
   * Wikilink titles H3 refused because they resolve in another space.
   *
   * Rendered as plain text rather than dead links. Optional: absent means the
   * server reported nothing refused, and every link keeps its existing treatment.
   */
  crossSpaceLinks?: string[];
  /**
   * The document's vault-relative path (1.2). Relative image references are
   * resolved against its directory; without it only vault-root-relative and
   * filename-suffix matches are possible.
   */
  docPath?: string | null;
}>();

const emit = defineEmits<{
  /**
   * 正文 DOM 已就绪（首次挂载与每次换文档后各触发一次）。
   *
   * 高亮层（I1）必须等这个信号才能注入：`v-html` 的内容在 `watch` 的
   * post flush 之后才真正落到 DOM 上，提前注入会打到一个空容器上，
   * 表现为「刷新后画线不显示」——正是门禁一要抓的现象。
   */
  (e: "rendered", root: HTMLElement): void;
  /**
   * 懒公式水合换入真公式后触发（v1.7 需求2）。
   *
   * 占位无文本，高亮层首注入时跨公式锚点只能按占位口径回找；水合把占位
   * replaceWith 成真公式后必须通知高亮层重画，否则公式永远不被 mark 覆盖。
   */
  (e: "math-hydrated", root: HTMLElement): void;
}>();

const store = useReaderStore();
const router = useRouter();
const container = ref<HTMLElement | null>(null);

/**
 * 超过这个字符数就启用公式懒渲染。
 *
 * 阈值来自实测而不是拍脑袋：生产正文上限 200KB 的教材含 4,155 处公式，
 * 全量渲染要 10 秒 + 7 秒 DOM 解析、17 万节点，首屏白屏十几秒。
 * 而普通笔记（几 KB、几十处公式）全量渲染只要几十毫秒，懒渲染反而会让
 * 公式晚一帧出现、得不偿失。20,000 字符处两者代价交叉。
 */
const LAZY_MATH_THRESHOLD = 20_000;

const lazyMath = computed(() => (props.body?.length ?? 0) > LAZY_MATH_THRESHOLD);

const html = computed(() =>
  renderMarkdown(props.body, props.sha256, { lazyMath: lazyMath.value }),
);

/** 视口观察器：占位滚动到接近视口时才渲染公式。 */
let mathObserver: IntersectionObserver | null = null;

/**
 * 为当前 DOM 里的公式占位挂上视口观察。
 *
 * rootMargin 取一屏半：读者滚到公式跟前时它已经渲染好，看不到骨架闪现。
 * 不支持 IntersectionObserver 的环境（老浏览器、部分测试环境）直接全量补齐，
 * 保证公式**一定会出现** —— 懒渲染是优化，不能变成内容丢失的理由。
 */
function observeMath(): void {
  const root = container.value;
  if (!root || !lazyMath.value) return;

  mathObserver?.disconnect();
  mathObserver = null;

  const pending = Array.from(root.querySelectorAll(".math-pending"));
  if (pending.length === 0) return;

  if (typeof IntersectionObserver !== "function") {
    if (hydrateMath(root, pending) > 0) emit("math-hydrated", root);
    return;
  }

  mathObserver = new IntersectionObserver(
    (entries, observer) => {
      const due = entries.filter((e) => e.isIntersecting).map((e) => e.target);
      if (due.length === 0) return;
      const done = hydrateMath(root, due);
      // 渲染完就取消观察，避免已完成的节点继续触发回调。
      due.forEach((node) => observer.unobserve(node));
      if (done > 0) emit("math-hydrated", root);
    },
    { root: null, rootMargin: "150% 0px" },
  );
  pending.forEach((node) => mathObserver?.observe(node));
}

/**
 * Lower-cased title -> node id, for the visible flat list only.
 *
 * Titles are matched case-insensitively because a wikilink is written by hand
 * in prose and casing drift is normal. Scoped to `store.flatNodes`, which the
 * server already filtered by F2, so a link to a hidden document simply fails to
 * resolve rather than navigating somewhere forbidden.
 */
const titleToId = computed<Map<string, string>>(() => {
  const map = new Map<string, string>();
  for (const n of store.flatNodes) {
    if (n.kind === "folder") continue;
    map.set(n.title.trim().toLowerCase(), n.id);
  }
  return map;
});

function resolveWikilink(label: string): string | undefined {
  return titleToId.value.get(label.trim().toLowerCase());
}

/**
 * Lower-cased titles H3 refused because they live in another space.
 *
 * Lower-cased to match `titleToId`, since a wikilink is written by hand and
 * casing drift is normal. Empty when the server sent nothing, which keeps the
 * component's behaviour exactly as before for every other document.
 */
const crossSpaceTitles = computed<Set<string>>(
  () => new Set((props.crossSpaceLinks ?? []).map((t) => t.trim().toLowerCase())),
);

/**
 * Mark each wikilink anchor as resolved, dead, or PLAIN TEXT (H3).
 *
 * Runs after every render and after the tree changes, because the same link can
 * become resolvable when its target is loaded.
 *
 * The three outcomes are genuinely different and must not collapse into two:
 *
 *   * resolvable in this book -> a working link;
 *   * refused by H3 (exists in ANOTHER book) -> plain text, no anchor at all;
 *   * matches nothing anywhere -> a dead link, which is useful: it tells the
 *     operator what to create.
 *
 * Before this branch, the middle case fell into the third: `titleToId` only holds
 * the current book, so a cross-space title failed to resolve and got the
 * struck-through `cursor: not-allowed` treatment. That styling says "this document
 * does not exist" when it does exist elsewhere -- inviting a duplicate in the
 * wrong library, which is the contamination H3 exists to prevent.
 *
 * The anchor is REPLACED rather than restyled so the text stops being a link in
 * every sense: no `href`, no `data-wikilink`, nothing for the delegated click
 * handler to match, and nothing for a keyboard user to tab to. H3 says 存为纯文本,
 * and a link that merely looks inert is not plain text.
 */
function annotateWikilinks(): void {
  const root = container.value;
  if (!root) return;
  root.querySelectorAll<HTMLAnchorElement>("a[data-wikilink]").forEach((a) => {
    const label = a.getAttribute("data-wikilink") ?? "";
    const key = label.trim().toLowerCase();

    if (crossSpaceTitles.value.has(key)) {
      const span = document.createElement("span");
      span.className = "wikilink-plain";
      // textContent, not innerHTML: the label came from document source, so it
      // must never be re-parsed as markup. DOMPurify already sanitised the body,
      // and this keeps that guarantee intact for the node we create ourselves.
      span.textContent = label;
      span.setAttribute("title", `「${label}」属于其他知识库，不在本书内`);
      a.replaceWith(span);
      return;
    }

    const target = resolveWikilink(label);
    a.classList.toggle("wikilink--dead", !target);
    if (target) {
      a.setAttribute("data-node-id", target);
      a.setAttribute("title", `打开「${label}」`);
    } else {
      a.removeAttribute("data-node-id");
      a.setAttribute("title", `「${label}」尚无对应文档`);
    }
  });
}

// ---------------------------------------------------------------------------
// 1.2: in-book pictures
// ---------------------------------------------------------------------------

/** Asset nodes of the current book, indexed for embed resolution. */
const assets = computed(() => store.flatNodes.filter((n) => n.kind === "asset"));

/**
 * Normalise a vault path: collapse `.` / `..` segments, drop leading slashes.
 *
 * Args:
 *   path: a slash-separated path, possibly relative with `..`.
 *
 * Returns:
 *   string: the normalised path, or "" when it escapes the vault root.
 */
function normalisePath(path: string): string {
  const out: string[] = [];
  for (const seg of path.split("/")) {
    if (!seg || seg === ".") continue;
    if (seg === "..") {
      if (out.length === 0) return "";
      out.pop();
      continue;
    }
    out.push(seg);
  }
  return out.join("/");
}

/**
 * Build the loadable URL for a resolved vault path.
 *
 * 1.2: an `<img>` cannot send an Authorization header, so the session-only asset
 * endpoint would 401 and the picture would never load. The tree endpoint now
 * hands every asset a reusable signed URL (`asset_url`); prefer it. The unsigned
 * path is kept only as a fallback for an older server that did not sign — it will
 * 401 in a browser, but tests and API clients with a header still resolve it.
 */
function assetUrl(path: string): string {
  const asset = assets.value.find((a) => a.path === path);
  if (asset?.asset_url) return asset.asset_url;
  const slug = store.currentSpaceSlug;
  if (!slug) return "";
  return `/api/v1/spaces/${encodeURIComponent(slug)}/asset?path=${encodeURIComponent(path)}`;
}

/**
 * Resolve a relative image reference against the document's directory.
 *
 * Args:
 *   src: the raw src attribute (already URL-decoded by the DOM).
 *
 * Returns:
 *   string | null: the vault path when it matches a visible asset, else null.
 */
function resolveRelativeImage(src: string): string | null {
  const baseDir = (props.docPath ?? "").split("/").slice(0, -1).join("/");
  const joined = normalisePath(baseDir ? `${baseDir}/${src}` : src);
  if (!joined) return null;
  const exact = assets.value.find((a) => a.path === joined);
  if (exact) return exact.path;
  // Obsidian-style shortest-path match: a bare filename may omit directories.
  const bySuffix = assets.value.filter(
    (a) => a.path === joined || a.path.endsWith(`/${joined}`),
  );
  if (bySuffix.length === 1) return bySuffix[0].path;
  return null;
}

/**
 * Resolve a `![[target]]` embed against the asset list.
 *
 * Mirrors the server's link resolution order: exact path, path suffix, then
 * filename (with or without extension). Ambiguous matches resolve to nothing
 * rather than guessing.
 *
 * Args:
 *   target: the embed target as written.
 *
 * Returns:
 *   string | null: the asset's vault path, or null.
 */
function resolveEmbed(target: string): string | null {
  const clean = target.trim().replace(/^\/+/, "");
  if (!clean) return null;
  const list = assets.value;
  const exact = list.find((a) => a.path === clean);
  if (exact) return exact.path;
  const suffix = list.filter((a) => a.path.endsWith(`/${clean}`));
  if (suffix.length === 1) return suffix[0].path;
  const leaf = clean.split("/").pop() ?? clean;
  const byName = list.filter((a) => {
    const name = a.path.split("/").pop() ?? "";
    return name === leaf || name.replace(/\.[^.]+$/, "") === leaf.replace(/\.[^.]+$/, "");
  });
  if (byName.length === 1) return byName[0].path;
  return null;
}

/**
 * Fill in real picture URLs after every render.
 *
 * Two kinds, same division of labour as wikilinks: the sanitised HTML carries
 * references, and only this component knows the book's visible asset list.
 * External (http/https/data) images are left untouched — they render directly.
 * A reference that resolves to nothing is marked missing so the reader sees a
 * labelled gap instead of a broken-image icon with no explanation.
 */
function annotateImages(): void {
  const root = container.value;
  if (!root) return;

  root.querySelectorAll<HTMLImageElement>("img[data-embed]").forEach((img) => {
    const target = img.getAttribute("data-embed") ?? "";
    const resolved = resolveEmbed(target);
    if (resolved) {
      img.src = assetUrl(resolved);
      img.classList.remove("md-img--missing");
      img.setAttribute("title", target);
    } else {
      img.classList.add("md-img--missing");
      img.setAttribute("alt", `图片缺失：${target}`);
      img.removeAttribute("src");
    }
  });

  root.querySelectorAll<HTMLImageElement>("img:not([data-embed])").forEach((img) => {
    const raw = img.getAttribute("src") ?? "";
    if (!raw) return;
    if (/^(https?:|data:|blob:)/i.test(raw)) return;
    // Already rewritten by a previous pass: leave it alone.
    if (raw.startsWith("/api/v1/spaces/")) return;
    const decoded = decodeURIComponent(raw);
    const resolved = resolveRelativeImage(decoded);
    if (resolved) {
      img.src = assetUrl(resolved);
      img.classList.remove("md-img--missing");
    } else {
      img.classList.add("md-img--missing");
      img.setAttribute("alt", `图片缺失：${decoded}`);
      img.removeAttribute("src");
    }
  });
}

function onClick(event: MouseEvent): void {
  // 笔记里指向其他书的站内链接：走路由，不整页刷新。
  const inner = (event.target as HTMLElement | null)?.closest?.("a[href^='/s/']");
  if (inner && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
    event.preventDefault();
    void router.push(inner.getAttribute("href")!);
    return;
  }
  const anchor = (event.target as HTMLElement | null)?.closest?.(
    "a[data-wikilink]",
  ) as HTMLAnchorElement | null;
  if (!anchor) return;
  // We manage wikilink navigation ourselves; suppress the default `href="#"`.
  event.preventDefault();
  const nodeId = anchor.getAttribute("data-node-id");
  if (!nodeId || !store.currentSpaceSlug) return;
  void router.push({
    name: "doc",
    params: { slug: store.currentSpaceSlug, nodeId },
  });
}

/**
 * 折叠框展开时补渲染其中的公式。
 *
 * 折叠状态下 details 内容的几何尺寸为零，IntersectionObserver 不会判定它进入
 * 视口，公式会一直停在骨架态。所以展开事件必须主动补一次 —— 这正是 F3
 * 「答案框展开即显示」的要求，不能等读者再滚一下。
 *
 * 用捕获阶段监听：toggle 事件不冒泡。
 */
function onToggle(event: Event): void {
  const details = event.target as HTMLDetailsElement | null;
  if (!details || details.tagName !== "DETAILS" || !details.open) return;
  const root = container.value;
  if (!root) return;
  const pending = Array.from(details.querySelectorAll(".math-pending"));
  if (pending.length > 0 && hydrateMath(root, pending) > 0) emit("math-hydrated", root);
}

const modules = useNoteModules();

/** 把当前正文容器交给外部（高亮层用它注入 mark 与红点）。 */
function announceRendered(): void {
  modules.mount(container.value);
  if (container.value) emit("rendered", container.value);
}

onMounted(() => {
  container.value?.addEventListener("click", onClick);
  container.value?.addEventListener("toggle", onToggle, true);
  annotateWikilinks();
  annotateImages();
  observeMath();
  announceRendered();
});

// 只读暴露：外部拿到容器可以注入高亮，但改不了 props、也调不到内部渲染函数。
defineExpose({ proseEl: container });

onBeforeUnmount(() => {
  container.value?.removeEventListener("click", onClick);
  container.value?.removeEventListener("toggle", onToggle, true);
  mathObserver?.disconnect();
  mathObserver = null;
});

// Re-annotate whenever the rendered HTML or the resolvable-title set changes.
// `nextTick`-equivalent: the DOM must reflect the new `html` first.
watch(
  // `crossSpaceTitles` is watched too: the refused list arrives with the document
  // and can change when the reader opens a different one. Without it, a document
  // whose body digest is unchanged but whose refused list differs would keep the
  // previous annotation.
  [html, () => store.flatNodes, crossSpaceTitles],
  async () => {
    await Promise.resolve();
    requestAnimationFrame(() => {
      annotateWikilinks();
      annotateImages();
      // 换文档后 DOM 是新的，旧观察器盯的节点已被丢弃，必须重挂。
      observeMath();
      announceRendered();
    });
  },
  { flush: "post" },
);
</script>

<template>
  <div class="md-render">
    <p v-if="truncated" class="md-render__truncated">
      <span class="md-render__truncated-mark" aria-hidden="true">提示</span>
      文档过长，正文已在 {{ Math.round((body.length || 0) / 1024) }}KB 处截断显示，
      完整内容请在原知识库查看。
    </p>
    <!-- Sanitised by renderMarkdown() -> DOMPurify before it reaches here. -->
    <div ref="container" class="prose" v-html="html" />
  </div>
</template>

<style scoped>
.md-render__truncated {
  margin: 0 0 var(--sp-4);
  padding: var(--sp-3) var(--sp-4);
  font-size: var(--fs-sm);
  color: var(--c-warning);
  background: color-mix(in srgb, var(--c-warning) 10%, transparent);
  border: 1px solid color-mix(in srgb, var(--c-warning) 30%, transparent);
  border-radius: var(--r-md);
}

.md-render__truncated-mark {
  display: inline-block;
  margin-right: var(--sp-2);
  padding: 1px 6px;
  border-radius: var(--r-sm);
  background: color-mix(in srgb, var(--c-warning) 22%, transparent);
  font-size: var(--fs-xs);
  font-weight: 680;
  line-height: 1.5;
}

/* Prose typography lives in base.css under :where(.prose). Dead wikilinks get
   a muted, struck style so a reader can see at a glance which links go nowhere
   (decision Q1: dangling links are never given a placeholder node). */
.md-render :deep(a.wikilink--dead) {
  color: var(--c-text-faint);
  border-bottom-color: var(--c-border-strong);
  cursor: not-allowed;
}

/* H3: a title that exists in ANOTHER book is plain text, not a broken link.
   Deliberately inherits the surrounding prose colour and carries no underline,
   no pointer and no strikethrough -- it is ordinary prose that happens to have
   been written as a wikilink. The dead-link style above would say "this document
   is missing" when it exists elsewhere, which is the wrong message. */
.md-render :deep(span.wikilink-plain) {
  color: inherit;
  border-bottom: none;
  cursor: auto;
}

/* 1.2: in-book pictures. Real images keep the prose width cap (base.css);
   a reference that resolves to nothing becomes a labelled dashed box instead
   of a broken-image icon, so the reader knows WHICH picture is missing. */
.md-render :deep(img.md-embed),
.md-render :deep(.prose img) {
  border-radius: var(--r-sm);
}

.md-render :deep(img.md-img--missing) {
  display: inline-block;
  min-width: 160px;
  min-height: 48px;
  padding: var(--sp-2) var(--sp-3);
  border: 1px dashed var(--c-border-strong);
  border-radius: var(--r-sm);
  background: var(--c-bg-sunken);
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
}
</style>
