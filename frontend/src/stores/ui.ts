/**
 * Interface state: theme, font size, sidebar and search panel.
 *
 * Persisted to localStorage under its own keys so a reload keeps the reading
 * setup. Font size is a three-step scale rather than a free number: arbitrary
 * sizes break the line-height rhythm of the prose styles, and three steps cover
 * the real use cases (default, large print, projector).
 */

import { defineStore } from "pinia";
import { computed, onScopeDispose, ref, watch } from "vue";

type ThemeMode = "light" | "dark" | "system";
type FontScale = "small" | "medium" | "large";
/** V2.1.1（契约14）：正文字体族四档（设置弹窗）。 */
export type FontFamily = "system" | "serif" | "hei" | "kai";

// v4.2.0：换新键。旧键里的 "dark" 多半是登录页强制深色时顺手存下的（见
// setThemeForLogin 旧实现），并非用户选择；换键让所有人重新从浅色开始。
const THEME_KEY = "kbsite.ui.theme.v2";
const FONT_KEY = "kbsite.ui.font";
const FONT_FAMILY_KEY = "kbsite.ui.fontfamily";
const SIDEBAR_KEY = "kbsite.ui.sidebar";

/** Font-size scale in px applied to the prose root. */
export const FONT_SIZES: Record<FontScale, number> = {
  small: 15,
  medium: 17,
  large: 19,
};

/**
 * V2.1.1（契约14）：字体族 → CSS font-family 栈。
 * system 档返回 null：base.css 用 var(--prose-font, 原栈) 的原栈兜底，
 * ReaderLayout 对 system 档移除 --prose-font 变量即回到系统默认。
 */
export const FONT_FAMILY_STACKS: Record<Exclude<FontFamily, "system">, string> = {
  serif: '"Songti SC", SimSun, "Source Han Serif SC", "Noto Serif CJK SC", serif',
  hei: '"PingFang SC", "Microsoft YaHei", "Source Han Sans SC", "Noto Sans CJK SC", sans-serif',
  kai: '"Kaiti SC", KaiTi, STKaiti, "AR PL UKai CN", serif',
};

export const FONT_FAMILY_LABELS: Record<FontFamily, string> = {
  system: "系统默认",
  serif: "衬线宋体",
  hei: "黑体",
  kai: "楷体",
};

function readStored<T extends string>(key: string, allowed: readonly T[], fallback: T): T {
  try {
    const raw = localStorage.getItem(key);
    if (raw && (allowed as readonly string[]).includes(raw)) {
      return raw as T;
    }
  } catch {
    // Storage unavailable; fall through to the default.
  }
  return fallback;
}

/**
 * 侧边栏的初始开合。
 *
 * 有存过偏好就用它；没存过时按视口决定：小屏收起（它是覆盖式抽屉，
 * 默认展开会挡住整页），宽屏展开（它是并排的左栏，展开才是常态）。
 *
 * Returns:
 *   boolean: true 表示收起。
 */
function readSidebarInitial(): boolean {
  try {
    const stored = localStorage.getItem(SIDEBAR_KEY);
    if (stored === "1") return true;
    if (stored === "0") return false;
  } catch {
    // 存储不可用时按视口决定。
  }
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    return window.matchMedia("(max-width: 900px)").matches;
  }
  return false;
}

