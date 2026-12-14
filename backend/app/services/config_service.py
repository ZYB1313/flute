"""Site configuration service (E8) -- read, write, mask, and project.

This module is the ONLY place that decides which config keys exist, which of
them are secrets, and what shape leaves the server. Keeping those decisions
here rather than in route handlers is what makes two guarantees hold:

* **whitelist enforcement** -- :data:`~app.models.site_config.CONFIG_KEYS` is
  checked on every write. A typo cannot create an unread row, and an attacker
  who reaches the admin endpoint cannot write an arbitrary key.
* **secret containment** -- values for keys in
  :data:`~app.models.site_config.SECRET_KEYS` are masked in the admin listing
  and omitted entirely from the public payload. There is no code path that
  returns them in cleartext to a client; :func:`get_secret` exists for
  server-side use (e.g. handing the SMTP password to the mailer) and is never
  wired to a response.

Values round-trip through ``SiteConfig.wrap`` / ``.value`` so a bare scalar
survives a jsonb column (see the model's docstring for why the wrap exists).

Caching is deliberately NOT added here yet. Every read is one indexed
primary-key lookup, and the login page -- the hottest consumer -- is itself
cacheable at the HTTP layer. Adding a Redis cache in front would introduce an
invalidation path that must be correct before the hot-reload broadcast (also
planned for E8) can be trusted, and doing both at once is how stale-config
bugs get shipped. When it is added, it belongs in this module so the mask and
projection logic stays the single source of truth.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import BadRequest, ErrorCode, NotFound
from app.core.security import derive_fernet_key, encrypt_secret
from app.models.enums import CodeKind
from app.models.site_config import CONFIG_KEYS, SECRET_KEYS, SiteConfig

if TYPE_CHECKING:
    # Imported for the annotation only. captcha_service imports nothing from
    # this module at runtime, but keeping it out of the runtime import graph
    # avoids any future cycle if that ever changes.
    from app.services.captcha_service import CaptchaSettings

__all__ = [
    "MASK",
    "HupijiaoSettings",
    "MailSettings",
    "captcha_settings",
    "get_config",
    "get_secret",
    "hupijiao_settings",
    "list_admin",
    "mail_settings",
    "notice_board",
    "public_payload",
    "set_config",
    "set_many",
]

#: Placeholder returned in place of a secret's value. A fixed, obviously-fake
#: string rather than a redaction of the real value, so no length or prefix of
#: the secret leaks through the admin API.
MASK = "***set***"

# ---------------------------------------------------------------------
# value size limits
# ---------------------------------------------------------------------
#
# The key whitelist stops an attacker writing an arbitrary KEY. It says nothing
# about the VALUE, and before these limits a value could be any size at all:
# `set_config` accepted whatever arrived and handed it to a jsonb column.
#
# Why that matters more than it looks: several of these keys are in PUBLIC_KEYS,
# so `announcement`, `expiry_notice` and `contact_text` are served to EVERY
# unauthenticated visitor by the login page. A single oversized write is
# therefore not a storage problem, it is an amplification problem -- one request
# in, and every subsequent visitor downloads the payload. On a 2GB host that is
# also how the API process accumulates memory, since each of those responses is
# built in full before being sent.
#
# The limits are deliberately generous. The frontend's textarea fields carry no
# maxlength, so these are the only bound that exists; they are set well above any
# plausible notice or site name, which means they reject abuse rather than
# getting in an operator's way.

#: Ceiling for an ordinary string value (site name, ICP number, a URL, a
#: credential). 2,000 characters is far past any of these, and the URL-ish ones
#: have their own practical bound in the browsers that must accept them.
_MAX_STRING_LENGTH: Final[int] = 2_000

#: Keys that legitimately hold long-form prose rather than an identifier.
#: Membership here raises the ceiling to :data:`_MAX_LONG_TEXT_LENGTH`; it does
#: not exempt the key from the overall byte cap below.
_LONG_TEXT_KEYS: Final[frozenset[str]] = frozenset(
    {
        "announcement",
        "expiry_notice",
        "contact_text",
        # The AI system prompt is a multi-paragraph instruction, not a label.
        # It is inert until an AI feature ships, but the limit has to be right
        # when it is not.
        "ai_system_prompt",
        # v1.2.6 需求4：费曼/命题/问答三模式提示词同为多段长文。
        "ai_feynman_system_prompt",
        "ai_quiz_system_prompt",
        "ai_chat_system_prompt",
    }
)
_MAX_LONG_TEXT_LENGTH: Final[int] = 20_000

#: Ceiling on the JSON-serialised size of ANY value, including structured ones
#: like ``login_notice`` and ``footer_links`` that a per-string rule cannot
#: reach. 64KB is generous for a config row and small enough that a batch write
#: cannot balloon the table.
_MAX_VALUE_JSON_BYTES: Final[int] = 65_536


#: Keys whose stored value must be a JSON object/array. The admin console edits
#: them in plain textareas, so a submitted string is parsed here instead of being
#: stored verbatim (a stored string is silently ignored by every reader -- the
#: operator believes the setting saved while it never takes effect).
_JSON_VALUE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "trial_email_domain_blacklist",
        "trial_mail_expiring_template",
        "trial_mail_expired_template",
        "shop_products",
        "login_notice",
        "footer_links",
    }
)


def _coerce_json_value(key: str, value: Any) -> Any:
    """Parse a string submission for a JSON-typed config key.

    Args:
        key: whitelisted config key.
        value: submitted value; non-strings and non-JSON keys pass through.

    Returns:
        Any: the parsed object/array, or the original value.

    Raises:
        BadRequest: the string is not valid JSON, or parses to a scalar where
            an object/array is required.
    """
    if key not in _JSON_VALUE_KEYS or not isinstance(value, str):
        return value
    text = value.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise BadRequest(
            f"配置项 {key} 需要合法 JSON（对象或数组）",
            code=ErrorCode.BAD_REQUEST,
            detail={"key": key},
        ) from exc
    if not isinstance(parsed, dict | list):
        raise BadRequest(
            f"配置项 {key} 需要 JSON 对象或数组",
            code=ErrorCode.BAD_REQUEST,
            detail={"key": key},
        )
    return parsed


def _validate_value(key: str, value: Any) -> None:
    """Reject a config value that is oversized or cannot be stored.

    Called by :func:`set_config` and, ahead of any write, by :func:`set_many`.

    Args:
        key: the whitelisted key being written. Used only to pick the ceiling and
            to name the offender in the error.
        value: the submitted value.

    Raises:
        BadRequest: the value is a string longer than its key allows, serialises
            to more than :data:`_MAX_VALUE_JSON_BYTES`, or cannot be serialised at
            all.

    Notes:
        The serialisability check is not defensive padding. ``SiteConfig.wrap``
        puts the value straight into a jsonb column, so an unserialisable object
        would fail at the DATABASE layer -- after the request had already done its
        work, and as an opaque driver error rather than a message naming the key.

        The mask needs no exemption here. :func:`set_config` short-circuits it
        before reaching this function, and even if one arrived it is a
        9-character constant that passes every ceiling below. An earlier draft
        guarded it with ``value is MASK``, which was both unnecessary and wrong:
        identity comparison never holds for a string that came back out of JSON,
        so the guard would not have fired for exactly the case it was written for.
    """
    if isinstance(value, str):
        limit = _MAX_LONG_TEXT_LENGTH if key in _LONG_TEXT_KEYS else _MAX_STRING_LENGTH
        if len(value) > limit:
            raise BadRequest(
                f"配置项 {key} 过长：{len(value)} 字符，上限 {limit}",
                code=ErrorCode.BAD_REQUEST,
                detail={"key": key, "length": len(value), "max": limit},
            )

    try:
        encoded = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        # Name the key: "配置项 ai_temperature 无法存储" is actionable, whereas a
        # driver-level complaint about an unserialisable type is not.
        raise BadRequest(
            f"配置项 {key} 的值无法存储为 JSON",
            code=ErrorCode.BAD_REQUEST,
            detail={"key": key},
        ) from exc

    size = len(encoded.encode("utf-8"))
    if size > _MAX_VALUE_JSON_BYTES:
        raise BadRequest(
            f"配置项 {key} 过大：{size} 字节，上限 {_MAX_VALUE_JSON_BYTES}",
            code=ErrorCode.BAD_REQUEST,
            detail={"key": key, "bytes": size, "max": _MAX_VALUE_JSON_BYTES},
        )


#: Keys exposed by the unauthenticated public endpoint. This is what the login
#: and register pages render, so it must contain nothing sensitive -- notably
#: absent are every SMTP field, the afdian token and webhook secret, and the
#: AI key.
#:
#: ``login_notice`` is deliberately NOT here. The notice board is admin-authored
#: content rendered on an unauthenticated page, so it is served through
#: :func:`notice_board`, which sanitises the link and fills defaults. Exposing
#: the raw key would let an unsanitised ``javascript:`` URL reach the login page.
PUBLIC_KEYS: frozenset[str] = frozenset(
    {
        "site_name",
        "site_logo_url",
        "announcement",
        "expiry_notice",
        "contact_text",
        "registration_enabled",
        "robots_noindex",
        "icp_number",
        "footer_links",
        "afdian_enabled",
        "afdian_home_url",
        # Frontend entry-point switches. Both are booleans the login page needs
        # to decide which purchase button to render, and neither is sensitive.
        # ``afdian_entry_visible`` defaults to false (afdian hidden); flipping it
        # in the admin re-opens the afdian entry points without a deploy. The
        # appsecret is NOT here -- see SECRET_KEYS.
        "afdian_entry_visible",
        "hupijiao_enabled",
        "ai_enabled",
        # The login page must know whether to render the captcha widget, and
        # the widget needs the scenario id to initialise. Both are public by
        # design -- the scene id appears in the page's own script anyway. The
        # AccessKey pair is NOT here; it lives in SECRET_KEYS.
        "captcha_enabled",
        "captcha_scene_id",
        "captcha_prefix",
        "captcha_region",
        # v1.9 试用：登录页需要知道是否渲染「7 天免费试用」Tab 与天数文案。
        # 黑名单/IP 上限/凭据类型等运营细节不公开（防枚举与机制暴露）。
        "trial_enabled",
        "trial_days",
        # V2.0.0：前端顶栏「大题刷题/改错题」按钮的显隐依据。布尔开关，
        # 非敏感；关闭时后端端点也 404，前端隐藏只是表现层。
        "solve_enabled",
        # V2.0.3：官网静态页（无 Vue 运行时）fetch 本投影渲染 APK 下载按钮：
        # 镜像开关 + 版本号字样 + 本地文件名。三者均非敏感；陪写通道/模型池/
        # 提示词等运营细节不公开。
        "apk_mirror_enabled",
        "apk_current_version",
        "apk_local_filename",
    }
)

#: Defaults for the notice board, so an unconfigured site renders nothing
#: rather than an empty frame on the login page.
_NOTICE_DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "title": "",
    "body": "",
    "link_url": "",
    "link_text": "",
}

#: Only http(s) links are allowed on the board. It renders on the login page,
#: which is the one surface with no authenticated user to protect but is
#: nonetheless same-origin -- a `javascript:` href there would execute against
#: the site's own origin on click.
_SAFE_URL = re.compile(r"^https?://", re.IGNORECASE)


async def _get_row(session: AsyncSession, key: str) -> SiteConfig | None:
    """Fetch a config row by primary key.

    Args:
        session: database session.
        key: config key.

    Returns:
        SiteConfig | None: the row, or None when unset.
    """
    stmt = select(SiteConfig).where(SiteConfig.key == key)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_config(
    session: AsyncSession, key: str, *, default: Any = None, strict: bool = False
) -> Any:
    """Read one config value.

    Args:
        session: database session.
        key: config key. Must be whitelisted.
        default: returned when the key is unset.
        strict: when True, an unset key raises NotFound instead of returning
            ``default``. Useful for endpoints that require an explicit value.

    Returns:
        Any: the stored value, or ``default``.

    Raises:
        BadRequest: the key is not whitelisted.
        NotFound: ``strict`` is set and the key is unset.
    """
    if key not in CONFIG_KEYS:
        raise BadRequest("未知配置项", code=ErrorCode.BAD_REQUEST, detail={"key": key})

    row = await _get_row(session, key)
    if row is None:
        if strict:
            raise NotFound("配置项未设置", detail={"key": key})
        return default
    return row.value


async def get_secret(session: AsyncSession, key: str) -> Any:
    """Read a secret value in cleartext, for server-side use only.

    Never route this to a response. Handlers that need to *display* a secret
    must use :func:`list_admin`, which masks.

    Args:
        session: database session.
        key: config key.

    Returns:
        Any: the raw value, or None when unset.
    """
    row = await _get_row(session, key)
    return None if row is None else row.value


def _encrypt_pool_keys(entries: list[Any], row: SiteConfig | None) -> list[Any]:
    """Fernet-encrypt per-entry API keys of the self-build model pool (v1.2.5).

    The pool itself is plain JSON (not a SECRET_KEY), so each entry's key is
    encrypted individually before it touches the jsonb column. A resubmitted
    :data:`MASK` keeps the old ciphertext at the same index (the admin form
    echoes masked keys on every save); an empty key drops the field and the
    entry then shares the main channel key.
    """
    old = row.value if row is not None and isinstance(row.value, list) else []
    fernet_key = derive_fernet_key(get_settings().secret_key)
    out: list[Any] = []
    for index, item in enumerate(entries):
        if not isinstance(item, dict):
            out.append(item)
            continue
        entry = dict(item)
        raw = str(entry.get("api_key") or "").strip()
        if raw == MASK:
            previous = (
                old[index] if index < len(old) and isinstance(old[index], dict) else {}
            )
            kept = str(previous.get("api_key") or "")
            if kept:
                entry["api_key"] = kept
            else:
                entry.pop("api_key", None)
        elif not raw:
            entry.pop("api_key", None)
        else:
            entry["api_key"] = encrypt_secret(raw, fernet_key)
        out.append(entry)
    return out


async def set_config(
    session: AsyncSession,
    key: str,
    value: Any,
    *,
    actor_id: Any | None = None,
) -> SiteConfig:
    """Create or update one config value.

    Writing :data:`MASK` back to a secret key is a no-op on the stored value.
    The admin form resubmits every field including masked secrets, and without
    this rule saving an unrelated setting would blank the SMTP password -- a
    failure that surfaces much later as "mail stopped working".

    Args:
        session: database session.
        key: config key. Must be whitelisted.
        value: any JSON-serialisable value.
        actor_id: admin performing the write, for the ``is_secret`` flag only.

    Returns:
        SiteConfig: the persisted row.

    Raises:
        BadRequest: the key is not whitelisted, or the value is oversized or
        cannot be serialised to JSON.
    """
    if key not in CONFIG_KEYS:
        raise BadRequest("未知配置项", code=ErrorCode.BAD_REQUEST, detail={"key": key})

    row = await _get_row(session, key)

    # Resubmitted mask: keep whatever is already stored. Checked BEFORE validating
    # so the no-op path does no serialisation work -- the admin form submits every
    # field on every save, so this is the common case rather than an edge case.
    if row is not None and value == MASK:
        return row

    value = _coerce_json_value(key, value)
    _validate_value(key, value)

    # v2.0.4：大题陪写池与自建库池同构（每条目可带独立 base_url / api_key），
    # 逐条目 Fernet 加密，掩码回填保留旧密文。
    if key in ("selfbuild_model_pool", "solve_model_pool") and isinstance(value, list):
        value = _encrypt_pool_keys(value, row)

    is_secret = key in SECRET_KEYS
    if row is None:
        row = SiteConfig(
            key=key,
            value_json=SiteConfig.wrap(value),
            is_secret=is_secret,
            description=None,
        )
        session.add(row)
    else:
        row.value_json = SiteConfig.wrap(value)
        # The secret-ness of a key is fixed by SECRET_KEYS, but keep the flag
        # in sync in case a key's classification ever changes.
        row.is_secret = is_secret

    await session.flush()
    return row


async def set_many(
    session: AsyncSession,
    values: dict[str, Any],
    *,
    actor_id: Any | None = None,
) -> list[str]:
    """Apply several config writes in one call.

    Args:
        session: database session.
        values: mapping of key to value. Every key must be whitelisted; the
            first offender raises and nothing is written, so a form cannot
            half-apply.
        actor_id: admin performing the write.

    Returns:
        list[str]: the keys written, in input order.

    Raises:
        BadRequest: any key is not whitelisted, or any value is oversized or
        cannot be serialised. Nothing is written when this raises.
    """
    # Validate the whole batch before touching the session: a partial write on
    # a typo is worse than no write, because the operator believes it saved.
    # Values are validated here too, not only inside set_config, so an oversized
    # value in the middle of a batch cannot leave the earlier keys already
    # written -- that would break the all-or-nothing contract this function
    # promises above.
    coerced = {key: _coerce_json_value(key, value) for key, value in values.items()}
    for key, value in coerced.items():
        if key not in CONFIG_KEYS:
            raise BadRequest("未知配置项", code=ErrorCode.BAD_REQUEST, detail={"key": key})
        _validate_value(key, value)

    written: list[str] = []
    for key, value in coerced.items():
        await set_config(session, key, value, actor_id=actor_id)
        written.append(key)
    return written


async def list_admin(session: AsyncSession) -> list[dict[str, Any]]:
    """List every stored config row for the admin form, masking secrets.

    Returns:
        list[dict[str, Any]]: rows of ``{key, value, is_secret, updated_at}``.
        Secret values are replaced with :data:`MASK`.
    """
    stmt = select(SiteConfig).order_by(SiteConfig.key)
    rows = (await session.execute(stmt)).scalars().all()

    out: list[dict[str, Any]] = []
    for row in rows:
        secret = bool(row.is_secret) or row.key in SECRET_KEYS
        value: Any = MASK if secret else row.value
        if row.key in ("selfbuild_model_pool", "solve_model_pool") and isinstance(value, list):
            # v1.2.5: the pool's structure stays visible to the admin form, but
            # each entry's key is masked individually — never echoed in clear.
            value = [
                {**item, "api_key": MASK}
                if isinstance(item, dict) and item.get("api_key")
                else item
                for item in value
            ]
        out.append(
            {
                "key": row.key,
                "value": value,
                "is_secret": secret,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }
        )
    return out


async def public_payload(session: AsyncSession) -> dict[str, Any]:
    """Build the unauthenticated config payload for the login/register pages.

    Only :data:`PUBLIC_KEYS` are included, and any of them that happens to be
    a secret is dropped regardless -- a defence-in-depth check so that adding
    a key to ``PUBLIC_KEYS`` by mistake cannot leak a credential.

    Returns:
        dict[str, Any]: key to value.
    """
    stmt = select(SiteConfig).where(SiteConfig.key.in_(PUBLIC_KEYS))
    rows = (await session.execute(stmt)).scalars().all()

    payload: dict[str, Any] = {}
    for row in rows:
        if row.is_secret or row.key in SECRET_KEYS:
            continue
        payload[row.key] = row.value

    # Captcha defaults must be present even when no row exists. The enforcement
    # side falls back to Settings, so a deployment that turns captcha on through
    # the ENVIRONMENT alone would otherwise leave the login page thinking it is
    # off -- the widget never renders, every send-code is rejected, and the user
    # sees an error with no way to satisfy it.
    env = get_settings()
    payload.setdefault("captcha_enabled", env.captcha_enabled)
    payload.setdefault("captcha_scene_id", env.captcha_scene_id)
    payload.setdefault("captcha_prefix", env.captcha_prefix)
    payload.setdefault("captcha_region", env.captcha_region)

    # Referral rules for the unauthenticated login page's 「邀请说明」 panel.
    # Defaults must be present even with no config row, so the copy never shows
    # a blank number. These are public promo terms, not credentials.
    from app.models.credit import (
        DEFAULT_INVITE_INVITEE_CREDITS,
        DEFAULT_INVITE_INVITER_CAP_CREDITS,
        DEFAULT_INVITE_INVITER_CREDITS,
    )

    invite_defaults = {
        "invite_enabled": True,
        "invite_invitee_credits": DEFAULT_INVITE_INVITEE_CREDITS,
        "invite_inviter_credits": DEFAULT_INVITE_INVITER_CREDITS,
        "invite_inviter_cap_credits": DEFAULT_INVITE_INVITER_CAP_CREDITS,
    }
    invite_rows = (
        await session.execute(
            select(SiteConfig).where(SiteConfig.key.in_(invite_defaults.keys()))
        )
    ).scalars().all()
    for row in invite_rows:
        if not row.is_secret:
            payload[row.key] = row.value
    for key, default in invite_defaults.items():
        payload.setdefault(key, default)

    # v1.9 试用：总开关与天数必须有默认值（env 兜底），否则未写配置行的
    # 部署会让登录页误判试用关闭。与 captcha 默认值同理。
    payload.setdefault("trial_enabled", env.trial_enabled)
    payload.setdefault("trial_days", env.trial_days)
    # V2.0.0：solve 总开关同口径 env 兜底（未写配置行时按 env 判定）。
    payload.setdefault("solve_enabled", env.solve_enabled)
    # V2.0.3：APK 镜像默认值。未写配置行时官网仍显示既有版本字样并回退
    # GitHub 直链（filename 空 → 前端走回退分支），不会渲染出坏按钮。
    payload.setdefault("apk_mirror_enabled", True)
    payload.setdefault("apk_current_version", "1.7.1")
    payload.setdefault("apk_local_filename", "")
    return payload


async def notice_board(session: AsyncSession) -> dict[str, Any]:
    """Return the login-page notice board, sanitised and with defaults filled.

    The board is admin-authored content rendered on an unauthenticated page, so
    it is treated as untrusted at the point of use: the link is forced to
    http(s) and the body is returned as plain text for the frontend to escape.
    A board that was never configured comes back disabled.

    Returns:
        dict[str, Any]: ``{enabled, title, body, link_url, link_text}``.
    """
    raw = await get_config(session, "login_notice")
    if not isinstance(raw, dict):
        return dict(_NOTICE_DEFAULTS)

    board = {**_NOTICE_DEFAULTS, **raw}

    link = board.get("link_url") or ""
    if not isinstance(link, str) or not _SAFE_URL.match(link.strip()):
        # A non-http(s) scheme (javascript:, data:, vbscript:) is dropped
        # rather than rewritten: silently "fixing" it would hide a mistake the
        # admin should see in their own form.
        board["link_url"] = ""
    else:
        board["link_url"] = link.strip()

    board["enabled"] = bool(board.get("enabled"))
    for field in ("title", "body", "link_text"):
        value = board.get(field) or ""
        board[field] = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    return board


@dataclass(frozen=True, slots=True)
class HupijiaoSettings:
    """Resolved hupijiao gateway configuration for one request.

    A frozen snapshot rather than a live config object: payment handling reads
    these values several times across a single request (build the order, sign it,
    verify the callback), and a value changing mid-request -- because an admin
    saved the form -- would produce a signature computed against one secret and
    verified against another. Resolving once at the top of the request removes
    that class of bug.

    ``frozen`` also makes accidental mutation a TypeError instead of a silent
    divergence between the value used to sign and the value used to verify.

    Attributes:
        enabled: whether the gateway accepts new orders.
        test_mode: reserved for a sandbox gateway; does not relax verification.
        appid: public application id sent with every request.
        appsecret: signing key. NEVER logged or returned to a client; this
            object is the only place it is held in cleartext, and only for the
            lifetime of one request.
        gateway: order-creation endpoint.
        query_gateway: order-status endpoint used by the polling fallback.
        notify_url: where the gateway posts callbacks. Must be publicly
            reachable and match the domain registered in the merchant console.
        return_url: where the buyer's browser returns after paying.
        price: the amount charged, as an exact Decimal. Empty when unset, which
            makes ordering fail loudly rather than charging zero.
        title: product description, sanitised at send time.
        code_length: plaintext length of pool codes.
        code_kind: entitlement tier the codes grant.
        code_expire_days: redemption window; 0 means never expires.
        order_ttl_minutes: how long an order holds its locked code before the
            daily sweep cancels it.
    """

    enabled: bool
    test_mode: bool
    appid: str
    appsecret: str
    gateway: str
    query_gateway: str
    notify_url: str
    return_url: str
    price: Decimal | None
    title: str
    code_length: int
    code_kind: CodeKind
    code_expire_days: int
    order_ttl_minutes: int

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: only the non-sensitive routing fields. ``appsecret`` is
            deliberately absent -- repr output reaches logs, and this is the one
            value in the whole payment flow that must never be written there.
        """
        return (
            f"<HupijiaoSettings enabled={self.enabled} appid={self.appid!r} "
            f"gateway={self.gateway!r} price={self.price}>"
        )


