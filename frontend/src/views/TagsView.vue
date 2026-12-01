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
const SIZES = [13, 15, 18, 22, 28];
const WEIGHTS = [450, 500, 560, 640, 720];

const maxCount = computed(() =>
  store.tags.reduce((max, t) => Math.max(max, t.node_count), 1),
);

/** 热度档 0–4：字号/字重/色档共用，词云的「大小即热度」才成立。 */
function levelFor(count: number): number {
  const ratio = count / maxCount.value;
  return Math.min(SIZES.length - 1, Math.floor(ratio * SIZES.length));
}

function sizeFor(count: number): number {
  return SIZES[levelFor(count)] ?? SIZES[0];
}

/** 确定性微旋转：词云观感，幅度克制保证可读与可点。 */
function tiltFor(name: string): number {
  let hash = 0;
  for (const ch of name) hash = (hash * 31 + ch.charCodeAt(0)) % 997;
  return (hash % 5) - 2;
}

/** 云面顺序：按名称哈希打散，热度大小交错形成云的形状（确定性，不随渲染抖动）。 */
const cloudTags = computed(() =>
  [...visibleTags.value].sort((a, b) => {
    const ha = tiltFor(a.name) * 31 + a.name.length;
    const hb = tiltFor(b.name) * 31 + b.name.length;
    return ha - hb || a.name.localeCompare(b.name);
  }),
);

const visibleTags = computed(() => {
  const needle = filter.value.trim().toLowerCase();
  if (!needle) return store.tags;
  return store.tags.filter((t) => t.name.toLowerCase().includes(needle));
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
          按主题浏览文档。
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

      <!-- v1.8：词云面。大小/字重/色档映射热度，混排成云；每个词仍是真按钮。 -->
      <div v-else class="tag-cloud" data-test="tag-cloud">
        <button
          v-for="tag in cloudTags"
          :key="tag.name"
          class="tag-chip"
          type="button"
          :data-level="levelFor(tag.node_count)"
          :style="{
            fontSize: `${sizeFor(tag.node_count)}px`,
            fontWeight: WEIGHTS[levelFor(tag.node_count)],
            transform: `rotate(${tiltFor(tag.name)}deg)`,
          }"
          :title="`查看「${tag.name}」下的 ${tag.node_count} 篇笔记`"
          @click="openTag(tag.name)"
        >
          <span class="tag-chip__name">{{ tag.name }}</span>
          <span class="tag-chip__count">{{ tag.node_count }}</span>
        </button>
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

/* v1.8 词云面：居中混排、基线对齐，大小交错形成云的轮廓。 */
.tag-cloud {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  align-items: baseline;
  gap: var(--sp-3) var(--sp-4);
  padding: var(--sp-6) var(--sp-4);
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
  padding: 2px 4px;
  border: 0;
  background: none;
  font-family: inherit;
  color: var(--c-accent);
  line-height: 1.4;
  cursor: pointer;
  border-radius: var(--r-sm);
  transition:
    color var(--t-fast),
    scale 200ms cubic-bezier(0.22, 1, 0.36, 1);
}

/* 热度色档：越热越亮越实，越冷越淡（仍保持可读对比）。 */
.tag-chip[data-level="0"] {
  color: color-mix(in srgb, var(--c-accent) 52%, var(--c-text-muted));
}
.tag-chip[data-level="1"] {
  color: color-mix(in srgb, var(--c-accent) 70%, var(--c-text-muted));
}
.tag-chip[data-level="2"] {
  color: color-mix(in srgb, var(--c-accent) 85%, var(--c-text));
}
.tag-chip[data-level="3"] {
  color: var(--c-accent);
}
.tag-chip[data-level="4"] {
  color: var(--c-accent-hover);
}

.tag-chip:hover {
  color: var(--c-accent-hover);
  text-decoration: underline;
  text-underline-offset: 3px;
  scale: 1.07;
}

.tag-chip:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

@media (prefers-reduced-motion: reduce) {
  .tag-chip {
    transition: none;
  }
  .tag-chip:hover {
    scale: 1;
  }
}

.tag-chip__count {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  background: var(--c-bg-sunken);
  border-radius: 999px;
  padding: 0 6px;
}
</style>
