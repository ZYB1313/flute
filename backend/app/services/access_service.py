"""Account access state: the single backend authority (v1.9).

全后端唯一判定函数 :func:`get_access`。不新增手工状态字段，一切由
``users.trial_*`` 与既有 licence 派生：

* ``activated``：已绑定有效激活码（licence ACTIVE 且未过期，或永久）；
* ``trial``：trial_started_at 非空且 now < trial_end；
* ``expired``：trial_started_at 非空且 now >= trial_end 且未激活。

优先级：管理员恒 activated（行为零变化）→ licence REVOKED 恒 expired
（吊销不因试用复活）→ 有效 licence → 试用窗口 → 到期。

总开关 ``trial_enabled=false``（DB 配置优先于 env）时派生状态短路：
试用中账号一律视为 expired，退回「必须激活码」旧逻辑；已激活账号与
管理员不受影响。回滚不动数据。

到期口径（D1）：注册成功起算，第 TRIAL_DAYS 个自然日 23:59:59
（Asia/Shanghai）到期。数据库统一存 UTC：到期时刻 = 注册日（北京）
+ TRIAL_DAYS 天的北京时间 00:00:00 转 UTC。示例：12 月 1 日 14:00
（北京）注册、TRIAL_DAYS=7 → 12 月 8 日 00:00（北京）= 12 月 7 日
23:59:59 到期。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import Cache, get_cache
from app.core.config import Settings, get_settings
from app.core.errors import AccountExpired
from app.models.activation import License
from app.models.enums import LicenseStatus, UserRole
from app.models.highlight import Highlight
from app.models.learning import LearningEntry
from app.models.trial import AiDailyUsage
from app.models.user import User
from app.services import config_service

__all__ = [
    "DATA_RETENTION_DAYS",
    "AccessInfo",
    "beijing_date",
    "check_access",
    "check_ai_rate",
    "compute_trial_end",
    "get_access",
    "trial_config",
    "try_consume_web_search",
]

#: D3：到期未激活账号的学习数据保留天数（固定口径）。
DATA_RETENTION_DAYS: Final[int] = 30

_BEIJING = ZoneInfo("Asia/Shanghai")

#: 派生状态字面量（与前端契约一致，不做数据库枚举）。
STATE_ACTIVATED: Final[str] = "activated"
STATE_TRIAL: Final[str] = "trial"
STATE_EXPIRED: Final[str] = "expired"


def beijing_date(now: datetime | None = None) -> date:
    """Return the Beijing calendar date for a UTC instant.

    Args:
        now: timezone-aware instant; defaults to the current UTC time.

    Returns:
        date: the Asia/Shanghai calendar date (D2 reset boundary).
    """
    instant = now or datetime.now(UTC)
    return instant.astimezone(_BEIJING).date()


def compute_trial_end(started_at: datetime, trial_days: int) -> datetime:
    """Compute the D1 expiry instant (UTC) for a trial start.

    Args:
        started_at: registration instant (timezone-aware, stored UTC).
        trial_days: configured trial length (>= 1).

    Returns:
        datetime: Beijing midnight after ``trial_days`` natural days,
        converted back to UTC. The last usable second is 23:59:59 of
        day ``trial_days`` Beijing time.
    """
    start_day = started_at.astimezone(_BEIJING).date()
    end_day = start_day + timedelta(days=max(1, trial_days))
    midnight = datetime(end_day.year, end_day.month, end_day.day, tzinfo=_BEIJING)
    return midnight.astimezone(UTC)


@dataclass(frozen=True)
class TrialConfig:
    """Resolved trial configuration (DB rows win over env defaults).

    Attributes:
        enabled: master switch; false short-circuits trial to expired.
        days: trial length in natural days (D5).
        ai_daily_limit: merged daily AI action cap for trial accounts (D2).
        ip_register_limit: new trial registrations per IP per 24h (D4).
        domain_blacklist: disposable email domains (D4), lowercased.
        credential_type: sponsor lookup credential kind (D6).
        physical_purge: hard-delete switch for over-retention data (D3).
    """

    enabled: bool
    days: int
    ai_daily_limit: int
    ip_register_limit: int
    domain_blacklist: frozenset[str]
    credential_type: str
    physical_purge: bool


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return default


def _as_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, parsed))


async def trial_config(session: AsyncSession, settings: Settings | None = None) -> TrialConfig:
    """Resolve trial configuration with DB-over-env precedence.

    Args:
        session: database session.
        settings: optional settings override (tests).

    Returns:
        TrialConfig: the effective configuration.
    """
    cfg = settings or get_settings()
    enabled = _as_bool(await config_service.get_config(session, "trial_enabled"), cfg.trial_enabled)
    days = _as_int(await config_service.get_config(session, "trial_days"), cfg.trial_days, 1, 365)
    ai_limit = _as_int(
        await config_service.get_config(session, "trial_ai_daily_limit"),
        cfg.trial_ai_daily_limit,
        1,
        100000,
    )
    ip_limit = _as_int(
        await config_service.get_config(session, "trial_ip_register_limit"),
        cfg.trial_ip_register_limit,
        1,
        100,
    )
    raw_blacklist = await config_service.get_config(session, "trial_email_domain_blacklist")
    if isinstance(raw_blacklist, list):
        domains = {str(d).strip().lower().lstrip("@") for d in raw_blacklist if str(d).strip()}
    else:
        domains = {
            d.strip().lower().lstrip("@")
            for d in cfg.trial_email_domain_blacklist.split(",")
            if d.strip()
        }
    credential = str(
        await config_service.get_config(session, "sponsor_lookup_credential_type")
        or cfg.sponsor_lookup_credential_type
    ).strip().lower()
    if credential not in {"order_no", "email"}:
        credential = "order_no"
    physical = _as_bool(
        await config_service.get_config(session, "trial_data_physical_purge"),
        cfg.trial_data_physical_purge,
    )
    return TrialConfig(
        enabled=enabled,
        days=days,
        ai_daily_limit=ai_limit,
        ip_register_limit=ip_limit,
        domain_blacklist=frozenset(domains),
        credential_type=credential,
        physical_purge=physical,
    )


def _licence_active(licence: License | None, now: datetime) -> bool:
    """Whether a licence currently grants full access.

    Args:
        licence: the user's entitlement, or None.
        now: current UTC instant.

    Returns:
        bool: True for an ACTIVE, unexpired (or perpetual) licence.
    """
    if licence is None:
        return False
    if licence.status == LicenseStatus.REVOKED:
        return False
    if licence.status != LicenseStatus.ACTIVE:
        return False
    return licence.expire_at is None or licence.expire_at > now


@dataclass(frozen=True)
class AccessInfo:
    """Derived access state plus everything ``GET /me/access`` returns.

    Attributes:
        state: activated / trial / expired.
        trial_end: ISO instant or None.
        days_left: natural days remaining (trial only; 0 when expired).
        day_index: 1-based trial day number (trial only).
        trial_days: configured trial length.
        ai_used_today: merged AI actions used today (Beijing day).
        ai_limit: daily cap (trial accounts only; None = unlimited).
        data_expires_at: retention deadline when expired, else None.
        stats: value-recap counters for the expiry modal.
    """

    state: str
    trial_end: str | None
    days_left: int
    day_index: int
    trial_days: int
    ai_used_today: int
    ai_limit: int | None
    data_expires_at: str | None
    stats: dict[str, int]

    def to_payload(self) -> dict[str, Any]:
        """Render the API payload (frontend contract, no client-side maths).

        Returns:
            dict[str, Any]: the ``GET /api/v1/me/access`` data object.
        """
        return {
            "state": self.state,
            "trial_end": self.trial_end,
            "days_left": self.days_left,
            "day_index": self.day_index,
            "trial_days": self.trial_days,
            "ai_used_today": self.ai_used_today,
            "ai_limit": self.ai_limit,
            "data_expires_at": self.data_expires_at,
            "stats": self.stats,
        }


async def _ai_used_today(
    session: AsyncSession, user_id: uuid.UUID, today: date, cache: Cache
) -> int:
    """Read today's merged AI counter: Redis hot path, DB fallback.

    Args:
        session: database session.
        user_id: the account.
        today: Beijing calendar date.
        cache: Redis cache wrapper.

    Returns:
        int: actions used today (0 when neither source has a count).
    """
    raw = await cache.get(cache.key("aidaily", str(user_id), today.isoformat()))
    if raw is not None:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    row = await session.scalar(
        select(AiDailyUsage.used).where(AiDailyUsage.user_id == user_id, AiDailyUsage.day == today)
    )
    return int(row or 0)


async def _trial_stats(session: AsyncSession, user: User, since: datetime | None) -> dict[str, int]:
    """Count the value-recap numbers for the expiry modal (需求四.2).

    画线 = highlights 行数；批注 = annotation 非空行数；AI 提问 =
    ai_daily_usage 累计（v1.9 起持久化）。逻辑删除的行不计入。

    Args:
        session: database session.
        user: the account.
        since: trial start (count only trial-period data); None = all time.

    Returns:
        dict[str, int]: lines / annotations / ai_asks.
    """
    hl_where = [Highlight.user_id == user.id, Highlight.deleted_at.is_(None)]
    if since is not None:
        hl_where.append(Highlight.created_at >= since)
    lines = int(
        await session.scalar(select(func.count()).select_from(Highlight).where(*hl_where)) or 0
    )
    annotations = int(
        await session.scalar(
            select(func.count())
            .select_from(Highlight)
            .where(*hl_where, Highlight.annotation.is_not(None), Highlight.annotation != "")
        )
        or 0
    )
    ai_where = [AiDailyUsage.user_id == user.id]
    if since is not None:
        ai_where.append(AiDailyUsage.day >= since.astimezone(_BEIJING).date())
    ai_asks = int(
        await session.scalar(select(func.coalesce(func.sum(AiDailyUsage.used), 0)).where(*ai_where))
        or 0
    )
    return {"lines": lines, "annotations": annotations, "ai_asks": ai_asks}


async def get_access(
    session: AsyncSession,
    user: User,
    *,
    settings: Settings | None = None,
    cache: Cache | None = None,
    now: datetime | None = None,
    with_stats: bool = False,
) -> AccessInfo:
    """Derive the account access state — the ONLY authority (v1.9).

    Args:
        session: database session.
        user: the account (entitlement loaded).
        settings: optional settings override.
        cache: optional Redis wrapper override.
        now: optional clock override (tests).
        with_stats: also compute the expiry-modal recap counters.

    Returns:
        AccessInfo: state and display data. Never raises for state itself.
    """
    cfg = settings or get_settings()
    store = cache or get_cache(cfg)
    instant = now or datetime.now(UTC)
    trial_cfg = await trial_config(session, cfg)

    # 显式查许可证而非依赖 relationship 懒加载：调用方可能刚 flush 完
    # user（entitlement 未加载），异步会话里读未加载关系会抛 MissingGreenlet。
    licence = await session.scalar(select(License).where(License.user_id == user.id))
    revoked = licence is not None and licence.status == LicenseStatus.REVOKED
    activated = user.role == UserRole.ADMIN or (
        not revoked and _licence_active(licence, instant)
    )

    trial_started = user.trial_started_at
    trial_end = user.trial_end
    in_trial_window = (
        trial_cfg.enabled
        and trial_started is not None
        and trial_end is not None
        and instant < trial_end
    )

    if activated:
        state = STATE_ACTIVATED
    elif revoked:
        state = STATE_EXPIRED
    elif in_trial_window:
        state = STATE_TRIAL
    elif trial_started is not None:
        # 到期，或总开关关闭时试用中账号短路为到期（回滚口径）。
        state = STATE_EXPIRED
    else:
        # 无试用起点也无 licence 的普通账号（历史遗留/测试号）：保持
        # 旧逻辑可读（scope 的 "none" 放行），不进到期弹窗流。
        state = STATE_ACTIVATED

    days_left = 0
    day_index = 0
    if state == STATE_TRIAL and trial_end is not None and trial_started is not None:
        end_day = trial_end.astimezone(_BEIJING).date()
        today = beijing_date(instant)
        days_left = max(0, (end_day - today).days)
        start_day = trial_started.astimezone(_BEIJING).date()
        day_index = max(1, (today - start_day).days + 1)

    ai_used = 0
    ai_limit: int | None = None
    if state == STATE_TRIAL:
        ai_used = await _ai_used_today(session, user.id, beijing_date(instant), store)
        ai_limit = trial_cfg.ai_daily_limit

    data_expires_at: str | None = None
    if state == STATE_EXPIRED and trial_end is not None and not activated:
        deadline = trial_end + timedelta(days=DATA_RETENTION_DAYS)
        data_expires_at = deadline.isoformat()

    stats: dict[str, int] = {"lines": 0, "annotations": 0, "ai_asks": 0}
    if with_stats and state == STATE_EXPIRED:
        stats = await _trial_stats(session, user, trial_started)

    return AccessInfo(
        state=state,
        trial_end=trial_end.isoformat() if trial_end is not None else None,
        days_left=days_left,
        day_index=day_index,
        trial_days=trial_cfg.days,
        ai_used_today=ai_used,
        ai_limit=ai_limit,
        data_expires_at=data_expires_at,
        stats=stats,
    )


async def check_access(
    session: AsyncSession,
    user: User,
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> AccessInfo:
    """Enforce the access gate for business endpoints.

    Args:
        session: database session.
        user: the account.
        settings: optional settings override.
        now: optional clock override.

    Returns:
        AccessInfo: the derived state when access is allowed.

    Raises:
        AccountExpired: state is expired (403, code ACCOUNT_EXPIRED).
    """
    info = await get_access(session, user, settings=settings, now=now)
    if info.state == STATE_EXPIRED:
        raise AccountExpired()
    return info


async def check_ai_rate(user: User, *, settings: Settings | None = None) -> None:
    """Cap how fast one account may call any AI feature, whatever its plan.

    Raises:
        TooManyRequests: too many AI requests within the window.
    """
    from app.core.errors import ErrorCode, TooManyRequests
    from app.core.ratelimit import get_rate_limiter

    cfg = settings or get_settings()
    limit, window = cfg.rate("rate_limit_ai_user")
    allowed, _current, retry_after = await get_rate_limiter(cfg).hit(
        "ai_user", f"user:{user.id}", limit, window
    )
    if not allowed:
        raise TooManyRequests(
            "提问太快了，歇一会儿再继续",
            code=ErrorCode.RATE_LIMITED,
            headers={"Retry-After": str(max(1, retry_after))},
        )


async def bump_ai_usage(
    session: AsyncSession,
    user: User,
    *,
    settings: Settings | None = None,
    cache: Cache | None = None,
    now: datetime | None = None,
) -> int:
    """Count one AI action against the trial daily cap (D2).

    只在试用态计数；激活/管理员不计数也不限额。Redis 为热路径判据，
    ai_daily_usage 表为持久化副本（跨天累计与故障回填）。Redis 故障时
    以 DB 计数兜底判定（fail-closed 到 DB，而不是放行无限次）。

    Args:
        session: database session.
        user: the account.
        settings: optional settings override.
        cache: optional Redis wrapper.
        now: optional clock override.

    Returns:
        int: today's merged count after this action.

    Raises:
        TooManyRequests: cap reached (429, code AI_DAILY_LIMIT).
    """
    from app.core.errors import ErrorCode, TooManyRequests

    cfg = settings or get_settings()
    await check_ai_rate(user, settings=cfg)
    store = cache or get_cache(cfg)
    instant = now or datetime.now(UTC)
    info = await get_access(session, user, settings=cfg, cache=store, now=instant)
    if info.state != STATE_TRIAL:
        return info.ai_used_today
    limit = info.ai_limit or trial_config_fallback_limit(cfg)
    today = beijing_date(instant)
    key = store.key("aidaily", str(user.id), today.isoformat())
    # 次日北京时间 00:00 过期（自然日重置），而不是滚动 24h。
    tomorrow = datetime.combine(today + timedelta(days=1), datetime.min.time(), tzinfo=_BEIJING)
    ttl = max(60, int((tomorrow.astimezone(UTC) - instant).total_seconds()))
    used = await store.incr(key, ttl=ttl)
    if used < 0:
        # Redis 故障：用 DB 当日计数兜底（不清零、不放行无限次）。
        used = await _ai_used_today(session, user.id, today, store) + 1
    if used > limit:
        raise TooManyRequests(
            f"今日试用额度已用完（{limit} 次），激活后可继续使用完整版，或明天再来",
            code=ErrorCode.AI_DAILY_LIMIT,
        )
    # 持久化副本：upsert 当日行（请求事务提交时一并落库）。
    row = await session.scalar(
        select(AiDailyUsage).where(AiDailyUsage.user_id == user.id, AiDailyUsage.day == today)
    )
    if row is None:
        row = AiDailyUsage(user_id=user.id, day=today, used=used)
        session.add(row)
    else:
        row.used = max(row.used, used)
        row.updated_at = instant
    await session.flush()
    return used


async def try_consume_web_search(
    user: User,
    *,
    limit: int,
    cache: Cache | None = None,
    now: datetime | None = None,
) -> bool:
    """Count one web-search attempt against the per-user daily cap (v1.2.4).

    与 :func:`bump_ai_usage` 同款的北京时间自然日口径，但**对所有用户计数**
    （搜索按次计费，激活用户也不能无限烧），且没有 DB 副本：Redis 故障时
    直接 fail-closed 返回 False（宁可不联网，也不放行无限次搜索）。超限不抛
    429 —— 调用方降级为书内拒答模板，用户体验是「本书未收录」而不是报错。

    Args:
        user: the account.
        limit: 当日联网次数上限（来自站点配置）。
        cache: optional Redis wrapper.
        now: optional clock override.

    Returns:
        bool: True 表示本次放行（计数已 +1）；False 表示超限或 Redis 故障。
    """
    store = cache or get_cache()
    instant = now or datetime.now(UTC)
    today = beijing_date(instant)
    key = store.key("websearch", str(user.id), today.isoformat())
    # 次日北京时间 00:00 过期（自然日重置），与试用日限同一口径。
    tomorrow = datetime.combine(today + timedelta(days=1), datetime.min.time(), tzinfo=_BEIJING)
    ttl = max(60, int((tomorrow.astimezone(UTC) - instant).total_seconds()))
    used = await store.incr(key, ttl=ttl)
    if used < 0:
        return False
    return used <= limit


async def bump_daily_count(user: User, bucket: str, limit: int) -> bool:
    """Count one paid third-party call against a per-user daily cap.

    与联网搜索次数同一口径（北京时间自然日、对所有用户计数）；Redis 故障时
    返回 False——按次付费的外部服务宁可暂停，也不能失去上限。

    Args:
        user: the account.
        bucket: counter name, e.g. ``"ink"``.
        limit: calls allowed per day.

    Returns:
        bool: whether this call may proceed (already counted).
    """
    store = get_cache()
    instant = datetime.now(UTC)
    today = beijing_date(instant)
    tomorrow = datetime.combine(today + timedelta(days=1), datetime.min.time(), tzinfo=_BEIJING)
    ttl = max(60, int((tomorrow.astimezone(UTC) - instant).total_seconds()))
    used = await store.incr(store.key(bucket, str(user.id), today.isoformat()), ttl=ttl)
    return 0 <= used <= limit


def trial_config_fallback_limit(cfg: Settings) -> int:
    """Env-only daily cap, used when the resolved config is unavailable.

    Args:
        cfg: settings instance.

    Returns:
        int: the env default daily limit.
    """
    return cfg.trial_ai_daily_limit


async def restore_trial_data(session: AsyncSession, user_id: uuid.UUID) -> int:
    """Un-delete logically purged learning data after activation (D3).

    Args:
        session: database session.
        user_id: the account being activated.

    Returns:
        int: number of restored rows (highlights + learning entries).
    """
    from sqlalchemy import update

    now = datetime.now(UTC)
    hl = await session.execute(
        update(Highlight)
        .where(Highlight.user_id == user_id, Highlight.deleted_at.is_not(None))
        .values(deleted_at=None)
    )
    le = await session.execute(
        update(LearningEntry)
        .where(LearningEntry.user_id == user_id, LearningEntry.deleted_at.is_not(None))
        .values(deleted_at=None)
    )
    # v3.3.0：费曼对话树同口径恢复。
    from app.models.feynman_tree import FeynmanSession

    await session.execute(
        update(FeynmanSession)
        .where(FeynmanSession.user_id == user_id, FeynmanSession.deleted_at.is_not(None))
        .values(deleted_at=None)
    )
    # V2.0.0（V-C1）：solve 用户态两表同口径恢复。
    from app.models.solve import SolveAttempt, SolveErrorItem

    sa = await session.execute(
        update(SolveAttempt)
        .where(SolveAttempt.user_id == user_id, SolveAttempt.deleted_at.is_not(None))
        .values(deleted_at=None)
    )
    sei = await session.execute(
        update(SolveErrorItem)
        .where(SolveErrorItem.user_id == user_id, SolveErrorItem.deleted_at.is_not(None))
        .values(deleted_at=None)
    )
    # V2.3.0：微项目学习记录同口径恢复。
    from app.models.pbl import PblMastery, PblSession

    pbl_restored = 0
    for model in (PblSession, PblMastery):
        back = await session.execute(
            update(model)
            .where(model.user_id == user_id, model.deleted_at.is_not(None))
            .values(deleted_at=None)
        )
        pbl_restored += int(getattr(back, "rowcount", 0) or 0)
    restored = (
        pbl_restored
        + int(getattr(hl, "rowcount", 0) or 0)
        + int(getattr(le, "rowcount", 0) or 0)
        + int(getattr(sa, "rowcount", 0) or 0)
        + int(getattr(sei, "rowcount", 0) or 0)
    )
    user = await session.get(User, user_id)
    if user is not None:
        user.trial_data_purged_at = None
    await session.flush()
    if restored:
        from app.models.enums import AuditAction
        from app.services.audit import write_audit

        await write_audit(
            session,
            action=AuditAction.TRIAL_DATA_PURGE,
            actor_user_id=user_id,
            target_type="user",
            target_id=str(user_id),
            detail={"restored": restored, "at": now.isoformat()},
        )
    return restored
