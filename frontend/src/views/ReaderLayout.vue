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
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";

import AiCapsule from "@/components/ai/AiCapsule.vue";
import AppHeader from "@/components/layout/AppHeader.vue";
import AppSidebar from "@/components/layout/AppSidebar.vue";
import WatermarkLayer from "@/components/layout/WatermarkLayer.vue";
import ScientificCalculator from "@/components/common/ScientificCalculator.vue";
import ScrollTopButton from "@/components/common/ScrollTopButton.vue";
import { useAccessStore } from "@/stores/access";
import { useAuthStore } from "@/stores/auth";
import { useProjectStore } from "@/stores/project";
import { useReaderStore } from "@/stores/reader";
import { FONT_FAMILY_STACKS, useUiStore } from "@/stores/ui";

const reader = useReaderStore();
const ui = useUiStore();
const auth = useAuthStore();
const access = useAccessStore();
const projectBook = useProjectStore();
const route = useRoute();
const message = useMessage();

/** v4.0.1：主栏外壳；每个页面自己滚动，回到顶部按钮跟随其中的主滚动区。 */
const mainEl = ref<HTMLElement | null>(null);
const scrollTop = ref<InstanceType<typeof ScrollTopButton> | null>(null);
watch(
  () => route.fullPath,
  () => scrollTop.value?.reset(),
);

// The personal project book is account data, not global browser state. Clear a
// previous account's in-memory/local cache synchronously before any signed-in
// page (including the home project strip) renders, then load this account's
// cloud snapshot. ProjectView refreshes again later only when it isn't the
// initial in-flight load.
watch(
  // 试用账号没有项目本，不去拉（后端会 403）；激活后 isTrial 变化会补拉一次。
  [() => auth.user?.id, () => access.isTrial] as const,
  ([id, isTrial]) => {
    if (!id) return;
    projectBook.prepareAccount(id);
    if (!isTrial) void projectBook.loadFromCloud(id);
  },
  { immediate: true },
);

/**
 * 文档栏只在「有文档上下文」的页面出现。
 *
 * 首页是挑书的入口，此时还没有选中任何一本书，侧栏必然显示「这里还没有内容」
 * 外加一个 0 计数 —— 一整条空白栏占掉近 300px，却没有任何可操作信息。
 * 标签/收藏/图谱/学习/画线同理：它们是跨书的数据面，文档树对它们没有意义。
 */
const SIDEBAR_ROUTES = new Set(["space", "doc"]);
const showSidebar = computed(() => SIDEBAR_ROUTES.has(String(route.name ?? "")));

/**
 * v2.0.0 视觉重塑：底部常驻 AI 胶囊只在「正在读一篇笔记」时出现。
 *
 * 首页/标签/学习等跨书数据面没有当前文档语境，胶囊在那里没有可问的对象；
 * 书首页（space）还没选中笔记，同样不显示。slug 直接取路由参数——深链直达
 * 文档时 reader store 可能还没加载完，路由参数才是第一手事实。
 */
const capsuleSlug = computed(() =>
  route.name === "doc" && typeof route.params.slug === "string" ? route.params.slug : "",
);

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

/**
 * V2.1.1（契约14）：正文字体族 → --prose-font（base.css body 引用）。
 * 系统默认档移除变量，让 body 的 var(..., 原栈) 兜底生效。
 */
function applyFontFamily(): void {
  const stack =
    ui.fontFamily === "system" ? null : FONT_FAMILY_STACKS[ui.fontFamily] ?? null;
  if (stack) {
    document.documentElement.style.setProperty("--prose-font", stack);
  } else {
    document.documentElement.style.removeProperty("--prose-font");
  }
}

