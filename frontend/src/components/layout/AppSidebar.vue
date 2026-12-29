<script setup lang="ts">
/**
 * Left sidebar: the document tree, plus a starred shortcut list (B1).
 *
 * The starred list is derived from the already-loaded flat tree rather than a
 * second request -- stars are per-viewer state the server puts on every node
 * row, so filtering locally is free and cannot disagree with the tree.
 *
 * On narrow viewports the sidebar becomes an overlay drawer (B11) driven by the
 * store's `sidebarCollapsed` flag; the layout owns the toggle button.
 */
import { NSpin } from "naive-ui";
import { computed } from "vue";
import { useRouter } from "vue-router";

import BottomSheet from "@/components/common/BottomSheet.vue";
import EmptyState from "@/components/common/EmptyState.vue";
import FileTree from "@/components/tree/FileTree.vue";
import { useViewport } from "@/composables/useViewport";
import { useReaderStore } from "@/stores/reader";
import { useUiStore } from "@/stores/ui";

const store = useReaderStore();
const ui = useUiStore();
const router = useRouter();
const { isCompact } = useViewport();

/**
 * 单击收藏项：直接打开这篇文档的正文。
 *
 * 之前这里只调 `store.openDoc`，它仅设置 activeNodeId 并拉取正文数据，
 * **不做路由跳转**。停在收藏页或首页时，正文没有承载它的路由视图，用户
 * 看到的就是「点了没反应」。所以必须走和目录树一致的 doc 路由。
 *
 * 小屏下顺手收起抽屉，否则正文被抽屉盖住，同样像是没反应。
 */
function openStarred(nodeId: string): void {
  const slug = store.currentSpace?.slug;
  if (!slug) return;
  void router.push({ name: "doc", params: { slug, nodeId } });
  if (isCompact.value) {
    ui.sidebarCollapsed = true;
  }
}

/**
 * 小屏：底部抽屉的开合。
 *
 * 沿用 `sidebarCollapsed` 这一个开关而不是新增字段 —— 顶栏与布局的
 * 切换按钮已经在读写它，另起一个字段会出现「按钮显示已展开、抽屉却是关的」。
 * 语义取反：collapsed=false 即展开。
 */
const sheetOpen = computed({
  get: () => !ui.sidebarCollapsed,
  set: (value: boolean) => {
    ui.sidebarCollapsed = !value;
  },
});

const starred = computed(() =>
  store.flatNodes.filter((n) => n.is_starred && n.kind !== "folder"),
);

const totals = computed(() => {
  const docs = store.flatNodes.filter((n) => n.kind === "md" || n.kind === "base").length;
  return { docs };
});
</script>

<template>
  <!-- 小屏（K5）：整块侧边栏内容进底部抽屉；宽屏仍是左栏。
       用同一个 <aside> 承载内容、只切换它的外壳，避免两份模板各写一遍
       导致「收藏区在抽屉里漏掉」这类漂移。 -->
  <BottomSheet
    v-if="isCompact"
    v-model:open="sheetOpen"
    :title="store.currentSpace?.name || '文档'"
    max-height="78vh"
    test-id="sidebar-sheet"
  >
    <div class="sidebar sidebar--in-sheet">
      <div v-if="starred.length" class="sidebar__section">
        <div class="sidebar__head">
          <span>已收藏</span>
          <span class="sidebar__count">{{ starred.length }}</span>
        </div>
        <button
          v-for="node in starred"
          :key="node.id"
          class="sidebar__star-row"
          :class="{ 'sidebar__star-row--active': node.id === store.activeNodeId }"
          type="button"
          @click="openStarred(node.id)"
        >
          <span class="sidebar__star-mark" aria-hidden="true">★</span>
          <span class="sidebar__star-title">{{ node.title }}</span>
        </button>
      </div>

      <div class="sidebar__section sidebar__section--grow">
        <div class="sidebar__scroll">
          <div v-if="store.treeLoading" class="sidebar__loading">
            <n-spin :size="18" />
          </div>
          <EmptyState v-else-if="store.error" variant="error" :description="store.error" />
          <EmptyState v-else-if="!store.flatNodes.length" variant="empty" />
          <FileTree v-else />
        </div>
      </div>
    </div>
  </BottomSheet>

  <aside v-else class="sidebar" :class="{ 'sidebar--collapsed': ui.sidebarCollapsed }">
    <div v-if="starred.length" class="sidebar__section">
      <div class="sidebar__head">
        <span>已收藏</span>
        <span class="sidebar__count">{{ starred.length }}</span>
      </div>
      <button
        v-for="node in starred"
        :key="node.id"
        class="sidebar__star-row"
        :class="{ 'sidebar__star-row--active': node.id === store.activeNodeId }"
        type="button"
        @click="openStarred(node.id)"
      >
        <span class="sidebar__star-mark" aria-hidden="true">★</span>
        <span class="sidebar__star-title">{{ node.title }}</span>
      </button>
    </div>

    <div class="sidebar__section sidebar__section--grow">
      <div class="sidebar__head">
        <span>{{ store.currentSpace?.name || "文档" }}</span>
        <span class="sidebar__count">{{ totals.docs }}</span>
      </div>

      <div class="sidebar__scroll">
        <div v-if="store.treeLoading" class="sidebar__loading">
          <n-spin :size="18" />
        </div>
        <EmptyState v-else-if="store.error" variant="error" :description="store.error" />
        <EmptyState v-else-if="!store.flatNodes.length" variant="empty" />
        <FileTree v-else />
      </div>
    </div>
  </aside>