def _as_bool(value: Any, fallback: bool) -> bool:
    """Coerce a stored config value to bool, tolerating the JSON envelope.

    Config values round-trip through JSON, so a boolean written by the admin
    form may arrive as ``true``, ``"true"`` or ``"1"`` depending on the client.
    Anything unrecognised falls back rather than raising: a malformed flag must
    not take the payment path down, and defaulting to the safe value (for
    ``enabled`` that is False) is the correct failure mode.

    Args:
        value: the raw stored value, or None when unset.
        fallback: returned when the value is absent or unparseable.

    Returns:
        bool: the coerced value.
    """
    if value is None:
        return fallback
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        token = value.strip().lower()
        if token in {"true", "1", "yes", "on"}:
            return True
        if token in {"false", "0", "no", "off", ""}:
            return False
    if isinstance(value, int | float):
        return bool(value)
    return fallback


def _as_str(value: Any, fallback: str) -> str:
    """Coerce a stored config value to a stripped string.

    Args:
        value: the raw stored value, or None when unset.
        fallback: returned when the value is absent.

    Returns:
        str: the value as a string, stripped. Non-string scalars are stringified
        so an int entered in a text field still resolves.
    """
    if value is None:
        return fallback
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _as_int(value: Any, fallback: int, *, minimum: int, maximum: int) -> int:
    """Coerce a stored config value to an int clamped to a sane range.

    Args:
        value: the raw stored value, or None when unset.
        fallback: returned when the value is absent or unparseable.
        minimum: lowest permitted value.
        maximum: highest permitted value.

    Returns:
        int: the coerced value, clamped to ``[minimum, maximum]``. Clamping
        rather than raising keeps a typo in the admin form from disabling
        payments entirely, while still bounding the effect.
    """
    if value is None:
        return fallback
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(minimum, min(maximum, parsed))


