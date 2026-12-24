<script setup lang="ts">
/** 笔记正文里的互动模块：先显示封面，点了才运行——一篇里放很多个也不会拖慢页面。 */
import { ref } from "vue";

import { fetchChart, type HtmlSpec } from "@/api/charts";
import { toApiError } from "@/api/client";
import HtmlModule from "@/components/notes/HtmlModule.vue";

const props = defineProps<{ id: string; title: string }>();
const html = ref<string | null>(null);
const name = ref(props.title);
const loading = ref(false);
const error = ref<string | null>(null);

async function run(): Promise<void> {
  loading.value = true;
  error.value = null;
  try {
    const chart = await fetchChart(props.id);
    name.value = chart.title;
    html.value = (chart.spec as HtmlSpec).html;
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <HtmlModule v-if="html !== null" :html="html" :title="name" />
  <div v-else class="cover" data-test="note-module">
    <span class="cover__name">{{ name || "互动模块" }}</span>
    <button type="button" class="cover__run" :disabled="loading" @click="run">
      {{ loading ? "打开中…" : "运行" }}
    </button>
    <span v-if="error" class="cover__error" role="alert">{{ error }}</span>
  </div>
</template>

<style scoped>
.cover {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: var(--c-bg-sunken);
}

.cover__name {
  flex: 1;
  font-weight: 650;
  color: var(--c-text);
}

.cover__run {
  min-height: 40px;
  padding: 0 var(--sp-4);
  border: 1px solid var(--c-accent);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-accent);
  font: inherit;
  cursor: pointer;
}

.cover__error {
  width: 100%;
  font-size: var(--fs-sm);
  color: var(--c-danger);
}
</style>
