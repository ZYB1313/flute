/**
 * 有物理感的小动效（v4.1.1）。全部用 Web Animations API，只动 transform / opacity。
 *
 * 系统开了「减少动态效果」或环境不支持时，各函数直接返回，调用方的业务逻辑照常走完。
 */

export function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

function canAnimate(el: Element | null | undefined): el is HTMLElement {
  return !!el && typeof (el as HTMLElement).animate === "function" && !prefersReducedMotion();
}

/** 动画结束或被取消都算完成；再加一道超时，后台标签页里也不会卡住流程。 */
function settled(anim: Animation, ms: number): Promise<void> {
  return Promise.race([
    anim.finished.then(
      () => undefined,
      () => undefined,
    ),
    new Promise<void>((resolve) => setTimeout(resolve, ms + 200)),
  ]);
}

/** 从 (x, y) 迸出一圈小点。 */
export function burst(x: number, y: number, colors: string[], count = 12, up = false): void {
  if (!canAnimate(document.body)) return;
  const layer = document.createElement("div");
  layer.setAttribute("aria-hidden", "true");
  layer.style.cssText = "position:fixed;inset:0;overflow:hidden;pointer-events:none;z-index:1300";
  document.body.appendChild(layer);
  for (let i = 0; i < count; i++) {
    const dot = document.createElement("i");
    const size = 5 + Math.random() * 6;
    dot.style.cssText =
      `position:absolute;left:${x - size / 2}px;top:${y - size / 2}px;width:${size}px;` +
      `height:${size}px;border-radius:50%;background:${colors[i % colors.length]}`;
    layer.appendChild(dot);
    // up：贴着屏幕底边迸出时只往上半圈飞，往下的看不见。
    const angle = up ? -Math.PI * ((i + 0.5) / count) : (Math.PI * 2 * i) / count + Math.random() * 0.5;
    const reach = (up ? 60 : 26) + Math.random() * (up ? 90 : 30);
    dot.animate(
      [
        { transform: "translate(0,0) scale(1)", opacity: 1 },
        {
          transform: `translate(${Math.cos(angle) * reach}px, ${Math.sin(angle) * reach}px) scale(0)`,
          opacity: 0.2,
        },
      ],
      { duration: 480 + Math.random() * 260, easing: "cubic-bezier(0.16, 0.8, 0.4, 1)", fill: "forwards" },
    );
  }
  setTimeout(() => layer.remove(), 800);
}

/**
 * 卡片跳起来，翻着跟头掉到屏幕底边，碰到底边的一下消失。
 *
 * 用真实的抛体公式逐帧算关键帧（重力恒定），所以起跳慢、下落越来越快，和现实一致。
 * 飞的是一份固定定位的复制品，原卡片留在原位占位，等它消失后再让其他卡片补上来。
 */
export async function tossOffScreen(card: HTMLElement, color: string): Promise<void> {
  if (!canAnimate(card)) return;
  const rect = card.getBoundingClientRect();
  if (!rect.width) return;
  const ghost = card.cloneNode(true) as HTMLElement;
  ghost.setAttribute("aria-hidden", "true");
  ghost.inert = true;
  ghost.style.cssText +=
    `;position:fixed;left:${rect.left}px;top:${rect.top}px;width:${rect.width}px;` +
    `height:${rect.height}px;margin:0;z-index:1290;pointer-events:none;animation:none`;
  document.body.appendChild(ghost);
  card.style.visibility = "hidden";

  const gravity = 3400;
  const v0 = -980;
  // 落点：卡片底边碰到屏幕底边。
  const drop = Math.max(40, window.innerHeight - rect.bottom);
  const total = (-v0 + Math.sqrt(v0 * v0 + 2 * gravity * drop)) / gravity;
  // 往屏幕中间那一侧飞，免得贴边的卡片直接飞出侧边。
  const side = rect.left + rect.width / 2 < window.innerWidth / 2 ? 1 : -1;
  const frames: Keyframe[] = [];
  const steps = 36;
  for (let i = 0; i <= steps; i++) {
    const t = (total * i) / steps;
    const y = v0 * t + (gravity * t * t) / 2;
    frames.push({
      transform: `translate(${side * 90 * t}px, ${y}px) rotate(${side * 20 * t * t}deg)`,
    });
  }
  const ms = total * 1000;
  await settled(ghost.animate(frames, { duration: ms, easing: "linear", fill: "forwards" }), ms);

  // 触底：压扁、弹掉，同时迸出这本书的颜色。
  const last = frames[steps]!.transform as string;
  ghost.style.transformOrigin = "50% 100%";
  burst(
    rect.left + rect.width / 2 + side * 90 * total,
    window.innerHeight - 6,
    [color, "#ffd166", "#8ab4ff"],
    18,
    true,
  );
  await settled(
    ghost.animate(
      [
        { transform: `${last} scale(1, 1)`, opacity: 1 },
        { transform: `${last} scale(1.12, 0.5)`, opacity: 1, offset: 0.45 },
        { transform: `${last} scale(0.3, 0)`, opacity: 0 },
      ],
      { duration: 170, easing: "ease-out", fill: "forwards" },
    ),
    170,
  );
  ghost.remove();
}

