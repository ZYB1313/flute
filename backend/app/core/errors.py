"""Business exception hierarchy and unified error handling.

Every failure leaves the API as::

    {"code": 40301, "msg": "human readable text", "trace_id": "a1b2..."}

Codes are five digits: the first three mirror the HTTP status, the last
two identify the specific condition. This lets the frontend branch on a
stable number while the message stays translatable.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.trace import get_trace_id

__all__ = [
    "AccountExpired",
    "AiChartTrialLimit",
    "AppError",
    "BadRequest",
    "Conflict",
    "ErrorCode",
    "FieldValidationError",
    "Forbidden",
    "InternalError",
    "LicenseExpired",
    "NotFound",
    "PayloadTooLarge",
    "ServiceUnavailable",
    "SolveTrialLimit",
    "TooManyRequests",
    "TrialBlocked",
    "Unauthorized",
    "register_exception_handlers",
]

logger = logging.getLogger("kbsite.errors")


class ErrorCode:
    """Numeric error codes. Kept as plain ints for cheap comparison."""

    # 400xx -- bad request
    BAD_REQUEST: Final[int] = 40000
    VALIDATION_FAILED: Final[int] = 40001
    MALFORMED_JSON: Final[int] = 40003
    UNSUPPORTED_MEDIA: Final[int] = 40004

    # 413xx -- payload too large (mirrors HTTP 413)
    PAYLOAD_TOO_LARGE: Final[int] = 41300

    # 401xx -- authentication
    UNAUTHENTICATED: Final[int] = 40100
    TOKEN_EXPIRED: Final[int] = 40101
    TOKEN_INVALID: Final[int] = 40102
    SESSION_REVOKED: Final[int] = 40103
    ADMIN_REQUIRED: Final[int] = 40104
    #: Admin session ended because it sat idle past
    #: ``admin_session_idle_minutes``. Distinct from SESSION_REVOKED so the
    #: console can say "长时间未操作" instead of implying someone logged it out.
    SESSION_IDLE_TIMEOUT: Final[int] = 40105

    # 401xx -- verification code / registration
    CODE_NOT_FOUND: Final[int] = 40110
    CODE_EXPIRED: Final[int] = 40111
    CODE_WRONG: Final[int] = 40112
    CODE_EXHAUSTED: Final[int] = 40113
    CODE_RESEND_TOO_SOON: Final[int] = 40114
    EMAIL_ALREADY_REGISTERED: Final[int] = 40115
    EMAIL_NOT_REGISTERED: Final[int] = 40116
    EMAIL_DOMAIN_BLOCKED: Final[int] = 40117
    REGISTRATION_DISABLED: Final[int] = 40118
    #: Human verification was required and not satisfied. Distinct from a rate
    #: limit so the client knows to re-show the captcha rather than start a
    #: countdown timer.
    CAPTCHA_REQUIRED: Final[int] = 40119

    # 401xx -- activation code
    ACTIVATION_CODE_INVALID: Final[int] = 40120
    ACTIVATION_CODE_USED: Final[int] = 40121
    ACTIVATION_CODE_EXPIRED: Final[int] = 40122
    ACTIVATION_CODE_REVOKED: Final[int] = 40123
    ACTIVATION_SEATS_EXHAUSTED: Final[int] = 40124

    # 403xx -- authorization / license
    FORBIDDEN: Final[int] = 40300
    LICENSE_EXPIRED: Final[int] = 40301
    LICENSE_REVOKED: Final[int] = 40302
    NO_LICENSE: Final[int] = 40303
    SPACE_FORBIDDEN: Final[int] = 40304
    NODE_HIDDEN: Final[int] = 40305
    SHARE_PASSWORD_REQUIRED: Final[int] = 40306
    SHARE_PASSWORD_WRONG: Final[int] = 40307
    SIGNED_URL_INVALID: Final[int] = 40308
    SIGNED_URL_EXPIRED: Final[int] = 40309
    ACCOUNT_DISABLED: Final[int] = 40310
    #: v1.9 试用到期：除白名单外全部业务接口拒绝。前端拦截器按此码弹
    #: 常驻到期弹窗（ACCOUNT_EXPIRED 语义）。
    ACCOUNT_EXPIRED: Final[int] = 40311
    #: v1.9 试用态访问自建库：功能锁定，前端按此码跳试用锁落地页
    #: （TRIAL_BLOCKED 语义）。
    TRIAL_BLOCKED: Final[int] = 40312
    #: V2.0.0 刷题试用额度：大题陪写/改错题各 5 道（终身总量），用完前端
    #: 弹与自建库同款购买激活码弹窗（SOLVE_TRIAL_LIMIT 语义）。
    SOLVE_TRIAL_LIMIT: Final[int] = 40313
    #: V2.3.0 Micro PBL：免费「相似题示范」次数用完且 Credits 不足。前端弹
    #: 补充 Credits / 激活的引导，闭环环节本身永不受此限制。
    PBL_TRIAL_LIMIT: Final[int] = 40314
    #: v3.1.2 AI 图解试用额度：试用期内累计 3 次成功/进行中的生成用完（403）。
    #: 失败并退款的生成不占额度；激活账号不受此限制。
    AI_CHART_TRIAL_LIMIT: Final[int] = 40315

    # 404xx
    NOT_FOUND: Final[int] = 40400
    NODE_NOT_FOUND: Final[int] = 40401
    SPACE_NOT_FOUND: Final[int] = 40402
    USER_NOT_FOUND: Final[int] = 40403
    VIEW_NOT_FOUND: Final[int] = 40404
    SHARE_NOT_FOUND: Final[int] = 40405
    ASSET_NOT_FOUND: Final[int] = 40406

    # 409xx
    CONFLICT: Final[int] = 40900
    PATH_ALREADY_EXISTS: Final[int] = 40901
    TITLE_DUPLICATED: Final[int] = 40902
    SLUG_TAKEN: Final[int] = 40903
    IMPORT_IN_PROGRESS: Final[int] = 40904

    # 422xx / 429xx / 5xx
    UNPROCESSABLE: Final[int] = 42200
    RATE_LIMITED: Final[int] = 42900
    #: v1.9 试用账号当日 AI 动作额度用完（D2，AI_DAILY_LIMIT 语义）。
    AI_DAILY_LIMIT: Final[int] = 42901
    INTERNAL: Final[int] = 50000
    DATABASE_ERROR: Final[int] = 50001
    STORAGE_ERROR: Final[int] = 50002
    MAIL_ERROR: Final[int] = 50003
    SEARCH_ERROR: Final[int] = 50004
    UPSTREAM_ERROR: Final[int] = 50005
    SERVICE_UNAVAILABLE: Final[int] = 50300


class AppError(Exception):
    """Base class for every business error raised by the application.

    Attributes:
        code: stable numeric code, see :class:`ErrorCode`.
        status_code: HTTP status to return.
        msg: user-facing message. Must be safe to show to end users.
        detail: operator-facing context. Logged, never sent to the client.
        headers: extra response headers (e.g. ``Retry-After``).
    """

    code: int = ErrorCode.BAD_REQUEST
    status_code: int = status.HTTP_400_BAD_REQUEST
    default_msg: str = "请求有误，请检查后重试"

    def __init__(
        self,
        msg: str | None = None,
        *,
        code: int | None = None,
        status_code: int | None = None,
        detail: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Build a business error.

        Args:
            msg: user-facing message; falls back to ``default_msg``.
            code: overrides the class-level code.
            status_code: overrides the class-level HTTP status.
            detail: operator context, logged only.
            headers: additional response headers.
        """
        super().__init__(msg or self.default_msg)
        self.msg = msg or self.default_msg
        self.code = code if code is not None else self.code
        self.status_code = status_code if status_code is not None else self.status_code
        self.detail = detail
        self.headers = headers or {}

    def to_payload(self, trace_id: str) -> dict[str, Any]:
        """Render the JSON body sent to the client.

        Args:
            trace_id: request trace id to include for support.

        Returns:
            dict[str, Any]: ``{code, msg, trace_id}``.
        """
        return {"code": self.code, "msg": self.msg, "trace_id": trace_id}


