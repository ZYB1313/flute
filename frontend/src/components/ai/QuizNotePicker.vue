<script setup lang="ts">
/**
 * 单章速测选笔记（V2.3.0）：任意一篇非习题正文笔记都可以，不限于正在读的这篇。
 *
 * 收起时只有一行「本次考：《…》」；展开是可搜索的列表。同名笔记各列一条并带上
 * 所在目录，选中后按路径认准。
 */
import { computed, nextTick, ref } from "vue";

import { useQuizStore } from "@/stores/quiz";
import { useReaderStore } from "@/stores/reader";
import { bodyNotes } from "@/utils/metaPage";

const store = useQuizStore();
const reader = useReaderStore();

const open = ref(false);
const keyword = ref("");
const searchRef = ref<HTMLInputElement | null>(null);

const notes = computed(() => bodyNotes(Array.isArray(reader.flatNodes) ? reader.flatNodes : []));
const repeated = computed(() => {
  const seen = new Map<string, number>();
  for (const n of notes.value) seen.set(n.title, (seen.get(n.title) ?? 0) + 1);
  return seen;
});
const shown = computed(() => {
  const word = keyword.value.trim().toLowerCase();
  if (!word) return notes.value;
  return notes.value.filter((n) => `${n.path} ${n.title}`.toLowerCase().includes(word));
});

function folder(path: string): string {
  return path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
}

function isPicked(n: { title: string; path: string }): boolean {
  return store.note ? store.note.path === n.path : store.noteTitle === n.title;
}

async function toggle(): Promise<void> {
  open.value = !open.value;
  if (open.value) {
    await nextTick();
    searchRef.value?.focus();
  }
}

function pick(n: { title: string; path: string }): void {
  store.setNote({ title: n.title, path: n.path });
  open.value = false;
  keyword.value = "";
}
</script>

<template>
  <div class="note-picker">
    <button
      type="button"
      class="note-picker__current"
      data-test="quiz-note-current"
      :aria-expanded="open"
      @click="toggle"
    >
      <span class="note-picker__name">{{ store.noteTitle || "请选择一篇笔记" }}</span>
      <span class="note-picker__swap">{{ open ? "收起" : "换一篇" }}</span>
    </button>
    <div v-if="open" class="note-picker__panel">
      <input
        ref="searchRef"
        v-model="keyword"
        class="note-picker__search"
        type="search"
        placeholder="按名称或目录查找"
        aria-label="查找笔记"
        data-test="quiz-note-search"
      />
      <ul class="note-picker__list">
        <li v-for="n in shown" :key="n.path || n.title">
          <button
            type="button"
            class="note-picker__item"
            :class="{ 'note-picker__item--on': isPicked(n) }"
            :data-test="`quiz-note-${n.path || n.title}`"
            @click="pick(n)"
          >
            <span>{{ n.title }}</span>
            <small v-if="(repeated.get(n.title) ?? 0) > 1">{{ folder(n.path) }}</small>
            <small v-else-if="n.title === store.chapter">正在读</small>
          </button>
        </li>
      </ul>
      <p v-if="shown.length === 0" class="note-picker__empty">
        {{ notes.length ? "没有匹配的笔记。" : "这本书还没有可命题的正文笔记。" }}
      </p>
    </div>
  </div>
</template>

<style scoped>
.note-picker__current,
.note-picker__item {
  width: 100%;
  min-height: 44px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--sp-2);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}
.note-picker__name {
  min-width: 0;
  overflow-wrap: anywhere;
}
.note-picker__swap {
  flex: none;
  color: var(--c-accent);
  font-size: var(--fs-sm);
}
.note-picker__panel {
  margin-top: var(--sp-2);
  padding: var(--sp-2);
  border: 1px solid var(--c-border);
  border-radius: var(--sp-2);
}
.note-picker__search {
  width: 100%;
  min-height: 40px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  background: var(--c-bg);
  color: var(--c-text);
  font: inherit;
  /* iOS 聚焦时字号不足 16px 会自动放大页面。 */
  font-size: 16px;
}
.note-picker__list {
  max-height: 220px;
  margin: var(--sp-2) 0 0;
  padding: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  list-style: none;
}
.note-picker__item {
  border-color: transparent;
  background: none;
}
.note-picker__item:hover {
  background: var(--c-bg-hover);
}
.note-picker__item--on {
  background: var(--c-accent-soft);
}
.note-picker__item small {
  flex: none;
  max-width: 50%;
  color: var(--c-text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.note-picker__empty {
  margin: var(--sp-2);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
</style>
