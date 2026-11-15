<script setup lang="ts">
/**
 * Top bar: brand, space switcher, search entry, theme/font controls, user menu.
 *
 * The search field here is a *button* that opens the command palette rather
 * than a live input: the palette already owns keyboard handling, debouncing and
 * recent-history persistence, and a second input would duplicate all three while
 * fighting the Ctrl/Cmd+K binding for focus.
 */
import { NAvatar, NDropdown, NTag } from "naive-ui";
import type { DropdownOption } from "naive-ui";
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";

import { clearRenderCache } from "@/composables/useMarkdown";
import { useAuthStore } from "@/stores/auth";
import { useReaderStore } from "@/stores/reader";
import { useUiStore } from "@/stores/ui";

const auth = useAuthStore();
const reader = useReaderStore();
const ui = useUiStore();
const route = useRoute();
const router = useRouter();

/**
 * Primary navigation, visible in the top bar rather than hidden in the avatar
 * menu. Tags and the graph are ways to *browse* the library, so they belong
 * beside the space switcher; the avatar menu keeps them too, as a shortcut once
 * you know they exist.
 */
const navItems = [
  { route: "home", label: "首页", icon: "🏠" },
  { route: "tags", label: "标签", icon: "🏷️" },
  // The collection is a browsing mode like tags and the graph, so it belongs
  // beside them rather than buried in the avatar menu. Unlike the sidebar's
  // starred section -- which lists only the OPEN library -- this entry shows
  // every starred note across all libraries.
  { route: "starred", label: "收藏", icon: "★" },
  { route: "graph", label: "图谱", icon: "🕸️" },
  // 「我的学习」（C8）与浏览类入口并列：它是读者自己的数据面（看板/复习队列/
  // 导出/清空），不该藏进头像菜单 —— 用户想清空自己的数据时得找得到。
  { route: "learning", label: "我的学习", icon: "📊" },
  // 画线栏（I4）：与「我的学习」并列，同属读者自己的数据面。
  { route: "highlights", label: "我的画线", icon: "🖍️" },
] as const;

function goRoute(name: string): void {
  if (route.name === name) return;
  void router.push({ name });
}

const APP_TITLE = import.meta.env.VITE_APP_TITLE || "Flute";

/**
 * Licence badge shown next to the user, so an expiring subscription is visible
 * before it expires rather than only at the moment content stops loading (A6).
 */
const licenseBadge = computed(() => {
  const status = auth.user?.license_status ?? "none";
  if (status === "expired") {
    return { text: "已到期", type: "error" as const };
  }
  if (status === "revoked") {
    return { text: "已停用", type: "error" as const };
  }
  if (auth.isAdmin) {
    return { text: "管理员", type: "warning" as const };
  }
  return null;
});

/** Expiry date in the local calendar, for the badge tooltip. */
const expireText = computed(() => {
  const raw = auth.user?.license_expire_at;
  if (!raw) return "长期有效";
  const date = new Date(raw);
  return Number.isNaN(date.getTime()) ? raw : date.toLocaleDateString("zh-CN");
});

const themeLabel = computed(() => {
  const map: Record<string, string> = { light: "浅色", dark: "深色", system: "跟随系统" };
  return map[ui.themeMode] ?? "主题";
});

const fontLabel = computed(() => {
  const map: Record<string, string> = { small: "小", medium: "中", large: "大" };
  return map[ui.fontScale] ?? "中";
});

const userMenuOptions = computed<DropdownOption[]>(() => [
  {
    key: "email",
    label: auth.user?.email ?? "",
    disabled: true,
  },
  { type: "divider", key: "d1" },
  { key: "tags", label: "标签总览" },
  { key: "starred", label: "收藏夹" },
  { key: "graph", label: "知识图谱" },
  { type: "divider", key: "d2" },
  { key: "signout", label: "退出登录" },
]);

function onUserMenu(key: string): void {
  if (key === "signout") {
    // Documents are licence-scoped, so a cached render from this principal must
    // not survive into the next one's session.
    clearRenderCache();
    void auth.signOut().then(() => void router.push({ name: "login" }));
    return;
  }
  if (key === "tags") {
    void router.push({ name: "tags" });
    return;
  }
  if (key === "starred") {
    void router.push({ name: "starred" });
    return;
  }
  if (key === "graph") {
    void router.push({ name: "graph" });
  }
}

function openSearch(): void {
  ui.searchOpen = true;
}

function goHome(): void {
  void router.push({ name: "home" });
}

function selectSpace(slug: string): void {
  reader.clearDoc();
  void router.push({ name: "space", params: { slug } });
}
</script>