class BadRequest(AppError):
    """Malformed or semantically invalid client input (400)."""

    code = ErrorCode.BAD_REQUEST
    status_code = status.HTTP_400_BAD_REQUEST
    default_msg = "请求参数有误"


class FieldValidationError(AppError):
    """Field-level validation failure surfaced to the caller (400).

    Named distinctly from ``pydantic.ValidationError`` so that registering
    a handler for one never shadows the other.
    """

    code = ErrorCode.VALIDATION_FAILED
    status_code = status.HTTP_400_BAD_REQUEST
    default_msg = "字段校验未通过"


class PayloadTooLarge(AppError):
    """Request body exceeds the configured cap (413)."""

    code = ErrorCode.PAYLOAD_TOO_LARGE
    status_code = status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
    default_msg = "请求内容过大"


class Unauthorized(AppError):
    """Missing or unusable credentials (401)."""

    code = ErrorCode.UNAUTHENTICATED
    status_code = status.HTTP_401_UNAUTHORIZED
    default_msg = "请先登录"


class Forbidden(AppError):
    """Authenticated but not allowed (403)."""

    code = ErrorCode.FORBIDDEN
    status_code = status.HTTP_403_FORBIDDEN
    default_msg = "没有访问权限"


class LicenseExpired(Forbidden):
    """License expired: login still works, content is denied (403)."""

    code = ErrorCode.LICENSE_EXPIRED
    default_msg = "订阅已到期，请联系站长续期"


