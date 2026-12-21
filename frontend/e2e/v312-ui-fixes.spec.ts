import { expect, test, type Page, type Route } from "@playwright/test";

import { DOC_ID, installApiMocks } from "./mocks";

/** v3.1.2：模式选择层贴输入条、项目卡点教练滚动链与自动贴底的真实浏览器回归。 */
test.describe.configure({ timeout: 120_000 });

function ok(data: unknown) {
  return {
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({ code: 0, msg: "ok", data }),
  };
}

async function signInReader(page: Page): Promise<void> {
  await installApiMocks(page);
  await page.goto("/login");
  await page.getByPlaceholder("you@example.com").fill("reader@example.com");
  await page.getByRole("button", { name: "获取验证码" }).click();
  await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
  await page.getByRole("button", { name: "登录" }).click();
  await page.waitForURL("**/app", { timeout: 30_000 });
  const skip = page.locator('[data-test="nickname-skip"]');
  if (await skip.isVisible().catch(() => false)) await skip.click();
}

/** 模式抽屉 / 输入条 / 气泡历史的盒模型（全部必需，缺一即抛错）。 */
function capsuleGeometry(page: Page) {
  return page.evaluate(() => {
    const read = (selector: string) => {
      const el = document.querySelector(selector);
      if (!el) throw new Error(`缺少 ${selector}`);
      const r = el.getBoundingClientRect();
      return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, width: r.width, height: r.height };
    };
    const bubbles = document.querySelector<HTMLElement>('[data-test="capsule-bubbles"]');
    const modes = document.querySelector(".ai-capsule__modes");
    const bubblesBox = bubbles
      ? (() => {
          const r = bubbles.getBoundingClientRect();
          return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, width: r.width, height: r.height };
        })()
      : null;
    return {
      drawer: read('[data-test="capsule-drawer"]'),
      bar: read('[data-test="capsule-bar"]'),
      bubbles: bubblesBox,
      viewport: { width: window.innerWidth, height: window.innerHeight },
      columns: modes ? getComputedStyle(modes).gridTemplateColumns.split(" ").length : 0,
    };
  });
}

interface CoachScrollMetrics {
  threadClient: number;
  threadScroll: number;
  threadTop: number;
  railClient: number;
  railScroll: number;
  railTop: number;
  threadOverscrollY: string;
  railOverscrollY: string;
}

function coachScrollMetrics(page: Page): Promise<CoachScrollMetrics> {
  return page.evaluate(() => {
    const thread = document.querySelector(".coach__thread") as HTMLElement;
    const rail = document.querySelector(".project__rail") as HTMLElement;
    return {
      threadClient: thread.clientHeight,
      threadScroll: thread.scrollHeight,
      threadTop: thread.scrollTop,
      railClient: rail.clientHeight,
      railScroll: rail.scrollHeight,
      railTop: rail.scrollTop,
      threadOverscrollY: getComputedStyle(thread).overscrollBehaviorY,
      railOverscrollY: getComputedStyle(rail).overscrollBehaviorY,
    };
  });
}

function richProject() {
  const blocker = (id: string, title: string, status: string) => ({
    id,
    title,
    source: "电源实验",
    status,
    work: "增大电容后纹波仍偏大",
    nextStep: "检查电感饱和电流",
    refs: ["纹波 · 电力电子"],
    createdAt: "2026-12-20T00:00:00Z",
  });
  return {
    id: "proj-scroll",
    title: "电赛电源设计",
    source: "课程设计",
    blockers: [
      blocker("blk-1", "输出纹波压不下来", "asking"),
      blocker("blk-2", "电感开始饱和", "open"),
      blocker("blk-3", "反馈环路不稳定", "resolved"),
    ],
    ideas: [],
    log: Array.from({ length: 14 }, (_, index) => ({
      id: `log-${index}`,
      at: "2026-12-20T12:00:00Z",
      text: `第 ${index + 1} 条项目日志：${"记录这一轮的排查过程与下一步打算。".repeat(2)}`,
    })),
    createdAt: "2026-12-20T00:00:00Z",
  };
}

