"""v1.6 需求7 门禁：自建库上传不再吃 1MB 默认帽（413 根因）。

中间件按 Content-Length 预判：白名单路径放到大上传上限，其余路径仍受
小默认帽。正反对照：普通 JSON 端点带大 body 必须仍 413，证明放行不是
把整个限制撤了。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.middleware.body_limit import BodyLimitMiddleware


def _app() -> FastAPI:
    """Build a minimal app with the middleware and two echo routes."""
    application = FastAPI()
    application.add_middleware(
        BodyLimitMiddleware,
        settings=Settings(max_body_mb=1, max_upload_mb=200),
    )

    @application.post("/api/v1/self-build/jobs")
    async def self_build() -> dict[str, str]:
        return {"ok": "1"}

    @application.post("/api/v1/learning/spaces/x/quiz/submit")
    async def ordinary() -> dict[str, str]:
        return {"ok": "1"}

    return application


@pytest.mark.asyncio
async def test_self_build_upload_5mb_passes_middleware() -> None:
    """5MB 的自建库上传声明长度 → 放行（原来 1MB 帽直接 413）。"""
    async with AsyncClient(
        transport=ASGITransport(app=_app()), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/v1/self-build/jobs",
            content=b"x" * 1024,
            headers={"Content-Length": str(5 * 1024 * 1024)},
        )
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_ordinary_endpoint_big_body_still_413() -> None:
    """正对照：普通端点带 5MB 声明长度仍 413（限制没被整体撤掉）。"""
    async with AsyncClient(
        transport=ASGITransport(app=_app()), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/v1/learning/spaces/x/quiz/submit",
            content=b"x" * 1024,
            headers={"Content-Length": str(5 * 1024 * 1024)},
        )
    assert response.status_code == 413
    assert response.json()["msg"]


@pytest.mark.asyncio
async def test_self_build_over_upload_cap_still_413() -> None:
    """超过统一上传上限（200MB）仍 413，端点另有真实大小校验。"""
    async with AsyncClient(
        transport=ASGITransport(app=_app()), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/v1/self-build/jobs",
            content=b"x" * 1024,
            headers={"Content-Length": str(201 * 1024 * 1024)},
        )
    assert response.status_code == 413
