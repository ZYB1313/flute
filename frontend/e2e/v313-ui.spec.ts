import { expect, test, type Page, type Route } from "@playwright/test";

import { DOC_ID, installApiMocks } from "./mocks";

/** v3.2.0：顶栏单全屏按钮（搜索左侧）、平板单行、问答气泡收起/展开。 */
test.describe.configure({ timeout: 120_000 });

async function signInReader(page: Page): Promise<void> {
  await installApiMocks(page);
  await page.goto("/login");
  await page.getByPlaceholder("you@example.com").fill("reader@example.com");
  await page.getByRole("button", { name: "获取验证码" }).click();
  await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await page.waitForURL("**/app", { timeout: 30_000 });
  await expect(page.locator(".app-header")).toBeVisible();
  const skip = page.locator('[data-test="nickname-skip"]');
  if (await skip.isVisible().catch(() => false)) await skip.click();
}

test("顶栏只留搜索左侧的一个全屏按钮，进入后退出图标正常，再点可退出", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInReader(page);
  const left = page.locator('[data-test="header-fullscreen-left"]');
  const button = page.locator('[data-test="header-fullscreen-right"]');
  const search = page.locator(".app-header__search");
  await expect(left).toHaveCount(0);
  await expect(button).toHaveCount(1);

  for (const viewport of [
    { width: 1440, height: 900 },
    { width: 1024, height: 768 },
    { width: 768, height: 1024 },
  ]) {
    const label = `@${viewport.width}x${viewport.height}`;
    await page.setViewportSize(viewport);
    await expect(button, label).toBeVisible();
    await expect(button, label).toHaveText("全屏");
    const buttonBox = (await button.boundingBox())!;
    const searchBox = (await search.boundingBox())!;
    expect(buttonBox.x, label).toBeGreaterThanOrEqual(0);
    expect(buttonBox.x + buttonBox.width, label).toBeLessThanOrEqual(searchBox.x + 1);
    expect(searchBox.x - (buttonBox.x + buttonBox.width), label).toBeLessThanOrEqual(16);

    const enterIcon = await button.locator("path").getAttribute("d");
    await button.click();
    await expect.poll(() => page.evaluate(() => Boolean(document.fullscreenElement))).toBe(true);
    await expect(button).toHaveText("退出全屏");
    await expect(button).toHaveAttribute("aria-pressed", "true");
    await expect(button.locator("svg")).toHaveAttribute("viewBox", "0 0 24 24");
    const exitIcon = await button.locator("path").getAttribute("d");
    expect(exitIcon, label).toBe("M14 10l7-7M20 10h-6V4M3 21l7-7M4 14h6v6");
    expect(exitIcon, label).not.toBe(enterIcon);

    await button.click();
    await expect.poll(() => page.evaluate(() => Boolean(document.fullscreenElement))).toBe(false);
    await expect(button).toHaveText("全屏");
    await expect(button).toHaveAttribute("aria-pressed", "false");
    expect(await button.locator("path").getAttribute("d")).toBe(enterIcon);
  }
});

test("平板横屏与竖屏：顶栏压缩为单行且不横向溢出", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await signInReader(page);
  for (const viewport of [
    { width: 1366, height: 1024 },
    { width: 1280, height: 800 },
    { width: 1024, height: 768 },
    { width: 768, height: 1024 },
  ]) {
    const label = `@${viewport.width}x${viewport.height}`;
    await page.setViewportSize(viewport);
    await page.waitForTimeout(80);
    const metrics = await page.evaluate(() => {
      const header = document.querySelector<HTMLElement>(".app-header")!;
      const rect = (selector: string) => {
        const el = document.querySelector<HTMLElement>(selector);
        if (!el || getComputedStyle(el).display === "none") return null;
        const r = el.getBoundingClientRect();
        return { top: r.top, bottom: r.bottom, left: r.left, right: r.right };
      };
      return {
        height: header.getBoundingClientRect().height,
        scrollWidth: header.scrollWidth,
        clientWidth: header.clientWidth,
        docScrollWidth: document.documentElement.scrollWidth,
        vw: window.innerWidth,
        brand: rect(".app-header__brand"),
        fullscreen: rect('[data-test="header-fullscreen-right"]'),
        search: rect(".app-header__search"),
        actions: rect(".app-header__actions"),
      };
    });
    expect(metrics.scrollWidth, label).toBeLessThanOrEqual(metrics.clientWidth + 1);
    expect(metrics.docScrollWidth, label).toBeLessThanOrEqual(metrics.vw + 1);
    expect(metrics.height, label).toBeLessThanOrEqual(58);
    for (const key of ["brand", "fullscreen", "search", "actions"] as const) {
      const box = metrics[key];
      expect(box, `${label} ${key}`).not.toBeNull();
      expect(box!.top, `${label} ${key}`).toBeGreaterThanOrEqual(0);
      expect(box!.bottom, `${label} ${key}`).toBeLessThanOrEqual(metrics.height + 1);
      expect(box!.left, `${label} ${key}`).toBeGreaterThanOrEqual(-1);
      expect(box!.right, `${label} ${key}`).toBeLessThanOrEqual(metrics.vw + 1);
    }
  }
});

