"""v1.2.4: build quality checks become a console-set mode (宽松默认/严格/关闭).

The live site kept failing whole books with 「生成的笔记未通过质量校验，已尝试
自动修复但仍未达标」: the machine checks (60-line cap, practice floor/ratios,
dashboard trio, frontmatter fields, tag registry…) are *style* rules, and a
chunk that never satisfies them burned its repair budget and failed the job.

The fix pinned here:

1. ``selfbuild_quality_mode`` (lenient default / strict / off) is a real config
   key read by ``build_config``; unknown values normalise to lenient.
2. Lenient (default): style findings are recorded in the report but never block
   the build and never trigger a paid repair round. Only genuinely unparseable
   output (broken JSON) still repairs/fails — that is not a quality opinion.
3. Strict: the old behaviour — style findings trigger the bounded repair loop
   and the last attempt is accepted with its findings recorded.
4. Off: validation is skipped entirely (no findings at all).
5. The admin console can read and save the mode.

Everything is mocked: no real AI call, no network.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import UserRole, UserStatus
from app.models.self_build import ParseJob
from app.models.site_config import CONFIG_KEYS
from app.models.user import User
from app.services import config_service, self_build_service
from app.tasks import self_build_tasks


def _config(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "model": "qwen3.8-flash",
        "base_url": "https://dashscope.example/compatible-mode/v1",
        "api_key": "sk-test",
        "vision": True,
        "split_pages": 200,
        "engine": "vision",
    }
    base.update(overrides)
    return base


def _messy_payload_json() -> str:
    """Valid JSON, usable notes — but breaks several style rules.

    No frontmatter, no dashboard trio, practice with 2 questions (floor is 8),
    no 相关概念 section. Under the old gate this fails the whole book.
    """
    files = [
        {
            "path": "01-人工智能/绪论.md",
            "content": "# 绪论\n\n人工智能研究如何让机器完成需要智能的任务。\n",
        },
        {
            "path": "01-人工智能/练习.md",
            "content": (
                "# 练习\n\n## 第 1 题 [回忆]\n\n什么是人工智能？\n\n"
                "> [!answer]- 查看答案\n> 略。\n\n"
                "## 第 2 题 [回忆]\n\n图灵测试是什么？\n\n"
                "> [!answer]- 查看答案\n> 略。\n"
            ),
        },
    ]
    return json.dumps({"files": files, "tags": []}, ensure_ascii=False)


@pytest.fixture
def storage_root(tmp_path, monkeypatch):
    from app.core.config import get_settings

    cfg = get_settings()
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(cfg, "storage_local_root", str(root))
    return root


async def _job(session: AsyncSession) -> ParseJob:
    user = User(
        email=f"sb-quality-{__name__}@example.com",
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    await session.flush()
    job = ParseJob(
        user_id=user.id,
        title="人工智能引论（工学）",
        filename="书.pdf",
        storage_key="selfbuild/x/book.pdf",
        page_count=19,
        error_code="",
        error_detail="",
    )
    session.add(job)
    await session.flush()
    return job


# ---------------------------------------------------------------------------
# 1. Config key + build_config normalisation
# ---------------------------------------------------------------------------


def test_quality_mode_is_a_registered_config_key() -> None:
    assert "selfbuild_quality_mode" in CONFIG_KEYS


@pytest.mark.asyncio
async def test_build_config_defaults_to_lenient(session: AsyncSession) -> None:
    config = await self_build_service.build_config(session)
    assert config["quality_mode"] == "lenient"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw", "expected"),
    [("strict", "strict"), ("off", "off"), ("lenient", "lenient"), ("胡说", "lenient")],
)
async def test_build_config_normalises_quality_mode(
    session: AsyncSession, raw: str, expected: str
) -> None:
    await config_service.set_config(session, "selfbuild_quality_mode", raw)
    await session.commit()
    config = await self_build_service.build_config(session)
    assert config["quality_mode"] == expected


# ---------------------------------------------------------------------------
# 2. Lenient default: style findings never block the build
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lenient_build_succeeds_with_findings_and_no_repair(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = await _job(session)
    calls: list[int] = []

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        calls.append(1)
        return _messy_payload_json(), 10, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)

    async with httpx.AsyncClient() as client:
        payload, findings, _tokens, err = await self_build_tasks._build_files(
            session, job, markdown="# 绪论\n\n正文。\n", image_meta=[],
            config=_config(), client=client,
        )
    assert err is None, f"宽松档不应因风格问题失败，却报错 {err}"
    assert payload is not None and len(payload.files) == 2
    assert findings, "风格问题要写进报告供用户查看，而不是静默丢弃"
    assert len(calls) == 1, "宽松档不为风格问题花修复钱"


@pytest.mark.asyncio
async def test_lenient_still_repairs_broken_json(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = await _job(session)
    calls: list[int] = []

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        calls.append(1)
        return "这不是 JSON", 10, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)

    async with httpx.AsyncClient() as client:
        payload, _findings, _tokens, err = await self_build_tasks._build_files(
            session, job, markdown="# 绪论\n\n正文。\n", image_meta=[],
            config=_config(), client=client,
        )
    assert payload is None
    assert err is not None and err.code == "contract_failed", "无法解析的输出仍须失败"
    assert len(calls) == self_build_tasks._MAX_REPAIR_LENIENT + 1, "宽松档 JSON 修复一轮"


# ---------------------------------------------------------------------------
# 3. Strict keeps the old gate; off skips validation entirely
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_strict_keeps_repair_loop_for_style_issues(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Strict = the old behaviour: pay for repair rounds, accept on the last."""
    job = await _job(session)
    calls: list[int] = []

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        calls.append(1)
        return _messy_payload_json(), 10, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)

    async with httpx.AsyncClient() as client:
        payload, findings, _tokens, err = await self_build_tasks._build_files(
            session, job, markdown="# 绪论\n\n正文。\n", image_meta=[],
            config=_config(quality_mode="strict"), client=client,
        )
    assert err is None and payload is not None, "旧行为：修复预算用尽后仍放行入库"
    assert findings
    assert len(calls) == self_build_tasks._MAX_REPAIR + 1, "严格档保留风格修复循环"


@pytest.mark.asyncio
async def test_off_skips_validation_entirely(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = await _job(session)
    calls: list[int] = []

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        calls.append(1)
        return _messy_payload_json(), 10, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)

    async with httpx.AsyncClient() as client:
        payload, findings, _tokens, err = await self_build_tasks._build_files(
            session, job, markdown="# 绪论\n\n正文。\n", image_meta=[],
            config=_config(quality_mode="off"), client=client,
        )
    assert err is None
    assert payload is not None
    assert findings == [], "关闭档不做任何质量检查"
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# 4. The mode flows from site config into the pipeline
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_console_lenient_setting_unblocks_the_pipeline(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end: the operator sets lenient in the console → the book imports."""
    await config_service.set_config(session, "selfbuild_quality_mode", "lenient")
    await config_service.set_config(session, "selfbuild_api_key", "sk-test")
    await session.commit()
    job = await _job(session)

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        return _messy_payload_json(), 10, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)
    config = await self_build_service.build_config(session)
    async with httpx.AsyncClient() as client:
        payload, findings, _tokens, err = await self_build_tasks._build_files(
            session, job, markdown="# 绪论\n\n正文。\n", image_meta=[],
            config=config, client=client,
        )
    assert err is None, f"后台设宽松后建库应通过，却报错 {err}"
    assert payload is not None
    assert findings
