"""Probe the LIVE container over real HTTP to prove the content API is served.

The in-process ASGI validation (scripts/_validate_content.py) proves the code is
correct; this proves the *deployed container* actually mounts those routes and
answers them against the real database. They answer different questions, so both
are worth running.

No secret is hard-coded or echoed: the reader account has no password at all
(A4 -- readers authenticate with an emailed code), and in dev mail mode the API
returns that code to the caller. The reader's address is imported from
``seed_demo`` rather than restated, so the two can never drift.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
SCRIPTS = ROOT / "scripts"
# Both must be importable: `app.*` for settings, `seed_demo` for the reader
# address (imported rather than re-declared so the two can never drift).
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(SCRIPTS))

import httpx  # noqa: E402

from app.core.config import reset_settings_cache  # noqa: E402
from seed_demo import READER_EMAIL  # noqa: E402

BASE = "http://127.0.0.1:8000"


def envelope(resp: httpx.Response) -> tuple[int, dict]:
    """Return (http_status, data_or_error_body)."""
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001
        return resp.status_code, {}
    return resp.status_code, body


async def main() -> int:
    # Reset so any settings change in .env is picked up without a restart.
    reset_settings_cache()

    failures: list[str] = []

    def check(label: str, ok: bool, detail: str = "") -> None:
        mark = "PASS" if ok else "FAIL"
        line = f"[{mark}] {label}"
        if detail:
            line += f" :: {detail}"
        print(line)
        if not ok:
            failures.append(label)

    async with httpx.AsyncClient(base_url=BASE, timeout=20) as client:
        # --- unauthenticated surface -------------------------------------
        status, body = envelope(await client.get("/health"))
        check("GET /health live", status == 200 and body.get("status") == "ok", str(status))

        status, _ = envelope(await client.get("/api/v1/spaces"))
        check("spaces requires auth (401)", status == 401, str(status))

        # --- sign in as the seeded reader ---------------------------------
        # Readers have no password (A4): they authenticate with an emailed
        # code. In dev mail mode the API echoes the code back as `dev_code`,
        # so no inbox is needed. The reader address comes from the seeder,
        # not from settings -- there is no `seed_reader_*` config key.
        reader_email = READER_EMAIL
        status, body = envelope(
            await client.post(
                "/api/v1/auth/send-code",
                json={"email": reader_email, "purpose": "login"},
            )
        )
        check("send-code live", status == 200, str(status))
        dev_code = (body.get("data") or {}).get("dev_code")
        check("dev_code echoed (dev mail mode)", bool(dev_code), f"len={len(dev_code or '')}")
        if not dev_code:
            print("\nNo dev code returned; is MAIL_BACKEND=dev? Aborting.")
            return 1

        status, body = envelope(
            await client.post(
                "/api/v1/auth/login",
                json={"email": reader_email, "code": dev_code},
            )
        )
        check("reader code login live", status == 200, str(status))
        if status != 200:
            print(f"      body: {body}")
            print("\nCannot continue without a token; aborting.")
            return 1

        data = (body.get("data") or {})
        access = data.get("access_token") or ""
        check("access token present", bool(access), f"len={len(access)}")
        user = data.get("user") or {}
        check("reader role is user", user.get("role") == "user", str(user.get("role")))

        headers = {"Authorization": f"Bearer {access}"}

        # --- content surface ----------------------------------------------
        status, body = envelope(await client.get("/api/v1/spaces", headers=headers))
        check("GET /api/v1/spaces live", status == 200, str(status))
        spaces = (body.get("data") or [])
        check("at least one space visible", len(spaces) >= 1, f"count={len(spaces)}")
        slug = spaces[0]["slug"] if spaces else ""

        status, body = envelope(
            await client.get(f"/api/v1/spaces/{slug}/tree", headers=headers)
        )
        check("GET tree live", status == 200, str(status))
        # `data` is {"space": {...}, "nodes": [...]}, not a bare list.
        tree = body.get("data") or {}
        check("tree carries the space", bool((tree.get("space") or {}).get("slug") == slug), slug)
        nodes = tree.get("nodes") or []
        visible = [n for n in nodes if n.get("published_status") != "draft"]
        check(
            "reader sees published nodes only",
            len(nodes) >= 8 and all(n.get("published_status") != "draft" for n in nodes),
            f"nodes={len(nodes)} visible={len(visible)}",
        )

        # Pick a real DOCUMENT, not a folder: the tree is folders-first by
        # sort order, so `visible[0]` is a folder, and folders legitimately
        # have no body. Asserting on that would be testing the wrong thing.
        folders = [n for n in visible if n["kind"] == "folder"]
        documents = [n for n in visible if n["kind"] != "folder"]
        check("tree has folders", len(folders) >= 1, f"folders={len(folders)}")
        check("tree has documents", len(documents) >= 8, f"documents={len(documents)}")

        # A folder's body is empty by design -- pin that so a regression which
        # starts inventing folder content is caught here.
        if folders:
            status, body = envelope(
                await client.get(f"/api/v1/nodes/{folders[0]['id']}", headers=headers)
            )
            folder_body = ((body.get("data") or {}).get("body") or "")
            check("folder has no body", status == 200 and folder_body == "", f"chars={len(folder_body)}")

        target = documents[0] if documents else None
        if target is not None:
            nid = target["id"]
            status, body = envelope(await client.get(f"/api/v1/nodes/{nid}", headers=headers))
            check("GET node detail live", status == 200, str(status))
            detail = body.get("data") or {}
            check("document has body", bool(detail.get("body")), f"chars={len(detail.get('body') or '')}")
            check(
                "body is markdown source not HTML",
                "<div" not in (detail.get("body") or "") and "<script" not in (detail.get("body") or ""),
            )

            status, body = envelope(
                await client.get(f"/api/v1/nodes/{nid}/backlinks", headers=headers)
            )
            check("GET backlinks live", status == 200, str(status))

            status, body = envelope(
                await client.post(f"/api/v1/nodes/{nid}/star", headers=headers, json={"starred": True})
            )
            check("POST star live", status == 200, str(status))
            status, _ = envelope(
                await client.post(f"/api/v1/nodes/{nid}/star", headers=headers, json={"starred": False})
            )
            check("POST unstar restores live", status == 200, str(status))

        # --- Chinese full-text search over real HTTP -----------------------
        status, body = envelope(
            await client.get("/api/v1/search", params={"q": "极限"}, headers=headers)
        )
        check("GET /api/v1/search live", status == 200, str(status))
        # `data` is {"items", "total", "page", "size"}, not a bare list.
        search_page = body.get("data") or {}
        results = search_page.get("items") or []
        total = search_page.get("total") or 0
        check("Chinese query returns hits", len(results) >= 1 and total >= 1, f"hits={len(results)} total={total}")
        if results:
            hit = results[0]
            snippet = hit.get("snippet") or ""
            check("snippet non-empty", bool(snippet.strip()), snippet[:60])
            check("hit carries id/title/path", bool(hit.get("id") and hit.get("title") and hit.get("path") is not None))
            # The server marks matches with <mark>; the client re-sanitises.
            check("snippet marks a match", "<mark>" in snippet, snippet[:60])

        # --- tags and graph -------------------------------------------------
        status, body = envelope(await client.get("/api/v1/tags", headers=headers))
        check("GET /api/v1/tags live", status == 200, str(status))
        tags = body.get("data") or []
        check("tags present", len(tags) >= 1, f"count={len(tags)}")

        status, body = envelope(await client.get("/api/v1/graph", headers=headers))
        check("GET /api/v1/graph live", status == 200, str(status))
        graph = body.get("data") or {}
        check(
            "graph has nodes and edges",
            len(graph.get("nodes") or []) >= 1 and len(graph.get("edges") or []) >= 1,
            f"nodes={len(graph.get('nodes') or [])} edges={len(graph.get('edges') or [])}",
        )

        # --- E1 audience isolation still holds over real HTTP ---------------
        status, _ = envelope(await client.get("/api/v1/spaces", headers={"Authorization": "Bearer bogus.token.value"}))
        check("invalid token rejected", status == 401, str(status))

    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("All live-HTTP probes passed.")
    return 0


if __name__ == "__main__":
    import asyncio

    raise SystemExit(asyncio.run(main()))
