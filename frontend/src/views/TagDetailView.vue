<script setup lang="ts">
/**
 * One tag's note list (B5).
 *
 * Reached by clicking a tag -- in the cloud on `/tags`, or on a note's own tag
 * row. The listing comes from the server rather than from the loaded tree, for two
 * reasons:
 *
 * * The tree only holds the CURRENTLY OPEN library, while a tag spans all of
 *   them. Filtering `store.flatNodes` here would silently show a subset and label
 *   it as the whole tag.
 * * Visibility is a server decision (F2). Re-deriving it client-side is how a
 *   hidden note ends up rendered: the client cannot know what it was not sent,
 *   and guessing at it inverts the control.
 *
 * The route param is read directly rather than through the store so back/forward
 * between two tag pages re-fetches, which is what makes the URL the single source
 * of truth for "which tag am I looking at".
 */
import { NButton, NSpin } from "naive-ui";
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";

import { toApiError } from "@/api/client";
import * as contentApi from "@/api/content";
import type { NodeOut } from "@/api/types";
import EmptyState from "@/components/common/EmptyState.vue";
import { useReaderStore } from "@/stores/reader";

const route = useRoute();
const router = useRouter();
const store = useReaderStore();

const nodes = ref<NodeOut[]>([]);
const loading = ref(false);
const errorMsg = ref<string | null>(null);

/**
 * The tag being shown, read from the `?tag=` query.
 *
 * A query value rather than a path param because tags are hierarchical
 * (`数学/分析`): a `:tag` path segment matches only one segment, so a slash would
 * split the tag and the route would not resolve at all. In a query string the
 * slash is an ordinary character.
 *
 * `decodeURIComponent` is deliberately NOT applied -- vue-router already decodes
 * query values, so decoding again would corrupt any tag containing a literal `%`.
 * The narrowing covers the real `LocationQueryValue` union: a value can be absent
 * (`null`), a string, or a repeated param (`string[]`).
 */
const tag = computed<string>(() => {
  const raw = route.query.tag;
  if (typeof raw === "string") return raw;
  if (Array.isArray(raw)) {
    const first = raw[0];
    return typeof first === "string" ? first : "";
  }
  return "";
});

/**
 * v2.0.6 需求9：词云选了书再点标签时带 `?space=`，详情页只列该书笔记，
 * 与云上的单书计数一致。无此参数保持旧行为（全库）。取值规则同 tag。
 */
const spaceSlug = computed<string>(() => {
  const raw = route.query.space;
  if (typeof raw === "string") return raw;
  if (Array.isArray(raw)) {
    const first = raw[0];
    return typeof first === "string" ? first : "";
  }
  return "";
});

/** Folder name for each note, so a reader can tell two same-titled notes apart. */
const folderName = computed<Map<string, string>>(() => {
  const map = new Map<string, string>();
  for (const n of store.flatNodes) {
    if (n.kind === "folder") map.set(n.id, n.title);
  }
  return map;
});

function groupOf(node: NodeOut): string {
  if (!node.parent_id) return "根目录";
  return folderName.value.get(node.parent_id) ?? "其他知识库";
}

function formatDate(iso: string | null): string {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString("zh-CN");
}

/**
 * Open a note from the list.
 *
 * The note may live in a different library than the one currently loaded, so its
 * own `space_id` is resolved to a slug rather than reusing `currentSpaceSlug`.
 * Navigating with the wrong slug would produce a URL that 404s on reload even
 * though the click appeared to work.
 */
function open(node: NodeOut): void {
  const space = store.spaces.find((s) => s.id === node.space_id);
  if (!space) {
    // Not in the browse list: the server scoped it in but the space listing did
    // not include it. Sending the reader to the library index is the honest
    // fallback -- there is no slug to build a URL from.
    void router.push({ name: "home" });
    return;
  }
  void router.push({ name: "doc", params: { slug: space.slug, nodeId: node.id } });
}

function backToTags(): void {
  void router.push({ name: "tags" });
}

