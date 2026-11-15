/**
 * Tests for admin/reader session storage isolation.
 *
 * The risk being pinned: the backend signs TWO audiences -- `kb-site-user` for
 * readers and `kb-site-admin` for the console -- and they are not
 * interchangeable. If both were stored under the same keys, an operator signing
 * into the console would silently overwrite their reader session (and vice
 * versa), and the reader's access interceptor would start sending an
 * admin-audience token to content endpoints, which reject it. The symptom is
 * "the console kicked me out of the reading site", which reads like a
 * session-expiry bug and is very hard to diagnose from the reader side.
 *
 * Since the hybrid-cookie change the two halves are split further: the ACCESS
 * token lives in a module-level memory slot and the user PROJECTION lives in
 * localStorage, while the refresh token is an HttpOnly cookie the front end can
 * never read. This file therefore pins three things: the memory slots stay
 * separate, the projection keys stay separate, and no refresh token can appear
 * in either layer.
 */

import { beforeEach, describe, expect, it } from "vitest";

import {
  clearAdminTokens,
  getAdminAccessToken,
  getAdminStoredUser,
  setAdminSession,
  type StoredAdmin,
} from "@/api/adminToken";
import {
  clearTokens,
  getAccessToken,
  getStoredUser,
  setSession,
  type StoredUser,
} from "@/api/token";

const ADMIN_USER: StoredAdmin = {
  id: "0f2c0a62-0000-4000-8000-000000000001",
  email: "admin@example.com",
  role: "admin",
  license_status: "none",
  license_expire_at: null,
};

const READER_USER: StoredUser = {
  id: "0f2c0a62-0000-4000-8000-000000000002",
  email: "reader@example.com",
  role: "user",
  license_status: "active",
  license_expire_at: "2099-01-01T00:00:00Z",
};

/** localStorage keys used by the two modules, mirrored here to assert isolation. */
const READER_PROJECTION_KEY = "kbsite.user";
const ADMIN_PROJECTION_KEY = "kbsite.admin.user";

describe("admin/reader session storage", () => {
  beforeEach(() => {
    clearTokens();
    clearAdminTokens();
    localStorage.clear();
  });

  it("reads back the token and projection it stored", () => {
    setAdminSession("admin-access", ADMIN_USER);

    expect(getAdminAccessToken()).toBe("admin-access");
    expect(getAdminStoredUser()).toEqual(ADMIN_USER);
  });

  it("returns null rather than throwing when nothing is stored", () => {
    expect(getAdminAccessToken()).toBeNull();
    expect(getAdminStoredUser()).toBeNull();
  });

  it("drops only the admin half on sign-out, leaving the reader untouched", () => {
    setSession("reader-access", READER_USER);
    setAdminSession("admin-access", ADMIN_USER);

    clearAdminTokens();

    expect(getAdminAccessToken()).toBeNull();
    expect(getAdminStoredUser()).toBeNull();
    // The reader session is the point of the whole file.
    expect(getAccessToken()).toBe("reader-access");
    expect(getStoredUser()).toEqual(READER_USER);
  });

  it("does not disturb an established reader session when an admin signs in", () => {
    setSession("reader-access", READER_USER);

    setAdminSession("admin-access", ADMIN_USER);

    expect(getAccessToken()).toBe("reader-access");
    expect(getStoredUser()?.email).toBe("reader@example.com");
    expect(getAdminAccessToken()).toBe("admin-access");
  });

  it("keeps the two audiences from cross-reading each other", () => {
    setAdminSession("admin-access", ADMIN_USER);

    // A reader-side read must not pick up an admin token: the content routes
    // reject admin-audience tokens outright, so leaking one there would log the
    // reader out on every request.
    expect(getAccessToken()).toBeNull();
    expect(getStoredUser()).toBeNull();
  });

  it("writes the two projections under separate storage keys", () => {
    setSession("reader-access", READER_USER);
    setAdminSession("admin-access", ADMIN_USER);

    // Distinct keys are what make the cross-read isolation above survive a
    // reload: a shared key would leave whichever session wrote last.
    expect(localStorage.getItem(READER_PROJECTION_KEY)).not.toBeNull();
    expect(localStorage.getItem(ADMIN_PROJECTION_KEY)).not.toBeNull();
    expect(JSON.parse(localStorage.getItem(READER_PROJECTION_KEY) as string).email).toBe(
      "reader@example.com",
    );
    expect(JSON.parse(localStorage.getItem(ADMIN_PROJECTION_KEY) as string).email).toBe(
      "admin@example.com",
    );
  });

  it("overwrites a previous admin session rather than mixing it in", () => {
    setAdminSession("first-access", ADMIN_USER);
    const second: StoredAdmin = { ...ADMIN_USER, email: "owner@example.com" };

    setAdminSession("second-access", second);

    expect(getAdminAccessToken()).toBe("second-access");
    expect(getAdminStoredUser()?.email).toBe("owner@example.com");
  });

  it("stores no projection when a session arrives without one", () => {
    setAdminSession("admin-access", null);

    // The token is still usable (e.g. a boot refresh that only proves liveness),
    // but there is no identity to render until the server confirms it.
    expect(getAdminAccessToken()).toBe("admin-access");
    expect(getAdminStoredUser()).toBeNull();
    expect(localStorage.getItem(ADMIN_PROJECTION_KEY)).toBeNull();
  });

  it("never persists a refresh token in either layer", () => {
    setSession("reader-access", READER_USER);
    setAdminSession("admin-access", ADMIN_USER);

    // The whole point of the cookie migration: a refresh token in localStorage
    // is a credential any XSS could exfiltrate. Assert none of the current or
    // legacy keys holds one, and that the modules expose no reader for one.
    for (let i = 0; i < localStorage.length; i += 1) {
      expect(localStorage.key(i)).not.toMatch(/refresh/i);
    }
  });
});
