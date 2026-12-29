<script setup lang="ts">
/**
 * The document reader (B2/B4/B5/B7).
 *
 * Reads `nodeId` from the route and asks the store to open it. The store loads
 * body + backlinks + tags together and exposes them reactively, so this view is
 * mostly presentation plus two behaviours worth calling out:
 *
 * * **TOC is derived client-side from the rendered headings**, not from a
 *   server field. The body is the only source of truth for headings, and
 *   scrolling a heading into view is a pure DOM operation. Headings get stable
 *   ids from their text so a TOC click and a deep link resolve to the same
 *   anchor.
 * * **Prev/next follow the flat tree order** (B7). The server returns nodes in
 *   reading order, so "next document" means the next entry in that list, which
 *   matches how a reader thinks about a course rather than filesystem order.
 */
import { NSpin, useMessage } from "naive-ui";
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

import AiDock from "@/components/ai/AiDock.vue";
import AnnotationPopover from "@/components/doc/AnnotationPopover.vue";
import BottomSheet from "@/components/common/BottomSheet.vue";
import EmptyState from "@/components/common/EmptyState.vue";
import HighlightToolbar from "@/components/doc/HighlightToolbar.vue";
import MarkdownRenderer from "@/components/doc/MarkdownRenderer.vue";
import { applyHighlights, flashHighlight } from "@/composables/useHighlightLayer";
import { flashQuote, pendingQuote } from "@/composables/useSourceJump";
import { useViewport } from "@/composables/useViewport";
import { useAiStore } from "@/stores/ai";
import { useHighlightStore } from "@/stores/highlight";
import { useReaderStore } from "@/stores/reader";
import { starPop } from "@/utils/playfulMotion";
import { useUiStore } from "@/stores/ui";

const props = defineProps<{ slug: string; nodeId: string }>();

const store = useReaderStore();
const ai = useAiStore();
const router = useRouter();
const message = useMessage();
const { isCompact } = useViewport();
const ui = useUiStore();

/** 小屏目录抽屉是否打开（K5：窄屏正文独占全宽，目录收进抽屉）。 */
const tocOpen = ref(false);

/** v1.6 需求14：平板（901–1180px）右侧索引拉出面板是否打开。 */
const tocPanelOpen = ref(false);

const highlights = useHighlightStore();

/** 正文容器，由 MarkdownRenderer 渲染完成后交过来。 */
const proseRoot = ref<HTMLElement | null>(null);

/**
 * 本文档的画线（乐观项也在内，所以选中后立刻能看到高亮）。
 *
 * 按 node_id 过滤而不是直接用 store.items：画线栏可能装着别的文档的条目，
 * 全量注入会让每条都去走一遍全文匹配，长文档上那是几十倍的无谓开销。
 */
const docHighlights = computed(() =>
  highlights.items.filter((item) => item.node_id === props.nodeId),
);

/**
 * 把画线注入正文，并把回找结果上报（I2）。
 *
 * 前端是权威判定方：它手里是 KaTeX 渲染后的真实文本，服务端只有 Markdown
 * 近似投影。所以 mismatch 由这里判定并上报，服务端只负责存。
 */
function paintHighlights(): void {
  const root = proseRoot.value;
  if (!root) return;
  const items = docHighlights.value;
  if (items.length === 0) return;
  const results = applyHighlights(root, items);
  const report = [...results.entries()]
    .filter(([id]) => !id.startsWith("tmp-"))
    .map(([id, status]) => ({ id, status }));
  if (report.length > 0) void highlights.reportResolution(report);
}

/** 从 AI 回答的「出处笔记」进来时，定位到被引用的那一段；每次跳转只做一次。 */
let quoted = "";
function jumpToQuote(root: HTMLElement): void {
  const quote = pendingQuote();
  const key = `${props.nodeId}:${quote}`;
  if (!quote || key === quoted || doc.value?.id !== props.nodeId) return;
  quoted = key;
  // 等换篇时的「滚回顶部」先执行完。
  requestAnimationFrame(() => requestAnimationFrame(() => flashQuote(root, quote)));
}

/** MarkdownRenderer 报告 DOM 就绪：记住容器并注入高亮。 */
function onRendered(root: HTMLElement): void {
  proseRoot.value = root;
  paintHighlights();
  jumpToQuote(root);
}

/**
 * v1.7 需求2：懒公式水合换入真公式后重画高亮。
 *
 * 占位无文本，首注入时跨公式锚点按占位口径回找；水合后 DOM 变了，
 * 不重画公式就永远不被 mark 覆盖。rAF 去抖：一次滚动可能连发多帧水合。
 */
let repaintRaf = 0;
function onMathHydrated(): void {
  if (repaintRaf) return;
  repaintRaf = requestAnimationFrame(() => {
    repaintRaf = 0;
    paintHighlights();
  });
}

/** 点红点：滚动定位并闪烁 2 秒（I1）。 */
function onFocusHighlight(id: string): void {
  if (proseRoot.value) flashHighlight(proseRoot.value, id);
}

/** v1.7 需求3：批注药丸目标（null 表示关闭）。 */
const annotationTarget = ref<{
  id: string;
  rect: { top: number; left: number; bottom: number; right: number; width: number; height: number };
} | null>(null);

function onAnnotate(payload: { id: string; rect: DOMRect }): void {
  const r = payload.rect;
  annotationTarget.value = {
    id: payload.id,
    rect: { top: r.top, left: r.left, bottom: r.bottom, right: r.right, width: r.width, height: r.height },
  };
}

function onAnnotationSaved(): void {
  paintHighlights(); // 红点依赖 annotation，保存后刷新
  void highlights.loadCounts(props.slug);
}

// 批注药丸打开时点正文以外处关闭（浮层与工具条自身除外）。
function onDocumentMouseDownForPopover(event: MouseEvent): void {
  const target = event.target as HTMLElement | null;
  if (target?.closest?.("[data-test='annotation-popover'], [data-test='hl-toolbar']")) return;
  annotationTarget.value = null;
}