<template>
  <header class="app-header">
    <button
      class="app-header__brand"
      type="button"
      :title="APP_TITLE"
      @click="goHome"
    >
      <img class="app-header__logo" src="/flute.jpg" alt="Flute" />
      <span class="app-header__title">{{ reader.currentSpace?.name || APP_TITLE }}</span>
    </button>

    <nav v-if="reader.spaces.length" class="app-header__spaces" aria-label="知识库切换">
      <button
        v-for="space in reader.spaces"
        :key="space.id"
        class="app-header__space"
        :class="{ 'app-header__space--active': space.slug === reader.currentSpaceSlug }"
        type="button"
        @click="selectSpace(space.slug)"
      >
        {{ space.name }}
      </button>
    </nav>

    <nav class="app-header__nav" aria-label="浏览方式">
      <button
        v-for="item in navItems"
        :key="item.route"
        class="app-header__nav-item"
        :class="{ 'app-header__nav-item--active': route.name === item.route }"
        type="button"
        @click="goRoute(item.route)"
      >
        <span class="app-header__nav-icon" aria-hidden="true">{{ item.icon }}</span>
        <span class="app-header__nav-label">{{ item.label }}</span>
      </button>
    </nav>

    <button class="app-header__search" type="button" @click="openSearch">
      <span aria-hidden="true">🔍</span>
      <span class="app-header__search-text">搜索文档…</span>
      <kbd class="app-header__kbd">Ctrl K</kbd>
    </button>

    <div class="app-header__actions">
      <button
        class="app-header__icon-btn"
        type="button"
        :title="`主题：${themeLabel}（点击切换）`"
        @click="ui.cycleTheme()"
      >
        {{ ui.isDark ? "🌙" : "☀️" }}
      </button>
      <button
        class="app-header__icon-btn"
        type="button"
        :title="`字号：${fontLabel}（点击切换）`"
        @click="ui.cycleFont()"
      >
        字
      </button>

      <n-tag v-if="licenseBadge" :type="licenseBadge.type" size="small" round :bordered="false">
        {{ licenseBadge.text }}
      </n-tag>
      <span class="app-header__expire" :title="`有效期至 ${expireText}`">{{ expireText }}</span>

      <n-dropdown
        trigger="click"
        :options="userMenuOptions"
        @select="onUserMenu"
      >
        <button class="app-header__avatar-btn" type="button" :title="auth.user?.email">
          <n-avatar :size="28" round>
            {{ (auth.user?.email ?? "?").slice(0, 1).toUpperCase() }}
          </n-avatar>
        </button>
      </n-dropdown>
    </div>
  </header>
</template>

<style scoped>
.app-header {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  height: var(--h-header);
  padding: 0 var(--sp-4);
  background: var(--c-bg-elev);
  border-bottom: 1px solid var(--c-border);
  position: sticky;
  top: 0;
  z-index: var(--z-header);
}

.app-header__brand {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  border: 0;
  background: none;
  cursor: pointer;
  padding: 0;
  color: var(--c-text);
  font-family: inherit;
  flex: none;
  max-width: 16rem;
}

.app-header__logo {
  flex: none;
  width: 26px;
  height: 26px;
  border-radius: 50%;
  object-fit: cover;
}

.app-header__title {
  font-size: var(--fs-base);
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.app-header__spaces {
  display: flex;
  gap: var(--sp-1);
  overflow-x: auto;
  scrollbar-width: none;
  flex: none;
  max-width: 22rem;
}

.app-header__spaces::-webkit-scrollbar {
  display: none;
}

.app-header__space {
  border: 1px solid transparent;
  background: none;
  color: var(--c-text-muted);
  border-radius: var(--r-md);
  padding: 3px 10px;
  font-size: var(--fs-sm);
  cursor: pointer;
  white-space: nowrap;
  font-family: inherit;
}

.app-header__space:hover {
  background: var(--c-bg-hover);
  color: var(--c-text);
}

.app-header__space--active {
  background: var(--c-accent-soft);
  color: var(--c-accent);
  border-color: color-mix(in srgb, var(--c-accent) 25%, transparent);
}

.app-header__nav {
  display: flex;
  align-items: center;
  gap: var(--sp-1);
  flex: none;
}

.app-header__nav-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: none;
  color: var(--c-text-muted);
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-sm);
  white-space: nowrap;
}

.app-header__nav-item:hover {
  background: var(--c-bg-hover);
  color: var(--c-text);
}

.app-header__nav-item--active {
  background: var(--c-accent-soft);
  color: var(--c-accent);
  border-color: color-mix(in srgb, var(--c-accent) 25%, transparent);
  font-weight: 560;
}

.app-header__nav-icon {
  font-size: var(--fs-sm);
  line-height: 1;
}

.app-header__search {
  flex: 1;
  min-width: 8rem;
  max-width: 30rem;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  height: 32px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  color: var(--c-text-faint);
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-sm);
  margin-left: auto;
}

.app-header__search:hover {
  border-color: var(--c-border-strong);
  color: var(--c-text-muted);
}

.app-header__search-text {
  flex: 1;
  text-align: left;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.app-header__kbd {
  flex: none;
  border: 1px solid var(--c-border-strong);
  border-bottom-width: 2px;
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  padding: 0 5px;
  font-size: 10px;
  color: var(--c-text-faint);
}

.app-header__actions {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex: none;
}

.app-header__icon-btn {
  width: 30px;
  height: 30px;
  display: grid;
  place-items: center;
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: none;
  cursor: pointer;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  font-family: inherit;
}

.app-header__icon-btn:hover {
  background: var(--c-bg-hover);
  border-color: var(--c-border);
}

.app-header__expire {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  white-space: nowrap;
}

.app-header__avatar-btn {
  border: 0;
  background: none;
  padding: 0;
  cursor: pointer;
  border-radius: 50%;
  line-height: 0;
}

/* Narrow screens: drop the secondary labels before dropping the controls. */
@media (max-width: 900px) {
  .app-header__search-text,
  .app-header__expire,
  .app-header__kbd,
  .app-header__nav-label {
    display: none;
  }

  .app-header__nav-item {
    padding: 0 var(--sp-2);
  }

  .app-header__search {
    max-width: 3rem;
    padding: 0;
    justify-content: center;
  }
}

@media (max-width: 680px) {
  .app-header__spaces {
    display: none;
  }
}
</style>
