import { readFileSync } from "node:fs";

import { expect, test, type Page } from "@playwright/test";

import { installApiMocks, signInAsReader } from "./v350-helpers";

/** 笔记的图片、历史版本、回收站、全文查找；大题陪写的「会了才省」。后端用内存替身。 */
const SIZES = {
  desktop: { width: 1440, height: 900 },
  phone: { width: 390, height: 844 },
};
const PICTURE = "public/flute-icon-light.png";
const PATH = `assets/${"a".repeat(32)}.jpg`;

async function noSideScroll(page: Page): Promise<void> {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
}

for (const [name, viewport] of Object.entries(SIZES)) {
  const shot = (page: Page, n: string) => page.screenshot({ path: `../screenshots/v380-${n}-${name}.png` });

  test(`笔记：图片、历史、回收站、查找（${name}）`, async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize(viewport);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await installApiMocks(page);
    const note = (id: string, title: string, body: string) => ({ id, title, body, v: 1, gone: false });
    const notes = [note("n0", "导数", "第一版"), ...[1, 2, 3, 4, 5].map((i) => note(`n${i}`, `积分${i}`, "正文"))];
    const versions = [{ id: "v1", created_at: "2026-12-24T06:05:00Z", body: "很久以前写的 $x^2$", images: {} }];
    let uploads = 0;
    await page.route("**/api/v1/picture", (r) => r.fulfill({ contentType: "image/png", body: readFileSync(PICTURE) }));
    await page.route("**/api/v1/notes**", async (route) => {
      const req = route.request();
      const url = new URL(req.url());
      const parts = url.pathname.replace(/^\/api\/v1\/notes\/?/, "").split("/").filter(Boolean);
      const reply = (data: unknown) =>
        route.fulfill({ contentType: "application/json", body: JSON.stringify({ code: 0, msg: "ok", data }) });
      if (parts[0] === "images") {
        uploads += 1;
        return reply({ path: PATH, url: "/api/v1/picture" });
      }
      const sent = (req.postDataJSON() ?? {}) as Record<string, string>;
      const live = notes.filter((n) => !n.gone);
      const detail = (n: (typeof notes)[number]) => ({
        ...n, slug: "notes-x", body_sha256: `s${n.v}`, updated_at: null, links: [], backlinks: [], ai_results: [],
        images: n.body.includes(PATH) ? { [PATH]: "/api/v1/picture" } : {},
      });
      if (!parts.length) {
        return reply({ slug: "notes-x", folders: [], notes: live.map((n) => ({ ...n, excerpt: n.body, word_count: 1, backlink_count: 0, updated_at: null })) });
      }
      if (parts[0] === "search") {
        const q = url.searchParams.get("q") ?? "";
        return reply(q === "夹逼" ? [{ id: "n3", title: "积分3", snippet: "…用夹逼准则证明…" }] : []);
      }
      if (parts[0] === "trash") {
        const target = notes.find((n) => n.id === parts[1]);
        if (req.method() === "DELETE" && target) notes.splice(notes.indexOf(target), 1);
        return reply(notes.filter((n) => n.gone).map((n) => ({ id: n.id, title: n.title, excerpt: "", word_count: 3, deleted_at: "2026-12-25T01:00:00Z" })));
      }
      const one = notes.find((n) => n.id === parts[0])!;
      if (parts[1] === "versions") {
        if (!parts[2]) return reply(versions);
        if (parts[3] !== "restore") return reply(versions[0]);
        Object.assign(one, { body: versions[0]!.body, v: one.v + 1 });
      } else if (parts[1] === "restore") one.gone = false;
      else if (req.method() === "DELETE") one.gone = true;
      else if (req.method() === "PUT") Object.assign(one, { title: sent.title, body: sent.body, v: one.v + 1 });
      else if (parts[1]) return reply([]);
      return reply(detail(one));
    });

    await signInAsReader(page);
    await page.goto("/app/notes");
    await page.locator("input[type='search']").fill("夹逼");
    await expect(page.locator('[data-test="note-item"]')).toHaveCount(1);
    await expect(page.locator('[data-test="note-item"]')).toContainText("夹逼准则");
    await shot(page, "search");
    await page.locator("input[type='search']").fill("");
    await page.locator('[data-test="note-item"]').first().click();

    const area = page.locator('[data-test="note-body"]');
    await expect(area).toHaveValue("第一版");
    if (name === "phone") await expect(page.locator('[data-test="note-image"]')).toBeAttached();
    await area.evaluate((el: HTMLTextAreaElement) => el.setSelectionRange(3, 3));
    await page.locator('[data-test="note-image-file"]').setInputFiles(PICTURE);
    await expect(area).toHaveValue(`第一版\n\n![图片](${PATH})`);
    expect(uploads).toBe(1);
    // 粘贴图片走同一条路；同时带文字的按文字粘贴，不误传。
    await area.evaluate((el, asText) => {
      const paste = (text: string) => {
        const data = new DataTransfer();
        data.items.add(new File([new Uint8Array([1])], "a.gif", { type: "image/gif" }));
        if (text) data.setData("text/plain", text);
        el.dispatchEvent(new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true }));
      };
      paste(asText);
      paste("");
    }, "文字");
    await expect.poll(() => uploads).toBe(2);
    await page.locator('[data-test="note-read"]').click();
    const img = page.locator('[data-test="note-preview"] img').first();
    await expect.poll(() => img.evaluate((el: HTMLImageElement) => el.naturalWidth)).toBeGreaterThan(0);
    await shot(page, "image");
    await expect(page.locator('[data-test="note-status"]')).toContainText("已保存");

    if (!(await page.locator('[data-test="note-tab-history"]').isVisible())) await page.locator('[data-test="note-panel"]').click();
    await page.locator('[data-test="note-tab-history"]').click();
    await page.locator('[data-test="note-version"]').click();
    await expect(page.locator(".history")).toContainText("很久以前写的");
    await shot(page, "history");
    await page.locator('[data-test="note-version-restore"]').click();
    await expect(page.locator(".notes__panes [data-test='note-preview']")).toContainText("很久以前写的");
    await noSideScroll(page);

    if (name === "phone") await page.locator(".notes__tabs-close").click();
    await page.locator('[data-test="note-delete"]').click();
    await page.locator('[data-test="note-trash"]').click();
    await expect(page.locator('[data-test="trash-item"]')).toContainText("导数");
    await page.locator('[data-test="trash-purge"]').click();
    await shot(page, "trash");
    await page.getByRole("button", { name: "取消" }).click();
    await page.locator('[data-test="trash-restore"]').click();
    await expect(page.locator('[data-test="trash-item"]')).toHaveCount(0);
    await noSideScroll(page);
    await page.locator('[data-test="trash-back"]').click();
    await expect(page.locator('[data-test="note-item"]')).toHaveCount(6);
  });

  test(`会了才省（${name}）`, async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize(viewport);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await installApiMocks(page);
    const drill = (done: number) => ({ skill: "substitute", label: "代入求值", done, need: 2 });
    const answers: Record<number, string> = { 1: "y=x^2+1", 2: "y=5", 4: "z=6" };
    await page.route(/\/api\/v1\/solve\/(spaces\/[^/]+\/generate|attempts\/.*)$/, async (route) => {
      const path = new URL(route.request().url()).pathname;
      const sent = (route.request().postDataJSON() ?? {}) as Record<string, number | string>;
      const reply = (data: unknown) =>
        route.fulfill({ contentType: "application/json", body: JSON.stringify({ code: 0, msg: "ok", data }) });
      if (path.endsWith("/generate")) {
        return reply({
          problem_id: "g1", title: "求函数值", statement_md: "已知 $y=x^2+1$，$x=2$。", opening_md: "先列式。", quota: null,
          steps: [
            { ordinal: 1, kind: "key", step_md: "列式 $y=x^2+1$" },
            { ordinal: 2, kind: "routine", step_md: "", practice: drill(1) },
            { ordinal: 3, kind: "key", step_md: "$z=y+1$" },
            { ordinal: 4, kind: "routine", step_md: "", practice: drill(1) },
          ],
        });
      }
      if (path.endsWith("/continue")) {
        const text = sent.from_ordinal === 1 ? "列式 $y=x^2+1$" : "代入得 $y=5$";
        return route.fulfill({ contentType: "text/event-stream", body: `data: ${JSON.stringify({ type: "delta", text })}\n\ndata: {"type":"done"}\n\n` });
      }
      if (path.endsWith("/steps")) {
        const ordinal = Number(sent.ordinal);
        const practice = ordinal === 2 ? { practice: { ...drill(2), counted: true }, step_md: "代入得 $y=5$" } : {};
        return reply({ ordinal, verdict: "correct", reason: "", feedback_md: "写对了。", ...practice });
      }
      return reply({});
    });

    await signInAsReader(page);
    await page.goto("/app/solve");
    await page.locator('[data-test="solve-generate"]').click();
    await page.locator('[data-test="solve-pick-demo"]').click();
    await expect(page.locator('[data-test="earn-note"]')).toBeVisible();
    await expect(page.locator('[data-test="solve-practice-2"]')).toHaveText(/自己写 · 代入求值 1\/2/);
    await expect(page.locator('[data-test="solve-composer-4"]')).toHaveCount(1);
    // 参考栏不提前给出要自己写的那一步。
    await expect(page.locator('[data-test="solve-refs"]')).toContainText("这一步先自己写");
    await page.locator('[data-test="solve-practice-2"]').scrollIntoViewIfNeeded();
    await shot(page, "earn");

    for (const ordinal of [1, 2]) {
      const box = page.locator(`[data-test="solve-composer-${ordinal}"]`);
      await box.locator('[data-test="solve-latex-input"]').fill(answers[ordinal]!);
      await box.getByRole("button", { name: "提交", exact: true }).click();
      await expect(page.locator(`[data-test="solve-verdict-${ordinal}"]`)).toContainText("正确");
    }
    // 进度只写在这一步的气泡里，不改前一步的。
    await expect(page.locator('[data-test="solve-feedback-2"]')).toContainText("「代入求值」学会了，以后 AI 替你写");
    await expect(page.locator('[data-test="solve-feedback-1"]')).not.toContainText("代入求值");
    await shot(page, "earned");
    // 后面同类的步骤不再要求学生写。
    await expect(page.locator('[data-test="solve-composer-4"]')).toHaveCount(0);
    await expect(page.locator('[data-test="solve-refs"]')).not.toContainText("这一步先自己写");
    await noSideScroll(page);
  });
}
