"""v3.6.0 端点：Excel 建库与颗粒度的上传契约、一步多式子逐个判定。"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1 import highlights, learning, notes
from app.models.highlight import Highlight
from app.models.node import Node
from app.models.self_build import ParseJob
from app.models.solve import SolveStep
from app.services.access_service import get_access
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.solve import ai_problem
from tests.test_self_build_multi_v121 import _auth, client, storage_root  # noqa: F401
from tests.test_solve_pool_v204 import (  # noqa: F401
    _app,
    _auth_context,
    _client,
    _gen_attempt,
    _PoolGateway,
    _seed_book,
    _trial_user,
    db,
    migrated_url,
    session_factory,
)

_URL = "/api/v1/self-build/jobs"


async def test_upload_sheet_with_role_and_granularity(
    client: AsyncClient,  # noqa: F811
    session: AsyncSession,
    storage_root: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.tasks import self_build_tasks

    monkeypatch.setattr(self_build_tasks.run_self_build, "delay", lambda job_id: None)
    auth = await _auth(client, session, "sheet-v360@example.com")
    files = [("files", ("题库.csv", "题目,答案\n1+1,2\n".encode(), "text/csv"))]
    params = {"granularity": "fine", "file_roles": json.dumps(["bank"])}
    resp = await client.post(_URL, headers=auth, files=files, params=params)
    assert resp.status_code == 200, resp.text
    out = resp.json()["data"]
    assert (out["granularity"], out["page_count"]) == ("fine", 1)
    job = await session.get(ParseJob, uuid.UUID(out["id"]))
    assert job is not None and job.files_json[0]["role"] == "bank"

    bad = await client.post(_URL, headers=auth, files=files, params={"granularity": "max"})
    assert bad.status_code == 400


async def test_each_formula_of_a_step_is_judged(
    db: AsyncSession,  # noqa: F811
    session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = await _trial_user(db, email="parts-v360@example.com")
    space = await _seed_book(db, slug="parts-v360")
    original = ai_problem._pooled_call
    asked: list[str] = []

    async def fake(*args: Any, **kwargs: Any) -> tuple[str, bool]:
        messages = kwargs["messages"]
        if "已经编号" not in messages[0]["content"]:
            return await original(*args, **kwargs)
        asked.append(messages[1]["content"])
        lines = [{"n": 1, "verdict": "correct"}, {"n": 2, "verdict": "incorrect"}]
        return json.dumps({"lines": lines, "reached": False}), False

    monkeypatch.setattr(ai_problem, "_pooled_call", fake)
    parts = [r"u=\foo{1}", r"v=\foo{2}"]
    async with _client(_app(_PoolGateway(), session_factory, _auth_context(user))) as http:
        _pid, aid = await _gen_attempt(http, space.slug)
        url = f"/api/v1/solve/attempts/{aid}/steps"
        resp = await http.post(url, json={"ordinal": 1, "latex": "\n".join(parts), "parts": parts})
        too_many = await http.post(url, json={"ordinal": 1, "latex": "x", "parts": ["x"] * 9})
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert (data["verdict"], data["part_verdicts"]) == ("incorrect", ["correct", "incorrect"])
    assert "1. u=" in asked[0] and "2. v=" in asked[0]
    assert too_many.status_code in (400, 422)
    step = await db.scalar(select(SolveStep).where(SolveStep.attempt_id == uuid.UUID(aid)))
    assert step is not None and step.latex == "\n".join(parts)


class _NoteGateway:
    async def ensure_available(self, mode: Any, **kwargs: Any) -> None:
        return None

    async def stream(self, **kwargs: Any) -> Any:
        yield GatewayEvent(GatewayEventKind.DELTA, text="整理好的内容")


async def test_trial_user_has_notes_ai_counts_and_nothing_exports(
    db: AsyncSession,  # noqa: F811
    session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """站长 2026-12-24 定：笔记对试用账号也开放，AI 计入试用次数，任何出口都不能导出。"""
    user = await _trial_user(db, email=f"notes-{uuid.uuid4().hex[:8]}@example.com")
    await db.commit()
    app = _app(_NoteGateway(), session_factory, _auth_context(user))
    for module in (notes, highlights, learning):
        app.include_router(module.router, prefix="/api/v1")
    monkeypatch.setattr("app.db.session.get_session_factory", lambda: session_factory)

    async def used() -> int:
        async with session_factory() as own:
            return (await get_access(own, user)).ai_used_today

    async with _client(app) as http:
        made = await http.post("/api/v1/notes", json={"title": "极限", "body": "数列极限的定义"})
        assert made.status_code == 200, made.text
        note = made.json()["data"]
        before = await used()
        for action in ("organize", "detail", "explain"):
            url = f"/api/v1/notes/{note['id']}/ai"
            resp = await http.post(url, json={"action": action, "text": "数列极限的定义"})
            assert '"saved"' in resp.text, resp.text
        assert await used() == before + 3

        book = await _seed_book(db, slug=f"plain-{uuid.uuid4().hex[:8]}")
        plain = await db.scalar(select(Node).where(Node.space_id == book.id))
        assert plain is not None
        for node_id, text in ((uuid.UUID(note["id"]), "笔记原句"), (plain.id, "书里的句子")):
            space_id = await db.scalar(select(Node.space_id).where(Node.id == node_id))
            db.add(
                Highlight(
                    user_id=user.id, space_id=space_id, node_id=node_id,
                    anchor_text=text, highlighted_text=text, chapter_path="章",
                )
            )
        await db.commit()

        slug = note["slug"]
        for url, body in (
            ("/api/v1/highlights/export/sign", {"book": slug}),
            (f"/api/v1/learning/spaces/{slug}/export/sign", {}),
        ):
            assert (await http.post(url, json=body)).status_code == 403
        signed = await http.post("/api/v1/highlights/export/sign", json={})
        text = (await http.get(signed.json()["data"]["url"])).text
    assert "书里的句子" in text and "笔记原句" not in text


async def test_folder_routes_speak_the_frontend_contract(
    db: AsyncSession,  # noqa: F811
    session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
) -> None:
    user = await _trial_user(db, email=f"folder-{uuid.uuid4().hex[:8]}@example.com")
    await db.commit()
    app = _app(_NoteGateway(), session_factory, _auth_context(user))
    app.include_router(notes.router, prefix="/api/v1")
    base = "/api/v1/notes"
    async with _client(app) as http:
        assert (await http.get(base)).json()["data"] == {"slug": None, "notes": [], "folders": []}
        made = await http.post(f"{base}/folders", json={"name": "高数", "parent_id": None})
        folder = made.json()["data"]["id"]
        inner = await http.post(f"{base}/folders", json={"name": "极限", "parent_id": folder})
        sub = inner.json()["data"]["id"]
        note = await http.post(base, json={"title": "ε-δ", "body": "", "folder_id": sub})
        assert note.json()["data"]["folder_id"] == sub, note.text
        note_id = note.json()["data"]["id"]
        moved = await http.put(f"{base}/{note_id}/folder", json={"folder_id": folder})
        body = {"name": "极限论", "parent_id": None}
        renamed = await http.put(f"{base}/folders/{sub}", json=body)
        gone = await http.delete(f"{base}/folders/{folder}")
        assert [r.status_code for r in (moved, renamed, gone)] == [200, 200, 200]
        blank = await http.post(f"{base}/folders", json={"name": "  ", "parent_id": None})
        assert blank.status_code == 400
        data = (await http.get(base)).json()["data"]
    assert data["folders"] == [{"id": sub, "name": "极限论", "parent_id": None}]
    assert [n["folder_id"] for n in data["notes"]] == [None]
