/** 设备是否有触屏或手写笔（平板、手机、触屏电脑）：决定要不要给手写入口。 */
export function hasTouchInput(): boolean {
  return typeof window !== "undefined" && !!window.matchMedia?.("(any-pointer: coarse)").matches;
}