watch(() => ui.fontFamily, applyFontFamily, { immediate: true });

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
  applyFontFamily();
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
      v-if="showSidebar"
      class="reader-layout__drawer-toggle"
      type="button"
      :aria-expanded="!ui.sidebarCollapsed"
      aria-label="切换文档目录"
      @click="ui.toggleSidebar()"
    >
      <svg viewBox="0 0 16 16" width="15" height="15" fill="none" aria-hidden="true">
        <path
          v-if="ui.sidebarCollapsed"
          d="M2.5 4h11M2.5 8h11M2.5 12h11"
          stroke="currentColor"
          stroke-width="1.6"
          stroke-linecap="round"
        />
        <path
          v-else
          d="M4 4l8 8M12 4l-8 8"
          stroke="currentColor"
          stroke-width="1.6"
          stroke-linecap="round"
        />
      </svg>
    </button>

    <div class="reader-layout__body">
      <AppSidebar v-if="showSidebar" />

      <!-- The sidebar's sibling is this COLUMN, not the main pane: the footer
           lives inside it so that it spans only the content width. When the
           footer was a sibling of `__body` instead, it ran under the sidebar too,
           which both stopped the sidebar short of the viewport bottom and drew its
           `border-top` straight across the sidebar's background -- the visible
           "colour break" at the foot of the table of contents. -->
      <div class="reader-layout__content">
        <main
          ref="mainEl"
          class="reader-layout__main"
          :class="{ 'reader-layout__main--ai-open': ui.aiRailOpen }"
        >
          <!-- 方向性转场：v2.4.0 改为短重叠。旧页绝对定位淡出、新页立即占位，
               不再先完全透明 240ms 再淡入，消除导航时中间一整段空白/骨架闪烁。 -->
          <router-view v-slot="{ Component }">
            <transition :name="`page-${ui.navDirection}`">
              <component :is="Component" />
            </transition>
          </router-view>
          <ScrollTopButton ref="scrollTop" :target="mainEl" deep />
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
      v-if="showSidebar && !ui.sidebarCollapsed"
      class="reader-layout__backdrop"
      @click="ui.toggleSidebar()"
    />

    <!-- v2.0.0：笔记阅读时底部常驻的液态玻璃 AI 胶囊（模式抽屉 + 渐隐气泡）。 -->
    <AiCapsule :slug="capsuleSlug" />

    <ScientificCalculator />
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

/* ---- 方向性页面转场 ----------------------------------------------------
   位移量刻意小（22px）：这是「整页平移」的方向暗示，不是幻灯片式大幅横移。
   过大位移会让长文档在切换时把滚动容器撑出横向滚动条。
   进场用减速曲线（快出慢停），离场用加速曲线，符合物理直觉。 */
.page-forward-enter-active,
.page-back-enter-active {
  position: relative;
  z-index: 1;
  transition:
    opacity 200ms ease,
    transform 260ms cubic-bezier(0.22, 1, 0.36, 1);
}

.page-forward-leave-active,
.page-back-leave-active {
  position: absolute;
  inset: 0;
  z-index: 0;
  overflow: hidden;
  pointer-events: none;
  transition:
    opacity 140ms ease,
    transform 180ms cubic-bezier(0.4, 0, 1, 1);
}

.page-forward-enter-from {
  opacity: 0;
  transform: translateX(22px);
}

.page-forward-leave-to {
  opacity: 0;
  transform: translateX(-16px);
}

.page-back-enter-from {
  opacity: 0;
  transform: translateX(-22px);
}

.page-back-leave-to {
  opacity: 0;
  transform: translateX(16px);
}

@media (prefers-reduced-motion: reduce) {
  .page-forward-enter-active,
  .page-back-enter-active,
  .page-forward-leave-active,
  .page-back-leave-active {
    transition-duration: 1ms;
  }
  .page-forward-enter-from,
  .page-forward-leave-to,
  .page-back-enter-from,
  .page-back-leave-to {
    transform: none;
  }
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
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  /* 平板/电脑右侧留出 44px 边缘槽给计算器把手，正文永远不会被它盖住。 */
  margin-right: 44px;
  background: var(--c-bg);
  /* 1.2.1 任务七：AI 右栏开合时主区宽度连续过渡（与右栏滑入同节奏）。
     v1.2.4：过渡对象从 padding-right 改为 margin-right（见下）。 */
  transition: margin-right 300ms cubic-bezier(0.22, 1, 0.36, 1);
}

/* 右栏展开：主区右侧让出同宽空间（平板/电脑同规则）。
   v1.2.4：padding 会收窄内容盒、把正文挤窄；margin 只缩外盒——
   DocView 根盒用负 margin-right 抵消回原宽（max-width 同步补偿），
   被右栏遮住的部分横向可滚。≤900px 走底部抽屉，此旗标恒 false。 */
.reader-layout__main--ai-open {
  margin-right: var(--w-ai-rail);
  margin-right: calc(var(--w-ai-rail) + 44px);
}

@media (max-width: 640px) {
  .reader-layout__main {
    margin-right: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .reader-layout__main {
    transition: none;
  }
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
    border: 1px solid var(--nm-edge);
    border-radius: 50%;
    background: var(--c-bg-elev);
    color: var(--c-text);
    box-shadow: var(--shadow-2);
    cursor: pointer;
    font-size: var(--fs-lg);
  }

  .reader-layout__drawer-toggle:active:not(:disabled) {
    box-shadow: var(--nm-inset-sm);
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
