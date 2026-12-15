"""v1.2.4 J：自建库模型池、繁忙度分配与可配并发上限。

每条用例钉住一个行为，且先于实现存在（TDD RED）：

1. build_config 读出 selfbuild_model_pool / selfbuild_max_concurrency，
   非法值兜底（空池回退单模型、并发钳制 1-8）。
2. pick_pool_model 按「在途数/权重」选最空闲模型，跳过冷却中的模型；
   全冷却或空池返回 None。
3. call_pooled_model 把调用路由到池内模型；429/空回复让该模型进入冷却；
   空池回退主通道（兼容既有单模型部署）。
4. 并发闸门：Redis 计数限制同时进行的模型调用数（跨任务）；
   Redis 不可用时放行（fail-open，不阻塞建库）。
5. vision_transcribe_batch 走池通道而非写死单模型。
6. GET /self-build/quota 返回 parse_engine，供用户端展示当前解析模式。

全部打桩：不打真实 AI、不联网；Redis 用假客户端。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.main import create_app
from app.models.enums import UserRole, UserStatus
from app.models.user import User
from app.services import config_service, mineru_client, self_build_service

_PREFIX = "/api/v1"


def _config(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "model": "qwen3.8-flash",
        "base_url": "https://dashscope.example/compatible-mode/v1",
        "api_key": "sk-test",
        "vision": True,
        "split_pages": 200,
        "engine": "vision",
    }
    base.update(overrides)
    return base


class _FakeRedis:
    """内存版 Redis：只实现闸门用到的 incr/decr/expire/set。"""

    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    async def incr(self, key: str) -> int:
        self.store[key] = int(self.store.get(key, 0)) + 1
        return int(self.store[key])

    async def decr(self, key: str) -> int:
        self.store[key] = int(self.store.get(key, 0)) - 1
        return int(self.store[key])

    async def expire(self, key: str, ttl: int) -> bool:
        return True

    async def delete(self, key: str) -> int:
        return 1 if self.store.pop(key, None) is not None else 0

    async def set(self, key: str, value: Any) -> bool:
        self.store[key] = value
        return True


class _FakeCache:
    def __init__(self, client: Any) -> None:
        self.client = client

    def key(self, *parts: str) -> str:
        return ":".join(("kbsite", *parts))


@pytest.fixture(autouse=True)
def _isolated_pool_state(monkeypatch: pytest.MonkeyPatch):
    """每条用例独立的池状态与假 Redis（默认无 Redis=fail-open）。"""
    monkeypatch.setattr(self_build_service, "_POOL_STATE", {}, raising=False)
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _FakeCache(None), raising=False
    )


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client
    app.dependency_overrides.clear()


async def _auth(client: AsyncClient, session: AsyncSession, email: str) -> dict[str, str]:
    existing = await session.scalar(select(User.id).where(User.email == email))
    if existing is None:
        session.add(User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE))
        await session.flush()
    sent = await client.post(
        f"{_PREFIX}/auth/send-code", json={"email": email, "purpose": "login"}
    )
    assert sent.status_code == 200, sent.text
    code = sent.json()["data"]["dev_code"]
    login = await client.post(
        f"{_PREFIX}/auth/login", json={"email": email, "code": code}
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['data']['access_token']}"}


# ---------------------------------------------------------------------------
# 1. build_config：池与并发键
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_build_config_reads_pool_and_concurrency(session: AsyncSession) -> None:
    await config_service.set_config(
        session,
        "selfbuild_model_pool",
        [{"model": "qwen3.8-flash", "weight": 2}, {"model": "qwen-vl-max"}],
    )
    await config_service.set_config(session, "selfbuild_max_concurrency", 3)
    await session.commit()

    cfg = await self_build_service.build_config(session)
    assert len(cfg["pool"]) == 2
    assert cfg["pool"][0]["model"] == "qwen3.8-flash"
    assert cfg["pool"][0]["weight"] == 2
    assert cfg["pool"][1]["weight"] == 1, "缺省权重应为 1"
    assert cfg["max_concurrency"] == 3


@pytest.mark.asyncio
async def test_build_config_pool_defaults_and_clamps(session: AsyncSession) -> None:
    # 未配置：空池 + 并发 1（完全兼容现状）
    cfg = await self_build_service.build_config(session)
    assert cfg["pool"] == []
    assert cfg["max_concurrency"] == 1

    # 非法池（混入坏条目）与越界并发：过滤 + 钳制
    await config_service.set_config(
        session,
        "selfbuild_model_pool",
        [{"model": "  "}, "not-a-dict", {"model": "ok-model", "weight": "bad"}],
    )
    await config_service.set_config(session, "selfbuild_max_concurrency", 99)
    await session.commit()
    cfg = await self_build_service.build_config(session)
    assert [e["model"] for e in cfg["pool"]] == ["ok-model"]
    assert cfg["pool"][0]["weight"] == 1
    assert cfg["max_concurrency"] == 8, "并发上限应钳制到 8"

    await config_service.set_config(session, "selfbuild_max_concurrency", 0)
    await session.commit()
    cfg = await self_build_service.build_config(session)
    assert cfg["max_concurrency"] == 1, "并发下限应为 1"


# ---------------------------------------------------------------------------
# 2. pick_pool_model：繁忙度分配
# ---------------------------------------------------------------------------


def test_pick_prefers_less_busy_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        self_build_service,
        "_POOL_STATE",
        {"m1": {"inflight": 2, "cooldown_until": 0.0}},
        raising=False,
    )
    pool = [{"model": "m1", "weight": 1}, {"model": "m2", "weight": 1}]
    picked = self_build_service.pick_pool_model(pool)
    assert picked is not None and picked["model"] == "m2"


def test_pick_weight_offsets_load(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        self_build_service,
        "_POOL_STATE",
        {
            "m1": {"inflight": 2, "cooldown_until": 0.0},
            "m2": {"inflight": 1, "cooldown_until": 0.0},
        },
        raising=False,
    )
    pool = [{"model": "m1", "weight": 4}, {"model": "m2", "weight": 1}]
    picked = self_build_service.pick_pool_model(pool)
    assert picked is not None and picked["model"] == "m1", "2/4 < 1/1，权重高者应承接"


def test_pick_skips_cooling_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        self_build_service,
        "_POOL_STATE",
        {"m1": {"inflight": 0, "cooldown_until": time.monotonic() + 60}},
        raising=False,
    )
    pool = [{"model": "m1"}, {"model": "m2"}]
    picked = self_build_service.pick_pool_model(pool)
    assert picked is not None and picked["model"] == "m2"


def test_pick_all_cooling_or_empty_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    assert self_build_service.pick_pool_model([]) is None
    monkeypatch.setattr(
        self_build_service,
        "_POOL_STATE",
        {
            "m1": {"inflight": 0, "cooldown_until": time.monotonic() + 60},
            "m2": {"inflight": 0, "cooldown_until": time.monotonic() + 60},
        },
        raising=False,
    )
    assert self_build_service.pick_pool_model([{"model": "m1"}, {"model": "m2"}]) is None


# ---------------------------------------------------------------------------
# 3. call_pooled_model：路由、冷却、回退
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pooled_call_routes_to_pool_model(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def fake_call(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        seen.update(kwargs)
        return "ok", 7, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake_call)
    cfg = _config(pool=[{"model": "pool-model", "weight": 1}], max_concurrency=2)
    async with httpx.AsyncClient() as client:
        text, tokens, err = await self_build_service.call_pooled_model(
            client, config=cfg, messages=[{"role": "user", "content": "hi"}]
        )
    assert err is None and text == "ok" and tokens == 7
    assert seen["model"] == "pool-model", "应调用池内模型而非主通道模型"
    assert seen["base_url"] == cfg["base_url"], "池条目未带地址时继承主通道"
    assert seen["api_key"] == cfg["api_key"]


@pytest.mark.asyncio
async def test_pooled_call_empty_pool_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def fake_call(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        seen.update(kwargs)
        return "ok", 1, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake_call)
    cfg = _config()  # 无 pool 键：旧部署/旧测试夹具
    async with httpx.AsyncClient() as client:
        text, _tokens, err = await self_build_service.call_pooled_model(
            client, config=cfg, messages=[]
        )
    assert err is None and text == "ok"
    assert seen["model"] == "qwen3.8-flash"


@pytest.mark.asyncio
async def test_rate_limited_cools_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    # v2.0.6（需求⑧）行为变更：恒限流时调用内立即把任务分发给其余条目，
    # 全部失败后回退主通道一次；每个被试过的池条目都进入冷却。
    seen: list[str] = []

    async def fake_call(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        seen.append(str(kwargs["model"]))
        return "", 0, mineru_client.PARSE_ERRORS["rate_limited"]

    monkeypatch.setattr(self_build_service, "call_build_model", fake_call)
    pool = [{"model": "m1"}, {"model": "m2"}]
    cfg = _config(pool=pool, max_concurrency=2)
    async with httpx.AsyncClient() as client:
        _text, _tokens, err = await self_build_service.call_pooled_model(
            client, config=cfg, messages=[]
        )
    assert err is not None and err.code == "rate_limited"
    assert seen == ["m1", "m2", "qwen3.8-flash"], "失败应立即换条目，试尽再回退主通道"
    for label in ("m1", "m2"):
        state = self_build_service._POOL_STATE[label]
        assert state["cooldown_until"] > time.monotonic(), "被限流的模型应进入冷却"
        assert state["inflight"] == 0, "调用结束后在途计数必须归零"
    assert self_build_service.pick_pool_model(pool) is None, "全冷却时挑选应为空"


# ---------------------------------------------------------------------------
# 4. 并发闸门
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gate_limits_concurrent_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRedis()
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _FakeCache(fake), raising=False
    )
    active = 0
    peak = 0

    async def fake_call(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return "ok", 1, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake_call)
    cfg = _config(pool=[{"model": "m1"}], max_concurrency=1)
    async with httpx.AsyncClient() as client:
        results = await asyncio.gather(
            *[
                self_build_service.call_pooled_model(client, config=cfg, messages=[])
                for _ in range(3)
            ]
        )
    assert all(err is None for _t, _u, err in results)
    assert peak == 1, "并发上限 1 时同一时刻只能有一个模型调用"
    assert int(fake.store.get("kbsite:selfbuild:model_slots", 0)) == 0, "槽位必须全部归还"


@pytest.mark.asyncio
async def test_gate_fail_open_without_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    # autouse 夹具已把 get_cache 设为 client=None（Redis 不可用）
    async def fake_call(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        await asyncio.sleep(0.01)
        return "ok", 1, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake_call)
    cfg = _config(pool=[{"model": "m1"}], max_concurrency=1)
    async with httpx.AsyncClient() as client:
        results = await asyncio.gather(
            *[
                self_build_service.call_pooled_model(client, config=cfg, messages=[])
                for _ in range(3)
            ]
        )
    assert all(err is None for _t, _u, err in results), "Redis 不可用不得阻塞建库"


# ---------------------------------------------------------------------------
# 5. 视觉转写走池通道
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_vision_batch_routes_through_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def fake_pooled(
        client: Any, *, config: Any, messages: Any, max_tokens: int = 0,
        should_cancel: Any = None, usage_sink: dict[str, int] | None = None,
    ):
        seen["config"] = config
        return json.dumps({"pages": [{"page": 1, "markdown": "# 一"}]}), 5, None

    async def legacy_must_not_run(client: Any, **kwargs: Any):
        raise AssertionError("视觉转写应走池通道，不应直连单模型")

    monkeypatch.setattr(
        self_build_service, "call_pooled_model", fake_pooled, raising=False
    )
    monkeypatch.setattr(self_build_service, "call_build_model", legacy_must_not_run)
    cfg = _config(pool=[{"model": "m1"}], max_concurrency=2)
    async with httpx.AsyncClient() as client:
        pages, tokens, err = await self_build_service.vision_transcribe_batch(
            client, config=cfg, pages=[b"png-bytes"], first_page=1
        )
    assert err is None and pages == ["# 一"] and tokens == 5
    assert seen["config"] is cfg


# ---------------------------------------------------------------------------
# 6. quota 暴露当前解析模式
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_quota_exposes_parse_engine(
    session: AsyncSession, client: AsyncClient
) -> None:
    email = f"sb-pool-{uuid.uuid4().hex[:8]}@example.com"
    headers = await _auth(client, session, email)
    await config_service.set_config(session, "selfbuild_parse_engine", "mineru_vision")
    await session.commit()
    resp = await client.get(f"{_PREFIX}/self-build/quota", headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["parse_engine"] == "mineru_vision", "用户端需要知道当前解析模式"
