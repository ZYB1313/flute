"""Disposable-mailbox detection for account creation (v3.4.0).

只靠域名黑名单防不住一次性邮箱：emailfake 一类平台每天换新域名（后台日志里的
``kiyo-beauty.com`` 就是一例），但这些域名的 **MX 记录**都指回同一批收信服务器。
所以按三层判断，从便宜到贵：

1. 主流邮箱与教育域名直接放行，不做任何网络请求；
2. 域名（含任意级子域）命中黑名单 → 拒绝；
3. 查 MX：指向已知临时邮箱服务器、或根本收不了信 → 拒绝。

DNS 超时或故障时放行：不能因为解析抖动把真实用户挡在门外，后面还有同域名
注册限速与邮件验证码兜底。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import Final

import dns.asyncresolver
import dns.exception
import dns.resolver

from app.core.cache import Cache

__all__ = [
    "canonical_email",
    "is_disposable",
    "is_mainstream",
    "matches_domain",
]

logger = logging.getLogger("kbsite.email_reputation")

#: 主流邮箱：直接放行，也不参与同域名限速（一个域名下本来就有海量真实用户）。
_MAINSTREAM: Final[frozenset[str]] = frozenset(
    {
        "qq.com", "vip.qq.com", "foxmail.com", "163.com", "vip.163.com", "126.com",
        "yeah.net", "188.com", "sina.com", "sina.cn", "vip.sina.com", "sohu.com",
        "139.com", "189.cn", "wo.cn", "aliyun.com", "88.com", "gmail.com",
        "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com",
        "icloud.com", "me.com", "mac.com", "yahoo.com", "yahoo.co.jp", "yahoo.com.hk",
        "proton.me", "protonmail.com",
    }
)  # fmt: skip
_EDU_SUFFIXES: Final[tuple[str, ...]] = (".edu", ".edu.cn", ".edu.hk", ".edu.tw", ".ac.cn")

#: 内置临时邮箱域名。后台的 ``trial_email_domain_blacklist`` 是追加，不是替换——
#: 否则站长在后台存过一次旧名单，这里补的新域名就永远不生效。
_DISPOSABLE_DOMAINS: Final[frozenset[str]] = frozenset(
    {
        "10minutemail.com", "10minutemail.net", "1secmail.com", "1secmail.net",
        "1secmail.org", "20minutemail.com", "33mail.com", "burnermail.io",
        "byom.de", "discard.email", "dispostable.com", "dropmail.me",
        "email-fake.com", "emailfake.com", "emailondeck.com", "euploading.com",
        "fake-mail.net", "fakeinbox.com", "fakemail.net", "fakemailgenerator.com",
        "generator.email", "getairmail.com", "getnada.com", "grr.la",
        "guerrillamail.com", "guerrillamail.net", "guerrillamail.org",
        "guerrillamailblock.com", "harakirimail.com", "inboxkitten.com",
        "kiyo-beauty.com", "linshiyouxiang.net", "mail-temp.com", "mail.gw",
        "mail.tm", "mailcatch.com", "maildrop.cc", "mailinator.com",
        "mailnesia.com", "mailpoof.com", "mailsac.com", "minutemail.com",
        "mintemail.com", "moakt.cc", "moakt.com", "mohmal.com", "mytemp.email",
        "nada.email", "pokemail.net", "sharklasers.com", "spam4.me",
        "spamgourmet.com", "temp-mail.io", "temp-mail.org", "tempail.com",
        "tempinbox.com", "tempm.com", "tempmail.com", "tempmail.net",
        "tempmail.plus", "tempmailo.com", "tempr.email", "throwawaymail.com",
        "tmail.io", "tmpmail.net", "tmpmail.org", "trashmail.com", "trashmail.de",
        "yopmail.com", "yopmail.fr", "yopmail.net",
    }
)  # fmt: skip

_DNS_TIMEOUT: Final[float] = 2.0
_CACHE_TTL: Final[int] = 6 * 3600

#: 查 MX 的函数形状：返回主机名列表；空列表 = 确定收不了信；None = 查不出来。
MxLookup = Callable[[str], Awaitable[list[str] | None]]


def matches_domain(host: str, domains: Iterable[str]) -> bool:
    """Whether ``host`` equals, or is a subdomain of, any listed domain."""
    pool = domains if isinstance(domains, (set, frozenset)) else set(domains)
    labels = host.strip().lower().rstrip(".").split(".")
    return any(".".join(labels[i:]) in pool for i in range(len(labels) - 1))


def is_mainstream(domain: str) -> bool:
    """Whether a domain is a large public or academic provider."""
    return domain in _MAINSTREAM or domain.endswith(_EDU_SUFFIXES)


def canonical_email(address: str) -> str:
    """Collapse aliases that all deliver to one mailbox.

    ``a.b+x@gmail.com`` 与 ``ab@gmail.com`` 是同一个收件箱，不归一就能无限领试用。
    点号只有 Gmail 忽略，其它邮箱的点号有意义，不能去掉。
    """
    local, _, domain = address.strip().lower().rpartition("@")
    local = local.split("+", 1)[0]
    if domain in {"gmail.com", "googlemail.com"}:
        return f"{local.replace('.', '')}@gmail.com"
    return f"{local}@{domain}"


async def _lookup_mx(domain: str) -> list[str] | None:
    """Resolve MX hosts; ``[]`` when the domain provably cannot receive mail."""
    resolver = dns.asyncresolver.Resolver()
    resolver.lifetime = _DNS_TIMEOUT
    try:
        answer = await resolver.resolve(domain, "MX")
    except dns.resolver.NXDOMAIN:
        return []
    except dns.resolver.NoAnswer:
        # RFC 5321：没有 MX 时可退回 A 记录收信，少数自建邮箱如此，不判死。
        return None
    except (dns.exception.DNSException, OSError):
        return None
    # RFC 7505 的 null MX（"."）明确声明不收信，strip 后是空串。
    hosts = [str(record.exchange).rstrip(".").lower() for record in answer]
    return [host for host in hosts if host]


async def is_disposable(
    domain: str,
    *,
    extra: Iterable[str] = (),
    cache: Cache | None = None,
    lookup: MxLookup | None = None,
) -> bool:
    """Decide whether a domain belongs to a throwaway-mailbox service.

    Args:
        domain: the part after ``@``.
        extra: additional blocked domains from the admin console.
        cache: Redis wrapper for the MX verdict.
        lookup: MX resolver override (tests).

    Returns:
        bool: True when sign-up should be refused.
    """
    name = domain.strip().lower().rstrip(".")
    blocked = _DISPOSABLE_DOMAINS | {d.strip().lower().lstrip("@") for d in extra if d.strip()}
    if matches_domain(name, blocked):
        return True
    if is_mainstream(name):
        return False

    client = cache.client if cache is not None else None
    key = cache.key("mxrep", name) if cache is not None else ""
    if client is not None:
        try:
            known = await client.get(key)
        except Exception:
            known = None
        if known is not None:
            return known in ("1", b"1")

    hosts = await (lookup or _lookup_mx)(name)
    if hosts is None:
        return False
    bad = not hosts or any(matches_domain(host, blocked) for host in hosts)
    if bad:
        logger.info("disposable mailbox refused domain=%s mx=%s", name, hosts[:3])
    if client is not None:
        try:
            await client.set(key, "1" if bad else "0", ex=_CACHE_TTL)
        except Exception:
            logger.debug("mx verdict not cached domain=%s", name)
    return bad