class AccountExpired(Forbidden):
    """Trial ended without activation: only the whitelist stays open (403).

    v1.9 到期口径（D1）由 ``access_service.get_access`` 唯一判定；前端
    拦截器收到此码即弹常驻到期弹窗，购买/查询/兑换是仅有的出口。
    """

    code = ErrorCode.ACCOUNT_EXPIRED
    default_msg = "试用已结束，购买激活码或查询已购激活码后继续使用"


class TrialBlocked(Forbidden):
    """Trial accounts cannot use the self-build library (403).

    v1.9：自建库是激活专属功能。前端收到此码跳试用锁落地页（不是 toast）。
    """

    code = ErrorCode.TRIAL_BLOCKED
    default_msg = "自建库为激活专属功能，购买激活码后即可使用"


class SolveTrialLimit(Forbidden):
    """Trial solve quota exhausted: 5 problems per mode, lifetime (403).

    V2.0.0：大题陪写与改错题对试用账号各限 5 道。前端收到此码弹与自建库
    同款的购买激活码弹窗，兑换激活后不限次。
    """

    code = ErrorCode.SOLVE_TRIAL_LIMIT
    default_msg = "试用额度已用完（每个模式各 5 道题），购买激活码后不限次"


class PblTrialLimit(Forbidden):
    """Free worked-example quota used up and the wallet cannot pay (403).

    V2.3.0：每账号赠若干次免费的「相似题完整示范」。用完后走 Credits；余额
    不足时返回本错误。理思路、落子、提示、交付都不经过这里，永远免费。
    """

    code = ErrorCode.PBL_TRIAL_LIMIT
    default_msg = "免费示范次数已用完，补充 Credits 后可继续解锁；学习闭环本身始终免费"


class AiChartTrialLimit(Forbidden):
    """Trial AI-chart allowance exhausted (403).

    Trial accounts may create a fixed lifetime number of interactive charts
    (default 3). Only delivered charts and in-flight reservations count;
    failed/refunded generations do not consume the allowance. Activated and
    admin accounts are unlimited and never reach this error.
    """

    code = ErrorCode.AI_CHART_TRIAL_LIMIT
    default_msg = "试用期内 AI 生图次数已用完，激活账号后可继续使用"


class NotFound(AppError):
    """Resource does not exist or is invisible to this caller (404)."""

    code = ErrorCode.NOT_FOUND
    status_code = status.HTTP_404_NOT_FOUND
    default_msg = "内容不存在"


class Conflict(AppError):
    """State collision, e.g. duplicate path or slug (409)."""

    code = ErrorCode.CONFLICT
    status_code = status.HTTP_409_CONFLICT
    default_msg = "与现有数据冲突"


class TooManyRequests(AppError):
    """Rate limit exceeded (429)."""

    code = ErrorCode.RATE_LIMITED
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    default_msg = "操作过于频繁，请稍后再试"


class InternalError(AppError):
    """Unexpected server-side failure (500)."""

    code = ErrorCode.INTERNAL
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_msg = (
        "服务器内部错误：本次操作未能完成，请稍后重试；若持续出现请联系管理员并附上请求编号"
    )


class ServiceUnavailable(AppError):
    """A required dependency is down (503)."""

    code = ErrorCode.SERVICE_UNAVAILABLE
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_msg = "服务暂时不可用，请稍后重试"


def _resolve_trace_id(request: Request) -> str:
    """Return the trace id for a request.

    Prefers ``request.state.trace_id`` (set by the trace middleware) over
    the contextvar. Starlette dispatches a fully-unhandled Exception to
    its own ServerErrorMiddleware, which runs outside the user middleware
    stack -- there the contextvar has already been reset, but the request
    state survives. Falling back to the contextvar keeps the helper
    usable in code paths with no Request at all.

    Args:
        request: the incoming request.

    Returns:
        str: the trace id, or ``"-"`` when unavailable.
    """
    state_id = getattr(request.state, "trace_id", None)
    if state_id:
        return str(state_id)
    return get_trace_id()


