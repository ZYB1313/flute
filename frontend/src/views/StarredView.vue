<script setup lang="ts">
/**
 * The starred collection (B1), reachable from the top navigation.
 *
 * WHY THIS IS ITS OWN VIEW RATHER THAN THE SIDEBAR SECTION
 * --------------------------------------------------------
 * The sidebar already lists starred notes, but only those in the CURRENTLY OPEN
 * library -- it filters `store.flatNodes`, which holds one tree. A reader who
 * pinned notes across three libraries would see a third of their collection there
 * and have no way to tell. This view asks the server for the whole thing.
 *
 * Data therefore comes from `GET /stars` rather than from the store's flat list.
 * Two properties follow from that, and both are the server's to enforce (F2):
 * visibility, so a note pinned while public and later moved out of reach simply
 * does not appear; and cross-library scope.
 *
 * Starring from here updates the row in place instead of re-fetching, so unpinning
 * a note feels immediate. The list is re-read on every visit, which is what keeps
 * it honest when a star was toggled elsewhere (on a note page, or in the sidebar).
 */
import { NSpin } from "naive-ui";
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import { toApiError } from "@/api/client";
import * as contentApi from "@/api/content";
import type { NodeOut } from "@/api/types";
import EmptyState from "@/components/common/EmptyState.vue";
import { useReaderStore } from "@/stores/reader";

const router = useRouter();
const store = useReaderStore();

const nodes = ref<NodeOut[]>([]);
const loading = ref(false);
const errorMsg = ref<string | null>(null);

/** Library name per space id, so a cross-library list can say where each note is. */
const spaceName = computed<Map<string, string>>(() => {
  const map = new Map<string, string>();
  for (const s of store.spaces) map.set(s.id, s.name);
  return map;
});

/** Folder name per folder id, from whichever tree happens to be loaded. */
const folderName = computed<Map<string, string>>(() => {
  const map = new Map<string, string>();
  for (const n of store.flatNodes) {
    if (n.kind === "folder") map.set(n.id, n.title);
  }
  return map;
});

/**
 * Where a note lives, as "library / folder".
 *
 * Both halves are best-effort: the space list and the loaded tree may not cover a
 * note from another library, and showing a partial breadcrumb beats showing a
 * wrong one. A missing folder name falls back to the path, which is always present
 * and always accurate.
 */
function locationOf(node: NodeOut): string {
  const parts: string[] = [];
  const space = spaceName.value.get(node.space_id);
  if (space) parts.push(space);
  if (node.parent_id) {
    const folder = folderName.value.get(node.parent_id);
    if (folder) parts.push(folder);
  }
  return parts.length ? parts.join(" / ") : node.path;
}

function formatDate(iso: string | null): string {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString("zh-CN");
}

/**
 * Open a starred note.
 *
 * Resolves the slug from the note's own `space_id` rather than from
 * `currentSpaceSlug`: the collection spans libraries, so the open library is wrong
 * for most rows. Navigating with the wrong slug renders the note but produces a
 * URL that 404s on reload.
 */
function open(node: NodeOut): void {
  const space = store.spaces.find((s) => s.id === node.space_id);
  if (!space) {
    // The server sent a note whose space is not in the browse list. There is no
    // slug to build a URL from, so send the reader to the library index rather
    // than to a route that cannot resolve.
    void router.push({ name: "home" });
    return;
  }
  void router.push({ name: "doc", params: { slug: space.slug, nodeId: node.id } });
}

/**
 * Unpin from the list, updating the row in place.
 *
 * The store owns the write so the sidebar's starred section and any open note keep
 * the same state -- calling the API directly here would leave both stale until a
 * reload. On failure the row is left alone: silently dropping a note from the
 * visible list while it stays pinned server-side is worse than showing an error.
 */
async function unstar(node: NodeOut): Promise<void> {
  const before = nodes.value;
  // Optimistic removal, so the row responds to the click immediately.
  nodes.value = before.filter((n) => n.id !== node.id);
  await store.toggleStar(node.id, false);
  if (store.error) {
    nodes.value = before;
    errorMsg.value = store.error;
  }
}

