/**
 * Tests for the admin auth store.
 *
 * Two behaviours are load-bearing and get pinned explicitly:
 *
 * 1. `isSignedIn` derives from `user` ALONE. The reader-side bug fixed in this
 *    batch was `Boolean(getAccessToken()) && user.value !== null`, where the
 *    short-circuit meant the computed registered no reactive dependency on a
 *    cold start and never invalidated after sign-in. The admin store must not
 *    repeat it, so there is a test that signs in from a cold (no-token) start
 *    and asserts the computed flipped.
 *
 * 2. Sign-out revokes the SERVER session and leaves any reader session intact.
 *    The console and the reading site are separate front-ends sharing a browser;
 *    an operator signing out of one must not be thrown out of the other.
 */

import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { adminLogout, adminMe } from "@/api/adminApi";
import { adminLogin, adminLoginEnrol, adminLoginTotp } from "@/api/auth";
import {
  clearAdminTokens,
  getAdminAccessToken,
  setAdminSession,
} from "@/api/adminToken";
import { clearTokens, getAccessToken, setSession } from "@/api/token";
import { useAdminAuthStore } from "@/stores/adminAuth";
import type { AdminLoginResult, SessionOut, UserOut } from "@/api/types";

vi.mock("@/api/auth", () => ({
  adminLogin: vi.fn(),
  adminLoginTotp: vi.fn(),
  adminLoginEnrol: vi.fn(),
}));
vi.mock("@/api/adminApi", () => ({ adminLogout: vi.fn(), adminMe: vi.fn() }));

const ADMIN: UserOut = {
  id: "0f2c0a62-0000-4000-8000-00000000000a",
  email: "admin@example.com",
  role: "admin",
  license_status: "none",
  license_expire_at: null,
};

function sessionFor(user: UserOut): SessionOut {
  return {
    access_token: "admin-access",
    token_type: "bearer",
    expires_in: 900,
    user,
  };
}

/** A challenge response: password accepted, second factor still required. */
function challengeFor(enrolment_required: boolean): AdminLoginResult {
  return {
    status: "totp_required",
    challenge: "a-challenge-token",
    expires_in: 300,
    enrolment_required,
  };
}

const mockAdminLogin = vi.mocked(adminLogin);
const mockAdminLoginTotp = vi.mocked(adminLoginTotp);
const mockAdminLoginEnrol = vi.mocked(adminLoginEnrol);
const mockAdminMe = vi.mocked(adminMe);
const mockAdminLogout = vi.mocked(adminLogout);

describe("adminAuth store — sign in", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    clearTokens();
    clearAdminTokens();
    vi.clearAllMocks();
  });

  it("starts signed out with no stored session", () => {
    const store = useAdminAuthStore();
    expect(store.isSignedIn).toBe(false);
    expect(store.admin).toBeNull();
  });

  it("becomes signed in after login FROM A COLD START (the reader-side bug's regression test)", async () => {
    // Cold start: no admin token in storage. This is precisely the condition
    // under which the old `Boolean(token) && user` spelling froze the computed.
    expect(getAdminAccessToken()).toBeNull();
    mockAdminLogin.mockResolvedValue(sessionFor(ADMIN));

    const store = useAdminAuthStore();
    expect(store.isSignedIn).toBe(false);

    await store.login("admin@example.com", "secret");

    // If `isSignedIn` short-circuited on a token read, this would still be false.
    expect(store.isSignedIn).toBe(true);
    expect(store.admin?.email).toBe("admin@example.com");
    expect(getAdminAccessToken()).toBe("admin-access");
  });

  it("records an error and stays signed out when login is rejected", async () => {
    mockAdminLogin.mockRejectedValue(new Error("密码错误"));

    const store = useAdminAuthStore();
    await expect(store.login("admin@example.com", "wrong")).rejects.toBeDefined();

    expect(store.isSignedIn).toBe(false);
    expect(store.error).toBe("密码错误");
    expect(store.submitting).toBe(false);
  });

  it("clears submitting even on success", async () => {
    mockAdminLogin.mockResolvedValue(sessionFor(ADMIN));
    const store = useAdminAuthStore();
    await store.login("admin@example.com", "secret");
    expect(store.submitting).toBe(false);
  });
});