test("模式抽屉在桌面/平板横竖屏都紧贴问答输入条上方 8px（不被气泡历史推到顶部）", async ({ page }) => {
  // 从竖屏平板起步：侧边栏按 ≤900 默认收起，后续转屏/改宽不会被目录遮罩盖住。
  await page.setViewportSize({ width: 768, height: 1024 });
  await signInReader(page);

  let answerSeq = 0;
  await page.route("**/api/v1/ai/spaces/demo/chat", async (route: Route) => {
    answerSeq += 1;
    const text =
      `AI 回答 ${answerSeq}：` +
      "导数描述的是瞬时变化率，先回到极限定义，再检查链式法则和复合函数的内外层。".repeat(3);
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: `data: ${JSON.stringify({ type: "delta", text })}\n\ndata: ${JSON.stringify({ type: "done" })}\n\n`,
    });
  });

  await page.goto(`/s/demo/n/${DOC_ID}`);
  await expect(page.locator('[data-test="ai-capsule"]')).toBeVisible({ timeout: 30_000 });

  // 1) 没有气泡历史时同样以输入条为锚。
  await page.locator('[data-test="capsule-bar"]').click();
  await expect(page.locator('[data-test="capsule-drawer"]')).toBeVisible();
  // 等胶囊/抽屉的进场位移结束再量静态几何。
  await page.waitForTimeout(350);
  let geometry = await capsuleGeometry(page);
  expect(geometry.bubbles).toBeNull();
  expect(Math.abs(geometry.bar.top - geometry.drawer.bottom - 8)).toBeLessThanOrEqual(1);

  // 2) 选问答并造出撑满 40vh 的历史（3 轮 = 6 条，与胶囊展示上限一致）。
  await page.locator('[data-test="capsule-mode-chat"]').click();
  await expect(page.locator('[data-test="capsule-input"]')).toBeEnabled();
  for (let index = 0; index < 3; index += 1) {
    await page.locator('[data-test="capsule-input"]').fill(`第 ${index + 1} 个问题：导数是什么？`);
    await page.locator('[data-test="capsule-send"]').click();
    await page.waitForFunction(
      (count) => document.querySelectorAll(".ai-capsule__bubble--assistant").length >= count,
      index + 1,
      { timeout: 15_000 },
    );
    await page.waitForTimeout(100);
  }

  // 3) 从 chip 重新打开抽屉，然后逐个视口验证（转屏不关闭抽屉）。
  await page.locator('[data-test="capsule-chip"]').click();
  await expect(page.locator('[data-test="capsule-drawer"]')).toBeVisible();
  await page.waitForTimeout(350);

  const sizes = [
    { width: 1440, height: 960 },
    { width: 1280, height: 800 },
    { width: 1024, height: 768 },
    { width: 1180, height: 820 },
    { width: 768, height: 1024 },
    { width: 820, height: 1180 },
  ];
  for (const size of sizes) {
    await page.setViewportSize(size);
    await page.waitForTimeout(350);
    geometry = await capsuleGeometry(page);
    const label = `@${size.width}x${size.height}`;
    // 气泡历史确实存在且已到限高；抽屉却必须仍在输入条上方 8px。
    expect(geometry.bubbles?.height ?? 0, label).toBeGreaterThan(200);
    expect(Math.abs(geometry.bar.top - geometry.drawer.bottom - 8), label).toBeLessThanOrEqual(1);
    expect(Math.abs(geometry.drawer.left - geometry.bar.left), label).toBeLessThanOrEqual(1);
    expect(Math.abs(geometry.drawer.right - geometry.bar.right), label).toBeLessThanOrEqual(1);
    expect(geometry.drawer.top, label).toBeGreaterThanOrEqual(0);
    expect(geometry.drawer.bottom, label).toBeLessThanOrEqual(geometry.viewport.height);
    // 既有响应式断点未变：>900 三列，≤900 单列。
    expect(geometry.columns, label).toBe(size.width > 900 ? 3 : 1);
  }
});

