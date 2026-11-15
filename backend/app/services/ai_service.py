"""Reserved AI-provider integration.

Nothing in the product calls this yet. The requirement is to leave a clean seam
so a large model can be wired in later -- from the admin console, without a
redeploy and without touching business code. This module is that seam.

WHY THIS SHAPE
--------------
It mirrors :mod:`app.services.email` exactly, because that module already
solved the same problem (one facade, pluggable transports, credentials in
config) and operators will expect AI to behave the same way:

* **Configuration lives in SiteConfig**, not env. ``ai_enabled``, ``ai_base_url``
  and friends are admin-editable, so turning AI on is a config change. The API
  key is a secret key (masked in the admin API, read in cleartext only here).
* **An abstract provider** with one real implementation and one null one. The
  null provider is what ``ai_enabled=false`` builds, and it *raises* rather than
  returning empty strings -- a feature that silently returns "" is far worse
  than one that says "not configured", because the silent version gets shipped.
* **The OpenAI-compatible protocol** as the only real provider. It is the common
  denominator for DashScope/Qwen, DeepSeek, Moonshot, Kimi, Ollama and OpenAI
  itself, so one implementation covers the realistic options and adding a
  vendor is a base URL, not a new class.

SECURITY NOTES
--------------
The API key is sent only to the configured ``base_url``. An operator who
misconfigures that URL would send their key elsewhere, which is why the admin
form shows the URL next to the key field. The key is never logged: the client
logs error *classes*, not messages, following the same habit as the afdian
client.

Timeouts are bounded (10s connect / 60s read) because a model call is the
slowest thing this service does and a hung upstream must not tie up a request
worker indefinitely. Streaming is deliberately not implemented yet: it changes
the return type from ``str`` to an async iterator and every call site with it.
Adding it later means a new method, not a change to :meth:`AIProvider.complete`.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import config_service

__all__ = [
    "AIConfig",
    "AIDisabled",
    "AIProvider",
    "AIProviderError",
    "AIService",
    "Message",
    "NullProvider",
    "OpenAICompatibleProvider",
    "build_provider",
    "get_ai_service",
    "load_config",
    "reset_ai_service",
]

logger = logging.getLogger("kbsite.ai")

#: A chat message: ``{"role": "system"|"user"|"assistant", "content": str}``.
Message = dict[str, str]

#: The only protocol implemented. Kept as a constant so a future provider can
#: be added by name rather than by editing a string in two places.
PROVIDER_OPENAI_COMPATIBLE = "openai_compatible"

_CONNECT_TIMEOUT = 10.0
_READ_TIMEOUT = 60.0


class AIProviderError(RuntimeError):
    """The provider could not produce a completion.

    Carries a generic message; the underlying exception (which may embed the
    base URL or a truncated key) is logged, never raised to a caller.
    """


class AIDisabled(AIProviderError):
    """AI is switched off in site configuration.

    A distinct type so a caller can tell "you have not turned this on" apart
    from "the model call failed" and show the right message.
    """


@dataclass(slots=True)
class AIConfig:
    """Everything needed to talk to a model provider.

    Attributes:
        enabled: master switch. When False, :func:`build_provider` returns a
            :class:`NullProvider`.
        provider: protocol name. Only ``openai_compatible`` is implemented;
            an unknown value falls back to it with a warning, because the
            alternative (refusing to start) would break a site whose operator
            typed ``openai`` into the admin form.
        base_url: API root, e.g. ``https://dashscope.aliyuncs.com/compatible-mode/v1``.
        api_key: bearer credential. Secret.
        model: model identifier passed to the provider.
        temperature: sampling temperature, clamped by the provider.
        max_tokens: completion token budget.
        system_prompt: injected ahead of the caller's messages, so every
            feature shares one persona without repeating it at each call site.
    """

    enabled: bool = False
    provider: str = PROVIDER_OPENAI_COMPATIBLE
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    temperature: float = 0.7
    max_tokens: int = 1024
    system_prompt: str = ""

    @property
    def is_usable(self) -> bool:
        """Whether this configuration could actually make a call.

        Returns:
            bool: True when enabled and the three mandatory fields are present.
        """
        return bool(self.enabled and self.base_url and self.api_key and self.model)


async def load_config(session: AsyncSession) -> AIConfig:
    """Read the AI configuration out of SiteConfig.

    Uses :func:`app.services.config_service.get_secret` for the key so it gets
    the cleartext value rather than the ``***set***`` mask the admin API shows.

    Args:
        session: database session.

    Returns:
        AIConfig: the stored configuration with defaults filled in.
    """
    temperature = await config_service.get_config(session, "ai_temperature")
    max_tokens = await config_service.get_config(session, "ai_max_tokens")

    return AIConfig(
        enabled=bool(await config_service.get_config(session, "ai_enabled", default=False)),
        provider=str(
            await config_service.get_config(
                session, "ai_provider", default=PROVIDER_OPENAI_COMPATIBLE
            )
            or PROVIDER_OPENAI_COMPATIBLE
        ),
        base_url=str(await config_service.get_config(session, "ai_base_url", default="") or ""),
        # Secret: read through get_secret, which never masks.
        api_key=str(await config_service.get_secret(session, "ai_api_key") or ""),
        model=str(await config_service.get_config(session, "ai_model", default="") or ""),
        temperature=_clamp_float(temperature, low=0.0, high=2.0, fallback=0.7),
        max_tokens=int(_clamp_float(max_tokens, low=1.0, high=128000.0, fallback=1024.0)),
        system_prompt=str(
            await config_service.get_config(session, "ai_system_prompt", default="") or ""
        ),
    )


def _clamp_float(value: Any, *, low: float, high: float, fallback: float) -> float:
    """Coerce a config value to a float inside a range.

    Args:
        value: the stored value, of unknown type.
        low: minimum.
        high: maximum.
        fallback: used when the value is absent or unparseable.

    Returns:
        float: a usable value. Never raises: a mistyped number in the admin
        form must not break every AI call.
    """
    if value is None:
        return fallback
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, number))


class AIProvider(ABC):
    """One way of talking to a model."""

    @abstractmethod
    async def complete(self, messages: list[Message]) -> str:
        """Produce one completion.

        Args:
            messages: the conversation so far, oldest first.

        Returns:
            str: the assistant's reply text.

        Raises:
            AIProviderError: the call failed or the provider is not configured.
        """


class NullProvider(AIProvider):
    """The provider used while AI is switched off.

    Raises rather than returning an empty string. An empty string would let a
    half-wired feature ship and appear to work, which is the outcome this class
    exists to prevent.
    """

    async def complete(self, messages: list[Message]) -> str:
        """Refuse, because AI is disabled.

        Args:
            messages: unused.

        Raises:
            AIDisabled: always.
        """
        raise AIDisabled("AI 功能尚未在站点配置中启用")


class OpenAICompatibleProvider(AIProvider):
    """Provider for any ``/chat/completions``-compatible endpoint.

    The transport is injectable so tests can assert on the exact request built
    -- headers, URL, sampling parameters -- without reaching a real endpoint.
    """

    def __init__(
        self,
        config: AIConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Build a provider for one configuration.

        Args:
            config: provider settings.
            transport: httpx transport override, for tests.
        """
        self._config = config
        self._transport = transport

    @property
    def _endpoint(self) -> str:
        """The chat-completions URL, with no doubled slash.

        Returns:
            str: base URL plus the path. A trailing slash on the configured
            base is stripped, because operators paste both forms and
            ``//chat/completions`` is rejected by some gateways.
        """
        base = (self._config.base_url or "").rstrip("/")
        return f"{base}/chat/completions"

    def _build_messages(self, messages: list[Message]) -> list[Message]:
        """Prepend the configured system prompt unless the caller set one.

        Args:
            messages: the caller's conversation.

        Returns:
            list[Message]: messages with at most one leading system turn. A
            caller-supplied system message wins, because a feature that needs a
            specific persona should not be overridden by the site default.
        """
        prompt = (self._config.system_prompt or "").strip()
        if not prompt:
            return list(messages)
        if messages and messages[0].get("role") == "system":
            return list(messages)
        return [{"role": "system", "content": prompt}, *messages]

    async def complete(self, messages: list[Message]) -> str:
        """Call the provider and return the assistant's text.

        Args:
            messages: the conversation, oldest first.

        Returns:
            str: the reply text.

        Raises:
            AIDisabled: the configuration is incomplete.
            AIProviderError: transport failure, non-2xx status, or a response
            whose shape is not understood.
        """
        config = self._config
        if not config.is_usable:
            raise AIDisabled("AI 配置不完整：需要接口地址、密钥与模型名称")

        payload: dict[str, Any] = {
            "model": config.model,
            "messages": self._build_messages(messages),
            "temperature": config.temperature,
            "max_tokens": config.max_tokens,
        }

        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(_READ_TIMEOUT, connect=_CONNECT_TIMEOUT),
            "headers": {"Authorization": f"Bearer {config.api_key}"},
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                response = await client.post(self._endpoint, json=payload)
                response.raise_for_status()
                body = response.json()
        except httpx.HTTPError as exc:
            # Log the class name only: an httpx error string can embed the URL,
            # and the response body may echo back the Authorization header.
            logger.error("AI 请求失败: %s", exc.__class__.__name__)
            raise AIProviderError("AI 服务调用失败，请稍后重试") from exc

        return self._extract_reply(body)

    @staticmethod
    def _extract_reply(body: Any) -> str:
        """Pull the assistant text out of a chat-completions response.

        Args:
            body: the decoded JSON response.

        Returns:
            str: the completion text.

        Raises:
            AIProviderError: the shape is not recognised. Returning "" here
            would hide a provider incompatibility behind a blank reply.
        """
        if not isinstance(body, dict):
            raise AIProviderError("AI 服务返回了无法解析的内容")

        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            # Some gateways report an error inside a 200 body. Surface their
            # message when there is one, since it is usually actionable
            # ("model not found", "quota exceeded").
            error = body.get("error")
            detail = error.get("message") if isinstance(error, dict) else None
            raise AIProviderError(f"AI 服务未返回结果：{detail or '响应格式未知'}")

        first = choices[0]
        if not isinstance(first, dict):
            raise AIProviderError("AI 服务返回了无法解析的内容")

        # Bind to a local before the isinstance check: indexing a dict whose
        # value type is Any yields Any, and mypy (correctly) refuses to let an
        # Any escape a function declared to return str. Narrowing a named local
        # is what makes the type real rather than asserted.
        message = first.get("message")
        if isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, str):
                return content

        # Some providers put the text directly on the choice.
        text = first.get("text")
        if isinstance(text, str):
            return text

        raise AIProviderError("AI 服务返回了无法解析的内容")


