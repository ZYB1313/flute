import { expect, test } from "@playwright/test";

import { installApiMocks, signInAsReader } from "./v350-helpers";

/** v4.1.0 课程页的讲解动画：读情境时就在下面，自动播放、能翻章，深浅主题都看得清。 */
const head = {
  code: "robot-pid-1-see", title: "云台为什么会抖", hook: "", question: "P 和 D 两项各自让云台怎么动？怎样搭配才能又快又稳？",
  scenario_md: "步兵机器人的云台要转到右侧 **30°** 的目标。", subject: "机器人工程", dimension_label: "计算", difficulty_label: "入门",
  minutes: 20, tags: [], knowledge: [{ name: "比例控制", brief: "" }], step_count: 4, source: null, active: null,
  last_completed: null, completed_count: 0, related: [], copyright_contact: "",
};

for (const [name, viewport] of Object.entries({ desktop: { width: 1440, height: 900 }, phone: { width: 390, height: 844 } })) {
  test(`讲解动画（${name}）`, async ({ page }) => {
    test.setTimeout(80_000);
    await page.setViewportSize(viewport);
    await installApiMocks(page);
    await page.route("**/api/v1/pbl/micros/robot-pid-1-see", (r) =>
      r.fulfill({ contentType: "application/json", body: JSON.stringify({ code: 0, msg: "ok", data: head }) }));
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await signInAsReader(page);
    await page.goto("/app/project/m/robot-pid-1-see");
    const film = page.locator('[data-test="pbl-film"]');
    await film.scrollIntoViewIfNeeded();
    await expect(page.locator('[data-test="pbl-film-play"]')).toHaveText("暂停");
    await page.waitForTimeout(3500);
    for (const theme of ["light", "dark"]) {
      await page.evaluate((t) => document.documentElement.setAttribute("data-theme", t), theme);
      for (const k of [1, 2, 4]) {
        await page.locator('[data-test="pbl-film-chapter"]').nth(k).click();
        await page.waitForTimeout(2600);
        await film.screenshot({ path: `../screenshots/v410-film-${theme}-${k + 1}-${name}.png` });
      }
    }
    await expect(page.locator('[data-test="pbl-film-say"]')).toContainText("先 P 后 D");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    expect(errors).toEqual([]);
  });
}
