<script setup lang="ts">
/**
 * Top bar: brand, space switcher, search entry, theme/font controls, user menu.
 *
 * The search field here is a *button* that opens the command palette rather
 * than a live input: the palette already owns keyboard handling, debouncing and
 * recent-history persistence, and a second input would duplicate all three while
 * fighting the Ctrl/Cmd+K binding for focus.
 */
import { NAvatar, NTag } from "naive-ui";
import type { DropdownOption } from "naive-ui";
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";

import { fetchShopOverview } from "@/api/shop";
import FeedbackDialog from "@/components/common/FeedbackDialog.vue";
import InviteDialog from "@/components/invite/InviteDialog.vue";
import CommandPalette from "@/components/search/CommandPalette.vue";
import TrialPill from "@/components/trial/TrialPill.vue";
import UserSettingsDialog from "@/components/UserSettingsDialog.vue";
import { clearRenderCache } from "@/composables/useMarkdown";
import { useAuthStore } from "@/stores/auth";
import { useSiteStore } from "@/stores/site";

import { useUiStore } from "@/stores/ui";

const auth = useAuthStore();

const ui = useUiStore();
const site = useSiteStore();
const route = useRoute();
const router = useRouter();

type WebkitFullscreenDocument = Document & {
  webkitFullscreenElement?: Element | null;
  webkitFullscreenEnabled?: boolean;
  webkitExitFullscreen?: () => void | Promise<void>;
};
type WebkitFullscreenElement = HTMLElement & {
  webkitRequestFullscreen?: () => void | Promise<void>;
};

const isFullscreen = ref(false);
const fullscreenSupported = ref(true);
const fullscreenActionLabel = computed(() => (isFullscreen.value ? "退出全屏" : "全屏"));
const fullscreenIconPath = computed(() =>
  isFullscreen.value
    ? "M14 10l7-7M20 10h-6V4M3 21l7-7M4 14h6v6"
    : "M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7",
);

function fullscreenElement(): Element | null {
  const doc = document as WebkitFullscreenDocument;
  return doc.fullscreenElement ?? doc.webkitFullscreenElement ?? null;
}

function syncFullscreenState(): void {
  isFullscreen.value = fullscreenElement() !== null;
}

function detectFullscreenSupport(): boolean {
  const doc = document as WebkitFullscreenDocument;
  const root = document.documentElement as WebkitFullscreenElement;
  const enabled = doc.fullscreenEnabled ?? doc.webkitFullscreenEnabled ?? true;
  return enabled && typeof (root.requestFullscreen ?? root.webkitRequestFullscreen) === "function";
}

/** 顶栏全屏按钮随浏览器状态切换；Esc 退出也由 fullscreenchange 同步。 */
async function toggleFullscreen(): Promise<void> {
  if (!fullscreenSupported.value) return;
  const doc = document as WebkitFullscreenDocument;
  const root = document.documentElement as WebkitFullscreenElement;
  try {
    if (fullscreenElement()) {
      if (typeof doc.exitFullscreen === "function") await doc.exitFullscreen();
      else await doc.webkitExitFullscreen?.();
    } else if (typeof root.requestFullscreen === "function") {
      await root.requestFullscreen();
    } else {
      await root.webkitRequestFullscreen?.();
    }
  } catch {
    // Browser/permission refusal leaves fullscreenElement untouched; sync below
    // keeps the label truthful instead of optimistically showing "退出全屏".
  }
  syncFullscreenState();
}

/**
 * Primary navigation, visible in the top bar rather than hidden in the avatar
 * menu. Tags and the graph are ways to *browse* the library, so they belong
 * beside the space switcher; the avatar menu keeps them too, as a shortcut once
 * you know they exist.
 */
type LearnMode = "learn" | "graph" | null;

const LEARN_ROUTES = new Set(["learning", "notes", "starred", "highlights", "charts", "chart-detail"]);
const GRAPH_ROUTES = new Set(["graph", "tags", "tag-detail"]);

/** 「学」组依据当前路由在折叠态和两个展开态之间切换。 */
const learnMode = computed<LearnMode>(() => {
  const name = String(route.name ?? "");
  if (LEARN_ROUTES.has(name)) return "learn";
  if (GRAPH_ROUTES.has(name)) return "graph";
  return null;
});

const foldedLearnItems = [
  { route: "learning", label: "学习" },
  { route: "graph", label: "图谱和标签" },
] as const;
const expandedLearnItems = [
  { route: "learning", label: "我的学习" },
  { route: "notes", label: "笔记" },
  { route: "starred", label: "收藏" },
  { route: "highlights", label: "划线" },
  { route: "charts", label: "我的图表" },
] as const;
const expandedGraphItems = [
  { route: "graph", label: "图谱" },
  { route: "tags", label: "标签" },
] as const;

/**
 * V2.0.0「刷题」大模式入口（补充需求：大题陪写与改错题是它下面的两个
 * 小模式，顶栏只留一个按钮，模式切换在页内 tab 完成）。追加在既有导航
 * 之后，不改动原有条目的顺序（既有测试按索引点击前几项）。显隐依据公共
 * 配置 solve_enabled：关闭时隐藏入口；真正的闸在后端端点（关闭时 404），
 * 这里只是表现层。旧后端不带该字段时按开启处理，与后端 env 兜底同口径。
 */
