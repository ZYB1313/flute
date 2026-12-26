/** 场景组件共用的小工具（单独成文件，避免与 scenes.ts 循环引用）。 */

/** 播放头 0..1 → 数组下标。 */
export function at(length: number, playhead: number): number {
  if (length <= 0) return 0;
  return Math.min(length - 1, Math.max(0, Math.round(playhead * (length - 1))));
}

/** 指针事件 → SVG 用户坐标。 */
export function svgPoint(svg: SVGSVGElement, event: PointerEvent): { x: number; y: number } {
  const matrix = svg.getScreenCTM();
  if (!matrix) return { x: 0, y: 0 };
  const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
  return { x: point.x, y: point.y };
}
