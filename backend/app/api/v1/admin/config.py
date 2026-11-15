"""Admin site-configuration routes (E8).

Read and write the runtime-editable site configuration: the notice board on the
login page, the afdian sales channel, and the reserved AI integration.

All routes sit behind ``CurrentAdmin``. The security properties worth naming,
because they are enforced here rather than hoped for:

* **Writes go through the whitelist.** :func:`config_service.set_many` rejects
  any key outside ``CONFIG_KEYS`` and rejects the whole batch when one key is
  bad, so a form cannot half-apply.
* **Secrets never come back.** The listing masks them to ``***set***``. Resubmitting
  that mask is a no-op on the stored value -- without that rule, saving an
  unrelated setting would blank the SMTP password, a failure that surfaces much
  later as "mail stopped working".
* **Every write is audited** with the acting admin's id, because a config change
  is exactly the kind of event someone later needs to attribute.

Note on SMTP: the ``smtp_*`` keys are editable here, but the mail service
currently reads its transport settings from the environment, not from
SiteConfig. Wiring those together is separate work (batch 12), so there is
deliberately no "send test email" button -- one would appear to validate a
configuration that the running mailer does not actually use.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession
from app.models.enums import AuditAction
from app.schemas.admin import ConfigBatchIn
from app.schemas.common import ok
from app.services import config_service
from app.services.audit import write_audit

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.admin.config")

router = APIRouter(prefix="/config", tags=["admin-config"])


@router.get("", summary="读取全部站点配置")
async def get_all(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Every stored config row, with secrets masked.

    Args:
        session: request-scoped database session.
        current: the admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``{items, notice_board}``. The
        notice board is included separately because it is the one value with
        sanitising and defaulting applied -- the raw ``login_notice`` row in
        ``items`` is what the edit form needs, while ``notice_board`` is what
        the login page renders.
    """
    items = await config_service.list_admin(session)
    board = await config_service.notice_board(session)
    return ok({"items": items, "notice_board": board})


@router.put("", summary="批量写入站点配置")
async def put_all(
    payload: ConfigBatchIn, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Write several config values at once.

    Args:
        payload: key to value. A masked secret submitted unchanged is ignored.
        session: request-scoped database session.
        current: the admin principal, recorded on the audit row.

    Returns:
        dict[str, Any]: ``ok`` envelope with the keys written and the refreshed
        public projection, so the caller can update its cached view without a
        second request.

    Raises:
        BadRequest: any key is outside the whitelist. Nothing is written in that
        case -- the batch is all-or-nothing.
    """
    written = await config_service.set_many(session, payload.values, actor_id=current.user.id)

    # Audited with the key NAMES only. Values are not recorded: several of them
    # are credentials, and an audit log readable by any admin is the wrong place
    # to accumulate copies of secrets.
    await write_audit(
        session,
        action=AuditAction.CONFIG_UPDATE,
        actor_user_id=current.user.id,
        target_type="site_config",
        detail={"keys": written},
    )

    return ok({"written": written, "public": await config_service.public_payload(session)})


@router.get("/public-preview", summary="预览公开配置")
async def public_preview(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """What the login page will actually receive.

    Exists so an operator can confirm a credential is NOT leaking to the public
    surface before publishing, rather than discovering it afterwards by reading
    the browser's network tab.

    Args:
        session: request-scoped database session.
        current: the admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with the public projection and the
        sanitised notice board -- exactly the shape ``/site/config`` returns.
    """
    payload = await config_service.public_payload(session)
    payload["notice_board"] = await config_service.notice_board(session)
    return ok(payload)
