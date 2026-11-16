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
    hydrateMath(root, pending);
    return;
  }

  mathObserver = new IntersectionObserver(
    (entries, observer) => {
      const due = entries.filter((e) => e.isIntersecting).map((e) => e.target);
      if (due.length === 0) return;
      hydrateMath(root, due);
      // 渲染完就取消观察，避免已完成的节点继续触发回调。
      due.forEach((node) => observer.unobserve(node));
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

function onClick(event: MouseEvent): void {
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
  if (pending.length > 0) hydrateMath(root, pending);
}

/** 把当前正文容器交给外部（高亮层用它注入 mark 与红点）。 */
function announceRendered(): void {
  if (container.value) emit("rendered", container.value);
}

onMounted(() => {
  container.value?.addEventListener("click", onClick);
  container.value?.addEventListener("toggle", onToggle, true);
  annotateWikilinks();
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
</style>
