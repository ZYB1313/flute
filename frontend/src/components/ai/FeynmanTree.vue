<script setup lang="ts">
/**
 * 费曼对话树（v3.3.0）：主线自上而下，分叉缩进在它来自的那一题下面。
 *
 * 纯展示 + emit，不接 store：学习中的面板、「我的学习」大图和改版前的只读记录共用它。
 * 每个节点直接写出知识点和状态，不需要悬停才知道是什么。
 */
import { computed } from "vue";

import type { FeynmanNode } from "@/api/feynman";
import { nodeState, treeRows } from "@/utils/feynmanTree";

const props = withDefaults(
  defineProps<{
    nodes: FeynmanNode[];
    /** 正在看的节点。 */
    activeId?: string | null;
    readonly?: boolean;
  }>(),
  { activeId: null, readonly: false },
);
const emit = defineEmits<{ (e: "select", id: string): void }>();

const rows = computed(() => {
  const list = treeRows(props.nodes);
  const lastRoot = list.map((row) => row.depth).lastIndexOf(0);
  return list.map((row, i) => ({ ...row, state: nodeState(row.node), tail: i > lastRoot, end: i === lastRoot }));
});

/** 还没问到的题没有内容可看。 */
function selectable(node: FeynmanNode): boolean {
  return !props.readonly && !(node.kind === "main" && node.status === "pending");
}
</script>

<template>
  <ol class="ftree" aria-label="费曼对话树" data-test="feynman-tree">
    <li
      v-for="{ node, depth, state, tail, end } in rows"
      :key="node.id"
      class="ftree__row"
      :class="[
        `ftree__row--${node.kind}`,
        { 'ftree__row--child': depth > 0, 'ftree__row--tail': tail, 'ftree__row--end': end },
      ]"
      :style="{ '--depth': Math.min(depth, 6) }"
      :data-tone="state.tone"
    >
      <component
        :is="selectable(node) ? 'button' : 'div'"
        :type="selectable(node) ? 'button' : undefined"
        class="ftree__node"
        :class="{ 'ftree__node--active': node.id === activeId }"
        :aria-current="node.id === activeId ? 'true' : undefined"
        :data-test="`tree-node-${node.id}`"
        @click="selectable(node) && emit('select', node.id)"
      >
        <span class="ftree__dot" aria-hidden="true" />
        <span class="ftree__name">{{ node.concept }}</span>
        <span class="ftree__state">{{ state.label }}</span>
      </component>
    </li>
  </ol>
</template>

<style scoped>
.ftree {
  --indent: 22px;
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
}

.ftree__row {
  --tone: var(--c-text-faint);
  position: relative;
  padding: 3px 0 3px calc(var(--depth) * var(--indent));
}
.ftree__row[data-tone="good"] {
  --tone: var(--c-success);
}
.ftree__row[data-tone="half"] {
  --tone: var(--c-warning);
}
.ftree__row[data-tone="bad"] {
  --tone: var(--c-danger);
}
.ftree__row[data-tone="now"] {
  --tone: var(--c-accent);
}
.ftree__row[data-tone="fork"] {
  --tone: var(--co-summary-edge);
}

/* 主线：一条贯穿的竖线；分叉行也画出它，主线不会在分叉处断开。 */
.ftree__row::before {
  content: "";
  position: absolute;
  left: 15px;
  top: 0;
  bottom: 0;
  width: 2px;
  background: var(--c-border-strong);
}
.ftree__row:first-child::before {
  top: 50%;
}
/* 主线到最后一题为止，它下面的分叉不再延长主线。 */
.ftree__row--end::before {
  bottom: 50%;
}
.ftree__row--tail::before {
  display: none;
}

/* 分叉：从父级拐出来的弯线。 */
.ftree__row--child::after {
  content: "";
  position: absolute;
  left: calc((var(--depth) - 1) * var(--indent) + 15px);
  top: -6px;
  width: calc(var(--indent) - 5px);
  height: calc(50% + 6px);
  border-left: 2px solid var(--co-summary-edge);
  border-bottom: 2px solid var(--co-summary-edge);
  border-bottom-left-radius: 10px;
  opacity: 0.55;
}

.ftree__node {
  position: relative;
  z-index: 1;
  width: 100%;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-height: 36px;
  padding: var(--sp-1) var(--sp-3) var(--sp-1) 9px;
  border: 1px solid transparent;
  border-radius: var(--r-lg);
  background: none;
  color: inherit;
  font: inherit;
  text-align: left;
}
button.ftree__node {
  cursor: pointer;
}
button.ftree__node:hover {
  background: var(--c-bg-hover);
}
.ftree__node--active,
button.ftree__node--active:hover {
  background: var(--c-accent-soft);
  border-color: var(--c-accent);
}

.ftree__dot {
  flex: none;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  border: 3px solid var(--tone);
  background: var(--c-bg-elev);
}
.ftree__row[data-tone="good"] .ftree__dot {
  background: var(--tone);
}
.ftree__row--branch .ftree__dot {
  width: 12px;
  height: 12px;
  margin: 0 1px;
  border-radius: 3px;
  transform: rotate(45deg);
}

.ftree__name {
  flex: 1;
  min-width: 0;
  font-size: var(--fs-sm);
  line-height: var(--lh-tight);
  overflow-wrap: anywhere;
}
.ftree__row--main .ftree__name {
  font-weight: 600;
}
.ftree__row[data-tone="todo"] .ftree__name {
  color: var(--c-text-faint);
  font-weight: 400;
}

.ftree__state {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--tone);
  white-space: nowrap;
}

@media (pointer: coarse) {
  .ftree__node {
    min-height: 44px;
  }
}
</style>