const solveNavItems = computed(() =>
  site.config?.solve_enabled === false ? [] : [{ route: "solve", label: "刷题" }],
);

/** 改错题页属于「刷题」大模式：顶栏高亮仍落在刷题按钮上。 */
function navActive(routeName: string): boolean {
  if (route.name === routeName) return true;
  if (routeName === "home") {
    return ["home", "space", "doc"].includes(String(route.name ?? ""));
  }
  if (routeName === "project") {
    return ["pbl-micro", "pbl-path", "pbl-review", "project-workbench"].includes(String(route.name));
  }
  return routeName === "solve" && route.name === "correct";
}

/** 方向计算使用的路由顺序（学组折叠/展开都覆盖）。 */
const allNavItems = computed(() => [
  { route: "project", label: "项目" },
  ...solveNavItems.value,
  { route: "home", label: "首页" },
  ...expandedLearnItems,
  ...expandedGraphItems,
]);

/**
 * 导航条上滑动的高亮块位置。
 *
 * 为什么用「一个绝对定位的块 + transform」而不是给每个按钮加背景：
 * 后者切换时是「这里消失、那里出现」的两段闪变；前者是一个实体从旧位置
 * **滑到**新位置，方向感与页面转场一致，也是用户要的「高亮框平移」。
 */
const navRef = ref<HTMLElement | null>(null);
const indicator = ref({ x: 0, width: 0, ready: false });
/**
 * 学组三套内容叠在同一个网格里，但容器宽度只跟随当前那套（模板里绑到
 * `.app-header__nav-stack` 的 width）。null 表示还没量到，先按 grid 自然宽度走。
 */
const stackWidth = ref<number | null>(null);

/** 量出当前激活按钮的位置和当前学组的宽度。 */
function syncIndicator(): void {
  const nav = navRef.value;
  if (!nav) return;

  const stack = nav.querySelector<HTMLElement>(".app-header__nav-stack");
  const current = stack?.querySelector<HTMLElement>(".app-header__nav-cluster.is-current");
  let widthDelta = 0;
  if (stack && current) {
    const next = Math.round(current.getBoundingClientRect().width);
    if (next > 0) {
      // 新宽度还没生效（或正在过渡）时，stack 仍是旧宽度；排在其后的按钮会整体
      // 位移这么多。把它算进目标 x，高亮块的过渡就和宽度收放走同一条曲线。
      widthDelta = next - stack.getBoundingClientRect().width;
      if (stackWidth.value !== next) stackWidth.value = next;
    }
  }

  const active = nav.querySelector<HTMLElement>("[data-active='true']");
  if (!active) {
    indicator.value = { ...indicator.value, ready: false };
    return;
  }

  // 不能用 offsetLeft：切换动画里新 cluster 还带着 translateY(3px)，会临时
  // 成为按钮的 offsetParent，offsetLeft 直接变成 0。rect 不受 transform 影响；
  // 窄屏 nav 是横向滚动容器，补上 scrollLeft 才是 nav 的内容坐标。
  const navRect = nav.getBoundingClientRect();
  const rect = active.getBoundingClientRect();
  const afterStack = Boolean(
    stack &&
      !stack.contains(active) &&
      (stack.compareDocumentPosition(active) & Node.DOCUMENT_POSITION_FOLLOWING),
  );
  const next = {
    x: Math.round((rect.left - navRect.left + nav.scrollLeft + (afterStack ? widthDelta : 0)) * 100) / 100,
    width: Math.round(rect.width * 100) / 100,
    ready: true,
  };
  // ResizeObserver 在宽度过渡的每一帧都会回调；只有真的变了才赋值，避免同一目标
  // 被反复写入导致 CSS transition 每帧重启。
  const prev = indicator.value;
  if (
    !prev.ready ||
    Math.abs(prev.x - next.x) > 0.05 ||
    Math.abs(prev.width - next.width) > 0.05
  ) {
    indicator.value = next;
  }
}

/**
 * 页面转场方向：目标在当前项右侧就往右推，左侧就往左推。
 *
 * 存进 ui store 而不是组件本地：真正做位移动画的是 ReaderLayout 里的
 * <router-view> 外壳，它需要知道方向才能选对进场/离场曲线。
 */
function goRoute(name: string): void {
  if (route.name === name) return;
  const items = allNavItems.value;
  const from = items.findIndex((i) => i.route === route.name);
  const to = items.findIndex((i) => i.route === name);
  // 非导航页（文档页等）找不到索引时按「往右」处理，保证方向始终有定义。
  ui.setNavDirection(from >= 0 && to >= 0 && to < from ? "back" : "forward");
  void router.push({ name });
}

function isGroupItemActive(name: string): boolean {
  if (name === "tags" && route.name === "tag-detail") return true;
  if (name === "charts" && route.name === "chart-detail") return true;
  return route.name === name;
}

/**
 * v2.4.0：三套导航内容共用同一网格占位，容器宽度恒为最宽的那一套。
 * 不再逐帧量宽、不再裁切交叉淡出的两套按钮，也就没有文字半遮和底块回弹。
 */
