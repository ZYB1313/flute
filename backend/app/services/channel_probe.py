"""Connectivity probes for model channels and the self-build pool (v2.0.5).

站主诉求：网站要能**自动**检测模型通道连通性，后台也要能**手动**检测。
自建库「模型出错 / 卡死」排查时，运营第一个要回答的问题是「上游到底通不通」，
而不是等用户报障后翻日志。本模块把这个问题变成一次廉价的最小请求。

探测方式
--------
一次**非流式**的最小 chat/completions 请求（``max_tokens=1``、``ping``、
``enable_thinking=False``）。范式与 ``self_build_service.call_build_model``
一致：网关只流式（stream=True 硬编码），探测要的是「一个完整应答」，所以走
独立的非流式小路径，不动每个聊天请求都依赖的网关。``asyncio.wait_for`` 包住
**整个**调用——httpx 的超时是按 socket 操作计的，上游慢慢滴字节永远不触发它，
自建库就是这样「看起来活着却永远挂着」的。

泄漏纪律（门禁一延伸）
--------------------
探测结果**绝不**包含 base_url、Key 或上游原始报错文本（上游报错可能回显请求
内容）。每种错误类别配一句固定的中文说明，只额外带 HTTP 状态码这类无敏感信息
的数值。结果经 Redis 缓存（TTL 一天），管理端列表读缓存、按钮打实时。

两套体系都覆盖
------------
``ModelChannel``（AI 网关通道）与自建库模型池是两套配置：前者在
``model_channels`` 表，后者在 ``site_config`` 的 selfbuild_* 键。用户说的
「模型通道」两边都算——卡死场景出在自建库池，网关通道同样会坏。
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import Cache, get_cache
from app.core.security import decrypt_secret
from app.models.ai_channel import ModelChannel

__all__ = [
    "PROBE_TTL",
    "probe_channel_row",
    "probe_endpoint",
    "probe_mineru_token",
    "probe_mineru_tokens",
    "probe_model_channels",
    "probe_selfbuild",
    "probe_solve_pool",
    "read_channel_probes",
    "read_mineru_token_probes",
    "read_selfbuild_probes",
    "read_solve_pool_probes",
]

logger = logging.getLogger("kbsite.services.channel_probe")

#: 探测结果缓存一天。自动巡检每 5 分钟覆盖一次；手动探测立即覆盖。
PROBE_TTL = 86400

#: 单次探测的总超时（秒）。探测是「通不通」的问题，不是「能不能干完活」——
#: 15 秒足够任何健康上游回一个 token，再慢就该按不可用对待。
PROBE_TIMEOUT = 15.0

#: 固定文案。绝不回显上游原始报错（可能含请求内容/凭据片段）。
_MESSAGES: dict[str, str] = {
    "ok": "通道连通，模型可正常应答。",
    "rate_limited": "通道可达，但当前被限流（429），稍后重试。",
    "auth": "Key 无效或无权限（401/403），请检查或轮换 Key。",
    "no_key": "未配置 API Key，无法探测。",
    "key_unreadable": "Key 密文无法解密（SECRET_KEY 可能已轮换），请重新填写 Key。",
    "not_configured": "接口地址或模型名未配置。",
    "timeout": "探测超时，上游无响应。",
    "unreachable": "无法连接上游（网络、DNS 或证书错误）。",
    "upstream_error": "上游返回错误，模型暂不可用。",
}

#: 「服务器应答了」的类别。限流/Key 错也算可达——网络是通的，坏的是别的东西，
#: 运营据此区分「换 Key」与「查网络」两种完全不同的处置。
_REACHABLE = {"ok", "rate_limited", "auth", "upstream_error"}


def _result(
    error_kind: str, latency_ms: int | None, *, status: int | None = None
) -> dict[str, Any]:
    """Build one probe result in the fixed wire shape.

    Args:
        error_kind: classification key (see ``_MESSAGES``).
        latency_ms: round-trip milliseconds, or None when no HTTP call happened.
        status: upstream HTTP status, when one was received.

    Returns:
        dict[str, Any]: ``{ok, reachable, latency_ms, error_kind, message,
        checked_at, status}`` — no base_url, no Key, no upstream text.
    """
    message = _MESSAGES.get(error_kind, _MESSAGES["upstream_error"])
    _no_status = {"ok", "no_key", "not_configured", "key_unreadable"}
    if status is not None and error_kind not in _no_status:
        message = f"{message}（HTTP {status}）"
    return {
        "ok": error_kind == "ok",
        "reachable": error_kind in _REACHABLE,
        "latency_ms": latency_ms,
        "error_kind": error_kind,
        "message": message,
        "checked_at": datetime.now(UTC).isoformat(),
        "status": status,
    }


async def probe_endpoint(
    *,
    base_url: str,
    api_key: str,
    model: str,
    timeout: float = PROBE_TIMEOUT,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """One minimal non-streaming call against an OpenAI-compatible endpoint.

    Args:
        base_url: upstream root (``…/v1``); ``/chat/completions`` is appended.
        api_key: plaintext key, server-side only, never echoed.
        model: model id to probe.
        timeout: total wall-clock bound for the whole call.
        client: optional shared/test client. When None a short-lived client is
            created and closed here; a passed-in client is NOT closed.

    Returns:
        dict[str, Any]: the fixed result shape (see :func:`_result`). Never
        raises: every failure mode is classified, because a probe that throws
        would take down the sweep that runs it for every channel.
    """
    if not base_url.strip() or not model.strip():
        return _result("not_configured", None)
    if not api_key.strip():
        return _result("no_key", None)

    body = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "stream": False,
        "enable_thinking": False,
    }
    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}"}
    start = time.perf_counter()

    async def _post(c: httpx.AsyncClient) -> httpx.Response:
        return await asyncio.wait_for(c.post(url, headers=headers, json=body), timeout=timeout)

    try:
        if client is not None:
            resp = await _post(client)
        else:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout)) as owned:
                resp = await _post(owned)
    except (TimeoutError, httpx.TimeoutException):
        return _result("timeout", int((time.perf_counter() - start) * 1000))
    except httpx.HTTPError:
        return _result("unreachable", int((time.perf_counter() - start) * 1000))

    latency_ms = int((time.perf_counter() - start) * 1000)
    status = resp.status_code
    if status in (401, 403):
        return _result("auth", latency_ms, status=status)
    if status == 429:
        return _result("rate_limited", latency_ms, status=status)
    if status >= 300:
        return _result("upstream_error", latency_ms, status=status)

    try:
        payload = resp.json()
    except ValueError:
        return _result("upstream_error", latency_ms, status=status)
    if not isinstance(payload, dict) or "error" in payload:
        return _result("upstream_error", latency_ms, status=status)
    choices = payload.get("choices") or []
    if not choices:
        # 200 但没有 choices：上游「成功地什么都没回」，与建库链路里的空回复
        # 同源（限流/打嗝），按上游错误如实报告而不是假装连通。
        return _result("upstream_error", latency_ms, status=status)
    return _result("ok", latency_ms, status=status)


async def probe_channel_row(row: ModelChannel, fernet_key: bytes) -> dict[str, Any]:
    """Probe one channel row: decrypt its Key, then run the minimal call.

    Args:
        row: the channel ORM row.
        fernet_key: derived key for decrypting the stored Key.

    Returns:
        dict[str, Any]: the fixed probe shape. An undecryptable Key is its own
        category (``key_unreadable``) — a rotated SECRET_KEY must stay fixable
        from the console instead of looking like a network fault.
    """
    try:
        api_key = decrypt_secret(row.key_encrypted, fernet_key) if row.key_encrypted else ""
    except Exception:
        return _result("key_unreadable", None)
    return await probe_endpoint(base_url=row.base_url, api_key=api_key, model=row.model)


async def _store(key_parts: tuple[str, ...], result: dict[str, Any]) -> None:
    """Best-effort cache write; Redis being down must not fail the probe."""
    try:
        await get_cache().set_json(Cache.key(*key_parts), result, PROBE_TTL)
    except Exception:
        logger.warning("channel probe cache write failed: %s", key_parts, exc_info=True)


async def probe_model_channels(
    session: AsyncSession,
    fernet_key: bytes,
    *,
    only_enabled: bool = True,
) -> dict[str, Any]:
    """Probe gateway channels and cache each result under its channel id.

    Args:
        session: database session.
        fernet_key: derived key for decrypting channel Keys.
        only_enabled: skip disabled rows (the automatic sweep does; a manual
            single-channel probe goes through the endpoint instead).

    Returns:
        dict[str, Any]: ``{"checked": int, "ok": int}``. One bad row never
        aborts the sweep — failures are logged and counted as not-ok.
    """
    stmt = select(ModelChannel).order_by(ModelChannel.created_at.asc())
    if only_enabled:
        stmt = stmt.where(ModelChannel.enabled.is_(True))
    rows = (await session.execute(stmt)).scalars().all()
    checked = ok_count = 0
    for row in rows:
        checked += 1
        try:
            result = await probe_channel_row(row, fernet_key)
        except Exception:
            logger.warning("channel probe failed id=%s", row.id, exc_info=True)
            result = _result("upstream_error", None)
        if result["ok"]:
            ok_count += 1
        await _store(("channel_probe", str(row.id)), result)
    return {"checked": checked, "ok": ok_count}


def _selfbuild_targets(cfg: dict[str, Any]) -> list[dict[str, str]]:
    """Flatten build config into probe targets (main channel + pool entries).

    Fallback rules mirror ``call_pooled_model`` exactly: an entry without its
    own base_url/api_key shares the main channel's — probing anything else
    would test a path production never takes.
    """
    targets = [
        {
            "target": "main",
            "model": str(cfg.get("model") or ""),
            "label": "主通道",
            "base_url": str(cfg.get("base_url") or ""),
            "api_key": str(cfg.get("api_key") or ""),
        }
    ]
    for index, entry in enumerate(cfg.get("pool") or []):
        targets.append(
            {
                "target": f"pool:{index}",
                "model": str(entry.get("model") or ""),
                "label": str(entry.get("label") or entry.get("model") or f"池条目 {index + 1}"),
                "base_url": str(entry.get("base_url") or cfg.get("base_url") or ""),
                "api_key": str(entry.get("api_key") or cfg.get("api_key") or ""),
            }
        )
    return targets


async def probe_selfbuild(session: AsyncSession) -> dict[str, Any]:
    """Probe the self-build main channel and every pool entry, live.

    Args:
        session: database session.

    Returns:
        dict[str, Any]: ``{"items": [...]}``; each item carries target/model/
        label plus the fixed probe shape. Credentials never leave this call.
    """
    from app.services.self_build_service import build_config, clear_pool_cooldown

    cfg = await build_config(session)
    pool = cfg.get("pool") or []
    items: list[dict[str, Any]] = []
    for t in _selfbuild_targets(cfg):
        result = await probe_endpoint(
            base_url=t["base_url"], api_key=t["api_key"], model=t["model"]
        )
        # v2.0.6（需求⑧）：探测证明条目恢复健康 → 立即解除冷却，不必等 30 秒
        # 自然到期。探测是观测＋恢复，不改在途计数、不动通道启停。
        if result["ok"] and t["target"].startswith("pool:"):
            entry = pool[int(t["target"].split(":", 1)[1])]
            clear_pool_cooldown(str(entry.get("label") or entry.get("model") or ""))
        await _store(("selfbuild_probe", t["target"]), result)
        items.append(
            {
                "target": t["target"],
                "model": t["model"],
                "label": t["label"],
                **result,
            }
        )
    return {"items": items}


async def read_channel_probes(session: AsyncSession) -> list[dict[str, Any]]:
    """Cached probe results for every channel (no upstream calls).

    Args:
        session: database session.

    Returns:
        list[dict[str, Any]]: one item per channel that has a cached result;
        channels never probed are simply absent (the UI shows 「未检测」).
    """
    rows = (
        (await session.execute(select(ModelChannel).order_by(ModelChannel.created_at.asc())))
        .scalars()
        .all()
    )
    cache = get_cache()
    items: list[dict[str, Any]] = []
    for row in rows:
        cached = await cache.get_json(Cache.key("channel_probe", str(row.id)))
        if isinstance(cached, dict):
            items.append({"channel_id": str(row.id), **cached})
    return items


async def read_selfbuild_probes(session: AsyncSession) -> list[dict[str, Any]]:
    """Cached probe results for the self-build main channel and pool.

    Args:
        session: database session.

    Returns:
        list[dict[str, Any]]: items for targets with a cached result, in
        main-then-pool order, with target/model/label attached.
    """
    from app.services.self_build_service import build_config

    cfg = await build_config(session)
    cache = get_cache()
    items: list[dict[str, Any]] = []
    for t in _selfbuild_targets(cfg):
        cached = await cache.get_json(Cache.key("selfbuild_probe", t["target"]))
        if isinstance(cached, dict):
            items.append(
                {"target": t["target"], "model": t["model"], "label": t["label"], **cached}
            )
    return items


async def probe_solve_pool(session: AsyncSession) -> dict[str, Any]:
    """Probe the solve companion pool live (v2.0.6 需求⑧).

    条目带 base_url → 最小非流式 ping；探测证明健康 → 立即解除该条目冷却
    （clear_cooldown），让恢复的 API 马上重新参与调度。不带 base_url 的条目
    走统一网关 SOLVE 路由，由网关通道巡检覆盖，这里只标注不重复探测。

    Args:
        session: database session.

    Returns:
        dict[str, Any]: ``{"items": [...]}``；每项带 label/model 加固定探测
        形状。凭据绝不离开本调用。
    """
    from app.services.config_service import get_secret
    from app.services.solve import pool as solve_pool

    entries = await solve_pool.solve_pool_entries(session)
    items: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        label = str(entry.get("label") or entry["model"])
        if not entry.get("base_url"):
            result = _result("not_configured", None)
            result["message"] = "走默认网关路由，由通道巡检覆盖。"
        else:
            fallback_key = str(entry.get("api_key") or "")
            if not fallback_key:
                try:
                    fallback_key = str(await get_secret(session, "ai_api_key") or "")
                except Exception:
                    fallback_key = ""
            result = await probe_endpoint(
                base_url=str(entry["base_url"]),
                api_key=fallback_key,
                model=str(entry["model"]),
            )
            if result["ok"]:
                solve_pool.clear_cooldown(label)
        await _store(("solve_probe", str(index)), result)
        items.append({"label": label, "model": str(entry["model"]), **result})
    return {"items": items}


async def read_solve_pool_probes(session: AsyncSession) -> list[dict[str, Any]]:
    """Cached probe results for the solve pool (no upstream calls)."""
    from app.services.solve import pool as solve_pool

    entries = await solve_pool.solve_pool_entries(session)
    cache = get_cache()
    items: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        cached = await cache.get_json(Cache.key("solve_probe", str(index)))
        if isinstance(cached, dict):
            items.append(
                {
                    "label": str(entry.get("label") or entry["model"]),
                    "model": str(entry["model"]),
                    **cached,
                }
            )
    return items


async def probe_mineru_token(
    token: str, *, timeout: float = PROBE_TIMEOUT, client: httpx.AsyncClient | None = None
) -> dict[str, Any]:
    """One cheap health probe against MinerU (v2.0.6 需求⑩), zero quota cost.

    GET 一个**故意不存在**的 batch_id：不创建任务、不上传文件、不耗任何配额。
    服务器只要应答（哪怕说 batch 不存在）就证明网络＋鉴权是通的；401/403 说明
    令牌失效，429 说明被限流，5xx/超时/连不上按对应类别如实报告。

    Args:
        token: plaintext MinerU token, server-side only, never echoed.
        timeout: total wall-clock bound for the whole call.
        client: optional shared/test client; a passed-in client is NOT closed.

    Returns:
        dict[str, Any]: the fixed probe shape. Never raises.
    """
    from app.services.mineru_client import MINERU_BASE

    if not token.strip():
        return _result("no_key", None)
    url = f"{MINERU_BASE}/extract-results/batch/kbsite-health-probe"
    headers = {"Authorization": f"Bearer {token}"}
    start = time.perf_counter()

    async def _get(c: httpx.AsyncClient) -> httpx.Response:
        return await asyncio.wait_for(c.get(url, headers=headers), timeout=timeout)

    try:
        if client is not None:
            resp = await _get(client)
        else:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout)) as owned:
                resp = await _get(owned)
    except (TimeoutError, httpx.TimeoutException):
        return _result("timeout", int((time.perf_counter() - start) * 1000))
    except httpx.HTTPError:
        return _result("unreachable", int((time.perf_counter() - start) * 1000))

    latency_ms = int((time.perf_counter() - start) * 1000)
    status = resp.status_code
    if status in (401, 403):
        return _result("auth", latency_ms, status=status)
    if status == 429:
        return _result("rate_limited", latency_ms, status=status)
    if status >= 500:
        return _result("upstream_error", latency_ms, status=status)
    # 2xx/3xx/404 等：服务器活着且认得这把钥匙（batch 不存在是预期内的）。
    return _result("ok", latency_ms, status=status)


async def probe_mineru_tokens(session: AsyncSession) -> dict[str, Any]:
    """Probe every enabled configured MinerU token; heal the ones proven ok.

    v2.0.6（需求⑩）：探测证明令牌恢复健康 → 立即清掉它的冷却与最近错误，
    不必等指数退避自然到期。成功/失败计数不动——探测不算业务成功。

    Args:
        session: database session.

    Returns:
        dict[str, Any]: ``{"items": [...]}``；每项带 token_id/name 加固定探测
        形状。令牌明文/密文绝不出现在结果里。
    """
    from app.models.self_build import MinerUToken
    from app.services.self_build_service import token_plaintext

    rows = (
        (
            await session.execute(
                select(MinerUToken)
                .where(MinerUToken.enabled.is_(True))
                .order_by(MinerUToken.name)
            )
        )
        .scalars()
        .all()
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        if not row.token_encrypted:
            result = _result("no_key", None)
        else:
            plaintext = await token_plaintext(session, row.id)
            if not plaintext:
                result = _result("key_unreadable", None)
            else:
                try:
                    result = await probe_mineru_token(plaintext)
                except Exception:
                    logger.warning("mineru token probe failed id=%s", row.id, exc_info=True)
                    result = _result("upstream_error", None)
        if result["ok"] and row.cooldown_until is not None:
            row.cooldown_until = None
            row.last_error = ""
            await session.flush()
        await _store(("mineru_token_probe", str(row.id)), result)
        items.append({"token_id": str(row.id), "name": row.name, **result})
    return {"items": items}


async def read_mineru_token_probes(session: AsyncSession) -> list[dict[str, Any]]:
    """Cached probe results for MinerU tokens (no upstream calls)."""
    from app.models.self_build import MinerUToken

    rows = (
        (await session.execute(select(MinerUToken).order_by(MinerUToken.name)))
        .scalars()
        .all()
    )
    cache = get_cache()
    items: list[dict[str, Any]] = []
    for row in rows:
        cached = await cache.get_json(Cache.key("mineru_token_probe", str(row.id)))
        if isinstance(cached, dict):
            items.append({"token_id": str(row.id), "name": row.name, **cached})
    return items
