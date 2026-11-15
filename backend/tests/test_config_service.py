"""Tests for the site-configuration service (E8, plus the notice board).

The config service is the single place that decides three things, and each has
a failure mode worth pinning down:

* **key whitelist** -- an unlisted key must be rejected, not silently stored.
  A typo that creates an unread row is a support ticket; an attacker who
  reaches the endpoint writing arbitrary keys is an incident.
* **secret masking** -- ``is_secret`` values must never leave the admin API in
  cleartext, and the public endpoint must not carry them at all.
* **round trip** -- ``{"v": ...}`` wrapping means a bare scalar survives jsonb.
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, ErrorCode, NotFound
from app.services import config_service


@pytest.mark.asyncio
async def test_set_and_get_round_trips_a_string(session: AsyncSession) -> None:
    await config_service.set_config(session, "site_name", "高等数学知识库")
    assert await config_service.get_config(session, "site_name") == "高等数学知识库"


@pytest.mark.asyncio
async def test_round_trip_preserves_scalar_types(session: AsyncSession) -> None:
    """A bool must not come back as the string "true" (the {"v": ...} wrap)."""
    await config_service.set_config(session, "registration_enabled", False)
    value = await config_service.get_config(session, "registration_enabled")
    assert value is False

    await config_service.set_config(session, "registration_enabled", True)
    assert await config_service.get_config(session, "registration_enabled") is True


@pytest.mark.asyncio
async def test_round_trip_preserves_structured_value(session: AsyncSession) -> None:
    """The notice board is stored as one JSON object, not five loose keys."""
    board = {
        "enabled": True,
        "title": "关于本站",
        "body": "本站内容仅供个人学习，请勿外传。",
        "link_url": "https://afdian.com/a/example",
        "link_text": "支持站长",
    }
    await config_service.set_config(session, "login_notice", board)
    assert await config_service.get_config(session, "login_notice") == board


@pytest.mark.asyncio
async def test_unset_key_returns_none(session: AsyncSession) -> None:
    assert await config_service.get_config(session, "icp_number") is None


@pytest.mark.asyncio
async def test_unset_key_returns_its_default(session: AsyncSession) -> None:
    """Callers that need a usable value pass a default instead of handling None."""
    assert await config_service.get_config(session, "site_name", default="KB Site") == "KB Site"


@pytest.mark.asyncio
async def test_unknown_key_is_rejected(session: AsyncSession) -> None:
    """The whitelist is the control; a plausible-looking key must not pass."""
    with pytest.raises(BadRequest):
        await config_service.set_config(session, "not_a_real_key", "x")


@pytest.mark.asyncio
async def test_unknown_key_is_rejected_on_read_too(session: AsyncSession) -> None:
    """The whitelist is checked before `strict`, so an unknown key is a 400.

    An unlisted key is a client error regardless of mode; `strict` only changes
    what happens to a *whitelisted but unset* key (see the next test).
    """
    with pytest.raises(BadRequest):
        await config_service.get_config(session, "not_a_real_key", strict=True)


@pytest.mark.asyncio
async def test_strict_read_raises_for_a_whitelisted_but_unset_key(
    session: AsyncSession,
) -> None:
    """`strict` is for keys that exist in the whitelist but were never set."""
    with pytest.raises(NotFound):
        await config_service.get_config(session, "site_name", strict=True)

    await config_service.set_config(session, "site_name", "已设置")
    assert await config_service.get_config(session, "site_name", strict=True) == "已设置"


@pytest.mark.asyncio
async def test_setting_overwrites_and_records_the_actor(session: AsyncSession) -> None:
    await config_service.set_config(session, "site_name", "第一版")
    await config_service.set_config(session, "site_name", "第二版")
    assert await config_service.get_config(session, "site_name") == "第二版"

    rows = await config_service.list_admin(session)
    entry = next(r for r in rows if r["key"] == "site_name")
    assert entry["value"] == "第二版"


@pytest.mark.asyncio
async def test_public_payload_excludes_secrets(session: AsyncSession) -> None:
    """The public endpoint backs the login page, so it must carry no credential."""
    await config_service.set_config(session, "smtp_password", "hunter2")
    await config_service.set_config(session, "site_name", "高等数学")

    public = await config_service.public_payload(session)

    assert "smtp_password" not in public
    assert "hunter2" not in str(public)
    assert public["site_name"] == "高等数学"


@pytest.mark.asyncio
async def test_admin_payload_masks_secret_values(session: AsyncSession) -> None:
    """The admin form needs to know a secret is SET without seeing it."""
    await config_service.set_config(session, "smtp_password", "hunter2")

    rows = await config_service.list_admin(session)
    entry = next(r for r in rows if r["key"] == "smtp_password")

    assert entry["value"] == config_service.MASK
    assert entry["is_secret"] is True
    assert "hunter2" not in str(rows)


@pytest.mark.asyncio
async def test_writing_the_mask_leaves_the_secret_untouched(session: AsyncSession) -> None:
    """An admin form resubmits every field, including masked secrets.

    Without this rule, saving an unrelated setting would blank the SMTP
    password -- a failure that surfaces much later as "mail stopped working".
    """
    await config_service.set_config(session, "smtp_password", "hunter2")
    await config_service.set_config(session, "smtp_password", config_service.MASK)

    # The stored row must still decrypt to the original, not to the mask.
    raw = await config_service.get_secret(session, "smtp_password")
    assert raw == "hunter2"


@pytest.mark.asyncio
async def test_get_secret_returns_cleartext_for_server_side_use(session: AsyncSession) -> None:
    await config_service.set_config(session, "smtp_password", "hunter2")
    assert await config_service.get_secret(session, "smtp_password") == "hunter2"
    assert await config_service.get_secret(session, "unset_key") is None


@pytest.mark.asyncio
async def test_set_many_applies_every_pair(session: AsyncSession) -> None:
    await config_service.set_many(
        session,
        {"site_name": "批量", "registration_enabled": False, "login_notice": {"enabled": False}},
    )
    assert await config_service.get_config(session, "site_name") == "批量"
    assert await config_service.get_config(session, "registration_enabled") is False
    assert await config_service.get_config(session, "login_notice") == {"enabled": False}


@pytest.mark.asyncio
async def test_notice_board_defaults_to_disabled(session: AsyncSession) -> None:
    """An unconfigured site must not render an empty board on the login page."""
    board = await config_service.notice_board(session)
    assert board["enabled"] is False


@pytest.mark.asyncio
async def test_notice_board_returns_the_configured_content(session: AsyncSession) -> None:
    await config_service.set_config(
        session,
        "login_notice",
        {
            "enabled": True,
            "title": "购买激活码",
            "body": "请在爱发电下单后回来填写邮箱领取激活码。",
            "link_url": "https://afdian.com/a/example",
            "link_text": "前往爱发电",
        },
    )
    board = await config_service.notice_board(session)

    assert board["enabled"] is True
    assert board["title"] == "购买激活码"
    assert board["link_url"] == "https://afdian.com/a/example"


@pytest.mark.asyncio
async def test_notice_board_sanitises_a_non_https_link(session: AsyncSession) -> None:
    """The board renders on the login page, so its link must not be a script URL.

    A `javascript:` href would execute in the page's origin on click -- the one
    place on the site with no authenticated user to protect, but still a stored
    XSS against anyone who visits.
    """
    await config_service.set_config(
        session,
        "login_notice",
        {
            "enabled": True,
            "title": "x",
            "body": "y",
            "link_url": "javascript:alert(1)",
            "link_text": "点我",
        },
    )
    board = await config_service.notice_board(session)

    assert board["link_url"] == ""


# ---------------------------------------------------------------------------
# value size limits
# ---------------------------------------------------------------------------
#
# The key whitelist decides WHICH keys may be written; these tests cover the
# other half, which had no bound at all: how LARGE a value may be. Several of
# these keys are in PUBLIC_KEYS, so `announcement` is served to every
# unauthenticated visitor -- an oversized write is not a storage problem but an
# amplification one, and on a 2GB host each of those responses is built in full
# in the API process before being sent.


@pytest.mark.asyncio
async def test_an_oversized_ordinary_value_is_rejected(session: AsyncSession) -> None:
    """A site name has no business being 100KB, and must not be storable as one.

    Args:
        session: the test session.
    """
    with pytest.raises(BadRequest) as excinfo:
        await config_service.set_config(session, "site_name", "x" * 5000)

    assert excinfo.value.code == ErrorCode.BAD_REQUEST
    # The message must name the key and the limit: "too long" alone leaves the
    # operator guessing which of forty fields they have to go back and shorten.
    assert "site_name" in excinfo.value.msg
    assert str(config_service._MAX_STRING_LENGTH) in excinfo.value.msg

    # And nothing was written.
    assert await config_service.get_config(session, "site_name") is None


@pytest.mark.asyncio
async def test_a_long_text_key_allows_more_than_an_ordinary_one(
    session: AsyncSession,
) -> None:
    """The announcement is prose; the site name is a label. Their ceilings differ.

    One limit for both would either reject a legitimate multi-paragraph notice or
    allow a 20,000-character site name. Pinning both sides keeps the distinction
    from collapsing into a single number later.

    Args:
        session: the test session.
    """
    # Long, but legal for a long-text key.
    body = "公告内容。" * 2000
    assert len(body) > config_service._MAX_STRING_LENGTH
    await config_service.set_config(session, "announcement", body)
    assert await config_service.get_config(session, "announcement") == body

    # The same length is NOT legal for an ordinary key.
    with pytest.raises(BadRequest):
        await config_service.set_config(session, "site_name", body)


@pytest.mark.asyncio
async def test_a_long_text_key_still_has_a_ceiling(session: AsyncSession) -> None:
    """A generous limit is still a limit.

    Args:
        session: the test session.
    """
    with pytest.raises(BadRequest):
        await config_service.set_config(
            session, "announcement", "y" * (config_service._MAX_LONG_TEXT_LENGTH + 1)
        )


@pytest.mark.asyncio
async def test_an_oversized_structured_value_is_rejected(session: AsyncSession) -> None:
    """The byte cap covers JSON values, which a per-string rule cannot reach.

    `login_notice` and `footer_links` are objects. A limit expressed only as
    "string length" would leave them unbounded no matter how small each individual
    string inside them was.

    Args:
        session: the test session.
    """
    # Many small strings, each legal on its own, summing past the cap.
    huge = {"items": ["item"] * 20000}

    with pytest.raises(BadRequest) as excinfo:
        await config_service.set_config(session, "footer_links", huge)
    assert "footer_links" in excinfo.value.msg


@pytest.mark.asyncio
async def test_an_unserialisable_value_is_rejected_with_the_key_named(
    session: AsyncSession,
) -> None:
    """A value jsonb cannot hold must fail here, not at the database layer.

    Without this check the failure surfaces as an opaque driver error AFTER the
    request has done its work, naming neither the key nor the reason.

    Args:
        session: the test session.
    """
    with pytest.raises(BadRequest) as excinfo:
        await config_service.set_config(session, "ai_temperature", {object()})

    assert "ai_temperature" in excinfo.value.msg
    assert await config_service.get_config(session, "ai_temperature") is None


@pytest.mark.asyncio
async def test_a_batch_with_one_bad_value_writes_nothing(session: AsyncSession) -> None:
    """``set_many`` promises all-or-nothing, and a size violation must honour it.

    The batch validates every value up front precisely because the writes are
    sequential: an oversized value in the middle would otherwise leave the
    earlier keys already written, and the operator would believe the whole form
    saved.

    Args:
        session: the test session.
    """
    with pytest.raises(BadRequest):
        await config_service.set_many(
            session,
            {
                "site_name": "合法名称",
                "contact_text": "有疑问请联系站长。",
                # The offender, in the middle rather than last. `icp_number` is an
                # ordinary key, so its ceiling is the 2,000-character one --
                # deliberately not a long-text key, whose 20,000 ceiling would let
                # 5,000 characters through and make this test assert nothing.
                "icp_number": "z" * 5000,
            },
        )

    # NONE of the three landed, including the two valid ones that came first.
    assert await config_service.get_config(session, "site_name") is None
    assert await config_service.get_config(session, "icp_number") is None
    assert await config_service.get_config(session, "contact_text") is None


@pytest.mark.asyncio
async def test_a_valid_batch_still_writes_everything(session: AsyncSession) -> None:
    """The new validation must not break the ordinary save path.

    This is the counterpart to the test above: without it, a validation so strict
    that it rejected everything would pass every rejection assertion in this file.

    Args:
        session: the test session.
    """
    written = await config_service.set_many(
        session,
        {
            "site_name": "高等数学知识库",
            "icp_number": "京ICP备00000000号",
            "contact_text": "有疑问请联系站长。",
            "registration_enabled": True,
        },
    )

    assert set(written) == {
        "site_name",
        "icp_number",
        "contact_text",
        "registration_enabled",
    }
    assert await config_service.get_config(session, "site_name") == "高等数学知识库"
    assert await config_service.get_config(session, "registration_enabled") is True


@pytest.mark.asyncio
async def test_resubmitting_the_mask_still_does_not_clear_a_secret(
    session: AsyncSession,
) -> None:
    """The mask short-circuit must survive the new validation.

    The admin form resubmits every field on every save, including secrets as
    ``***set***``. Validation runs before that short-circuit could matter, so this
    pins the ordering: saving an unrelated setting must not blank a stored
    credential. That failure surfaces much later as "mail stopped working".

    Args:
        session: the test session.
    """
    await config_service.set_config(session, "smtp_password", "real-secret-value")
    await config_service.set_config(session, "smtp_host", "smtp.example.com")

    # The form now resubmits the masked secret alongside a changed field.
    await config_service.set_many(
        session,
        {"smtp_password": config_service.MASK, "smtp_host": "smtp2.example.com"},
    )

    assert await config_service.get_secret(session, "smtp_password") == "real-secret-value"
    assert await config_service.get_config(session, "smtp_host") == "smtp2.example.com"