/** 新建画线后刷新条数徽标。 */
function onHighlightCreated(): void {
  void highlights.loadCounts(props.slug);
}

function onHighlightFailed(text: string): void {
  message.error(text);
}

// 条目变化（乐观新增、批注保存、状态翻转）都要重画。
// 用 length + id/status 拼出的签名而不是深比较：深比较会在每次批注输入时
// 触发一次全文重注入，长文档上直接卡住输入。
watch(
  () => docHighlights.value.map((i) => `${i.id}:${i.status}:${i.annotation ?? ""}`).join("|"),
  () => paintHighlights(),
);

// 换文档：先清掉上一本的画线，再拉本篇的。不清会把上一篇的高亮画到这一篇上。
watch(
  () => props.nodeId,
  async () => {
    highlights.reset();
    proseRoot.value = null;
    await highlights.load();
    void highlights.loadCounts(props.slug);
  },
  { immediate: true },
);

/** The ONE vertically scrolling region of this view: head + body together. */
const scrollerRef = ref<HTMLElement | null>(null);
const articleRef = ref<HTMLElement | null>(null);
const activeHeading = ref<string>("");

/**
 * The in-flow star button, observed to decide when the floating one appears.
 *
 * Watching the real button rather than a scroll offset is what keeps the
 * behaviour correct when the header height changes -- a long title wraps to two
 * lines, tags wrap to three rows, and any hard-coded "show after 200px" would
 * then fire either far too early or far too late.
 */
const starSentinel = ref<HTMLElement | null>(null);
/** True once the in-flow star has scrolled out of view above. */
const starFloating = ref(false);
let starObserver: IntersectionObserver | null = null;

interface TocItem {
  id: string;
  text: string;
  level: number;
}

const toc = ref<TocItem[]>([]);

const doc = computed(() => store.doc);
const isLoading = computed(() => store.docLoading);
const docTags = computed(() => store.docTags);
const backlinks = computed(() => store.backlinks);

/**
 * Breadcrumb path segments from the node's `path`.
 *
 * `数学分析/极限与连续.md` -> ["数学分析", "极限与连续"]. The filename loses
 * its extension; folders keep their names.
 */
const breadcrumb = computed<string[]>(() => {
  const path = doc.value?.path ?? "";
  if (!path) return [];
  return path
    .split("/")
    .map((seg, index, arr) =>
      index === arr.length - 1 ? seg.replace(/\.[^./\\]+$/, "") : seg,
    )
    .filter(Boolean);
});

/**
 * 当前章节，供 AI 坞站预填费曼与命题的章节参数（假设①）。
 *
 * v2.0：默认选中**打开费曼模式时正在读的那篇笔记**（文档自身标题），
 * 不再取面包屑倒数第二段——那会把「习题」父文件夹当成默认章节。
 * 标题取不到才退回父文件夹；有一个可用的默认值比空输入框好，且随时可改。
 */
const currentChapter = computed<string>(() => {
  if (doc.value?.title) return doc.value.title;
  const crumbs = breadcrumb.value;
  if (crumbs.length >= 2) return crumbs[crumbs.length - 2];
  return "";
});

/**
 * v2.0.0：把当前章节广播给阅读外壳里的 AI 胶囊（ReaderLayout 挂载，拿不到
 * 本视图的 props）。用窗口事件而非改 store——胶囊只需要一个预填提示，
 * 不值得为它引入跨视图共享状态。卸载时广播空串，避免旧章节串到下一篇。
 */
watch(
  currentChapter,
  (chapter) => {
    window.dispatchEvent(new CustomEvent("kbsite:doc-chapter", { detail: { chapter } }));
  },
  { immediate: true },
);

/**
 * v2.0.0：底部 AI 胶囊的气泡被点击时，广播展开事件到这里，由既有坞站
 * 打开完整面板（宽屏右栏 / 小屏底部抽屉）。胶囊不直接操作坞站内部状态，
 * 容器开合仍由 AiDock 自己负责（A10 的槽位释放语义不变）。
 */
const aiDockRef = ref<InstanceType<typeof AiDock> | null>(null);

function onCapsuleExpand(event: Event): void {
  const detail = (event as CustomEvent<{ tab?: string }>).detail;
  const tab = detail?.tab === "feynman" ? "feynman" : "chat";
  aiDockRef.value?.openTab(tab);
}

/** V4.3.0：划词「问 AI」——打开问答面板，带着选中的内容直接发问。 */
function onAskAi(payload: { text: string; question: string }): void {
  aiDockRef.value?.openTab("chat");
  const quote = payload.text.trim().slice(0, 1500).replace(/\n/g, "\n> ");
  ai.setInput(`> ${quote}\n\n${payload.question || "请结合上下文讲讲这段话是什么意思。"}`);
  void ai.send();
}

onMounted(() => {
  window.addEventListener("kbsite:capsule-open-panel", onCapsuleExpand);
});

onBeforeUnmount(() => {
  window.removeEventListener("kbsite:capsule-open-panel", onCapsuleExpand);
});

/** Documents in tree order, for prev/next (B7). */
const orderedDocs = computed(() =>
  store.flatNodes.filter((n) => n.kind !== "folder"),
);

const currentIndex = computed(() =>
  orderedDocs.value.findIndex((n) => n.id === props.nodeId),
);

const prevDoc = computed(() =>
  currentIndex.value > 0 ? orderedDocs.value[currentIndex.value - 1] : null,
);
const nextDoc = computed(() =>
  currentIndex.value >= 0 && currentIndex.value < orderedDocs.value.length - 1
    ? orderedDocs.value[currentIndex.value + 1]
    : null,
);

function formatDateTime(iso: string | null): string {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString("zh-CN");
}

function slugify(text: string): string {
  return text
    .trim()
    .toLowerCase()
    .replace(/\s+/g, "-")
    .replace(/[^\w\u4e00-\u9fa5-]/g, "");
}