function onResize(): void {
  syncIndicator();
}

/**
 * v1.6 需求5：返回上一级（首页标签左侧的左箭头圆角矩形，三端常驻）。
 *
 * 严格返回**上一页**（router.back()），不再按路由名硬跳固定层级——
 * 从标签页/收藏页进的文档，返回应回到那个列表而不是书目录。
 * 无浏览历史（直链/新开标签页进入）时兜底回首页。
 * 首页时按钮置灰（已在顶层）。转场方向记 back，与页面退场曲线一致。
 */
function goBack(): void {
  if (route.name === "home") return;
  ui.setNavDirection("back");
  // vue-router 4 在 history.state 里维护 position/back：back 为 null 表示
  // 当前条目之前没有本站历史，back() 会退出站点，必须兜底回首页。
  const state = window.history.state as { back?: string | null } | null;
  if (state && state.back != null) {
    router.back();
    return;
  }
  void router.push({ name: "home" });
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
  { key: "notes", label: "我的笔记" },
  { key: "tags", label: "标签总览" },
  { key: "starred", label: "收藏夹" },
  { key: "graph", label: "知识图谱" },
  { type: "divider", key: "d2" },
  // V2.1.1（契约14）：设置弹窗（字号三档 + 字体族），账号级偏好入口。
  { key: "settings", label: "设置" },
  // 订阅（v1.4）：与自建库页并列的第二个入口。放这里是因为「余额/购买」属于
  // 账号级事务，与标签/收藏这类内容入口分开一组。
  { key: "subscription", label: "订阅与 Credits" },
  { key: "invite", label: "邀请他人" },
  { key: "feedback", label: "问题反馈" },
  { key: "signout", label: "退出登录" },
]);

/** 问题反馈弹窗开关。放在顶栏是因为菜单入口在这里。 */
const feedbackOpen = ref(false);
/** 邀请他人弹窗开关（v1.5）。 */
const inviteOpen = ref(false);
/** V2.1.1 设置弹窗开关（字号/字体族）。 */
const settingsOpen = ref(false);

/**
 * 自定义头像菜单开关。不用 naive NDropdown：它的弹出是瞬时的、长度变化突兀，
 * 站主要求「丝滑」。自绘面板用 grid-rows 0fr↔1fr + 透明度/缩放过渡，展开与
 * 收起都是连续动画。
 */
const userMenuOpen = ref(false);
const userMenuRef = ref<HTMLElement | null>(null);

function toggleUserMenu(): void {
  userMenuOpen.value = !userMenuOpen.value;
}

function onDocPointer(e: Event): void {
  if (!userMenuOpen.value) return;
  const t = e.target as Node;
  if (userMenuRef.value && !userMenuRef.value.contains(t)) userMenuOpen.value = false;
}

/** 头像旁醒目积分余额（v1.5）：点击直达余额/订阅页。失败静默隐藏徽标。 */
const creditsBalance = ref<number | null>(null);
async function loadBalance(): Promise<void> {
  try {
    const ov = await fetchShopOverview();
    creditsBalance.value = ov.wallet.balance;
  } catch {
    creditsBalance.value = null;
  }
}
watch(
  () => auth.user?.id,
  (id) => {
    if (id) void loadBalance();
    else creditsBalance.value = null;
  },
  { immediate: true },
);
/** v2.0：余额不再只拉一次——30s 轮询 + 扣费/退款/取消后的跨页事件即时刷新。 */
let balanceTimer: ReturnType<typeof setInterval> | null = null;
function onCreditsChanged(): void {
  if (auth.user?.id) void loadBalance();
}
function goBalance(): void {
  void router.push({ name: "subscription" });
}

function onUserMenu(key: string): void {
  userMenuOpen.value = false;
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
  if (key === "settings") {
    settingsOpen.value = true;
    return;
  }
  if (key === "invite") {
    inviteOpen.value = true;
    return;
  }
  if (key === "notes") {
    void router.push({ name: "notes" });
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
    return;
  }
  if (key === "subscription") {
    void router.push({ name: "subscription" });
  }
}

function openSearch(): void {
  ui.searchOpen = true;
}

function goHome(): void {
  goRoute("home");
}

/**
 * 高亮块需要在三种时机重新量位置：挂载后、路由变化后、窗口尺寸变化后。
 *
 * 用 ResizeObserver 而不是只监听 window.resize：顶栏宽度还会因为「许可证徽标
 * 出现/消失」「口号在窄屏隐藏」而变化，这些都不触发 window.resize。
 */
let navObserver: ResizeObserver | null = null;

