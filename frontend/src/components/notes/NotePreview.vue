<script setup lang="ts">
/** 笔记预览：与阅读页同一套渲染，链接点开对应笔记，未建的链接点一下就新建。 */
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

import { renderMarkdown } from "@/composables/useMarkdown";
import { useNoteModules } from "@/composables/useNoteModules";

const props = defineProps<{ body: string; titles: Map<string, string>; images?: Record<string, string> }>();
const emit = defineEmits<{ open: [id: string]; create: [title: string] }>();
const router = useRouter();
const root = ref<HTMLElement | null>(null);
const modules = useNoteModules();
const html = computed(() => renderMarkdown(props.body));

/** [[标题|别名]] / [[标题#小节]] 里真正的标题。 */
const targetOf = (label: string): string => label.split(/[|#]/)[0]!.trim();

function annotate(): void {
  for (const a of root.value?.querySelectorAll<HTMLAnchorElement>("a[data-wikilink]") ?? []) {
    const label = a.dataset.wikilink ?? "";
    const title = targetOf(label);
    const known = props.titles.has(title.toLowerCase());
    a.classList.toggle("wikilink--new", !known);
    a.title = known ? `打开「${title}」` : `还没有「${title}」，点一下新建`;
    a.textContent = label.includes("|") ? label.slice(label.indexOf("|") + 1).trim() : label;
  }
  for (const img of root.value?.querySelectorAll<HTMLImageElement>("img") ?? []) {
    const path = img.dataset.path ?? img.getAttribute("src") ?? "";
    if (!path.startsWith("assets/")) continue;
    img.dataset.path = path;
    const url = props.images?.[path];
    if (url) img.src = url;
    else {
      img.removeAttribute("src");
      img.alt = "图片不存在";
    }
  }
  modules.mount(root.value);
}

function onClick(event: MouseEvent): void {
  const a = (event.target as Element).closest("a");
  if (!a) return;
  const label = a.dataset.wikilink;
  const href = a.getAttribute("href") ?? "";
  if (label) {
    event.preventDefault();
    const title = targetOf(label);
    const id = props.titles.get(title.toLowerCase());
    if (id) emit("open", id);
    else emit("create", title);
  } else if (href.startsWith("/s/") && !event.ctrlKey && !event.metaKey) {
    event.preventDefault();
    void router.push(href);
  }
}

watch([html, () => props.titles, () => props.images], () => void nextTick(annotate));
onMounted(annotate);
defineExpose({ root });
</script>

<template>
  <!-- renderMarkdown 已过 DOMPurify。 -->
  <div ref="root" class="prose note-preview" data-test="note-preview" @click="onClick" v-html="html" />
</template>

<style scoped>
.note-preview {
  overflow-wrap: anywhere;
}

.note-preview :deep(.wikilink--new) {
  color: var(--c-text-muted);
  text-decoration: underline dashed;
  text-underline-offset: 3px;
}
</style>
