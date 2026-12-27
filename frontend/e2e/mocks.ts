import type { Page, Route } from "@playwright/test";

/**
 * Canned API layer for the end-to-end tests.
 *
 * One `page.route("**\/api/v1/**")` dispatcher rather than a dozen individual
 * routes: the app's whole backend surface funnels through the axios instances at
 * `/api/v1`, so a single matcher that switches on method + path is easier to
 * keep in step with the router than scattered globs, and it fails loudly (an
 * unmatched call becomes a 404 the test can see) if the app hits an endpoint
 * nobody stubbed.
 *
 * Every response is wrapped in the backend's `{code, msg, data}` envelope
 * exactly as `schemas/common.py::ok` does, because the axios interceptor unwraps
 * `data` and throws on a non-zero `code` — a bare object here would not survive
 * the real client.
 */

/** The reader's signed-in projection (user audience, active licence). */
export const READER_USER = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "reader@example.com",
  role: "user",
  license_status: "active",
  license_expire_at: "2099-01-01T00:00:00Z",
};

/** The operator's projection (admin audience). */
export const ADMIN_USER = {
  id: "22222222-2222-2222-2222-222222222222",
  email: "admin@example.com",
  role: "admin",
  license_status: "none",
  license_expire_at: null,
};

/** A token pair shaped exactly like `TokenPair` in `api/types.ts`. */
function pair(user: typeof READER_USER): Record<string, unknown> {
  return {
    access_token: `access-${user.role}`,
    refresh_token: `refresh-${user.role}`,
    token_type: "bearer",
    expires_in: 900,
    user,
  };
}

/** The public site config the login page renders, with a notice board ON. */
export const SITE_CONFIG = {
  site_name: "测试知识库",
  site_logo_url: "",
  registration_enabled: true,
  notice_board: {
    enabled: true,
    title: "购买说明",
    body: "在爱发电下单后可凭邮箱查询激活码。",
    link_url: "https://afdian.com/a/example",
    link_text: "前往爱发电",
  },
  afdian_enabled: true,
  // P1-2 起入口由第二个开关单独控制（默认关闭）。
  // 这组用例测的就是「入口可见时」的行为，所以必须显式打开 ——
  // 只设 afdian_enabled 会让入口不渲染，用例失败但与产品无关。
  afdian_entry_visible: true,
  afdian_home_url: "https://afdian.com/a/example",
  // 收款码渠道关闭：这组用例固定走爱发电入口。
  manual_pay_enabled: false,
};

/** One library, so the home page renders a card rather than an empty state. */
const SPACES = [
  {
    id: "33333333-3333-3333-3333-333333333333",
    slug: "demo",
    name: "演示知识库",
    description: "端到端测试用的示例库",
    visibility: "licensed",
    node_count: 12,
  },
];

/** 移动端门禁用的一篇文档：含公式、折叠框与多段正文，够触发 TOC 与长按收藏。 */
export const DOC_ID = "55555555-5555-5555-5555-555555555555";

const DOC_BODY = [
  "# 极限",
  "",
  "## 定义",
  "",
  "数列极限描述的是当项数无限增大时数列的趋近行为，这是微积分的起点。",
  "",
  "设 $\\frac{1}{n}$ 随 $n$ 增大而趋于零，我们说该数列收敛于零。",
  "",
  "> [!hint]- 提示",
  "> 判断收敛先看单调有界。",
  "",
  "> [!answer]- 答案",
  "> 收敛数列必有界，反之不成立。",
  "",
  "## 性质",
  "",
  "收敛数列必有界，但有界数列未必收敛，这一点常被误解。",
  "",
  "## 例题",
  "",
  "求 $\\lim_{n \\to \\infty} \\frac{n+1}{n}$ 的值，并说明理由。",
  "",
].join("\n");

const DOC_NODES = [
  {
    id: DOC_ID,
    space_id: SPACES[0].id,
    parent_id: null,
    path: "第一章/极限.md",
    title: "极限",
    kind: "md",
    published_status: "published",
    visible_scope: "all",
    sort_order: 0,
    is_starred: false,
    backlink_count: 0,
    updated_at: "2026-11-01T00:00:00Z",
    properties: {},
  },
  // v1.7 需求6：第二正文章节，供综合测试多选/全选。
  {
    id: "66666666-6666-6666-6666-666666666666",
    space_id: SPACES[0].id,
    parent_id: null,
    path: "第一章/导数.md",
    title: "导数",
    kind: "md",
    published_status: "published",
    visible_scope: "all",
    sort_order: 1,
    is_starred: false,
    backlink_count: 0,
    updated_at: "2026-11-01T00:00:00Z",
    properties: {},
  },
];

const DOC_DETAIL = {
  ...DOC_NODES[0],
  body: DOC_BODY,
  body_sha256: "e2e-doc-sha",
  truncated: false,
  word_count: DOC_BODY.length,
  cross_space_links: [],
};

