import { expect, test, type Page } from "@playwright/test";

import { installApiMocks, signInAsReader } from "./v350-helpers";

/** v4.4.1：大题陪写深色改高对比、输入框不套娃；「插到笔记」侧栏不再发光、平板更紧凑。 */
const OUT = process.env.SHOT_DIR ?? "../screenshots/v4.4.1";

test.use({ contextOptions: { reducedMotion: "reduce" } });

async function theme(page: Page, value: "light" | "dark"): Promise<void> {
  await page.evaluate((v) => {
    localStorage.setItem("kbsite.ui.theme.v2", v);
    document.documentElement.setAttribute("data-theme", v);
  }, value);
}

async function mockNotes(page: Page): Promise<void> {
  const notes = ["夹逼准则", "导数的定义", "泰勒展开", "二阶系统与阻尼比", "麦轮运动学"].map((title, i) => ({
    id: `n${i}`,
    title,
    body: `## ${title}\n\n先写直觉，再写条件。\n\n$$\\lim_{x\\to 0}\\frac{\\sin x}{x}=1$$\n\n- 先放缩\n- 再取极限\n\n最后举一个能算的例子，方便复习时一眼看懂。`,
    folder_id: null,
    updated_at: `2026-12-${26 - i}T06:05:00Z`,
  }));
  const ai = [{
    id: "r1", action: "explain", action_label: "讲解", level: 3, level_label: "高中", source_text: "夹逼准则",
    content: "夹逼准则就是：把难算的函数夹在两个好算的函数中间，两边一起趋于同一个数，中间的也只能趋于它。",
    sources: [], created_at: "2026-12-26T06:05:00Z",
  }];
  await page.route("**/api/v1/notes**", async (route) => {
    const parts = new URL(route.request().url()).pathname.replace(/^\/api\/v1\/notes\/?/, "").split("/").filter(Boolean);
    const reply = (data: unknown) =>
      route.fulfill({ contentType: "application/json", body: JSON.stringify({ code: 0, msg: "ok", data }) });
    if (!parts.length) {
      return reply({ slug: "notes-x", folders: [], notes: notes.map((n) => ({ ...n, excerpt: n.body.slice(0, 160), word_count: 90, backlink_count: 0 })) });
    }
    if (parts[1] === "link-targets") return reply([]);
    if (parts[1] === "versions") return reply([]);
    const one = notes.find((n) => n.id === parts[0])!;
    return reply({ ...one, slug: "notes-x", body_sha256: "s", links: [], backlinks: [], ai_results: ai, images: {} });
  });
}

for (const [name, viewport] of Object.entries({ desktop: { width: 1440, height: 900 }, tablet: { width: 1024, height: 1366 } })) {
  test(`大题陪写深色（${name}）`, async ({ page }) => {
    test.setTimeout(80_000);
    await page.setViewportSize(viewport);
    await installApiMocks(page);
    await signInAsReader(page);
    await page.goto("/app/solve");
    await page.locator('[data-test="solve-generate"]').click();
    await page.locator('[data-test="solve-pick-demo"]').click();
    await expect(page.locator('[data-test="solve-composer-1"] [data-test="solve-latex-input"]')).toBeVisible();
    const panel = page.locator(".solve-panel");
    await expect(panel).toHaveAttribute("data-solve-theme", "light");
    await page.waitForTimeout(400);
    await page.screenshot({ path: `${OUT}/solve-light-${name}.png` });
    // 浅色里输入框不再套一层凹槽。
    const input = page.locator('[data-test="solve-composer-1"] [data-test="solve-latex-input"]');
    expect(await input.evaluate((el) => getComputedStyle(el).boxShadow)).toBe("none");
    await page.locator('[data-test="solve-panel-theme"]').click();
    await expect(panel).toHaveAttribute("data-solve-theme", "dark");
    await page.waitForTimeout(400);
    await page.screenshot({ path: `${OUT}/solve-dark-${name}.png` });
    // 深色硬边：外框不带任何发光投影，只有一条清楚的线。
    const frame = page.locator('[data-test="solve-composer-1"] .solve-editor--tidy');
    expect(await frame.evaluate((el) => getComputedStyle(el).boxShadow)).toBe("none");
    expect(await frame.evaluate((el) => getComputedStyle(el).borderTopColor)).not.toBe("rgba(0, 0, 0, 0)");
  });

  test(`插到笔记侧栏（${name}）`, async ({ page }) => {
    test.setTimeout(80_000);
    await page.setViewportSize(viewport);
    await installApiMocks(page);
    await mockNotes(page);
    await signInAsReader(page);
    await page.goto("/app/notes/n0");
    await page.locator('[data-test="note-body"]').waitFor();
    const place = page.locator('[data-test="note-ai-place"]').first();
    if (!(await place.isVisible())) {
      await page.locator('[data-test="note-panel"]').click();
      await page.locator('[data-test="note-tab-ai"]').click().catch(() => {});
    }
    await place.click();
    const picker = page.locator('[data-test="note-insert-picker"]');
    await expect(picker).toBeVisible();
    await expect(page.locator('[data-test="nip-slot"]').first()).toBeVisible();
    // 侧栏盖过计算器把手。
    const z = (sel: string) => page.locator(sel).evaluate((el) => Number(getComputedStyle(el).zIndex));
    expect(await z('[data-test="note-insert-picker"]')).toBeGreaterThan(await z('[data-test="calc-trigger"]'));
    for (const t of ["dark", "light"] as const) {
      await theme(page, t);
      await page.waitForTimeout(400);
      await page.screenshot({ path: `${OUT}/picker-slot-${t}-${name}.png` });
    }
    await page.locator('[data-test="nip-back"]').click();
    await expect(page.locator('[data-test="nip-note"]').first()).toBeVisible();
    await page.waitForTimeout(400);
    await page.screenshot({ path: `${OUT}/picker-list-light-${name}.png` });
    if (name === "tablet") {
      const box = (await page.locator(".nip__sheet").boundingBox())!;
      expect(box.width).toBeLessThanOrEqual(400);
      expect(box.height).toBeLessThan(viewport.height * 0.7);
    }
  });
}
