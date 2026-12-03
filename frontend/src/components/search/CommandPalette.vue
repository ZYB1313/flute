<script setup lang="ts">
/**
 * Global search overlay (B9), opened by Ctrl/Cmd+K or the header's search box.
 *
 * Two behaviours are load-bearing:
 *
 * * **Debounced server search.** The backend bigram-tokenises the query, so
 *   partial Chinese input matches immediately -- typing 「极限」 finds it after
 *   two characters. That makes a debounce essential; without one, every
 *   keystroke is a full-text query, and the 60/minute rate limit would start
 *   rejecting a fast typist mid-word.
 * * **Snippets are re-sanitised here.** The server escapes body text and wraps
 *   matches in `<mark>`, but this is a different code path from the document
 *   body, so it gets its own DOMPurify pass with a `mark`-only allow-list.
 *   Defence in depth costs nothing and covers a server-side regression.
 *
 * Recent searches are persisted locally: they contain no content, only what the
 * user typed, and they stay on this device.
 */
import { NModal, NSpin } from "naive-ui";
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

import { apiGet, toApiError } from "@/api/client";
import type { SearchOut } from "@/api/types";
import { sanitizeSnippet } from "@/composables/useMarkdown";
import { useUiStore } from "@/stores/ui";

const RECENT_KEY = "kbsite.search.recent";
const RECENT_LIMIT = 8;
/** Long enough to swallow an IME composition, short enough to feel instant. */
const DEBOUNCE_MS = 260;

const ui = useUiStore();
const router = useRouter();

const query = ref("");
const results = ref<SearchOut | null>(null);
const loading = ref(false);
const errorMsg = ref<string | null>(null);
const cursor = ref(0);
const recent = ref<string[]>(loadRecent());
const inputRef = ref<HTMLInputElement | null>(null);

let timer: ReturnType<typeof setTimeout> | null = null;

function loadRecent(): string[] {
  try {
    const raw = localStorage.getItem(RECENT_KEY);
    const parsed = raw ? (JSON.parse(raw) as unknown) : [];
    return Array.isArray(parsed) ? parsed.slice(0, RECENT_LIMIT).map(String) : [];
  } catch {
    return [];
  }
}

function saveRecent(value: string): void {
  const next = [value, ...recent.value.filter((r) => r !== value)].slice(0, RECENT_LIMIT);
  recent.value = next;
  try {
    localStorage.setItem(RECENT_KEY, JSON.stringify(next));
  } catch {
    // Recent history is a convenience; failing to persist it is not an error.
  }
}

function clearRecent(): void {
  recent.value = [];
  try {
    localStorage.removeItem(RECENT_KEY);
  } catch {
    // Same as above.
  }
}