async function load(name: string, space?: string): Promise<void> {
  if (!name) {
    nodes.value = [];
    return;
  }
  loading.value = true;
  errorMsg.value = null;
  try {
    // 无 space 时保持单参调用形状（旧契约）；有 space 才透传第二参。
    const out = space
      ? await contentApi.getTagNodes(name, space)
      : await contentApi.getTagNodes(name);
    nodes.value = out.nodes;
  } catch (err) {
    nodes.value = [];
    errorMsg.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

// Refetch on every tag OR book change, including the first render (`immediate`),
// so back/forward between tag pages cannot show the previous tag's notes.
watch(
  [tag, spaceSlug],
  ([name, space]) => void load(name, space),
  { immediate: true },
);

// The space list loads asynchronously in the layout; if it arrives after this
// view mounted, group labels that were "其他知识库" can now resolve properly.
watch(
  () => store.spaces.length,
  () => {
    if (store.spaces.length && !nodes.value.length && tag.value) {
      void load(tag.value, spaceSlug.value);
    }
  },
);
</script>

<template>
  <div class="tag-view">
    <div class="tag-view__inner">
      <header class="tag-view__head">
        <button class="tag-view__back" type="button" @click="backToTags">
          ← 全部标签
        </button>
        <h1 class="tag-view__title">
          <span class="tag-view__hash" aria-hidden="true">#</span>{{ tag }}
        </h1>
        <p class="tag-view__subtitle">
          <template v-if="!loading && !errorMsg">
            共 {{ nodes.length }} 篇笔记
          </template>
          <template v-else>该标签下的笔记</template>
        </p>
      </header>

      <div v-if="loading" class="tag-view__loading">
        <n-spin :size="22" />
      </div>

      <EmptyState
        v-else-if="errorMsg"
        variant="error"
        :description="errorMsg"
      >
        <template #action>
          <n-button secondary @click="load(tag)">重试</n-button>
        </template>
      </EmptyState>

      <EmptyState
        v-else-if="!nodes.length"
        variant="no-result"
        :description="`没有笔记使用「${tag}」这个标签。`"
      >
        <template #action>
          <n-button secondary @click="backToTags">返回标签总览</n-button>
        </template>
      </EmptyState>

      <!-- The list scrolls on its own: the page itself is locked (base.css), so a
           tag with two hundred notes must not push the header off screen. -->
      <ul v-else class="tag-view__list">
        <li v-for="node in nodes" :key="node.id">
          <button class="tag-row" type="button" @click="open(node)">
            <span class="tag-row__icon" aria-hidden="true">
              {{ node.kind === "base" ? "表" : "文" }}
            </span>
            <span class="tag-row__body">
              <span class="tag-row__title">
                {{ node.title }}
                <span v-if="node.published_status !== 'published'" class="tag-row__draft">
                  草稿
                </span>
              </span>
              <span class="tag-row__meta">
                <span>{{ groupOf(node) }}</span>
                <span class="tag-row__sep">·</span>
                <span>{{ node.path }}</span>
              </span>
            </span>
            <span class="tag-row__right">
              <span v-if="node.is_starred" class="tag-row__star" aria-hidden="true">★</span>
              <span v-if="node.backlink_count" class="tag-row__bl">
                ↩{{ node.backlink_count }}
              </span>
              <span class="tag-row__date">{{ formatDate(node.updated_at) }}</span>
            </span>
          </button>
        </li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
/* Two nested boxes, and the split is deliberate. The outer one is the
   full-height, non-scrolling shell the locked page requires; the inner one holds
   the centred column and is what actually scrolls. Putting `max-width` and
   `overflow-y` on the same element would centre the SCROLLBAR with the column,
   which drifts as the viewport widens. */
.tag-view {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.tag-view__inner {
  max-width: 58rem;
  margin: 0 auto;
  padding: var(--sp-6) var(--sp-5) var(--sp-7);
}

.tag-view__head {
  margin-bottom: var(--sp-5);
  padding-bottom: var(--sp-4);
  border-bottom: 1px solid var(--c-border);
}

.tag-view__back {
  border: 0;
  background: none;
  color: var(--c-text-muted);
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-sm);
  padding: 0;
  margin-bottom: var(--sp-3);
}

.tag-view__back:hover {
  color: var(--c-accent);
}

.tag-view__title {
  margin: 0;
  font-size: var(--fs-2xl);
  font-weight: 680;
  letter-spacing: -0.015em;
  /* A long slash-separated tag must wrap rather than overflow the column. */
  overflow-wrap: anywhere;
}

.tag-view__hash {
  color: var(--c-accent);
  margin-right: 1px;
}

.tag-view__subtitle {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.tag-view__loading {
  display: grid;
  place-items: center;
  padding: var(--sp-7);
}

.tag-view__list {
  list-style: none;
  margin: 0;
  padding: 0;
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  overflow: hidden;
}

/* Row shape mirrors `.doc-row` in SpaceView on purpose: the same list of notes
   should look like the same list of notes wherever the reader meets it. */
.tag-row {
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

.tag-row:last-child {
  border-bottom: 0;
}

.tag-row:hover {
  background: var(--c-bg-hover);
}

.tag-row__icon {
  flex: none;
  font-size: var(--fs-base);
  opacity: 0.75;
}

.tag-row__body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.tag-row__title {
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

.tag-row__draft {
  flex: none;
  font-size: 10px;
  font-weight: 500;
  color: var(--c-warning);
  border: 1px solid color-mix(in srgb, var(--c-warning) 35%, transparent);
  border-radius: var(--r-sm);
  padding: 0 4px;
}

.tag-row__meta {
  display: flex;
  align-items: center;
  gap: var(--sp-1);
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  overflow: hidden;
}

.tag-row__meta > span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tag-row__sep {
  flex: none;
  opacity: 0.6;
}

.tag-row__right {
  flex: none;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.tag-row__star {
  color: var(--c-warning);
}

.tag-row__date {
  min-width: 5.5em;
  text-align: right;
}

@media (max-width: 640px) {
  .tag-row__date {
    display: none;
  }
}
</style>
