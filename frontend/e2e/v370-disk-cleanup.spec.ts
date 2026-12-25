import { expect, test } from "@playwright/test";

import { installApiMocks } from "./mocks";

/** 后台一键清理：先检查、看清单，确认后才清。 */
const GB = 1024 ** 3;

for (const [name, viewport] of Object.entries({ desktop: { width: 1440, height: 900 }, phone: { width: 390, height: 844 } })) {
  test(`一键清理（${name}）`, async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize(viewport);
    await installApiMocks(page);
    const sent: Record<string, unknown>[] = [];
    let polls = 0;
    const reply = (data: unknown) => ({ contentType: "application/json", body: JSON.stringify({ code: 0, msg: "ok", data }) });
    const result = (action: string) => ({
      id: "p1", action, state: "done", at: 1_790_000_000,
      before: { used: 30 * GB, total: 40 * GB }, after: { used: (action === "clean" ? 12 : 30) * GB, total: 40 * GB },
      items: [
        { key: "backups", state: "ok", bytes: 7.2 * GB, note: "每类保留最新的：数据库和附件各 3 份，配置 10 份" },
        { key: "cache", state: "ok", bytes: 10.5 * GB, note: "最多能清出这么多，不影响正在运行的网站" },
        { key: "images", state: "ok", bytes: 0, note: "2 个没有名字、也没在用的旧镜像" },
        { key: "logs", state: "ok", bytes: 0, note: "系统日志留最近 200 MB" },
      ],
      files: [{ name: "db_20261201.dump", bytes: 0.1 * GB }, { name: "files_20261201.tar.gz", bytes: 0.7 * GB }],
      checks: action === "clean" ? ["database", "certificate", "site"].map((key) => ({ key, ok: true })) : [],
    });
    await page.route("**/api/v1/admin/system/status", (route) =>
      route.fulfill(reply({
        disk: { total_bytes: 40 * GB, used_bytes: 30 * GB, free_bytes: 10 * GB, used_percent: 75, watermarks: [] },
        memory: { total_mb: 2000, available_mb: 700, watermarks: [] },
        ai: { global_valve: 1, in_flight: 0, queue_length: 0, degraded: false, breaker_open_count: 0, alerts: [], enabled_channels: 1, requests_ok: 0, requests_429: 0, requests_fail: 0, requests_queued: 0, rate_429_percent: 0, p95_first_token_ms: null },
      })),
    );
    await page.route("**/api/v1/admin/system/cleanup", async (route) => {
      const last = sent.at(-1)?.action as string | undefined;
      if (route.request().method() === "POST") {
        sent.push(route.request().postDataJSON() as Record<string, unknown>);
        polls = 0;
        return route.fulfill(reply({ online: true, busy: true, pending: sent.at(-1)!.action, result: null }));
      }
      const waiting = last !== undefined && polls++ < 1;
      return route.fulfill(reply({ online: true, busy: waiting, pending: waiting ? last : null, result: !last || waiting ? null : result(last) }));
    });

    await page.goto("/admin/login");
    await page.getByPlaceholder("admin@example.com").fill("admin@example.com");
    await page.getByPlaceholder("管理员密码").fill("admin-secret");
    await page.getByRole("button", { name: "登录" }).click();
    await page.waitForURL("**/admin/config", { timeout: 60_000 });
    await page.goto("/admin/system");

    const card = page.locator('[data-test="disk-cleanup"]');
    await card.locator('[data-test="cleanup-start"]').click();
    await expect(card).toContainText("最多可以释放 17.7 GB", { timeout: 15_000 });
    expect(sent).toHaveLength(1);
    await card.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `../screenshots/v370-cleanup-${name}.png` });
    await card.locator('[data-test="cleanup-confirm"]').click();
    await expect(card).toContainText("清理完成，释放 18.0 GB", { timeout: 15_000 });
    await expect(card.locator('[data-test="cleanup-checks"]')).toContainText("数据库正常");
    expect(sent[1]).toEqual({ action: "clean", preview_id: "p1" });
  });
}
