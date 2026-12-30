<script setup lang="ts">
/**
 * v4.5.0 出题弹窗内容：选题源、题型、难度，再选书。
 *
 * * 按知识点：选书即出题；题型、难度默认「自动」（后端按覆盖面轮换）。
 * * 我的作业 / 试卷：先选书（自建库导入的 PDF、Word 也在这里），再选一页，可写题号，
 *   选「原题」照原题转写，选「同类题」换条件或数据出新题。
 * * 粘贴题目：把作业或试卷里的题目文字贴进来，再选这道题属于哪本书。
 *
 * 默认（按知识点 + 自动）时不带 options，与旧调用完全一致。
 */
import { NButton, NSpin } from "naive-ui";
import { computed, ref } from "vue";

import { toApiError } from "@/api/client";
import { getSpaceTree } from "@/api/content";
import type { NodeOut, SpaceOut } from "@/api/types";
import type { SolveGenerateOptions } from "@/api/solve";

const props = defineProps<{
  spaces: SpaceOut[];
  loading?: boolean;
  /** 书目按钮的 data-test 前缀，沿用各页原有的写法。 */
  testPrefix: string;
  pickedSlug?: string | null;
}>();
const emit = defineEmits<{ generate: [slug: string, options?: SolveGenerateOptions] }>();

type Origin = "book" | "page" | "paste";
const origin = ref<Origin>("book");
const problemType = ref<NonNullable<SolveGenerateOptions["problem_type"]>>("auto");
const difficulty = ref<NonNullable<SolveGenerateOptions["difficulty"]>>("auto");
const sourceKind = ref<"original" | "variant">("original");
const pasteText = ref("");
const pick = ref("");

const pageSlug = ref<string | null>(null);
const pages = ref<NodeOut[]>([]);
const pagesLoading = ref(false);
const pagesError = ref<string | null>(null);
const pageQuery = ref("");
const pageId = ref<string | null>(null);

const ORIGINS = [
  ["book", "按知识点"],
  ["page", "我的作业 / 试卷"],
  ["paste", "粘贴题目"],
] as const;

function setOrigin(next: Origin): void {
  origin.value = next;
  pageSlug.value = null;
}

const TYPES = [
  ["auto", "自动"],
  ["calc", "计算"],
  ["proof", "证明"],
  ["synthesis", "综合"],
  ["application", "应用"],
] as const;
const LEVELS = [
  ["auto", "自动"],
  ["basic", "基础"],
  ["medium", "中档"],
  ["hard", "提高"],
] as const;

/** 标题像作业或试卷的页排在前面。 */
const PAPER_RE = /作业|试卷|真题|考试|期末|期中|测验|习题|练习|模拟|卷/;
const shownPages = computed(() => {
  const q = pageQuery.value.trim();
  const list = pages.value.filter((n) => !q || n.title.includes(q) || n.path.includes(q));
  return [...list].sort((a, b) => Number(PAPER_RE.test(b.title)) - Number(PAPER_RE.test(a.title)));
});

function isPaper(node: NodeOut): boolean {
  return PAPER_RE.test(node.title);
}

async function openBook(slug: string): Promise<void> {
  pageSlug.value = slug;
  pageId.value = null;
  pages.value = [];
  pagesError.value = null;
  pagesLoading.value = true;
  try {
    const tree = await getSpaceTree(slug);
    pages.value = tree.nodes.filter((n) => n.kind === "md");
  } catch (err) {
    pagesError.value = toApiError(err).message;
  } finally {
    pagesLoading.value = false;
  }
}

function bookOptions(): SolveGenerateOptions | undefined {
  if (problemType.value === "auto" && difficulty.value === "auto") return undefined;
  return { problem_type: problemType.value, difficulty: difficulty.value };
}

