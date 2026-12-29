<script setup lang="ts">
/**
 * Root component: theme providers, global message host, router outlet.
 *
 * The three Naive UI providers must wrap `<router-view>` rather than live
 * inside individual views: `n-message-provider` exposes the message API only to
 * descendants, and a toast fired from a view would have no host to render into
 * if the provider sat beside it.
 *
 * `theme-overrides` maps our own design tokens onto Naive UI's variables so the
 * component library and the hand-written prose styles cannot drift into two
 * different blues. Reading the tokens through `getComputedStyle` on mount (and
 * again on every theme flip) is what keeps one source of truth: tokens.css.
 */
import type { GlobalThemeOverrides } from "naive-ui";
import {
  NConfigProvider,
  NDialogProvider,
  NLoadingBarProvider,
  NMessageProvider,
  darkTheme,
  zhCN,
  dateZhCN,
} from "naive-ui";
import { computed, onMounted, ref, watch } from "vue";

import ChartNotifier from "@/components/ai/charts/ChartNotifier.vue";
import DeviceHint from "@/components/common/DeviceHint.vue";
import NewVersionNotice from "@/components/common/NewVersionNotice.vue";
import WelcomeOverlay from "@/components/common/WelcomeOverlay.vue";
import WelfareClaimDialog from "@/components/common/WelfareClaimDialog.vue";
import TrialExpiredModal from "@/components/trial/TrialExpiredModal.vue";
import TrialFloatingBar from "@/components/trial/TrialFloatingBar.vue";
import { useAccessStore } from "@/stores/access";
import { useAuthStore } from "@/stores/auth";
import { useUiStore } from "@/stores/ui";

const ui = useUiStore();
const auth = useAuthStore();
const access = useAccessStore();

// v1.9：会话确认（boot 完成且已登录）后拉取访问状态；登出即重置。
// 到期弹窗由 access store 驱动，刷新页面必重新拉取（D8）。
watch(
  () => [auth.booting, auth.isSignedIn] as const,
  ([booting, signedIn]) => {
    if (booting) return;
    if (signedIn) void access.refresh();
    else access.reset();
  },
  { immediate: true },
);

const naiveTheme = computed(() => (ui.isDark ? darkTheme : null));

/** Naive UI's own locale strings (pagination, empty states, date picker). */
const locale = zhCN;
const dateLocale = dateZhCN;

const overrides = ref<GlobalThemeOverrides>({});

function cssVar(name: string, fallback: string): string {
  const value = getComputedStyle(document.documentElement)
    .getPropertyValue(name)
    .trim();
  return value || fallback;
}

/**
 * Re-read the design tokens into Naive UI's override map.
 *
 * Runs on mount and after every theme flip, because CSS custom properties
 * change value with `data-theme` but a computed reading them once would keep
 * the stale colour.
 */
function syncOverrides(): void {
  const accent = cssVar("--c-accent", "#2f6feb");
  overrides.value = {
    common: {
      primaryColor: accent,
      primaryColorHover: cssVar("--c-accent-hover", accent),
      primaryColorPressed: cssVar("--c-accent-hover", accent),
      primaryColorSuppl: accent,
      bodyColor: cssVar("--c-bg", "#f7f8fa"),
      cardColor: cssVar("--c-bg-elev", "#ffffff"),
      modalColor: cssVar("--c-bg-elev", "#ffffff"),
      popoverColor: cssVar("--c-bg-elev", "#ffffff"),
      tableColor: cssVar("--c-bg-elev", "#ffffff"),
      inputColor: cssVar("--c-bg-sunken", "#eef0f3"),
      borderColor: cssVar("--c-border", "#e2e5ea"),
      dividerColor: cssVar("--c-border", "#e2e5ea"),
      textColorBase: cssVar("--c-text", "#1f2328"),
      textColor1: cssVar("--c-text", "#1f2328"),
      textColor2: cssVar("--c-text-muted", "#616a76"),
      textColor3: cssVar("--c-text-faint", "#8b939e"),
      successColor: cssVar("--c-success", "#1f9d55"),
      warningColor: cssVar("--c-warning", "#b7791f"),
      errorColor: cssVar("--c-danger", "#c62f2f"),
      borderRadius: cssVar("--r-md", "7px"),
      borderRadiusSmall: cssVar("--r-sm", "4px"),
      fontSize: cssVar("--fs-base", "15px"),
      fontSizeMedium: cssVar("--fs-base", "15px"),
      fontSizeSmall: cssVar("--fs-sm", "13px"),
      fontFamily:
        '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif',
      fontFamilyMono:
        'ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace',
      // v4.4.0 新拟态：库内弹层、卡片悬停、消息条统一用两束投影的凸起。
      boxShadow1: cssVar("--nm-raised-sm", "none"),
      boxShadow2: cssVar("--nm-raised", "none"),
      boxShadow3: cssVar("--nm-raised-lg", "none"),
    },
    // 默认按钮原本是透明底 + 灰描边，新拟态需要实底才能「鼓」起来。
    // neumorph.css 以「底色是否为 #0000」区分实底按钮与文字/幽灵按钮，
    // 所以这里只改默认按钮的底色，文字按钮仍保持透明、保持扁平。
    Button: {
      color: cssVar("--c-bg-elev", "#e9ecf1"),
      colorHover: cssVar("--c-bg-elev", "#e9ecf1"),
      colorFocus: cssVar("--c-bg-elev", "#e9ecf1"),
      colorPressed: cssVar("--c-bg-sunken", "#dfe3e9"),
      borderRadiusMedium: "12px",
      borderRadiusSmall: "10px",
      borderRadiusLarge: "14px",
      borderRadiusTiny: "8px",
    },
    Card: {
      borderRadius: cssVar("--r-lg", "20px"),
    },
  };
}

onMounted(syncOverrides);

// `resolvedTheme` flips when the user cycles themes AND when the OS does while
// `themeMode === "system"`, so watching it covers both paths.
watch(
  () => ui.resolvedTheme,
  () => {
    // Defer by a tick: the `data-theme` attribute watcher in the UI store and
    // this one both fire on the same change, and getComputedStyle must see the
    // new attribute value before re-reading the tokens.
    requestAnimationFrame(syncOverrides);
  },
);
</script>

<template>
  <n-config-provider
    :theme="naiveTheme"
    :theme-overrides="overrides"
    :locale="locale"
    :date-locale="dateLocale"
  >
    <n-loading-bar-provider>
      <n-dialog-provider>
        <n-message-provider :max="3" placement="top">
          <router-view />
          <!-- v4.1.1 手机打开时推荐用平板或电脑，可关闭。 -->
          <DeviceHint />
          <!-- 全屏欢迎：注册成功 / 本地 demo 登录后一次性播放，淡出即卸载。 -->
          <WelcomeOverlay v-if="auth.welcomePending" @done="auth.clearWelcome" />
          <!-- v1.9 到期常驻弹窗（不可 ESC/遮罩关闭）与底部悬浮条（D8）。 -->
          <TrialExpiredModal />
          <TrialFloatingBar />
          <ChartNotifier />
          <WelfareClaimDialog />
          <!-- v4.0.1 网站更新后提示刷新；旧分块加载失败时自动整页刷新。 -->
          <NewVersionNotice />
        </n-message-provider>
      </n-dialog-provider>
    </n-loading-bar-provider>
  </n-config-provider>
</template>