onMounted(() => {
  // V2.0.0：solve 入口显隐依据公共配置。store.load 内部吞错降级，
  // 配置拉不到时按开启处理（后端端点仍是真闸），不阻塞顶栏渲染。
  void site.load();
  void nextTick(syncIndicator);
  requestAnimationFrame(syncIndicator);
  if (typeof ResizeObserver !== "undefined" && navRef.value) {
    navObserver = new ResizeObserver(() => syncIndicator());
    navObserver.observe(navRef.value);
    // 字体加载/字号变化会让某个 cluster 自身变宽（nav 因 stack 宽度已固定而不变），
    // 所以三套内容也要观察，才能把 stack 的宽度重新量准。
    navRef.value
      .querySelectorAll<HTMLElement>(".app-header__nav-cluster")
      .forEach((el) => navObserver?.observe(el));
  }
  window.addEventListener("resize", onResize);
  fullscreenSupported.value = detectFullscreenSupport();
  syncFullscreenState();
  document.addEventListener("fullscreenchange", syncFullscreenState);
  document.addEventListener("webkitfullscreenchange", syncFullscreenState);
  document.addEventListener("pointerdown", onDocPointer);
  document.addEventListener("keydown", onMenuKey);
  window.addEventListener("flute:credits-changed", onCreditsChanged);
  balanceTimer = setInterval(() => {
    if (auth.user?.id) void loadBalance();
  }, 30000);
});

function onMenuKey(e: KeyboardEvent): void {
  if (e.key === "Escape") userMenuOpen.value = false;
}

onBeforeUnmount(() => {
  navObserver?.disconnect();
  navObserver = null;
  window.removeEventListener("resize", onResize);
  document.removeEventListener("fullscreenchange", syncFullscreenState);
  document.removeEventListener("webkitfullscreenchange", syncFullscreenState);
  document.removeEventListener("pointerdown", onDocPointer);
  document.removeEventListener("keydown", onMenuKey);
  window.removeEventListener("flute:credits-changed", onCreditsChanged);
  if (balanceTimer) {
    clearInterval(balanceTimer);
    balanceTimer = null;
  }
});

// 路由变了要等 DOM 上的 data-active 更新完再量，否则量到的是上一个按钮。
watch(
  () => route.name,
  async () => {
    await nextTick();
    requestAnimationFrame(syncIndicator);
    await nextTick(syncIndicator);
  },
);

// solve 开关异步到达后导航项数量会变，高亮块要重新量。
watch(
  () => site.config?.solve_enabled,
  () => void nextTick(syncIndicator),
);

