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
import type { TreeOption } from "naive-ui";
import { NTree } from "naive-ui";
import { computed, h } from "vue";
import { useRouter } from "vue-router";

import { useReaderStore, type TreeNode } from "@/stores/reader";

const store = useReaderStore();
const router = useRouter();

/**
 * 每种节点类型的字形。
 *
 * 用单字文本标签而不是 emoji：emoji 在 Windows/苹果/安卓上是三套不同的彩色
 * 图形，无法与站点配色统一，在深色底上也过于跳脱。文本标签继承主题色，
 * 跨平台一致，且「文/表/图」比图形更直接地说明这是什么类型的文件。
 */
const KIND_ICON: Record<string, string> = {
  folder: "目",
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
  const children: ReturnType<typeof h>[] = [
    h(
      "span",
      { class: "tree-row__icon", "aria-hidden": "true" },
      KIND_ICON[node?.kind ?? "md"] ?? KIND_ICON.md,
    ),
    h("span", { class: "tree-row__label" }, label),
  ];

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

function handleUpdateExpanded(keys: Array<string | number>): void {
  store.expandedKeys = keys.map(String);
}
</script>

<template>
  <div class="file-tree">
    <n-tree
      v-if="options.length"
      :data="options"
      :selected-keys="selectedKeys"
      :expanded-keys="store.expandedKeys"
      :render-label="renderLabel"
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
  border: 1px solid var(--c-border);
  color: var(--c-text-faint);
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
