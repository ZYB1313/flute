"""Tests for the reserved AI-provider integration.

Nothing in the product calls this yet -- the requirement is to *reserve* a
clean seam so a model can be wired in later from the admin console without
touching business code. These tests pin that seam:

* configuration lives in SiteConfig (hot-editable), not in env, so an operator
  can enable AI without a redeploy;
* ``enabled=false`` (the default) yields a provider that refuses loudly rather
  than one that silently no-ops -- a feature that appears to work but returns
  empty strings is worse than one that errors;
* the OpenAI-compatible provider builds a correctly-shaped request
  (Authorization header, model, messages, sampling params), verified against a
  mock transport so no test reaches a real endpoint;
* the system prompt from config is injected automatically, which is the whole
  convenience: a caller passes only the user turn.

"OpenAI-compatible" is the deliberate choice of protocol: it is the common
denominator for DashScope/Qwen, DeepSeek, Moonshot, Ollama and OpenAI itself,
so one provider covers the realistic options and a new vendor is a base_url.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import ai_service, config_service
from app.services.ai_service import AIDisabled, AIProviderError


def _mock(handler: Any) -> httpx.MockTransport:
    """Wrap a request handler in a mock transport.

    Args:
        handler: callable taking an httpx.Request, returning a Response.

    Returns:
        httpx.MockTransport: injectable as the provider's transport.
    """
    return httpx.MockTransport(handler)


# ---------------------------------------------------------------------------
# configuration loading
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_config_is_disabled_by_default(session: AsyncSession) -> None:
    """An unconfigured site must not have AI silently half-on."""
    config = await ai_service.load_config(session)
    assert config.enabled is False


@pytest.mark.asyncio
async def test_config_reads_every_field_from_site_config(session: AsyncSession) -> None:
    await config_service.set_many(
        session,
        {
            "ai_enabled": True,
            "ai_provider": "openai_compatible",
            "ai_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "ai_api_key": "sk-secret-key",
            "ai_model": "qwen-plus",
            "ai_temperature": 0.3,
            "ai_max_tokens": 2048,
            "ai_system_prompt": "你是知识库助手。",
        },
    )

    config = await ai_service.load_config(session)

    assert config.enabled is True
    assert config.provider == "openai_compatible"
    assert config.base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    # The key is a secret in SiteConfig; load_config must read it in cleartext
    # (server-side) rather than the masked ***set*** placeholder.
    assert config.api_key == "sk-secret-key"
    assert config.model == "qwen-plus"
    assert config.temperature == 0.3
    assert config.max_tokens == 2048
    assert config.system_prompt == "你是知识库助手。"


@pytest.mark.asyncio
async def test_config_falls_back_to_sane_defaults(session: AsyncSession) -> None:
    """A partially-configured site (enabled, key, model) still gets defaults."""
    await config_service.set_many(
        session,
        {"ai_enabled": True, "ai_api_key": "sk-x", "ai_model": "gpt-4o-mini"},
    )
    config = await ai_service.load_config(session)

    assert config.provider == "openai_compatible"
    assert 0.0 <= config.temperature <= 2.0
    assert config.max_tokens > 0


# ---------------------------------------------------------------------------
# provider selection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_disabled_config_builds_a_null_provider(session: AsyncSession) -> None:
    config = await ai_service.load_config(session)
    provider = ai_service.build_provider(config)
    assert isinstance(provider, ai_service.NullProvider)


@pytest.mark.asyncio
async def test_enabled_config_builds_an_openai_compatible_provider(
    session: AsyncSession,
) -> None:
    await config_service.set_many(
        session, {"ai_enabled": True, "ai_api_key": "sk-x", "ai_model": "qwen-plus"}
    )
    config = await ai_service.load_config(session)
    provider = ai_service.build_provider(config)
    assert isinstance(provider, ai_service.OpenAICompatibleProvider)


# ---------------------------------------------------------------------------
# provider behaviour
# ---------------------------------------------------------------------------


async def test_null_provider_refuses_loudly() -> None:
    provider = ai_service.NullProvider()
    with pytest.raises(AIDisabled):
        await provider.complete([{"role": "user", "content": "hi"}])


async def test_openai_provider_builds_a_correct_request() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["auth"] = request.headers.get("authorization")
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "你好"}}]},
        )

    config = ai_service.AIConfig(
        enabled=True,
        provider="openai_compatible",
        base_url="https://api.example.com/v1",
        api_key="sk-secret",
        model="test-model",
        temperature=0.5,
        max_tokens=100,
        system_prompt="你是助手。",
    )
    provider = ai_service.OpenAICompatibleProvider(config, transport=_mock(handler))

    reply = await provider.complete([{"role": "user", "content": "在吗"}])

    assert reply == "你好"
    assert captured["auth"] == "Bearer sk-secret"
    assert captured["url"] == "https://api.example.com/v1/chat/completions"
    assert captured["body"]["model"] == "test-model"
    assert captured["body"]["temperature"] == 0.5
    assert captured["body"]["max_tokens"] == 100
    # The configured system prompt is injected ahead of the caller's turn.
    assert captured["body"]["messages"][0] == {"role": "system", "content": "你是助手。"}
    assert captured["body"]["messages"][-1] == {"role": "user", "content": "在吗"}


async def test_openai_provider_does_not_duplicate_an_explicit_system_message() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    config = ai_service.AIConfig(
        enabled=True,
        provider="openai_compatible",
        base_url="https://api.example.com/v1",
        api_key="sk-secret",
        model="m",
        system_prompt="默认系统提示",
    )
    provider = ai_service.OpenAICompatibleProvider(config, transport=_mock(handler))

    await provider.complete(
        [
            {"role": "system", "content": "调用方自定义"},
            {"role": "user", "content": "hi"},
        ]
    )

    system_messages = [m for m in captured["body"]["messages"] if m["role"] == "system"]
    assert len(system_messages) == 1
    assert system_messages[0]["content"] == "调用方自定义"


async def test_openai_provider_normalises_a_trailing_slash_base_url() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    config = ai_service.AIConfig(
        enabled=True,
        provider="openai_compatible",
        base_url="https://api.example.com/v1/",  # trailing slash
        api_key="sk",
        model="m",
    )
    provider = ai_service.OpenAICompatibleProvider(config, transport=_mock(handler))
    await provider.complete([{"role": "user", "content": "hi"}])

    # Must not produce a double slash in the path.
    assert captured["url"] == "https://api.example.com/v1/chat/completions"


async def test_openai_provider_surfaces_an_upstream_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid api key"}})

    config = ai_service.AIConfig(
        enabled=True, provider="openai_compatible", base_url="https://x/v1",
        api_key="bad", model="m",
    )
    provider = ai_service.OpenAICompatibleProvider(config, transport=_mock(handler))
    with pytest.raises(AIProviderError):
        await provider.complete([{"role": "user", "content": "hi"}])


async def test_openai_provider_surfaces_a_malformed_response() -> None:
    """A 200 with no choices is a provider bug; it must not return ''."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": "shape"})

    config = ai_service.AIConfig(
        enabled=True, provider="openai_compatible", base_url="https://x/v1",
        api_key="k", model="m",
    )
    provider = ai_service.OpenAICompatibleProvider(config, transport=_mock(handler))
    with pytest.raises(AIProviderError):
        await provider.complete([{"role": "user", "content": "hi"}])


# ---------------------------------------------------------------------------
# facade
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_facade_complete_raises_when_disabled(session: AsyncSession) -> None:
    service = ai_service.AIService()
    with pytest.raises(AIDisabled):
        await service.complete(session, [{"role": "user", "content": "hi"}])


@pytest.mark.asyncio
async def test_facade_complete_uses_the_configured_provider(
    session: AsyncSession,
) -> None:
    await config_service.set_many(
        session,
        {
            "ai_enabled": True,
            "ai_base_url": "https://api.example.com/v1",
            "ai_api_key": "sk-secret",
            "ai_model": "qwen-plus",
        },
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "门面回复"}}]}
        )

    service = ai_service.AIService()
    reply = await service.complete(
        session, [{"role": "user", "content": "hi"}], transport=_mock(handler)
    )
    assert reply == "门面回复"


def test_singleton_can_be_reset() -> None:
    a = ai_service.get_ai_service()
    b = ai_service.get_ai_service()
    assert a is b
    ai_service.reset_ai_service()
    c = ai_service.get_ai_service()
    assert c is not a