/**
 * Assign stable ids to rendered headings and build the TOC.
 *
 * Runs after the markdown is in the DOM. Ids are derived from heading text so
 * they are stable across re-renders of the same document.
 */
function buildToc(): void {
  const root = articleRef.value;
  toc.value = [];
  if (!root) return;
  const headings = root.querySelectorAll("h1, h2, h3, h4");
  const items: TocItem[] = [];
  headings.forEach((el) => {
    const text = (el.textContent ?? "").trim();
    if (!text) return;
    const id = slugify(text) || `h-${items.length}`;
    el.id = id;
    items.push({
      id,
      text,
      level: Number(el.tagName.slice(1)),
    });
  });
  toc.value = items;
}

function scrollToHeading(id: string): void {
  const root = articleRef.value;
  const target = root?.querySelector(`#${CSS.escape(id)}`);
  target?.scrollIntoView({ behavior: "smooth", block: "start" });
  activeHeading.value = id;
}

/**
 * 小屏目录抽屉里点章节：先关抽屉，再滚动定位。
 *
 * 顺序很重要：抽屉开着时 body 被锁滚动（BottomSheet 的 sheet-open），
 * 此时调 scrollIntoView 不会生效，用户会看到抽屉关了但没跳到章节。
 * 等一帧让锁解除后再滚。
 */
function onTocJump(id: string): void {
  tocOpen.value = false;
  requestAnimationFrame(() => scrollToHeading(id));
}

/**
 * Track which heading is currently in view, to highlight the TOC.
 *
 * Measured against the SCROLLER's visible top edge rather than the viewport, and
 * with no hard-coded offset: the note header now scrolls away with the content, so
 * the old `top - 120 <= 0` test -- tuned for when that header was pinned -- would
 * keep the previous heading highlighted long after it had left the screen.
 *
 * Uses a scroll listener with `getBoundingClientRect` rather than an
 * IntersectionObserver: with headings of varying height, "the last heading above
 * the top edge" is simpler to reason about than tuning observer thresholds, and
 * the cost is one pass over a handful of elements per scroll.
 */
function onScroll(): void {
  const root = articleRef.value;
  const scroller = scrollerRef.value;
  if (!root || !scroller || !toc.value.length) return;
  // The scroller's own top edge, plus a little slack so a heading counts as
  // "current" slightly before it is flush against it -- matching how a reader
  // perceives the section they are in.
  const topEdge = scroller.getBoundingClientRect().top + 24;
  let current = toc.value[0]?.id ?? "";
  for (const item of toc.value) {
    const el = root.querySelector(`#${CSS.escape(item.id)}`);
    if (el && el.getBoundingClientRect().top <= topEdge) {
      current = item.id;
    }
  }
  activeHeading.value = current;
}

/**
 * Watch the in-flow star button and flip to the floating one when it scrolls out.
 *
 * Re-created whenever the document changes, because the button element itself is
 * replaced when the head re-renders -- an observer holding the detached node would
 * simply stop firing and the button would never come back.
 *
 * The scroller is the observation root, so "not intersecting" already means "out
 * of the region the reader can see" rather than out of the raw viewport.
 */
function observeStar(): void {
  starObserver?.disconnect();
  starObserver = null;
  const target = starSentinel.value;
  const scroller = scrollerRef.value;
  if (!target || !scroller) return;
  starObserver = new IntersectionObserver(
    (entries) => {
      const entry = entries[0];
      if (!entry) return;
      // Only the "scrolled out ABOVE" direction floats the button. Comparing
      // against the scroller's own top edge rather than `entry.rootBounds` keeps
      // this non-nullable (rootBounds is typed as possibly absent) and states the
      // intent directly: is the button above the region the reader can see?
      // Without that direction check, a note SHORTER than the viewport would
      // report `isIntersecting === false` too and float the button over a title
      // that is still plainly on screen.
      const scrollerTop = scroller.getBoundingClientRect().top;
      starFloating.value =
        !entry.isIntersecting && entry.boundingClientRect.top < scrollerTop;
    },
    {
      root: scroller,
      threshold: 0,
    },
  );
  starObserver.observe(target);
}

async function open(nodeId: string): Promise<void> {
  if (!nodeId || nodeId === store.activeNodeId) return;
  store.activeNodeId = nodeId;
  await store.openDoc(nodeId);
  if (store.error && !store.doc) {
    message.error(store.error);
  }
}

function goBack(): void {
  if (store.currentSpaceSlug) {
    void router.push({ name: "space", params: { slug: store.currentSpaceSlug } });
  } else {
    void router.push({ name: "home" });
  }
}

function goPrevNext(nodeId: string | null): void {
  if (!nodeId || !store.currentSpaceSlug) return;
  void router.push({
    name: "doc",
    params: { slug: store.currentSpaceSlug, nodeId },
  });
}

/**
 * Open one tag's note list.
 *
 * The tag travels as a QUERY value, not a route param. A `:tag` path segment
 * matches only one segment, and tags here are hierarchical (`数学/分析`), so a path
 * param would split the tag on its slash and resolve to nothing -- the same reason
 * the backend endpoint takes the tag as a query parameter.
 *
 * Args:
 *   tag: the exact tag name, slash-separated names included.
 */
function goTag(tag: string): void {
  if (!tag) return;
  void router.push({ name: "tag-detail", query: { tag } });
}

onMounted(async () => {
  await open(props.nodeId);
  await nextTick();
  // 文档就位后补发一次章节广播：胶囊可能晚于首次 watch 触发才挂上监听。
  window.dispatchEvent(
    new CustomEvent("kbsite:doc-chapter", { detail: { chapter: currentChapter.value } }),
  );
  buildToc();
  // The scroller, not the article: head and body now scroll together, so this is
  // the element that actually moves. A window-level listener would never fire --
  // the page itself is locked (see base.css).
  scrollerRef.value?.addEventListener("scroll", onScroll, { passive: true });
  observeStar();
  document.addEventListener("mousedown", onDocumentMouseDownForPopover);
});

