"""v2.5.0 project-book cloud sync and blocker coaching helpers."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, Conflict
from app.models.enums import UserRole, UserStatus
from app.models.user import User
from app.services import project_workspace_service
from app.services.ai_gateway.stream import TimeoutPolicy, UpstreamClient, sse_delta, sse_done
from app.services.project_coach_service import build_project_coach_messages
from tests.test_ai_gateway_stream import FakeUpstream, _channel


def _project(title: str = "电赛电源设计") -> dict:
    return {
        "id": "proj-1",
        "title": title,
        "source": "课程设计",
        "blockers": [
            {
                "id": "blk-1",
                "title": "输出纹波压不下来",
                "source": "电源实验",
                "status": "asking",
                "work": "尝试增大输出电容，但纹波仍偏大",
                "nextStep": "检查电感饱和电流",
                "refs": ["纹波 · 电力电子"],
                "createdAt": "2026-12-20T10:00:00Z",
            }
        ],
        "ideas": [
            {
                "id": "idea-1",
                "title": "先区分低频纹波与高频尖峰",
                "content": "用示波器分别观察工频纹波和开关尖峰，再决定改电容还是改布局。",
                "blockerId": "blk-1",
                "createdAt": "2026-12-20T10:05:00Z",
            }
        ],
        "log": [{"id": "log-1", "at": "2026-12-20T10:00:00Z", "text": "创建项目"}],
        "createdAt": "2026-12-20T10:00:00Z",
    }


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


@pytest.mark.asyncio
async def test_workspace_empty_create_update_and_idea_roundtrip(session: AsyncSession) -> None:
    user = await _user(session, "workspace-owner@example.com")
    empty = await project_workspace_service.get_project_workspace(session, user_id=user.id)
    assert empty == {"projects": [], "revision": 0, "updated_at": None}

    raw = _project()
    raw["unknownClientField"] = "discard me"
    first = await project_workspace_service.save_project_workspace(
        session, user_id=user.id, projects=[raw], expected_revision=0
    )
    assert first["revision"] == 1
    assert first["projects"][0]["ideas"][0]["content"].startswith("用示波器")
    assert "unknownClientField" not in first["projects"][0]

    loaded = await project_workspace_service.get_project_workspace(session, user_id=user.id)
    assert loaded["revision"] == 1
    assert loaded["projects"][0]["blockers"][0]["status"] == "asking"

    changed = _project("电赛电源设计 v2")
    second = await project_workspace_service.save_project_workspace(
        session, user_id=user.id, projects=[changed], expected_revision=1
    )
    assert second["revision"] == 2
    assert second["projects"][0]["title"] == "电赛电源设计 v2"


@pytest.mark.asyncio
async def test_workspace_rejects_stale_revision_and_isolates_accounts(
    session: AsyncSession,
) -> None:
    owner = await _user(session, "workspace-a@example.com")
    other = await _user(session, "workspace-b@example.com")
    await project_workspace_service.save_project_workspace(
        session, user_id=owner.id, projects=[_project()], expected_revision=0
    )
    with pytest.raises(Conflict):
        await project_workspace_service.save_project_workspace(
            session,
            user_id=owner.id,
            projects=[_project("旧设备覆盖")],
            expected_revision=0,
        )
    assert (await project_workspace_service.get_project_workspace(session, user_id=other.id)) == {
        "projects": [],
        "revision": 0,
        "updated_at": None,
    }
    still = await project_workspace_service.get_project_workspace(session, user_id=owner.id)
    assert still["projects"][0]["title"] == "电赛电源设计"


@pytest.mark.asyncio
async def test_workspace_validation_rejects_bad_snapshot(session: AsyncSession) -> None:
    user = await _user(session, "workspace-bad@example.com")
    bad_status = _project()
    bad_status["blockers"][0]["status"] = "hacked"
    with pytest.raises(BadRequest):
        await project_workspace_service.save_project_workspace(
            session, user_id=user.id, projects=[bad_status], expected_revision=0
        )
    duplicate = [_project(), _project("另一个同名 id")]
    with pytest.raises(BadRequest):
        project_workspace_service.clean_project_snapshot(duplicate)
    bad_id = _project()
    bad_id["id"] = "bad id with spaces"
    with pytest.raises(BadRequest):
        project_workspace_service.clean_project_snapshot([bad_id])


def test_coach_prompt_is_blocker_scoped_and_trims_history() -> None:
    blocker = _project()["blockers"][0]
    history = [
        {"role": "user" if index % 2 == 0 else "assistant", "content": f"第{index}轮"}
        for index in range(17)
    ]
    messages = build_project_coach_messages(
        project_title="电赛电源设计",
        project_source="课程设计",
        blocker={**blocker, "next_step": blocker["nextStep"]},
        history=history,
    )
    assert len(messages) == 13  # system + last 12 turns
    assert "输出纹波压不下来" in messages[0]["content"]
    assert "尝试增大输出电容" in messages[0]["content"]
    assert "上下文边界" in messages[0]["content"]
    assert messages[-1] == {"role": "user", "content": "第16轮"}
    with pytest.raises(ValueError):
        build_project_coach_messages(
            project_title="x",
            project_source="",
            blocker=blocker,
            history=[{"role": "assistant", "content": "不能以助手结束"}],
        )


@pytest.mark.asyncio
async def test_deepseek_thinking_uses_provider_field_not_enable_thinking() -> None:
    fast = TimeoutPolicy(connect=1.0, first_byte=0.05, total=0.30)
    channel = _channel(model="deepseek-flash")
    channel.provider = "deepseek"
    upstream = FakeUpstream(script=(sse_delta("ok"), sse_done()))
    client = UpstreamClient(transport=upstream.transport(), policy=fast)
    events = [
        event
        async for event in client.stream(
            channel, messages=[{"role": "user", "content": "hi"}], enable_thinking=False
        )
    ]
    assert events
    assert upstream.bodies[0]["thinking"] == {"type": "disabled"}
    assert "enable_thinking" not in upstream.bodies[0]

    # v3.4.0：智谱也只认 thinking.type；原断言钉的正是「思考没关掉」的旧行为。
    zhipu = _channel(model="glm-4.7-flash")
    zhipu.provider = "zhipu"
    upstream_z = FakeUpstream(script=(sse_delta("ok"), sse_done()))
    zclient = UpstreamClient(transport=upstream_z.transport(), policy=fast)
    _ = [
        event
        async for event in zclient.stream(
            zhipu, messages=[{"role": "user", "content": "hi"}], enable_thinking=False
        )
    ]
    assert upstream_z.bodies[0]["thinking"] == {"type": "disabled"}
    assert "enable_thinking" not in upstream_z.bodies[0]