test("卡点教练滚轮到边界后可链到项目 rail，且发送/流式结束后贴底", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 960 });
  await signInReader(page);

  const workspace = {
    projects: [richProject()],
    revision: 1,
    updated_at: "2026-12-20T12:00:00Z",
  };
  await page.route("**/api/v1/projects/workspace", async (route: Route) => {
    const method = route.request().method();
    if (method === "GET" || method === "PUT") return route.fulfill(ok(workspace));
    return route.fallback();
  });
  await page.route("**/api/v1/projects/coach", async (route: Route) => {
    const text =
      "先分清低频纹波和开关尖峰，再检查电感的饱和电流是否足够。" + "把测量条件写清楚，再决定下一步改哪里。".repeat(10);
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: `data: ${JSON.stringify({ type: "delta", text })}\n\ndata: ${JSON.stringify({ type: "done" })}\n\n`,
    });
  });

  await page.goto("/app/project/workbench");
  await expect(page.locator('[data-test="project-rail"]')).toBeVisible({ timeout: 30_000 });
  await expect(page.locator('[data-test="coach-input"]')).toBeVisible();

  for (let index = 0; index < 4; index += 1) {
    await page.locator('[data-test="coach-input"]').fill(`第 ${index + 1} 问：下一步该检查什么？`);
    await page.locator('[data-test="coach-send"]').click();
    await page.waitForFunction(
      (count) => document.querySelectorAll(".coach__msg--assistant").length >= count,
      index + 1,
      { timeout: 15_000 },
    );
    await expect(page.locator('[data-test="coach-send"]')).toHaveText("发送");
  }
  await page.waitForTimeout(150);

  let metrics = await coachScrollMetrics(page);
  expect(metrics.threadScroll).toBeGreaterThan(metrics.threadClient);
  expect(metrics.railScroll).toBeGreaterThan(metrics.railClient);
  expect(metrics.threadOverscrollY).not.toBe("contain");
  expect(metrics.railOverscrollY).toBe("contain");
  // 发送 + 流式结束后，对话线程贴到底部。
  expect(Math.abs(metrics.threadScroll - metrics.threadClient - metrics.threadTop)).toBeLessThanOrEqual(2);

  // 发第 5 问：发送后及流式新增内容后仍应贴底。
  await page.locator('[data-test="coach-input"]').fill("第 5 问：只看最新回答还在视野里吗？");
  await page.locator('[data-test="coach-send"]').click();
  await page.waitForFunction(() => document.querySelectorAll(".coach__msg--assistant").length >= 5, {
    timeout: 15_000,
  });
  await expect(page.locator('[data-test="coach-send"]')).toHaveText("发送");
  await page.waitForTimeout(100);
  metrics = await coachScrollMetrics(page);
  expect(Math.abs(metrics.threadScroll - metrics.threadClient - metrics.threadTop)).toBeLessThanOrEqual(2);

  const resetAndWheelThread = async () => {
    await page.evaluate(() => {
      const thread = document.querySelector(".coach__thread") as HTMLElement;
      const rail = document.querySelector(".project__rail") as HTMLElement;
      thread.scrollTop = 0;
      rail.scrollTop = 0;
    });
    const box = await page.locator(".coach__thread").boundingBox();
    expect(box).not.toBeNull();
    await page.mouse.move(box!.x + box!.width / 2, box!.y + Math.min(box!.height / 2, 90));
    // 先把内层线程滚到最底，再继续滚：overscroll-behavior-y:auto 应把余量链到 rail。
    for (let index = 0; index < 32; index += 1) {
      await page.mouse.wheel(0, 250);
      await page.waitForTimeout(25);
    }
    await expect
      .poll(() => page.evaluate(() => (document.querySelector(".project__rail") as HTMLElement).scrollTop))
      .toBeGreaterThan(0);
    const atThreadBottom = await page.evaluate(() => {
      const thread = document.querySelector(".coach__thread") as HTMLElement;
      return thread.scrollTop >= thread.scrollHeight - thread.clientHeight - 2;
    });
    expect(atThreadBottom).toBe(true);
  };

  const sizes = [
    { width: 1440, height: 960 },
    { width: 1024, height: 768 },
    { width: 768, height: 1024 },
  ];
  for (const size of sizes) {
    await page.setViewportSize(size);
    await page.waitForTimeout(300);
    metrics = await coachScrollMetrics(page);
    const label = `@${size.width}x${size.height}`;
    expect(metrics.railClient, label).toBeGreaterThan(0);
    expect(metrics.railScroll, label).toBeGreaterThan(metrics.railClient);
    expect(metrics.threadScroll, label).toBeGreaterThan(metrics.threadClient);
    await resetAndWheelThread();
  }
});