onBeforeUnmount(() => {
  scrollerRef.value?.removeEventListener("scroll", onScroll);
  starObserver?.disconnect();
  starObserver = null;
  if (repaintRaf) cancelAnimationFrame(repaintRaf);
  repaintRaf = 0;
  document.removeEventListener("mousedown", onDocumentMouseDownForPopover);
  window.dispatchEvent(new CustomEvent("kbsite:doc-chapter", { detail: { chapter: "" } }));
});

watch(
  () => props.nodeId,
  async (id) => {
    await open(id);
    await nextTick();
    buildToc();
    scrollerRef.value?.scrollTo({ top: 0 });
    // The head re-rendered, so the observed element is a new node.
    starFloating.value = false;
    observeStar();
  },
);

watch(
  () => doc.value?.body_sha256,
  async () => {
    await nextTick();
    buildToc();
  },
);

/** 收藏：先给手感，再发请求。 */
function onStar(event: MouseEvent, id: string, starred: boolean): void {
  starPop(event.currentTarget, starred);
  void store.toggleStar(id, starred);
}
</script>

<template>
  <div class="doc-view" :class="{ 'doc-view--ai-open': ui.aiRailOpen }">
    <div v-if="isLoading && !doc" class="doc-view__loading">
      <n-spin :size="22" />
    </div>

    <EmptyState
      v-else-if="!doc"
      variant="no-access"
      :title="store.error ? '无法打开文档' : '文档不存在'"
      :description="store.error || '该文档不存在或不在你的访问范围内。'"
    />

    <template v-else>
      <!-- The note module. `position: relative` so the floating star can pin to
           its top-left corner; `overflow: hidden` so the module never grows past
           the height the layout gave it. -->
      <article class="doc-view__article">
        <!-- The ONE vertically scrolling region of this view: head and body
             together, so reading a long note scrolls the title away instead of
             pinning it. The page itself is locked (see base.css), so nothing here
             can drag the header, the sidebar or the footer with it. -->
        <div ref="scrollerRef" class="doc-view__scroller">
          <div class="doc-view__article-head">
            <button class="doc-view__back" type="button" @click="goBack">
              ← 返回文档列表
            </button>

            <nav v-if="breadcrumb.length" class="doc-view__crumb" aria-label="面包屑">
              <template v-for="(seg, i) in breadcrumb" :key="i">
                <span v-if="i" class="doc-view__crumb-sep" aria-hidden="true">/</span>
                <span :class="{ 'doc-view__crumb-leaf': i === breadcrumb.length - 1 }">
                  {{ seg }}
                </span>
              </template>
            </nav>

            <header class="doc-view__head">
              <h1 class="doc-view__title">{{ doc.title }}</h1>
              <div class="doc-view__meta">
                <span v-if="doc.updated_at">更新于 {{ formatDateTime(doc.updated_at) }}</span>
                <span v-if="doc.updated_at && doc.word_count" class="doc-view__dot" aria-hidden="true">·</span>
                <span v-if="doc.word_count">{{ doc.word_count }} 字</span>
              </div>

              <!-- v2.0.6 需求1：收藏按钮并入标签行、排在所有标签最前面；
                   没有标签时这一行也保留（收藏入口不能因无标签而消失）。
                   按钮仍是 observeStar 的观察目标：向上滚出后浮动副本接管。 -->
              <div class="doc-view__tags">
                <button
                  ref="starSentinel"
                  class="doc-view__star"
                  type="button"
                  :class="{ 'doc-view__star--on': doc.is_starred }"
                  @click="onStar($event, doc.id, !doc.is_starred)"
                >
                  {{ doc.is_starred ? "★ 已收藏" : "☆ 收藏" }}
                </button>
                <button
                  v-if="slug.startsWith('notes-')"
                  class="doc-view__star"
                  type="button"
                  data-test="doc-edit-note"
                  @click="router.push({ name: 'notes', params: { noteId: doc.id } })"
                >
                  编辑
                </button>
                <button
                  v-for="tag in docTags"
                  :key="tag"
                  class="doc-view__tag"
                  type="button"
                  :title="`查看「${tag}」下的全部笔记`"
                  @click="goTag(tag)"
                >
                  #{{ tag }}
                </button>
              </div>

              <!-- AI 坞站入口（K5）。三个面板此前只有费曼接了页面，问答与
                   命题组件根本没被挂载过；统一由坞站按视口决定形态：
                   宽屏右栏 / 小屏底部抽屉，命题小屏全屏。 -->
              <AiDock ref="aiDockRef" :slug="slug" :chapter="currentChapter" />
            </header>
          </div>

          <!-- `articleRef` stays here: the TOC is built by querying its headings
               and the active-heading tracker measures against the scroller. -->
          <div ref="articleRef" class="doc-view__content">
            <MarkdownRenderer
              :body="doc.body"
              :sha256="doc.body_sha256"
              :truncated="doc.truncated"
              :cross-space-links="doc.cross_space_links"
              :doc-path="doc.path"
              @rendered="onRendered"
              @math-hydrated="onMathHydrated"
            />

            <!-- 划词工具条（I1）与触屏长按收藏（I5）。它只监听选区、
                 把锚点交给 store，不参与渲染，所以 F 组的纯渲染门禁不受影响。 -->
            <HighlightToolbar
              :root="proseRoot"
              :slug="slug"
              :node-id="nodeId"
              @created="onHighlightCreated"
              @failed="onHighlightFailed"
              @focus="onFocusHighlight"
              @annotate="onAnnotate"
              @ask="onAskAi"
            />

            <!-- v1.7 需求3：平板/电脑点击高亮弹批注药丸（手机窄屏不弹）。 -->
            <AnnotationPopover
              v-if="annotationTarget"
              :highlight-id="annotationTarget.id"
              :anchor-rect="annotationTarget.rect"
              :root="proseRoot"
              @close="annotationTarget = null"
              @saved="onAnnotationSaved"
            />

            <nav class="doc-view__prevnext">
              <button
                class="doc-view__nav-btn"
                type="button"
                :disabled="!prevDoc"
                @click="goPrevNext(prevDoc?.id ?? null)"
              >
                <span class="doc-view__nav-dir">← 上一篇</span>
                <span class="doc-view__nav-title">{{ prevDoc?.title || "无" }}</span>
              </button>
              <button
                class="doc-view__nav-btn doc-view__nav-btn--next"
                type="button"
                :disabled="!nextDoc"
                @click="goPrevNext(nextDoc?.id ?? null)"
              >
                <span class="doc-view__nav-dir">下一篇 →</span>
                <span class="doc-view__nav-title">{{ nextDoc?.title || "无" }}</span>
              </button>
            </nav>

            <section v-if="backlinks.length" class="doc-view__backlinks">
              <h2 class="doc-view__bl-title">
                引用了本文的文档
                <span class="doc-view__bl-count">{{ backlinks.length }}</span>
              </h2>
              <ul class="doc-view__bl-list">
                <li v-for="bl in backlinks" :key="bl.src_id">
                  <button
                    class="doc-view__bl-row"
                    type="button"
                    @click="goPrevNext(bl.src_id)"
                  >
                    <span class="doc-view__bl-mark" aria-hidden="true">↩</span>
                    <span class="doc-view__bl-text">
                      <span class="doc-view__bl-name">{{ bl.src_title }}</span>
                      <span class="doc-view__bl-path">{{ bl.src_path }}</span>
                    </span>
                  </button>
                </li>
              </ul>
            </section>
          </div>
        </div>

        <!-- The floating star. Sibling of the scroller, not a child: a child of a
             scrolling box would move with it, which is exactly what this must not
             do. `aria-hidden` because the in-flow button remains the accessible
             one -- exposing two controls for one action would put a duplicate in
             the tab order. -->
        <button
          v-if="starFloating"
          class="doc-view__star-float"
          :class="{ 'doc-view__star-float--on': doc.is_starred }"
          type="button"
          tabindex="-1"
          aria-hidden="true"
          :title="doc.is_starred ? '取消收藏' : '收藏本文'"
          @click="onStar($event, doc.id, !doc.is_starred)"
        >
          {{ doc.is_starred ? "★" : "☆" }}
        </button>
      </article>

      <!-- v1.2.4：AI 右栏展开时常驻目录真移除（不是 display:none 占位），
           宽度让给正文；目录入口改走右侧拉出面板（toc-pull）。 -->
      <aside v-if="toc.length && !ui.aiRailOpen" class="doc-view__toc" aria-label="目录">
        <div class="doc-view__toc-head">目录</div>
        <ul class="doc-view__toc-list">
          <li v-for="item in toc" :key="item.id">
            <button
              class="doc-view__toc-item"
              :class="[
                `doc-view__toc-item--l${item.level}`,
                { 'doc-view__toc-item--active': item.id === activeHeading },
              ]"
              type="button"
              @click="scrollToHeading(item.id)"
            >
              {{ item.text }}
            </button>
          </li>
        </ul>
      </aside>
    </template>

    <!-- 费曼/问答/命题的容器统一由 AiDock 管理（K5）：宽屏右栏、小屏底部抽屉。
         这里不再手写第二份抽屉 —— 两份容器会各漏一处安全区与滚动锁，
         旧的那份还引用了不存在的 --header-h 令牌。 -->

    <!-- 小屏目录（K5：原本左右两区在小屏只显示一个）。
         改造前 TOC 在 1180px 以下直接 display:none，小屏读者彻底失去章节导航。
         现在正文独占全宽，目录收进底部抽屉，由右下角按钮打开。 -->
    <button
      v-if="isCompact && toc.length"
      class="doc-view__toc-fab"
      type="button"
      data-test="toc-fab"
      aria-label="打开本篇目录"
      @click="tocOpen = true"
    >
      ☰ 目录
    </button>

    <BottomSheet
      v-if="isCompact"
      :open="tocOpen"
      title="本篇目录"
      max-height="70vh"
      test-id="toc-sheet"
      @update:open="(v: boolean) => (tocOpen = v)"
    >
      <ul class="doc-view__toc-list doc-view__toc-list--sheet">
        <li v-for="item in toc" :key="`sheet-${item.id}`">
          <button
            class="doc-view__toc-item"
            :class="[
              `doc-view__toc-item--l${item.level}`,
              { 'doc-view__toc-item--active': activeHeading === item.id },
            ]"
            type="button"
            data-test="toc-sheet-item"
            @click="onTocJump(item.id)"
          >
            {{ item.text }}
          </button>
        </li>
      </ul>
    </BottomSheet>

    <!-- v1.6 需求14：平板横屏（901–1180px）右栏索引被隐藏且无抽屉的缝隙区间，
         右侧拉出按钮 + 背景虚化 + 圆角索引栏，拉出/收回与模糊渐显渐隐动画。 -->
    <button
      v-if="!isCompact && toc.length"
      class="doc-view__toc-pull"
      type="button"
      data-test="toc-pull"
      aria-label="拉出本篇目录"
      @click="tocPanelOpen = true"
    >
      ‹
    </button>

    <transition name="toc-fade">
      <div
        v-if="tocPanelOpen"
        class="doc-view__toc-overlay"
        data-test="toc-overlay"
        @click="tocPanelOpen = false"
      />
    </transition>
    <transition name="toc-slide">
      <aside
        v-if="tocPanelOpen"
        class="doc-view__toc-panel"
        data-test="toc-panel"
        aria-label="本篇目录"
      >
        <div class="doc-view__toc-panel-head">
          <span>目录</span>
          <button
            class="doc-view__toc-panel-close"
            type="button"
            aria-label="收回目录"
            @click="tocPanelOpen = false"
          >
            ✕
          </button>
        </div>
        <ul class="doc-view__toc-list">
          <li v-for="item in toc" :key="`panel-${item.id}`">
            <button
              class="doc-view__toc-item"
              :class="[
                `doc-view__toc-item--l${item.level}`,
                { 'doc-view__toc-item--active': item.id === activeHeading },
              ]"
              type="button"
              data-test="toc-panel-item"
              @click="onTocJump(item.id); tocPanelOpen = false"
            >
              {{ item.text }}
            </button>
          </li>
        </ul>
      </aside>
    </transition>
  </div>