</template>

<style scoped>
.sidebar {
  display: flex;
  flex-direction: column;
  width: var(--w-sidebar);
  flex: none;
  height: 100%;
  min-height: 0;
  background: var(--c-bg-elev);
  border-right: 1px solid var(--c-border);
  overflow: hidden;
  /* v1.8：展开/收起用宽度连续过渡，取代 display:none 硬切。 */
  transition:
    width 280ms cubic-bezier(0.22, 1, 0.36, 1),
    border-right-width 280ms cubic-bezier(0.22, 1, 0.36, 1);
}

/* 子项保持侧栏原宽，收起时由 overflow:hidden 裁切，避免文字逐帧换行抖动。 */
.sidebar > * {
  width: var(--w-sidebar);
  flex: none;
}

.sidebar--collapsed {
  width: var(--w-sidebar-collapsed);
  border-right-width: 0;
}

@media (prefers-reduced-motion: reduce) {
  .sidebar {
    transition: none;
  }
}

.sidebar__section {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-bottom: 1px solid var(--c-border);
  padding-bottom: var(--sp-2);
}

.sidebar__section--grow {
  flex: 1;
  border-bottom: 0;
}

.sidebar__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4) var(--sp-2);
  font-size: var(--fs-xs);
  font-weight: 620;
  letter-spacing: 0.04em;
  color: var(--c-text-faint);
  text-transform: uppercase;
  flex: none;
}

.sidebar__count {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  background: var(--c-bg-sunken);
  border-radius: 999px;
  padding: 0 6px;
  font-weight: 500;
  text-transform: none;
  letter-spacing: 0;
  box-shadow: var(--nm-inset-sm);
}

.sidebar__scroll {
  flex: 1;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.sidebar__loading {
  display: grid;
  place-items: center;
  padding: var(--sp-6);
}

.sidebar__star-row {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  width: 100%;
  padding: 5px var(--sp-4);
  border: 0;
  background: none;
  cursor: pointer;
  text-align: left;
  color: var(--c-text-muted);
  font-family: inherit;
  font-size: var(--fs-sm);
}

.sidebar__star-row:hover {
  background: var(--c-bg-hover);
  color: var(--c-text);
}

.sidebar__star-row--active {
  background: var(--c-accent-soft);
  color: var(--c-accent);
}

.sidebar__star-mark {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--c-warning);
}

.sidebar__star-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* K5：小屏不再是「左侧覆盖抽屉」，而是底部抽屉（由 BottomSheet 承载定位、
   安全区与滚动锁）。这里只需要把内容从「固定宽度的左栏」改成「填满抽屉」。
   旧的 position:fixed/left:0 规则必须删掉 —— 留着会与抽屉的定位打架，
   表现为抽屉里空空如也、内容跑到屏幕左边去了。 */
.sidebar--in-sheet {
  width: 100%;
  height: 100%;
  border-right: none;
  background: transparent;
}

.sidebar--in-sheet > * {
  width: 100%;
}

.sidebar--in-sheet > .sidebar__section--grow {
  flex: 1;
  min-height: 0;
}

/* 抽屉里的收藏行满足 44px 触控区（门禁二）。 */
@media (pointer: coarse) {
  .sidebar__star-row {
    min-height: 44px;
  }
}
</style>
