import { readFile } from "node:fs/promises";

import { expect, test, type Page, type Route } from "@playwright/test";

import { READER_USER, installApiMocks } from "./mocks";

test.describe.configure({ timeout: 120_000 });

function ok(data: unknown, status = 200) {
  return {
    status,
    contentType: "application/json",
    body: JSON.stringify({ code: 0, msg: "ok", data }),
  };
}

interface Workspace {
  projects: any[];
  revision: number;
  updated_at: string | null;
}

interface SyncHarness {
  state: Workspace;
  puts: Array<{ projects: any[]; revision: number }>;
}

function sampleProject(id: string, title: string) {
  return {
    id,
    title,
    source: "课程设计",
    blockers: [
      {
        id: `${id}-b`,
        title: "输出纹波压不下来",
        source: "电源实验",
        status: "asking",
        work: "增大电容后纹波仍偏大",
        nextStep: "检查电感饱和电流",
        refs: ["纹波 · 电力电子"],
        createdAt: "2026-12-20T00:00:00Z",
      },
    ],
    ideas: [],
    log: [],
    createdAt: "2026-12-20T00:00:00Z",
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

async function wireSync(page: Page, initial: Workspace): Promise<SyncHarness> {
  const harness: SyncHarness = { state: initial, puts: [] };
  await page.route("**/api/v1/projects/workspace", async (route: Route) => {
    const request = route.request();
    if (request.method() === "GET") {
      await route.fulfill(ok(harness.state));
      return;
    }
    if (request.method() === "PUT") {
      const body = request.postDataJSON() as { projects: any[]; revision: number };
      harness.puts.push(body);
      harness.state = {
        projects: body.projects,
        revision: harness.state.revision + 1,
        updated_at: "2026-12-20T12:00:00Z",
      };
      await route.fulfill(ok(harness.state));
      return;
    }
    await route.fallback();
  });
  return harness;
}

async function wireCoach(page: Page, text: string): Promise<Array<Record<string, any>>> {
  const requests: Array<Record<string, any>> = [];
  await page.route("**/api/v1/projects/coach", async (route: Route) => {
    requests.push(route.request().postDataJSON() as Record<string, any>);
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body:
        `data: ${JSON.stringify({ type: "delta", text })}\n\n` +
        `data: ${JSON.stringify({ type: "done" })}\n\n`,
    });
  });
  return requests;
}

async function noHorizontalOverflow(page: Page): Promise<void> {
  await expect
    .poll(() =>
      page.evaluate(
        () =>
          Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) -
          window.innerWidth,
      ),
    )
    .toBeLessThanOrEqual(1);
}

test("v2.5.0 项目本同步到账号、卡点问答可收成想法卡、导出含演算与想法", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 960 });
  await signInReader(page);
  const sync = await wireSync(page, { projects: [], revision: 0, updated_at: null });
  const coachText = "先分清低频纹波和开关尖峰，再检查电感的饱和电流是否足够。";
  const coachRequests = await wireCoach(page, coachText);

  await page.goto("/app/project/workbench");
  await expect(page.locator('[data-test="project-create-empty"]')).toBeVisible();

  await page.locator('[data-test="project-create-empty"]').click();
  await page.locator('[data-test="project-title-input"]').fill("电赛电源设计");
  await page.locator('[data-test="project-create-submit"]').click();
  await page.locator('[data-test="project-add-blocker"]').click();
  await page.locator('[data-test="blocker-title-input"]').fill("输出纹波压不下来");
  await page.locator('[data-test="blocker-create-submit"]').click();
  await expect(page.locator(".project-card").first()).toBeVisible();
  await expect(page.locator(".project__sync-state")).toContainText("已同步到账号");

  await page.locator('[data-test="coach-input"]').fill("我卡在纹波这一步，下一步该检查什么？");
  await page.locator('[data-test="coach-send"]').click();
  await expect(page.locator(".coach__msg--assistant")).toContainText(coachText);
  expect(coachRequests[0]?.blocker.title).toBe("输出纹波压不下来");
  expect(coachRequests[0]?.blocker.work).toBe("");
  expect(coachRequests[0]?.project_title).toBe("电赛电源设计");
  expect(coachRequests[0]?.messages.at(-1)).toMatchObject({
    role: "user",
    content: "我卡在纹波这一步，下一步该检查什么？",
  });

  await page.locator('[data-test="coach-save-idea-1"]').click();
  const ideaCard = page.locator(".project-card--idea");
  await expect(ideaCard).toContainText(coachText);
  await expect(ideaCard).toContainText("AI 想法");
  await expect(ideaCard.locator("button", { hasText: "设为下一步" })).toBeVisible();

  await expect
    .poll(() => sync.state.projects[0]?.ideas.length ?? 0, { timeout: 8000 })
    .toBe(1);
  await expect(page.locator(".project__sync-state")).toContainText("已同步到账号");
  expect(sync.puts.at(-1)?.projects[0]?.ideas[0]?.content).toContain("低频纹波");
  expect(sync.puts.at(-1)?.revision).toBe(0);
  expect(sync.state.revision).toBe(1);

  const downloadPromise = page.waitForEvent("download");
  await page.locator('[data-test="project-export"]').click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/^flute-project-book-\d{8}\.json$/);
  const path = await download.path();
  expect(path).not.toBeNull();
  const backup = JSON.parse(await readFile(path!, "utf8"));
  expect(backup.format).toBe("flute.project-book");
  expect(backup.version).toBe(1);
  expect(backup.projects[0].blockers[0].title).toBe("输出纹波压不下来");
  expect(backup.projects[0].ideas[0].content).toBe(coachText);
  await expect(page.locator(".project__sync-message")).toContainText("已导出 1 个项目");

  await page.reload();
  await expect(page.locator(".project__book-name")).toContainText("电赛电源设计");
  await expect(page.locator(".project-card--idea")).toContainText("低频纹波");
  await page.screenshot({ path: "../screenshots/v250-project-coach.png" });
  await noHorizontalOverflow(page);
});

test("v2.5.0 云端与本机冲突时不静默覆盖，并可在平板宽度选择云端版本", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await signInReader(page);
  const sync = await wireSync(page, {
    projects: [sampleProject("remote-book", "平板上的云端项目")],
    revision: 4,
    updated_at: "2026-12-20T12:00:00Z",
  });
  const local = sampleProject("local-book", "本机离线修改");
  local.blockers[0]!.work = "本机离线写下的草稿";
  await page.evaluate(
    ({ project, owner }) => {
      localStorage.setItem("kbsite.projects", JSON.stringify([project]));
      localStorage.setItem("kbsite.projects.owner", owner);
    },
    { project: local, owner: READER_USER.id },
  );
  await page.goto("/app/project/workbench");

  const conflict = page.locator('[data-test="project-sync-conflict"]');
  await expect(conflict).toBeVisible();
  await expect(conflict).toContainText("不会自动覆盖");
  await expect(page.locator(".project__book-name")).toContainText("本机离线修改");
  expect(sync.puts).toHaveLength(0);
  await page.screenshot({ path: "../screenshots/v250-project-conflict.png" });

  await page.locator('[data-test="project-conflict-cloud"]').click();
  await expect(conflict).toBeHidden();
  await expect(page.locator(".project__book-name")).toContainText("平板上的云端项目");
  await expect(page.locator(".project__sync-state")).toContainText("已同步到账号");
  await noHorizontalOverflow(page);
});
