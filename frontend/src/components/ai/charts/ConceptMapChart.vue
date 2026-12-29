<script setup lang="ts">
import { computed, ref, useId } from "vue";

import type { ConceptMapSpec } from "@/api/charts";

const props = defineProps<{ spec: ConceptMapSpec; mini?: boolean }>();
const selected = ref<string | null>(null);
const rawId = useId().replace(/[^a-zA-Z0-9_-]/g, "");
const markerId = `cm-arrow-${rawId}`;
const markerOnId = `cm-arrow-on-${rawId}`;

function splitLabel(label: string): string[] {
  const chars = [...label];
  if (chars.length <= 7) return [label];
  const middle = Math.ceil(chars.length / 2);
  return [chars.slice(0, middle).join(""), chars.slice(middle).join("")];
}

const layout = computed(() => {
  const all = props.spec.nodes;
  const count = all.length;
  const rx = count <= 4 ? 118 : 148;
  const ry = count <= 4 ? 80 : 88;
  const nodes = all.map((node, index) => {
    const angle = -Math.PI / 2 + (2 * Math.PI * index) / count;
    return {
      ...node,
      x: 220 + rx * Math.cos(angle),
      y: 140 + ry * Math.sin(angle),
      lines: splitLabel(node.label),
    };
  });
  const byId = Object.fromEntries(nodes.map((node) => [node.id, node]));
  const edges = props.spec.edges.map((edge) => {
    const startNode = byId[edge.from];
    const endNode = byId[edge.to];
    const dx = endNode.x - startNode.x;
    const dy = endNode.y - startNode.y;
    const length = Math.hypot(dx, dy) || 1;
    const scale = 1 / Math.sqrt((dx / 49) ** 2 + (dy / 23) ** 2);
    const sx = startNode.x + dx * scale;
    const sy = startNode.y + dy * scale;
    const ex = endNode.x - dx * scale;
    const ey = endNode.y - dy * scale;
    const connected = selected.value === edge.from || selected.value === edge.to;
    return {
      ...edge,
      sx,
      sy,
      ex,
      ey,
      lx: (sx + ex) / 2 - (dy / length) * 11,
      ly: (sy + ey) / 2 + (dx / length) * 11,
      connected,
    };
  });
  return { nodes, byId, edges };
});

const selectedNode = computed(() =>
  selected.value ? layout.value.byId[selected.value] : null,
);

const selectedRelations = computed(() => {
  if (!selected.value) return [];
  const byId = layout.value.byId;
  return props.spec.edges
    .filter((edge) => edge.from === selected.value || edge.to === selected.value)
    .map((edge) => ({
      text:
        edge.from === selected.value
          ? `${edge.label} → ${byId[edge.to].label}`
          : `${byId[edge.from].label} → ${edge.label}`,
    }));
});

function toggle(id: string): void {
  if (props.mini) return;
  selected.value = selected.value === id ? null : id;
}

function isLit(id: string): boolean {
  if (!selected.value || props.mini) return true;
  if (id === selected.value) return true;
  return props.spec.edges.some(
    (edge) =>
      (edge.from === selected.value && edge.to === id) ||
      (edge.to === selected.value && edge.from === id),
  );
}
</script>

<template>
  <div class="cm" :class="{ 'cm--mini': mini }">
    <div class="cm__stage">
      <svg
        class="cm__svg"
        viewBox="0 0 440 280"
        role="img"
        :aria-label="`${spec.title}：概念关系图`"
      >
        <defs>
          <marker
            :id="markerId"
            markerWidth="7"
            markerHeight="7"
            refX="6"
            refY="3.5"
            orient="auto"
          >
            <path d="M0 0 L7 3.5 L0 7 z" fill="var(--c-text-faint)" />
          </marker>
          <marker
            :id="markerOnId"
            markerWidth="7"
            markerHeight="7"
            refX="6"
            refY="3.5"
            orient="auto"
          >
            <path d="M0 0 L7 3.5 L0 7 z" fill="var(--c-accent)" />
          </marker>
        </defs>
        <g class="cm__edges">
          <g
            v-for="(edge, i) in layout.edges"
            :key="`${edge.from}-${edge.to}-${i}`"
            class="cm__edge"
            :class="{ 'is-on': !mini && edge.connected }"
          >
            <line
              :x1="edge.sx"
              :y1="edge.sy"
              :x2="edge.ex"
              :y2="edge.ey"
              :marker-end="`url(#${!mini && edge.connected ? markerOnId : markerId})`"
            />
            <text :x="edge.lx" :y="edge.ly" text-anchor="middle">{{ edge.label }}</text>
          </g>
        </g>
        <g class="cm__nodes">
          <g
            v-for="node in layout.nodes"
            :key="node.id"
            class="cm__node"
            data-test="cm-node"
            :class="{
              'is-selected': !mini && selected === node.id,
              'is-dim': !isLit(node.id),
            }"
            :transform="`translate(${node.x} ${node.y})`"
            :role="mini ? undefined : 'button'"
            :tabindex="mini ? undefined : 0"
            :aria-label="`${node.label}：${node.detail || '概念节点'}`"
            :aria-pressed="mini ? undefined : selected === node.id"
            @click="toggle(node.id)"
            @keydown.enter.prevent="toggle(node.id)"
            @keydown.space.prevent="toggle(node.id)"
          >
            <rect x="-50" y="-23" width="100" height="46" rx="16" />
            <text v-if="node.lines.length === 1" y="4.5" text-anchor="middle">
              {{ node.lines[0] }}
            </text>
            <template v-else>
              <text y="-2" text-anchor="middle">{{ node.lines[0] }}</text>
              <text y="13" text-anchor="middle">{{ node.lines[1] }}</text>
            </template>
          </g>
        </g>
      </svg>
    </div>
    <div v-if="!mini" class="cm__detail" data-test="cm-detail" aria-live="polite">
      <template v-if="selectedNode">
        <div class="cm__detail-head">
          <strong>{{ selectedNode.label }}</strong>
          <button type="button" class="cm__clear" data-test="cm-clear" @click="selected = null">
            查看全部
          </button>
        </div>
        <p>{{ selectedNode.detail || "点击其他概念继续看它们之间的关系。" }}</p>
        <ul v-if="selectedRelations.length" class="cm__relations">
          <li v-for="(item, i) in selectedRelations" :key="i">{{ item.text }}</li>
        </ul>
      </template>
      <p v-else class="cm__hint">点一个概念，沿着连线看它与其他概念的关系。</p>
    </div>
  </div>