watch(
  () => ui.fontScale,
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
      <img
        class="app-header__logo"
        :src="ui.isDark ? '/flute-icon-dark.png' : '/flute-icon-light.png'"
        alt=""
      />
      <span class="app-header__title">{{ APP_TITLE }}</span>
    </button>

    <!-- v2.1.2 需求6a：常驻口号已整体删除，顶栏只留品牌与导航。 -->

    <!-- v1.6 需求5：首页左侧的返回上一级按钮（三端常驻）。 -->
    <button
      class="app-header__back"
      type="button"
      data-test="header-back"
      :disabled="route.name === 'home'"
      :title="route.name === 'home' ? '已在首页' : '返回上一级'"
      aria-label="返回上一级"
      @click="goBack"
    >
      <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
        <path
          d="M10 3 5 8l5 5"
          stroke="currentColor"
          stroke-width="1.8"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      </svg>
    </button>

    <nav ref="navRef" class="app-header__nav" aria-label="浏览方式">
      <span
        class="app-header__nav-glide"
        :class="{ 'app-header__nav-glide--ready': indicator.ready }"
        :style="{ transform: `translateX(${indicator.x}px)`, width: `${indicator.width}px` }"
        aria-hidden="true"
      />
      <!-- v4.2.0：「做」（PBL）组排到最前，网站以真实问题为主线。 -->
      <span class="app-header__nav-group app-header__nav-group--do">
        <span class="app-header__nav-group-label app-header__nav-group-label--do" aria-hidden="true">做</span>
        <button
          class="app-header__nav-item"
          :class="{ 'app-header__nav-item--active': navActive('project') }"
          :data-active="navActive('project') ? 'true' : 'false'"
          :aria-current="navActive('project') ? 'page' : undefined"
          type="button"
          data-test="header-nav-project"
          @click="goRoute('project')"
        >
          <span class="app-header__nav-label">项目</span>
        </button>
      </span>
      <span v-if="solveNavItems.length" class="app-header__nav-group">
        <span class="app-header__nav-group-label" aria-hidden="true">练</span>
        <button
          v-for="item in solveNavItems"
          :key="item.route"
          class="app-header__nav-item"
          :class="{ 'app-header__nav-item--active': navActive(item.route) }"
          :data-active="navActive(item.route) ? 'true' : 'false'"
          :aria-current="navActive(item.route) ? 'page' : undefined"
          type="button"
          @click="goRoute(item.route)"
        >
          <span class="app-header__nav-label">{{ item.label }}</span>
        </button>
      </span>
      <!-- 「学」组：三套内容叠在同一个网格里，组宽恒为最宽的一套；
           只淡入当前套，避免宽度裁切、文字重叠和底块反复回弹。 -->
      <span class="app-header__nav-group app-header__nav-group--learn">
        <span class="app-header__nav-group-content">
          <span class="app-header__nav-group-label" aria-hidden="true">学</span>
          <button
            class="app-header__nav-item"
            :class="{ 'app-header__nav-item--active': navActive('home') }"
            :data-active="navActive('home') ? 'true' : 'false'"
            :aria-current="navActive('home') ? 'page' : undefined"
            type="button"
            data-test="header-nav-read"
            aria-label="阅读：首页与知识库阅读界面"
            title="首页与知识库阅读"
            @click="goRoute('home')"
          >
            <span class="app-header__nav-label">阅读</span>
          </button>
          <span
            class="app-header__nav-stack"
            :style="stackWidth !== null ? { width: `${stackWidth}px` } : undefined"
          >
            <span
              class="app-header__nav-cluster app-header__nav-cluster--stack"
              :class="{ 'is-current': learnMode === null }"
              :inert="learnMode !== null"
              :aria-hidden="learnMode !== null"
            >
              <button
                v-for="item in foldedLearnItems"
                :key="item.route"
                class="app-header__nav-item"
                :data-test="item.route === 'learning' ? 'header-nav-learn' : 'header-nav-graph-tags'"
                type="button"
                @click="goRoute(item.route)"
              >
                <span class="app-header__nav-label">{{ item.label }}</span>
              </button>
            </span>
            <span
              class="app-header__nav-cluster app-header__nav-cluster--stack"
              :class="{ 'is-current': learnMode === 'learn' }"
              :inert="learnMode !== 'learn'"
              :aria-hidden="learnMode !== 'learn'"
            >
              <button
                v-for="item in expandedLearnItems"
                :key="item.route"
                class="app-header__nav-item"
                :class="{ 'app-header__nav-item--active': isGroupItemActive(item.route) }"
                :data-active="isGroupItemActive(item.route) ? 'true' : 'false'"
                :data-test="`header-nav-${item.route}`"
                :aria-current="isGroupItemActive(item.route) ? 'page' : undefined"
                type="button"
                @click="goRoute(item.route)"
              >
                <span class="app-header__nav-label">{{ item.label }}</span>
              </button>
            </span>
            <span
              class="app-header__nav-cluster app-header__nav-cluster--stack"
              :class="{ 'is-current': learnMode === 'graph' }"
              :inert="learnMode !== 'graph'"
              :aria-hidden="learnMode !== 'graph'"
            >
              <button
                v-for="item in expandedGraphItems"
                :key="item.route"
                class="app-header__nav-item"
                :class="{ 'app-header__nav-item--active': isGroupItemActive(item.route) }"
                :data-active="isGroupItemActive(item.route) ? 'true' : 'false'"
                :data-test="`header-nav-${item.route}`"
                :aria-current="isGroupItemActive(item.route) ? 'page' : undefined"
                type="button"
                @click="goRoute(item.route)"
              >
                <span class="app-header__nav-label">{{ item.label }}</span>
              </button>
            </span>
          </span>
        </span>
      </span>
    </nav>

    <!-- v3.2.0：只保留一个全屏按钮，并紧挨搜索框左侧。 -->
    <button
      class="app-header__fullscreen"
      type="button"
      data-test="header-fullscreen-right"
      :disabled="!fullscreenSupported"
      :aria-label="fullscreenActionLabel"
      :aria-pressed="isFullscreen"
      :title="fullscreenSupported ? fullscreenActionLabel : '当前浏览器不支持全屏'"
      @click="toggleFullscreen"
    >
      <svg viewBox="0 0 24 24" width="15" height="15" fill="none" aria-hidden="true">
        <path
          :d="fullscreenIconPath"
          stroke="currentColor"
          stroke-width="1.8"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      </svg>
      <span>{{ fullscreenActionLabel }}</span>
    </button>

    <button class="app-header__search" type="button" data-search-trigger @click="openSearch">
      <svg class="app-header__search-icon" viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
        <circle cx="7" cy="7" r="4.2" stroke="currentColor" stroke-width="1.5" />
        <path d="m10.2 10.2 3 3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
      </svg>
      <span class="app-header__search-text">搜索文档…</span>
      <kbd class="app-header__kbd">Ctrl K</kbd>
    </button>

    <div class="app-header__actions">
      <!-- 官网宣传页入口：根路径已由 nginx 接管为静态首页，这里用整页跳转
           （不是 router.push），让读者回到「了解更多」的营销首页。 -->
      <a
        class="app-header__more"
        href="/"
        data-test="header-more"
        title="了解 Flute 的功能与理念"
      >了解更多</a>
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
      <!-- v1.9 试用倒计时药丸：数据来自 GET /me/access，剩余≤2天警示色。 -->
      <TrialPill />
      <!-- 到期日期暂时不显示：初期发放的可能是永久许可，顶着一个具体日期
           反而让读者困惑（以为是倒计时）。数据结构保留，需要时把下面这块恢复即可。
      <span class="app-header__expire" :title="`访问权限有效期至 ${expireText}`">
        <span class="app-header__expire-label">有效期至</span>
        {{ expireText }}
      </span>
      -->

      <!-- 醒目积分余额徽标：点击直达余额/订阅页（明细/订阅/须知）。 -->
      <button
        v-if="creditsBalance !== null"
        class="app-header__credits"
        type="button"
        data-test="header-credits"
        title="查看积分明细与订阅"
        @click="goBalance"
      >
        <svg viewBox="0 0 16 16" width="12" height="12" fill="none" aria-hidden="true">
          <circle cx="8" cy="8" r="6.4" stroke="currentColor" stroke-width="1.4" />
          <path d="M8 4.6v6.8M5.6 6.4h4.8M5.6 9.6h4.8" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" />
        </svg>
        <span class="app-header__credits-num">{{ creditsBalance }}</span>
        <span class="app-header__credits-label">Credits</span>
      </button>

      <div ref="userMenuRef" class="app-header__usermenu">
        <button
          class="app-header__avatar-btn"
          type="button"
          :title="auth.user?.email"
          :aria-expanded="userMenuOpen"
          @click="toggleUserMenu"
        >
          <n-avatar :size="28" round>
            {{ (auth.user?.email ?? "?").slice(0, 1).toUpperCase() }}
          </n-avatar>
        </button>
        <!-- 自绘菜单：grid-rows 高度连续过渡 + 淡入缩放，展开/收起丝滑。 -->
        <div class="app-header__menu" :class="{ 'app-header__menu--open': userMenuOpen }">
          <div class="app-header__menu-inner">
            <div class="app-header__menu-panel" role="menu">
              <template v-for="opt in userMenuOptions" :key="opt.key">
                <div v-if="opt.type === 'divider'" class="app-header__menu-divider" />
                <div v-else-if="opt.disabled" class="app-header__menu-email">
                  {{ opt.label }}
                </div>
                <button
                  v-else
                  type="button"
                  role="menuitem"
                  class="app-header__menu-item"
                  @click="onUserMenu(String(opt.key))"
                >
                  {{ opt.label }}
                </button>
              </template>
            </div>
          </div>
        </div>
      </div>
    </div>

    <FeedbackDialog v-model="feedbackOpen" />
    <InviteDialog v-model:open="inviteOpen" />
    <UserSettingsDialog v-model:open="settingsOpen" />
    <CommandPalette />
  </header>
</template>

<style scoped>
.app-header__fullscreen {
  flex: none;
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-height: 30px;
  padding: 0 12px;
  border: 1px solid var(--nm-edge);
  border-radius: 999px;
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-xs);
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
  transition:
    color 180ms ease,
    border-color 180ms ease,
    background 180ms ease,
    box-shadow 160ms ease;
  box-shadow: var(--nm-raised-sm);
}

