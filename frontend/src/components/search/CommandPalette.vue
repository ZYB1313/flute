<script setup lang="ts">
/**
 * Morphing global search (v2.4.0).
 *
 * The header trigger is the visual origin and return target. Instead of opening
 * a full-screen modal, one panel grows out of that rectangle into a 680px
 * surface in the upper middle of the page. The page stays visible (no mask) and
 * history / guesses live below the input. Retired queries can never overwrite a
 * newer answer because each search carries a monotonic request sequence.
 */
import { NSpin } from "naive-ui";
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

import { apiGet, toApiError } from "@/api/client";
import type { SearchOut } from "@/api/types";
import { sanitizeSnippet } from "@/composables/useMarkdown";
import { useUiStore } from "@/stores/ui";

const RECENT_KEY = "kbsite.search.recent";
const RECENT_LIMIT = 8;
const DEBOUNCE_MS = 260;
const MORPH_MS = 300;

const ui = useUiStore();
const router = useRouter();

const query = ref("");
const results = ref<SearchOut | null>(null);
const loading = ref(false);
const errorMsg = ref<string | null>(null);
const cursor = ref(0);
const recent = ref<string[]>(loadRecent());
const inputRef = ref<HTMLInputElement | null>(null);
const panelRef = ref<HTMLElement | null>(null);
const visible = ref(false);
type MorphPhase = "idle" | "measure" | "from" | "opening" | "settled" | "closing";
const phase = ref<MorphPhase>("idle");
const panelStyle = ref<Record<string, string>>({});
let timer: ReturnType<typeof setTimeout> | null = null;
let morphTimer: number | null = null;
let focusTimer: number | null = null;
let focusRaf = 0;
let requestSeq = 0;
let targetStyle: Record<string, string> = {};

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
  if (!value) return;
  const next = [value, ...recent.value.filter((r) => r !== value)].slice(0, RECENT_LIMIT);
  recent.value = next;
  try {
    localStorage.setItem(RECENT_KEY, JSON.stringify(next));
  } catch {
    // History is a convenience; storage denial must not break search.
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

async function runSearch(q: string, seq = requestSeq): Promise<void> {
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
    const page = await apiGet<SearchOut>("/search", { q: trimmed, page: 1, size: 20 });
    if (seq !== requestSeq || query.value.trim() !== trimmed) return;
    results.value = page;
    cursor.value = 0;
  } catch (err) {
    if (seq !== requestSeq || query.value.trim() !== trimmed) return;
    results.value = null;
    errorMsg.value = toApiError(err).message;
  } finally {
    if (seq === requestSeq && query.value.trim() === trimmed) loading.value = false;
  }
}

watch(query, (value) => {
  if (timer) clearTimeout(timer);
  const seq = ++requestSeq;
  errorMsg.value = null;
  cursor.value = 0;
  const trimmed = value.trim();
  results.value = null;
  if (!trimmed) {
    loading.value = false;
    return;
  }
  loading.value = true;
  timer = setTimeout(() => void runSearch(trimmed, seq), DEBOUNCE_MS);
});

const items = computed(() => results.value?.items ?? []);
const total = computed(() => results.value?.total ?? 0);
const tookMs = computed(() => results.value?.took_ms ?? 0);
const guesses = computed(() => items.value.slice(0, 4));
const searching = computed(
  () => !!query.value.trim() && (loading.value || (results.value === null && !errorMsg.value)),
);

function open(index: number): void {
  const hit = items.value[index];
  if (!hit) return;
  saveRecent(query.value.trim());
  ui.searchOpen = false;
  void router
    .push({ name: "doc", params: { slug: currentSlug.value, nodeId: hit.id } })
    .catch(() => {
      void router.push({ name: "home" });
    });
}

const currentSlug = computed<string>(() => {
  const route = router.currentRoute.value;
  const slug = route.params.slug;
  if (typeof slug === "string" && slug) return slug;
  const match = /^\/s\/([^/]+)/.exec(route.path);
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
      if (timer) clearTimeout(timer);
      const seq = ++requestSeq;
      void runSearch(query.value, seq);
    }
  }
}

/**
 * A physical calculator key that was consumed (e.g. `/`) must not open search.
 * The calculator stops propagation too; this guard additionally honours
 * `defaultPrevented` from any other focused control.
 */