/** The admin config rows, with one secret already set (masked). */
const ADMIN_CONFIG = {
  items: [
    { key: "site_name", value: "测试知识库", is_secret: false, updated_at: null },
    { key: "afdian_enabled", value: true, is_secret: false, updated_at: null },
    { key: "afdian_token", value: "***set***", is_secret: true, updated_at: null },
    { key: "ai_enabled", value: false, is_secret: false, updated_at: null },
  ],
  notice_board: SITE_CONFIG.notice_board,
};

const ORDERS_PAGE = {
  items: [
    {
      id: "44444444-4444-4444-4444-444444444444",
      out_trade_no: "AFD-2026-0001",
      status: "pending_email",
      buyer_email: null,
      remark: "邮箱没填对",
      total_amount: "29.90",
      show_amount: "29.90",
      plan_id: "p1",
      platform_user_id: "u1",
      paid_at: "2026-10-01T08:00:00Z",
      created_at: "2026-10-01T08:00:05Z",
      code_plaintext: null,
      code_prefix: null,
      code_id: null,
    },
  ],
  meta: { page: 1, size: 20, total: 1, pages: 1 },
};

/** Wrap a payload in the success envelope. */
function ok(data: unknown): { status: number; body: Record<string, unknown> } {
  return { status: 200, body: { code: 0, msg: "ok", data } };
}

/** A business failure envelope, e.g. a rejected admin login. */
function fail(code: number, msg: string, status = 400): { status: number; body: Record<string, unknown> } {
  return { status, body: { code, msg, trace_id: "e2e-trace" } };
}

/**
 * Resolve one request to a canned response.
 *
 * Args:
 *   method: the HTTP verb.
 *   path: the pathname after `/api/v1`, e.g. `/auth/login`.
 *   body: the parsed JSON request body, or null.
 *
 * Returns:
 *   A `{status, body}` pair, or null when no stub matches — the caller then
 *   fulfils with a 404 so an unexpected endpoint is visible as a test failure.
 */