.app-header__fullscreen:hover:not(:disabled) {
  color: var(--c-accent);
}

.app-header__fullscreen:active:not(:disabled),
.app-header__fullscreen[aria-pressed="true"] {
  color: var(--c-accent);
  border-color: transparent;
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}

.app-header__fullscreen:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

/* 醒目积分余额徽标：强调色玻璃胶囊，数字加粗，一眼可见。 */
.app-header__credits {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 10px;
  border: 1px solid var(--nm-edge);
  border-radius: 999px;
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised-sm);
  color: var(--c-accent);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: background 200ms ease, transform 200ms ease;
}

.app-header__credits:active {
  box-shadow: var(--nm-inset-sm);
}

.app-header__credits:hover {
  background: var(--c-bg-elev);
  transform: translateY(-1px);
}

.app-header__credits-num {
  font-weight: 800;
  font-size: var(--fs-sm);
  letter-spacing: 0.02em;
}

.app-header__credits-label {
  opacity: 0.8;
}

.app-header__usermenu {
  position: relative;
}

/* 菜单高度连续过渡：0fr↔1fr，配合内层裁切，长度变化不再突兀。 */
.app-header__menu {
  position: absolute;
  right: 0;
  top: calc(100% + 8px);
  width: 200px;
  display: grid;
  grid-template-rows: 0fr;
  opacity: 0;
  transform: translateY(-6px) scale(0.97);
  transform-origin: top right;
  pointer-events: none;
  transition:
    grid-template-rows var(--t-nav),
    opacity 260ms cubic-bezier(0.4, 0, 0.2, 1),
    transform var(--t-nav);
  z-index: calc(var(--z-header) + 1);
}

.app-header__menu--open {
  grid-template-rows: 1fr;
  opacity: 1;
  transform: none;
  pointer-events: auto;
}

.app-header__menu-inner {
  overflow: hidden;
  min-height: 0;
}

.app-header__menu-panel {
  display: flex;
  flex-direction: column;
  padding: 6px;
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  border: 1px solid var(--nm-edge);
  box-shadow: var(--shadow-2);
}

.app-header__menu-email {
  padding: 6px 10px;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.app-header__menu-divider {
  height: 1px;
  margin: 4px 6px;
  background: var(--c-border);
}

.app-header__menu-item {
  border: 0;
  background: none;
  text-align: left;
  padding: 7px 10px;
  border-radius: var(--r-md);
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--c-text);
  cursor: pointer;
  transition: background 160ms ease;
}

.app-header__menu-item:hover {
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}

.app-header {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  height: var(--h-header);
  padding: 0 var(--sp-4);
  background: var(--c-bg);
  border-bottom: 1px solid var(--nm-edge);
  box-shadow: 0 6px 14px -10px var(--nm-dark);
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
  /* 长站点标题（VITE_APP_TITLE）可以被压缩成省略号，不能把右侧控件挤出视口。 */
  flex: 0 1 auto;
  min-width: 0;
  max-width: 16rem;
}

