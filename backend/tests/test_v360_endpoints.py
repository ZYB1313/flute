"""v3.6.0 端点：Excel 建库与颗粒度的上传契约、一步多式子逐个判定。"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.self_build import ParseJob
from app.models.solve import SolveStep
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