</template>

<style scoped>
/* The page itself is LOCKED: a definite height with `overflow: hidden`, so a
   long document cannot drag the header, the sidebar or the footer with it.
   Scrolling happens inside exactly two modules — the note and the TOC — each
   with its own `overflow-y: auto`.

   `height: 100%` resolves because the reader layout gives `main` a definite
   flex height; `min-height: 0` on the flex children is what lets them shrink
   to that height instead of growing to fit their content. */
.doc-view {
  display: flex;
  align-items: stretch;
  gap: var(--sp-5);
  height: 100%;
  min-height: 0;
  max-width: 78rem;
  margin: 0 auto;
  padding: var(--sp-5) var(--sp-5) var(--sp-6);
  overflow: hidden;
}

/* v1.2.4：AI 右栏展开——主区用 margin-right 让位（外盒缩进右栏底下，
   overflow:hidden 的裁切线移到右栏左缘），内容盒不收窄。
   根盒尾部 padding 补偿右栏同宽：制造恰好一个右栏宽的横向滚动行程，
   被右栏遮住的正文可以滚进可视区；纵向仍锁死（正文自带滚动器）。 */
.doc-view--ai-open {
  padding-right: calc(var(--sp-5) + var(--w-ai-rail));
  overflow-x: auto;
  overflow-y: hidden;
}