def _as_price(value: Any) -> Decimal | None:
    """Coerce a stored price to an exact Decimal, or None when unusable.

    Decimal, never float: the callback compares the gateway's reported amount
    against the order amount for equality, and float arithmetic makes that
    comparison unreliable (``0.1 + 0.2 != 0.3``). A price that cannot be parsed
    exactly returns None so ordering fails loudly instead of charging an amount
    that silently differs from what the buyer was shown.

    Args:
        value: the raw stored value, or None when unset.

    Returns:
        Decimal | None: the price quantised to cents, or None when absent,
        unparseable, or non-positive.
    """
    if value is None:
        return None
    try:
        price = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, ArithmeticError):
        return None
    if price <= 0:
        return None
    return price.quantize(Decimal("0.01"))


def _as_code_kind(value: Any, fallback: CodeKind) -> CodeKind:
    """Coerce a stored code-kind string to the enum, falling back on mismatch.

    Args:
        value: the raw stored value, or None when unset.
        fallback: returned when the value is absent or not a valid member.

    Returns:
        CodeKind: the matching member, or ``fallback``.
    """
    if isinstance(value, str):
        token = value.strip().lower()
        for member in CodeKind:
            if member.value == token:
                return member
    return fallback


async def hupijiao_settings(session: AsyncSession) -> HupijiaoSettings:
    """Resolve the hupijiao configuration, database-first with env fallback.

    Every field is read from ``site_config`` when an admin has set it, and from
    :class:`~app.core.config.Settings` otherwise. That ordering is what lets a
    deployer inject the secret through the environment (their secret manager)
    while still letting an operator change the price or toggle the gateway from
    the admin form without a redeploy.

    Args:
        session: database session.

    Returns:
        HupijiaoSettings: a frozen snapshot for this request. Never raises on a
        missing or malformed value -- each field degrades to its env fallback or
        a safe default, so a half-configured gateway yields ``enabled=False``
        rather than a 500 on the login page that reads this to decide what to
        render.
    """
    env = get_settings()

    enabled = _as_bool(await get_config(session, "hupijiao_enabled"), env.hupijiao_enabled)
    test_mode = _as_bool(await get_config(session, "hupijiao_test_mode"), env.hupijiao_test_mode)
    appid = _as_str(await get_config(session, "hupijiao_appid"), env.hupijiao_appid)
    # The secret is read through get_secret (cleartext, server-side only), never
    # get_config, and never leaves this object except into the signing routine.
    secret_raw = await get_secret(session, "hupijiao_appsecret")
    appsecret = _as_str(secret_raw, env.hupijiao_appsecret)
    gateway = _as_str(await get_config(session, "hupijiao_gateway"), env.hupijiao_gateway)
    query_gateway = _as_str(
        await get_config(session, "hupijiao_query_gateway"), env.hupijiao_query_gateway
    )
    notify_url = _as_str(await get_config(session, "hupijiao_notify_url"), env.hupijiao_notify_url)
    return_url = _as_str(await get_config(session, "hupijiao_return_url"), env.hupijiao_return_url)

    price = _as_price(await get_config(session, "hupijiao_price"))
    if price is None:
        price = _as_price(env.hupijiao_price)

    title = _as_str(await get_config(session, "hupijiao_title"), env.hupijiao_title)
    code_length = _as_int(
        await get_config(session, "hupijiao_code_length"),
        env.hupijiao_code_length,
        minimum=8,
        maximum=32,
    )
    code_kind = _as_code_kind(
        await get_config(session, "hupijiao_code_kind"), CodeKind(env.hupijiao_code_kind)
    )
    code_expire_days = _as_int(
        await get_config(session, "hupijiao_code_expire_days"),
        env.hupijiao_code_expire_days,
        minimum=0,
        maximum=3650,
    )
    order_ttl_minutes = _as_int(
        await get_config(session, "hupijiao_order_ttl_minutes"),
        env.hupijiao_order_ttl_minutes,
        minimum=5,
        maximum=1440,
    )

    return HupijiaoSettings(
        enabled=enabled,
        test_mode=test_mode,
        appid=appid,
        appsecret=appsecret,
        gateway=gateway,
        query_gateway=query_gateway,
        notify_url=notify_url,
        return_url=return_url,
        price=price,
        title=title,
        code_length=code_length,
        code_kind=code_kind,
        code_expire_days=code_expire_days,
        order_ttl_minutes=order_ttl_minutes,
    )


