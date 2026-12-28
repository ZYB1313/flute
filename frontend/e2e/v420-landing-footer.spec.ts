/**
 * v4.2.0 官网宣传页页脚：后台设置的联系方式与二维码生效；接口不通时保留页面自带内容。
 */
import { expect, test } from "@playwright/test";

const footer = {
  title: "找到我们",
  items: [
    { label: "邮箱：", value: "hi@example.com", url: "mailto:hi@example.com" },
    { label: "官网", value: "flutekb.cn", url: "https://www.flutekb.cn" },
    { label: "坏链接", value: "点我", url: "javascript:alert(1)" },
  ],
  qr_url: "/api/v1/site/landing-qr?v=7",
};

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("kbsite.deviceHint.v1", "1"));
  await page.route("**/home/vendor/**", (r) => r.abort());
});

test("后台设置的页脚覆盖默认内容", async ({ page }) => {
  await page.route("**/api/v1/site/config", (r) =>
    r.fulfill({ json: { code: 0, msg: "ok", data: { landing_footer: footer } } }),
  );
  await page.goto("/home/index.html", { waitUntil: "domcontentloaded" });
  await expect(page.locator("#foot-title")).toHaveText("找到我们");
  const rows = page.locator("#foot-list > div");
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(0)).toHaveText("邮箱：hi@example.com");
  await expect(rows.nth(1)).toHaveText("官网 flutekb.cn");
  await expect(rows.nth(0).locator("a")).toHaveAttribute("href", "mailto:hi@example.com");
  await expect(rows.nth(1).locator("a")).toHaveAttribute("target", "_blank");
  // 不安全的链接只当文字显示。
  await expect(rows.nth(2).locator("a")).toHaveCount(0);
  await expect(page.locator("#foot-qr")).toHaveAttribute("src", footer.qr_url);
});

test("接口不通：保留页面自带的联系方式与二维码", async ({ page }) => {
  await page.route("**/api/v1/site/config", (r) => r.fulfill({ status: 502, body: "" }));
  await page.goto("/home/index.html", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  await expect(page.locator("#foot-title")).toHaveText("联系我们");
  await expect(page.locator("#foot-list > div")).toHaveCount(4);
  await expect(page.locator("#foot-list")).toContainText("QQ 群：1135980031");
  expect(await page.locator("#foot-qr").getAttribute("src")).toMatch(/^data:image\/jpeg;base64,/);
});

test("默认配置渲染出的页脚与静态内容一字不差", async ({ page }) => {
  const defaults = {
    title: "联系我们",
    items: [
      { label: "Flute 社区", value: "QQ 群：1135980031", url: "" },
      { label: "邮箱：", value: "flute1266@qq.com", url: "" },
      { label: "B站：", value: "KarlinKerman", url: "" },
      { label: "抖音：", value: "Karlin_K", url: "" },
    ],
    qr_url: "",
  };
  await page.route("**/api/v1/site/config", (r) => r.fulfill({ status: 502, body: "" }));
  await page.goto("/home/index.html", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(300);
  const before = await page.locator("#foot-list").innerText();
  await page.unroute("**/api/v1/site/config");
  await page.route("**/api/v1/site/config", (r) =>
    r.fulfill({ json: { code: 0, msg: "ok", data: { landing_footer: defaults } } }),
  );
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  expect(await page.locator("#foot-list").innerText()).toBe(before);
  expect(await page.locator("#foot-qr").getAttribute("src")).toMatch(/^data:image\/jpeg;base64,/);
});
