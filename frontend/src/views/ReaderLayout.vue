<script setup lang="ts">
/**
 * Reader shell: header, sidebar, routed content, watermark, search overlay.
 *
 * This is the layout every authenticated route renders inside, so it owns the
 * one-time work that all of them depend on: loading the space list. Without it
 * the header's space switcher would be empty on a deep link straight to a
 * document, which is the most common way a user arrives (a shared URL).
 *
 * Copy and context-menu are deterred here rather than in each view. Both are
 * deterrents, not controls -- determined users can retrieve the same text from
 * the network tab -- but they stop the accidental Ctrl+C that leads to notes
 * circulating without attribution.
 */
import { useMessage } from "naive-ui";
import { onBeforeUnmount, onMounted, watch } from "vue";
import { useRoute } from "vue-router";

import AppHeader from "@/components/layout/AppHeader.vue";
import AppSidebar from "@/components/layout/AppSidebar.vue";
import WatermarkLayer from "@/components/layout/WatermarkLayer.vue";
import CommandPalette from "@/components/search/CommandPalette.vue";
import { useAuthStore } from "@/stores/auth";
import { useReaderStore } from "@/stores/reader";
import { useUiStore } from "@/stores/ui";

const reader = useReaderStore();
const ui = useUiStore();
const auth = useAuthStore();
const route = useRoute();
const message = useMessage();

/**
 * Apply the UI store's font size to the prose root.
 *
 * Set as a CSS variable on <html> rather than bound inline on each document, so
 * the three-step scale applies to every prose surface (documents, search
 * snippets) from one place.
 */
function applyFontScale(): void {
  document.documentElement.style.setProperty("--prose-size", `${ui.fontSize}px`);
}

watch(() => ui.fontSize, applyFontScale, { immediate: true });

function deterCopy(event: ClipboardEvent): void {
  // Allow copying a short selection: quoting a formula or a sentence is normal
  // reading behaviour, and blocking it makes the site feel hostile. Only bulk
  // selection is deterred.
  const selection = window.getSelection()?.toString() ?? "";
  if (selection.length <= 160) {
    return;
  }
  event.preventDefault();
  message.warning("内容受版权保护，仅支持少量引用复制");
}

function deterContextMenu(event: MouseEvent): void {
  // Images and links keep their native menu: saving an attachment or copying a
  // link URL is legitimate and unrelated to bulk text extraction.
  const target = event.target as HTMLElement | null;
  if (target?.closest("a, img, input, textarea, code, pre")) {
    return;
  }
  event.preventDefault();
  message.info("右键菜单已禁用，内容受版权保护");
}

onMounted(() => {
  applyFontScale();
  document.addEventListener("copy", deterCopy);
  document.addEventListener("contextmenu", deterContextMenu);
  void reader.loadSpaces();
});

onBeforeUnmount(() => {
  document.removeEventListener("copy", deterCopy);
  document.removeEventListener("contextmenu", deterContextMenu);
});

// Deep links into /s/:slug must populate the tree even though the header's
// switcher was never used, so the sidebar is not empty on first paint.
watch(
  () => route.params.slug,
  (slug) => {
    if (typeof slug === "string" && slug && slug !== reader.currentSpaceSlug) {
      reader.clearDoc();
      void reader.loadTree(slug);
    }
  },
  { immediate: true },
);
</script>

<template>
  <div class="reader-layout">
    <AppHeader />

    <button
      class="reader-layout__drawer-toggle"
      type="button"
      :aria-expanded="!ui.sidebarCollapsed"
      aria-label="切换文档目录"
      @click="ui.toggleSidebar()"
    >
      {{ ui.sidebarCollapsed ? "☰" : "✕" }}
    </button>

    <div class="reader-layout__body">
      <AppSidebar />

      <!-- The sidebar's sibling is this COLUMN, not the main pane: the footer
           lives inside it so that it spans only the content width. When the
           footer was a sibling of `__body` instead, it ran under the sidebar too,
           which both stopped the sidebar short of the viewport bottom and drew its
           `border-top` straight across the sidebar's background -- the visible
           "colour break" at the foot of the table of contents. -->
      <div class="reader-layout__content">
        <main class="reader-layout__main">
          <router-view />
        </main>

        <footer v-if="auth.user" class="reader-layout__footer">
          <span>{{ auth.user.email }}</span>
          <span class="reader-layout__sep">·</span>
          <span>内容受版权保护，仅供个人学习使用</span>
        </footer>
      </div>
    </div>

    <!-- Clicking the backdrop on a narrow viewport closes the drawer; on wide
         screens the sidebar is not an overlay, so there is nothing to dismiss. -->
    <div
      v-if="!ui.sidebarCollapsed"
      class="reader-layout__backdrop"
      @click="ui.toggleSidebar()"
    />

    <CommandPalette />
    <WatermarkLayer />
  </div>
</template>

<style scoped>
.reader-layout {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.reader-layout__body {
  display: flex;
  flex: 1;
  min-height: 0;
  /* `stretch` is what gives the sidebar the full column height; an explicit
     `height: 100%` on it resolves against this same box. */
  align-items: stretch;
}

/* The content COLUMN: main pane plus footer, stacked. This is the sidebar's
   sibling, so the sidebar now spans the full height beside it and its background
   reaches the viewport bottom. */
.reader-layout__content {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-width: 0;
  min-height: 0;
}

/* Not a scroller itself: it hands a DEFINITE height to whatever view renders
   inside, and that view owns its own scroll region. If this scrolled too, a long
   note would have two competing scrollers -- the note's own and this one -- and
   the header and footer would slide away mid-read.

   `min-height: 0` is what makes the flex child shrink to the available space
   instead of growing to fit content, which is the only way `height: 100%` inside
   a view resolves to something bounded. */
.reader-layout__main {
  flex: 1;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--c-bg);
}

.reader-layout__footer {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-4);
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  background: var(--c-bg-elev);
  border-top: 1px solid var(--c-border);
}

.reader-layout__sep {
  opacity: 0.6;
}

/* The drawer toggle is only meaningful when the sidebar overlays content. */
.reader-layout__drawer-toggle {
  display: none;
}

.reader-layout__backdrop {
  display: none;
}

@media (max-width: 900px) {
  .reader-layout__drawer-toggle {
    display: grid;
    place-items: center;
    position: fixed;
    left: var(--sp-3);
    bottom: var(--sp-4);
    z-index: calc(var(--z-drawer) + 1);
    /* 门禁二：44×44 是硬下限，42 会被真机判不合格。 */
    width: 44px;
    height: 44px;
    border: 1px solid var(--c-border);
    border-radius: 50%;
    background: var(--c-bg-elev);
    color: var(--c-text);
    box-shadow: var(--shadow-2);
    cursor: pointer;
    font-size: var(--fs-lg);
  }

  .reader-layout__backdrop {
    display: block;
    position: fixed;
    inset: var(--h-header) 0 0 0;
    z-index: calc(var(--z-drawer) - 1);
    background: rgb(0 0 0 / 38%);
  }
}
</style>
