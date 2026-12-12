"""MinerU v4 client and error interpretation (v1.3).

Why a presigned upload instead of "give MinerU a URL"
-----------------------------------------------------
``POST /api/v4/extract/task`` takes a *public* file URL. Using it would require
this server to expose every user's uploaded PDF on the open internet — a privacy
regression for a site whose whole promise is private libraries. The batch endpoint
``POST /api/v4/file-urls/batch`` instead returns a **presigned PUT URL**; we upload
the bytes straight to storage and MinerU picks them up. Probed working. The user's
file is never served publicly by us.

Error interpretation is a product requirement
---------------------------------------------
The operator asked for "解读各种错误码，提示用户耐心等待". So every upstream failure
is mapped to a :class:`ParseErrorInfo` carrying a plain-language explanation, a
``retryable`` flag, and whether the user should simply wait. Congestion is *not*
an error the user caused: it gets "排队中，请耐心等待" and an automatic retry,
while a genuinely broken file gets "这份文件无法解析" and no pointless retries.

Never leak upstream text
------------------------
K4: raw tracebacks, tokens and upstream JSON never reach the user. ``detail`` is
our own sentence; the raw code is kept for the admin page only.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Final

import httpx

__all__ = [
    "MINERU_BASE",
    "PARSE_ERRORS",
    "ParseErrorInfo",
    "PartResult",
    "download_zip",
    "explain_error",
    "poll_batch",
    "request_upload_urls",
    "upload_bytes",
]

MINERU_BASE: Final[str] = "https://mineru.net/api/v4"

#: Page ceiling per MinerU part. The operator asked to split above 200 pages;
#: official docs quote both 200 and 600, so 200 is the safe, ratified threshold.
SPLIT_THRESHOLD: Final[int] = 200

#: Polling cadence and ceiling. A 200-page part can take minutes, but the ceiling
#: must fit inside the Celery soft limit (45 min for the whole job) with room for
#: the build stage — otherwise the task is killed mid-flight and the user sees a
#: generic failure instead of an actionable one.
_POLL_INTERVAL: Final[float] = 5.0
_POLL_TIMEOUT: Final[float] = 60.0 * 18

#: TOTAL wall-clock ceiling per HTTP call.
#:
#: httpx's ``timeout=`` is per-socket-operation (connect/read/write/pool), NOT a
#: total: an upstream that dribbles one byte every 50 seconds never trips a read
#: timeout, so a request can hang indefinitely while looking "alive". That is the
#: most likely technical cause of a parse that never finishes. Every call is
#: therefore ALSO wrapped in ``asyncio.wait_for``, which bounds the whole thing.
_CALL_TIMEOUT: Final[float] = 120.0
_UPLOAD_TIMEOUT: Final[float] = 600.0
_DOWNLOAD_TIMEOUT: Final[float] = 600.0

#: Transient-failure retry budget for ONE part's upload/poll/download chain.
#: A single dropped TCP connection used to fail the whole job ("平台内部处理
#: 异常" at the upload stage, reported repeatedly on the live site): the object
#: storage PUT and the poll GET cross the public internet and occasionally reset.
#: Retrying the *part* in place is safe -- nothing is charged until a part fully
#: succeeds -- and turns most of those blips into invisible recoveries.
_TRANSIENT_ATTEMPTS: Final[int] = 3
_TRANSIENT_BACKOFF: Final[float] = 2.0
_RETRYABLE_HTTP: Final[frozenset[int]] = frozenset({408, 429, 500, 502, 503, 504})


@dataclass(frozen=True, slots=True)
class ParseErrorInfo:
    """A user-facing explanation of one failure.

    Attributes:
        code: our stable machine code (stored on the job).
        message: plain-language sentence for the user (K4).
        retryable: whether pressing retry can plausibly help.
        wait: whether the right advice is "be patient" rather than "fix something".
    """

    code: str
    message: str
    retryable: bool
    wait: bool = False


#: Mapping from upstream/HTTP conditions to user-facing explanations.
#: Keys are our own codes; ``explain_error`` decides which one applies.
PARSE_ERRORS: Final[dict[str, ParseErrorInfo]] = {
    "congested": ParseErrorInfo(
        "congested",
        "解析服务当前排队较多，正在等待处理。这不需要你做任何操作，请耐心等待。",
        True,
        True,
    ),
    "rate_limited": ParseErrorInfo(
        "rate_limited",
        "解析请求过于密集，已自动放缓节奏稍后重试。请耐心等待。",
        True,
        True,
    ),
    "token_expired": ParseErrorInfo(
        "token_expired",
        "解析服务凭据已过期，平台需要更新后才能继续。请稍后重试或联系管理员。",
        True,
        False,
    ),
    "token_invalid": ParseErrorInfo(
        "token_invalid",
        "解析服务凭据无效，平台需要检查配置。请联系管理员。",
        False,
        False,
    ),
    "no_token": ParseErrorInfo(
        "no_token",
        "平台尚未配置可用的解析服务，暂时无法解析。请联系管理员。",
        False,
        False,
    ),
    "quota_upstream": ParseErrorInfo(
        "quota_upstream",
        "今日解析额度已用满，剩余任务将在明日优先处理。你也可以稍后重试。",
        True,
        True,
    ),
    "file_too_large": ParseErrorInfo(
        "file_too_large",
        "文件过大，超出解析服务上限。请压缩或拆分后再上传。",
        False,
        False,
    ),
    "too_many_pages": ParseErrorInfo(
        "too_many_pages",
        "单个分片页数超出解析服务上限，平台会自动重新拆分。请重试。",
        True,
        False,
    ),
    "bad_file": ParseErrorInfo(
        "bad_file",
        "这份文件无法解析：可能已损坏、被加密，或不含可识别内容。请换一份文件。",
        False,
        False,
    ),
    "scanned_only": ParseErrorInfo(
        "scanned_only",
        "这份文件主要是扫描图片，解析结果可能不完整。可继续，但建议核对内容。",
        True,
        False,
    ),
    "upstream_error": ParseErrorInfo(
        "upstream_error",
        "解析服务暂时出错，未能完成本次解析。可以重试。",
        True,
        False,
    ),
    "internal_error": ParseErrorInfo(
        "internal_error",
        "平台内部处理异常，未能完成本次解析（不是解析服务故障）。可以重试；"
        "若反复出现请联系管理员。",
        True,
        False,
    ),
    "timeout": ParseErrorInfo(
        "timeout",
        "解析耗时超出预期，已停止等待。文档较大时容易发生，可以重试。",
        True,
        True,
    ),
    "network": ParseErrorInfo(
        "network",
        "与解析服务的连接中断。可以重试。",
        True,
        False,
    ),
    "model_error": ParseErrorInfo(
        "model_error",
        "建库模型暂时出错，未能完成笔记生成。可以重试。",
        True,
        False,
    ),
    "model_key": ParseErrorInfo(
        "model_key",
        "建库模型凭据无效或额度不足，平台需要检查配置。请联系管理员。",
        False,
        False,
    ),
    "contract_failed": ParseErrorInfo(
        "contract_failed",
        "生成的笔记未通过质量校验，已尝试自动修复但仍未达标。可以重试。",
        True,
        False,
    ),
    "output_truncated": ParseErrorInfo(
        "output_truncated",
        "模型输出达到长度上限被截断，平台会自动缩小分段重试；若仍失败请重试任务，"
        "已完成的分片不会重复计费。",
        True,
        False,
    ),
    "cancelled": ParseErrorInfo(
        "cancelled", "任务已取消。", False, False
    ),
}


def explain_error(
    *,
    http_status: int | None = None,
    upstream_code: Any = None,
    upstream_msg: str = "",
    exc: Exception | None = None,
) -> ParseErrorInfo:
    """Translate an upstream failure into a user-facing explanation.

    Args:
        http_status: HTTP status when a response was received.
        upstream_code: MinerU's ``code`` field (0 means success).
        upstream_msg: MinerU's ``msg`` (used only for keyword matching, never shown).
        exc: transport exception, if any.

    Returns:
        ParseErrorInfo: the explanation. Unknown conditions fall back to a
        retryable generic error rather than an unexplained crash.
    """
    if isinstance(exc, httpx.TimeoutException | asyncio.TimeoutError):
        return PARSE_ERRORS["timeout"]
    if isinstance(exc, Exception):
        # httpx.HTTPError plus anything a transport can raise (e.g. an invalid
        # redirect Location from object storage). Must never escape as a raw
        # crash: that path reads as "平台内部处理异常" and is not retried.
        return PARSE_ERRORS["network"]

    blob = f"{upstream_msg}".lower()

    if http_status == 429:
        return PARSE_ERRORS["rate_limited"]
    if http_status in (401, 403):
        if "expire" in blob or "过期" in blob:
            return PARSE_ERRORS["token_expired"]
        return PARSE_ERRORS["token_invalid"]
    if http_status == 413:
        return PARSE_ERRORS["file_too_large"]
    if http_status is not None and http_status >= 500:
        return PARSE_ERRORS["upstream_error"]

    if "expire" in blob or "过期" in blob:
        return PARSE_ERRORS["token_expired"]
    if "token" in blob and ("invalid" in blob or "无效" in blob):
        return PARSE_ERRORS["token_invalid"]
    if "page" in blob and ("limit" in blob or "exceed" in blob or "超" in blob):
        return PARSE_ERRORS["too_many_pages"]
    if "size" in blob and ("limit" in blob or "exceed" in blob or "超" in blob):
        return PARSE_ERRORS["file_too_large"]
    if "quota" in blob or "额度" in blob or "limit exceeded" in blob:
        return PARSE_ERRORS["quota_upstream"]
    if "queue" in blob or "排队" in blob or "busy" in blob or "congest" in blob:
        return PARSE_ERRORS["congested"]
    if "encrypt" in blob or "加密" in blob or "password" in blob:
        return PARSE_ERRORS["bad_file"]
    if "corrupt" in blob or "损坏" in blob or "invalid pdf" in blob or "parse failed" in blob:
        return PARSE_ERRORS["bad_file"]

    if upstream_code not in (None, 0, "0"):
        return PARSE_ERRORS["upstream_error"]
    return PARSE_ERRORS["upstream_error"]


@dataclass(frozen=True, slots=True)
class PartResult:
    """One part's outcome.

    Attributes:
        index: part index (0-based).
        ok: whether parsing succeeded.
        zip_url: where to fetch the markdown+images zip, when successful.
        error: explanation when it failed.
        state: last upstream state string, for the admin page.
    """

    index: int
    ok: bool
    zip_url: str = ""
    error: ParseErrorInfo | None = None
    state: str = ""


async def request_upload_urls(
    client: httpx.AsyncClient,
    *,
    token: str,
    parts: list[tuple[str, str]],
    model_version: str = "vlm",
) -> tuple[str, list[str], ParseErrorInfo | None]:
    """Ask MinerU for presigned upload URLs, one per part.

    Args:
        client: shared HTTP client.
        token: plaintext API token (server-side only).
        parts: ``(filename, data_id)`` per part.
        model_version: ``vlm`` (recommended) or ``pipeline``.

    Returns:
        tuple: ``(batch_id, upload_urls, error)``. On failure the first two are
        empty and ``error`` explains it.
    """
    body = {
        "files": [{"name": name, "data_id": data_id} for name, data_id in parts],
        "model_version": model_version,
        "enable_formula": True,
        "enable_table": True,
    }
    last_err: ParseErrorInfo = PARSE_ERRORS["network"]
    for attempt in range(_TRANSIENT_ATTEMPTS):
        transient = False
        try:
            resp = await asyncio.wait_for(
                client.post(
                    f"{MINERU_BASE}/file-urls/batch",
                    headers={"Authorization": f"Bearer {token}"},
                    json=body,
                    timeout=60.0,
                ),
                timeout=_CALL_TIMEOUT,
            )
        except Exception as exc:  # classified below, never escapes
            last_err = explain_error(exc=exc)
            transient = True
        else:
            try:
                payload = resp.json()
            except ValueError:
                payload = {}
            if resp.status_code == 200 and payload.get("code") in (0, "0"):
                data = payload.get("data") or {}
                urls = data.get("file_urls") or []
                batch_id = str(data.get("batch_id") or "")
                if batch_id and len(urls) == len(parts):
                    return batch_id, [str(u) for u in urls], None
                last_err = PARSE_ERRORS["upstream_error"]
            else:
                last_err = explain_error(
                    http_status=resp.status_code,
                    upstream_code=payload.get("code"),
                    upstream_msg=str(payload.get("msg") or ""),
                )
                transient = resp.status_code in _RETRYABLE_HTTP
        if not transient:
            return "", [], last_err
        if attempt + 1 < _TRANSIENT_ATTEMPTS:
            await asyncio.sleep(_TRANSIENT_BACKOFF * (attempt + 1))
    return "", [], last_err


async def upload_bytes(
    client: httpx.AsyncClient, *, url: str, data: bytes
) -> ParseErrorInfo | None:
    """PUT one part's bytes to its presigned URL.

    Args:
        client: shared HTTP client.
        url: presigned PUT URL from :func:`request_upload_urls`.
        data: the PDF bytes for this part.

    Returns:
        ParseErrorInfo | None: None on success.
    """
    last_err: ParseErrorInfo = PARSE_ERRORS["network"]
    for attempt in range(_TRANSIENT_ATTEMPTS):
        transient = False
        try:
            resp = await asyncio.wait_for(
                client.put(url, content=data, timeout=300.0),
                timeout=_UPLOAD_TIMEOUT,
            )
        except Exception as exc:  # classified below, never escapes
            last_err = explain_error(exc=exc)
            transient = True
        else:
            if resp.status_code < 300:
                return None
            last_err = explain_error(http_status=resp.status_code)
            transient = resp.status_code in _RETRYABLE_HTTP
        if not transient:
            return last_err
        if attempt + 1 < _TRANSIENT_ATTEMPTS:
            await asyncio.sleep(_TRANSIENT_BACKOFF * (attempt + 1))
    return last_err


async def poll_batch(
    client: httpx.AsyncClient,
    *,
    token: str,
    batch_id: str,
    part_count: int,
    on_progress: Any = None,
    should_cancel: Any = None,
) -> list[PartResult]:
    """Poll a batch until every part is terminal or the ceiling is reached.

    Args:
        client: shared HTTP client.
        token: plaintext API token.
        batch_id: batch to poll.
        part_count: how many parts to expect.
        on_progress: optional async callback ``(done_count, total)`` for the UI.
        should_cancel: optional async predicate; when it returns True the poll
            stops immediately and unfinished parts report ``cancelled`` —
            v2.0.0 closes the 18-minute blind spot where a cancelled job kept
            polling (and holding its model slot) until the deadline.

    Returns:
        list[PartResult]: one per part, in index order.
    """
    deadline = asyncio.get_running_loop().time() + _POLL_TIMEOUT
    results: dict[int, PartResult] = {}
    last_done = -1
    cancelled = False
    while asyncio.get_running_loop().time() < deadline:
        if should_cancel is not None and await should_cancel():
            cancelled = True
            break
        try:
            resp = await asyncio.wait_for(
                client.get(
                    f"{MINERU_BASE}/extract-results/batch/{batch_id}",
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=60.0,
                ),
                timeout=_CALL_TIMEOUT,
            )
            payload = resp.json()
        except Exception:  # a poll blip is not a parse failure
            # Transient transport/timeout/shape failures: keep waiting.
            if should_cancel is not None and await should_cancel():
                cancelled = True
                break
            await asyncio.sleep(_POLL_INTERVAL)
            continue

        if resp.status_code != 200 or payload.get("code") not in (0, "0"):
            info = explain_error(
                http_status=resp.status_code,
                upstream_code=payload.get("code"),
                upstream_msg=str(payload.get("msg") or ""),
            )
            if info.wait or resp.status_code in _RETRYABLE_HTTP:
                await asyncio.sleep(_POLL_INTERVAL)
                continue
            return [
                PartResult(index=i, ok=False, error=info) for i in range(part_count)
            ]

        items = (payload.get("data") or {}).get("extract_result") or []
        for position, item in enumerate(items):
            index = position
            state = str(item.get("state") or "").lower()
            if state in ("done", "success"):
                results[index] = PartResult(
                    index=index,
                    ok=True,
                    zip_url=str(item.get("full_zip_url") or ""),
                    state=state,
                )
            elif state in ("failed", "error"):
                results[index] = PartResult(
                    index=index,
                    ok=False,
                    error=explain_error(
                        upstream_code=item.get("err_code"),
                        upstream_msg=str(item.get("err_msg") or ""),
                    ),
                    state=state,
                )
        done = len(results)
        if on_progress is not None and done != last_done:
            last_done = done
            await on_progress(done, part_count)
        if done >= part_count:
            break
        await asyncio.sleep(_POLL_INTERVAL)

    return [
        results.get(i)
        or PartResult(
            index=i,
            ok=False,
            error=PARSE_ERRORS["cancelled"] if cancelled else PARSE_ERRORS["timeout"],
            state="cancelled" if cancelled else "timeout",
        )
        for i in range(part_count)
    ]


async def download_zip(
    client: httpx.AsyncClient, *, url: str
) -> tuple[bytes, ParseErrorInfo | None]:
    """Fetch one part's result zip.

    Args:
        client: shared HTTP client.
        url: ``full_zip_url`` from a finished part.

    Returns:
        tuple: ``(bytes, error)``; bytes are empty on failure.
    """
    if not url:
        return b"", PARSE_ERRORS["upstream_error"]
    last_err: ParseErrorInfo = PARSE_ERRORS["network"]
    for attempt in range(_TRANSIENT_ATTEMPTS):
        transient = False
        try:
            resp = await asyncio.wait_for(
                client.get(url, timeout=300.0), timeout=_DOWNLOAD_TIMEOUT
            )
        except Exception as exc:  # classified below, never escapes
            last_err = explain_error(exc=exc)
            transient = True
        else:
            if resp.status_code < 300:
                return resp.content, None
            last_err = explain_error(http_status=resp.status_code)
            transient = resp.status_code in _RETRYABLE_HTTP
        if not transient:
            return b"", last_err
        if attempt + 1 < _TRANSIENT_ATTEMPTS:
            await asyncio.sleep(_TRANSIENT_BACKOFF * (attempt + 1))
    return b"", last_err
