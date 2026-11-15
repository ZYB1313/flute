<script setup lang="ts">
/**
 * Tag cloud (B5).
 *
 * Counts come from the server, which computes them over the VISIBLE corpus only
 * -- never from the cached whole-vault column. That distinction is a security
 * property, not a presentation one: a hidden collection's size would otherwise
 * leak through an inflated count.
 *
 * Filtering is client-side and deliberately shallow: the tag list for one
 * library is small (tens, not thousands), and re-querying on every keystroke
 * would be slower than filtering in memory while offering nothing more.
 */
import { NButton, NSpin } from "naive-ui";
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import EmptyState from "@/components/common/EmptyState.vue";
import { useReaderStore } from "@/stores/reader";

const store = useReaderStore();
const router = useRouter();

const filter = ref("");
const loading = ref(false);

/**
 * Open one tag's note list.
 *
 * Navigates to a dedicated route rather than expanding inline: the list can be
 * long, it needs its own scroll region under the page-level scroll lock, and a
 * URL makes it shareable and back-button friendly.
 *
 * Args:
 *   name: the exact tag name, slash-separated names included.
 */
function openTag(name: string): void {
  if (!name) return;
  // Query, not params: hierarchical tags contain slashes, which a `:tag` path
  // segment cannot carry. See the `tag-detail` route.
  void router.push({ name: "tag-detail", query: { tag: name } });
}

/**
 * Font size scaled by usage, so the "cloud" shape is meaningful.
 *
 * Mapped onto a bounded range instead of proportional to count: a single
 * heavily-used tag would otherwise dwarf everything else into illegibility.
 */
const SIZES = [13, 15, 17, 20, 24];

const maxCount = computed(() =>
  store.tags.reduce((max, t) => Math.max(max, t.node_count), 1),
);

function sizeFor(count: number): number {
  const ratio = count / maxCount.value;
  const index = Math.min(SIZES.length - 1, Math.floor(ratio * SIZES.length));
  return SIZES[index] ?? SIZES[0];
}

const visibleTags = computed(() => {
  const needle = filter.value.trim().toLowerCase();
  if (!needle) return store.tags;
  return store.tags.filter((t) => t.name.toLowerCase().includes(needle));
});

/**
 * Tags grouped by their top-level segment.
 *
 * `数学/分析` and `数学/代数` share the `数学` root, and grouping by it mirrors
 * how the notes are actually organised -- a flat alphabetical list of slashed
 * paths hides that structure.
 */
const grouped = computed(() => {
  const buckets = new Map<string, typeof visibleTags.value>();
  for (const tag of visibleTags.value) {
    const root = tag.name.includes("/") ? tag.name.split("/")[0] : "未分组";
    if (!buckets.has(root)) buckets.set(root, []);
    buckets.get(root)?.push(tag);
  }
  return [...buckets.entries()].map(([root, tags]) => ({ root, tags }));
});

onMounted(async () => {
  loading.value = true;
  try {
    await store.loadTags();
  } finally {
    loading.value = false;
  }
});
</script>

<template>
  <div class="tags-view">
    <div class="tags-view__inner">
      <header class="tags-view__head">
        <h1 class="tags-view__title">标签</h1>
        <p class="tags-view__subtitle">
          按主题浏览文档。计数只统计你有权访问的内容。
        </p>
        <input
          v-model="filter"
          class="tags-view__filter"
          type="search"
          placeholder="筛选标签…"
          aria-label="筛选标签"
        />
      </header>

      <div v-if="loading" class="tags-view__loading">
        <n-spin :size="22" />
      </div>

      <EmptyState
        v-else-if="!store.tags.length"
        variant="empty"
        title="还没有标签"
        description="文档尚未标注标签。标签来自文档属性与正文中的标记。"
      />

      <EmptyState
        v-else-if="!visibleTags.length"
        variant="no-result"
        :description="`没有名称包含「${filter.trim()}」的标签。`"
      >
        <template #action>
          <n-button secondary @click="filter = ''">清除筛选</n-button>
        </template>
      </EmptyState>

      <div v-else class="tags-view__groups">
        <section v-for="group in grouped" :key="group.root" class="tag-group">
          <h2 class="tag-group__root">{{ group.root }}</h2>
          <ul class="tag-group__list">
            <li v-for="tag in group.tags" :key="tag.name">
              <!-- A real button, not a span: it navigates, so it must be focusable,
                   activate on Enter/Space, and announce itself as actionable. The
                   previous span had a pointer cursor but no handler at all, which
                   is exactly why "clicking a tag does nothing". -->
              <button
                class="tag-chip"
                type="button"
                :style="{ fontSize: `${sizeFor(tag.node_count)}px` }"
                :title="`查看「${tag.name}」下的 ${tag.node_count} 篇笔记`"
                @click="openTag(tag.name)"
              >
                <span class="tag-chip__name">{{ tag.name }}</span>
                <span class="tag-chip__count">{{ tag.node_count }}</span>
              </button>
            </li>
          </ul>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* Outer box is the full-height scroller the locked page requires; the inner box
   is the centred column. Splitting them keeps the scrollbar at the viewport edge
   instead of drifting with the column as the window widens. */
.tags-view {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.tags-view__inner {
  max-width: 58rem;
  margin: 0 auto;
  padding: var(--sp-6) var(--sp-5) var(--sp-7);
}

.tags-view__head {
  margin-bottom: var(--sp-5);
  padding-bottom: var(--sp-4);
  border-bottom: 1px solid var(--c-border);
}

.tags-view__title {
  margin: 0;
  font-size: var(--fs-2xl);
  font-weight: 680;
  letter-spacing: -0.015em;
}

.tags-view__subtitle {
  margin: var(--sp-2) 0 var(--sp-4);
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.tags-view__filter {
  width: min(320px, 100%);
  height: 34px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-family: inherit;
  font-size: var(--fs-sm);
}

.tags-view__filter:focus {
  outline: none;
  border-color: var(--c-accent);
}

.tags-view__loading {
  display: grid;
  place-items: center;
  padding: var(--sp-7);
}

.tags-view__groups {
  display: flex;
  flex-direction: column;
  gap: var(--sp-5);
}

.tag-group__root {
  margin: 0 0 var(--sp-3);
  font-size: var(--fs-sm);
  font-weight: 640;
  color: var(--c-text-faint);
  letter-spacing: 0.04em;
}

.tag-group__list {
  list-style: none;
  margin: 0;
  padding: var(--sp-4);
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-3);
  align-items: baseline;
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
}

/* Reset what a <button> brings by default. This element used to be a span, so
   without the reset it picks up the UA border, background and font -- the font
   especially, because buttons do not inherit `font-family`, and the cloud's
   size scaling would then be applied to the wrong typeface. */
.tag-chip {
  display: inline-flex;
  align-items: baseline;
  gap: var(--sp-1);
  padding: 0;
  border: 0;
  background: none;
  font-family: inherit;
  color: var(--c-accent);
  line-height: 1.4;
  cursor: pointer;
  border-radius: var(--r-sm);
  transition: color var(--t-fast);
}

.tag-chip:hover {
  color: var(--c-accent-hover);
  text-decoration: underline;
  text-underline-offset: 3px;
}

.tag-chip__count {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  background: var(--c-bg-sunken);
  border-radius: 999px;
  padding: 0 6px;
}
</style>