function resolve(
  method: string,
  path: string,
  body: Record<string, unknown> | null,
): { status: number; body: Record<string, unknown> } | null {
  const m = method.toUpperCase();

  // --- public site ------------------------------------------------------
  if (m === "GET" && path === "/site/config") return ok(SITE_CONFIG);
  if (m === "GET" && path === "/site/notice") return ok(SITE_CONFIG.notice_board);
  if (m === "POST" && path === "/site/my-codes") {
    const email = String(body?.email ?? "");
    // Only the exact purchase address has a code; anything else is empty, which
    // is what makes the endpoint non-enumerable in the real backend too.
    const codes =
      email === "buyer@example.com"
        ? [
            {
              out_trade_no: "AFD-2026-0001",
              code: "KB-TEST-CODE-0001",
              status: "issued",
              created_at: "2026-10-01T08:00:05Z",
            },
          ]
        : [];
    return ok({ email, codes });
  }

  // --- reader auth ------------------------------------------------------
  if (m === "POST" && path === "/auth/send-code") {
    return ok({ sent: true, resend_after: 60, dev_code: "123456" });
  }
  if (m === "POST" && path === "/auth/login") {
    // A wrong code is rejected, so the test can assert the error path too.
    // 40112 = CODE_WRONG（真实后端口径）；40115 是「邮箱已注册」，登录页会据此
    // 自动切登录模式，mock 误用会污染错误路径用例（1.2.1 修正）。
    if (String(body?.code ?? "") !== "123456") {
      return fail(40112, "验证码错误或已过期", 401);
    }
    return ok(pair(READER_USER));
  }
  if (m === "GET" && path === "/auth/me") return ok(READER_USER);
  if (m === "POST" && path === "/auth/refresh") return ok(pair(READER_USER));
  if (m === "POST" && path === "/auth/logout") return ok({ revoked: true });

  // --- admin auth -------------------------------------------------------
  if (m === "POST" && path === "/auth/admin/login") {
    if (String(body?.password ?? "") !== "admin-secret") {
      return fail(40114, "邮箱或密码错误", 401);
    }
    return ok(pair(ADMIN_USER));
  }
  if (m === "GET" && path === "/auth/admin/me") return ok(ADMIN_USER);
  if (m === "POST" && path === "/auth/admin/logout") return ok({ revoked: true });

  // --- admin config -----------------------------------------------------
  if (m === "GET" && path === "/admin/config") return ok(ADMIN_CONFIG);
  if (m === "PUT" && path === "/admin/config") {
    const written = Object.keys((body?.values as Record<string, unknown>) ?? {});
    return ok({ written, public: SITE_CONFIG });
  }
  if (m === "GET" && path === "/admin/config/public-preview") return ok(SITE_CONFIG);

  // --- admin afdian -----------------------------------------------------
  if (m === "GET" && path === "/admin/afdian/orders") return ok(ORDERS_PAGE);
  if (m === "GET" && path.startsWith("/admin/afdian/orders/")) {
    return ok({ ...ORDERS_PAGE.items[0], raw_payload: { remark: "邮箱没填对" } });
  }
  if (m === "POST" && path === "/admin/afdian/test-connection") {
    return ok({ ok: true, user_id: "afdian-user-123" });
  }

  // --- reader content ---------------------------------------------------
  if (m === "GET" && path === "/spaces") return ok(SPACES);
  if (m === "GET" && path === "/spaces/demo/tree") {
    return ok({ space: SPACES[0], nodes: DOC_NODES });
  }
  if (m === "GET" && path === "/tags") return ok([]);

  // --- K5 移动端门禁所需的阅读面 ------------------------------------------
  if (m === "GET" && path === `/nodes/${DOC_ID}`) return ok(DOC_DETAIL);
  if (m === "GET" && path === `/nodes/${DOC_ID}/backlinks`) return ok([]);
  if (m === "GET" && path === `/nodes/${DOC_ID}/tags`) return ok(["数学"]);
  if (m === "GET" && path === "/highlights") return ok({ items: [], total: 0 });
  if (m === "GET" && path === "/highlights/spaces/demo/annotation-counts") return ok({});
  if (m === "POST" && path.startsWith("/highlights/spaces/demo/nodes/")) {
    return ok({
      id: "hl-e2e-1",
      node_id: DOC_ID,
      space_id: SPACES[0].id,
      book_slug: "demo",
      book_name: SPACES[0].name,
      chapter_path: "第一章/极限",
      anchor_text: String(body?.anchor_text ?? ""),
      context_before: "",
      context_after: "",
      highlighted_text: String(body?.highlighted_text ?? ""),
      annotation: null,
      color: String(body?.color ?? "yellow"),
      status: "active",
      created_at: new Date().toISOString(),
    });
  }
  if (m === "POST" && path === "/highlights/resolve") return ok({ changed: 0 });
  // v1.7 需求3：批注药丸保存（PATCH 仅 annotation）。
  if (m === "PATCH" && /^\/highlights\/[^/]+$/.test(path)) {
    return ok({
      id: path.split("/").pop(),
      node_id: DOC_ID,
      space_id: SPACES[0].id,
      book_slug: "demo",
      book_name: SPACES[0].name,
      chapter_path: "第一章/极限",
      anchor_text: "",
      context_before: "",
      context_after: "",
      highlighted_text: "",
      annotation: body?.annotation ?? null,
      color: "yellow",
      status: "active",
      created_at: new Date().toISOString(),
    });
  }
  if (m === "GET" && path === "/learning/spaces/demo/mastery") {
    return ok({ overall: 0, chapters: [], review_queue: [] });
  }
  // v1.7 需求6：命题提交落库回显（综合测试 e2e）。
  if (m === "POST" && path === "/learning/spaces/demo/quiz/submit") {
    return ok({
      entry_ids: ["e1", "e2", "e3", "e4"],
      mastery: {
        chapters: [],
        concepts: [],
        stats: {
          total_attempts: 4,
          total_correct: 2,
          accuracy: 50,
          weak_concept_count: 2,
          mastered_concept_count: 2,
          weakest_chapter: null,
          strongest_chapter: null,
        },
        review_queue: [],
      },
    });
  }

  return null;
}

/**
 * Install the canned API layer on a page.
 *
 * Args:
 *   page: the Playwright page. Every `/api/v1/**` request is intercepted.
 *   requests: an optional array the caller can inspect afterwards to assert on
 *     which endpoints were hit (e.g. "login must NOT have called /auth/refresh").
 */
export async function installApiMocks(
  page: Page,
  requests: Array<{ method: string; path: string }> = [],
  overrides: { highlights?: { items: unknown[]; total: number } } = {},
): Promise<void> {
  // 手机上首次打开会弹「推荐用平板或电脑」，会挡住其他用例的点击；弹窗本身在 v411-ui 里测。
  await page.addInitScript(() => localStorage.setItem("kbsite.deviceHint.v1", "1"));
  await page.route("**/api/v1/**", async (route: Route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname.replace(/^\/api\/v1/, "") || "/";
    const method = req.method();
    requests.push({ method, path });

    let body: Record<string, unknown> | null = null;
    if (method !== "GET" && method !== "HEAD") {
      try {
        body = req.postDataJSON() as Record<string, unknown> | null;
      } catch {
        body = null;
      }
    }

    if (method === "GET" && path === "/highlights" && overrides.highlights) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ code: 0, msg: "ok", data: overrides.highlights }),
      });
      return;
    }
    const result = resolve(method, path, body);
    if (result === null) {
      // An endpoint the tests did not anticipate. Fulfil with a 404 envelope so
      // the failure surfaces in the app's own error handling and in the test.
      await route.fulfill({
        status: 404,
        contentType: "application/json",
        body: JSON.stringify({ code: 40400, msg: `未预期的接口 ${method} ${path}`, trace_id: "e2e" }),
      });
      return;
    }

    await route.fulfill({
      status: result.status,
      contentType: "application/json",
      body: JSON.stringify(result.body),
    });
  });
}