.app-header__logo {
  flex: none;
  width: 26px;
  height: 26px;
  /* v2.2.1 新 logo：徽章 PNG 自带圆角与底色，不再圆形裁切。 */
  border-radius: 6px;
}

.app-header__title {
  font-size: var(--fs-base);
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* v1.6 需求5：左箭头圆角矩形返回按钮，三端常驻。 */
.app-header__back {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  margin-right: var(--sp-1);
  border: 1px solid var(--nm-edge);
  border-radius: 50%;
  background: var(--c-bg-elev);
  color: var(--c-text);
  cursor: pointer;
  box-shadow: var(--nm-raised-sm);
  transition: box-shadow 160ms ease, color 160ms ease;
}

.app-header__back:hover:not(:disabled) {
  color: var(--c-accent);
}

.app-header__back:active:not(:disabled) {
  box-shadow: var(--nm-inset-sm);
}

.app-header__back:disabled {
  opacity: 0.4;
  box-shadow: none;
  cursor: default;
}

.app-header__nav {
  position: relative;
  display: flex;
  align-items: center;
  gap: var(--sp-1);
  flex: none;
}

/* V2.1.1（契约14）：「学 / 练」分组。静态 flex，不建定位上下文，
   高亮块的 offsetLeft 仍以 nav 为基准。
   v2.1.2 需求6：三组最外围各加一道细线框，板块边界一眼可辨。 */
.app-header__nav-group {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  padding: 3px var(--sp-1);
  border: 1px solid transparent;
  border-radius: 999px;
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
  flex: none;
}

.app-header__nav-group--learn {
  padding: 0;
  white-space: nowrap;
}

.app-header__nav-group-content {
  position: relative;
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--sp-1);
  padding: 3px var(--sp-1);
}

.app-header__nav-cluster {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: var(--sp-1);
  white-space: nowrap;
}

/* 三个模式共用同一个网格尺寸（最宽那套决定宽度），不再改变 nav 宽度。 */
.app-header__nav-stack {
  display: grid;
  flex: none;
  align-items: center;
  /* 只在当前那套按钮的宽度上占位；收放与高亮块同步、中速缓入缓出。 */
  transition: width var(--t-nav);
}

.app-header__nav-stack > .app-header__nav-cluster {
  grid-area: 1 / 1;
  justify-self: start;
}

.app-header__nav-cluster--stack {
  opacity: 0;
  visibility: hidden;
  transform: translateY(3px);
  pointer-events: none;
  transition:
    opacity 200ms cubic-bezier(0.4, 0, 1, 1),
    transform 300ms cubic-bezier(0.4, 0, 1, 1),
    visibility 0s linear 200ms;
}

.app-header__nav-cluster--stack.is-current {
  opacity: 1;
  visibility: visible;
  transform: none;
  pointer-events: auto;
  transition:
    opacity var(--t-nav-fade) 40ms,
    transform 380ms cubic-bezier(0.22, 1, 0.36, 1) 40ms,
    visibility 0s linear 0s;
}

.app-header__nav-group-label {
  flex: none;
  padding: 0 2px;
  font-size: 10px;
  font-weight: 650;
  letter-spacing: 0.08em;
  color: var(--c-text-faint);
  user-select: none;
}

/* 「做/PBL」组小标用青绿专属色，与学/练的中性灰区分。 */
.app-header__nav-group-label--do {
  color: var(--c-project);
}

/* 滑动高亮块：一个实体在按钮之间平移，不再带过冲，避免底块越过目标再回弹。 */
.app-header__nav-glide {
  position: absolute;
  left: 0;
  top: 50%;
  height: 30px;
  margin-top: -15px;
  border-radius: 999px;
  background: var(--c-bg-elev);
  border: 1px solid var(--nm-edge);
  box-shadow: var(--nm-raised-sm);
  opacity: 0;
  pointer-events: none;
  transition:
    transform var(--t-nav),
    width var(--t-nav),
    opacity 220ms cubic-bezier(0.4, 0, 0.2, 1);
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
  border-radius: 999px;
  background: none;
  color: var(--c-text-muted);
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-sm);
  font-weight: 600;
  white-space: nowrap;
  transition:
    color 240ms ease,
    transform 160ms ease;
}

.app-header__nav-item:hover {
  color: var(--c-text);
}

/* v2.1.2 需求6：每个按钮都要有选中点击效果——按下轻微缩放回弹。 */
.app-header__nav-item:active {
  transform: scale(0.94);
}

.app-header__nav-item--active {
  color: var(--c-accent);
  font-weight: 700;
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
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  color: var(--c-text-faint);
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-sm);
  box-shadow: var(--nm-inset-sm);
}

.app-header__search:hover {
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
  border: 1px solid var(--nm-edge);
  border-radius: 6px;
  background: var(--c-bg-elev);
  padding: 0 5px;
  font-size: 10px;
  color: var(--c-text-faint);
  box-shadow: 1px 1px 3px var(--nm-dark), -1px -1px 3px var(--nm-light);
}

.app-header__actions {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex: none;
}