export const useUiStore = defineStore("ui", () => {
  const themeMode = ref<ThemeMode>(
    // v4.2.0：进入页面默认浅色。不再跟随系统——旧版存下的 "system" 也按浅色处理，
    // 只有用户亲手切到深色（存为 "dark"）才保持深色。
    readStored<ThemeMode>(THEME_KEY, ["light", "dark"], "light"),
  );
  const fontScale = ref<FontScale>(
    readStored<FontScale>(FONT_KEY, ["small", "medium", "large"], "medium"),
  );
  /** V2.1.1（契约14）：正文字体族（设置弹窗写入，ReaderLayout 应用到 --prose-font）。 */
  const fontFamily = ref<FontFamily>(
    readStored<FontFamily>(FONT_FAMILY_KEY, ["system", "serif", "hei", "kai"], "system"),
  );
  /**
   * 侧边栏是否收起。
   *
   * K5：小屏首次进入默认**收起**。改造前初值只看 localStorage，没存过就是
   * false（展开）—— 宽屏那是「左栏可见」，很正常；但小屏下侧边栏是覆盖式
   * 抽屉，展开意味着一进文档页就被遮罩糊住整屏，正文与所有按钮都点不到。
   * 这是 Playwright 在真机尺寸下抓出来的（点击被 sheet-backdrop 拦截）。
   *
   * 用户显式存过偏好时仍然尊重它：在平板上把目录常驻展开是合理选择。
   */
  const sidebarCollapsed = ref<boolean>(readSidebarInitial());
  /** Command-palette / search overlay visibility (B9). */
  const searchOpen = ref(false);

  /**
   * 1.2.1 任务七：AI 右栏是否展开（宽屏形态）。
   *
   * 写它的是 AiDock（右栏开合），读它的是 ReaderLayout（主区 padding-right
   * 让位，笔记不被遮挡）。两者是兄弟组件，沿用 navDirection 的 store 通路。
   * 小屏底部抽屉形态不写此旗标（抽屉天然全宽覆盖，无让位语义）。
   */
  const aiRailOpen = ref(false);

  /** 记录 AI 右栏开合（仅宽屏形态调用）。 */
  function setAiRailOpen(open: boolean): void {
    aiRailOpen.value = open;
  }

  /**
   * 页面转场方向。顶栏点击导航时写入，阅读区外壳据此选择进场/离场位移方向。
   *
   * 放在 store 而不是组件本地：写它的是顶栏，读它的是内容区外壳，两者是兄弟
   * 组件，没有父子传参通路。用 provide/inject 也行，但 store 已经是本项目
   * 跨组件 UI 状态的既有归属地，不再引入第二套机制。
   */
  const navDirection = ref<"forward" | "back">("forward");

  /** 记录下一次页面转场的方向。 */
  function setNavDirection(dir: "forward" | "back"): void {
    navDirection.value = dir;
  }

  /**
   * The theme actually applied.
   *
   * `system` resolves through matchMedia so the site follows an OS theme
   * switch without a reload; media queries are read on access rather than
   * subscribed to, because a theme change also re-renders the page anyway.
   */
  /**
   * Whether the OS currently prefers dark.
   *
   * Held in a ref subscribed to the MediaQueryList's change event rather than
   * read inside the computed below: a MediaQueryList is not a reactive source,
   * so reading `.matches` in a computed caches the first answer forever and an
   * OS theme switch would need a page reload to take effect.
   */
  const systemPrefersDark = ref<boolean>(
    typeof window !== "undefined"
      ? window.matchMedia("(prefers-color-scheme: dark)").matches
      : false,
  );

  const mediaQuery: MediaQueryList | null =
    typeof window === "undefined"
      ? null
      : window.matchMedia("(prefers-color-scheme: dark)");

  const onSystemThemeChange = (event: MediaQueryListEvent): void => {
    systemPrefersDark.value = event.matches;
  };
  mediaQuery?.addEventListener("change", onSystemThemeChange);

  /**
   * The theme actually applied: `system` resolved to a concrete value.
   *
   * Resolved here, in one place, so the DOM attribute below and the Naive UI
   * theme provider can never disagree about which palette is active.
   */
  /** 登录页的临时深色：只影响呈现，不写进偏好，离开登录页即撤销。 */
  const loginDark = ref(false);

  const resolvedTheme = computed<"light" | "dark">(() => {
    if (loginDark.value) return "dark";
    if (themeMode.value !== "system") {
      return themeMode.value;
    }
    return systemPrefersDark.value ? "dark" : "light";
  });

  const isDark = computed<boolean>(() => resolvedTheme.value === "dark");
  const fontSize = computed<number>(() => FONT_SIZES[fontScale.value]);

  // Single writer of `data-theme`. tokens.css holds the only copy of the dark
  // palette and keys off this attribute, so there is no media-query duplicate
  // that could drift from it.
  watch(
    resolvedTheme,
    (value) => {
      document.documentElement.setAttribute("data-theme", value);
    },
    { immediate: true },
  );

  watch(themeMode, (v) => {
    try {
      localStorage.setItem(THEME_KEY, v);
    } catch {
      // Non-persistent is acceptable; the in-memory value still applies.
    }
  });
  watch(fontScale, (v) => {
    try {
      localStorage.setItem(FONT_KEY, v);
    } catch {
      // Same as above.
    }
  });
  watch(fontFamily, (v) => {
    try {
      localStorage.setItem(FONT_FAMILY_KEY, v);
    } catch {
      // Same as above.
    }
  });
  watch(sidebarCollapsed, (v) => {
    try {
      localStorage.setItem(SIDEBAR_KEY, v ? "1" : "0");
    } catch {
      // Same as above.
    }
  });

  /**
   * 切换主题，并让新主题的颜色**从页面顶部向下铺开**。
   *
   * 用 View Transitions API：浏览器先给旧页面拍一张快照，回调里应用新主题，
   * 再用 clip-path 把「新页面」这层从上往下揭开。整页所有元素一起变色，
   * 不是逐个组件闪变。
   *
   * 不支持 View Transitions 的环境（旧 Safari/Firefox）与开了「减少动态效果」
   * 的用户直接即时切换 —— 动效是锦上添花，不能成为切换的前提。
   */
  function applyThemeWithReveal(next: ThemeMode): void {
    const reduce =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const doc = document as Document & {
      startViewTransition?: (cb: () => void) => { ready: Promise<void> };
    };
    if (reduce || typeof doc.startViewTransition !== "function") {
      themeMode.value = next;
      return;
    }
    const vt = doc.startViewTransition(() => {
      themeMode.value = next;
    });
    void vt.ready.then(() => {
      document.documentElement.animate(
        { clipPath: ["inset(0 0 100% 0)", "inset(0 0 0% 0)"] },
        {
          duration: 520,
          easing: "cubic-bezier(0.4, 0, 0.2, 1)",
          pseudoElement: "::view-transition-new(root)",
        },
      );
    });
  }

  /**
   * 在深色与浅色之间切换，**一次点击必然变色**。
   *
   * 原来是 light→dark→system 三态循环。问题出在 system 这一档：当前是深色、
   * 系统偏好也是深色时，点一下走到 system，解析结果**仍是深色** —— 界面纹丝
   * 不动，用户以为按钮坏了，得再点一下才变浅。这就是「要点两下」的根因。
   *
   * 现在按**当前实际呈现的主题**取反，而不是按存储的模式取反：无论存的是
   * system 还是显式值，点击后的结果一定与眼前所见相反。跟随系统的初始偏好
   * 仍然保留（首次进入按系统决定），只是点击后转为显式选择。
   */
  function cycleTheme(): void {
    loginDark.value = false;
    applyThemeWithReveal(resolvedTheme.value === "dark" ? "light" : "dark");
  }

  /**
   * 登录页进入时置为深色，**不播铺开动效**。
   *
   * 星空背景只有深色底才好看。用直接赋值而不是 applyThemeWithReveal：进场时
   * 播一次全屏色块扫过会和页面自身的入场动画打架，观感是"闪一下"。
   */
  function setThemeForLogin(): void {
    // v4.2.0：旧实现把 themeMode 改成 dark 并持久化，登录后整站都成了深色。
    loginDark.value = true;
  }

  /** 离开登录页：撤销临时深色，回到用户自己的偏好（默认浅色）。 */
  function clearLoginTheme(): void {
    loginDark.value = false;
  }

  function cycleFont(): void {
    const order: FontScale[] = ["small", "medium", "large"];
    const next = order[(order.indexOf(fontScale.value) + 1) % order.length];
    fontScale.value = next ?? "medium";
  }

  /** V2.1.1（契约14）：设置字号档位（设置弹窗用；顶栏循环按钮仍走 cycleFont）。 */
  function setFontScale(scale: FontScale): void {
    fontScale.value = scale;
  }

  /** V2.1.1（契约14）：设置正文字体族。 */
  function setFontFamily(family: FontFamily): void {
    fontFamily.value = family;
  }

  function toggleSidebar(): void {
    sidebarCollapsed.value = !sidebarCollapsed.value;
  }

  // A Pinia setup store runs inside an effect scope, so the media-query
  // listener registered above is removed when the scope is disposed instead of
  // outliving the app.
  onScopeDispose(() => {
    mediaQuery?.removeEventListener("change", onSystemThemeChange);
  });

  return {
    themeMode,
    fontScale,
    fontFamily,
    setFontScale,
    setFontFamily,
    sidebarCollapsed,
    searchOpen,
    aiRailOpen,
    setAiRailOpen,
    navDirection,
    setNavDirection,
    systemPrefersDark,
    resolvedTheme,
    isDark,
    fontSize,
    cycleTheme,
    setThemeForLogin,
    clearLoginTheme,
    cycleFont,
    toggleSidebar,
  };
});
