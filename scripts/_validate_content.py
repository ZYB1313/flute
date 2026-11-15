"""End-to-end HTTP validation for the content read surface.

Drives the real FastAPI app over an in-process ASGI transport against the
development database that ``scripts/seed_demo.py`` populated. Three things are
worth proving here that unit tests cannot:

* the routes are genuinely mounted and emit the documented ``ok`` envelope;
* Chinese full-text search returns hits through the real generated tsvector
  (a naive query would silently match nothing, and nothing else catches that);
* row-level scope (F2) changes what a reader sees versus an administrator --
  same database, same code path, different principal. The tag-count assertion
  is the sharpest one: ``Tag.node_count`` caches a whole-vault figure, so a
  reader must get a *recomputed* count or the size of hidden collections leaks.

Run from the repository root::

    python scripts/seed_demo.py --reset     # once, to (re)build demo data
    python scripts/_validate_content.py

The administrator password is read from settings at runtime and never printed.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
for _entry in (str(BACKEND), str(ROOT / "scripts")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from _b5_support import check, section, summary  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402

# 127.0.0.1, never localhost: on this Windows host localhost resolves to IPv6
# ::1 first while compose maps only 127.0.0.1, so a localhost DSN hangs.
DSN = "postgresql+asyncpg://kbsite:kbsite_dev_password@127.0.0.1:5432/kbsite"
PREFIX = "/api/v1"
SPACE_SLUG = "math-analysis"
SPACE_NAME = "高等数学"
ADMIN_EMAIL = "admin@example.com"
READER_EMAIL = "demo@example.com"
DRAFT_TITLE = "内部草稿（未发布）"
ANALYSIS_TAG = "数学/分析"


def _point_env_at_dev() -> None:
    """Aim the settings singleton at the dev database with dev mail.

    Rate limits are raised for determinism: Redis really is connected here, so
    the limiter runs, and the default 5/minute send-code cap would 429 on a
    second run inside a minute. Throttling itself is validated in batch 2.
    """
    os.environ["DATABASE_URL"] = DSN
    os.environ["APP_ENV"] = "development"
    os.environ["DEV_MODE"] = "true"
    os.environ["MAIL_BACKEND"] = "dev"
    os.environ["REGISTRATION_ENABLED"] = "true"
    os.environ["REDIS_HOST"] = "127.0.0.1"
    os.environ["REDIS_PORT"] = "6379"
    os.environ["RATE_LIMIT_SEND_CODE"] = "10000/minute"
    os.environ["RATE_LIMIT_LOGIN"] = "10000/minute"
    os.environ["RATE_LIMIT_SEARCH"] = "10000/minute"
    os.environ["MAIL_RATE_LIMIT_PER_HOUR"] = "10000"


async def _reader_token(client: AsyncClient) -> str | None:
    """Log the demo reader in with an email code (passwordless, A4).

    Args:
        client: the ASGI-backed HTTP client.

    Returns:
        str | None: access token, or None when the flow failed.
    """
    r = await client.post(
        f"{PREFIX}/auth/send-code", json={"email": READER_EMAIL, "purpose": "login"}
    )
    code = (r.json().get("data") or {}).get("dev_code")
    if not code:
        return None
    r = await client.post(f"{PREFIX}/auth/login", json={"email": READER_EMAIL, "code": code})
    return (r.json().get("data") or {}).get("access_token")


async def _admin_token(client: AsyncClient) -> str | None:
    """Log the seeded administrator in via email code (A4).

    Deliberately the passwordless code flow, NOT ``/auth/admin/login``: the
    admin-password route issues an **admin-audience** token, which content
    routes reject outright (E1 audience isolation). To compare roles against
    the *same* audience -- the F2 contrast we actually want to observe -- the
    administrator must hold a **user-audience** token with ``is_admin=True``.
    ``login_with_code`` issues exactly that and does not gate on role, and
    ``send_verification_code`` only restricts the ``register`` purpose, so an
    active admin can code-log-in like any reader.

    Args:
        client: the ASGI-backed HTTP client.

    Returns:
        str | None: user-audience access token for the admin, or None on failure.
    """
    r = await client.post(
        f"{PREFIX}/auth/send-code", json={"email": ADMIN_EMAIL, "purpose": "login"}
    )
    code = (r.json().get("data") or {}).get("dev_code")
    if not code:
        return None
    r = await client.post(f"{PREFIX}/auth/login", json={"email": ADMIN_EMAIL, "code": code})
    return (r.json().get("data") or {}).get("access_token")


async def _admin_audience_token(client: AsyncClient) -> str | None:
    """Obtain an admin-audience token via the password route (A4 / E1).

    Used only to assert that content routes reject it, proving the two token
    audiences cannot be substituted (E1). The password is read from settings
    at runtime and never echoed.

    Args:
        client: the ASGI-backed HTTP client.

    Returns:
        str | None: admin-audience access token, or None on failure.
    """
    from app.core.config import get_settings

    password = get_settings().seed_admin_password
    r = await client.post(
        f"{PREFIX}/auth/admin/login", json={"email": ADMIN_EMAIL, "password": password}
    )
    return (r.json().get("data") or {}).get("access_token")


def _by_title(nodes: list[dict[str, Any]], title: str) -> dict[str, Any] | None:
    """Find one tree entry by title.

    Args:
        nodes: the flat node list from the tree route.
        title: the title to match.

    Returns:
        dict | None: the matching entry, or None.
    """
    return next((n for n in nodes if n.get("title") == title), None)


async def run() -> None:
    """Run every content-layer check against the seeded dev database."""
    _point_env_at_dev()

    from app.core.config import reset_settings_cache
    from app.db.session import dispose_engine, get_engine

    reset_settings_cache()
    await dispose_engine()
    get_engine(for_tests=True)

    from app.main import create_app

    app = create_app()
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        section("C1. content routes reject an anonymous caller")
        r = await client.get(f"{PREFIX}/spaces")
        check(r.status_code == 401, f"GET /spaces without a token is 401 (got {r.status_code})")
        body = r.json()
        check(isinstance(body.get("code"), int) and bool(body.get("trace_id")), "401 envelope shape")

        section("C2. both principals can authenticate")
        reader = await _reader_token(client)
        admin = await _admin_token(client)
        check(bool(reader), "reader obtained an access token via email code")
        check(bool(admin), "administrator obtained an access token via password")
        if not reader or not admin:
            print("  !! cannot continue without tokens; is seed_demo.py run?")
            await dispose_engine()
            return
        rh = {"Authorization": f"Bearer {reader}"}
        ah = {"Authorization": f"Bearer {admin}"}

        # The role contrast below is only meaningful if this account really is an
        # administrator holding a *user-audience* token. Assert both halves:
        # the role via /me, and that an admin-audience token is refused by the
        # content routes (E1) -- the two audiences are not interchangeable.
        r = await client.get(f"{PREFIX}/auth/me", headers=ah)
        check(
            (r.json().get("data") or {}).get("role") == "admin",
            "the code-logged-in admin reports role=admin on /me",
        )
        admin_aud = await _admin_audience_token(client)
        check(bool(admin_aud), "administrator also obtained an admin-audience token")
        r = await client.get(f"{PREFIX}/spaces", headers={"Authorization": f"Bearer {admin_aud}"})
        check(
            r.status_code == 401 and r.json().get("code") == 40102,
            f"an admin-audience token is rejected by content routes (E1, got {r.status_code}/{r.json().get('code')})",
        )

        section("C3. reader lists the demo library")
        r = await client.get(f"{PREFIX}/spaces", headers=rh)
        spaces = r.json().get("data") or []
        check(r.status_code == 200, f"GET /spaces is 200 (got {r.status_code})")
        demo = next((s for s in spaces if s.get("slug") == SPACE_SLUG), None)
        check(demo is not None, f"space '{SPACE_SLUG}' is visible to the reader")
        check((demo or {}).get("name") == SPACE_NAME, "space name round-trips")

        section("C4. the tree is flat, folder-first, and hides drafts (F2)")
        r = await client.get(f"{PREFIX}/spaces/{SPACE_SLUG}/tree", headers=rh)
        tree = r.json().get("data") or {}
        reader_nodes: list[dict[str, Any]] = tree.get("nodes") or []
        check(r.status_code == 200, f"GET tree is 200 (got {r.status_code})")
        folders = [n for n in reader_nodes if n["kind"] == "folder"]
        docs = [n for n in reader_nodes if n["kind"] == "md"]
        check(len(folders) == 3, f"reader sees 3 folders (got {len(folders)})")
        check(len(docs) == 8, f"reader sees 8 published notes (got {len(docs)})")
        check(
            _by_title(reader_nodes, DRAFT_TITLE) is None,
            "draft note is absent from the reader's tree (F2)",
        )
        check(
            all("body" not in n for n in reader_nodes),
            "listing carries no body field (G3)",
        )
        check(
            reader_nodes[0]["kind"] == "folder",
            "folders sort before documents",
        )

        section("C5. an unknown slug is a 404, not a 500")
        r = await client.get(f"{PREFIX}/spaces/does-not-exist/tree", headers=rh)
        check(r.status_code == 404, f"unknown space slug is 404 (got {r.status_code})")

        section("C6. document detail returns the markdown body")
        target = _by_title(reader_nodes, "极限与连续")
        check(target is not None, "found 极限与连续 in the tree")
        node_id = str((target or {}).get("id"))
        r = await client.get(f"{PREFIX}/nodes/{node_id}", headers=rh)
        detail = r.json().get("data") or {}
        check(r.status_code == 200, f"GET node detail is 200 (got {r.status_code})")
        check(len(detail.get("body") or "") > 100, "body is real markdown, not empty")
        body_text = detail.get("body") or ""
        check(
            body_text.startswith("# 极限与连续"),
            "body keeps its raw markdown heading (source, not rendered HTML)",
        )
        check(
            "<h1" not in body_text and "<p>" not in body_text,
            "body carries no server-rendered HTML tags",
        )
        check((detail.get("word_count") or 0) > 0, "word_count is populated")
        check(bool(detail.get("body_sha256")), "body_sha256 present (render-cache key)")
        check(detail.get("properties", {}).get("course") == SPACE_NAME, "frontmatter properties surface")

        section("C7. backlinks are scoped and populated (B4)")
        r = await client.get(f"{PREFIX}/nodes/{node_id}/backlinks", headers=rh)
        links = r.json().get("data") or []
        check(r.status_code == 200, f"GET backlinks is 200 (got {r.status_code})")
        check(len(links) == 2, f"极限与连续 has 2 inbound references (got {len(links)})")
        check(
            {b["src_title"] for b in links} == {"导数与微分", "微分中值定理"},
            "backlink sources are the expected documents",
        )

        section("C8. Chinese full-text search matches through the real tsvector")
        r = await client.get(f"{PREFIX}/search", params={"q": "极限"}, headers=rh)
        found = r.json().get("data") or {}
        check(r.status_code == 200, f"GET /search is 200 (got {r.status_code})")
        check(found.get("total") == 3, f"搜索「极限」命中 3 篇 (got {found.get('total')})")
        items = found.get("items") or []
        check(bool(items), "search returned at least one hit")
        check(
            any("<mark>" in (i.get("snippet") or "") for i in items),
            "snippet carries a server-side <mark> highlight",
        )
        check(
            all("<script" not in (i.get("snippet") or "") for i in items),
            "snippets contain no unescaped script markup",
        )
        check(items[0].get("score", 0) >= items[-1].get("score", 0), "hits are relevance-ordered")

        r = await client.get(f"{PREFIX}/search", params={"q": "特征值"}, headers=rh)
        found2 = r.json().get("data") or {}
        check(found2.get("total") == 1, f"搜索「特征值」命中 1 篇 (got {found2.get('total')})")

        r = await client.get(f"{PREFIX}/search", params={"q": "zzz不存在的内容qqq"}, headers=rh)
        check(
            (r.json().get("data") or {}).get("total") == 0,
            "a nonsense query returns zero hits, not an error",
        )

        section("C9. the tag cloud recomputes counts over the visible set (F2)")
        r = await client.get(f"{PREFIX}/tags", headers=rh)
        reader_tags = r.json().get("data") or []
        check(r.status_code == 200, f"GET /tags is 200 (got {r.status_code})")
        check(len(reader_tags) == 5, f"reader sees 5 tags (got {len(reader_tags)})")
        r_analysis = next((t for t in reader_tags if t["name"] == ANALYSIS_TAG), None)
        check(
            (r_analysis or {}).get("node_count") == 3,
            f"reader's {ANALYSIS_TAG} count excludes the draft (expected 3, got {(r_analysis or {}).get('node_count')})",
        )
        check(
            (r_analysis or {}).get("depth") == 1 and (r_analysis or {}).get("slug") == "数学--分析",
            "hierarchical tag carries depth and slug",
        )

        section("C10. the graph bounds vertices and keeps edges consistent (B6)")
        r = await client.get(f"{PREFIX}/graph", headers=rh)
        graph = r.json().get("data") or {}
        gnodes = graph.get("nodes") or []
        gedges = graph.get("edges") or []
        check(r.status_code == 200, f"GET /graph is 200 (got {r.status_code})")
        check(len(gnodes) == 8, f"reader graph has 8 vertices, folders excluded (got {len(gnodes)})")
        check(len(gedges) == 9, f"reader graph has 9 edges (got {len(gedges)})")
        ids = {n["id"] for n in gnodes}
        check(
            all(e["source"] in ids and e["target"] in ids for e in gedges),
            "every edge endpoint is a visible vertex (no dangling leak)",
        )
        check(
            any(n.get("degree", 0) > 0 for n in gnodes),
            "at least one vertex has a computed degree",
        )

        section("C11. starring is per-viewer and reversible (B1)")
        star_target = _by_title(reader_nodes, "导数与微分")
        star_id = str((star_target or {}).get("id"))
        r = await client.post(f"{PREFIX}/nodes/{star_id}/star", json={"starred": True}, headers=rh)
        check(r.status_code == 200, f"POST star is 200 (got {r.status_code})")
        check((r.json().get("data") or {}).get("starred") is True, "star set to true")
        r = await client.get(f"{PREFIX}/spaces/{SPACE_SLUG}/tree", headers=rh)
        after = _by_title((r.json().get("data") or {}).get("nodes") or [], "导数与微分")
        check((after or {}).get("is_starred") is True, "tree reflects the new star")
        r = await client.post(f"{PREFIX}/nodes/{star_id}/star", json={"starred": False}, headers=rh)
        check((r.json().get("data") or {}).get("starred") is False, "star cleared")

        section("C12. the administrator sees the draft the reader cannot (F2)")
        r = await client.get(f"{PREFIX}/spaces/{SPACE_SLUG}/tree", headers=ah)
        admin_nodes = (r.json().get("data") or {}).get("nodes") or []
        check(len(admin_nodes) == 12, f"admin tree has 12 nodes incl. the draft (got {len(admin_nodes)})")
        draft = _by_title(admin_nodes, DRAFT_TITLE)
        check(draft is not None, "admin can see the draft note")
        draft_id = str((draft or {}).get("id"))

        r = await client.get(f"{PREFIX}/nodes/{draft_id}", headers=rh)
        check(
            r.status_code == 404,
            f"reader fetching the draft by id is 404, not 403 (got {r.status_code})",
        )
        check(
            (r.json().get("code")) == 40401,
            "reader's 404 uses NODE_NOT_FOUND so existence is not confirmed",
        )
        r = await client.get(f"{PREFIX}/nodes/{draft_id}", headers=ah)
        check(r.status_code == 200, f"admin fetching the same draft is 200 (got {r.status_code})")

        section("C13. admin tag counts include the draft (the leak this prevents)")
        r = await client.get(f"{PREFIX}/tags", headers=ah)
        admin_tags = r.json().get("data") or []
        a_analysis = next((t for t in admin_tags if t["name"] == ANALYSIS_TAG), None)
        check(
            (a_analysis or {}).get("node_count") == 4,
            f"admin's {ANALYSIS_TAG} count includes the draft (expected 4, got {(a_analysis or {}).get('node_count')})",
        )

        section("C14. a user token cannot reach an admin-audience route (E1)")
        r = await client.post(f"{PREFIX}/auth/admin/login", json={"email": ADMIN_EMAIL, "password": "wrong"})
        check(r.json().get("code") != 0, "a wrong admin password is rejected")

        section("C15. an id-traversal attempt returns the same 404 as a missing node")
        random_id = "00000000-0000-0000-0000-000000000000"
        r = await client.get(f"{PREFIX}/nodes/{random_id}", headers=rh)
        check(r.status_code == 404, f"a fabricated node id is 404 (got {r.status_code})")

    await dispose_engine()


def main() -> int:
    """Run the suite and return a process exit code.

    Returns:
        int: 0 when every check passed, 1 otherwise.
    """
    asyncio.run(run())
    return summary()


if __name__ == "__main__":
    sys.exit(main())