async function load(): Promise<void> {
  loading.value = true;
  errorMsg.value = null;
  try {
    // Spaces are needed to resolve slugs and labels; the layout usually has them
    // already, and awaiting here covers a deep link straight to /starred.
    if (!store.spaces.length) await store.loadSpaces();
    nodes.value = await contentApi.listStarred();
  } catch (err) {
    nodes.value = [];
    errorMsg.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

onMounted(() => void load());
</script>

<template>
  <div class="starred-view">
    <div class="starred-view__inner">
      <header class="starred-view__head">
        <h1 class="starred-view__title">
          <span class="starred-view__mark" aria-hidden="true">★</span>
          收藏夹
        </h1>
        <p class="starred-view__subtitle">
          <template v-if="!loading && !errorMsg">
            共 {{ nodes.length }} 篇 · 覆盖全部知识库，按收藏时间倒序
          </template>
          <template v-else>你收藏的笔记，覆盖全部知识库</template>
        </p>
      </header>

      <div v-if="loading" class="starred-view__loading">
        <n-spin :size="22" />
      </div>

      <EmptyState
        v-else-if="errorMsg && !nodes.length"
        variant="error"
        :description="errorMsg"
      >
        <template #action>
          <button class="starred-view__retry" type="button" @click="load">重试</button>
        </template>
      </EmptyState>

      <EmptyState
        v-else-if="!nodes.length"
        variant="empty"
        title="收藏夹是空的"
        description="在任意笔记页面点击「☆ 收藏」，它就会出现在这里。收藏跨知识库生效。"
      />

      <!-- Own scroll region: the page is locked (base.css), so a long collection
           must scroll here rather than pushing the header out of view. -->
      <ul v-else class="starred-view__list">
        <li v-for="node in nodes" :key="node.id">
          <div class="star-row">
            <button class="star-row__main" type="button" @click="open(node)">
              <span class="star-row__icon" aria-hidden="true">
                {{ node.kind === "base" ? "🗂️" : "📄" }}
              </span>
              <span class="star-row__body">
                <span class="star-row__title">
                  {{ node.title }}
                  <span
                    v-if="node.published_status !== 'published'"
                    class="star-row__draft"
                  >
                    草稿
                  </span>
                </span>
                <span class="star-row__meta">{{ locationOf(node) }}</span>
              </span>
              <span class="star-row__right">
                <span v-if="node.backlink_count" class="star-row__bl">
                  ↩{{ node.backlink_count }}
                </span>
                <span class="star-row__date">{{ formatDate(node.updated_at) }}</span>
              </span>
            </button>

            <!-- Outside the row button: a button nested in a button is invalid
                 HTML and browsers resolve the click ambiguously. -->
            <button
              class="star-row__unstar"
              type="button"
              title="取消收藏"
              aria-label="取消收藏"
              @click="unstar(node)"
            >
              ★
            </button>
          </div>
        </li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
/* Outer box is the full-height shell; inner box is the centred, scrolling column.
   Splitting them keeps the scrollbar at the viewport edge instead of drifting with
   the centred column. */
.starred-view {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.starred-view__inner {
  max-width: 58rem;
  margin: 0 auto;
  padding: var(--sp-6) var(--sp-5) var(--sp-7);
}

.starred-view__head {
  margin-bottom: var(--sp-5);
  padding-bottom: var(--sp-4);
  border-bottom: 1px solid var(--c-border);
}

.starred-view__title {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin: 0;
  font-size: var(--fs-2xl);
  font-weight: 680;
  letter-spacing: -0.015em;
}

.starred-view__mark {
  color: var(--c-warning);
  font-size: var(--fs-xl);
}

.starred-view__subtitle {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.starred-view__loading {
  display: grid;
  place-items: center;
  padding: var(--sp-7);
}

.starred-view__retry {
  border: 1px solid var(--c-border);
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  border-radius: var(--r-md);
  padding: 5px 14px;
  font-size: var(--fs-sm);
  font-family: inherit;
  cursor: pointer;
}

.starred-view__retry:hover {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.starred-view__list {
  list-style: none;
  margin: 0;
  padding: 0;
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  overflow: hidden;
}

/* Flex row rather than one big button: the unstar control has to sit beside the
   navigable area, and nesting a button inside a button is invalid HTML. */
.star-row {
  display: flex;
  align-items: stretch;
  border-bottom: 1px solid var(--c-border);
}

.star-row:last-child {
  border-bottom: 0;
}

.star-row:hover {
  background: var(--c-bg-hover);
}

.star-row__main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border: 0;
  background: none;
  cursor: pointer;
  text-align: left;
  font-family: inherit;
}

.star-row__icon {
  flex: none;
  font-size: var(--fs-base);
  opacity: 0.75;
}

.star-row__body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.star-row__title {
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

.star-row__draft {
  flex: none;
  font-size: 10px;
  font-weight: 500;
  color: var(--c-warning);
  border: 1px solid color-mix(in srgb, var(--c-warning) 35%, transparent);
  border-radius: var(--r-sm);
  padding: 0 4px;
}

.star-row__meta {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.star-row__right {
  flex: none;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.star-row__date {
  min-width: 5.5em;
  text-align: right;
}

/* Faint until hovered: an always-loud star button on every row competes with the
   title for attention, and this is a destructive action. */
.star-row__unstar {
  flex: none;
  width: 44px;
  border: 0;
  border-left: 1px solid var(--c-border);
  background: none;
  color: var(--c-text-faint);
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-base);
  opacity: 0.45;
  transition:
    opacity var(--t-fast),
    color var(--t-fast);
}

.star-row:hover .star-row__unstar {
  opacity: 1;
}

.star-row__unstar:hover {
  color: var(--c-danger);
}

@media (max-width: 640px) {
  .star-row__date {
    display: none;
  }
}
</style>