/* 卡片钉死 prose-max：不随让位收缩，与未开右栏时同宽（短笔记也不塌）。 */
.doc-view--ai-open .doc-view__article {
  flex: 0 0 var(--prose-max);
}

.doc-view__loading {
  display: grid;
  place-items: center;
  width: 100%;
  height: 100%;
  min-height: 0;
  padding: var(--sp-7);
}

/* The floating note module: a raised card that owns its own scroll region.
   `position: relative` is what lets the floating star pin to this card's
   top-left corner rather than to the viewport. */
.doc-view__article {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  max-width: var(--prose-max);
  display: flex;
  flex-direction: column;
  background: var(--c-bg-elev);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  box-shadow: var(--shadow-2);
  overflow: hidden;
}

/* The ONE scroller for this view. Head and body live inside it together, so
   reading a long note carries the title away instead of pinning it.
   `overscroll-behavior: contain` stops the scroll chaining that would otherwise
   reach the page once this region hits its end. */
.doc-view__scroller {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  /* v1.6 需求3：显式放行原生双指缩放（pan 保留单指滚动）。
     不写 touch-action 时个别平板浏览器对 overflow 区域默认禁 pinch。 */
  touch-action: pan-x pan-y pinch-zoom;
}

/* Scrolls with the content rather than being pinned above it. */
.doc-view__article-head {
  padding: var(--sp-5) var(--sp-6) var(--sp-4);
  border-bottom: 1px solid var(--c-border);
}

.doc-view__back {
  border: 0;
  background: none;
  color: var(--c-text-muted);
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-sm);
  padding: 0;
  margin-bottom: var(--sp-4);
}

.doc-view__back:hover {
  color: var(--c-accent);
}

.doc-view__crumb {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1);
  align-items: center;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  margin-bottom: var(--sp-3);
}

.doc-view__crumb-sep {
  opacity: 0.6;
}

.doc-view__crumb-leaf {
  color: var(--c-text-muted);
}

.doc-view__head {
  margin-bottom: 0;
}

.doc-view__title {
  margin: 0;
  font-size: var(--fs-2xl);
  font-weight: 700;
  letter-spacing: -0.02em;
  line-height: 1.25;
}

.doc-view__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  margin-top: var(--sp-3);
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.doc-view__dot {
  opacity: 0.6;
}

.doc-view__tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  margin-top: var(--sp-3);
}

.doc-view__tag {
  border: 1px solid color-mix(in srgb, var(--c-accent) 25%, transparent);
  background: var(--c-accent-soft);
  color: var(--c-accent);
  border-radius: 999px;
  padding: 2px 10px;
  font-size: var(--fs-xs);
  cursor: pointer;
  font-family: inherit;
}

.doc-view__star {
  /* v2.0.6 需求1：与标签同行（行容器负责外边距），按钮自身不再另起一行。 */
  border: 1px solid var(--nm-edge);
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  border-radius: var(--r-md);
  padding: 5px 14px;
  font-size: var(--fs-sm);
  cursor: pointer;
  font-family: inherit;
  box-shadow: var(--nm-raised);
}

.doc-view__star:hover {
  border-color: var(--c-warning);
  color: var(--c-warning);
}

.doc-view__star--on {
  color: var(--c-warning);
  border-color: color-mix(in srgb, var(--c-warning) 45%, transparent);
  background: color-mix(in srgb, var(--c-warning) 8%, transparent);
}

/* 费曼入口：与收藏按钮同形，靠强调色区分「这是一个学习动作」。 */
.doc-view__feynman {
  margin-top: var(--sp-4);
  margin-left: var(--sp-2);
  border: 1px solid var(--nm-edge);
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  border-radius: var(--r-md);
  padding: 5px 14px;
  font-size: var(--fs-sm);
  cursor: pointer;
  font-family: inherit;
  box-shadow: var(--nm-raised);
}