@dataclass(frozen=True, slots=True)
class MailSettings:
    """Resolved mail configuration for one send.

    WHY THIS EXISTS
    ---------------
    The admin console has always exposed a full SMTP form and ``site_config``
    has always had the ``smtp_*`` keys -- but the sender read only environment
    variables, so saving that form changed nothing. An operator would configure
    Alibaba Cloud DirectMail, see "saved", and still get no mail, with no way to
    tell whether they had mistyped something or the site was broken. This object
    is the missing wire between the two.

    Frozen for the same reason as :class:`HupijiaoSettings`: one send reads host,
    port, credentials and TLS mode, and an admin saving the form mid-send must
    not produce a connection opened against one host and authenticated with
    another host's password.

    Attributes:
        backend: ``dev`` / ``smtp`` / ``resend``.
        host: SMTP server. For Alibaba Cloud DirectMail: ``smtpdm.aliyun.com``.
        port: SMTP port. DirectMail supports 465 (implicit TLS), 80 and 25.
        user: SMTP username, usually the full sender address.
        password: SMTP password. NEVER logged; excluded from ``repr``.
        sender: envelope From address. Must be a verified DirectMail sender.
        use_tls: implicit TLS from the first byte (port 465 style).
        starttls: plaintext connect then upgrade (port 587 / 25 style).
        resend_api_key: credential for the Resend HTTP backend. Never logged.
    """

    backend: str
    host: str
    port: int
    user: str
    password: str
    sender: str
    use_tls: bool
    starttls: bool
    resend_api_key: str

    def __repr__(self) -> str:
        """Return a log-safe representation with both credentials masked.

        Returns:
            str: description carrying no secret material.
        """
        return (
            f"MailSettings(backend={self.backend!r}, host={self.host!r}, "
            f"port={self.port!r}, user={self.user!r}, password={MASK!r}, "
            f"sender={self.sender!r}, use_tls={self.use_tls!r}, "
            f"starttls={self.starttls!r}, resend_api_key={MASK!r})"
        )


