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
import { NButton, NSelect, NSpin } from "naive-ui";
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import EmptyState from "@/components/common/EmptyState.vue";
import { useReaderStore } from "@/stores/reader";

const store = useReaderStore();
const router = useRouter();

const filter = ref("");
const loading = ref(false);

/**
 * v2.0.6 需求9：分书籍词云。null = 全部书籍（默认，保持旧行为）；
 * 选中一本书后由服务端把计数收窄到该书可见笔记，前端不自行过滤可见性。
 */
const selectedSpace = ref<string | null>(null);

/** 下拉选项：全部书籍 + 每本可见书。 */
const spaceOptions = computed(() => [
  { value: "", label: "全部书籍" },
  ...store.spaces.map((s) => ({ value: s.slug, label: s.name })),
]);

/** 重新拉取当前选择下的词云（书名列表为空时顺带补拉一次）。 */
async function reloadCloud(): Promise<void> {
  loading.value = true;
  try {
    await store.loadTags(selectedSpace.value ?? undefined);
  } finally {
    loading.value = false;
  }
}

/**
 * 切换书籍：空值回到全部书籍；同值忽略。切换后清掉文字筛选，
 * 避免旧书的筛选词把新书的云筛成「无结果」的假象。
 */
function onSpaceChange(value: string | null): void {
  const next = value || null;
  if (next === selectedSpace.value) return;
  selectedSpace.value = next;
  filter.value = "";
  void reloadCloud();
}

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
  // v2.0.6 需求9：选了书就带上 space，详情页只列该书笔记，与云上计数一致。
  const query: Record<string, string> = { tag: name };
  if (selectedSpace.value) query.space = selectedSpace.value;
  void router.push({ name: "tag-detail", query });
}

/**
 * Font size scaled by usage, so the "cloud" shape is meaningful.
 *
 * 1.2.1 需求4：对数映射 + 更宽字号带。线性分桶会让绝大多数低频词挤在最小档、
 * 大小差异看不出；log 压缩头部极值的同时拉开中低频梯度（12→32px）。
 */
const WEIGHTS = [450, 500, 560, 640, 720];
const FONT_MIN = 12;
const FONT_MAX = 32;

/**
 * 水标签黑名单（1.2.1 需求4）：笔记类型/学科大类这类「每篇都挂」的父级领域词，
 * 进云只会霸占字号、淹没真正有区分度的主题词。仍可在筛选框搜到、详情页可达。
 */
const WATER_TAGS = new Set([
  "概念笔记",
  "高等数学",
  "线性代数",
  "概率论",
  "数理统计",
  "大学物理",
  "笔记",
  "学习",
  "数学",
  "物理",
  "化学",
]);

function isWaterTag(name: string): boolean {
  const base = name.split("/").pop() ?? name;
  return WATER_TAGS.has(name) || WATER_TAGS.has(base);
}

const cloudSource = computed(() => store.tags.filter((t) => !isWaterTag(t.name)));

const maxCount = computed(() =>
  cloudSource.value.reduce((max, t) => Math.max(max, t.node_count), 1),
);

/** 热度档 0–4：字重/色档共用；字号走连续对数映射。 */
function levelFor(count: number): number {
  const ratio = Math.log1p(count) / Math.log1p(maxCount.value);
  return Math.min(WEIGHTS.length - 1, Math.floor(ratio * WEIGHTS.length));
}

function sizeFor(count: number): number {
  const ratio = Math.log1p(count) / Math.log1p(maxCount.value);
  return Math.round(FONT_MIN + (FONT_MAX - FONT_MIN) * ratio);
}

/** 确定性微旋转：词云观感，幅度克制保证可读与可点（±3°）。 */
function tiltFor(name: string): number {
  let hash = 0;
  for (const ch of name) hash = (hash * 31 + ch.charCodeAt(0)) % 997;
  return (hash % 7) - 3;
}

/** 确定性纵向抖动：打破基线对齐的整齐感，让云面轮廓松散自然。 */
function dyFor(name: string): number {
  let hash = 7;
  for (const ch of name) hash = (hash * 33 + ch.charCodeAt(0)) % 991;
  return (hash % 9) - 4;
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
  if (!needle) return cloudSource.value;
  return cloudSource.value.filter((t) => t.name.toLowerCase().includes(needle));
});

onMounted(async () => {
  // 书目供选择器用；已加载过（如从首页进来）就不重复请求。
  const spacesReady = store.spaces.length ? Promise.resolve() : store.loadSpaces();
  await Promise.all([spacesReady, reloadCloud()]);
});
</script>

<template>
  <div class="tags-view">
    <div class="tags-view__inner">
      <header class="tags-view__head">
        <h1 class="tags-view__title">标签</h1>
        <!-- v2.0.6 需求9：分书籍选择。默认全部书籍；选书后计数与详情页同书。 -->
        <div class="tags-view__controls">
          <NSelect
            class="tags-view__space"
            data-test="tags-space"
            :value="selectedSpace ?? ''"
            :options="spaceOptions"
            :consistent-menu-width="false"
            aria-label="选择书籍"
            @update:value="onSpaceChange"
          />
          <input
            v-model="filter"
            class="tags-view__filter"
            type="search"
            placeholder="筛选标签…"
            aria-label="筛选标签"
          />
        </div>
      </header>

      <div v-if="loading" class="tags-view__loading">
        <n-spin :size="22" />
      </div>

      <EmptyState
        v-else-if="!cloudSource.length"
        variant="empty"
        title="还没有标签"
        :description="
          selectedSpace
            ? '这本书的可见笔记还没有标签（或都被归入了领域大类词）。换一本书或选「全部书籍」看看。'
            : '文档尚未标注标签。标签来自文档属性与正文中的标记。'
        "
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
            transform: `rotate(${tiltFor(tag.name)}deg) translateY(${dyFor(tag.name)}px)`,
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

/* v2.0.6 需求9：书籍选择 + 文字筛选同一行；窄屏（平板竖屏/手机）纵排不挤压。 */
.tags-view__controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-3);
}

.tags-view__space {
  width: 200px;
  max-width: 100%;
}

.tags-view__filter {
  width: min(320px, 100%);
  height: 34px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-family: inherit;
  font-size: var(--fs-sm);
  box-shadow: var(--nm-raised-sm);
}

@media (max-width: 640px) {
  .tags-view__controls {
    flex-direction: column;
    align-items: stretch;
  }
  .tags-view__space,
  .tags-view__filter {
    width: 100%;
  }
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

/* v1.8 词云面；1.2.1 需求4：两端对齐取代逐行居中——居中换行会让整云收拢成
   中心辐射的圆形；space-between 让行缘参差、轮廓松散，配合字号对数映射与
   纵向抖动形成真正的云状混排。 */
.tag-cloud {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: baseline;
  gap: var(--sp-4) var(--sp-5);
  padding: var(--sp-6) var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised-sm);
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
  box-shadow: var(--nm-inset-sm);
}
</style>