function onGlobalKeydown(event: KeyboardEvent): void {
  if (event.defaultPrevented) return;
  const isSearchKey = (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k";
  if (isSearchKey) {
    event.preventDefault();
    ui.searchOpen = !ui.searchOpen;
    return;
  }
  const target = event.target as HTMLElement | null;
  const editing =
    target instanceof HTMLInputElement ||
    target instanceof HTMLTextAreaElement ||
    target instanceof HTMLSelectElement ||
    !!target?.isContentEditable;
  if (event.key === "/" && !ui.searchOpen && !editing) {
    event.preventDefault();
    ui.searchOpen = true;
  }
}

/** Capture Escape before a native search input can swallow it to clear text. */
function onEscapeCapture(event: KeyboardEvent): void {
  if (!ui.searchOpen || event.key !== "Escape") return;
  event.preventDefault();
  event.stopImmediatePropagation();
  ui.searchOpen = false;
}

function searchAnchor(): DOMRect | null {
  if (typeof document === "undefined") return null;
  const trigger = document.querySelector<HTMLElement>("[data-search-trigger]");
  if (!trigger) return null;
  const rect = trigger.getBoundingClientRect();
  return rect.width > 0 && rect.height > 0 ? rect : null;
}

function clearMotionTimers(): void {
  if (morphTimer !== null) window.clearTimeout(morphTimer);
  if (focusTimer !== null) window.clearTimeout(focusTimer);
  if (focusRaf) cancelAnimationFrame(focusRaf);
  morphTimer = null;
  focusTimer = null;
  focusRaf = 0;
}

function focusInput(): void {
  focusRaf = requestAnimationFrame(() => {
    focusRaf = 0;
    inputRef.value?.focus();
    inputRef.value?.select();
  });
}

function computeTarget(): Record<string, string> {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const width = Math.min(680, vw - (vw <= 640 ? 24 : 48));
  const top = Math.max(66, Math.min(118, vh * 0.12));
  const available = Math.max(260, vh - top - 20);
  const height = Math.max(280, Math.min(520, vh * 0.58, available));
  return {
    left: `${Math.max(12, (vw - width) / 2)}px`,
    top: `${top}px`,
    width: `${Math.max(280, width)}px`,
    height: `${height}px`,
    visibility: "visible",
  };
}

function resetQuery(): void {
  if (timer) clearTimeout(timer);
  requestSeq += 1;
  query.value = "";
  results.value = null;
  errorMsg.value = null;
  loading.value = false;
  cursor.value = 0;
}

async function playOpen(): Promise<void> {
  clearMotionTimers();
  resetQuery();
  targetStyle = computeTarget();
  const prefersReduced =
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  visible.value = true;
  panelStyle.value = { ...targetStyle, visibility: "hidden" };
  phase.value = "measure";
  await nextTick();
  if (!ui.searchOpen || !panelRef.value) return;
  if (prefersReduced) {
    panelStyle.value = targetStyle;
    phase.value = "settled";
    focusInput();
    return;
  }
  const anchor = searchAnchor();
  if (!anchor) {
    panelStyle.value = targetStyle;
    phase.value = "settled";
    focusInput();
    return;
  }
  panelStyle.value = {
    left: `${anchor.left}px`,
    top: `${anchor.top}px`,
    width: `${anchor.width}px`,
    height: `${anchor.height}px`,
    visibility: "visible",
  };
  phase.value = "from";
  await nextTick();
  panelRef.value?.getBoundingClientRect();
  focusTimer = window.setTimeout(focusInput, 90);
  requestAnimationFrame(() => {
    if (!ui.searchOpen || !visible.value) return;
    panelStyle.value = targetStyle;
    phase.value = "opening";
    morphTimer = window.setTimeout(() => {
      if (!ui.searchOpen) return;
      phase.value = "settled";
      morphTimer = null;
    }, MORPH_MS);
  });
}

async function playClose(): Promise<void> {
  if (!visible.value || phase.value === "closing" || phase.value === "idle") return;
  if (morphTimer !== null) window.clearTimeout(morphTimer);
  if (focusTimer !== null) window.clearTimeout(focusTimer);
  morphTimer = null;
  focusTimer = null;
  const el = panelRef.value;
  if (!el) {
    visible.value = false;
    phase.value = "idle";
    return;
  }
  const current = el.getBoundingClientRect();
  panelStyle.value = {
    left: `${current.left}px`,
    top: `${current.top}px`,
    width: `${current.width}px`,
    height: `${current.height}px`,
    visibility: "visible",
  };
  // Freeze at the current rectangle without a transition, then animate home.
  // Keeping the settled class for a beat preserves the visible content fade.
  phase.value = "settled";
  await nextTick();
  el.getBoundingClientRect();
  const anchor = searchAnchor();
  const prefersReduced =
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (!anchor || prefersReduced) {
    phase.value = "closing";
    morphTimer = window.setTimeout(() => {
      visible.value = false;
      phase.value = "idle";
      morphTimer = null;
    }, prefersReduced ? 0 : 210);
    return;
  }
  panelStyle.value = {
    left: `${anchor.left}px`,
    top: `${anchor.top}px`,
    width: `${anchor.width}px`,
    height: `${anchor.height}px`,
    visibility: "visible",
  };
  phase.value = "closing";
  morphTimer = window.setTimeout(() => {
    visible.value = false;
    phase.value = "idle";
    morphTimer = null;
  }, 240);
}

watch(
  () => ui.searchOpen,
  (open) => {
    if (open) void playOpen();
    else void playClose();
  },
);

function onDocPointer(event: Event): void {
  if (!ui.searchOpen || !visible.value) return;
  if (panelRef.value?.contains(event.target as Node)) return;
  const target = event.target as Element | null;
  if (target?.closest("[data-search-trigger]")) return;
  ui.searchOpen = false;
}

onMounted(() => {
  window.addEventListener("keydown", onGlobalKeydown);
  window.addEventListener("keydown", onEscapeCapture, true);
  document.addEventListener("pointerdown", onDocPointer);
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", onGlobalKeydown);
  window.removeEventListener("keydown", onEscapeCapture, true);
  document.removeEventListener("pointerdown", onDocPointer);
  if (timer) clearTimeout(timer);
  clearMotionTimers();
});
</script>

<template>
  <Teleport to="body">
    <div
      v-if="visible"
      ref="panelRef"
      class="palette-shell"
      :data-phase="phase"
      :style="panelStyle"
      role="dialog"
      aria-label="搜索知识库"
    >
      <div class="palette__body" @keydown="onKeydown">
        <div class="palette__input-row">
          <span class="palette__icon" aria-hidden="true">
            <svg viewBox="0 0 16 16" width="16" height="16" fill="none">
              <circle cx="7" cy="7" r="4.2" stroke="currentColor" stroke-width="1.5" />
              <path d="m10.2 10.2 3 3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
            </svg>
          </span>
          <input
            ref="inputRef"
            v-model="query"
            class="palette__input"
            type="search"
            placeholder="搜索文档标题与正文…"
            autocomplete="off"
            spellcheck="false"
            aria-label="搜索知识库"
          />
          <NSpin v-if="loading" :size="14" />
          <button
            v-if="query"
            type="button"
            class="palette__clear"
            aria-label="清空搜索"
            @click="query = ''"
          >
            ×
          </button>
          <kbd class="palette__kbd">Esc</kbd>
        </div>

        <template v-if="!query.trim()">
          <div v-if="recent.length" class="palette__section">
            <div class="palette__section-head">
              <span>搜索历史</span>
              <button class="palette__link" type="button" @click="clearRecent">清除历史</button>
            </div>
            <button
              v-for="term in recent"
              :key="term"
              class="palette__chip"
              type="button"
              @click="query = term"
            >
              <span class="palette__chip-icon" aria-hidden="true">↺</span>{{ term }}
            </button>
          </div>
          <div v-else class="palette__idle">
            <span class="palette__idle-icon" aria-hidden="true">⌕</span>
            <strong>输入关键词，找到书里的那一段</strong>
            <span>可以搜概念、公式名或章节标题；输入后会先给出「猜你想找」。</span>
          </div>
        </template>

        <div v-if="errorMsg" class="palette__error" role="alert">{{ errorMsg }}</div>

        <div v-if="searching" class="palette__searching" role="status">
          <span class="palette__pulse" aria-hidden="true" />
          正在猜你想找…
        </div>

        <div v-if="query.trim() && guesses.length && !searching" class="palette__guesses">
          <div class="palette__section-head">
            <span>猜你想找</span>
            <span class="palette__guess-note">点击直接打开</span>
          </div>
          <button
            v-for="(hit, index) in guesses"
            :key="`guess-${hit.id}`"
            class="palette__guess"
            type="button"
            @click="open(index)"
          >
            <span class="palette__guess-dot" aria-hidden="true" />
            <span class="palette__guess-title">{{ hit.title }}</span>
            <span class="palette__guess-path">{{ hit.path }}</span>
          </button>
        </div>

        <div v-if="items.length" class="palette__results">
          <div class="palette__meta">
            猜你想找的相关内容 · 共 {{ total }} 条<span v-if="tookMs"> · {{ tookMs }}ms</span>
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

        <div
          v-else-if="query.trim() && !searching && !errorMsg && results !== null"
          class="palette__empty"
        >
          没有匹配「{{ query.trim() }}」的内容。换一个概念名或更短的词试试。
        </div>

        <div class="palette__hint">
          <span><kbd>↑</kbd><kbd>↓</kbd> 选择</span>
          <span><kbd>Enter</kbd> 打开</span>
          <span><kbd>Esc</kbd> 收起</span>
          <span class="palette__hint-tip">搜索范围：当前可访问的所有书籍</span>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.palette-shell {
  position: fixed;
  z-index: 72;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid color-mix(in srgb, var(--c-accent) 17%, var(--c-border));
  border-radius: 20px;
  background: color-mix(in srgb, var(--c-bg-elev) 97%, transparent);
  box-shadow:
    0 26px 70px rgb(21 31 51 / 20%),
    0 4px 14px rgb(21 31 51 / 10%);
  backdrop-filter: blur(22px) saturate(1.25);
  transform-origin: top left;
  will-change: top, left, width, height, border-radius;
}

.palette-shell[data-phase="opening"] {
  transition:
    top 290ms cubic-bezier(0.22, 1, 0.36, 1),
    left 290ms cubic-bezier(0.22, 1, 0.36, 1),
    width 290ms cubic-bezier(0.22, 1, 0.36, 1),
    height 290ms cubic-bezier(0.22, 1, 0.36, 1),
    border-radius 220ms ease;
}

.palette-shell[data-phase="closing"] {
  border-radius: 999px;
  box-shadow: none;
  transition:
    top 230ms cubic-bezier(0.4, 0, 0.2, 1),
    left 230ms cubic-bezier(0.4, 0, 0.2, 1),
    width 230ms cubic-bezier(0.4, 0, 0.2, 1),
    height 230ms cubic-bezier(0.4, 0, 0.2, 1),
    border-radius 180ms ease,
    opacity 90ms ease 120ms;
  opacity: 0;
}

.palette__body {
  display: flex;
  flex-direction: column;
  min-height: 0;
  height: 100%;
  opacity: 0;
  transition: opacity 150ms ease;
}

.palette-shell[data-phase="opening"] .palette__body,
.palette-shell[data-phase="settled"] .palette__body {
  opacity: 1;
  transition: opacity 180ms ease 100ms;
}

.palette-shell[data-phase="closing"] .palette__body {
  opacity: 0;
  transition: opacity 70ms ease;
}

.palette__input-row {
  display: flex;
  align-items: center;
  flex: none;
  gap: 10px;
  padding: 15px 16px;
  border-bottom: 1px solid var(--c-border);
  background: color-mix(in srgb, var(--c-bg-elev) 84%, var(--c-accent) 7%);
}

.palette__icon {
  display: grid;
  place-items: center;
  flex: none;
  color: var(--c-accent);
}

.palette__input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--c-text);
  font-size: 16px;
  font-weight: 520;
  font-family: inherit;
}

