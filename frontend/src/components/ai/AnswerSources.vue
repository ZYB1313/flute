<script setup lang="ts">
/** AI 回答下方的「出处笔记」：点一下打开那篇笔记并定位到原文。 */
import { useRouter } from "vue-router";

import type { AiSource } from "@/utils/sources";
import { openSource } from "@/composables/useSourceJump";

defineProps<{ slug: string; sources: AiSource[] }>();
const router = useRouter();
</script>

<template>
  <div v-if="sources.length" class="sources" data-test="ai-sources">
    <span class="sources__label">出处笔记</span>
    <button
      v-for="source in sources"
      :key="source.node_id"
      type="button"
      class="sources__item"
      :title="source.quote"
      @click="openSource(router, slug, source)"
    >
      {{ source.title }}
    </button>
  </div>
</template>

<style scoped>
.sources {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  margin-top: var(--sp-2);
  pointer-events: auto;
}

.sources__label {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.sources__item {
  max-width: 100%;
  min-height: 30px;
  padding: 2px var(--sp-3);
  overflow: hidden;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-accent);
  font: inherit;
  font-size: var(--fs-xs);
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
  box-shadow: var(--nm-raised);
}

.sources__item:hover {
  border-color: var(--c-accent);
}
</style>