function onBook(slug: string): void {
  if (origin.value === "book") emit("generate", slug, bookOptions());
  else if (origin.value === "page") void openBook(slug);
  else if (pasteReady.value) {
    emit("generate", slug, {
      origin: sourceKind.value,
      source_text: pasteText.value.trim(),
      ...(pick.value.trim() ? { source_pick: pick.value.trim() } : {}),
    });
  }
}

const pasteReady = computed(() => pasteText.value.trim().length >= 8);

function onPageGenerate(): void {
  if (!pageSlug.value || !pageId.value) return;
  emit("generate", pageSlug.value, {
    origin: sourceKind.value,
    source_node_id: pageId.value,
    ...(pick.value.trim() ? { source_pick: pick.value.trim() } : {}),
  });
}

const bookHint = computed(() => {
  if (origin.value === "page") return "先选书。自建库里导入的作业、试卷 PDF 或 Word 也在这里。";
  if (origin.value === "paste") return pasteReady.value ? "这道题属于哪本书？点一下就出题。" : "先把题目贴进上面的框里。";
  return "点一本书就出题；题型、难度选「自动」时会整本书轮着出。";
});

defineExpose({ origin });
</script>

<template>
  <div class="gp" data-test="generate-picker">
    <div class="gp__tabs" role="tablist" aria-label="题从哪来">
      <button
        v-for="[key, label] in ORIGINS"
        :key="key"
        type="button"
        role="tab"
        class="gp__tab"
        :class="{ 'gp__tab--on': origin === key }"
        :aria-selected="origin === key"
        :data-test="`gp-origin-${key}`"
        @click="setOrigin(key)"
      >
        {{ label }}
      </button>
    </div>

    <template v-if="origin === 'book'">
      <div class="gp__row">
        <span class="gp__label">题型</span>
        <button
          v-for="[key, label] in TYPES"
          :key="key"
          type="button"
          class="gp__chip"
          :class="{ 'gp__chip--on': problemType === key }"
          :data-test="`gp-type-${key}`"
          @click="problemType = key"
        >
          {{ label }}
        </button>
      </div>
      <div class="gp__row">
        <span class="gp__label">难度</span>
        <button
          v-for="[key, label] in LEVELS"
          :key="key"
          type="button"
          class="gp__chip"
          :class="{ 'gp__chip--on': difficulty === key }"
          :data-test="`gp-level-${key}`"
          @click="difficulty = key"
        >
          {{ label }}
        </button>
      </div>
    </template>

    <template v-else>
      <textarea
        v-if="origin === 'paste'"
        v-model="pasteText"
        class="gp__paste"
        rows="5"
        maxlength="6000"
        placeholder="把作业或试卷里的题目贴进来，公式可以用 LaTeX，如 $\int_0^1 x^2\,dx$"
        data-test="gp-paste"
      />
      <div class="gp__row">
        <span class="gp__label">出成</span>
        <button
          type="button"
          class="gp__chip"
          :class="{ 'gp__chip--on': sourceKind === 'original' }"
          data-test="gp-kind-original"
          @click="sourceKind = 'original'"
        >
          原题
        </button>
        <button
          type="button"
          class="gp__chip"
          :class="{ 'gp__chip--on': sourceKind === 'variant' }"
          data-test="gp-kind-variant"
          @click="sourceKind = 'variant'"
        >
          同类新题
        </button>
        <input
          v-model="pick"
          class="gp__pick"
          maxlength="40"
          placeholder="题号（可不填），如 第 3 题"
          data-test="gp-pick"
        />
      </div>
    </template>

    <template v-if="origin === 'page' && pageSlug">
      <div class="gp__pages-head">
        <button type="button" class="gp__back" data-test="gp-back" @click="pageSlug = null">← 换一本书</button>
        <input v-model="pageQuery" class="gp__search" placeholder="找一页" data-test="gp-page-search" />
      </div>
      <NSpin v-if="pagesLoading" class="gp__spin" />
      <p v-else-if="pagesError" class="gp__empty">{{ pagesError }}</p>
      <p v-else-if="shownPages.length === 0" class="gp__empty">这本书里没有可选的页。</p>
      <ul v-else class="gp__pages">
        <li v-for="node in shownPages" :key="node.id">
          <button
            type="button"
            class="gp__page"
            :class="{ 'gp__page--on': pageId === node.id }"
            :data-test="`gp-page-${node.id}`"
            @click="pageId = node.id"
          >
            <span class="gp__page-title">{{ node.title }}</span>
            <span v-if="isPaper(node)" class="gp__tag">作业 / 试卷</span>
          </button>
        </li>
      </ul>
      <NButton
        type="primary"
        block
        :disabled="!pageId"
        data-test="gp-page-generate"
        @click="onPageGenerate"
      >
        {{ sourceKind === "original" ? "照这一页出原题" : "照这一页出同类题" }}
      </NButton>
    </template>

    <template v-else>
      <p class="gp__hint">{{ bookHint }}</p>
      <NSpin v-if="props.loading" class="gp__spin" />
      <p v-else-if="props.spaces.length === 0" class="gp__empty">
        还没有可用的书籍，先去首页创建或导入知识库。
      </p>
      <ul v-else class="gp__list">
        <li v-for="space in props.spaces" :key="space.slug">
          <button
            type="button"
            class="gp__item"
            :class="{ 'gp__item--picked': pickedSlug === space.slug }"
            :disabled="origin === 'paste' && !pasteReady"
            :data-test="`${testPrefix}-${space.slug}`"
            @click="onBook(space.slug)"
          >
            <span class="gp__name">{{ space.name }}</span>
            <span class="gp__count">{{ space.node_count }} 个节点</span>
          </button>
        </li>
      </ul>
    </template>
  </div>