.palette__input::placeholder {
  color: var(--c-text-faint);
  font-size: var(--fs-base);
  font-weight: 400;
}

.palette__input::-webkit-search-cancel-button {
  display: none;
}

.palette__clear {
  display: grid;
  place-items: center;
  flex: none;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 8px;
  background: var(--c-bg-hover);
  color: var(--c-text-muted);
  font: inherit;
  font-size: 18px;
  cursor: pointer;
}

.palette__clear:hover {
  color: var(--c-text);
}

.palette__kbd {
  flex: none;
  padding: 2px 6px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: var(--c-bg-elev);
  color: var(--c-text-faint);
  font-size: 10px;
  line-height: 1.4;
  box-shadow: var(--nm-inset-sm);
}

.palette__section {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  flex: none;
  padding: 14px 16px 10px;
}

.palette__section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  margin-bottom: 1px;
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
  font-weight: 600;
  letter-spacing: 0.03em;
}

.palette__link {
  padding: 0;
  border: 0;
  background: none;
  color: var(--c-accent);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
}

.palette__chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 10px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color 150ms ease, color 150ms ease, background 150ms ease;
  box-shadow: var(--nm-inset-sm);
}

.palette__chip:hover {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
  color: var(--c-accent);
}

.palette__chip-icon {
  opacity: 0.5;
}

