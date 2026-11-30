import { expect, test, type Page } from "@playwright/test";

import { installApiMocks } from "./mocks";

/**
 * End-to-end flows for the two things this batch delivered: the sign-in
 * navigation fix and the admin console.
 *
 * The headline test is `登录`. The bug it locks down — "click 登录 and nothing
 * happens until I manually reload" — was a router-guard/computed-reactivity
 * defect that no component-level test could catch, because the component did
 * everything right and the failure lived in the interaction between the store's
 * `isSignedIn` computed and the navigation guard. Only a real browser driving
 * the real router reproduces it, which is exactly why it belongs here and not in
 * the vitest suite.
 *
 * These run against the dev server with `/api/**` intercepted (see `mocks.ts`),
 * so they exercise the real Vue app without needing a backend or a mail server.
 */

/** Sign in through the UI as the reader, using the dev-echoed code. */
async function signInAsReader(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByPlaceholder("you@example.com").fill("reader@example.com");
  await page.getByRole("button", { name: "获取验证码" }).click();
  // Dev mail mode echoes the code and the view auto-fills it; assert it landed.
  await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
  await page.getByRole("button", { name: "登录" }).click();
}

test.describe("reader sign-in (the reload bug)", () => {
  test.beforeEach(async ({ page }) => {
    await installApiMocks(page);
  });

  test("lands on the library WITHOUT a manual reload", async ({ page }) => {
    await signInAsReader(page);

    // The bug: after a successful login the app stayed on /login until a reload.
    // A correct fix navigates on its own. `waitForURL` would hang and fail the
    // test if the guard bounced us back — which is the regression we care about.
    // 30s：慢机上 dev server 冷启动按需编译 reader 依赖链可能超过 10s，
    // 门禁语义不变（守卫回弹仍会立刻失败）。
    await page.waitForURL("**/app", { timeout: 30_000 });
    await expect(page).toHaveURL(/\/app$/);

    // And the authenticated reader UI actually rendered, not just the URL.
    await expect(page.getByRole("heading", { name: "知识库" })).toBeVisible({ timeout: 30_000 });
    await expect(
      page.locator(".home__grid .space-card__name", { hasText: "演示知识库" }),
    ).toBeVisible({ timeout: 30_000 });
  });

  test("stays signed in across a reload once authenticated", async ({ page }) => {
    await signInAsReader(page);
    await page.waitForURL("**/app", { timeout: 30_000 });

    // A reload rebuilds the store from the stored token; boot() confirms it via
    // /auth/me. The user must remain in the reader, not bounce to /login.
    await page.reload();
    await expect(page).toHaveURL(/\/app$/);
    await expect(page.getByRole("heading", { name: "知识库" })).toBeVisible({ timeout: 30_000 });
  });

  test("honours the redirect query after sign-in", async ({ page }) => {
    // Deep link while signed out → guard bounces to login with a redirect.
    await page.goto("/tags?redirect=%2Ftags");
    await page.getByPlaceholder("you@example.com").fill("reader@example.com");
    await page.getByRole("button", { name: "获取验证码" }).click();
    await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
    await page.getByRole("button", { name: "登录" }).click();

    await page.waitForURL("**/tags", { timeout: 30_000 });
    await expect(page).toHaveURL(/\/tags$/);
  });

  test("surfaces an error and stays put on a wrong code", async ({ page }) => {
    await page.goto("/login");
    await page.getByPlaceholder("you@example.com").fill("reader@example.com");
    // Overwrite the auto-filled dev code with a wrong one.
    const codeInput = page.getByPlaceholder("6 位数字");
    await codeInput.fill("000000");
    await page.getByRole("button", { name: "登录" }).click();

    // Must NOT navigate; must show the backend's message. Scoped to the inline
    // alert: naive-ui also fires a toast with the same text, and getByText would
    // match both.
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.locator(".login__error")).toHaveText("验证码错误或已过期");
  });
});