def build_provider(
    config: AIConfig, *, transport: httpx.AsyncBaseTransport | None = None
) -> AIProvider:
    """Select a provider from configuration.

    Args:
        config: the loaded configuration.
        transport: httpx transport override, for tests.

    Returns:
        AIProvider: a :class:`NullProvider` when AI is off, otherwise the
        provider named by the configuration.
    """
    if not config.enabled:
        return NullProvider()

    if config.provider != PROVIDER_OPENAI_COMPATIBLE:
        # Unknown protocol: fall back rather than fail. The realistic case is an
        # operator typing "openai" or "qwen" into the form, and refusing to work
        # would be a worse outcome than using the protocol those names imply.
        logger.warning(
            "未知 AI provider %r，回退到 %s", config.provider, PROVIDER_OPENAI_COMPATIBLE
        )

    return OpenAICompatibleProvider(config, transport=transport)


class AIService:
    """Facade over configuration loading and provider selection.

    Callers get one object and one method; where the credentials come from and
    which protocol is used stay behind it. Configuration is read per call rather
    than cached, so an admin flipping ``ai_enabled`` takes effect immediately --
    the same hot-reload behaviour the rest of SiteConfig has.
    """

    async def complete(
        self,
        session: AsyncSession,
        messages: list[Message],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> str:
        """Produce one completion using the configured provider.

        Args:
            session: database session, to read configuration.
            messages: the conversation, oldest first.
            transport: httpx transport override, for tests.

        Returns:
            str: the assistant's reply.

        Raises:
            AIDisabled: AI is off or incompletely configured.
            AIProviderError: the call failed.
        """
        config = await load_config(session)
        provider = build_provider(config, transport=transport)
        return await provider.complete(messages)

    async def is_enabled(self, session: AsyncSession) -> bool:
        """Whether AI is switched on and configured well enough to call.

        Lets a UI hide AI affordances instead of showing a button that errors.

        Args:
            session: database session.

        Returns:
            bool: True when a call would reach a provider.
        """
        config = await load_config(session)
        return config.is_usable


_service: AIService | None = None


def get_ai_service() -> AIService:
    """Return the process-wide AI service.

    Returns:
        AIService: shared instance.
    """
    global _service
    if _service is None:
        _service = AIService()
    return _service


def reset_ai_service() -> None:
    """Drop the cached service so tests can rebuild it."""
    global _service
    _service = None