.palette__idle {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  flex: 1;
  gap: 5px;
  padding: 26px;
  color: var(--c-text-muted);
  text-align: center;
}

.palette__idle-icon {
  display: grid;
  place-items: center;
  width: 42px;
  height: 42px;
  margin-bottom: 5px;
  border-radius: 14px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: 23px;
}

.palette__idle strong {
  color: var(--c-text);
  font-size: var(--fs-base);
}

.palette__idle span:last-child {
  max-width: 390px;
  font-size: var(--fs-xs);
  line-height: 1.7;
}

.palette__searching {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
  padding: 17px 17px 10px;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.palette__pulse {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--c-accent);
  animation: palette-pulse 1.1s ease-in-out infinite;
}

.palette__guesses {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  flex: none;
  padding: 12px 14px 10px;
  border-bottom: 1px solid var(--c-border);
  background: color-mix(in srgb, var(--c-accent) 3%, transparent);
}

.palette__guesses .palette__section-head {
  padding: 0 2px;
  margin-bottom: 0;
}

.palette__guesses .palette__section-head > span:first-child {
  color: var(--c-accent);
  font-weight: 700;
}

.palette__guess-note {
  font-weight: 400;
  opacity: 0.8;
}

.palette__guess {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  padding: 5px 10px;
  border: 1px solid color-mix(in srgb, var(--c-accent) 19%, var(--c-border));
  border-radius: 999px;
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
}

