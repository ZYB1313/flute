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
        # v4.2.0：官网宣传页页脚（联系方式条目）与上传的二维码元数据。
        # landing_qr 只由 landing_service 写入；公开读取一律经其清洗。
        "landing_footer",
        "landing_qr",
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
        # channel itself is never deleted -- its webhook keeps working for
        # orders already in flight -- but the buyer-facing purchase button and
        # the "look up my code" panel are hidden when this is false. Default
        # false so a fresh install without credentials does not advertise a
        # dead button; v1.2.4 adds a one-click enable in the admin orders page
        # (sets this and afdian_enabled together). Flipping to true re-opens
        # afdian without a deploy.
        #
        # Deliberately NOT checked by the afdian webhook route: gating delivery
        # on a visibility flag would silently drop callbacks for historical
        # orders the moment an operator hides the entry point.
        "afdian_entry_visible",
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
        # ---------- v1.2.4 适度联网搜索 ----------
        # 书内检索为空且问题学科相关时，允许上游联网简答。默认关（get_config
        # 的 default=False）：不写库就保持 C4 短路拒答的旧行为，开启只是配置
        # 变更，不需要迁移。日限按北京时间自然日计数，超限降级为书内拒答。
        "ai_web_search_enabled",
        "ai_web_search_daily_limit",
        # ---------- v1.2.6 需求4：三模式系统提示词后台可配 ----------
        # 运行时 get_config 读它们，缺行/空值回退代码常量；收尾 JSON 契约、
        # 命题输出契约与问答安全底线由代码恒追加（受保护后缀），管理员
        # 改正文删不掉契约。迁移 0038 预填现行常量全文，上线打开即见。
        "ai_feynman_system_prompt",
        # v3.3.0 对话树：出题 / 判定 / 分叉辅导三份提示词，输出格式由代码恒追加。
        "ai_feynman_ask_prompt",
        "ai_feynman_judge_prompt",
        "ai_feynman_branch_prompt",
        # v3.3.1：两种性格、两种引导模式各一份。
        "ai_feynman_student_prompt",
        "ai_feynman_teacher_prompt",
        "ai_feynman_exam_prompt",
        "ai_feynman_explore_prompt",
        "ai_quiz_system_prompt",
        "ai_chat_system_prompt",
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
        # ---------- self-built library (v1.3) ----------
        # The operator sells permanent licences at a fixed price, so the parse
        # allowance is a LIFETIME pool with a monthly ceiling (anti-congestion),
        # not a monthly reset. Both numbers must be tunable from the console:
        # unit economics change with model pricing, and a redeploy is the wrong
        # tool for a pricing decision.
        "selfbuild_enabled",
        "selfbuild_lifetime_pages",
        "selfbuild_monthly_cap_pages",
        "selfbuild_max_upload_mb",
        "selfbuild_split_pages",
        # DashScope (Qwen) build channel. The key is a credential and lives in
        # SECRET_KEYS below; base_url is masked for the same reason as ai_base_url.
        "selfbuild_model",
        "selfbuild_base_url",
        "selfbuild_api_key",
        "selfbuild_max_output_tokens",
        # Visual pass for the image funnel. Off means rule-only filtering, which
        # is cheaper but keeps more decoration; the guide says so when it is off.
        "selfbuild_image_vision_enabled",
        # v1.2.3: which engine parses PDF pages into markdown. "vision" (default)
        # renders pages and asks the build model; "mineru" keeps the legacy
        # upstream path as a console-reachable fallback. The operator moved to
        # vision because the upstream kept failing on their files.
        "selfbuild_parse_engine",
        # v1.2.4 J: the vision channel can fan out across several models. The
        # pool is a JSON list of {model, weight?, base_url?}; an empty pool keeps
        # the single-model behaviour exactly. Credentials stay on the main
        # channel key so the pool never multiplies the secret surface.
        "selfbuild_model_pool",
        # Operator-set ceiling on SIMULTANEOUS vision/build model calls across
        # jobs (Redis-counted). 1 = today's serial behaviour; clamped to 1-8.
        "selfbuild_max_concurrency",
        # v1.2.4: how strict the post-build quality gate is. "lenient" (default)
        # records style findings but never blocks the import or pays for repair
        # rounds; "strict" keeps the old repair-or-fail gate; "off" skips the
        # checks entirely. Broken JSON still repairs/fails in every mode.
        "selfbuild_quality_mode",
        # ---------- Credits: platform currency (v1.4) ----------
        # Pages were v1.3's unit; a second paid feature would have needed its own
        # counter. Credits separate "what you buy" from "what you spend it on",
        # and the exchange rate lives here so pricing changes need no migration.
        "credits_per_page",
        "credits_signup_grant",
        "credits_monthly_cap",
        # ---------- AI 学习图解（v2.4.0）----------
        # 一张交互图解的价格与最坏成本测算参数；低于成本线时暂停新生成。
        "ai_chart_price_credits",
        "ai_chart_input_cost_per_m",
        "ai_chart_output_cost_per_m",
        "ai_chart_target_margin",
        "ai_chart_max_input_tokens",
        "ai_chart_max_output_tokens",
        "ai_chart_max_attempts",
        # 试用账号在试用期内累计可生成的 AI 图解次数（成功/进行中计入，
        # 失败退款不计；激活账号不限）。默认 3。
        "ai_chart_trial_limit",
        # V3.6.0 可交互 HTML 模块：一次生成要写一整页代码，比图解长得多，单独定价。
        "interactive_price_credits",
        "interactive_max_output_tokens",
        # Cost guardrail. MinerU is free today but may charge later; the operator
        # sets the real per-page cost then, and the console shows live margin.
        # ``pause_on_negative_margin`` stops NEW purchases (never existing usage)
        # if a price change would make a sold package loss-making.
        "selfbuild_cost_per_1k_tokens",
        "mineru_cost_per_page",
        "selfbuild_pause_on_negative_margin",
        # v2.0.2: mid-run cancellation settles the tokens already spent. The
        # per-million input/output prices and the target margin must be tunable
        # from the console for the same reason as the per-1k cost above --
        # model pricing changes are a pricing decision, not a redeploy.
        "selfbuild_input_cost_per_m",
        "selfbuild_output_cost_per_m",
        "selfbuild_cancel_target_margin",
        # Per-job token budget ceiling, per page. This is what makes the worst-case
        # cost of one upload computable, i.e. the "never sell at a loss" guarantee.
        "selfbuild_token_budget_per_page",
        # ---------- product catalogue & third channel (v1.4) ----------
        # A JSON list of sellable products (id/label/credits/price/per-channel ids).
        # Config-driven so adding a package is a console edit, not a deploy.
        "shop_products",
        # Own QR code channel, usable after ICP filing. There is no payment
        # callback for a personal QR code, so settlement is manual: the buyer
        # quotes the order number and the operator confirms receipt.
        "manual_pay_enabled",
        "manual_pay_entry_visible",
        "manual_pay_qr_url",
        "manual_pay_payee_name",
        "manual_pay_notice",
        # v2.4.0：待支付 Credits 收款码订单由本人取消的每周次数上限。
        "payment_cancel_weekly_limit",
        # Licence price/title for the own-QR channel (v2.2.1). Kept in config so
        # a price change is a console edit, not a deploy -- same rationale as the
        # catalogue above.
        "manual_pay_price",
        "manual_pay_title",
        # Subscription page copy, editable without a deploy.
        "shop_notice",
        # ---------- referral / invite (v1.5) ----------
        # Bonuses are Credits, not cash, and the inviter is only paid after the
        # invitee's first successful parse. Caps bound total campaign cost.
        "invite_enabled",
        "invite_invitee_credits",
        "invite_inviter_credits",
        "invite_inviter_cap_credits",
        # ---------- free trial (v1.9) ----------
        # 总开关：false 时后端整体退回「必须激活码」旧逻辑（试用入口隐藏、
        # 试用中账号视为到期、派生状态短路），回滚不动数据。
        "trial_enabled",
        # 试用天数（D5，默认 7）；到期口径按 D1 的北京时间自然日计算。
        "trial_days",
        # 试用账号每日 AI 动作上限（D2，问答/命题/费曼合并计数）。
        "trial_ai_daily_limit",
        # 临时邮箱域名黑名单（D4），JSON 字符串数组，后台可维护。
        "trial_email_domain_blacklist",
        # 同一 IP 24 小时内新注册试用账号上限（D4，默认 3）。
        "trial_ip_register_limit",
        # 「已赞助，查询激活码」的凭据类型（D6）：order_no | email。
        "sponsor_lookup_credential_type",
        # 到期数据超 30 天后的物理清理开关（D3：逻辑删除优先，物理清理
        # 留后台开关；默认 false 只逻辑删除）。
        "trial_data_physical_purge",
        # ---------- trial reminder mails (v1.9 需求六/七.5) ----------
        # 自定义邮件文案（JSON：subject/body，占位符 {site} {days_left}
        # {data_until} {afdian_url} {domain}），空则用内置默认模板。
        "trial_mail_expiring_template",
        "trial_mail_expired_template",
        # ---------- V2.0.0 大题刷题与改错题 ----------
        # 总开关：false 时所有 solve 端点 404（功能整体不可见），回滚不动数据。
        # DB 配置优先于 env SOLVE_ENABLED（与 trial_enabled 同模式）。
        "solve_enabled",
        # ---------- V2.0.3 AI 大题陪写专属配置 ----------
        # 专属模型通道 id（空=走 SOLVE 默认偏好）；后台「AI 大题陪写」页可配。
        "solve_ai_channel_id",
        # 模型池 JSON：[{"model": "...", "weight": 10}, ...]，按 weight 降序
        # 覆盖 SOLVE 偏好前缀；非法/空=不覆盖。
        "solve_model_pool",
        # 生成大题总预算秒（含重试），钳 30..180，默认 90。
        "solve_gen_timeout_seconds",
        # 分层提示/判定反馈单次生成秒，钳 10..60，默认 30。
        "solve_hint_timeout_seconds",
        # 判定后 AI 反馈气泡开关；false 时前端走静态兜底文案。
        "solve_feedback_enabled",
        # V3.8.0 会了才省：同类常规步独立做对几次后 AI 才补写；开关与次数（1–5）。
        "solve_earn_enabled",
        "solve_earn_times",
        # 自定义出题系统提示词（空=内置默认）；JSON 输出契约由代码强制拼接，
        # 运营无法通过该键破坏解析。
        "solve_system_prompt",
        # ---------- V3.2.0 大题生成 Credits 计费 ----------
        # 每次成功新建一道 AI 题/错题计费；两个模式分别定价，失败随事务回滚不扣。
        "solve_practice_price_credits",
        "solve_correction_price_credits",
        # V3.5.0 平板手写识别：开关与每次成功识别的价格（试用账号同价、累计 3 次）。
        "solve_ink_enabled",
        "solve_ink_price_credits",
        # SimpleTex 应用凭据：后台填写优先于 .env；两项都掩码，落库前加密。
        "simpletex_app_id",
        "simpletex_app_secret",
        # 成本：输入/输出每百万 tokens 单价、目标利润率（v4.6.0 默认 30%，可调 10%–80%）。
        # 调用次数与输入/输出上限是代码常量，和实际生成/计费路径共用。
        "solve_input_cost_per_m",
        "solve_output_cost_per_m",
        "solve_target_margin",
        # ---------- V4.6.0 商业化：收「记住你」的钱，不收「每判一次」的钱 ----------
        # 定价方式 auto（按目标利润率自动算，默认）/ manual（用上面两个手动价，低于成本拒绝出题）。
        "solve_pricing_mode",
        # 成本安全系数（1–3，默认 1.2）、免费题成本摊进付费价开关（默认开）、
        # 出题之外每道题预计还要调用几次模型（默认 8）。
        "solve_cost_safety",
        "solve_amortize_free",
        "solve_expected_calls",
        # 每人每天免费题数（0–20，默认 2）与全站每天免费总数上限。
        "solve_daily_free",
        "solve_daily_free_global_cap",
        # 每道题赠送的手写识别次数（默认 5）、每次识别成本（元）、每题预计识别次数。
        "solve_ink_included",
        "solve_ink_unit_cost",
        "solve_ink_expected",
        # 考试季通行证：开关、天数、每天上限、预计使用率、手动价。
        "solve_pass_enabled",
        "solve_pass_days",
        "solve_pass_daily_cap",
        "solve_pass_expected_ratio",
        "solve_pass_price_credits",
        # ---------- V3.2.2 发福利 ----------
        # 管理员在「发福利」页设置；用户首次打开站点弹窗领取，每轮每人一次。
        "welfare_enabled",
        "welfare_campaign_id",
        "welfare_title",
        "welfare_message",
        "welfare_button_text",
        "welfare_credits",
        "welfare_audience",
        "welfare_expires_at",
        # ---------- V2.0.3 APK 本站镜像 ----------
        # 巡检总开关：false 时定时任务与手动检查都只读不下载。
        "apk_mirror_enabled",
        # GitHub 仓库（owner/name）。V2.0.5 起写死 liuhan49/bubeiwenke_update，
        # 本键保留仅为兼容旧数据，镜像服务不再读取。
        "apk_github_repo",
        # 已镜像到本站的版本号（官网下载按钮字样来源）。
        "apk_current_version",
        # 已镜像的 APK 文件名（公开，供官网拼下载直链）。
        "apk_local_filename",
        # ---------- V2.3.0 Micro PBL（数学建模 PBL 试点） ----------
        # 总开关：false 时学生端 /pbl 端点全部 404、入口隐藏，后台仍可备内容。
        "pbl_enabled",
        # 定价表 JSON：l4_demo / path_review / card_draft，缺键按代码默认。
        "pbl_credit_prices",
        # PBL 专属模型通道 id；空串跟随默认路由。
        "pbl_ai_channel_id",
        # v4.9.0 PBL 专属通道池：通道 id 列表。非空时 PBL（工作室、判定、教练）只走这些通道，
        # 别的功能也不再占用它们；空列表时按旧的 pbl_ai_channel_id / 默认路由。
        "pbl_model_pool",
        # 试用账号能否进入 PBL；false 时仅激活账号可用。
        "pbl_trial_enabled",
        # 各功能试用访问规则 JSON：{feature: {trial_allowed, trial_limit}}，
        # trial_limit=-1 表示不限次数，>=0 为试用期内累计可用次数。
        "pbl_access_rules",
        # 每账号免费解锁「相似题示范」的微项目个数。
        "pbl_free_demos",
        # 教练自由提问：开关与每个微项目的次数上限（分级提示不受影响）。
        "pbl_coach_enabled",
        "pbl_coach_limit",
        # 当前生效的提示词版本 JSON：{提示词名: 版本号}。
        "pbl_prompt_active",
        # 复习提醒邮件（默认关，每人每周最多一封）。
        "pbl_review_mail_enabled",
        # 版权投诉联系方式，微项目页脚公开展示。
        "copyright_contact",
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
        "simpletex_app_id",
        "simpletex_app_secret",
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
        # v1.3 self-built library: the DashScope key is a paid credential — a
        # leaked one lets anyone burn the operator's balance. base_url is masked
        # for the same reason as ai_base_url (it reveals the upstream entry point
        # and has no readability value for the operator).
        "selfbuild_api_key",
        "selfbuild_base_url",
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