async function runSearch(q: string): Promise<void> {
  const trimmed = q.trim();
  if (!trimmed) {
    results.value = null;
    errorMsg.value = null;
    loading.value = false;
    return;
  }
  loading.value = true;
  errorMsg.value = null;
  try {
    results.value = await apiGet<SearchOut>("/search", { q: trimmed, page: 1, size: 20 });
    cursor.value = 0;
  } catch (err) {
    results.value = null;
    errorMsg.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

watch(query, (value) => {
  if (timer) clearTimeout(timer);
  timer = setTimeout(() => void runSearch(value), DEBOUNCE_MS);
});

/** Flatten the result list so arrow keys can walk it. */
const items = computed(() => results.value?.items ?? []);
const total = computed(() => results.value?.total ?? 0);
const tookMs = computed(() => results.value?.took_ms ?? 0);

function open(index: number): void {
  const hit = items.value[index];
  if (!hit) return;
  saveRecent(query.value.trim());
  ui.searchOpen = false;
  // The hit carries no space slug; route through the current library when one
  // is open, otherwise fall back to the node route via the tree's space.
  void router
    .push({ name: "doc", params: { slug: currentSlug.value, nodeId: hit.id } })
    .catch(() => {
      void router.push({ name: "home" });
    });
}

/** The space slug to navigate into, read from the current route when present. */
const currentSlug = computed<string>(() => {
  const route = router.currentRoute.value;
  const slug = route.params.slug;
  if (typeof slug === "string" && slug) return slug;
  const path = route.path;
  const match = /^\/s\/([^/]+)/.exec(path);
  return match?.[1] ?? "";
});

function onKeydown(event: KeyboardEvent): void {
  if (event.key === "Escape") {
    ui.searchOpen = false;
    return;
  }
  if (event.key === "ArrowDown") {
    event.preventDefault();
    if (items.value.length) cursor.value = (cursor.value + 1) % items.value.length;
    return;
  }
  if (event.key === "ArrowUp") {
    event.preventDefault();
    if (items.value.length) {
      cursor.value = (cursor.value - 1 + items.value.length) % items.value.length;
    }
    return;
  }
  if (event.key === "Enter") {
    event.preventDefault();
    if (items.value.length) {
      open(cursor.value);
    } else if (query.value.trim()) {
      void runSearch(query.value);
    }
  }
}

function onGlobalKeydown(event: KeyboardEvent): void {
  const isSearchKey = (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k";
  if (isSearchKey) {
    event.preventDefault();
    ui.searchOpen = !ui.searchOpen;
    return;
  }
  // A bare "/" focuses search from anywhere in the reader, unless the user is
  // already typing in a field.
  if (
    event.key === "/" &&
    !ui.searchOpen &&
    !(event.target instanceof HTMLInputElement) &&
    !(event.target instanceof HTMLTextAreaElement) &&
    !(event.target instanceof HTMLSelectElement) &&
    !(event.target as HTMLElement | null)?.isContentEditable
  ) {
    event.preventDefault();
    ui.searchOpen = true;
  }
}

onMounted(() => {
  window.addEventListener("keydown", onGlobalKeydown);
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", onGlobalKeydown);
  if (timer) clearTimeout(timer);
});

watch(
  () => ui.searchOpen,
  async (open) => {
    if (open) {
      await nextTick();
      inputRef.value?.focus();
      inputRef.value?.select();
    }
  },
);
</script>

<template>
  <n-modal
    :show="ui.searchOpen"
    preset="card"
    :bordered="false"
    size="small"
    class="palette"
    :mask-closable="true"
    :auto-focus="false"
    transform-origin="center"
    @update:show="(v: boolean) => (ui.searchOpen = v)"
  >
    <div class="palette__body" @keydown="onKeydown">
      <div class="palette__input-row">
        <span class="palette__icon" aria-hidden="true">
          <svg viewBox="0 0 16 16" width="15" height="15" fill="none">
            <circle cx="7" cy="7" r="4.2" stroke="currentColor" stroke-width="1.5" />
            <path d="m10.2 10.2 3 3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
          </svg>
        </span>
        <input
          ref="inputRef"
          v-model="query"
          class="palette__input"
          type="search"
          placeholder="搜索文档标题与正文（中文可直接输入，无需空格）"
          autocomplete="off"
          spellcheck="false"
          aria-label="搜索知识库"
        />
        <n-spin v-if="loading" :size="14" />
      </div>

      <div v-if="!query.trim() && recent.length" class="palette__section">
        <div class="palette__section-head">
          <span>最近搜索</span>
          <button class="palette__link" type="button" @click="clearRecent">清除</button>
        </div>
        <button
          v-for="term in recent"
          :key="term"
          class="palette__chip"
          type="button"
          @click="query = term"
        >
          {{ term }}
        </button>
      </div>

      <div v-if="errorMsg" class="palette__error">{{ errorMsg }}</div>

      <div v-if="items.length" class="palette__results">
        <div class="palette__meta">
          共 {{ total }} 条结果<span v-if="tookMs"> · {{ tookMs }}ms</span>
        </div>
        <button
          v-for="(hit, index) in items"
          :key="hit.id"
          class="palette__hit"
          :class="{ 'palette__hit--active': index === cursor }"
          type="button"
          @mouseenter="cursor = index"
          @click="open(index)"
        >
          <span class="palette__hit-title">{{ hit.title }}</span>
          <span class="palette__hit-path">{{ hit.path }}</span>
          <!-- eslint-disable-next-line vue/no-v-html -- re-sanitised below -->
          <span class="palette__hit-snippet" v-html="sanitizeSnippet(hit.snippet)" />
          <span v-if="hit.tags?.length" class="palette__hit-tags">
            <span v-for="tag in hit.tags ?? []" :key="tag" class="palette__tag">{{ tag }}</span>
          </span>
        </button>
      </div>

      <div v-else-if="query.trim() && !loading && !errorMsg" class="palette__empty">
        没有匹配「{{ query.trim() }}」的内容
      </div>

      <div class="palette__hint">
        <kbd>↑</kbd><kbd>↓</kbd> 选择 <kbd>Enter</kbd> 打开 <kbd>Esc</kbd> 关闭
      </div>
    </div>
  </n-modal>
</template>

<style scoped>
/* 注意：`n-modal` 的 class 属性会**透传到 preset 的卡片本身**，所以 `.palette`
   就是那张卡片，不是它的外层容器。早先写成 `.palette :deep(.n-card)` 是把它当
   外层，选择器永远不命中——面板因此一直是默认的全宽居中。 */
.palette {
  width: min(560px, 92vw);
  /* 模态容器是 flex 垂直居中的。给下边距留白，居中算法会把卡片整体往上抬
     约边距的一半（≈7vh），落在视口上三分之一处。
     不用 transform：n-modal 的进场动画自己用 transform，叠加会打架。 */
  margin-bottom: 14vh;
  padding: 0;
  border-radius: var(--r-lg);
  box-shadow: var(--shadow-3);
  overflow: hidden;
}

.palette :deep(.n-card__content) {
  padding: 0;
}

.palette__body {
  display: flex;
  flex-direction: column;
  max-height: min(58vh, 480px);
}

.palette__input-row {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border-bottom: 1px solid var(--c-border);
}

.palette__icon {
  opacity: 0.6;
  flex: none;
}

.palette__input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--c-text);
  font-size: var(--fs-base);
  font-family: inherit;
}

.palette__input::placeholder {
  color: var(--c-text-faint);
  font-size: var(--fs-base);
}

/* Hide the native search-field clear button; the input is already controlled. */
.palette__input::-webkit-search-cancel-button {
  display: none;
}

.palette__section {
  padding: var(--sp-3) var(--sp-4);
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  align-items: center;
}

.palette__section-head {
  width: 100%;
  display: flex;
  justify-content: space-between;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  margin-bottom: var(--sp-1);
}

.palette__link {
  border: 0;
  background: none;
  color: var(--c-accent);
  cursor: pointer;
  font-size: var(--fs-xs);
  padding: 0;
}

.palette__chip {
  border: 1px solid var(--c-border);
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  border-radius: 999px;
  padding: 3px 10px;
  font-size: var(--fs-xs);
  cursor: pointer;
}

.palette__chip:hover {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.palette__error {
  padding: var(--sp-4);
  color: var(--c-danger);
  font-size: var(--fs-sm);
}

.palette__results {
  overflow-y: auto;
  flex: 1;
  min-height: 0;
}

.palette__meta {
  padding: var(--sp-2) var(--sp-4);
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  border-bottom: 1px solid var(--c-border);
}

.palette__hit {
  display: grid;
  grid-template-columns: 1fr auto;
  grid-template-areas:
    "title path"
    "snippet snippet"
    "tags tags";
  gap: 2px var(--sp-3);
  width: 100%;
  padding: var(--sp-3) var(--sp-4);
  border: 0;
  border-bottom: 1px solid var(--c-border);
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
  font-family: inherit;
}

.palette__hit--active {
  background: var(--c-accent-soft);
}

.palette__hit-title {
  grid-area: title;
  font-size: var(--fs-base);
  font-weight: 600;
  color: var(--c-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.palette__hit-path {
  grid-area: path;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 16rem;
}

.palette__hit-snippet {
  grid-area: snippet;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  line-height: 1.6;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.palette__hit-snippet :deep(mark) {
  background: var(--c-mark);
  color: inherit;
  padding: 0 2px;
  border-radius: 2px;
}

.palette__hit-tags {
  grid-area: tags;
  display: flex;
  gap: var(--sp-1);
  flex-wrap: wrap;
  margin-top: 2px;
}

.palette__tag {
  font-size: 10px;
  color: var(--c-accent);
  background: var(--c-accent-soft);
  border-radius: var(--r-sm);
  padding: 1px 5px;
}

.palette__empty {
  padding: var(--sp-6) var(--sp-4);
  text-align: center;
  color: var(--c-text-faint);
  font-size: var(--fs-sm);
}

.palette__hint {
  padding: var(--sp-2) var(--sp-4);
  border-top: 1px solid var(--c-border);
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  display: flex;
  gap: var(--sp-2);
  align-items: center;
  background: var(--c-bg-sunken);
}

.palette__hint kbd {
  border: 1px solid var(--c-border-strong);
  border-bottom-width: 2px;
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  padding: 0 4px;
  font-size: 10px;
}
</style>