test.describe("login page — notice board & buyer code lookup", () => {
  test.beforeEach(async ({ page }) => {
    await installApiMocks(page);
  });

  test("renders the operator's notice board and afdian entry point", async ({ page }) => {
    await page.goto("/login");

    await expect(page.getByText("购买说明")).toBeVisible();
    await expect(page.getByText("在爱发电下单后可凭邮箱查询激活码。")).toBeVisible();
    const buy = page.getByRole("link", { name: /前往爱发电赞助激活码/ });
    await expect(buy).toBeVisible();
    await expect(buy).toHaveAttribute("href", "https://afdian.com/a/example");
  });

  test("a buyer retrieves their code by email", async ({ page }) => {
    await page.goto("/login");
    // 1.1 起查找面板默认收起，先展开再填邮箱。
    await page.getByRole("button", { name: /点此查询激活码/ }).click();
    await expect(page.getByPlaceholder("赞助时填写的邮箱")).toBeVisible();

    await page.getByPlaceholder("赞助时填写的邮箱").fill("buyer@example.com");
    // `exact`: the collapse toggle also contains "查询" ("点此查询激活码"), and a
    // substring match would hit both.
    await page.getByRole("button", { name: "查询", exact: true }).click();

    await expect(page.getByText("KB-TEST-CODE-0001")).toBeVisible();
  });

  test("an unknown email yields the same non-committal empty state", async ({ page }) => {
    await page.goto("/login");
    await page.getByRole("button", { name: /点此查询激活码/ }).click();
    await expect(page.getByPlaceholder("赞助时填写的邮箱")).toBeVisible();

    await page.getByPlaceholder("赞助时填写的邮箱").fill("nobody@example.com");
    // `exact`: the collapse toggle also contains "查询" ("点此查询激活码"), and a
    // substring match would hit both.
    await page.getByRole("button", { name: "查询", exact: true }).click();

    // Deliberately indistinguishable from "no such address" — no leak of which
    // emails have purchased.
    await expect(page.getByText(/未找到该邮箱对应的激活码/)).toBeVisible();
  });

  test("the retry button re-queries without a page reload", async ({ page }) => {
    await page.goto("/login");
    // 1.1 起查找面板默认收起，先展开。
    await page.getByRole("button", { name: /点此查询激活码/ }).click();
    await page.getByPlaceholder("赞助时填写的邮箱").fill("nobody@example.com");
    await page.getByRole("button", { name: "查询", exact: true }).click();
    await expect(page.getByText(/未找到该邮箱对应的激活码/)).toBeVisible();

    // "刷新重试" must re-run the lookup in place. A full page reload would also
    // clear the entered email, which is exactly what the buyer does not want.
    await page.getByRole("button", { name: "刷新重试" }).click();
    await expect(page.getByPlaceholder("赞助时填写的邮箱")).toHaveValue("nobody@example.com");
  });
});