/* 官网入口：描边胶囊，与实心反色的主题/字号开关区分层级。 */
.app-header__more {
  height: 28px;
  padding: 0 12px;
  display: inline-flex;
  align-items: center;
  white-space: nowrap;
  border: 1px solid var(--nm-edge);
  border-radius: 999px;
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised-sm);
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  font-weight: 560;
  letter-spacing: 0.04em;
  text-decoration: none;
  transition:
    color 200ms ease,
    box-shadow 160ms ease;
}

.app-header__more:hover {
  color: var(--c-accent);
  box-shadow: var(--nm-raised);
}

.app-header__more:active {
  box-shadow: var(--nm-inset-sm);
}

.app-header__icon-btn {
  /* 单行不换行：之前「浅色/字号」两个字被 30px 宽的方框挤成竖排两行，
     看着像溢出。文本标签需要按内容撑开宽度。 */
  height: 28px;
  padding: 0 12px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  white-space: nowrap;
  border: 1px solid var(--nm-edge);
  border-radius: 999px;
  cursor: pointer;
  font-size: var(--fs-xs);
  font-weight: 560;
  letter-spacing: 0.04em;
  font-family: inherit;
  /* v4.4.0：原先用反色实心块区分「开关」；新拟态下改由两束投影把它顶出来，
     与底色同材质也一眼可辨，按下时整颗键压进去。 */
  background: var(--c-bg-elev);
  color: var(--c-text);
  box-shadow: var(--nm-raised-sm);
  transition:
    color 200ms ease,
    box-shadow 160ms ease;
}

.app-header__icon-btn:hover {
  color: var(--c-accent);
  box-shadow: var(--nm-raised);
}

.app-header__icon-btn:active {
  box-shadow: var(--nm-inset-sm);
}

.app-header__expire {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  white-space: nowrap;
}

.app-header__avatar-btn {
  border: 0;
  background: var(--c-bg-elev);
  padding: 3px;
  cursor: pointer;
  border-radius: 50%;
  line-height: 0;
  box-shadow: var(--nm-raised-sm);
  transition: box-shadow 160ms ease;
}

.app-header__avatar-btn:active {
  box-shadow: var(--nm-inset-sm);
}

/* 1366–1440 单行顶栏加入两端全屏按钮后，搜索提前收成图标留出宽度。 */
@media (max-width: 1460px) {
  .app-header__search-text,
  .app-header__expire,
  .app-header__kbd {
    display: none;
  }

  .app-header__search {
    flex: 0 0 2.75rem;
    width: 2.75rem;
    min-width: 2.75rem;
    max-width: 2.75rem;
    padding: 0;
    justify-content: center;
  }

  .app-header__nav-item {
    padding: 0 var(--sp-2);
  }
}

/* 平板横竖屏与窄笔记本：v3.2.0 起压缩为单行，导航在剩余宽度内横向滚动，
   次级文字让位（官网入口、Credits 单词、全屏文字）。手机 ≤680 仍保留两行。 */
@media (max-width: 1360px) {
  .app-header {
    flex-wrap: nowrap;
    gap: var(--sp-2);
    padding: 0 var(--sp-3);
  }

  .app-header__nav {
    flex: 1 1 0;
    min-width: 0;
    justify-content: flex-start;
    overflow-x: auto;
    scrollbar-width: none;
  }

  .app-header__nav::-webkit-scrollbar {
    display: none;
  }

  .app-header__icon-btn {
    padding: 0 var(--sp-2);
    font-size: var(--fs-xs);
  }

  .app-header__fullscreen {
    padding: 0 6px;
    gap: 3px;
  }

  .app-header__fullscreen > span {
    display: none;
  }

  .app-header__more,
  .app-header__credits-label {
    display: none;
  }
}

@media (max-width: 680px) {
  .app-header {
    height: auto;
    min-height: var(--h-header);
    flex-wrap: wrap;
    gap: 6px var(--sp-2);
    padding: 6px var(--sp-3);
  }

  .app-header__nav {
    order: 5;
    flex: 1 0 100%;
    min-width: 0;
    justify-content: flex-start;
    overflow-x: auto;
    scrollbar-width: none;
  }

  .app-header__nav::-webkit-scrollbar {
    display: none;
  }

  .app-header__search {
    margin-left: auto;
  }

  .app-header__title,
  .app-header__more,
  .app-header__credits-label {
    display: none;
  }

  .app-header__fullscreen {
    display: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  /* 必须同时点名 .is-current（0,2,0）：只写 .app-header__nav-cluster--stack 会被
     .is-current 的 transition 简写按优先级盖回去，进场仍在 150/180ms 动画。
     transition:none 同时清掉 delay（旧写法的 30/140ms 延迟会残留）。 */
  .app-header__nav-glide,
  .app-header__nav-cluster--stack,
  .app-header__nav-cluster--stack.is-current,
  .app-header__nav-stack,
  .app-header__menu,
  .app-header__more,
  .app-header__icon-btn,
  .app-header__fullscreen,
  .app-header__credits {
    transition: none;
  }
  .app-header__nav-cluster--stack,
  .app-header__menu,
  .app-header__more:hover,
  .app-header__icon-btn:hover,
  .app-header__credits:hover {
    transform: none;
  }
  .app-header__nav-item:active {
    transform: none;
  }
}
</style>
