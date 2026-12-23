import { devices, expect, test, type Page } from "@playwright/test";

import { DOC_ID, installApiMocks } from "./mocks";

/**
 * 手机滑动回归（v3.3.1）。
 *
 * 起因：小屏样式把笔记页外框改成 `display: block`，正文滚动区失去高度约束、被撑到全文
 * 高度再被裁掉——手机上只剩第一屏。单测不做布局，看不出来；这里派发真实触摸事件，
 * 看滚动位置有没有真的变。
 *
 * 不用 `Input.synthesizeScrollGesture`：它在 headless shell 里不产生滚动，会把好页面
 * 也报成滑不动。
 */
const { defaultBrowserType: _unused, ...phone } = devices["Pixel 7"];
test.use(phone);

const PARAGRAPHS = Array.from({ length: 60 }, (_, i) => `第 ${i + 1} 段。这是一段足够长的正文内容。`);

/** 手指从 (x, fromY) 向上滑一段。 */
async function swipeUp(page: Page, x: number, fromY: number, distance = 220): Promise<void> {
  const cdp = await page.context().newCDPSession(page);
  const send = (type: string, y?: number) =>
    cdp.send("Input.dispatchTouchEvent", {
      type: type as "touchStart",
      touchPoints: y === undefined ? [] : [{ x, y }],
    });
  await send("touchStart", fromY);
  for (let moved = 14; moved <= distance; moved += 14) {
    await send("touchMove", fromY - moved);
    await page.waitForTimeout(6);
  }
  await send("touchEnd");
  await page.waitForTimeout(250);
  await cdp.detach();
}

const scrollTop = (page: Page, selector: string) =>
  page.locator(selector).first().evaluate((el) => el.scrollTop);

async function signIn(page: Page): Promise<void> {
  await installApiMocks(page);
  await page.goto("/login");
  await page.getByPlaceholder("you@example.com").fill("reader@example.com");
  await page.getByRole("button", { name: "获取验证码" }).click();
  await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
  await page.getByRole("button", { name: "登录" }).click();
  await expect(page.getByRole("heading", { name: "知识库" })).toBeVisible({ timeout: 30_000 });
}

test("笔记正文能一直滑到底，手指落在哪里都行", async ({ page }) => {
  await signIn(page);
  await page.goto(`/s/demo/n/${DOC_ID}`);
  await expect(page.locator(".prose")).toBeVisible({ timeout: 30_000 });
  // 正文加长到几屏，模拟真实笔记。
  await page.locator(".prose").evaluate((el, lines) => {
    for (const line of lines) el.append(Object.assign(document.createElement("p"), { textContent: line }));
  }, PARAGRAPHS);
  const size = page.viewportSize()!;
  for (const ratio of [0.35, 0.6, 0.85]) {
    const before = await scrollTop(page, ".doc-view__scroller");
    await swipeUp(page, size.width * 0.4, size.height * ratio);
    expect(await scrollTop(page, ".doc-view__scroller"), `起手位置 ${ratio}`).toBeGreaterThan(before + 80);
  }
  // 最后一段真的看得到，没有被外框裁掉。
  await page.locator(".doc-view__scroller").evaluate((el) => el.scrollTo(0, el.scrollHeight));
  await expect(page.getByText("第 60 段。")).toBeInViewport();
});

test("我的学习：手指落在对话树和对话上，也能带动整页", async ({ page }) => {
  const node = (id: string, ordinal: number, over: Record<string, unknown> = {}) => ({
    id, parent_id: null, kind: "main", ordinal, concept: `知识点 ${id}`, chapter: "极限", status: "judged",
    verdict: "partial", confused: false, by_user: false, gap: "漏了条件", question: "说说看？",
    answer: "我的讲解。".repeat(20), feedback: "差一点。".repeat(30), messages: [], ...over,
  });
  const summary = {
    id: "s1", title: "极限", chapters: ["极限"], level: "beginner", persona: "student", guide: "exam",
    status: "completed", skipped_points: [], current_node_id: null, created_at: "2026-12-23T00:00:00Z",
    finished_at: null, total: 8, answered: 8, mastered: 0, branches: 0, branches_open: 0,
  };
  const stats = {
    total_attempts: 8, total_correct: 0, accuracy_pct: 50, weak_concept_count: 8, half_concept_count: 0,
    mastered_concept_count: 0, weakness_count: 0, feynman_rounds: 1, weakest_chapter: null, strongest_chapter: null,
  };
  const concepts = Array.from({ length: 12 }, (_, i) => ({
    concept_name: `待复习 ${i}`, chapter: "极限", attempts: 1, correct: 0, status: "weak", last_activity_at: null,
  }));
  await signIn(page);
  const reply = (data: unknown) => ({ contentType: "application/json", body: JSON.stringify({ code: 0, msg: "ok", data }) });
  await page.route("**/learning/spaces/demo/dashboard", (r) =>
    r.fulfill(reply({ chapters: [], concepts, stats, weaknesses: [], review_queue: [] })));
  await page.route("**/learning/stats/overall", (r) => r.fulfill(reply({ answered: 0, correct: 0, wrong: 0, accuracy: 0 })));
  await page.route("**/feynman/sessions", (r) => r.fulfill(reply({ items: [summary] })));
  await page.route("**/feynman/sessions/s1", (r) =>
    r.fulfill(reply({ ...summary, nodes: Array.from({ length: 8 }, (_, i) => node(`n${i}`, i + 1)) })));
  await page.goto("/learning");
  for (const target of [".ftree", ".talk__log"]) {
    const box = page.locator(target).first();
    await expect(box).toBeVisible({ timeout: 30_000 });
    await box.evaluate((el) => el.scrollIntoView({ block: "center" }));
    // 连滑两次：第一次可能只是把内层滚到头，第二次必须带动整页。
    const rect = (await box.boundingBox())!;
    const y = Math.min(Math.max(rect.y + rect.height / 2, 300), page.viewportSize()!.height - 120);
    await swipeUp(page, rect.x + rect.width / 2, y);
    const before = await scrollTop(page, ".learning");
    await swipeUp(page, rect.x + rect.width / 2, y);
    expect(await scrollTop(page, ".learning"), target).toBeGreaterThan(before + 60);
  }
});