async def mail_settings(session: AsyncSession) -> MailSettings:
    """Resolve mail configuration, database-first with env fallback.

    Same ordering as :func:`hupijiao_settings`: an operator's admin form wins,
    and the environment supplies whatever they have not set. That keeps secret
    -manager injection working while letting the site owner switch on DirectMail
    from the console without a redeploy.

    Args:
        session: database session.

    Returns:
        MailSettings: a frozen snapshot for this send. Never raises on a missing
        or malformed value; each field degrades to its env fallback so a
        half-filled form cannot 500 the login page.
    """
    env = get_settings()

    backend = _as_str(await get_config(session, "mail_backend"), env.mail_backend)
    host = _as_str(await get_config(session, "smtp_host"), env.smtp_host)
    port = _as_int(await get_config(session, "smtp_port"), env.smtp_port, minimum=1, maximum=65535)
    user = _as_str(await get_config(session, "smtp_user"), env.smtp_user)
    # Credentials go through get_secret (decrypts server-side), never get_config.
    password = _as_str(await get_secret(session, "smtp_password"), env.smtp_password)
    sender = _as_str(await get_config(session, "smtp_from"), env.smtp_from)
    use_tls = _as_bool(await get_config(session, "smtp_use_tls"), env.smtp_use_tls)
    starttls = _as_bool(await get_config(session, "smtp_starttls"), env.smtp_starttls)

    return MailSettings(
        backend=backend,
        host=host,
        port=port,
        user=user,
        password=password,
        sender=sender,
        use_tls=use_tls,
        starttls=starttls,
        resend_api_key=env.resend_api_key,
    )


