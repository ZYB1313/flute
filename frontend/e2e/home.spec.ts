import { expect, test } from "@playwright/test";

/**
 * 官网宣传首页（/home/index.html，生产经 nginx 根路径反代同一文件）下滑箭头专项。
 *
 * 三档视口（手机 375 / 平板 768 / 桌面 1440）验证：
 *  - 首屏底部箭头可见，动态动画规则在位（查样式表，慢机软件渲染下计算值可能饿死）；
 *  - 点击滚到下一节 #why，落点不被吸顶导航遮挡（scroll-padding-top:84px）；
 *  - 滚过首屏后箭头隐藏（is-hidden），回首屏恢复。
 * 纯静态页，不依赖 /api mock；three 场景加载失败有静态兜底，不影响断言。
 * 箭头自带位移动画，Playwright 稳定性检查永不等稳——click force 模拟真实用户点移动目标。
 */

const VIEWPORTS = [
  { name: "手机", width: 375, height: 700 },
  { name: "平板", width: 768, height: 1024 },
  { name: "桌面", width: 1440, height: 900 },
] as const;

/** 轮询等平滑滚动收敛到 #why 落点（软件渲染下主线程可能间歇饥饿，给足余量）。 */
async function waitWhyLanding(page: import("@playwright/test").Page): Promise<number> {
  await page.waitForFunction(
    () => {
      const why = document.getElementById("why");
      if (!why) return false;
      const top = why.getBoundingClientRect().top;
      return top >= 0 && top <= 120;
    },
    { timeout: 30_000, polling: 250 },
  );
  return page.evaluate(() => document.getElementById("why")!.getBoundingClientRect().top);
}

for (const vp of VIEWPORTS) {
  test(`首页下滑箭头 ${vp.name} ${vp.width}px：可见/点击落点/过首屏隐藏`, async ({ page }) => {
    // 箭头逻辑不依赖 WebGL；慢机软件渲染会饿死主线程，屏蔽 three 走静态兜底路径。
    await page.route("**/home/vendor/**", (route) => route.abort());
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await page.setViewportSize({ width: vp.width, height: vp.height });
    await page.goto("/home/index.html", { waitUntil: "domcontentloaded" });
    const cue = page.locator('[data-test="scroll-cue"]');
    await expect(cue).toBeVisible();

    // 动态动画规则在位（查样式表而非计算值：慢机软件 WebGL 会饿死主线程）
    const hasBob = await page.evaluate(() =>
      Array.from(document.styleSheets).some((sheet) => {
        try {
          return Array.from(sheet.cssRules).some(
            (r) => r.cssText.includes(".scroll-cue") && r.cssText.includes("cue-bob"),
          );
        } catch {
          return false;
        }
      }),
    );
    expect(hasBob).toBe(true);

    // 点击滚到下一节，落点不被吸顶遮挡
    await cue.click({ force: true });
    const whyTop = await waitWhyLanding(page);
    expect(whyTop).toBeGreaterThanOrEqual(0);
    expect(whyTop).toBeLessThanOrEqual(120);

    // 过首屏隐藏
    await expect(cue).toHaveClass(/is-hidden/, { timeout: 15_000 });

    // 回首屏恢复
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: "auto" }));
    await expect(cue).not.toHaveClass(/is-hidden/, { timeout: 15_000 });
  });
}

test("首页下滑箭头：prefers-reduced-motion 停动画且点击仍可用", async ({ page }) => {
  await page.route("**/home/vendor/**", (route) => route.abort());
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/home/index.html", { waitUntil: "domcontentloaded" });
  const cue = page.locator('[data-test="scroll-cue"]');
  await expect(cue).toBeVisible();
  const animation = await cue.evaluate((el) => getComputedStyle(el).animationName);
  expect(animation).toBe("none");
  await cue.click({ force: true });
  await waitWhyLanding(page);
});
