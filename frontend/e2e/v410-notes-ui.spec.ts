import { expect, test, type Page } from "@playwright/test";

import { installApiMocks, signInAsReader } from "./v350-helpers";

/** v4.1.0 笔记页改版：分段开关、侧栏抽屉、专注、对照同步滚动、列表续写。 */
const BODY = [
  "## 夹逼准则", "", "若 $g(x)\\le f(x)\\le h(x)$，且两边极限都等于 $L$，则", "", "$$\\lim_{x\\to 0}f(x)=L$$", "",
  "> 关键是找到两个好算的界。", "", "- 先放缩", "- 再取极限", "",
  ...Array.from({ length: 24 }, (_, i) => `第 ${i + 1} 段：把 $\\sin x / x$ 夹在 $\\cos x$ 和 $1$ 之间，两边一起趋于 $1$。\n`),
].join("\n");
const TITLES = ["夹逼准则", "导数的定义", "泰勒展开", "二阶系统与阻尼比", "麦轮运动学", "概率的公理化", "期望与方差"];

async function mock(page: Page): Promise<void> {
  await installApiMocks(page);
  const notes = TITLES.map((title, i) => ({
    id: `n${i}`, title, body: i ? `${title}：先写直觉，再写条件，最后举一个能算的例子，方便复习时一眼看懂。` : BODY,
    folder_id: null, updated_at: `2026-12-${26 - i}T06:05:00Z`,
  }));
  const folders = [
    { id: "f0", name: "高等数学", parent_id: null },
    { id: "f1", name: "机器人工程", parent_id: null },
  ];
  await page.route("**/api/v1/notes**", async (route) => {
    const parts = new URL(route.request().url()).pathname.replace(/^\/api\/v1\/notes\/?/, "").split("/").filter(Boolean);
    const reply = (data: unknown) =>
      route.fulfill({ contentType: "application/json", body: JSON.stringify({ code: 0, msg: "ok", data }) });
    if (!parts.length) {
      return reply({ slug: "notes-x", folders, notes: notes.map((n) => ({ ...n, excerpt: n.body.slice(0, 160), word_count: 90, backlink_count: 0 })) });
    }
    if (parts[1] === "link-targets") return reply([{ node_id: "n1", title: "导数的定义", reason: "都用到极限", own: true, space_name: "" }]);
    if (parts[1] === "versions") return reply([{ id: "v1", created_at: "2026-12-24T06:05:00Z" }, { id: "v2", created_at: "2026-12-23T06:05:00Z" }]);
    const one = notes.find((n) => n.id === parts[0])!;
    if (route.request().method() === "PUT") Object.assign(one, route.request().postDataJSON());
    return reply({ ...one, slug: "notes-x", body_sha256: "s", links: [], backlinks: [{ node_id: "n1", title: "导数的定义" }], ai_results: [], images: {} });
  });
  await signInAsReader(page);
}

for (const [name, viewport] of Object.entries({ desktop: { width: 1440, height: 900 }, phone: { width: 390, height: 844 } })) {
  test(`笔记改版（${name}）`, async ({ page }) => {
    test.setTimeout(80_000);
    await page.setViewportSize(viewport);
    await mock(page);
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.message));
    const shot = async (n: string) => {
      await page.waitForTimeout(450);
      await page.screenshot({ path: `../screenshots/v410-notes-${n}-${name}.png` });
    };
    await page.goto("/app/notes");
    await expect(page.locator('[data-test="note-item"]')).toHaveCount(7);
    await page.evaluate(() => document.documentElement.setAttribute("data-theme", "light"));
    await shot("shelf");
    await page.locator('[data-test="note-item"]').first().click();
    const area = page.locator('[data-test="note-body"]');
    await expect(area).toBeVisible();
    await page.evaluate(() => document.documentElement.setAttribute("data-theme", "light"));
    await shot("editor");

    if (name === "desktop") {
      // 对照：左边滚到底，右边跟到底。
      await area.evaluate((el) => (el.scrollTop = el.scrollHeight));
      const right = page.locator(".notes__preview");
      await expect.poll(() => right.evaluate((el) => el.scrollHeight - el.clientHeight - el.scrollTop)).toBeLessThan(3);
      // 专注：两边收起，Esc 回来。
      await page.locator('[data-test="note-focus"]').click();
      await expect(page.locator(".notes__drawer")).toBeHidden();
      await expect.poll(async () => (await page.locator(".notes__main").boundingBox())!.width).toBeGreaterThan(1340);
      await shot("focus");
      await page.keyboard.press("Escape");
      await expect.poll(async () => (await page.locator(".notes__main").boundingBox())!.x).toBeGreaterThan(200);
      await page.locator('[data-test="note-panel"]').click();
      await page.locator('[data-test="note-tab-history"]').click();
      await shot("history");
    } else {
      await page.locator('[data-test="note-panel"]').click();
      await expect(page.locator(".notes__drawer")).toBeVisible();
      await page.locator('[data-test="note-tab-links"]').click();
      await shot("panel");
      await page.locator(".notes__veil").click({ position: { x: 100, y: 60 } });
      await expect(page.locator(".notes__drawer")).toBeHidden();
    }

    // 列表：回车接着写，空项回车结束；Ctrl+B 加粗。
    await area.fill("1. 先放缩");
    await area.press("End");
    await area.press("Enter");
    await area.pressSequentially("再取极限");
    await expect(area).toHaveValue("1. 先放缩\n2. 再取极限");
    await area.press("Enter");
    await area.press("Enter");
    await expect(area).toHaveValue("1. 先放缩\n2. 再取极限\n");
    await area.press("Control+b");
    await expect(area).toHaveValue("1. 先放缩\n2. 再取极限\n**文字**");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    expect(errors).toEqual([]);
  });
}
