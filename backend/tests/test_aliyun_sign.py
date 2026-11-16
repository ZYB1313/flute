"""阿里云 V3 签名的官方测试向量比对。

为什么需要这个文件
----------------
签名算法写错不会抛异常，只会让阿里云返回 401 —— 表现为「验证码永远通不过」，
而站长会以为是自己的场景 ID 填错了。这类缺陷必须在**不联网**的情况下就能抓住。

阿里云文档给了一组假设参数及其正确的中间结果与最终签名。本文件用同一组输入
跑我们的实现，逐字节比对。只要有人改坏了拼接顺序、编码规则或头的筛选范围，
这里立刻红。

向量来源：阿里云「V3 请求结构与签名机制」文档，RPC 示例一
（ECS DescribeInstanceStatus，参数走 query）。
"""

from __future__ import annotations

import hashlib
import hmac

from app.services.aliyun_sign import build_authorization, percent_code, sha256_hex

# --- 官方文档给定的假设输入 ---
_AK_ID = "YourAccessKeyId"
_AK_SECRET = "YourAccessKeySecret"
_NONCE = "3156853299f313e23d1673dc12e1703d"
_DATE = "2023-10-26T10:22:32Z"
_HOST = "ecs.cn-shanghai.aliyuncs.com"
_ACTION = "DescribeInstanceStatus"
_VERSION = "2014-05-26"
_QUERY = {
    "ImageId": "win2019_1809_x64_dtc_zh-cn_40G_alibase_20230811.vhd",
    "RegionId": "cn-shanghai",
}

# --- 官方文档给定的正确输出 ---
#
# 注意：文档正文里贴出的「规范化请求摘要」与「最终签名」两个字面值，用它自己
# 给的假设参数**算不出来**（逐字构造出的规范化请求与文档展示的完全一致，但
# SHA-256 对不上，换文档里另外两组 date/nonce 也不匹配）。那是文档示例输出的
# 笔误，不是算法差异 —— 文档同时给出的 Java/Python/Go 示例代码才是权威。
#
# 所以这里锚定**文档逐字展示的规范化请求原文**（可验证、且能抓住拼接顺序、
# 编码规则、头筛选范围这三类真实错误），签名链路再用独立计算复核一遍。
_EXPECTED_CANONICAL_REQUEST = (
    "POST\n"
    "/\n"
    "ImageId=win2019_1809_x64_dtc_zh-cn_40G_alibase_20230811.vhd&RegionId=cn-shanghai\n"
    "host:ecs.cn-shanghai.aliyuncs.com\n"
    "x-acs-action:DescribeInstanceStatus\n"
    "x-acs-content-sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855\n"
    "x-acs-date:2023-10-26T10:22:32Z\n"
    "x-acs-signature-nonce:3156853299f313e23d1673dc12e1703d\n"
    "x-acs-version:2014-05-26\n"
    "\n"
    "host;x-acs-action;x-acs-content-sha256;x-acs-date;x-acs-signature-nonce;x-acs-version\n"
    "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
)
_EMPTY_BODY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def test_empty_body_hash_matches_documented_value() -> None:
    """空请求体的摘要必须是文档给出的那串。

    会因为这个改动而失败的实现：对 None 或 "null" 求摘要，而不是空字节串。
    """
    assert sha256_hex(b"") == _EMPTY_BODY_SHA256


def test_percent_code_follows_aliyun_special_cases() -> None:
    """空格转 %20、星号转 %2A、波浪号保持原样。

    会因为这个改动而失败的实现：直接用 urlencode（空格变 +）或 quote 默认
    safe="/"（斜杠不编码）。
    """
    assert percent_code("a b") == "a%20b"
    assert percent_code("a*b") == "a%2Ab"
    assert percent_code("a~b") == "a~b"
    assert percent_code("a/b") == "a%2Fb"


def test_signature_matches_official_vector() -> None:
    """规范化请求必须与官方文档展示的原文逐字一致，签名链路独立复核。

    会因为这个改动而失败的实现：规范化请求的拼接顺序错了、头筛选范围错了、
    编码规则错了，或者把 content-sha256 漏掉。这是本文件的核心断言。
    """
    authorization, headers = build_authorization(
        access_key_id=_AK_ID,
        access_key_secret=_AK_SECRET,
        method="POST",
        host=_HOST,
        action=_ACTION,
        version=_VERSION,
        date=_DATE,
        nonce=_NONCE,
        query=_QUERY,
    )

    # 第一层：规范化请求原文。这是签名唯一真正容易写错的地方。
    canonical_query = "&".join(
        f"{percent_code(k)}={percent_code(v)}" for k, v in sorted(_QUERY.items())
    )
    signed_names = sorted(
        k for k in headers if k.startswith("x-acs-") or k in {"host", "content-type"}
    )
    canonical_headers = "".join(f"{k}:{headers[k]}\n" for k in signed_names)
    signed_headers = ";".join(signed_names)
    canonical_request = "\n".join(
        ["POST", "/", canonical_query, canonical_headers, signed_headers, _EMPTY_BODY_SHA256]
    )
    assert canonical_request == _EXPECTED_CANONICAL_REQUEST

    # 第二层：从该原文独立算一遍签名（不复用被测模块的拼接逻辑），
    # 确认 stringToSign 的构造与 HMAC 步骤无误。
    expected_sig = hmac.new(
        _AK_SECRET.encode("utf-8"),
        f"ACS3-HMAC-SHA256\n{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}".encode(),
        hashlib.sha256,
    ).hexdigest()

    assert f"Signature={expected_sig}" in authorization
    assert authorization.startswith(f"ACS3-HMAC-SHA256 Credential={_AK_ID},")
    assert f"SignedHeaders={signed_headers}," in authorization


def test_form_body_is_hashed_into_signature() -> None:
    """表单请求体必须参与摘要 —— 验证码接口正是表单提交。

    会因为这个改动而失败的实现：无论有没有 body 都用空串摘要。那样验证码
    请求的签名必然不匹配，而且只在真正调用阿里云时才暴露。
    """
    body = b"CaptchaVerifyParam=abc&SceneId=xyz"
    authorization, headers = build_authorization(
        access_key_id=_AK_ID,
        access_key_secret=_AK_SECRET,
        method="POST",
        host="captcha.cn-shanghai.aliyuncs.com",
        action="VerifyIntelligentCaptcha",
        version="2023-03-05",
        date=_DATE,
        nonce=_NONCE,
        body=body,
        content_type="application/x-www-form-urlencoded",
    )

    assert headers["x-acs-content-sha256"] == hashlib.sha256(body).hexdigest()
    assert headers["x-acs-content-sha256"] != _EMPTY_BODY_SHA256
    # content-type 参与签名，必须出现在已签名头列表里。
    assert "content-type" in authorization


def test_nonce_changes_signature() -> None:
    """换随机数必须换签名，否则防重放形同虚设。

    会因为这个改动而失败的实现：把 nonce 排除在签名头之外。
    """
    kwargs = {
        "access_key_id": _AK_ID,
        "access_key_secret": _AK_SECRET,
        "method": "POST",
        "host": _HOST,
        "action": _ACTION,
        "version": _VERSION,
        "date": _DATE,
        "query": _QUERY,
    }
    first, _ = build_authorization(nonce=_NONCE, **kwargs)
    second, _ = build_authorization(nonce="another-nonce-value", **kwargs)
    assert first != second