</template>

<style scoped>
.gp {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.gp__tabs {
  display: flex;
  gap: 4px;
  padding: 4px;
  border-radius: 12px;
  background: var(--c-bg-sunken);
}

.gp__tab {
  flex: 1;
  min-height: 36px;
  border: 0;
  border-radius: 9px;
  background: transparent;
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.gp__tab--on {
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-weight: 650;
  box-shadow: 0 1px 3px color-mix(in srgb, var(--c-text) 12%, transparent);
}

.gp__row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.gp__label {
  width: 2.6em;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.gp__chip {
  min-height: 32px;
  padding: 0 12px;
  border: 1px solid var(--c-border);
  border-radius: 999px;
  background: transparent;
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.gp__chip--on {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-weight: 650;
}

.gp__paste,
.gp__pick,
.gp__search {
  border: 1px solid var(--c-border);
  border-radius: 10px;
  background: var(--c-bg);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
}

.gp__paste {
  width: 100%;
  padding: var(--sp-2);
  resize: vertical;
  line-height: var(--lh-prose);
}

.gp__pick {
  flex: 1;
  min-width: 9em;
  min-height: 32px;
  padding: 0 10px;
}

.gp__hint,
.gp__empty {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.gp__spin {
  margin: var(--sp-3) auto;
}

.gp__list,
.gp__pages {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.gp__pages {
  max-height: 260px;
  overflow-y: auto;
}

.gp__item,
.gp__page {
  width: 100%;
  min-height: 44px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid transparent;
  border-radius: 10px;
  background: var(--c-bg-sunken);
  color: var(--c-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.gp__item:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.gp__item:not(:disabled):hover,
.gp__page:hover,
.gp__item--picked,
.gp__page--on {
  border-color: var(--c-accent);
}

.gp__page--on {
  background: var(--c-accent-soft);
}

.gp__name,
.gp__page-title {
  font-weight: 650;
}

.gp__count {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.gp__tag {
  flex: none;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: var(--fs-xs);
}

.gp__pages-head {
  display: flex;
  gap: var(--sp-2);
}

.gp__back {
  border: 0;
  background: transparent;
  color: var(--c-accent);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.gp__search {
  flex: 1;
  min-height: 32px;
  padding: 0 10px;
}
</style>
