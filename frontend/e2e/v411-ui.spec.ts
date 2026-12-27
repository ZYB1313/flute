import { expect, test, type Page } from "@playwright/test";

import { installApiMocks, signInAsReader } from "./v350-helpers";

/** v4.1.1：登录页两标签、手机弹窗、知识库 iOS 式删除、平板光点。 */
test.setTimeout(90_000);
const SHOTS = process.env.V411_SHOTS;
const shot = async (page: Page, name: string): Promise<void> => {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` });
};

const space = (id: string, name: string, mine: boolean) => ({
  id, slug: id, name, description: `${name}的讲义与笔记`, node_count: 12,
  visibility: mine ? "private" : "public", is_owner: mine,
});
const LIBRARY = [
  space("pub1", "高等数学", false), space("own1", "电路分析笔记", true), space("own2", "信号与系统", true),
  space("pub2", "大学物理", false), space("own3", "机器人控制", true), space("pub3", "概率论", false),
];

async function openHome(page: Page): Promise<string[][]> {
  await installApiMocks(page);
  const deleted: string[][] = [];
  const reply = (data: unknown) => ({
    contentType: "application/json", body: JSON.stringify({ code: 0, msg: "ok", data }),
  });
  await page.route("**/api/v1/spaces", (route) => route.fulfill(reply(LIBRARY)));
  await page.route("**/api/v1/spaces/manage/delete", (route) => {
    const ids = Object.values(route.request().postDataJSON() as Record<string, string[]>)[0]!;
    deleted.push(ids);
    return route.fulfill(reply({ deleted: ids.map((id) => ({ id, slug: id, name: id })), count: ids.length }));
  });
  // 登录页的光流用软件渲染很慢，登录时先关动效，进首页再打开。
  await page.emulateMedia({ reducedMotion: "reduce" });
  await signInAsReader(page);
  await page.goto("/app");
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await expect(page.locator("[data-space-id]")).toHaveCount(6);
  return deleted;
}

for (const [name, viewport] of Object.entries({
  desktop: { width: 1440, height: 900 }, tablet: { width: 820, height: 1180 }, phone: { width: 390, height: 844 },
  "small-phone": { width: 360, height: 640 },
})) {
  test(`登录页：两个标签与协议说明（${name}）`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await installApiMocks(page);
    await page.goto("/login");
    await expect(page.getByRole("tab")).toHaveText(["登录", "注册"]);
    await page.waitForTimeout(3200);
    await shot(page, `login-${name}`);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.reload(); // 背景已核对，后面停掉动画再测布局
    await page.getByRole("tab", { name: "注册" }).click();
    await page.locator("[data-test='toggle-code']").click();
    await page.waitForTimeout(700);
    const field = page.getByPlaceholder(/站长发放的激活码/);
    await expect(field).toBeVisible();
    // 邀请码在最下面：没被高度容器裁掉，提交按钮也在屏幕内。
    const invite = (await page.getByPlaceholder(/好友的邀请码/).boundingBox())!;
    const mode = (await page.locator(".login__mode").boundingBox())!;
    expect(invite.y + invite.height).toBeLessThanOrEqual(mode.y + mode.height + 1);
    await shot(page, `register-${name}`);
    const submit = page.locator(".login__card button[type=submit]");
    await submit.scrollIntoViewIfNeeded();
    await expect(submit).toBeInViewport({ ratio: 1 });
    const agree = page.locator("[data-test='agree']");
    await agree.scrollIntoViewIfNeeded();
    await expect(agree).toBeInViewport({ ratio: 1 });
  });
}

test("隐私政策和用户协议不登录也能看", async ({ page }) => {
  await installApiMocks(page);
  await page.goto("/privacy");
  await expect(page.getByRole("heading", { name: "隐私政策" })).toBeVisible();
  await shot(page, "privacy");
  await page.getByRole("link", { name: "用户协议" }).click();
  await expect(page.getByRole("heading", { name: "用户协议" })).toBeVisible();
});

test("赞助页有激活码查询，查到后带着码去注册", async ({ page }) => {
  await installApiMocks(page);
  await page.goto("/purchase");
  await page.getByPlaceholder("赞助时填写的邮箱").fill("buyer@example.com");
  await page.getByRole("button", { name: "查询", exact: true }).click();
  await expect(page.getByText("KB-TEST-CODE-0001")).toBeVisible();
  await shot(page, "purchase");
  await page.getByRole("button", { name: "用它注册" }).click();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByPlaceholder(/站长发放的激活码/)).toHaveValue("KB-TEST-CODE-0001");
});

test("管理知识库：抖动、确认、掉落、补位", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 860 });
  const deleted = await openHome(page);
  await page.locator("[data-test='home-manage-toggle']").click();
  await expect(page.locator(".home__jiggle--on")).toHaveCount(6);
  await expect(page.locator("[data-test='home-minus']")).toHaveCount(3);
  await page.locator("[data-space-id='own2']").scrollIntoViewIfNeeded();
  await page.waitForTimeout(500);
  await shot(page, "manage");

  await page.locator("[data-space-id='pub1'] .space-card").click({ force: true });
  await expect(page.locator("[data-test='home-manage-hint']")).toContainText("不能删除");
  await expect(page.locator("[data-test='home-manage-confirm']")).toHaveCount(0);

  await page.locator("[data-space-id='own1'] [data-test='home-minus']").click({ force: true });
  await expect(page.locator("[data-test='home-manage-confirm']")).toBeVisible();
  await page.waitForTimeout(400);
  await shot(page, "confirm");
  expect(deleted).toEqual([]);

  // 逐帧记录：飞出去的复制品最低到哪、消失时后面的卡片动了没有。
  await page.evaluate(() => {
    const log = { minTop: 1e9, maxBottom: 0, movedWhileFalling: false, slid: false };
    (window as never as { __log: typeof log }).__log = log;
    const next = () => document.querySelector<HTMLElement>("[data-space-id='own2']")!;
    const home = next().getBoundingClientRect();
    const tick = (): void => {
      const ghost = document.querySelector<HTMLElement>("body > .home__jiggle");
      const now = next().getBoundingClientRect();
      const moved = Math.hypot(now.left - home.left, now.top - home.top);
      if (ghost) {
        const r = ghost.getBoundingClientRect();
        log.minTop = Math.min(log.minTop, r.top);
        log.maxBottom = Math.max(log.maxBottom, r.bottom);
        if (moved > 3) log.movedWhileFalling = true;
      } else if (moved > 20) log.slid = true;
      requestAnimationFrame(tick);
    };
    tick();
  });
  const start = (await page.locator("[data-space-id='own1']").boundingBox())!;
  await page.locator("[data-test='home-manage-confirm-delete']").click();
  await page.waitForTimeout(330);
  await shot(page, "toss-1");
  await page.waitForTimeout(260);
  await shot(page, "toss-2");
  await expect(page.locator("[data-space-id]")).toHaveCount(5, { timeout: 4000 });
  await page.waitForTimeout(120);
  await shot(page, "fill");
  await page.waitForTimeout(900);
  const log = await page.evaluate(() => (window as never as { __log: Record<string, number | boolean> }).__log);
  expect(log.minTop as number).toBeLessThan(start.y - 60); // 跳起来
  expect(log.maxBottom as number).toBeGreaterThan(840); // 掉到屏幕底边
  expect(log.movedWhileFalling).toBe(false); // 消失之前不补位
  expect(log.slid).toBe(true); // 之后才滑过去
  expect(deleted).toEqual([["own1"]]);
  await expect(page.locator(".home__jiggle--on")).toHaveCount(5);
  await shot(page, "after");
});

test.describe("手机", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  test("打开时弹出设备建议，关掉后本次不再弹", async ({ page }) => {
    await installApiMocks(page);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.addInitScript(() => localStorage.removeItem("kbsite.deviceHint.v1"));
    await page.goto("/login");
    const hint = page.locator("[data-test='device-hint']");
    await expect(hint).toBeVisible();
    await page.waitForTimeout(1300);
    await shot(page, "hint-app");
    await page.locator("[data-test='device-hint-ok']").click();
    await expect(hint).toHaveCount(0);
    await page.reload();
    await expect(page.getByRole("tab", { name: "登录" })).toBeVisible();
    await expect(hint).toHaveCount(0);
  });
  test("官网首页同款弹窗", async ({ page }) => {
    await page.route("**/vendor/three.module.js", (route) => route.abort()); // 3D 首屏与弹窗无关
    await page.goto("/home/index.html");
    const hint = page.locator("#dvh");
    await expect(hint).toBeVisible();
    await page.waitForTimeout(500);
    await shot(page, "hint-landing");
    await page.getByRole("button", { name: "继续用手机浏览" }).click();
    await expect(hint).toBeHidden();
  });
});