.palette__guess:hover {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
  color: var(--c-accent);
}

.palette__guess-dot {
  flex: none;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--c-accent);
}

.palette__guess-title {
  overflow: hidden;
  font-weight: 620;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.palette__guess-path {
  overflow: hidden;
  color: var(--c-text-faint);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.palette__error {
  padding: 18px 16px;
  color: var(--c-danger);
  font-size: var(--fs-sm);
}

.palette__results {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.palette__meta {
  padding: 9px 16px;
  border-bottom: 1px solid var(--c-border);
  color: var(--c-text-faint);
  font-size: 11.5px;
}

.palette__hit {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  grid-template-areas:
    "title path"
    "snippet snippet"
    "tags tags";
  gap: 3px 12px;
  width: 100%;
  padding: 11px 16px;
  border: 0;
  border-bottom: 1px solid var(--c-border);
  background: transparent;
  color: inherit;
  font-family: inherit;
  text-align: left;
  cursor: pointer;
}

.palette__hit--active {
  background: var(--c-accent-soft);
}

.palette__hit:hover {
  background: var(--c-bg-hover);
}

.palette__hit-title {
  grid-area: title;
  overflow: hidden;
  color: var(--c-text);
  font-size: var(--fs-sm);
  font-weight: 650;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.palette__hit-path {
  grid-area: path;
  max-width: 15rem;
  overflow: hidden;
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.palette__hit-snippet {
  grid-area: snippet;
  display: -webkit-box;
  overflow: hidden;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.6;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
}

.palette__hit-snippet :deep(mark) {
  padding: 0 2px;
  border-radius: 2px;
  background: var(--c-mark);
  color: inherit;
}

.palette__hit-tags {
  grid-area: tags;
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 2px;
}

.palette__tag {
  padding: 1px 5px;
  border-radius: var(--r-sm);
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: 10px;
}

.palette__empty {
  flex: 1;
  padding: 28px 18px;
  color: var(--c-text-faint);
  font-size: var(--fs-sm);
  line-height: 1.8;
  text-align: center;
}

.palette__hint {
  display: flex;
  align-items: center;
  flex: none;
  flex-wrap: wrap;
  gap: 6px 12px;
  padding: 9px 14px;
  border-top: 1px solid var(--c-border);
  background: var(--c-bg-sunken);
  color: var(--c-text-faint);
  font-size: 11px;
  box-shadow: var(--nm-inset-sm);
}

.palette__hint > span {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.palette__hint kbd {
  display: inline-grid;
  place-items: center;
  min-width: 19px;
  height: 18px;
  padding: 0 4px;
  border: 1px solid transparent;
  border-bottom-width: 2px;
  border-radius: 5px;
  background: var(--c-bg-elev);
  font-size: 9.5px;
  box-shadow: var(--nm-inset-sm);
}

.palette__hint-tip {
  margin-left: auto;
}

@keyframes palette-pulse {
  0%,
  100% {
    opacity: 0.35;
    transform: scale(0.8);
  }
  50% {
    opacity: 1;
    transform: scale(1.15);
  }
}

@media (max-width: 640px) {
  .palette-shell {
    border-radius: 17px;
  }
  .palette__input-row {
    padding: 12px 12px;
  }
  .palette__input {
    font-size: 15px;
  }
  .palette__kbd,
  .palette__hint-tip {
    display: none;
  }
  .palette__hint {
    justify-content: center;
  }
  .palette__guess-path {
    display: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .palette-shell[data-phase="opening"],
  .palette-shell[data-phase="closing"],
  .palette__body,
  .palette__pulse {
    transition: none !important;
    animation: none !important;
  }
}
</style>
