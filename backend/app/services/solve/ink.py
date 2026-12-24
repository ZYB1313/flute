"""V3.5.0 平板手写识别：把一行手写的图片交给 SimpleTex 轻量模型，拿回 LaTeX.

* 密钥只在服务端，前端只看得到本站端点；
* 图片只在内存里转发，不落盘、不写日志、不进数据库；
* 轻量模型只允许 5 个并发，跨进程排队（与大题模型池共用同一套 Redis 名额闸）；
* 识别时不知道题目也不知道参考答案，结果必须由学生确认后才进作答框。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import io
import logging
import re
import secrets
import string
import time
from dataclasses import dataclass
from typing import Any, Final

import httpx

from app.core.errors import BadRequest, ServiceUnavailable, TooManyRequests
from app.services.solve.pool import acquire_slot, release_slot

__all__ = ["MAX_IMAGE_BYTES", "InkResult", "decode_ink", "recognize_ink", "sign_headers"]

logger = logging.getLogger("kbsite.solve.ink")

ENDPOINT: Final[str] = "https://server.simpletex.cn/api/latex_ocr_turbo"
MAX_IMAGE_BYTES: Final[int] = 600_000
_MAX_SIDE: Final[int] = 4096
_TIMEOUT: Final[float] = 12.0
_CONCURRENCY: Final[int] = 5
_SLOT: Final[str] = "simpletex-turbo"
_RETRY_DELAYS: Final[tuple[float, ...]] = (0.7, 1.5)

#: 低于此置信度时提示学生逐个核对。暂定值：联网试测中识别正确的结果也常在
#: 0.7–0.9 之间，拿到真实笔迹后要按数据重新校准。
DOUBTFUL_BELOW: Final[float] = 0.6

#: 复用连接：每次重新握手要多花数百毫秒到数秒。按事件循环保存，循环不同就重建。
_shared: tuple[asyncio.AbstractEventLoop, httpx.AsyncClient] | None = None

_UNSAFE: Final[re.Pattern[str]] = re.compile(r"\\(?:html|href|url|include|input|write|def)")
_BUSY: Final[str] = "手写识别正忙，请稍等几秒再试"
_DOWN: Final[str] = "手写识别暂时不可用，可以先用键盘或口述输入"


@dataclass(frozen=True, slots=True)
class InkResult:
    """One recognised line.

    Attributes:
        latex: recognised LaTeX without delimiters; empty when nothing was read.
        confidence: the service's own confidence, 0..1.
        doubtful: True when the student should double-check every symbol.
    """

    latex: str
    confidence: float
    doubtful: bool


def sign_headers(app_id: str, app_secret: str, *, now: int, nonce: str) -> dict[str, str]:
    """Sign a request without form fields, per SimpleTex's APP authentication.

    Args:
        app_id: application id.
        app_secret: application secret; only ever enters the digest.
        now: unix timestamp in seconds.
        nonce: 16 random alphanumeric characters.

    Returns:
        dict[str, str]: the four authentication headers.
    """
    fields = {"app-id": app_id, "random-str": nonce, "timestamp": str(now)}
    text = "&".join(f"{key}={fields[key]}" for key in sorted(fields)) + f"&secret={app_secret}"
    # MD5 is the provider's documented scheme, not our choice of hash.
    return {**fields, "sign": hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()}


def _client() -> httpx.AsyncClient:
    global _shared
    loop = asyncio.get_running_loop()
    if _shared is None or _shared[0] is not loop or _shared[1].is_closed:
        limits = httpx.Limits(max_keepalive_connections=_CONCURRENCY, keepalive_expiry=120.0)
        _shared = (loop, httpx.AsyncClient(timeout=_TIMEOUT, limits=limits))
    return _shared[1]


def decode_ink(data: str) -> bytes:
    """Validate a base64 PNG from the browser and return its bytes.

    Args:
        data: base64 text, with or without a ``data:image/png;base64,`` prefix.

    Returns:
        bytes: the PNG.

    Raises:
        BadRequest: not a PNG, too large, or absurd dimensions.
    """
    from PIL import Image, UnidentifiedImageError

    try:
        raw = base64.b64decode(data.removeprefix("data:image/png;base64,"), validate=True)
    except (binascii.Error, ValueError):
        raise BadRequest("手写图片无法读取") from None
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise BadRequest("手写图片过大，请分成两行写")
    try:
        with Image.open(io.BytesIO(raw)) as image:
            fine = image.format == "PNG" and 0 < max(image.size) <= _MAX_SIDE
            if fine:
                image.verify()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        fine = False
    if not fine:
        raise BadRequest("手写图片无法读取")
    return raw


_STYLED: Final[re.Pattern[str]] = re.compile(
    r"\\(?:mathbf|boldsymbol|bm|mathcal|mathit|mathsf|mathscr|pmb)\s*\{((?:[^{}]|\{[^{}]*\})*)\}"
)


def tidy_style(latex: str) -> str:
    r"""Drop typographic guesses that handwriting cannot carry.

    A pen has no bold or calligraphic face, so ``\\mathbf{a}`` and
    ``\\mathcal{H}`` only describe how heavy or round the strokes looked.
    Likewise X and x are the same shape: an X in a line without any x is
    read as x, except in probability notation such as ``P(X)``.

    Args:
        latex: the recogniser's output.

    Returns:
        str: the same formula in plain math italics.
    """
    previous = None
    while previous != latex:
        previous, latex = latex, _STYLED.sub(r"\1", latex)
    latex = re.sub(r"\\mathrm\s*\{\s*e\s*\}", "e", latex)
    bare = re.sub(r"\\[a-zA-Z]+", " ", latex)
    if "X" in bare and "x" not in bare and not re.search(r"\b[PEFD]\s*(?:\\left)?[({]", latex):
        latex = re.sub(r"(?<![\\a-zA-Z])X|(?<=[0-9a-z ])X", "x", latex)
    return latex


def _clean(raw: Any) -> str:
    text = str(raw or "").strip()
    if text == "[EMPTY]" or len(text) > 1500 or _UNSAFE.search(text):
        return ""
    # 化学式里大写 X 是元素或卤素通式，不能按「手写大小写同形」改成 x。
    if not re.search(r"\\(?:ce|chemfig)\b", text):
        text = tidy_style(text)
    return re.sub(r"^(?:\$\$?|\\\[|\\\()|(?:\$\$?|\\\]|\\\))$", "", text).strip()


async def recognize_ink(image: bytes, app_id: str, app_secret: str) -> InkResult:
    """Recognise one handwritten line.

    Args:
        image: PNG bytes from :func:`decode_ink`.
        app_id: SimpleTex application id.
        app_secret: SimpleTex application secret.

    Returns:
        InkResult: possibly empty when the service saw nothing readable.

    Raises:
        ServiceUnavailable: not configured, unreachable, or out of balance.
        TooManyRequests: still throttled after the retries.
    """
    if not app_id or not app_secret:
        raise ServiceUnavailable("手写识别尚未开通")
    held = await acquire_slot(_SLOT, _CONCURRENCY)
    try:
        for delay in (*_RETRY_DELAYS, None):
            alphabet = string.ascii_letters + string.digits
            nonce = "".join(secrets.choice(alphabet) for _ in range(16))
            resp = await _client().post(
                ENDPOINT,
                headers=sign_headers(app_id, app_secret, now=int(time.time()), nonce=nonce),
                files={"file": ("ink.png", image, "image/png")},
            )
            if resp.status_code != 429:
                break
            if delay is None:
                raise TooManyRequests(_BUSY)
            await asyncio.sleep(delay)
        payload = resp.json() if resp.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        logger.warning("SimpleTex 请求失败", exc_info=True)
        raise ServiceUnavailable(_DOWN) from None
    finally:
        if held:
            await release_slot(_SLOT)
    if resp.status_code != 200 or not payload.get("status"):
        # 402=余额不足、401=签名或密钥错误：要让运维一眼看出来，但不告诉学生。
        logger.error("SimpleTex 返回 %s", resp.status_code)
        raise ServiceUnavailable(_DOWN)
    result = payload.get("res") or {}
    latex = _clean(result.get("latex"))
    try:
        confidence = min(1.0, max(0.0, float(result.get("conf") or 0.0)))
    except (TypeError, ValueError):
        confidence = 0.0
    return InkResult(latex=latex, confidence=confidence, doubtful=confidence < DOUBTFUL_BELOW)
