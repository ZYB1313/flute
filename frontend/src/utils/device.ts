/** 「推荐用大屏」提示的已读标记；官网首页的同款弹窗也用这个键。 */
export const DEVICE_HINT_KEY = "kbsite.deviceHint.v1";

/**
 * 是否手机：触屏且屏幕短边不足 600px。
 *
 * 看短边，所以手机横屏仍算手机；平板（最小的 iPad mini 短边 744）不算，
 * 桌面浏览器把窗口拖窄也不算。
 */
export function isPhone(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false;
  return (
    window.matchMedia("(pointer: coarse)").matches &&
    Math.min(window.innerWidth, window.innerHeight, screen.width || Infinity) < 600
  );
}
