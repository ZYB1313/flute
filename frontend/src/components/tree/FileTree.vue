<script setup lang="ts">
/**
 * The document tree (B1).
 *
 * Renders the store's assembled hierarchy through Naive UI's `n-tree`, which
 * virtualises rows -- that is what makes a several-thousand-node library usable
 * instead of a wall of DOM. We hand it `key`/`label`/`children` only and look
 * everything else (kind, star state, backlink count) up by key when rendering a
 * row, rather than stuffing extra fields into the tree data: Naive UI's
 * `TreeOption` type does not promise to carry unknown properties through its
 * internal copying.
 *
 * Selection is one-way from the URL: the tree highlights `activeNodeId`, and
 * clicking a document navigates. The store never treats tree selection as the
 * source of truth, so a browser back/forward still lands on the right row.
 */
import type { TreeInst, TreeOption } from "naive-ui";
import { NTree } from "naive-ui";
import { computed, h, nextTick, ref, watch } from "vue";
import { useRouter } from "vue-router";

import { useReaderStore, type TreeNode } from "@/stores/reader";

const store = useReaderStore();
const router = useRouter();

/** n-tree 实例，用来调它自带的 scrollTo（虚拟滚动下必须走它，不能自己滚 DOM）。 */
const treeRef = ref<TreeInst | null>(null);

/**
 * 每种节点类型的字形。
 *
 * 用单字文本标签而不是 emoji：emoji 在 Windows/苹果/安卓上是三套不同的彩色
 * 图形，无法与站点配色统一，在深色底上也过于跳脱。文本标签继承主题色，
 * 跨平台一致，且「文/表/图」比图形更直接地说明这是什么类型的文件。
 *
 * **文件夹不给字形**。它已经有展开箭头表明层级，再顶一个「目」字既是噪音，
 * 又让「数学分析」看起来像「目数学分析」。留空即可。
 */
const KIND_ICON: Record<string, string> = {
  folder: "",
  md: "文",
  base: "表",
  asset: "图",
};

/**
 * Index of node id -> row data, for the label renderer.
 *
 * Rebuilt whenever the flat list changes, which is once per library load.
 */
const byKey = computed<Map<string, TreeNode>>(() => {
  const map = new Map<string, TreeNode>();
  const walk = (nodes: TreeNode[]): void => {
    for (const n of nodes) {
      map.set(n.key, n);
      if (n.children.length) walk(n.children);
    }
  };
  walk(store.tree);
  return map;
});

/** Convert the store's tree into Naive UI tree options. */
const options = computed<TreeOption[]>(() => {
  const convert = (nodes: TreeNode[]): TreeOption[] =>
    nodes.map((n) => ({
      key: n.key,
      label: n.title,
      // A folder with no visible children must not show an expand caret; an
      // empty `children: []` would render as expandable-into-nothing.
      children: n.kind === "folder" && n.children.length ? convert(n.children) : undefined,
      isLeaf: n.kind !== "folder",
    }));
  return convert(store.tree);
});

const selectedKeys = computed<string[]>(() =>
  store.activeNodeId ? [store.activeNodeId] : [],
);

/**
 * Render one row: kind glyph, title, then star and backlink badges.
 *
 * Uses `h()` because a template cannot be injected into Naive UI's render
 * prop. Text is passed as children rather than interpolated into an HTML
 * string, so titles cannot inject markup.
 */
function renderLabel({ option }: { option: TreeOption }) {
  const key = String(option.key ?? "");
  const node = byKey.value.get(key);
  const label = String(option.label ?? "");
  const children: ReturnType<typeof h>[] = [];
  const glyph = KIND_ICON[node?.kind ?? "md"] ?? KIND_ICON.md;
  // 文件夹的字形为空，此时**不渲染**这个 span：留一个空元素会占掉字宽，
  // 文件夹名反而比文档名更靠右，层级看起来是错的。
  if (glyph) {
    children.push(h("span", { class: "tree-row__icon", "aria-hidden": "true" }, glyph));
  }
  children.push(h("span", { class: "tree-row__label" }, label));

  if (node) {
    // A draft is only ever visible to an administrator (F2), and it needs to be
    // distinguishable from published content at a glance in that case.
    if (node.raw.published_status !== "published") {
      children.push(h("span", { class: "tree-row__badge tree-row__badge--draft" }, "草稿"));
    }
    if (node.backlinkCount > 0) {
      children.push(
        h("span", { class: "tree-row__badge", title: `${node.backlinkCount} 条反链` }, `↩${node.backlinkCount}`),
      );
    }
    if (node.isStarred) {
      children.push(h("span", { class: "tree-row__star", title: "已收藏" }, "★"));
    }
  }

  return h("span", { class: "tree-row" }, children);
}