.doc-view__feynman:hover {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

/* 费曼抽屉：固定在右侧的独立滚动区，不挤动正文布局（正文的单一滚动区不变）。 */
.doc-view__feynman-drawer {
  position: fixed;
  top: var(--header-h, 56px);
  right: 0;
  bottom: 0;
  width: min(420px, 100vw);
  z-index: 40;
  background: var(--c-bg);
  border-left: 1px solid var(--c-border);
  box-shadow: -8px 0 24px rgb(0 0 0 / 8%);
  display: flex;
  flex-direction: column;
}

@media (pointer: coarse) {
  .doc-view__feynman {
    min-height: 44px;
  }
}

/* No longer a scroller: `.doc-view__scroller` owns the single scroll region and
   the head now travels with the body. Keeping `overflow-y: auto` here would
   create a nested scroller -- two scrollbars, and the inner one swallowing wheel
   events the outer one needs. */
.doc-view__content {
  min-width: 0;
  /* v2.0.0：底部常驻 AI 胶囊（约 52px + 间距）会盖住正文末尾，
     底部内边距补足胶囊高度，最后一段笔记仍能完整滚到胶囊上方。 */
  padding: var(--sp-5) var(--sp-6) calc(var(--sp-6) + 76px);
}

/* The floating star. Sibling of the scroller inside the card, so it stays put
   while the content moves underneath. Shown only once the in-flow button has
   scrolled out (see `observeStar`), which is why it can sit at the very top-left
   without ever covering the title.

   `pointer-events` is left at its default: this is a real control, and making it
   click-through would leave the reader with no way to unstar a long note without
   scrolling all the way back up. */
.doc-view__star-float {
  position: absolute;
  top: var(--sp-3);
  left: var(--sp-3);
  z-index: 2;
  width: 34px;
  height: 34px;
  display: grid;
  place-items: center;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  box-shadow: var(--shadow-2);
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-base);
  line-height: 1;
}

.doc-view__star-float:hover {
  border-color: var(--c-warning);
  color: var(--c-warning);
}

.doc-view__star-float--on {
  color: var(--c-warning);
  border-color: color-mix(in srgb, var(--c-warning) 45%, transparent);
  background: color-mix(in srgb, var(--c-warning) 8%, transparent);
}

.doc-view__prevnext {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--sp-3);
  margin: var(--sp-6) 0;
}

.doc-view__nav-btn {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  cursor: pointer;
  text-align: left;
  font-family: inherit;
  min-width: 0;
  box-shadow: var(--nm-raised-sm);
}

.doc-view__nav-btn:active:not(:disabled) {
  box-shadow: var(--nm-inset-sm);
}

.doc-view__nav-btn:hover:not(:disabled) {
  border-color: var(--c-accent);
}

.doc-view__nav-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.doc-view__nav-btn--next {
  text-align: right;
  align-items: flex-end;
}