def _json_error(
    request: Request,
    status_code: int,
    code: int,
    msg: str,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Build the standard error response.

    Args:
        request: originating request, used for logging and trace id.
        status_code: HTTP status.
        code: business code.
        msg: user-facing message.
        headers: extra headers such as Retry-After.

    Returns:
        JSONResponse: the ``{code, msg, trace_id}`` body.
    """
    trace_id = _resolve_trace_id(request)
    return JSONResponse(
        status_code=status_code,
        content={"code": code, "msg": msg, "trace_id": trace_id},
        headers=headers or {},
        media_type="application/json; charset=utf-8",
    )


def _client_ip(request: Request) -> str:
    """Best-effort client IP for error logs.

    Args:
        request: the incoming request.

    Returns:
        str: remote address.
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "-"


#: 字段名 → 读者能看懂的说法。K4 要求错误人话化，而字段名本身是英文标识符，
#: 直接拼进提示等于把内部结构泄漏给读者，且读者也不知道该改哪里。
_FIELD_LABELS: dict[str, str] = {
    "turn_index": "题目序号",
    "question_count": "题数",
    "chapter": "章节",
    "level": "熟练度",
    "user_text": "你的回答",
    "history": "对话历史",
    "round_id": "本轮标识",
    "closing": "收尾请求",
    "email": "邮箱",
    "code": "验证码",
    "password": "密码",
    "slug": "知识库标识",
    "messages": "对话内容",
    "mode": "模式",
    "answers": "作答",
    "submission_id": "提交标识",
    "session_type": "会话类型",
    "days": "天数",
    "status": "状态",
    "count": "数量",
    "seats": "可用次数",
    "name": "名称",
    "title": "标题",
}


def _humanise_validation(loc: str, err: dict[str, Any]) -> str:
    """Turn one Pydantic error into a sentence a reader can act on (K4).

    Args:
        loc: dotted field path, already stripped of body/query/path prefixes.
        err: one entry from ``exc.errors()``.

    Returns:
        str: a Chinese sentence. Never contains the raw English ``msg``.

    The raw error still goes to the log verbatim, so nothing is lost for
    debugging -- only the *reader-facing* text is translated. Before this, a
    Feynman round-trip bug surfaced as
    ``turn_index: Input should be greater than or equal to 1`` in the chat panel,
    which tells a student nothing and violates K4's "no English exceptions".
    """
    leaf = loc.rsplit(".", 1)[-1] if loc else ""
    label = _FIELD_LABELS.get(leaf, "提交的内容")
    kind = str(err.get("type", ""))
    ctx = err.get("ctx") or {}

    if kind in {"greater_than_equal", "greater_than"}:
        bound = ctx.get("ge", ctx.get("gt"))
        return f"{label}太小了，请从 {bound} 开始" if bound is not None else f"{label}太小了"
    if kind in {"less_than_equal", "less_than"}:
        bound = ctx.get("le", ctx.get("lt"))
        return f"{label}太大了，最多 {bound}" if bound is not None else f"{label}太大了"
    if kind in {"string_too_short", "too_short"}:
        return f"{label}不能为空"
    if kind in {"string_too_long", "too_long"}:
        limit = ctx.get("max_length")
        return f"{label}太长了，请精简到 {limit} 字以内" if limit else f"{label}太长了"
    if kind == "missing":
        return f"缺少{label}"
    if kind in {"enum", "literal_error"}:
        return f"{label}的取值不在允许范围内"
    if kind in {"int_parsing", "int_type", "float_parsing", "float_type"}:
        return f"{label}需要填写数字"
    if kind in {"string_type", "string_parsing"}:
        return f"{label}需要填写文字"
    if kind in {"list_type", "too_long_list"}:
        return f"{label}的条目数量不符合要求"
    if kind == "value_error":
        return f"{label}不符合要求"
    if kind == "extra_forbidden":
        return f"{label}不是可接受的字段"
    return f"{label}不符合要求，请检查后重试"


def register_exception_handlers(app: FastAPI) -> None:
    """Install the unified exception handlers on the application.

    Handler order matters: Starlette dispatches on the most specific
    registered class, so every handler here must be idempotent and must
    never raise.

    Args:
        app: FastAPI application to configure.
    """

    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        """Convert an AppError into the standard body.

        Args:
            request: incoming request.
            exc: raised business error.

        Returns:
            JSONResponse: error payload.
        """
        level = logging.WARNING if exc.status_code < 500 else logging.ERROR
        logger.log(
            level,
            "app_error code=%s status=%s path=%s ip=%s detail=%r",
            exc.code,
            exc.status_code,
            request.url.path,
            _client_ip(request),
            exc.detail,
        )
        return _json_error(request, exc.status_code, exc.code, exc.msg, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _handle_request_validation(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Flatten Pydantic request errors into a readable message.

        Args:
            request: incoming request.
            exc: FastAPI request validation error.

        Returns:
            JSONResponse: error payload listing the offending fields.
        """
        problems: list[str] = []
        for err in exc.errors()[:8]:
            loc = ".".join(str(p) for p in err.get("loc", ()) if p not in ("body", "query", "path"))
            problems.append(_humanise_validation(loc, err))
        msg = "；".join(problems) if problems else "提交的内容不符合要求，请检查后重试"
        logger.warning(
            "validation_error path=%s ip=%s errors=%s",
            request.url.path,
            _client_ip(request),
            exc.errors()[:8],
        )
        return _json_error(request, 400, ErrorCode.VALIDATION_FAILED, msg)

    @app.exception_handler(PydanticValidationError)
    async def _handle_pydantic_validation(
        request: Request, exc: PydanticValidationError
    ) -> JSONResponse:
        """Handle Pydantic errors raised outside request parsing.

        Args:
            request: incoming request.
            exc: validation error.

        Returns:
            JSONResponse: error payload.
        """
        logger.warning("pydantic_error path=%s err=%s", request.url.path, exc.error_count())
        return _json_error(request, 400, ErrorCode.VALIDATION_FAILED, "数据格式校验未通过")

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Normalise framework-raised HTTP exceptions to our body shape.

        Args:
            request: incoming request.
            exc: Starlette HTTP exception.

        Returns:
            JSONResponse: error payload.
        """
        code = exc.status_code * 100
        msg_map = {
            401: "请先登录",
            403: "没有访问权限",
            404: "内容不存在",
            405: "请求方法不被允许",
            429: "操作过于频繁，请稍后再试",
        }
        msg = msg_map.get(exc.status_code, str(exc.detail) or "请求有误")
        headers = dict(exc.headers or {})
        if exc.status_code == 401:
            headers.setdefault("WWW-Authenticate", "Bearer")
        return _json_error(request, exc.status_code, code, msg, headers)

    @app.exception_handler(IntegrityError)
    async def _handle_integrity_error(request: Request, exc: IntegrityError) -> JSONResponse:
        """Turn constraint violations into 409 instead of leaking SQL.

        Args:
            request: incoming request.
            exc: SQLAlchemy integrity error.

        Returns:
            JSONResponse: conflict payload. The raw SQL text is logged
            but never returned, so schema details cannot be probed.
        """
        origin = getattr(exc, "orig", exc)
        logger.error(
            "integrity_error path=%s ip=%s origin=%s",
            request.url.path,
            _client_ip(request),
            origin,
        )
        text = str(origin).lower()
        if "duplicate key" in text or "unique" in text:
            return _json_error(request, 409, ErrorCode.CONFLICT, "数据已存在，请勿重复提交")
        if "foreign key" in text:
            return _json_error(request, 409, ErrorCode.CONFLICT, "关联数据不存在或已被引用")
        return _json_error(request, 409, ErrorCode.CONFLICT, "数据冲突，请刷新后重试")

    @app.exception_handler(SQLAlchemyError)
    async def _handle_db_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        """Hide database internals behind a generic 500.

        Args:
            request: incoming request.
            exc: SQLAlchemy error.

        Returns:
            JSONResponse: internal error payload.
        """
        logger.exception(
            "database_error path=%s ip=%s",
            request.url.path,
            _client_ip(request),
            exc_info=exc,
        )
        return _json_error(
            request,
            500,
            ErrorCode.DATABASE_ERROR,
            "数据库异常：服务暂时无法读写数据（可能正在维护或连接中断），请稍后重试；"
            "若持续出现请联系管理员并附上请求编号。",
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        """Last-resort handler.

        The traceback is logged with the trace id but the client only
        receives the generic message, so internals never leak.

        Args:
            request: incoming request.
            exc: unhandled exception.

        Returns:
            JSONResponse: internal error payload.
        """
        logger.exception(
            "unhandled_error path=%s ip=%s trace=%s",
            request.url.path,
            _client_ip(request),
            _resolve_trace_id(request),
            exc_info=exc,
        )
        return _json_error(request, 500, ErrorCode.INTERNAL, InternalError.default_msg)
