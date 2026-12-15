"""Application configuration.

Single source of truth for every tunable. Values come from environment
variables (see .env.example); nothing is hard-coded in modules.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

__all__ = ["Settings", "get_settings", "parse_rate", "reset_settings_cache"]

_RATE_UNITS: dict[str, int] = {
    "second": 1,
    "minute": 60,
    "hour": 3600,
    "day": 86400,
}
_RATE_RE = re.compile(r"^\s*(\d+)\s*/\s*([a-z]+)\s*$", re.IGNORECASE)
_PLACEHOLDER_SECRET = "change-me-to-a-64-char-random-string-before-first-start"

#: SEED_ADMIN_PASSWORD values that must never reach production. Both are
#: committed in this repository's ``.env.example``, so both are public knowledge.
#:
#: The OLD value is kept in the set rather than replaced: deployments that copied
#: it before this hardening still have it in their ``.env``, and dropping it from
#: the rejection list would silently let a known-public password go live. The new
#: value is here for the same reason the old one always was.
#:
#: Note this is deliberately an equality check against known placeholders, not a
#: call into the password-strength policy: ``app.core.security`` imports this
#: module, so importing it back would create a cycle. The policy is enforced where
#: a password is actually SET (``scripts/create_admin.py``), which is the only
#: place one can be.
_REJECTED_SEED_ADMIN_PASSWORDS: frozenset[str] = frozenset(
    {
        "ChangeMe_Admin_2024",
        "Replace-Me-Before-Launch",
    }
)


def parse_rate(spec: str) -> tuple[int, int]:
    """Parse a rate spec such as ``"10/minute"``.

    Args:
        spec: ``"<count>/<unit>"`` where unit is second/minute/hour/day.

    Returns:
        tuple[int, int]: ``(limit, window_seconds)``.

    Raises:
        ValueError: if the spec is malformed or the unit is unknown.
    """
    match = _RATE_RE.match(spec)
    if not match:
        raise ValueError(f"invalid rate spec {spec!r}, expected e.g. '10/minute'")
    count = int(match.group(1))
    unit = match.group(2).lower().rstrip("s")
    if unit not in _RATE_UNITS:
        raise ValueError(f"unknown rate unit {unit!r} in {spec!r}")
    if count <= 0:
        raise ValueError(f"rate limit must be positive, got {spec!r}")
    return count, _RATE_UNITS[unit]


def _split_csv(value: Any) -> Any:
    """Split a comma-separated env value into a trimmed list.

    Args:
        value: raw value from the environment; may already be a list.

    Returns:
        Any: list of non-empty strings, or the original value untouched.
    """
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


class Settings(BaseSettings):
    """Runtime configuration loaded from the environment / .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---------- runtime ----------
    app_env: Literal["development", "staging", "production"] = "development"
    dev_mode: bool = True
    debug: bool = False
    app_name: str = "kb-site"
    app_version: str = "2.1.1"
    api_prefix: str = "/api/v1"
    backend_host: str = "0.0.0.0"
    backend_port: int = 8000
    # NoDecode is REQUIRED here, not a style choice.
    #
    # Without it, pydantic-settings tries to JSON-decode every list[str] field
    # in the *source layer*, before any validator runs. A natural
    # `CORS_ORIGINS=http://localhost,http://localhost:5173` is not valid JSON,
    # so the app dies at import time with:
    #     SettingsError: error parsing value for field "cors_origins"
    # The `_cors_from_csv` validator below never gets a chance to help.
    #
    # NoDecode defers parsing to the validator, which accepts both a
    # comma-separated list and a real JSON array. Verified by
    # scripts/_validate_batch2.py loading Settings from the project .env.
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173"]
    )
    secret_key: str = Field(default=_PLACEHOLDER_SECRET, min_length=32)
    timezone: str = "Asia/Shanghai"
    trust_proxy: bool = True

    # ---------- postgres ----------
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_user: str = "kbsite"
    postgres_password: str = "kbsite_dev_password"
    postgres_db: str = "kbsite"
    database_url: str = ""
    # J8: the SUM of every process's pool must stay <= 15. These defaults used
    # to be 10 + 20 = 30 for the web engine alone, which blew that budget before
    # a single Celery task ran. The low-memory compose file already overrode
    # them to 3 + 2, but a default that is unsafe is a trap for anyone who runs
    # without that file (as the base compose does).
    #
    # Budget with these defaults: web 1x(3+2)=5, worker 1x(2+1)=3, beat 3
    # => 11, leaving headroom under 15 for alembic/psql/backup drills.
    db_pool_size: int = 3
    db_max_overflow: int = 2
    db_pool_timeout: int = 30
    db_echo: bool = False

    # ---------- celery task-worker database pool ----------
    # The task worker builds its OWN engine (see app/tasks/celery_app.py), separate
    # from the web server's, because a Celery worker has no running asyncio loop
    # and cannot share the FastAPI engine. These two settings size that pool.
    #
    # WHY THEY ARE CONFIGURABLE RATHER THAN HARDCODED
    # ------------------------------------------------
    # They used to be literals (5 / 10). That made the total connection count
    # impossible to reason about from configuration alone -- and the number that
    # matters is the total against postgres ``max_connections``, which a 2GB host
    # must keep low. Every process that touches the database holds its own pool:
    #
    #     uvicorn workers        x (db_pool_size + db_max_overflow)
    #   + celery child processes x (task_db_pool_size + task_db_max_overflow)
    #   + alembic / scripts      1 connection each, transiently
    #
    # With the defaults above and 2 uvicorn workers that is 2 x 30 = 60, before a
    # single task runs. Sizing both halves from configuration is what lets that
    # sum be kept under the database's limit instead of discovered by it.
    # J8: same budget as above. 5 + 10 = 15 per worker process would consume the
    # entire allowance on its own; 2 + 1 = 3 leaves room for the web engine.
    task_db_pool_size: int = 2
    task_db_max_overflow: int = 1
    # NOTE: the worker's pool TYPE (prefork / solo / threads) is deliberately NOT
    # a Settings field. It is applied by backend/entrypoint.sh, which reads the
    # CELERY_POOL_TYPE environment variable and passes celery's own ``--pool``
    # flag. Declaring it here too would create two sources of truth for one
    # decision -- and a value read here but never acted on is worse than no value
    # at all, because it reads like a working knob. `.env.example` documents it
    # alongside the other process-tuning variables.

    # ---------- redis ----------
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_password: str = ""
    redis_db: int = 0
    redis_url: str = ""
    celery_broker_url: str = ""
    celery_result_backend: str = ""

    # ---------- jwt / sessions ----------
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_issuer: str = "kb-site"
    jwt_audience_user: str = "kb-site-user"
    jwt_audience_admin: str = "kb-site-admin"
    access_token_ttl_minutes: int = 15
    # 1.1: readers stay signed in for 30 days. Every derived value (session row
    # expired_at, refresh JWT exp, cookie Max-Age) reads this field, so one
    # change moves all three together. Existing sessions keep their old expiry;
    # the next refresh rotates them onto the new window.
    refresh_token_ttl_days: int = 30
    max_active_sessions: int = 3
    # Idle timeout for ADMIN sessions only, in minutes. 0 disables it.
    #
    # Why admins and not readers: the console can write every note, every
    # activation code and every payment, and it is the page most likely to be
    # left open on an unattended machine. A reader session costs an attacker
    # read access to public-ish content and is obtained by an emailed code, so
    # forcing readers to re-authenticate hourly would be hostile UX for no
    # comparable gain.
    #
    # This is NOT redundant with access_token_ttl_minutes. An idle window bounds
    # *abandonment*; the token TTL bounds the life of one credential. Without
    # this, a console left open overnight keeps silently refreshing a 7-day
    # refresh token forever. The enforcement point matters: see
    # ``_enforce_idle_timeout``, which runs on BOTH the access-token path and the
    # refresh path, because checking only the former would let a client skip the
    # window simply by waiting for the access token to expire and refreshing.
    admin_session_idle_minutes: int = Field(default=60, ge=0, le=1440)

    # ---------- verification codes ----------
    verify_code_length: int = Field(default=6, ge=4, le=10)
    verify_code_ttl_seconds: int = 300
    verify_code_max_attempts: int = 3
    # 120s：真实邮件送达可能较慢，60s 就解禁会诱导用户狂点重发、把还没到的码作废。
    verify_code_resend_interval_seconds: int = 120
    mail_rate_limit_per_hour: int = 20

    # ---------- email domain policy (A7, optional) ----------
    # Both lists are empty by default, meaning "any domain may register".
    # When `email_domains_allow` is non-empty it becomes an allow-list and
    # every other domain is rejected; `email_domains_deny` is always applied
    # on top. NoDecode + _split_csv so a plain `a.com,b.com` env value works
    # (see the cors_origins note above for why NoDecode is mandatory here).
    email_domains_allow: Annotated[list[str], NoDecode] = Field(default_factory=list)
    email_domains_deny: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # ---------- mail ----------
    mail_backend: Literal["smtp", "resend", "dev"] = "dev"
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_use_tls: bool = True
    smtp_starttls: bool = False
    resend_api_key: str = ""

    # ---------- Aliyun Captcha 2.0 (human verification) ----------
    # Off by default: the site must work before the owner has activated the
    # service. Turning it on without credentials fails open with an error log
    # rather than locking every reader out (see captcha_service).
    #
    # Captcha 1.0 was retired on 2026-04-01; only 2.0's VerifyIntelligentCaptcha
    # is implemented here.
    captcha_enabled: bool = False
    captcha_scene_id: str = ""
    # 身份标 (prefix). Shown on the console overview page; the client script
    # needs it alongside region. Public by nature -- it ships in the page.
    captcha_prefix: str = ""
    captcha_access_key_id: str = ""
    captcha_access_key_secret: str = ""
    # Front-end script region. The console's Web/H5 scenario is served from
    # this endpoint; kept configurable because Aliyun publishes overseas ones.
    captcha_region: str = "cn"

    # ---------- activation codes ----------
    activation_code_prefix: str = "KB"
    activation_code_length: int = Field(default=16, ge=8, le=32)

    # ---------- hupijiao (虎皮椒) payment gateway ----------
    # Environment-variable FALLBACK only. The authoritative source is the
    # ``site_config`` table (admin-editable without a redeploy); these exist so
    # a fresh container can boot with a working gateway before anyone has opened
    # the admin form, and so secrets can be injected by the deployer's secret
    # manager rather than typed into a browser. ``hupijiao_settings`` in
    # config_service reads database-first and falls back to these.
    #
    # The gateway URLs are public endpoints, not credentials, so they carry
    # real defaults. ``appsecret`` does NOT: it is empty here and must come from
    # the environment or the database. It is listed in ``safe_repr`` so it can
    # never reach a log.
    hupijiao_enabled: bool = False
    hupijiao_test_mode: bool = True
    hupijiao_appid: str = ""
    hupijiao_appsecret: str = ""
    hupijiao_gateway: str = "https://api.xunhupay.com/payment/do.html"
    hupijiao_query_gateway: str = "https://api.xunhupay.com/payment/query.html"
    hupijiao_notify_url: str = ""
    hupijiao_return_url: str = ""
    hupijiao_price: str = ""
    hupijiao_title: str = "Flute 知识库会员"
    hupijiao_code_length: int = Field(default=16, ge=8, le=32)
    hupijiao_code_kind: Literal["full", "trial", "internal"] = "full"
    hupijiao_code_expire_days: int = Field(default=0, ge=0, le=3650)
    hupijiao_order_ttl_minutes: int = Field(default=30, ge=5, le=1440)

    # ---------- storage ----------
    storage_backend: Literal["local", "minio"] = "local"
    storage_local_root: str = "/data/storage"
    signed_url_ttl_seconds: int = 300
    # 1.2: in-book pictures are served by a REUSABLE signed URL (no single-use
    # nonce) so an <img> can load them without an Authorization header and the
    # browser can cache/re-fetch on scroll-back. Longer than the attachment
    # download TTL because a reading session outlives a single download.
    asset_url_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    max_upload_mb: int = 200
    max_body_mb: int = 1

    # ---------- search ----------
    search_backend: Literal["pg", "meilisearch"] = "pg"
    meili_host: str = ""
    meili_api_key: str = ""
    search_page_size: int = 20
    search_max_results: int = 200
    doc_truncate_kb: int = 200

    # ---------- AI gateway (A2 / A3 / A5 / A9 / A13) ----------
    # A13 requires that "all thresholds come from environment variables or the
    # config table, adjustable in production without a code change". This block
    # is those thresholds. The defaults deliberately mirror, one by one, the
    # constants in the app.services.ai_gateway modules, and
    # tests/test_ai_gateway_settings.py pins both directions (changing either
    # side turns it red) -- otherwise the two can drift into "config says 5s,
    # code says 6s", and which one wins depends on who reads whom. That kind of
    # drift shows up in production only as "timeout behaviour does not match the
    # docs" while every test stays green.
    #
    # Why these are env vars and not rows in the config table: A11 and I16 say
    # routing, fallback and quota are "hard-coded, not made configurable" -- but
    # that is about POLICY. Everything here is a NUMBER. The line between them
    # is: can you change which model Feynman prefers (no), versus can you change
    # how many seconds Feynman may run (yes).
    #
    # Written in English to match this file (it had exactly one Chinese line
    # before this stage) and to match the matching block in .env.example, which
    # documents these same knobs for whoever operates the site. One topic, one
    # language: an operator who reads the explanation here and a different one
    # there has two sources to keep in sync.
    #
    # A2's three-layer timeout, in seconds.
    ai_connect_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    ai_first_byte_timeout_seconds: float = Field(default=6.0, gt=0, le=120)
    ai_total_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    #: The one place A2 allows a wider total: "Feynman long-form may reach 90s".
    #: Must stay >= the ordinary total, otherwise Feynman gets cut off SOONER
    #: than plain Q&A even though its output is longer (D5's four explanation
    #: steps plus D7's closing JSON).
    ai_feynman_timeout_seconds: float = Field(default=90.0, gt=0, le=600)

    # A3's circuit breaker.
    ai_breaker_failure_threshold: int = Field(default=3, ge=1, le=100)
    ai_breaker_rate_window_seconds: int = Field(default=60, ge=5, le=3600)
    #: Failure-rate threshold, in (0, 1]. Zero means "any single failure opens
    #: the breaker"; above 1 means "the rate rule can never fire", i.e. it
    #: silently switches off half of A3. Both directions are configuration
    #: errors, so both ends are blocked.
    ai_breaker_failure_rate: float = Field(default=0.5, gt=0, le=1)
    ai_breaker_cooldown_seconds: float = Field(default=60.0, gt=0, le=3600)
    #: Ceiling on the exponential backoff. Without one, a dozen backoffs grow the
    #: cooldown to hours -- long enough that the operator forgets the channel
    #: exists, while I16 just shows an ever-growing "cooldown remaining".
    ai_breaker_max_cooldown_seconds: float = Field(default=1800.0, gt=0, le=86400)
    #: Lease on the Half-Open probe slot. Must exceed the LONGEST total timeout
    #: (Feynman's 90s), otherwise a legitimately slow probe is judged "missing"
    #: before it finishes and a second probe is admitted -- and Half-Open is no
    #: longer "exactly 1 probe" (A3).
    ai_breaker_probe_lease_seconds: float = Field(default=120.0, gt=0, le=3600)
    #: A3's "add random jitter", as a fraction of the cooldown. Jitter exists to
    #: spread out the moment several channels leave Half-Open together (a thundering
    #: herd of probes at the upstream); 0 switches that off.
    ai_breaker_jitter_ratio: float = Field(default=0.2, ge=0, le=1)
    #: Minimum sample size for the failure-rate rule. With too few samples the
    #: rate means nothing (one failed request IS 100%), so only the "N
    #: consecutive failures" rule applies. Setting this to 1 removes the floor.
    ai_breaker_min_rate_samples: int = Field(default=10, ge=2, le=1000)

    # A5's site-side concurrency budget (the weight quota of the global valve is
    # carved out of it).
    #: Floor of 1: a budget of 0 makes the global valve 0 and rejects everything,
    #: which is not "conservative" but "shut down" -- and it raises no error, so
    #: the operator only sees "AI is stuck in the queue forever".
    ai_gateway_concurrency_budget: int = Field(default=64, ge=1, le=10000)

    # A9's retry budget and A5's queue-wait budget.
    #: The ceiling of 2 is A9's literal wording ("at most 2"), so le=2 is not an
    #: arbitrary pick: raising it silently violates A9, with no error, and simply
    #: holds the single uvicorn worker longer during an upstream outage.
    ai_max_retries: int = Field(default=2, ge=0, le=2)
    ai_queue_wait_seconds: float = Field(default=30.0, gt=0, le=600)
    #: Queue polling interval (how often K2 refreshes the position). Floor of
    #: 0.05 exists to stop someone setting 0, which becomes a busy loop that
    #: never yields the event loop -- on a single worker that freezes every page
    #: on the site, which is exactly what gate 5 is there to prevent.
    ai_queue_poll_seconds: float = Field(default=0.5, ge=0.05, le=10)
    #: E 组命题模式：出题上下文（压缩出题提示 + 该章资料 + 重点概念 + 最近原题）的
    #: **总**预算（token，用 :func:`app.services.rag_context.estimate_tokens` 的同一
    #: 保守估算）。不沿用 C5 对话的 400：出题要从正文里凑出 4 道有出处的题，资料块
    #: 必须比「命中处 ±120 字」的检索片段大得多；对话模式的 400 是 P1-4 门禁三钉死
    #: 的对话形状，命题模式是一次性生成、没有历史轮次，预算独立。A13：走环境变量，
    #: 线上不改代码即可调整。
    ai_quiz_context_budget_tokens: int = Field(default=900, ge=200, le=4000)
    #: 1.1 费曼模式：上下文（压缩费曼提示 + 本轮问答历史 + 检索段 + 学习画像）的
    #: **总**预算。不沿用 C5 对话的 400：费曼 system 提示本身约一千余 token，400
    #: 的预算会把历史、资料、画像全部裁光——收尾轮模型看不到任何作答证据，只能
    #: 概率性输出空清单（「本章无薄弱点」假象的根因）。费曼与命题一样是独立形状，
    #: 预算独立；C5 的 400 仍只约束普通对话。A13：走环境变量。
    #: v2.1.1 B1/B3：默认预算从 2600 提到 5200。受保护后缀（档位段+收尾契约+
    #: 节点协议+覆盖守卫）恒追加后 system 已 ≈2300 token，逐轮指令（讲述硬顶
    #: 600 + 重点回顾 ≈300）再占 ≈900 —— 2600 下 remaining 恒为 0，问答历史
    #: 被整块裁光：模型看不到上一题问了什么、也看不到任何作答证据，于是把有
    #: 内容的输入当「不知道」、收尾产出失真清单、出题脱离既定重点。5200 给
    #: 整轮问答记录留足窗口（10 题一问一答 ≈1500-2000），资料/画像仍按序裁剪。
    ai_feynman_context_budget_tokens: int = Field(default=5200, ge=800, le=8000)
    #: 1.2.1 任务三（防漂移）：每隔多少轮在 system 里重申一次费曼 Skill 的
    #: 语气与章节边界（「重读校准」）。服务端本就每轮全量注入 system，但长对话
    #: 里模型注意力会漂离早段规则；周期性在**靠近生成端**的位置重申校准块，
    #: 把语气与提问边界拉回。默认 3（需求「约 3 轮」），A13 环境变量可调；
    #: 1 = 每轮都校准。校准块很短（~60 token），不挤占历史预算。
    ai_feynman_recalibrate_every_turns: int = Field(default=3, ge=1, le=10)

    # ---------- protection ----------
    watermark_enabled: bool = True
    watermark_text_template: str = "{email_tail} | {date} | {user_fp}"
    content_protection_default: bool = False
    devtools_alert_enabled: bool = True

    # ---------- admin two-step verification ----------
    # Master switch for the feature. When false, TOTP is ignored entirely: admins
    # sign in with a password alone even if they had enrolled. Turning it off is
    # the escape hatch if every admin loses their authenticator at once.
    admin_totp_enabled: bool = True
    # When true, an admin who has NOT enrolled cannot finish a password login --
    # the response asks them to enrol first. When false, enrolment is per-admin
    # and optional: those who enrolled must pass the second step, those who have
    # not may still sign in with a password.
    #
    # Default false on purpose. Flipping it to true before every admin has
    # enrolled locks them out of the console they administer, with no way back in
    # except a database edit. Enrol everyone first, then require it.
    admin_totp_required: bool = False
    # Issuer shown in authenticator apps. Deliberately not the site name alone:
    # two entries both reading "Flute" are indistinguishable when an operator has
    # accounts on a staging and a production host.
    admin_totp_issuer: str = "Flute 知识库"
    # Lifetime of the short-lived challenge token issued after a correct password
    # but before the second factor is supplied. Short on purpose: it proves "the
    # password was right very recently", and a long window would let a captured
    # challenge be replayed. The TOTP code itself rotates every 30s and is
    # replay-guarded, so the challenge alone grants nothing even within the window.
    admin_totp_challenge_ttl_seconds: int = 300
    # How many one-shot recovery codes to mint at enrolment. 8 is enough to
    # survive losing the authenticator while few enough that printing them is not
    # a burden; each is single-use and stored only as a digest.
    admin_totp_recovery_codes: int = 8

    # ---------- session cookies (hybrid token storage) ----------
    # The refresh token lives in an HttpOnly cookie rather than in localStorage,
    # so script running in the page cannot read it. The access token is NOT stored
    # by the browser at all: the client keeps it in memory and re-obtains it from
    # the refresh cookie after a reload.
    #
    # Two cookie names, one per audience. The console and the reading site are
    # deliberately independent sessions (an operator may be signed into both), and
    # a single shared cookie would make one sign-in evict the other -- the exact
    # bug the two-audience split exists to prevent.
    session_cookie_user: str = "kbsite_rt_user"
    session_cookie_admin: str = "kbsite_rt_admin"
    # Path is the API root rather than "/": the cookie is only ever needed by the
    # refresh and logout endpoints, and scoping it means the browser does not
    # attach it to every static asset request.
    session_cookie_path: str = "/api/v1"
    # SameSite policy. ``strict`` for the console (nobody arrives at the admin
    # login from another site, so there is no UX cost) and ``lax`` for readers:
    # share links are opened from chat apps and other sites, and ``strict`` would
    # drop the cookie on that first top-level navigation, making a signed-in
    # reader look signed out until they clicked around. Lax still blocks the
    # cross-site POST that CSRF needs.
    session_cookie_samesite_admin: Literal["lax", "strict", "none"] = "strict"
    session_cookie_samesite_user: Literal["lax", "strict", "none"] = "lax"
    # None means AUTO: follow the scheme the BROWSER actually used, taken from
    # X-Forwarded-Proto (nginx always sets it). Do NOT hardcode True and do NOT
    # infer it from APP_ENV alone -- a Secure cookie is never sent over plain
    # HTTP, and this site serves HTTP until an operator adds
    # deploy/nginx/servers/tls.conf. The old "production => secure" rule broke
    # login on every HTTPS-less production deployment: the browser silently
    # dropped the refresh cookie, so the next reload found no session and signed
    # the reader out ("刷新就登出"). Behind a TLS-terminating proxy the forwarded
    # proto IS https even though the app itself sees http, so Secure still works
    # there. An explicit true/false here overrides the auto rule.
    session_cookie_secure: bool | None = None

    # ---------- rate limits ----------
    rate_limit_login: str = "10/minute"
    rate_limit_send_code: str = "5/minute"
    rate_limit_search: str = "60/minute"
    rate_limit_export: str = "10/hour"
    # Buyer code retrieval is the most enumeration-sensitive endpoint: it takes
    # only an email and returns that buyer's live codes, so an attacker with no
    # account could otherwise walk an address list. A tight per-IP budget keeps
    # a legitimate buyer (who checks once) unaffected while making bulk probing
    # expensive.
    rate_limit_buyer_code: str = "5/minute"
    # Payment endpoints. Ordering is the most sensitive: each order locks a code
    # out of a finite pool, so an unthrottled caller could drain the pool with
    # unpaid orders. Querying is polled by the payment page every few seconds, so
    # it gets a looser per-minute budget that still bounds a runaway loop.
    rate_limit_payment_create: str = "5/minute"
    rate_limit_payment_query: str = "20/minute"
    # Activation-code redemption. The sliding-window limits above bound request
    # RATE; these bound CONSECUTIVE FAILURES, which is what stops an attacker
    # from slowly guessing codes at a rate that never trips a per-minute limit.
    # A caller exceeding activation_max_failures is blocked for
    # activation_block_minutes. See core.ratelimit.record_failure.
    rate_limit_activation: str = "10/minute"
    activation_max_failures: int = Field(default=5, ge=1, le=100)
    activation_block_minutes: int = Field(default=30, ge=1, le=1440)
    # Admin-console login. Deliberately STRICTER than the reader-side activation
    # limits above: there are only a handful of admin accounts, a legitimate
    # admin mistypes maybe once or twice, and the console is the single
    # highest-value target on the site. So the consecutive-failure threshold is
    # lower and the block is longer. The sliding window is also tighter because
    # no real admin needs more than a few login attempts per minute.
    rate_limit_admin_login: str = "8/minute"
    admin_login_max_failures: int = Field(default=5, ge=1, le=100)
    admin_login_block_minutes: int = Field(default=30, ge=1, le=1440)
    rate_limit_fail_open: bool = True
    alert_ip_threshold: int = 200
    alert_ip_window_seconds: int = 60
    # 赞助凭据查询（v1.9 D6）：同 IP 每日 5 次，防枚举。按北京时间自然日
    # 重置，与试用 AI 限额同口径；走 Redis Lua 固定窗口（86400s）。
    rate_limit_sponsor_lookup: str = "5/day"

    # ---------- free trial (v1.9) ----------
    # 总开关（回滚用）：false 时后端整体退回「必须激活码」旧逻辑——试用
    # 注册入口拒绝、试用中账号视为到期、派生状态短路。DB 配置键
    # trial_enabled 优先于本 env 值（与 registration_enabled 同模式）。
    trial_enabled: bool = True
    # 试用天数（D5 默认 7）。到期口径 D1：注册日 + trial_days - 1 天的
    # 北京时间次日 00:00:00（UTC 存储）。
    trial_days: int = Field(default=7, ge=1, le=365)
    # 试用账号每日 AI 动作上限（D2，问答/命题/费曼合并计数，北京时间
    # 自然日重置）。后台配置键 trial_ai_daily_limit 优先。
    trial_ai_daily_limit: int = Field(default=50, ge=1, le=100000)
    # 同一 IP 24 小时内新注册试用账号上限（D4 轻量档，默认 3）。
    trial_ip_register_limit: int = Field(default=3, ge=1, le=100)
    # 临时邮箱域名黑名单（D4），CSV；后台 JSON 数组配置优先。
    # v1.2.4 需求14：补入本次刷号滥用实证域名 euploading.com 与常见一次性域。
    trial_email_domain_blacklist: str = (
        "mailinator.com,guerrillamail.com,10minutemail.com,tempmail.com,"
        "temp-mail.org,yopmail.com,throwawaymail.com,getnada.com,dispostable.com,"
        "sharklasers.com,trashmail.com,fakeinbox.com,"
        "euploading.com,tempmail.plus,maildrop.cc,mintemail.com,spamgourmet.com,"
        "mytemp.email,emailondeck.com,moakt.com,tmpmail.org"
    )
    # 「已赞助，查询激活码」凭据类型（D6）：order_no | email，后台可改。
    sponsor_lookup_credential_type: str = "order_no"
    # 到期数据超保留窗口后的物理清理开关（D3：逻辑删除优先）。默认 false。
    trial_data_physical_purge: bool = False
    # 试用提醒邮件里的官网域名文本（无链接则给域名文本，需求六）。
    trial_mail_domain: str = "www.flutekb.cn"

    # ---------- V2.0.0 大题刷题与改错题 ----------
    # 总开关（回滚用）：false 时所有 solve 端点 404，功能整体不可见，不动数据。
    # DB 配置键 solve_enabled 优先于本 env 值（与 trial_enabled 同模式）。
    solve_enabled: bool = True
    # 符号判定端点速率（每用户）：子进程判定是 CPU 密集操作，限速防滥用。
    rate_limit_solve_check: str = "30/minute"

    # ---------- security headers ----------
    csp_report_only: bool = False
    csp_extra_script_src: str = ""
    hsts_max_age: int = 300
    hsts_enabled: bool = False

    # ---------- site ----------
    site_name: str = "Flute"
    site_logo_url: str = ""
    registration_enabled: bool = True
    robots_noindex: bool = True
    icp_number: str = ""
    public_share_base_url: str = "http://localhost"

    # ---------- backup / seed ----------
    backup_dir: str = "/data/backup"
    backup_retention_days: int = 7
    seed_admin_email: str = "admin@example.com"
    seed_admin_password: str = "Replace-Me-Before-Launch"
    seed_demo_space: bool = True

    # ---------- logging ----------
    log_level: str = "INFO"
    log_json: bool = True
    log_sql: bool = False

    @field_validator("cors_origins", "email_domains_allow", "email_domains_deny", mode="before")
    @classmethod
    def _csv_list_from_env(cls, value: Any) -> Any:
        """Accept a comma-separated value for any list[str] field.

        Applies to CORS origins and the A7 email-domain lists. Each is
        declared ``NoDecode`` so pydantic-settings hands the raw string to
        this validator instead of trying to JSON-parse it.
        """
        return _split_csv(value)

    @field_validator(
        "rate_limit_login",
        "rate_limit_send_code",
        "rate_limit_search",
        "rate_limit_export",
        "rate_limit_buyer_code",
        "rate_limit_payment_create",
        "rate_limit_payment_query",
        "rate_limit_activation",
    )
    @classmethod
    def _validate_rate(cls, value: str) -> str:
        """Reject malformed rate specs at startup rather than at request time."""
        parse_rate(value)
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: Any) -> Any:
        """Normalise the log level to upper case."""
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _guard_production(self) -> Settings:
        """Refuse to boot an unsafe production configuration.

        Raises:
            ValueError: when production is combined with dev shortcuts or
                placeholder credentials.
        """
        if self.app_env != "production":
            return self
        problems: list[str] = []
        if self.dev_mode:
            problems.append("DEV_MODE=true is forbidden when APP_ENV=production")
        if self.secret_key == _PLACEHOLDER_SECRET or len(self.secret_key) < 32:
            problems.append("SECRET_KEY must be a unique random string of 32+ chars")
        if self.mail_backend == "dev":
            problems.append("MAIL_BACKEND=dev cannot send real mail; use smtp or resend")
        if self.postgres_password in {"", "kbsite_dev_password"}:
            problems.append("POSTGRES_PASSWORD is still the development default")
        if self.seed_admin_password in _REJECTED_SEED_ADMIN_PASSWORDS:
            problems.append("SEED_ADMIN_PASSWORD is still a public placeholder")
        if self.debug:
            problems.append("DEBUG=true must be off in production")
        if problems:
            raise ValueError("production config rejected:\n  - " + "\n  - ".join(problems))
        return self

    @model_validator(mode="after")
    def _guard_ai_gateway_timeouts(self) -> Settings:
        """Reject gateway threshold combinations that fail silently (A2 / A3).

        Both rules below are cases where each field is legal ON ITS OWN and only
        the combination is absurd, so they need a ``model_validator`` rather than
        a ``ge``/``le`` bound on the field:

        * Feynman's total timeout shorter than the ordinary one. A2 says Feynman
          "may reach 90s" -- it is a relaxation. Filling in something smaller
          cuts Feynman off SOONER than plain Q&A, even though a Feynman turn is
          longer (D5's four explanation steps plus D7's closing JSON), so the
          symptom is always "Feynman keeps getting interrupted".
        * The Half-Open probe lease not longer than the LONGEST total timeout.
          A3 requires Half-Open to "admit exactly 1 probe"; with a shorter lease a
          legitimately slow probe is judged "missing" before it finishes and a
          second probe is admitted, so that rule stops holding.

        What the two have in common is that **a wrong value raises no error**: it
        just makes AI fail in a way that looks like "the upstream is slow" or
        "stuck in the queue forever". Whoever operates this site is not a
        programmer (PROJECT_OVERVIEW §8) and cannot diagnose that, so the refusal
        belongs at startup.

        Raises:
            ValueError: the threshold combination is not self-consistent.
        """
        problems: list[str] = []
        if self.ai_feynman_timeout_seconds < self.ai_total_timeout_seconds:
            problems.append(
                f"AI_FEYNMAN_TIMEOUT_SECONDS ({self.ai_feynman_timeout_seconds}) must be "
                f">= AI_TOTAL_TIMEOUT_SECONDS ({self.ai_total_timeout_seconds}): A2 only "
                "widens the total timeout for Feynman, never narrows it"
            )
        longest_total = max(self.ai_total_timeout_seconds, self.ai_feynman_timeout_seconds)
        if self.ai_breaker_probe_lease_seconds <= longest_total:
            problems.append(
                f"AI_BREAKER_PROBE_LEASE_SECONDS ({self.ai_breaker_probe_lease_seconds}) must "
                f"exceed the longest total timeout ({longest_total}): a shorter lease would "
                "let a slow Half-Open probe be judged missing and admit a second one, "
                "breaking A3's 'only 1 probe'"
            )
        if problems:
            raise ValueError("AI gateway config rejected:\n  - " + "\n  - ".join(problems))
        return self

    # ---------- derived session-cookie settings ----------
    @property
    def cookie_secure(self) -> bool:
        """Whether session cookies carry the ``Secure`` attribute (no request).

        Returns:
            bool: the explicit setting when one was given, else False. Without a
            request there is no browser hop to inspect, and guessing "production
            must be https" is exactly the assumption that signed every reader
            out on HTTP-only deployments. Request-aware callers use
            :meth:`cookie_secure_for` instead.
        """
        if self.session_cookie_secure is not None:
            return self.session_cookie_secure
        return False

    def cookie_secure_for(self, forwarded_proto: str | None) -> bool:
        """Whether session cookies carry ``Secure`` for THIS request's browser hop.

        Args:
            forwarded_proto: the ``X-Forwarded-Proto`` value nginx attaches
                (``http`` or ``https``); None when the header is absent.

        Returns:
            bool: the explicit setting when one was given; otherwise True only
            when the browser's own hop was https. A Secure cookie over plain
            HTTP is silently dropped by the browser, which reads as "signed in,
            then signed out on the next reload" -- so the auto rule must follow
            the real scheme, not APP_ENV.
        """
        if self.session_cookie_secure is not None:
            return self.session_cookie_secure
        return (forwarded_proto or "").strip().lower() == "https"

    def cookie_name_for(self, audience: str) -> str:
        """Return the refresh-cookie name for one token audience.

        Args:
            audience: ``kb-site-admin`` or ``kb-site-user``.

        Returns:
            str: the cookie name. An unknown audience falls back to the reader
            name rather than raising, because every caller passes a value read off
            a session row it already resolved -- so "unknown" cannot mean anything
            but the reader audience in practice.
        """
        return (
            self.session_cookie_admin
            if audience == self.jwt_audience_admin
            else self.session_cookie_user
        )

    def cookie_samesite_for(self, audience: str) -> Literal["lax", "strict", "none"]:
        """Return the SameSite policy for one token audience.

        The return type is the Literal union rather than ``str`` because
        ``Response.set_cookie`` accepts only that union; returning ``str`` would
        make every call site fail strict type checking even though the value is
        always one of the three.

        Args:
            audience: ``kb-site-admin`` or ``kb-site-user``.

        Returns:
            Literal["lax", "strict", "none"]: strict for the console, lax for
            readers.
        """
        return (
            self.session_cookie_samesite_admin
            if audience == self.jwt_audience_admin
            else self.session_cookie_samesite_user
        )

    # ---------- derived URLs ----------
    @property
    def sqlalchemy_url(self) -> str:
        """Async SQLAlchemy URL for PostgreSQL (asyncpg driver).

        Returns:
            str: a ``postgresql+asyncpg://`` URL built from DATABASE_URL
            when set, otherwise from the discrete POSTGRES_* values.
        """
        raw = self.database_url.strip()
        if not raw:
            raw = (
                f"postgresql://{self.postgres_user}:{self.postgres_password}"
                f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
            )
        raw = raw.replace("postgresql+asyncpg://", "postgresql://", 1)
        if raw.startswith("postgres://"):
            raw = "postgresql://" + raw[len("postgres://") :]
        if not raw.startswith("postgresql://"):
            raise ValueError(f"unsupported DATABASE_URL scheme: {raw.split('://', 1)[0]}")
        return "postgresql+asyncpg://" + raw[len("postgresql://") :]

    @property
    def sync_sqlalchemy_url(self) -> str:
        """Sync URL (psycopg-style) used by Alembic offline tooling.

        Returns:
            str: the same URL with the asyncpg driver stripped.
        """
        return self.sqlalchemy_url.replace("postgresql+asyncpg://", "postgresql://", 1)

    @property
    def redis_dsn(self) -> str:
        """Redis DSN for the cache client.

        Returns:
            str: ``redis://`` URL, embedding the password when set.
        """
        raw = self.redis_url.strip()
        if raw:
            return raw
        auth = f":{self.redis_password}@" if self.redis_password else ""
        return f"redis://{auth}{self.redis_host}:{self.redis_port}/{self.redis_db}"

    @property
    def broker_dsn(self) -> str:
        """Celery broker DSN, defaulting to the cache Redis instance.

        Returns:
            str: broker URL.
        """
        return self.celery_broker_url.strip() or self.redis_dsn

    @property
    def result_backend_dsn(self) -> str:
        """Celery result backend DSN.

        Returns:
            str: result backend URL.
        """
        return self.celery_result_backend.strip() or self.redis_dsn

    @property
    def max_body_bytes(self) -> int:
        """Request body cap for normal endpoints.

        Returns:
            int: bytes.
        """
        return self.max_body_mb * 1024 * 1024

    @property
    def max_upload_bytes(self) -> int:
        """Request body cap for the admin import endpoint.

        Returns:
            int: bytes.
        """
        return self.max_upload_mb * 1024 * 1024

    @property
    def is_production(self) -> bool:
        """Whether the app runs with APP_ENV=production.

        Returns:
            bool: True in production.
        """
        return self.app_env == "production"

    def rate(self, name: str) -> tuple[int, int]:
        """Resolve a named rate limit spec.

        Args:
            name: field name on this settings object, e.g. ``"rate_limit_login"``.

        Returns:
            tuple[int, int]: ``(limit, window_seconds)``.

        Raises:
            AttributeError: if the name does not exist.
        """
        return parse_rate(str(getattr(self, name)))

    def email_domain_allowed(self, email: str) -> bool:
        """Decide whether an address may register (A7).

        Both lists are compared case-insensitively and without a leading
        ``@``. The deny list always wins: an address is rejected if its
        domain appears there, even when the allow list would admit it. When
        the allow list is non-empty it acts as a whitelist, so any domain
        not listed is rejected; when it is empty, any non-denied domain is
        allowed.

        Args:
            email: the address being checked.

        Returns:
            bool: True when registration is permitted for this domain.
        """
        domain = email.rsplit("@", 1)[-1].strip().lower().lstrip("@")
        if not domain:
            return False
        if domain in {d.lower() for d in self.email_domains_deny}:
            return False
        allow = {d.lower() for d in self.email_domains_allow}
        if allow and domain not in allow:
            return False
        return True

    def safe_repr(self) -> dict[str, Any]:
        """Configuration snapshot with secrets masked, safe to log.

        Returns:
            dict[str, Any]: non-sensitive settings plus masked markers.
        """
        secret_fields = {
            "secret_key",
            "postgres_password",
            "redis_password",
            "smtp_password",
            "resend_api_key",
            "meili_api_key",
            "seed_admin_password",
            "hupijiao_appsecret",
        }
        data = self.model_dump()
        for key in secret_fields:
            if data.get(key):
                data[key] = "***set***"
        return data


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings singleton.

    Returns:
        Settings: cached configuration instance.
    """
    return Settings()


def reset_settings_cache() -> None:
    """Drop the cached settings so the next call re-reads the environment."""
    get_settings.cache_clear()
