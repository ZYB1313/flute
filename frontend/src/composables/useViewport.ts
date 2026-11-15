/**
 * 统一的视口与输入方式判定（K5）。
 *
 * 为什么需要它
 * ------------
 * 改造前项目里散着 7 个不同的 @media 数值（900 / 780 / 768 / 720 / 680 / 640 / 1180），
 * 且没有任何 JS 侧的移动端判定。结果是「CSS 认为已经是小屏、JS 仍按大屏行为」
 * 这类不一致：抽屉样式生效了，但长按收藏没启用，或者反过来。
 *
 * 断点常量集中在这里，CSS 侧用同样的数值（tokens.css 里有注释指向本文件）。
 * **小屏与触屏是两个独立维度**，不能互相冒充：
 *   * 触屏笔记本是 coarse 但不 compact —— 它有鼠标可用，划词不该被降级；
 *   * 窄窗口的桌面浏览器是 compact 但不 coarse —— 布局要单栏，但仍可划词。
 * 把两者合成一个 isMobile 会同时弄错这两种设备。
 *
 * 订阅而不是每次读取
 * ----------------
 * MediaQueryList 不是响应式源，在 computed 里读 `.matches` 会把首次结果缓存到
 * 永远（ui store 的主题判定踩过这个坑）。所以这里用 ref + change 订阅，
 * 转屏或拖窗口都会实时更新。
 */
import { readonly, ref } from "vue";
import type { DeepReadonly, Ref } from "vue";

/**
 * 全站断点。改这里必须同步改 CSS 里对应的 @media 数值。
 *
 * compact 取 900 与既有 ReaderLayout / AppSidebar 的断点一致，避免改造后
 * 「侧边栏已经变抽屉、正文还是两栏」的中间态。
 */
export const BREAKPOINTS = {
  /** 侧边栏与 AI 面板变底部抽屉、正文单栏。 */
  compact: 900,
  /** 更窄的手机：命题浮窗全屏、目录彻底收起。 */
  narrow: 640,
} as const;

const COMPACT_QUERY = `(max-width: ${BREAKPOINTS.compact}px)`;
const NARROW_QUERY = `(max-width: ${BREAKPOINTS.narrow}px)`;
const COARSE_QUERY = "(pointer: coarse)";

/** 模块级单例：整个应用共享一组订阅，而不是每个组件各订阅一次。 */
let shared: {
  isCompact: Ref<boolean>;
  isNarrow: Ref<boolean>;
  isTouch: Ref<boolean>;
  dispose: () => void;
} | null = null;

function subscribe(query: string, target: Ref<boolean>): () => void {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return () => {};
  }
  const mql = window.matchMedia(query);
  target.value = mql.matches;
  const onChange = (event: MediaQueryListEvent | { matches: boolean }): void => {
    target.value = event.matches;
  };
  mql.addEventListener("change", onChange);
  return () => mql.removeEventListener("change", onChange);
}

function ensureShared() {
  if (shared) return shared;
  const isCompact = ref(false);
  const isNarrow = ref(false);
  const isTouch = ref(false);
  const offs = [
    subscribe(COMPACT_QUERY, isCompact),
    subscribe(NARROW_QUERY, isNarrow),
    subscribe(COARSE_QUERY, isTouch),
  ];
  shared = {
    isCompact,
    isNarrow,
    isTouch,
    dispose: () => {
      offs.forEach((off) => off());
      shared = null;
    },
  };
  return shared;
}

/**
 * 读取当前视口状态。
 *
 * 订阅是**应用级常驻**的（三个 MediaQueryList 监听），不随组件卸载断开：
 * 组件来来去去，而视口状态是整个应用共享的一份事实。按组件订阅反而会在
 * 卸载/重挂的间隙丢掉转屏事件。成本是三个监听器，可忽略。
 *
 * Returns:
 *   三个只读 ref：isCompact（窄屏布局）、isNarrow（手机）、isTouch（粗指针）。
 */
export function useViewport(): {
  isCompact: DeepReadonly<Ref<boolean>>;
  isNarrow: DeepReadonly<Ref<boolean>>;
  isTouch: DeepReadonly<Ref<boolean>>;
} {
  const state = ensureShared();
  return {
    isCompact: readonly(state.isCompact),
    isNarrow: readonly(state.isNarrow),
    isTouch: readonly(state.isTouch),
  };
}

/** 仅供测试：丢弃单例，让下一次 useViewport 重新订阅当前的 matchMedia。 */
export function __resetViewportForTests(): void {
  shared?.dispose();
  shared = null;
}