test.describe("admin console", () => {
  test.beforeEach(async ({ page }) => {
    await installApiMocks(page);
  });

  test("requires sign-in and redirects to the console login", async ({ page }) => {
    await page.goto("/admin/config");
    await page.waitForURL("**/admin/login**", { timeout: 10_000 });
    await expect(page.getByRole("heading", { name: "管理后台" })).toBeVisible();
    // The redirect target is preserved so sign-in lands back on config. Read it
    // back through the URL object rather than matching a hand-encoded string:
    // vue-router leaves `/` unescaped in the query, so `%2Fadmin%2Fconfig` would
    // never appear literally.
    const redirect = new URL(page.url()).searchParams.get("redirect");
    expect(redirect).toBe("/admin/config");
  });

  test("a reader token does NOT grant console access", async ({ page }) => {
    // Sign in as the reader first.
    await signInAsReader(page);
    await page.waitForURL("**/app", { timeout: 30_000 });

    // Now try to reach the console. The admin guard boots its OWN store, finds no
    // admin token, and bounces to the admin login — never to the reader login.
    await page.goto("/admin/config");
    await page.waitForURL("**/admin/login**", { timeout: 10_000 });
    await expect(page.getByRole("heading", { name: "管理后台" })).toBeVisible();
  });

  test("operator signs in and lands on the config page without reload", async ({ page }) => {
    await page.goto("/admin/login");
    await page.getByPlaceholder("admin@example.com").fill("admin@example.com");
    await page.getByPlaceholder("管理员密码").fill("admin-secret");
    await page.getByRole("button", { name: "登录" }).click();

    await page.waitForURL("**/admin/config", { timeout: 10_000 });
    await expect(page.getByRole("heading", { name: "站点配置" })).toBeVisible();
    // The schema-driven form rendered real fields from the fetched config. Scoped
    // to the card title's inner text node: naive-ui renders a card title as TWO
    // elements with role=heading (`.n-card-header` wrapping `.n-card-header__main`),
    // so even an exact heading-role match is ambiguous. `getByText(..., {exact})`
    // targets the leaf, which is unique.
    // 标题自 P1-2 起带「（暂不启用）」后缀（渠道已由虎皮椒替代，配置保留可查）。
    // 用前缀匹配而不是 exact：后缀是运营说明，可能再调整，
    // 而这条用例要证明的是「schema 驱动的表单真的渲染出了配置分组」。
    await expect(page.getByText(/^爱发电赞助/).first()).toBeVisible();
  });

  test("a wrong admin password shows an error and stays on the login", async ({ page }) => {
    await page.goto("/admin/login");
    await page.getByPlaceholder("admin@example.com").fill("admin@example.com");
    await page.getByPlaceholder("管理员密码").fill("wrong-password");
    await page.getByRole("button", { name: "登录" }).click();

    await expect(page).toHaveURL(/\/admin\/login$/);
    // Scoped to the inline alert; a naive-ui toast carries the same text.
    await expect(page.locator(".alogin__error")).toHaveText("邮箱或密码错误");
  });

  test("operator reaches the orders console and sees a parked order", async ({ page }) => {
    // Sign in, then navigate via the sidebar (exercising the menu → route wiring).
    await page.goto("/admin/login");
    await page.getByPlaceholder("admin@example.com").fill("admin@example.com");
    await page.getByPlaceholder("管理员密码").fill("admin-secret");
    await page.getByRole("button", { name: "登录" }).click();
    await page.waitForURL("**/admin/config");

    await page.getByRole("menuitem", { name: "爱发电订单" }).click();
    await page.waitForURL("**/admin/orders", { timeout: 10_000 });

    await expect(page.getByRole("heading", { name: "爱发电订单" })).toBeVisible();
    await expect(page.getByText("AFD-2026-0001")).toBeVisible();
    await expect(page.getByText("待绑定邮箱")).toBeVisible();
  });

  test("signing out of the console does not disturb a reader session", async ({ page }) => {
    // Establish BOTH sessions: reader first, then operator.
    await signInAsReader(page);
    await page.waitForURL("**/app", { timeout: 30_000 });

    await page.goto("/admin/login");
    await page.getByPlaceholder("admin@example.com").fill("admin@example.com");
    await page.getByPlaceholder("管理员密码").fill("admin-secret");
    await page.getByRole("button", { name: "登录" }).click();
    await page.waitForURL("**/admin/config");

    await page.getByRole("button", { name: "退出" }).click();
    await page.waitForURL("**/admin/login**", { timeout: 10_000 });

    // The reader session must survive: navigating back to the reader app should
    // still be authenticated, NOT bounced to the reader login. This is the
    // cross-session independence the split token storage exists to guarantee.
    await page.goto("/app");
    await expect(page).toHaveURL(/\/app$/);
    await expect(page.getByRole("heading", { name: "知识库" })).toBeVisible();
  });
});
