"""Runtime site configuration (E8).

A key/value table so the admin can change the site name, logo, notices,
expiry copy, watermark switch, registration switch and SMTP settings
**without restarting the service**. Values live as JSON so a key can hold a
string, a bool or a nested object without a schema change.

Secrets in here (the SMTP password) are written encrypted-at-rest by the
config service in batch 12; this model only defines the shape. The row set
is seeded by Alembic migration 0004 so the defaults exist on a fresh
database before any admin has logged in.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import JsonDict

__all__ = ["CONFIG_KEYS", "SECRET_KEYS", "SiteConfig"]

#: Every key the admin UI may write. Anything outside this set is rejected
#: by the service layer, which is what stops a typo from silently creating
#: an unread config row and, more importantly, stops an attacker who has
#: reached the endpoint from writing arbitrary keys.
CONFIG_KEYS: frozenset[str] = frozenset(
    {
        "site_name",
        "site_logo_url",
        "announcement",
        "expiry_notice",
        "contact_text",
        "watermark_enabled",
        "content_protection_default",
        "registration_enabled",
        "robots_noindex",
        "icp_number",
        "footer_links",
        "smtp_host",
        "smtp_port",
        "smtp_user",
        "smtp_password",
        "smtp_from",
        "smtp_use_tls",
        "smtp_starttls",
        "mail_backend",
        "git_sync_enabled",
        # ---------- notice board on the login / register page ----------
        # One JSON object rather than five loose keys: the board is edited and
        # rendered as a unit, and a partial set (enabled with no body) would
        # otherwise be a representable but meaningless state.
        "login_notice",
        # ---------- afdian sales channel ----------
        "afdian_enabled",
        "afdian_user_id",
        "afdian_token",
        "afdian_webhook_secret",
        "afdian_trust_webhook",
        "afdian_home_url",
        "afdian_email_field",
        "afdian_code_kind",
        "afdian_code_length",
        "afdian_code_expire_days",
        # Whether the afdian *frontend entry points* are shown. The sales
        # channel itself is not deleted -- its webhook keeps working for orders
        # already in flight -- but the buyer-facing purchase button and the
        # "look up my code" panel are hidden when this is false, and the admin
        # menu item is labelled "暂不启用". Default false: hupijiao is the live
        # channel now. Flipping this back to true re-opens afdian without a
        # deploy.
        #
        # Deliberately NOT checked by the afdian webhook route: gating delivery
        # on a visibility flag would silently drop callbacks for historical
        # orders the moment an operator hides the entry point.
        "afdian_entry_visible",
        # ---------- hupijiao (虎皮椒) payment gateway ----------
        # Mirrors the afdian_* group one-for-one so an operator familiar with
        # either channel recognises the layout. appsecret is the only member of
        # SECRET_KEYS here (see below); every other value is safe to display.
        "hupijiao_enabled",
        "hupijiao_test_mode",
        "hupijiao_appid",
        "hupijiao_appsecret",
        "hupijiao_gateway",
        "hupijiao_query_gateway",
        "hupijiao_notify_url",
        "hupijiao_return_url",
        "hupijiao_price",
        "hupijiao_title",
        "hupijiao_code_length",
        "hupijiao_code_kind",
        "hupijiao_code_expire_days",
        "hupijiao_order_ttl_minutes",
        # ---------- AI model integration (reserved, wired but inert) ----------
        # Present from the start so enabling the feature later is a config
        # change, not a schema migration. Nothing reads these until an AI
        # feature ships; storing them now only costs a few nullable rows.
        "ai_enabled",
        "ai_provider",
        "ai_base_url",
        "ai_api_key",
        "ai_model",
        "ai_temperature",
        "ai_max_tokens",
        "ai_system_prompt",
        # ---------- Activation-code pool watchdog ----------
        # The owner asked for "top up automatically when stock drops below 100".
        # Stored as config rather than env so the threshold can be tuned from the
        # console without a redeploy, and so the enabled flag is a real stop
        # switch an operator can reach while something is going wrong.
        "code_auto_restock_enabled",
        "code_restock_threshold",
        "code_restock_target",
        # ---------- Aliyun Captcha 2.0 ----------
        # Console-editable so the owner can switch human verification on after
        # activating the service, without a redeploy. The secret is in
        # SECRET_KEYS below, never in the public payload.
        "captcha_enabled",
        "captcha_scene_id",
        "captcha_prefix",
        "captcha_region",
        "captcha_access_key_id",
        "captcha_access_key_secret",
        # Per-address hourly mail cap. The owner asked to tune this from the
        # console instead of editing server env and restarting.
        "mail_rate_limit_per_hour",
        # How long a verification code stays valid. Surfaced in the console
        # because the same number appears in the mail template -- an admin who
        # changes the real TTL without the mail following would make the mail lie.
        "verify_code_ttl_seconds",
    }
)


#: Keys whose values are credentials. The admin GET masks these to
#: :data:`app.services.config_service.MASK` and the public payload omits them
#: entirely, so a leaked admin response or a misconfigured public endpoint
#: cannot disclose them. Membership here -- not a naming convention -- is the
#: control, because "smtp_password" reads like a secret but "afdian_token"
#: and "ai_api_key" are equally sensitive and a reviewer scanning names would
#: miss them.
SECRET_KEYS: frozenset[str] = frozenset(
    {
        "smtp_password",
        "afdian_token",
        "afdian_webhook_secret",
        "ai_api_key",
        # Aliyun AccessKey Secret. A leaked one lets an attacker call the
        # captcha API on the owner's bill, so it gets the same encryption and
        # masking as every other credential here.
        "captcha_access_key_secret",
        # I16 / 门禁一：上游接口地址与 Key 同等敏感。
        #
        # 它不是凭据，但门禁明确要求「前端抓包与 DOM 内不存在 Key 与 base_url」。
        # 理由不只是合规：base_url 暴露了上游供应商与自建代理的入口，配合任何
        # 一处 Key 泄漏就能直接绕过本站打上游；而它对运营的可读性收益为零 ——
        # 后台只需要知道「已配置 / 未配置」，改地址时重新填一次即可。
        #
        # 之前它是明文 text 控件（AdminConfigView 的 ai_base_url 行），
        # 后端也就明文回显，是本次调查发现的现存泄漏点。
        "ai_base_url",
        # The hupijiao signing key. This is the single most sensitive value in
        # the payment flow: anyone holding it can forge a callback that passes
        # verification and mint a free code. Membership here (not the "_secret"
        # suffix, which "appid" also lacks) is what masks it in the admin GET
        # and excludes it from the public payload.
        "hupijiao_appsecret",
    }
)


class SiteConfig(Base):
    """One configuration entry.

    Attributes:
        key: primary key, restricted to :data:`CONFIG_KEYS`.
        value_json: the value. Always JSON so ``"true"`` (a string) and
            ``true`` (a bool) cannot be confused.
        is_secret: marks values that must be masked in API responses and
            logs. The admin GET returns ``"***set***"`` for these, exactly
            like ``Settings.safe_repr`` does for env secrets.
        description: operator-facing help text shown in the admin form.
        updated_at: last modification time, displayed in the admin UI so a
            stale hot-reload is visible.
    """

    __tablename__ = "site_config"
    # Single-element tuple, not a bare dict: a dict is mutable so ruff RUF012
    # flags it, while `ClassVar` is rejected by mypy because DeclarativeBase
    # declares __table_args__ as an INSTANCE variable. The tuple form is
    # SQLAlchemy's documented spelling and satisfies both.
    __table_args__ = ({"comment": "Runtime-editable site configuration"},)

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value_json: Mapped[Any] = mapped_column(JsonDict, nullable=False)
    is_secret: Mapped[bool] = mapped_column(
        default=False, nullable=False, server_default=text("false")
    )
    description: Mapped[str | None] = mapped_column(String(300), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    @property
    def value(self) -> Any:
        """Unwrap the stored JSON value.

        Config values are stored as ``{"v": <value>}`` so that a bare scalar
        survives the round trip through a JSON column. Some drivers reject a
        top-level scalar in a jsonb column, and wrapping avoids depending on
        that behaviour.

        Returns:
            Any: the configuration value.
        """
        data = self.value_json
        if isinstance(data, dict) and set(data) == {"v"}:
            return data["v"]
        return data

    @staticmethod
    def wrap(value: Any) -> dict[str, Any]:
        """Wrap a value for storage.

        Args:
            value: any JSON-serialisable value.

        Returns:
            dict[str, Any]: the ``{"v": value}`` envelope.
        """
        return {"v": value}

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: key only; the value may be a secret.
        """
        shown = "***" if self.is_secret else repr(self.value)[:40]
        return f"<SiteConfig {self.key}={shown}>"