describe("adminAuth store — boot", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    clearTokens();
    clearAdminTokens();
    vi.clearAllMocks();
  });

  it("restores and confirms a stored session", async () => {
    setAdminSession("admin-access", {
      id: ADMIN.id,
      email: ADMIN.email,
      role: ADMIN.role,
      license_status: ADMIN.license_status,
      license_expire_at: ADMIN.license_expire_at,
    });
    mockAdminMe.mockResolvedValue(ADMIN);

    const store = useAdminAuthStore();
    await store.boot();

    expect(mockAdminMe).toHaveBeenCalledOnce();
    expect(store.isSignedIn).toBe(true);
    expect(store.booting).toBe(false);
  });

  it("signs out silently when the stored token was revoked server-side", async () => {
    setAdminSession("stale-access", {
      id: ADMIN.id,
      email: ADMIN.email,
      role: ADMIN.role,
      license_status: ADMIN.license_status,
      license_expire_at: ADMIN.license_expire_at,
    });
    mockAdminMe.mockRejectedValue(new Error("会话已失效"));

    const store = useAdminAuthStore();
    await store.boot();

    expect(store.isSignedIn).toBe(false);
    expect(store.admin).toBeNull();
    expect(getAdminAccessToken()).toBeNull();
    expect(store.booting).toBe(false);
  });

  it("does not hit the network when nothing is stored", async () => {
    const store = useAdminAuthStore();
    await store.boot();
    expect(mockAdminMe).not.toHaveBeenCalled();
    expect(store.booting).toBe(false);
  });
});

describe("adminAuth store — sign out", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    clearTokens();
    clearAdminTokens();
    vi.clearAllMocks();
  });

  it("revokes the server session and clears admin tokens", async () => {
    mockAdminLogin.mockResolvedValue(sessionFor(ADMIN));
    mockAdminLogout.mockResolvedValue({ revoked: true });
    const store = useAdminAuthStore();
    await store.login("admin@example.com", "secret");

    await store.signOut();

    expect(mockAdminLogout).toHaveBeenCalledOnce();
    expect(store.isSignedIn).toBe(false);
    expect(store.admin).toBeNull();
    expect(getAdminAccessToken()).toBeNull();
  });

  it("leaves a concurrent READER session untouched", async () => {
    // A reader is signed into the reading site in the same browser.
    setSession("reader-access", {
      id: "0f2c0a62-0000-4000-8000-00000000000b",
      email: "reader@example.com",
      role: "user",
      license_status: "active",
      license_expire_at: null,
    });
    mockAdminLogin.mockResolvedValue(sessionFor(ADMIN));
    mockAdminLogout.mockResolvedValue({ revoked: true });
    const store = useAdminAuthStore();
    await store.login("admin@example.com", "secret");

    await store.signOut();

    expect(store.isSignedIn).toBe(false);
    // The point of the whole test: the reader is still signed in.
    expect(getAccessToken()).toBe("reader-access");
  });

  it("still clears local state when the server revoke fails", async () => {
    mockAdminLogin.mockResolvedValue(sessionFor(ADMIN));
    mockAdminLogout.mockRejectedValue(new Error("network down"));
    const store = useAdminAuthStore();
    await store.login("admin@example.com", "secret");

    await store.signOut();

    expect(store.isSignedIn).toBe(false);
    expect(getAdminAccessToken()).toBeNull();
  });
});

