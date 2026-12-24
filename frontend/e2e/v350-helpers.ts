import { expect, type Page } from "@playwright/test";

import { installApiMocks as installBaseMocks } from "./mocks";

const WRONG = "y=\\frac{x+1}{2x+3}";
const INTEGRAL = "\\int_{0}^{1}x\\sqrt{1-x^{2}}\\,\\mathrm{d}x";
const SUBSTITUTED = "-\\frac{1}{2}\\int_{1}^{0}\\sqrt{u}\\,\\mathrm{d}u";
const SWAPPED = "\\frac{1}{2}\\int_{0}^{1}\\sqrt{u}\\,\\mathrm{d}u";

export interface SentBodies {
  step3: string[];
  moves: { text: string; base_latex: string }[];
  inks: string[];
}

/** 在通用替身之上补大题/改错接口，并记录关键请求体。 */
export async function installApiMocks(page: Page, wrong = WRONG): Promise<SentBodies> {
  await installBaseMocks(page);
  const sent: SentBodies = { step3: [], moves: [], inks: [] };
  const item = {
    id: "e1",
    problem_id: "p1",
    problem_title: "化简函数",
    statement_md: "已知 $y=\\frac{x^2-1}{(2x+3)(x+1)}$，化简。",
    steps: [
      { ordinal: 1, latex: "x^2-1=(x-1)(x+1)", lead_md: "先把分子因式分解。" },
      { ordinal: 2, latex: wrong, lead_md: "约去公因式。" },
    ],
    stage: "none",
    created_at: null,
  };
  const move = (latex: string) => ({
    kind: "move",
    latex,
    check: "verified",
    question: "",
    options: [],
  });
  await page.route("**/api/v1/solve/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace(/^\/api\/v1\/solve/, "");
    const body = (req.postDataJSON() ?? {}) as Record<string, unknown>;
    const reply = (data: unknown) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ code: 0, msg: "ok", data }),
      });
    if (path === "/trial-quota") {
      return reply({ trial: false, limit: 5, practice_used: 0, correction_used: 0, pricing: { practice: 170, correction: 130, ink: 45 } });
    }
    if (path === "/recent") return reply({ problems: [], attempts: [], error_items: [] });
    if (path.endsWith("/error-items")) return reply({ items: [item] });
    if (path.endsWith("/problems")) return reply({ problems: [] });
    if (path.endsWith("/step1")) {
      return reply({ accepted: body.first_error_idx === 1, is_error: false });
    }
    if (path.endsWith("/step3")) {
      sent.step3.push(String(body.corrected_latex));
      return reply({ verdict: "correct", reason: "" });
    }
    if (path.endsWith("/generate")) {
      return reply({
        problem_id: "g1",
        title: "求定积分",
        statement_md: `计算 $${INTEGRAL}$。`,
        opening_md: "被积函数里有根号，想想怎样去掉它。",
        steps: [{ ordinal: 1, kind: "key", step_md: "换元" }],
        quota: null,
      });
    }
    if (path.endsWith("/attempts")) return reply({ attempt_id: "a1", resumed: false });
    if (path === "/ink") {
      const quote = { enabled: true, price: 45, balance: 455, trial_left: 2 };
      if (req.method() === "GET") return reply({ ...quote, balance: 500, trial_left: 3 });
      sent.inks.push(String(body.image));
      return reply({ latex: "x+7", confidence: 0.9, doubtful: false, charged: 45, quote });
    }
    if (path.endsWith("/move")) {
      const said = String(body.text);
      sent.moves.push({ text: said, base_latex: String(body.base_latex) });
      if (said === "求积分") {
        return reply({
          kind: "ask",
          latex: "",
          check: "none",
          question: "用什么方法去掉根号？",
          options: ["令 u=1-x^2", "令 x=sin t"],
        });
      }
      return reply(move(said.startsWith("令") ? SUBSTITUTED : SWAPPED));
    }
    return route.fulfill({
      status: 404,
      contentType: "application/json",
      body: JSON.stringify({ code: 40400, msg: `未预期 ${path}` }),
    });
  });
  return sent;
}

/** 走真实登录页进入学生端。 */
export async function signInAsReader(page: Page): Promise<void> {
  await page.goto("/login");
  // Vite 冷启动优化依赖时会整页刷新、冲掉刚填的表单，所以整段登录可重试。
  await expect(async () => {
    if (await page.locator(".app-header").isVisible()) return;
    await page.getByPlaceholder("you@example.com").fill("reader@example.com", { timeout: 5_000 });
    await page.getByRole("button", { name: "获取验证码" }).click({ timeout: 5_000 });
    await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
    await page.getByRole("button", { name: "登录" }).click({ timeout: 5_000 });
    await expect(page.locator(".app-header")).toBeVisible({ timeout: 10_000 });
  }).toPass({ timeout: 40_000 });
  const skip = page.locator('[data-test="nickname-skip"]');
  if (await skip.isVisible().catch(() => false)) await skip.click();
}
