"""v1.2.5：模型池逐条 API Key——三个 Key 各跑各的，互不牵连。

用户备了 3 个 API Key，希望池里每条「名称 + 模型 + Key」独立计费、独立冷却。
本文件钉住：

1. 池条目自带 api_key 时，调用必须用条目自己的 Key（而不是恒用主通道 Key）。
2. 同名模型、不同名称（label）的两条，繁忙/冷却状态必须隔离——
   一条被限流冷却，另一条照常接活。
3. 管理端保存池配置时逐条 Fernet 加密落库；build_config 解密还原；
   回传掩码（MASK）保留旧密文；list_admin 逐条掩码、绝不回显明文。
4. 手工写入的明文旧条目解密失败时原样可用（宽容迁移，不致命）。

全部打桩：不打真实 AI、不联网；数据库用测试夹具的临时库。
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import decrypt_secret, derive_fernet_key
from app.models.site_config import SiteConfig
from app.services import config_service, mineru_client, self_build_service
from tests.test_self_build_pool_v124 import _config, _FakeCache


@pytest.fixture(autouse=True)
def _isolated_pool_state(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(self_build_service, "_POOL_STATE", {}, raising=False)
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _FakeCache(None), raising=False
    )


def _fernet() -> bytes:
    return derive_fernet_key(get_settings().secret_key)


# ---------------------------------------------------------------------------
# 1. 逐条 Key 路由
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pool_entry_routes_its_own_key(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def fake_call(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        seen.update(kwargs)
        return "ok", 3, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake_call)
    cfg = _config(
        pool=[{"model": "m1", "label": "甲", "api_key": "sk-key-one", "weight": 1}],
        max_concurrency=2,
    )
    async with httpx.AsyncClient() as client:
        text, _tokens, err = await self_build_service.call_pooled_model(
            client, config=cfg, messages=[]
        )
    assert err is None and text == "ok"
    assert seen["api_key"] == "sk-key-one", "池条目必须用自己的 Key，而不是主通道 Key"
    assert seen["model"] == "m1"


@pytest.mark.asyncio
async def test_entry_without_key_uses_main_key(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def fake_call(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        seen.update(kwargs)
        return "ok", 1, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake_call)
    cfg = _config(pool=[{"model": "m1", "label": "甲"}], max_concurrency=2)
    async with httpx.AsyncClient() as client:
        _text, _tokens, err = await self_build_service.call_pooled_model(
            client, config=cfg, messages=[]
        )
    assert err is None
    assert seen["api_key"] == cfg["api_key"], "未配 Key 的条目共用主通道 Key"


# ---------------------------------------------------------------------------
# 2. 同名模型、不同名称：状态隔离
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_same_model_different_labels_isolate_cooldown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # v2.0.6 需求⑧：甲被限流后**立即**换用其余条目重试（不再原地等冷却）。
    # 替身改成「首次失败、第二次成功」：既钉住 failover 真的发生（调用序甲→乙），
    # 又保留本用例的原始意图——冷却记在甲的 label 上，乙不被牵连、照常接活。
    # call_build_model 不接收 label，用逐条 Key（v1.2.5 能力）区分两条同名模型。
    seen: list[str] = []

    async def fake_call(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        seen.append(str(kwargs.get("api_key") or ""))
        if len(seen) == 1:
            return "", 0, mineru_client.PARSE_ERRORS["rate_limited"]
        return "ok", 1, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake_call)
    pool = [
        {"model": "same-model", "label": "甲", "api_key": "sk-jia"},
        {"model": "same-model", "label": "乙", "api_key": "sk-yi"},
    ]
    cfg = _config(pool=pool, max_concurrency=2)
    async with httpx.AsyncClient() as client:
        text, _tokens, err = await self_build_service.call_pooled_model(
            client, config=cfg, messages=[]
        )
    assert err is None and text == "ok", "甲失败后应立即换乙重试成功，而不是整体报错"
    assert seen == ["sk-jia", "sk-yi"], (
        "failover 必须真的换到另一条（同名模型、不同 label、各自的 Key）"
    )
    state = self_build_service._POOL_STATE.get("甲")
    assert state is not None and state["cooldown_until"] > time.monotonic(), (
        "冷却应记在条目名称「甲」上，而不是模型名上"
    )
    picked = self_build_service.pick_pool_model(pool)
    assert picked is not None and picked.get("label") == "乙", (
        "同名模型的另一条（乙）不应被甲的冷却牵连"
    )


# ---------------------------------------------------------------------------
# 3. 加密存储 / 解密还原 / 掩码
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_config_encrypts_pool_keys(session: AsyncSession) -> None:
    await config_service.set_config(
        session,
        "selfbuild_model_pool",
        [{"model": "m1", "label": "甲", "api_key": "sk-secret-one"}],
    )
    await session.commit()
    stored = await config_service.get_config(session, "selfbuild_model_pool")
    raw = stored[0]["api_key"]
    assert raw != "sk-secret-one", "池内 Key 不得明文落库"
    assert decrypt_secret(raw, _fernet()) == "sk-secret-one"


@pytest.mark.asyncio
async def test_build_config_decrypts_pool_keys(session: AsyncSession) -> None:
    await config_service.set_config(
        session,
        "selfbuild_model_pool",
        [
            {"model": "m1", "label": "甲", "api_key": "sk-secret-one"},
            {"model": "m2", "label": "乙", "api_key": "sk-secret-two", "weight": 2},
        ],
    )
    await session.commit()
    cfg = await self_build_service.build_config(session)
    assert cfg["pool"][0]["api_key"] == "sk-secret-one"
    assert cfg["pool"][0]["label"] == "甲"
    assert cfg["pool"][1]["api_key"] == "sk-secret-two"
    assert cfg["pool"][1]["weight"] == 2


@pytest.mark.asyncio
async def test_mask_resubmit_keeps_old_key(session: AsyncSession) -> None:
    await config_service.set_config(
        session,
        "selfbuild_model_pool",
        [{"model": "m1", "label": "甲", "api_key": "sk-secret-one"}],
    )
    await session.commit()
    # 管理表单回传掩码：旧 Key 必须原样保留（与主通道 secret 的 MASK 语义一致）。
    await config_service.set_config(
        session,
        "selfbuild_model_pool",
        [{"model": "m1", "label": "甲", "api_key": config_service.MASK}],
    )
    await session.commit()
    stored = await config_service.get_config(session, "selfbuild_model_pool")
    assert decrypt_secret(stored[0]["api_key"], _fernet()) == "sk-secret-one"


@pytest.mark.asyncio
async def test_list_admin_masks_pool_keys(session: AsyncSession) -> None:
    await config_service.set_config(
        session,
        "selfbuild_model_pool",
        [{"model": "m1", "label": "甲", "api_key": "sk-secret-one"}],
    )
    await session.commit()
    rows = await config_service.list_admin(session)
    row = next(r for r in rows if r["key"] == "selfbuild_model_pool")
    assert row["value"][0]["api_key"] == config_service.MASK
    assert row["value"][0]["model"] == "m1", "结构要可见，只有 Key 被掩码"
    assert "sk-secret-one" not in json.dumps(rows, ensure_ascii=False)


@pytest.mark.asyncio
async def test_legacy_plaintext_entry_still_usable(session: AsyncSession) -> None:
    # 手工/旧数据直接写明文：解密失败时原样当明文用，不得让整条池瘫痪。
    session.add(
        SiteConfig(
            key="selfbuild_model_pool",
            value_json=SiteConfig.wrap(
                [{"model": "m1", "label": "甲", "api_key": "sk-legacy-plain"}]
            ),
            is_secret=False,
            description=None,
        )
    )
    await session.commit()
    cfg = await self_build_service.build_config(session)
    assert cfg["pool"][0]["api_key"] == "sk-legacy-plain"
