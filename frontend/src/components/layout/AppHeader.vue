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
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";

import FeedbackDialog from "@/components/common/FeedbackDialog.vue";
import { clearRenderCache } from "@/composables/useMarkdown";
import { useAuthStore } from "@/stores/auth";

import { useUiStore } from "@/stores/ui";

const auth = useAuthStore();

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
  { route: "home", label: "首页" },
  { route: "tags", label: "标签" },
  // The collection is a browsing mode like tags and the graph, so it belongs
  // beside them rather than buried in the avatar menu. Unlike the sidebar's
  // starred section -- which lists only the OPEN library -- this entry shows
  // every starred note across all libraries.
  { route: "starred", label: "收藏" },
  { route: "graph", label: "图谱" },
  // 「我的学习」（C8）与浏览类入口并列：它是读者自己的数据面（看板/复习队列/
  // 导出/清空），不该藏进头像菜单 —— 用户想清空自己的数据时得找得到。
  { route: "learning", label: "我的学习" },
  // 画线栏（I4）：与「我的学习」并列，同属读者自己的数据面。
  { route: "highlights", label: "我的画线" },
] as const;

/** 常驻口号，取代原来重复显示的知识库名。 */
const SLOGAN = "让知识真正被看见";

/**
 * 导航条上滑动的高亮块位置。
 *
 * 为什么用「一个绝对定位的块 + transform」而不是给每个按钮加背景：
 * 后者切换时是「这里消失、那里出现」的两段闪变；前者是一个实体从旧位置
 * **滑到**新位置，方向感与页面转场一致，也是用户要的「高亮框平移」。
 */
const navRef = ref<HTMLElement | null>(null);
const indicator = ref({ x: 0, width: 0, ready: false });

/** 量出当前激活按钮的位置，把高亮块移过去。 */
function syncIndicator(): void {
  const nav = navRef.value;
  if (!nav) return;
  const active = nav.querySelector<HTMLElement>("[data-active='true']");
  if (!active) {
    indicator.value = { ...indicator.value, ready: false };
    return;
  }
  indicator.value = {
    x: active.offsetLeft,
    width: active.offsetWidth,
    ready: true,
  };
}

/**
 * 页面转场方向：目标在当前项右侧就往右推，左侧就往左推。
 *
 * 存进 ui store 而不是组件本地：真正做位移动画的是 ReaderLayout 里的
 * <router-view> 外壳，它需要知道方向才能选对进场/离场曲线。
 */
function goRoute(name: string): void {
  if (route.name === name) return;
  const from = navItems.findIndex((i) => i.route === route.name);
  const to = navItems.findIndex((i) => i.route === name);
  // 非导航页（文档页等）找不到索引时按「往右」处理，保证方向始终有定义。
  ui.setNavDirection(from >= 0 && to >= 0 && to < from ? "back" : "forward");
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

// 到期日文本暂时不展示（模板中对应块已注释，初期可能是永久许可）。
// 恢复展示时加回：
//   const expireText = computed(() => {
//     const raw = auth.user?.license_expire_at;
//     if (!raw) return "长期有效";
//     const date = new Date(raw);
//     return Number.isNaN(date.getTime()) ? raw : date.toLocaleDateString("zh-CN");
//   });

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
  { key: "feedback", label: "问题反馈" },
  { key: "signout", label: "退出登录" },
]);

/** 问题反馈弹窗开关。放在顶栏是因为菜单入口在这里。 */
const feedbackOpen = ref(false);