async def captcha_settings(session: AsyncSession) -> CaptchaSettings:
    """Resolve captcha configuration, database-first with env fallback.

    Args:
        session: database session.

    Returns:
        CaptchaSettings: a frozen snapshot. Defaults to disabled so a site that
        has not activated the service keeps working.
    """
    from app.services.captcha_service import CaptchaSettings as _CaptchaSettings

    env = get_settings()
    return _CaptchaSettings(
        enabled=_as_bool(await get_config(session, "captcha_enabled"), env.captcha_enabled),
        scene_id=_as_str(await get_config(session, "captcha_scene_id"), env.captcha_scene_id),
        access_key_id=_as_str(
            await get_config(session, "captcha_access_key_id"), env.captcha_access_key_id
        ),
        access_key_secret=_as_str(
            await get_secret(session, "captcha_access_key_secret"),
            env.captcha_access_key_secret,
        ),
    )


async def verify_code_ttl_seconds(session: AsyncSession, env: Settings) -> int:
    """Resolve how long a verification code stays valid, database-first.

    Used by BOTH the code row's expiry and the mail template's stated minutes.
    Sharing one resolver is the point: if the two read the value differently,
    the mail promises a validity the code does not have, and readers blame the
    site for "expiring codes" when it was the mail that lied.

    Args:
        session: database session.
        env: settings providing the fallback and the sane bounds.

    Returns:
        int: seconds, clamped to [60, 86400]; env value when unset or absurd.
    """
    raw = await get_config(session, "verify_code_ttl_seconds")
    try:
        value = int(raw) if raw is not None else env.verify_code_ttl_seconds
    except (TypeError, ValueError):
        value = env.verify_code_ttl_seconds
    if value < 60 or value > 86400:
        return env.verify_code_ttl_seconds
    return value