/** 其余卡片从旧位置弹到新位置，靠前的先动，像被依次推上来。 */
export function springFrom(items: Iterable<HTMLElement>, before: Map<string, DOMRect>): void {
  let order = 0;
  for (const el of items) {
    const first = before.get(el.dataset.spaceId ?? "");
    if (!first || !canAnimate(el)) continue;
    const last = el.getBoundingClientRect();
    const dx = first.left - last.left;
    const dy = first.top - last.top;
    if (!dx && !dy) continue;
    el.animate(
      [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "none" }],
      {
        duration: 560,
        delay: Math.min(order++ * 45, 270),
        easing: "cubic-bezier(0.3, 1.3, 0.45, 1)",
        fill: "backwards",
      },
    );
  }
}

/** 摇头：表示「不行」。用在删不掉的公共知识库和登录失败上。 */
export function shake(el: Element | null | undefined): void {
  if (!canAnimate(el)) return;
  el.animate(
    [0, -9, 8, -6, 4, -2, 0].map((x) => ({ transform: `translateX(${x}px)` })),
    { duration: 420, easing: "ease-out" },
  );
}

/**
 * 点开知识库时，卡片放大铺满屏幕再淡出，像 iOS 打开应用。
 * 不等它播完就已经在跳转，动画只盖在上面，不拖慢打开速度。
 */
export function zoomOpen(card: HTMLElement, color: string): void {
  if (!canAnimate(card)) return;
  const rect = card.getBoundingClientRect();
  if (!rect.width) return;
  const sheet = document.createElement("div");
  sheet.setAttribute("aria-hidden", "true");
  sheet.style.cssText =
    `position:fixed;inset:0;z-index:1200;pointer-events:none;background:var(--c-bg-elev);` +
    `box-shadow:inset 0 0 0 2px ${color}`;
  document.body.appendChild(sheet);
  const inset =
    `inset(${rect.top}px ${window.innerWidth - rect.right}px ` +
    `${window.innerHeight - rect.bottom}px ${rect.left}px round 18px)`;
  const anim = sheet.animate(
    [
      { clipPath: inset, opacity: 1 },
      { clipPath: "inset(0px 0px 0px 0px round 0px)", opacity: 1, offset: 0.6 },
      { clipPath: "inset(0px 0px 0px 0px round 0px)", opacity: 0 },
    ],
    { duration: 520, easing: "cubic-bezier(0.3, 0.9, 0.3, 1)", fill: "forwards" },
  );
  void settled(anim, 520).then(() => sheet.remove());
}

/** 点收藏：按钮弹一下，点亮时迸出星屑；取消收藏只弹不迸。 */
export function starPop(el: EventTarget | null, lighting: boolean): void {
  if (!(el instanceof HTMLElement) || !canAnimate(el)) return;
  el.animate(
    [{ scale: 1 }, { scale: 0.86, offset: 0.25 }, { scale: 1.14, offset: 0.6 }, { scale: 1 }],
    { duration: 420, easing: "ease-out" },
  );
  if (!lighting) return;
  const r = el.getBoundingClientRect();
  burst(r.left + Math.min(22, r.width / 2), r.top + r.height / 2, ["#f5b301", "#ffd166", "#ff8a5b"], 14);
}