.doc-view__nav-dir {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.doc-view__nav-title {
  font-size: var(--fs-sm);
  color: var(--c-text);
  font-weight: 550;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}

.doc-view__backlinks {
  border-top: 1px solid var(--c-border);
  padding-top: var(--sp-4);
}

.doc-view__bl-title {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin: 0 0 var(--sp-3);
  font-size: var(--fs-sm);
  font-weight: 640;
  color: var(--c-text-muted);
}

.doc-view__bl-count {
  font-size: var(--fs-xs);
  background: var(--c-bg-sunken);
  border-radius: 999px;
  padding: 0 7px;
  color: var(--c-text-faint);
  box-shadow: var(--nm-inset-sm);
}

.doc-view__bl-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.doc-view__bl-row {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  width: 100%;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: none;
  cursor: pointer;
  text-align: left;
  font-family: inherit;
}

.doc-view__bl-row:hover {
  background: var(--c-bg-hover);
  border-color: var(--c-border);
}

.doc-view__bl-mark {
  flex: none;
  color: var(--c-text-faint);
}

.doc-view__bl-text {
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.doc-view__bl-name {
  font-size: var(--fs-sm);
  color: var(--c-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.doc-view__bl-path {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* The TOC module mirrors the note module: a raised card, header fixed, list
   scrolling on its own. `align-items: stretch` on `.doc-view` already makes it
   full-height, so `min-height: 0` here is what lets the inner list shrink and
   scroll instead of overflowing the card. */
.doc-view__toc {
  flex: none;
  width: var(--w-toc);
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: var(--sp-4) var(--sp-3) var(--sp-4) var(--sp-4);
  background: var(--c-bg-elev);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  box-shadow: var(--shadow-2);
  font-size: var(--fs-xs);
  overflow: hidden;
}

.doc-view__toc-head {
  flex: none;
  font-weight: 640;
  color: var(--c-text-faint);
  letter-spacing: 0.04em;
  text-transform: uppercase;
  margin-bottom: var(--sp-3);
  padding-left: var(--sp-3);
}

.doc-view__toc-list {
  flex: 1;
  min-height: 0;
  list-style: none;
  margin: 0;
  padding: 0;
  border-left: 1px solid var(--c-border);
  overflow-y: auto;
  overscroll-behavior: contain;
}

.doc-view__toc-item {
  display: block;
  width: 100%;
  text-align: left;
  border: 0;
  background: none;
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  padding: 3px var(--sp-3);
  border-left: 2px solid transparent;
  margin-left: -1px;
  line-height: 1.5;
}

.doc-view__toc-item:hover {
  color: var(--c-accent);
}

.doc-view__toc-item--l2 {
  padding-left: var(--sp-3);
}
.doc-view__toc-item--l3 {
  padding-left: calc(var(--sp-3) + 12px);
}
.doc-view__toc-item--l4 {
  padding-left: calc(var(--sp-3) + 24px);
}

.doc-view__toc-item--active {
  color: var(--c-accent);
  border-left-color: var(--c-accent);
  font-weight: 600;
}

/* The TOC needs horizontal room; below this width it would crowd the prose.
   K5：小屏不是「没有目录」，而是把目录收进底部抽屉（见 toc-fab / toc-sheet）。 */
@media (max-width: 1180px) {
  .doc-view__toc {
    display: none;
  }
}

/* K5：小屏正文独占全宽。原本左右两区（正文 + 目录）在这里只保留正文一区，
   目录改由抽屉承载，不再是「两区挤在一起」也不是「目录彻底消失」。 */
@media (max-width: 900px) {
  /* 不能改成 display:block：正文滚动区的高度靠外框的 flex 拉伸约束，一旦断掉就会被
     撑到全文高度再被裁掉，手机上只剩第一屏、完全滑不动。 */
  .doc-view {
    max-width: none;
    padding: var(--sp-4) var(--sp-4) calc(var(--sp-7) + env(safe-area-inset-bottom, 0px));
  }

  .doc-view__article {
    max-width: none;
  }
}

/* 目录入口浮标：右下角，与侧边栏开关（左下）分开，避免两个浮标叠在一起。 */
.doc-view__toc-fab {
  position: fixed;
  right: var(--sp-3);
  bottom: calc(var(--sp-4) + env(safe-area-inset-bottom, 0px));
  z-index: calc(var(--z-drawer) - 2);
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  min-height: 44px;
  padding: 0 var(--sp-3);
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--c-text);
  cursor: pointer;
  background: var(--c-bg-elev);
  border: 1px solid var(--nm-edge);
  border-radius: 22px;
  box-shadow: var(--shadow-2);
}

/* 抽屉里的目录列表：自滚，行高满足 44px 触控区。 */
.doc-view__toc-list--sheet {
  flex: 1;
  min-height: 0;
  padding: var(--sp-2) var(--sp-3) var(--sp-4);
  margin: 0;
  overflow-y: auto;
  list-style: none;
}

.doc-view__toc-list--sheet .doc-view__toc-item {
  min-height: 44px;
  display: flex;
  align-items: center;
  width: 100%;
}

/* 窄屏 / 平板竖屏时 AI 胶囊横跨底部，目录浮标原来与右侧发送按钮重叠并被它盖住。
   把目录入口抬到胶囊上方，保留 44px 触控区与安全区距离。 */
@media (max-width: 900px) {
  .doc-view__toc-fab {
    bottom: calc(
      var(--sp-3) + 52px + var(--sp-2) + env(safe-area-inset-bottom, 0px)
    );
  }
}

@media (max-width: 640px) {
  .doc-view {
    padding: var(--sp-4) var(--sp-4) calc(var(--sp-7) + env(safe-area-inset-bottom, 0px));
  }

  .doc-view__prevnext {
    grid-template-columns: 1fr;
  }
}

/* v1.6 需求14：平板横屏缝隙区间（901–1180）的右侧拉出索引。
   桌面右栏常驻、小屏有底部抽屉，都不需要这个按钮。 */
.doc-view__toc-pull {
  display: none;
}

@media (min-width: 901px) and (max-width: 1180px) {
  .doc-view__toc-pull {
    position: fixed;
    right: 0;
    top: 50%;
    transform: translateY(-50%);
    z-index: calc(var(--z-drawer) - 1);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 26px;
    height: 64px;
    font-size: 18px;
    color: var(--c-text);
    cursor: pointer;
    background: var(--c-bg-elev);
    border: 1px solid var(--nm-edge);
    border-right: none;
    border-radius: 12px 0 0 12px;
    box-shadow: var(--shadow-2);
  }
}

/* v1.2.4：AI 右栏展开（≥901px）——常驻目录已移除，拉出按钮在任意
   桌面宽度接管目录入口，并向左避让右栏同宽，不被右栏盖住。 */
@media (min-width: 901px) {
  .doc-view--ai-open .doc-view__toc-pull {
    position: fixed;
    right: calc(var(--w-ai-rail) + var(--sp-2));
    top: 50%;
    transform: translateY(-50%);
    z-index: calc(var(--z-drawer) - 1);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 26px;
    height: 64px;
    font-size: 18px;
    color: var(--c-text);
    cursor: pointer;
    background: var(--c-bg-elev);
    border: 1px solid var(--nm-edge);
    border-radius: 12px;
    box-shadow: var(--shadow-2);
  }
}

/* 背景虚化遮罩：渐显渐隐。 */
.doc-view__toc-overlay {
  position: fixed;
  inset: 0;
  z-index: var(--z-drawer);
  background: rgb(0 0 0 / 28%);
  backdrop-filter: blur(6px);
  -webkit-backdrop-filter: blur(6px);
}

.toc-fade-enter-active,
.toc-fade-leave-active {
  transition: opacity 0.25s ease;
}

.toc-fade-enter-from,
.toc-fade-leave-to {
  opacity: 0;
}

/* 圆角索引栏：右侧拉出/收回动画。 */
.doc-view__toc-panel {
  position: fixed;
  top: var(--sp-4);
  right: var(--sp-4);
  bottom: var(--sp-4);
  z-index: calc(var(--z-drawer) + 1);
  display: flex;
  flex-direction: column;
  width: min(320px, 84vw);
  background: var(--c-bg-elev);
  border: 1px solid var(--nm-edge);
  border-radius: 16px;
  box-shadow: var(--shadow-2);
  overflow: hidden;
}

/* v1.2.4：AI 右栏展开时面板同样向左避让右栏，不被盖住。
   面板只在 !isCompact 才可能出现，≥901px 限定与按钮同口径。 */
@media (min-width: 901px) {
  .doc-view--ai-open .doc-view__toc-panel {
    right: calc(var(--w-ai-rail) + var(--sp-2));
  }
}

.doc-view__toc-panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--sp-3) var(--sp-4);
  font-weight: 600;
  color: var(--c-text);
  border-bottom: 1px solid var(--c-border);
}

.doc-view__toc-panel-close {
  min-width: 32px;
  min-height: 32px;
  border: none;
  background: transparent;
  color: var(--c-text-muted);
  cursor: pointer;
}

.doc-view__toc-panel .doc-view__toc-list {
  flex: 1;
  min-height: 0;
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  overflow-y: auto;
  list-style: none;
}

.toc-slide-enter-active,
.toc-slide-leave-active {
  transition:
    transform 0.28s cubic-bezier(0.22, 1, 0.36, 1),
    opacity 0.28s ease;
}

.toc-slide-enter-from,
.toc-slide-leave-to {
  transform: translateX(calc(100% + var(--sp-4)));
  opacity: 0;
}
</style>