async function chatBubbleGeometry(page: Page) {
  return page.evaluate(() => {
    const bubble = document.querySelector<HTMLElement>('[data-test="capsule-bubbles"]');
    const bar = document.querySelector<HTMLElement>('[data-test="capsule-bar"]')!;
    const toggle = document.querySelector<HTMLElement>('[data-test="capsule-bubbles-toggle"]')!;
    const rect = (el: Element) => {
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
    };
    return {
      bubble: bubble ? rect(bubble) : null,
      bar: rect(bar),
      toggle: rect(toggle),
      toggleInsideBar:
        toggle.getBoundingClientRect().left >= bar.getBoundingClientRect().left &&
        toggle.getBoundingClientRect().right <= bar.getBoundingClientRect().right,
    };
  });
}

test("问答气泡在输入条内收起/展开：不切换模式、不丢草稿和历史", async ({ page }) => {
  await page.setViewportSize({ width: 768, height: 1024 });
  await signInReader(page);
  await page.route("**/api/v1/ai/spaces/demo/chat", async (route: Route) => {
    const text = "导数描述瞬时变化率：先看极限定义，再检查复合函数的内外层。".repeat(2);
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: `data: ${JSON.stringify({ type: "delta", text })}\n\ndata: ${JSON.stringify({ type: "done" })}\n\n`,
    });
  });
  await page.goto(`/s/demo/n/${DOC_ID}`);
  await expect(page.locator('[data-test="ai-capsule"]')).toBeVisible({ timeout: 30_000 });
  await page.locator('[data-test="capsule-bar"]').click();
  await page.locator('[data-test="capsule-mode-chat"]').click();
  await page.locator('[data-test="capsule-input"]').fill("导数是什么？");
  await page.locator('[data-test="capsule-send"]').click();
  await expect(page.locator('[data-test="capsule-bubble-assistant"]')).toBeVisible();

  const toggle = page.locator('[data-test="capsule-bubbles-toggle"]');
  const chip = page.locator('[data-test="capsule-chip"]');
  const input = page.locator('[data-test="capsule-input"]');
  await expect(toggle).toBeVisible();
  await expect(toggle).toHaveText("收起");
  await expect(chip).toContainText("问答");
  await input.fill("还没发送的草稿");

  for (const viewport of [
    { width: 768, height: 1024 },
    { width: 1440, height: 900 },
    { width: 1024, height: 768 },
  ]) {
    const label = `@${viewport.width}x${viewport.height}`;
    await page.setViewportSize(viewport);
    await expect(toggle, label).toBeVisible();
    await expect(toggle, label).toHaveText("收起");
    const openGeometry = await chatBubbleGeometry(page);
    expect(openGeometry.bubble, label).not.toBeNull();
    expect(openGeometry.toggleInsideBar, label).toBe(true);
    expect(openGeometry.toggle.bottom, label).toBeLessThanOrEqual(openGeometry.bar.bottom + 1);

    await toggle.click();
    await expect(page.locator('[data-test="capsule-bubbles"]'), label).toHaveCount(0);
    await expect(toggle, label).toHaveText("展开");
    await expect(toggle, label).toHaveAttribute("aria-expanded", "false");
    await expect(chip, label).toContainText("问答");
    await expect(input, label).toBeEnabled();
    await expect(input, label).toHaveValue("还没发送的草稿");

    await toggle.click();
    await expect(page.locator('[data-test="capsule-bubbles"]'), label).toBeVisible();
    await expect(page.locator('[data-test="capsule-bubbles"]'), label).toContainText("导数描述瞬时变化率");
    await expect(toggle, label).toHaveText("收起");
    await expect(chip, label).toContainText("问答");
    await expect(input, label).toHaveValue("还没发送的草稿");
  }
});