function handleUpdateSelected(keys: Array<string | number>): void {
  const key = keys[0];
  if (key === undefined) return;
  const node = byKey.value.get(String(key));
  // Clicking a folder expands it; it has no document to open.
  if (!node || node.kind === "folder") return;
  if (store.currentSpaceSlug) {
    void router.push({
      name: "doc",
      params: { slug: store.currentSpaceSlug, nodeId: node.key },
    });
  }
}

/**
 * 行级点击：文件夹**整行**点击即展开/收起（不再只有三角箭头能展开）。
 *
 * 箭头点击由 n-tree 自己处理并发出 update:expanded-keys，事件仍会冒泡到
 * 行——这里必须识别箭头来源并跳过，否则同一次点击被翻转两次等于没点。
 */
function nodeProps({ option }: { option: TreeOption }) {
  return {
    onClick: (e: MouseEvent) => {
      const key = String(option.key ?? "");
      const node = byKey.value.get(key);
      if (!node || node.kind !== "folder") return;
      const target = e.target as HTMLElement | null;
      if (target?.closest?.(".n-tree-node-switcher")) return;
      store.expandedKeys = store.expandedKeys.includes(key)
        ? store.expandedKeys.filter((k) => k !== key)
        : [...store.expandedKeys, key];
    },
  };
}

function handleUpdateExpanded(keys: Array<string | number>): void {
  store.expandedKeys = keys.map(String);
}

/**
 * 当前文档变化时，把目录树滚到它那一行。
 *
 * 分两步且顺序不能反：先展开祖先文件夹，等 Vue 把新展开的行渲染出来，
 * 再调 scrollTo。反过来做的话目标行还不存在于虚拟列表里，滚动会落空。
 *
 * 树是虚拟滚动的，几千个节点里只有可视区的行有 DOM，所以不能用
 * querySelector + scrollIntoView —— 目标行大概率压根没被渲染。必须用
 * n-tree 自己的 scrollTo，它按 key 算偏移。
 *
 * immediate: 首次进入文档页时 activeNodeId 已经有值，也要定位一次。
 */
watch(
  () => store.activeNodeId,
  async (nodeId) => {
    if (!nodeId) return;
    store.revealNode(nodeId);
    await nextTick();
    treeRef.value?.scrollTo({ key: nodeId });
  },
  { immediate: true },
);

/**
 * 树数据晚于 activeNodeId 到达时（直接粘贴文档链接进浏览器的情形），
 * 补一次定位。只监听长度而不是整个数组，避免每次收藏变更都重滚一遍。
 */
watch(
  () => store.flatNodes.length,
  async (len) => {
    if (!len || !store.activeNodeId) return;
    store.revealNode(store.activeNodeId);
    await nextTick();
    treeRef.value?.scrollTo({ key: store.activeNodeId });
  },
);
</script>

<template>
  <div class="file-tree">
    <n-tree
      v-if="options.length"
      ref="treeRef"
      :data="options"
      :selected-keys="selectedKeys"
      :expanded-keys="store.expandedKeys"
      :render-label="renderLabel"
      :node-props="nodeProps"
      :cancelable="false"
      block-line
      selectable
      virtual-scroll
      class="file-tree__tree"
      @update:selected-keys="handleUpdateSelected"
      @update:expanded-keys="handleUpdateExpanded"
    />
    <p v-else class="file-tree__empty">该知识库下暂无可见文档。</p>
  </div>
</template>

<style scoped>
.file-tree {
  height: 100%;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.file-tree__tree {
  flex: 1;
  min-height: 0;
  padding: var(--sp-2) var(--sp-2) var(--sp-5);
}

.file-tree__empty {
  padding: var(--sp-5);
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-faint);
  text-align: center;
}

/* The row content lives outside the scoped component (rendered by h()), so
   :deep() is required for these to reach it. */
.file-tree :deep(.tree-row) {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  max-width: 100%;
  min-width: 0;
}

.file-tree :deep(.tree-row__icon) {
  flex: none;
  font-size: var(--fs-sm);
  opacity: 0.8;
}

.file-tree :deep(.tree-row__label) {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--fs-sm);
}

.file-tree :deep(.tree-row__badge) {
  flex: none;
  font-size: 10px;
  line-height: 1.5;
  padding: 0 4px;
  border-radius: var(--r-sm);
  background: var(--c-bg-sunken);
  border: 1px solid transparent;
  color: var(--c-text-faint);
  box-shadow: var(--nm-inset-sm);
}

.file-tree :deep(.tree-row__badge--draft) {
  color: var(--c-warning);
  border-color: color-mix(in srgb, var(--c-warning) 35%, transparent);
}

.file-tree :deep(.tree-row__star) {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--c-warning);
}
</style>