describe("adminAuth store — two-step verification", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    clearTokens();
    clearAdminTokens();
    vi.clearAllMocks();
  });

  it("holds a TOTP challenge instead of signing in", async () => {
    mockAdminLogin.mockResolvedValue(challengeFor(false));
    const store = useAdminAuthStore();

    const next = await store.login("admin@example.com", "secret");

    // The load-bearing assertion: a challenge is NOT a session. Treating it as
    // one would store an access_token that does not exist and navigate an
    // operator into a console that immediately 401s.
    expect(next).toBe("totp");
    expect(store.stage).toBe("totp");
    expect(store.isSignedIn).toBe(false);
    expect(getAdminAccessToken()).toBeNull();
    expect(store.challenge).toBe("a-challenge-token");
  });

  it("routes an enrolment challenge to the enrol stage", async () => {
    mockAdminLogin.mockResolvedValue(challengeFor(true));
    const store = useAdminAuthStore();

    const next = await store.login("admin@example.com", "secret");

    expect(next).toBe("enrol");
    expect(store.stage).toBe("enrol");
    expect(store.isSignedIn).toBe(false);
  });

  it("signs in when the second factor is accepted", async () => {
    mockAdminLogin.mockResolvedValue(challengeFor(false));
    mockAdminLoginTotp.mockResolvedValue(sessionFor(ADMIN));
    const store = useAdminAuthStore();
    await store.login("admin@example.com", "secret");

    await store.verifySecondFactor("123456");

    expect(mockAdminLoginTotp).toHaveBeenCalledWith("a-challenge-token", "123456");
    expect(store.isSignedIn).toBe(true);
    expect(getAdminAccessToken()).toBe("admin-access");
    // The challenge is spent: it must not linger for a second use.
    expect(store.challenge).toBeNull();
    expect(store.stage).toBe("password");
  });

  it("keeps the challenge after a rejected code so a typo is not a full re-login", async () => {
    mockAdminLogin.mockResolvedValue(challengeFor(false));
    mockAdminLoginTotp.mockRejectedValue(new Error("验证码不正确"));
    const store = useAdminAuthStore();
    await store.login("admin@example.com", "secret");

    await expect(store.verifySecondFactor("000000")).rejects.toBeDefined();

    expect(store.isSignedIn).toBe(false);
    expect(store.stage).toBe("totp");
    expect(store.challenge).toBe("a-challenge-token");
    expect(store.submitting).toBe(false);
  });

  it("refuses the second step when no challenge was issued", async () => {
    const store = useAdminAuthStore();
    await expect(store.verifySecondFactor("123456")).rejects.toBeDefined();
    expect(mockAdminLoginTotp).not.toHaveBeenCalled();
    expect(store.isSignedIn).toBe(false);
  });

  it("parks recovery codes after a forced enrolment so they survive navigation", async () => {
    mockAdminLogin.mockResolvedValue(challengeFor(true));
    mockAdminLoginEnrol.mockResolvedValue({
      ...sessionFor(ADMIN),
      recovery_codes: ["ABCD-EFGH-JKMN-PQRT", "WXYZ-2346-789A-BCDE"],
    });
    const store = useAdminAuthStore();
    await store.login("admin@example.com", "secret");

    await store.completeForcedEnrolment("123456");

    expect(store.isSignedIn).toBe(true);
    // Shown once and only once: the codes must still be here for the modal.
    expect(store.pendingRecoveryCodes).toHaveLength(2);
    expect(store.challenge).toBeNull();

    store.dismissRecoveryCodes();
    expect(store.pendingRecoveryCodes).toBeNull();
  });

  it("abandons the second step and drops the challenge", async () => {
    mockAdminLogin.mockResolvedValue(challengeFor(false));
    const store = useAdminAuthStore();
    await store.login("admin@example.com", "secret");

    store.resetLogin();

    expect(store.stage).toBe("password");
    expect(store.challenge).toBeNull();
    expect(store.error).toBeNull();
  });

  it("drops the challenge when the operator signs out mid-login", async () => {
    mockAdminLogin.mockResolvedValue(challengeFor(false));
    mockAdminLogout.mockResolvedValue({ revoked: true });
    const store = useAdminAuthStore();
    await store.login("admin@example.com", "secret");
    expect(store.challenge).not.toBeNull();

    await store.signOut();

    // An operator who backs out must not return to a live challenge: it is a
    // bearer credential for the second step, and surviving sign-out would let a
    // stolen browser profile resume a half-finished admin login.
    expect(store.challenge).toBeNull();
    expect(store.stage).toBe("password");
  });
});