</template>

<style scoped>
.cm {
  width: 100%;
  min-width: 0;
}

.cm__stage {
  overflow: hidden;
  border-radius: 14px;
  background:
    radial-gradient(circle at 18% 16%, color-mix(in srgb, var(--c-accent) 10%, transparent), transparent 42%),
    var(--c-bg-sunken);
}

.cm__svg {
  display: block;
  width: 100%;
  height: auto;
  max-height: 330px;
}

.cm__edge {
  transition: opacity 180ms ease;
}

.cm__edge line {
  fill: none;
  stroke: var(--c-border-strong, var(--c-text-faint));
  stroke-width: 1.6;
  opacity: 0.8;
  transition: stroke 180ms ease, stroke-width 180ms ease;
}

.cm__edge text {
  fill: var(--c-text-muted);
  stroke: var(--c-bg-sunken);
  stroke-width: 4.5px;
  stroke-linejoin: round;
  paint-order: stroke;
  font-size: 10.5px;
  letter-spacing: 0.02em;
}

.cm__edge.is-on line {
  stroke: var(--c-accent);
  stroke-width: 2.4;
  opacity: 1;
}

.cm__edge.is-on text {
  fill: var(--c-accent);
  font-weight: 650;
}

.cm__node {
  cursor: pointer;
  outline: none;
  transition: opacity 180ms ease;
}

.cm__node rect {
  fill: var(--c-bg-elev);
  stroke: var(--c-border);
  stroke-width: 1.3;
  transition: fill 180ms ease, stroke 180ms ease, stroke-width 180ms ease;
}

.cm__node text {
  fill: var(--c-text);
  font-size: 12px;
  font-weight: 600;
  pointer-events: none;
}

.cm__node:focus-visible rect {
  stroke: var(--c-accent);
  stroke-width: 2.8;
}

.cm__node.is-selected rect {
  fill: var(--c-accent-soft);
  stroke: var(--c-accent);
  stroke-width: 2.4;
}

.cm__node.is-selected text {
  fill: var(--c-accent);
}

.cm__node.is-dim {
  opacity: 0.34;
}

.cm__detail {
  margin-top: 12px;
  padding: 12px 14px;
  min-height: 58px;
  border: 1px solid var(--nm-edge);
  border-radius: 12px;
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}

.cm__detail p {
  margin: 4px 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.65;
}

.cm__detail-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.cm__detail-head strong {
  color: var(--c-accent);
  font-size: var(--fs-sm);
}

.cm__clear {
  margin-left: auto;
  padding: 2px 8px;
  border: 0;
  border-radius: 999px;
  background: var(--c-bg-hover);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
}

.cm__relations {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 9px 0 0;
  padding: 0;
  list-style: none;
}

.cm__relations li {
  padding: 3px 8px;
  border-radius: 7px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.cm__hint {
  margin: 0 !important;
}

.cm--mini .cm__svg {
  max-height: none;
}

.cm--mini .cm__node {
  pointer-events: none;
}

.cm--mini .cm__node text {
  font-size: 13px;
}

@media (prefers-reduced-motion: reduce) {
  .cm__edge,
  .cm__node,
  .cm__node rect,
  .cm__edge line {
    transition: none;
  }
}
</style>
