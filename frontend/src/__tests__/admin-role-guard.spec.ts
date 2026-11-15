/**
 * I8: the console route guard must check `role`, not merely "is signed in".
 *
 * The gap this pins: `adminAuth.isSignedIn` derives from `admin.value !== null`,
 * i.e. "a projection exists in localStorage". It does NOT say the projection
 * belongs to an administrator. So a stored projection carrying `role: "user"`
 * -- hand-edited localStorage, or a reader projection written into the console's
 * key by a bug -- walked straight into the console shell.
 *
 * Every API call inside that shell would then fail, because the server answers
 * 403 for a non-admin token (`AdminRoleGuardMiddleware`, I7). The result is the
 * worst kind of front-end failure: a console that renders, looks healthy, and
 * errors on every single action. Bouncing at the guard turns that into one
 * redirect to the console login.
 *
 * Client-side guards are a navigation convenience, not the control -- the server
 * middleware is the control, and it is tested in the backend suite. This test
 * exists so the two layers agree about what "signed in to the console" means.
 *
 * The admin views are stubbed because they are lazy-imported: a navigation the
 * guard ALLOWS resolves the component, and the real views pull in naive-ui and
 * fire API calls. Stubbing keeps the test about routing. A navigation the guard
 * REFUSES never resolves its component at all.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";

import { adminLogout, adminMe } from "@/api/adminApi";
import { clearAdminTokens, setAdminSession, type StoredAdmin } from "@/api/adminToken";
import { clearTokens } from "@/api/token";
import { useAdminAuthStore } from "@/stores/adminAuth";
import type { UserOut } from "@/api/types";

vi.mock("@/api/auth", () => ({
  sendCode: vi.fn(),
  login: vi.fn(),
  register: vi.fn(),
  logout: vi.fn(),
  me: vi.fn(),
  adminLogin: vi.fn(),
  adminLoginTotp: vi.fn(),
  adminLoginEnrol: vi.fn(),
}));
vi.mock("@/api/adminApi", () => ({ adminLogout: vi.fn(), adminMe: vi.fn() }));

/** Minimal stub for every lazily-imported view the guard may resolve. */
const StubView = { template: "<div class='stub-view' />" };

// Written out individually rather than in a loop over a path array: vitest HOISTS
// `vi.mock` calls above the imports, so a loop variable is not yet defined at the
// position the call is moved to and the file fails to load with
// "ReferenceError: path is not defined". Only string literals survive hoisting.
vi.mock("@/views/admin/AdminLogin.vue", () => ({ default: StubView }));
vi.mock("@/views/admin/AdminLayout.vue", () => ({ default: StubView }));
vi.mock("@/views/admin/AdminConfigView.vue", () => ({ default: StubView }));
vi.mock("@/views/admin/AdminPaymentsView.vue", () => ({ default: StubView }));
vi.mock("@/views/admin/AdminOrdersView.vue", () => ({ default: StubView }));
vi.mock("@/views/admin/AdminImportView.vue", () => ({ default: StubView }));
vi.mock("@/views/admin/AdminSecurityView.vue", () => ({ default: StubView }));

// The READER views are stubbed too, and this one is a performance fix rather than
// a correctness one. `beforeEach` navigates to `/login` to start outside the
// console, which lazily imports the real LoginView -- pulling in naive-ui and the
// site store, ~9s of work that left the first test's hook sitting under vitest's
// 10s `hookTimeout`. It passed alone and failed whenever another spec ran
// alongside it and competed for CPU. This file asserts routing and role, not how
// a view paints, so the real reader views are irrelevant here.
vi.mock("@/views/LoginView.vue", () => ({ default: StubView }));
vi.mock("@/views/NotFoundView.vue", () => ({ default: StubView }));

const ADMIN_ID = "0f2c0a62-0000-4000-8000-00000000000a";

function projectionFor(role: string): StoredAdmin {
  return {
    id: ADMIN_ID,
    email: `${role}@example.com`,
    role,
    license_status: "none",
    license_expire_at: null,
  };
}

function userOutFor(role: string): UserOut {
  return {
    id: ADMIN_ID,
    email: `${role}@example.com`,
    role,
    license_status: "none",
    license_expire_at: null,
  };
}

const mockAdminMe = vi.mocked(adminMe);
const mockAdminLogout = vi.mocked(adminLogout);

describe("I8 — 后台路由守卫按 role 校验", () => {
  let router: typeof import("@/router")["router"];

  /**
   * Store a console projection and boot the store from it.
   *
   * Order is load-bearing, and getting it wrong fails in a misleading way:
   * `boot()` reads the projection out of localStorage and sets `booting` to false
   * on the way out, after which the guard never boots again. Writing localStorage
   * AFTER boot therefore leaves the store signed-out no matter what the projection
   * says -- every case would bounce to the console login and the role check would
   * go untested while looking tested.
   *
   * Args:
   *   role: the role to store, and the role `/auth/admin/me` will confirm.
   */
  async function bootConsoleAs(role: string): Promise<void> {
    setAdminSession("admin-access-token", projectionFor(role));
    mockAdminMe.mockResolvedValue(userOutFor(role));
    await useAdminAuthStore().boot();
  }

  beforeEach(async () => {
    vi.clearAllMocks();
    localStorage.clear();
    clearTokens();
    clearAdminTokens();

    // Pinia MUST exist before the router module is imported: the guard calls
    // useAdminAuthStore() at navigation time, and pinia is resolved through
    // getActivePinia() rather than injected, so importing the router first leaves
    // every navigation failing with "no active Pinia" -- a harness error that
    // looks nothing like the role check under test.
    setActivePinia(createPinia());

    // boot() confirms the stored projection through /auth/admin/me, so every case
    // needs that call stubbed. Rejecting it is what an unauthorised token does.
    mockAdminMe.mockResolvedValue(userOutFor("admin"));
    mockAdminLogout.mockResolvedValue({ revoked: true });

    router = (await import("@/router")).router;

    // Start signed OUT and outside the console, so each case's navigation is a
    // real change and the guard has something to decide about.
    await useAdminAuthStore().boot();
    await router.push("/login");
    await router.isReady();
  });

  it("a stored projection with role=user is bounced to the console login", async () => {
    await bootConsoleAs("user");

    await router.push("/admin/config");

    expect(router.currentRoute.value.name).toBe("admin-login");
    // Positive control on the bounce: it did not reach the console.
    expect(router.currentRoute.value.path).not.toBe("/admin/config");
  });

  it("a real admin projection is admitted to the console", async () => {
    await bootConsoleAs("admin");

    await router.push("/admin/config");

    expect(router.currentRoute.value.name).toBe("admin-config");
  });

  it("the console login page stays reachable when signed out", async () => {
    await router.push("/admin/login");

    expect(router.currentRoute.value.name).toBe("admin-login");
  });

  it("logout leaves the console unreachable", async () => {
    await bootConsoleAs("admin");

    await router.push("/admin/config");
    expect(router.currentRoute.value.name).toBe("admin-config");

    await useAdminAuthStore().signOut();

    await router.push("/login");
    await router.push("/admin/config");
    expect(router.currentRoute.value.name).toBe("admin-login");
  });
});
