import { expect, test } from "@playwright/test";

import { installApiMocks, signInAsReader } from "./v350-helpers";

/** 首页入口 → 笔记夹 → 新建文件夹与笔记 → 公式与手写输入 → 移动。后端用内存替身。 */
interface Note { id: string; title: string; body: string; folder_id: string | null; v: number }

for (const [name, viewport] of Object.entries({
  desktop: { width: 1440, height: 900 },
  tablet: { width: 1024, height: 768 },
  phone: { width: 390, height: 844 },
})) {
  test(`笔记夹与公式输入（${name}）`, async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize(viewport);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await installApiMocks(page);
    const folders: { id: string; name: string; parent_id: string | null }[] = [];
    const notes: Note[] = [{ id: "n0", title: "导数", body: "变化率", folder_id: null, v: 1 }];
    await page.route("**/api/v1/notes**", async (route) => {
      const req = route.request();
      const parts = new URL(req.url()).pathname.replace(/^\/api\/v1\/notes\/?/, "").split("/").filter(Boolean);
      const sent = (req.postDataJSON() ?? {}) as Record<string, string | null>;
      const reply = (data: unknown) =>
        route.fulfill({ contentType: "application/json", body: JSON.stringify({ code: 0, msg: "ok", data }) });
      const detail = (n: Note) => ({ ...n, slug: "notes-x", body_sha256: `v${n.v}`, updated_at: null, links: [], backlinks: [], ai_results: [] });
      if (!parts.length && req.method() === "GET") {
        return reply({ slug: "notes-x", folders, notes: notes.map((n) => ({ ...n, excerpt: n.body, word_count: 1, backlink_count: 0, updated_at: null })) });
      }
      if (!parts.length) {
        const made = { id: `n${notes.length}`, title: sent.title || "未命名笔记", body: sent.body ?? "", folder_id: sent.folder_id ?? null, v: 1 };
        notes.unshift(made);
        return reply(detail(made));
      }
      if (parts[0] === "folders") {
        folders.push({ id: `f${folders.length}`, name: String(sent.name), parent_id: sent.parent_id ?? null });
        return reply({ id: folders.at(-1)!.id });
      }
      if (parts[1] === "link-targets") return reply([]);
      const note = notes.find((n) => n.id === parts[0])!;
      if (parts[1] === "folder") note.folder_id = sent.folder_id ?? null;
      else if (req.method() === "PUT") Object.assign(note, { title: sent.title, body: sent.body, v: note.v + 1 });
      return reply(detail(note));
    });
    const shot = (n: string) => page.screenshot({ path: `../screenshots/v370-${n}-${name}.png` });

    await signInAsReader(page);
    await page.goto("/app");
    const create = page.locator(".space-card--create");
    const entry = page.locator('[data-test="home-notes"]');
    await entry.scrollIntoViewIfNeeded();
    const [a, b] = [(await create.boundingBox())!, (await entry.boundingBox())!];
    expect(Math.abs(a.width - b.width)).toBeLessThan(2);
    if (name !== "phone") expect(Math.abs(a.y - b.y)).toBeLessThan(2);
    await shot("home");
    await entry.click();

    await page.locator('[data-test="folder-new"]').click();
    await page.locator('[data-test="folder-name"]').fill("高等数学");
    await page.locator('[data-test="folder-ok"]').click();
    await expect(page.locator('[data-test="folder-item"]')).toContainText("高等数学");
    await shot("shelf");
    await page.locator('[data-test="folder-item"]').click();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("高等数学");
    await page.locator('[data-test="note-new"]').click();

    const area = page.locator('[data-test="note-body"]');
    await expect(area).toBeVisible();
    expect(notes[0]!.folder_id).toBe("f0");
    await area.fill("面积是 ，记住。");
    await area.evaluate((el: HTMLTextAreaElement) => el.setSelectionRange(4, 4));
    await page.locator('[data-test="note-formula-open"]').click();
    await page.locator('[data-test="solve-latex-input"]').fill("S=ab");
    await shot("formula");
    await page.locator('[data-test="note-formula-inline"]').click();
    await expect(area).toHaveValue("面积是 $S=ab$，记住。");

    // 光标在公式里：改的是这一个。
    await area.evaluate((el: HTMLTextAreaElement) => el.setSelectionRange(8, 8));
    await page.locator('[data-test="note-formula-open"]').click();
    await expect(page.locator('[data-test="solve-latex-input"]')).toHaveValue("S=ab");
    await page.locator('[data-test="solve-latex-input"]').fill("S=2ab");
    await page.locator('[data-test="note-formula-inline"]').click();
    await expect(area).toHaveValue("面积是 $S=2ab$，记住。");
    await page.keyboard.press("Control+z");
    await expect(area).toHaveValue("面积是 $S=ab$，记住。");

    // 手写：识别结果先进公式框，确认后单独成行放进笔记。
    await area.evaluate((el: HTMLTextAreaElement) => el.setSelectionRange(el.value.length, el.value.length));
    await page.locator('[data-test="note-ink-open"]').click();
    const canvas = page.locator('[data-test="ink-canvas"]');
    await canvas.scrollIntoViewIfNeeded();
    const box = (await canvas.boundingBox())!;
    await page.mouse.move(box.x + 60, box.y + 40);
    await page.mouse.down();
    await page.mouse.move(box.x + 110, box.y + 80, { steps: 5 });
    await page.mouse.up();
    await shot("ink");
    await page.locator('[data-test="ink-run"]').click();
    await page.locator('[data-test="ink-use"]').click();
    await page.locator('[data-test="note-formula-block"]').click();
    await expect(area).toHaveValue("面积是 $S=ab$，记住。\n\n$$\nx+7\n$$\n\n");
    await expect(page.locator('[data-test="note-status"]')).toContainText("已保存");
    expect(notes[0]!.body).toContain("x+7");
    await shot("editor");

    // 所有可点的都有边框或底色，触屏上够大。
    const flat = await page.locator(".notes button:visible").evaluateAll((els) =>
      els.filter((el) => getComputedStyle(el).borderTopWidth === "0px" && !el.closest(".tap, .solve-editor, .note-preview")).map((el) => el.textContent?.trim()),
    );
    expect(flat).toEqual([]);

    await page.locator('[data-test="note-move"]').click();
    await page.locator('[data-test="note-move-to"]').selectOption("");
    await page.locator('[data-test="note-move-ok"]').click();
    await expect.poll(() => notes[0]!.folder_id).toBeNull();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    expect(overflow).toBeLessThanOrEqual(0);
    if (name !== "desktop") {
      await page.locator('[data-test="note-back"]').click();
      await expect(page.locator('[data-test="note-item"]')).toHaveCount(2);
    }
  });
}
