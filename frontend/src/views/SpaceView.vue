<script setup lang="ts">
/**
 * A library's landing page: description plus the document index (B1).
 *
 * The tree itself lives in the sidebar; this view is what the main pane shows
 * when no document is open. It lists the same nodes the sidebar does, grouped by
 * folder, because a reader who deep-links to `/s/:slug` (a shared URL) lands
 * here with the sidebar collapsed on a phone and still needs a way in.
 *
 * Data comes from the store, which `ReaderLayout` already populated from the
 * route's slug -- this view does not fetch on its own, so a back/forward between
 * documents does not re-request the tree.
 */
import { NSpin } from "naive-ui";
import { computed } from "vue";
import { useRouter } from "vue-router";

import EmptyState from "@/components/common/EmptyState.vue";
import type { NodeOut } from "@/api/types";
import { useReaderStore } from "@/stores/reader";

const store = useReaderStore();
const router = useRouter();

interface Group {
  folderId: string | null;
  folderName: string;
  docs: NodeOut[];
}

/** Documents grouped under their folder title, folders in tree order. */
const groups = computed<Group[]>(() => {
  const folderName = new Map<string, string>();
  for (const n of store.flatNodes) {
    if (n.kind === "folder") {
      folderName.set(n.id, n.title);
    }
  }
  const buckets = new Map<string, Group>();
  for (const n of store.flatNodes) {
    if (n.kind === "folder") continue;
    const key = n.parent_id ?? "__root__";
    if (!buckets.has(key)) {
      buckets.set(key, {
        folderId: n.parent_id,
        folderName: n.parent_id ? (folderName.get(n.parent_id) ?? "未分类") : "根目录",
        docs: [],
      });
    }
    buckets.get(key)?.docs.push(n);
  }
  const list = [...buckets.values()];
  for (const g of list) {
    g.docs.sort((a, b) => a.sort_order - b.sort_order);
  }
  // Keep folder order stable and matching the tree: by folder sort order.
  const folderOrder = new Map<string, number>();
  store.flatNodes
    .filter((n) => n.kind === "folder")
    .forEach((n) => folderOrder.set(n.id, n.sort_order));
  list.sort((a, b) => {
    const ao = a.folderId ? (folderOrder.get(a.folderId) ?? 999) : -1;
    const bo = b.folderId ? (folderOrder.get(b.folderId) ?? 999) : -1;
    return ao - bo;
  });
  return list;
});

const docCount = computed(
  () => store.flatNodes.filter((n) => n.kind !== "folder").length,
);

function formatDate(iso: string | null): string {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString("zh-CN");
}

function open(nodeId: string): void {
  if (!store.currentSpaceSlug) return;
  void router.push({
    name: "doc",
    params: { slug: store.currentSpaceSlug, nodeId },
  });
}
</script>

<template>
  <div class="space-view">
    <div class="space-view__inner">
      <header class="space-view__head">
        <h1 class="space-view__title">{{ store.currentSpace?.name || "知识库" }}</h1>
        <p v-if="store.currentSpace?.description" class="space-view__desc">
          {{ store.currentSpace.description }}
        </p>
        <p class="space-view__meta">
          共 {{ docCount }} 篇文档<template v-if="groups.length">
            · {{ groups.length }} 个分组</template
          >
        </p>
      </header>

      <div v-if="store.treeLoading" class="space-view__loading">
        <n-spin :size="22" />
      </div>

      <EmptyState
        v-else-if="store.error"
        variant="error"
        :description="store.error"
      />

      <EmptyState v-else-if="!docCount" variant="empty" />

      <div v-else class="space-view__groups">
        <section v-for="group in groups" :key="group.folderId ?? '__root__'" class="doc-group">
          <h2 class="doc-group__title">
            <span class="doc-group__mark" aria-hidden="true">目</span>
            {{ group.folderName }}
          </h2>
          <ul class="doc-group__list">
            <li v-for="doc in group.docs" :key="doc.id">
              <button class="doc-row" type="button" @click="open(doc.id)">
                <span class="doc-row__icon" aria-hidden="true">文</span>
                <span class="doc-row__body">
                  <span class="doc-row__title">
                    {{ doc.title }}
                    <span
                      v-if="doc.published_status !== 'published'"
                      class="doc-row__draft"
                      >草稿</span
                    >
                  </span>
                  <span class="doc-row__path">{{ doc.path }}</span>
                </span>
                <span class="doc-row__right">
                  <span v-if="doc.is_starred" class="doc-row__star" aria-hidden="true">★</span>
                  <span v-if="doc.backlink_count" class="doc-row__bl">
                    ↩{{ doc.backlink_count }}
                  </span>
                  <span class="doc-row__date">{{ formatDate(doc.updated_at) }}</span>
                </span>
              </button>
            </li>
          </ul>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* Two nested boxes, and the split is deliberate. The outer one is the full-height
   scroller that the page-level scroll lock requires; the inner one is the centred
   column. Putting `max-width` and `overflow-y` on the SAME element would centre
   the scrollbar along with the column, so it would drift as the viewport widens.

   `overscroll-behavior: contain` stops scroll chaining: without it, reaching the
   end of a long list would hand the gesture up to an ancestor. */
.space-view {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.space-view__inner {
  max-width: 58rem;
  margin: 0 auto;
  padding: var(--sp-6) var(--sp-5) var(--sp-7);
}

.space-view__head {
  margin-bottom: var(--sp-5);
  padding-bottom: var(--sp-4);
  border-bottom: 1px solid var(--c-border);
}

.space-view__title {
  margin: 0;
  font-size: var(--fs-2xl);
  font-weight: 680;
  letter-spacing: -0.015em;
}

.space-view__desc {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-base);
  color: var(--c-text-muted);
  line-height: 1.7;
}

.space-view__meta {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.space-view__loading {
  display: grid;
  place-items: center;
  padding: var(--sp-7);
}

.space-view__groups {
  display: flex;
  flex-direction: column;
  gap: var(--sp-5);
}

.doc-group__title {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
  font-weight: 640;
  color: var(--c-text-faint);
  letter-spacing: 0.03em;
}

.doc-group__list {
  list-style: none;
  margin: 0;
  padding: 0;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  overflow: hidden;
  box-shadow: var(--nm-raised);
}

.doc-row {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  width: 100%;
  padding: var(--sp-3) var(--sp-4);
  border: 0;
  border-bottom: 1px solid var(--c-border);
  background: none;
  cursor: pointer;
  text-align: left;
  font-family: inherit;
  transition: background var(--t-fast);
}

.doc-row:last-child {
  border-bottom: 0;
}

.doc-row:hover {
  background: var(--c-bg-hover);
}

.doc-row__icon {
  flex: none;
  font-size: var(--fs-base);
  opacity: 0.75;
}

.doc-row__body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.doc-row__title {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-base);
  font-weight: 560;
  color: var(--c-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.doc-row__draft {
  flex: none;
  font-size: 10px;
  font-weight: 500;
  color: var(--c-warning);
  border: 1px solid color-mix(in srgb, var(--c-warning) 35%, transparent);
  border-radius: var(--r-sm);
  padding: 0 4px;
}

.doc-row__path {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.doc-row__right {
  flex: none;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.doc-row__star {
  color: var(--c-warning);
}

.doc-row__date {
  min-width: 5.5em;
  text-align: right;
}

@media (max-width: 640px) {
  .doc-row__date {
    display: none;
  }
}
</style>