function onUserMenu(key: string): void {
  if (key === "signout") {
    // Documents are licence-scoped, so a cached render from this principal must
    // not survive into the next one's session.
    clearRenderCache();
    void auth.signOut().then(() => void router.push({ name: "login" }));
    return;
  }
  if (key === "feedback") {
    feedbackOpen.value = true;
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

/**
 * 高亮块需要在三种时机重新量位置：挂载后、路由变化后、窗口尺寸变化后。
 *
 * 用 ResizeObserver 而不是只监听 window.resize：顶栏宽度还会因为「许可证徽标
 * 出现/消失」「口号在窄屏隐藏」而变化，这些都不触发 window.resize。
 */
let navObserver: ResizeObserver | null = null;

onMounted(() => {
  void nextTick(syncIndicator);
  if (typeof ResizeObserver !== "undefined" && navRef.value) {
    navObserver = new ResizeObserver(() => syncIndicator());
    navObserver.observe(navRef.value);
  }
  window.addEventListener("resize", syncIndicator);
});

onBeforeUnmount(() => {
  navObserver?.disconnect();
  navObserver = null;
  window.removeEventListener("resize", syncIndicator);
});

// 路由变了要等 DOM 上的 data-active 更新完再量，否则量到的是上一个按钮。
watch(
  () => route.name,
  () => void nextTick(syncIndicator),
);
</script>

<template>
  <header class="app-header">
    <button
      class="app-header__brand"
      type="button"
      :title="APP_TITLE"
      @click="goHome"
    >
      <img class="app-header__logo" src="/flute.jpg" alt="" />
      <span class="app-header__title">{{ APP_TITLE }}</span>
    </button>

    <!-- 口号常驻在 logo 右侧。原来这里是知识库名 + 下面一排同名的知识库按钮，
         同一个名字出现两次却都不承载新信息；换成口号后品牌表达稳定，
         知识库切换交给首页卡片与侧边栏，不再挤占顶栏。 -->
    <span class="app-header__slogan">{{ SLOGAN }}</span>

    <nav ref="navRef" class="app-header__nav" aria-label="浏览方式">
      <span
        class="app-header__nav-glide"
        :class="{ 'app-header__nav-glide--ready': indicator.ready }"
        :style="{ transform: `translateX(${indicator.x}px)`, width: `${indicator.width}px` }"
        aria-hidden="true"
      />
      <button
        v-for="item in navItems"
        :key="item.route"
        class="app-header__nav-item"
        :class="{ 'app-header__nav-item--active': route.name === item.route }"
        :data-active="route.name === item.route ? 'true' : 'false'"
        :aria-current="route.name === item.route ? 'page' : undefined"
        type="button"
        @click="goRoute(item.route)"
      >
        <span class="app-header__nav-label">{{ item.label }}</span>
      </button>
    </nav>

    <button class="app-header__search" type="button" @click="openSearch">
      <svg class="app-header__search-icon" viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
        <circle cx="7" cy="7" r="4.2" stroke="currentColor" stroke-width="1.5" />
        <path d="m10.2 10.2 3 3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
      </svg>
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
        {{ ui.isDark ? "深色" : "浅色" }}
      </button>
      <button
        class="app-header__icon-btn"
        type="button"
        :title="`字号：${fontLabel}（点击切换）`"
        @click="ui.cycleFont()"
      >
        字号
      </button>

      <n-tag v-if="licenseBadge" :type="licenseBadge.type" size="small" round :bordered="false">
        {{ licenseBadge.text }}
      </n-tag>
      <!-- 到期日期暂时不显示：初期发放的可能是永久许可，顶着一个具体日期
           反而让读者困惑（以为是倒计时）。数据结构保留，需要时把下面这块恢复即可。
      <span class="app-header__expire" :title="`访问权限有效期至 ${expireText}`">
        <span class="app-header__expire-label">有效期至</span>
        {{ expireText }}
      </span>
      -->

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

    <FeedbackDialog v-model="feedbackOpen" />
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

/* 口号：常驻、不参与交互，所以用 aria 之外的纯装饰排版。
   左侧一道渐变竖线把它与 logo 分隔，视觉上属于品牌区而不是导航区。 */
.app-header__slogan {
  flex: none;
  position: relative;
  padding-left: var(--sp-3);
  font-size: var(--fs-sm);
  letter-spacing: 0.06em;
  color: var(--c-text-muted);
  white-space: nowrap;
  background: linear-gradient(
    92deg,
    var(--c-text-muted),
    color-mix(in srgb, var(--c-accent) 65%, var(--c-text-muted))
  );
  -webkit-background-clip: text;
  background-clip: text;
  -webkit-text-fill-color: transparent;
}

.app-header__slogan::before {
  content: "";
  position: absolute;
  left: 0;
  top: 50%;
  transform: translateY(-50%);
  width: 1px;
  height: 16px;
  background: linear-gradient(
    to bottom,
    transparent,
    var(--c-border-strong),
    transparent
  );
}

.app-header__nav {
  position: relative;
  display: flex;
  align-items: center;
  gap: var(--sp-1);
  flex: none;
}

/* 滑动高亮块：一个实体在按钮之间平移，而不是各自闪变背景。
   缓动带轻微过冲（cubic-bezier 的 1.06），让方向感更明确。 */
.app-header__nav-glide {
  position: absolute;
  left: 0;
  top: 50%;
  height: 30px;
  margin-top: -15px;
  border-radius: var(--r-md);
  background: var(--c-accent-soft);
  border: 1px solid color-mix(in srgb, var(--c-accent) 28%, transparent);
  opacity: 0;
  pointer-events: none;
  transition:
    transform 420ms cubic-bezier(0.34, 1.06, 0.4, 1),
    width 420ms cubic-bezier(0.34, 1.06, 0.4, 1),
    opacity 200ms ease;
  z-index: 0;
}

.app-header__nav-glide--ready {
  opacity: 1;
}

.app-header__nav-item {
  position: relative;
  z-index: 1;
  display: inline-flex;
  align-items: center;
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
  transition: color 240ms ease;
}

.app-header__nav-item:hover {
  color: var(--c-text);
}

.app-header__nav-item--active {
  color: var(--c-accent);
  font-weight: 560;
}

.app-header__nav-label {
  line-height: 1;
}

.app-header__search-icon {
  flex: none;
  opacity: 0.8;
}

.app-header__expire-label {
  opacity: 0.7;
  margin-right: 3px;
}

.app-header__search {
  flex: 0 1 13rem;
  min-width: 7.5rem;
  max-width: 13rem;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  height: 32px;
  padding: 0 var(--sp-2);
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
  /* 单行不换行：之前「浅色/字号」两个字被 30px 宽的方框挤成竖排两行，
     看着像溢出。文本标签需要按内容撑开宽度。 */
  height: 26px;
  padding: 0 10px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  white-space: nowrap;
  border: 1px solid transparent;
  border-radius: var(--r-md);
  cursor: pointer;
  font-size: var(--fs-xs);
  font-weight: 560;
  letter-spacing: 0.04em;
  font-family: inherit;
  /* 与当前主题相反的底色：深色模式下按钮是浅色的、浅色模式下是深色的，
     一眼可辨「这是能切的开关」，也避免与背景同色而看不见。 */
  background: var(--c-text);
  color: var(--c-bg);
  transition:
    opacity 200ms ease,
    transform 260ms cubic-bezier(0.22, 1, 0.36, 1);
}

.app-header__icon-btn:hover {
  opacity: 0.85;
  transform: translateY(-1px);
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

/* Narrow screens: drop the secondary labels before dropping the controls.
   导航文字**不再隐藏** —— 去掉 emoji 后文字就是唯一的可辨识信息，
   隐藏它会让窄屏只剩一排空按钮。改为收窄内边距并优先牺牲口号。 */
@media (max-width: 1180px) {
  .app-header__slogan {
    display: none;
  }
}

@media (max-width: 900px) {
  .app-header__search-text,
  .app-header__expire,
  .app-header__kbd {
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

  .app-header__icon-btn {
    width: auto;
    padding: 0 var(--sp-2);
    font-size: var(--fs-xs);
  }
}

@media (max-width: 680px) {
  .app-header__title {
    display: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .app-header__nav-glide {
    transition-duration: 1ms;
  }
}
</style>
