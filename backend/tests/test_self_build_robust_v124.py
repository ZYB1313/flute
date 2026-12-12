"""v1.2.4 robustness: five fragile points in the self-build pipeline.

Each test pins one fix and is written to FAIL on the pre-fix code:

1. Build-step transient blips (network/429/5xx/empty reply) get a bounded retry
   with backoff and are never misreported as "笔记质量不达标"; permanent
   credential/quota failures keep their own code; only genuine contract/quality
   failures reach ``contract_failed`` (the per-chunk JSON repair loop survives).
2. PDF pages are rendered in bounded batches (``iter_pdf_page_batches``) and the
   pipeline consumes them lazily, so a 200-page scan never holds every PNG at
   once (the 256M worker-selfbuild OOM).
3. A truncated transcription batch halves its page count on retry (4→2→1)
   instead of re-running the same doomed parameters; only a single page that
   still truncates fails.
4. A build failure refunds the Credits actually deducted for the job's parsed
   pages, idempotently (the "失败不扣" promise), honouring the mid-spend clamp.
5. The retry quota pre-check reads ``files_json`` (multi-file) as well as the
   legacy ``parts_json``, so a broke user cannot re-dispatch unfinished work.

Everything is mocked: no real AI call, no network, no large-PDF render.
"""

from __future__ import annotations

import io
import json
import re
import uuid
import zipfile
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_db
from app.main import create_app
from app.models.credit import CreditAccount, CreditTransaction
from app.models.enums import UserRole, UserStatus
from app.models.self_build import ParseJob
from app.models.user import User
from app.services import config_service, credit_service, mineru_client, self_build_service
from app.services.credit_service import get_or_create_account
from app.tasks import self_build_tasks

_PREFIX = "/api/v1"


# ---------------------------------------------------------------------------
# Helpers / fixtures (mirrors test_self_build_vision_v123.py)
# ---------------------------------------------------------------------------


def _pdf(pages: int) -> bytes:
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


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


def _build_payload_json() -> str:
    questions: list[str] = []
    kinds = ["[回忆]"] * 6 + ["[应用]"] * 2 + ["[分析]"] * 2
    for i, kind in enumerate(kinds, start=1):
        questions.append(
            f"## 第 {i} 题 {kind}\n\n题干 {i}。\n\n> [!answer]- 查看答案\n> 答案 {i}。\n"
        )
    practice = (
        "---\nsource_pdf: 书.pdf\npart: 1\nkeywords: [极限]\n---\n\n"
        + "\n".join(questions)
        + "\n## 相关概念\n\n- [[极限]]\n"
    )
    files = [
        {"path": "00-Dashboard/内容地图.md", "content": "# 内容地图\n\n- [[极限]]\n"},
        {"path": "00-Dashboard/快速参考.md", "content": "# 快速参考\n\n定义速查。\n"},
        {"path": "00-Dashboard/易错陷阱.md", "content": "# 易错陷阱\n\n常见错误。\n"},
        {
            "path": "01-极限/极限.md",
            "content": (
                "---\nsource_pdf: 书.pdf\npart: 1\nkeywords: [极限]\n---\n\n"
                "# 极限\n\nepsilon 语言是极限的严格定义。\n"
            ),
        },
        {"path": "01-极限/练习.md", "content": practice},
    ]
    return json.dumps({"files": files, "tags": []}, ensure_ascii=False)


async def _user(session: AsyncSession, tag: str) -> User:
    user = User(
        email=f"sb-robust-{tag}-{uuid.uuid4().hex[:8]}@example.com",
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    await session.flush()
    await get_or_create_account(session, user_id=user.id)
    return user


def _job(user: User, *, filename: str, key: str, pages: int) -> ParseJob:
    return ParseJob(
        user_id=user.id,
        title="健壮性用例",
        filename=filename,
        storage_key=key,
        page_count=pages,
        error_code="",
        error_detail="",
    )


@pytest.fixture
def storage_root(tmp_path, monkeypatch):
    cfg = get_settings()
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(cfg, "storage_local_root", str(root))
    return root


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client
    app.dependency_overrides.clear()


async def _auth(client: AsyncClient, session: AsyncSession, email: str) -> dict[str, str]:
    existing = await session.scalar(select(User.id).where(User.email == email))
    if existing is None:
        session.add(User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE))
        await session.flush()
    sent = await client.post(
        f"{_PREFIX}/auth/send-code", json={"email": email, "purpose": "login"}
    )
    assert sent.status_code == 200, sent.text
    code = sent.json()["data"]["dev_code"]
    login = await client.post(
        f"{_PREFIX}/auth/login", json={"email": email, "code": code}
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['data']['access_token']}"}


async def _seed_job(
    session: AsyncSession, storage_root, *, filename: str, data: bytes, pages: int
) -> ParseJob:
    from app.services.storage import get_storage

    user = await _user(session, "run")
    key = f"selfbuild/{user.id}/{uuid.uuid4().hex}/{filename}"
    await get_storage().put(key, io.BytesIO(data))
    job = _job(user, filename=filename, key=key, pages=pages)
    session.add(job)
    await session.commit()
    await config_service.set_config(session, "selfbuild_api_key", "sk-test")
    await session.commit()
    return job


async def _balance(session: AsyncSession, user_id: uuid.UUID) -> int:
    row = await session.scalar(
        select(CreditAccount).where(CreditAccount.user_id == user_id)
    )
    assert row is not None
    return int(row.balance)


async def _assert_invariant(session: AsyncSession, user_id: uuid.UUID) -> None:
    account = await session.scalar(
        select(CreditAccount).where(CreditAccount.user_id == user_id)
    )
    total = await session.scalar(
        select(func.coalesce(func.sum(CreditTransaction.delta), 0)).where(
            CreditTransaction.user_id == user_id
        )
    )
    assert account is not None
    assert account.balance == int(total or 0), "余额与流水之和不一致"


def _page_numbers(messages: list[dict[str, Any]]) -> list[int]:
    return [
        int(m.group(1))
        for item in messages[1]["content"]
        if item.get("type") == "text"
        for m in [re.match(r"第 (\d+) 页：", str(item.get("text") or ""))]
        if m
    ]


# ---------------------------------------------------------------------------
# 1. Build-step error classification + bounded transient retry
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_build_transient_blip_retries_then_succeeds(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(session, "transient")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=2)
    session.add(job)
    await session.flush()

    calls: list[int] = []
    sleeps: list[float] = []

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        calls.append(1)
        if len(calls) <= 2:
            return "", 0, mineru_client.PARSE_ERRORS["network"]
        return _build_payload_json(), 10, None

    async def no_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(self_build_service, "call_build_model", fake)
    monkeypatch.setattr(self_build_tasks.asyncio, "sleep", no_sleep)

    async with httpx.AsyncClient() as client:
        payload, _findings, _tokens, err = await self_build_tasks._build_files(
            session, job, markdown="# 极限\n\n正文。\n", image_meta=[],
            config=_config(quality_mode="strict"), client=client,
        )
    assert err is None, f"瞬断重试后应成功，却报错 {err}"
    assert payload is not None
    assert len(calls) == 3, "严格档应有界重试（2 次失败 + 1 次成功）"
    assert len(sleeps) == 2, "每次重试前退避等待"
    assert sleeps[1] > sleeps[0], "退避应递增"


@pytest.mark.asyncio
async def test_build_permanent_credential_failure_is_not_quality(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(session, "permanent")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=2)
    session.add(job)
    await session.flush()

    calls: list[int] = []

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        calls.append(1)
        return "", 0, mineru_client.PARSE_ERRORS["model_key"]

    monkeypatch.setattr(self_build_service, "call_build_model", fake)

    async with httpx.AsyncClient() as client:
        payload, _findings, _tokens, err = await self_build_tasks._build_files(
            session, job, markdown="# 极限\n\n正文。\n", image_meta=[],
            config=_config(), client=client,
        )
    assert payload is None
    assert err is not None and err.code == "model_key", "永久类失败须保留独立原因"
    assert err.code != "contract_failed", "不得误报质量不达标"
    assert len(calls) == 1, "永久类失败不重试"


@pytest.mark.asyncio
async def test_build_genuine_contract_failure_still_contract_failed(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(session, "contract")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=2)
    session.add(job)
    await session.flush()

    calls: list[int] = []

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        calls.append(1)
        return "这不是 JSON", 10, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)

    async with httpx.AsyncClient() as client:
        payload, _findings, _tokens, err = await self_build_tasks._build_files(
            session, job, markdown="# 极限\n\n正文。\n", image_meta=[],
            config=_config(), client=client,
        )
    assert payload is None
    assert err is not None and err.code == "contract_failed"
    # v2.0.0 宽松档（默认）：1 次原始 + 1 次 JSON 修复，不再三轮马拉松。
    assert len(calls) == self_build_tasks._MAX_REPAIR_LENIENT + 1


# ---------------------------------------------------------------------------
# 2. Bounded batch rendering (OOM)
# ---------------------------------------------------------------------------


def test_iter_pdf_page_batches_yields_bounded_batches() -> None:
    batches = list(self_build_service.iter_pdf_page_batches(_pdf(5), batch_size=2))
    assert [len(b) for b in batches] == [2, 2, 1]
    flat = [png for batch in batches for png in batch]
    assert len(flat) == 5
    assert all(p.startswith(b"\x89PNG\r\n\x1a\n") for p in flat)


def test_iter_pdf_page_batches_corrupt_raises_value_error() -> None:
    with pytest.raises(ValueError):
        list(self_build_service.iter_pdf_page_batches(b"not a pdf", batch_size=2))


def test_render_pdf_pages_still_returns_all_pages() -> None:
    pages = self_build_service.render_pdf_pages(_pdf(3))
    assert len(pages) == 3
    assert all(p.startswith(b"\x89PNG\r\n\x1a\n") for p in pages)


@pytest.mark.asyncio
async def test_vision_pipeline_renders_in_batches_not_all_at_once(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(session, "batchrender")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=5)
    session.add(job)
    await session.flush()

    # The whole-list renderer must NOT be used by the pipeline anymore.
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("pipeline must not render all pages at once")

    monkeypatch.setattr(self_build_service, "render_pdf_pages", boom)

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        numbers = _page_numbers(kwargs["messages"])
        payload = {
            "pages": [{"page": n, "markdown": f"第 {n} 页正文"} for n in numbers]
        }
        return json.dumps(payload, ensure_ascii=False), 10, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)
    monkeypatch.setattr(self_build_service, "_VISION_BATCH_PAGES", 2)

    parts = self_build_service.split_pdf(_pdf(5))
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as client:
        zips, err = await self_build_tasks._vision_parse_parts_for_file(
            session, job, parts, client,
            state=state, ref_prefix=f"job:{job.id}:file:0", config=_config(),
        )
    assert err is None
    assert state[0]["done"] is True
    assert len(state[0]["texts"]) == 5
    with zipfile.ZipFile(io.BytesIO(zips[0])) as archive:
        text = archive.read("part-1.md").decode("utf-8")
    for n in range(1, 6):
        assert f"## 第 {n} 页" in text


# ---------------------------------------------------------------------------
# 3. Truncated transcription halves the batch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_truncated_transcription_halves_batch_until_single_page(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(session, "halvevision")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=4)
    session.add(job)
    await session.flush()

    calls: list[list[int]] = []

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        numbers = _page_numbers(kwargs["messages"])
        calls.append(numbers)
        if len(numbers) > 1:
            return '{"pages":[', 10, mineru_client.PARSE_ERRORS["output_truncated"]
        payload = {"pages": [{"page": numbers[0], "markdown": f"第 {numbers[0]} 页正文"}]}
        return json.dumps(payload, ensure_ascii=False), 10, None

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)
    monkeypatch.setattr(self_build_tasks.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(self_build_service, "_VISION_BATCH_PAGES", 4)

    parts = self_build_service.split_pdf(_pdf(4))
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as client:
        zips, err = await self_build_tasks._vision_parse_parts_for_file(
            session, job, parts, client,
            state=state, ref_prefix=f"job:{job.id}:file:0", config=_config(),
        )
    assert err is None, f"减半后应成功，却报错 {err}"
    assert state[0]["done"] is True
    assert len(state[0]["texts"]) == 4
    # 4 页截断 → 2+2 → 1+1+1+1：批页数逐级减半，而非同参重跑。
    assert calls[0] == [1, 2, 3, 4]
    assert [1, 2] in calls and [3, 4] in calls
    assert [1] in calls and [2] in calls and [3] in calls and [4] in calls
    assert all(len(c) <= 2 for c in calls[1:]), "重试批必须比原批小"


@pytest.mark.asyncio
async def test_single_page_still_truncated_fails(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(session, "singletrunc")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=1)
    session.add(job)
    await session.flush()

    calls: list[list[int]] = []

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        calls.append(_page_numbers(kwargs["messages"]))
        return '{"pages":[', 10, mineru_client.PARSE_ERRORS["output_truncated"]

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)
    monkeypatch.setattr(self_build_tasks.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(self_build_service, "_VISION_BATCH_PAGES", 4)

    parts = self_build_service.split_pdf(_pdf(1))
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as client:
        _zips, err = await self_build_tasks._vision_parse_parts_for_file(
            session, job, parts, client,
            state=state, ref_prefix=f"job:{job.id}:file:0", config=_config(),
        )
    assert err is not None and err.code == "output_truncated"
    assert state[0]["done"] is False
    assert calls == [[1]], "减到 1 页仍败才报失败，不再同参重跑"


# ---------------------------------------------------------------------------
# 4. Refund on build failure (idempotent, clamp-aware)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_refund_job_parse_returns_actual_deduction(
    session: AsyncSession,
) -> None:
    user = await _user(session, "refund")
    job_id = uuid.uuid4()
    await credit_service.spend(
        session, user_id=user.id, amount=2000, reason="parse_spend",
        ref_key=f"job:{job_id}:file:0:part:0",
    )
    assert await _balance(session, user.id) == 13000
    moved = await credit_service.refund_job_parse(session, user_id=user.id, job_id=job_id)
    assert moved is True
    assert await _balance(session, user.id) == 15000
    await _assert_invariant(session, user.id)


@pytest.mark.asyncio
async def test_refund_job_parse_is_idempotent(session: AsyncSession) -> None:
    user = await _user(session, "refundtwice")
    job_id = uuid.uuid4()
    await credit_service.spend(
        session, user_id=user.id, amount=2000, reason="parse_spend",
        ref_key=f"job:{job_id}:file:0:part:0",
    )
    first = await credit_service.refund_job_parse(session, user_id=user.id, job_id=job_id)
    second = await credit_service.refund_job_parse(session, user_id=user.id, job_id=job_id)
    assert first is True and second is False
    assert await _balance(session, user.id) == 15000
    await _assert_invariant(session, user.id)


@pytest.mark.asyncio
async def test_refund_job_parse_honours_mid_spend_clamp(
    session: AsyncSession,
) -> None:
    user = await _user(session, "refundclamp")
    # Drain the wallet to 100 THROUGH the ledger (balance == sum(delta) stays true),
    # so the next spend clamps to zero and removes only 100, not its nominal 2000.
    await credit_service.spend(
        session, user_id=user.id, amount=14900, reason="parse_spend",
        ref_key="job:drain:part:0",
    )
    assert await _balance(session, user.id) == 100
    job_id = uuid.uuid4()
    # Nominal 500 on a 100 balance: spend clamps to zero and removes only 100.
    await credit_service.spend(
        session, user_id=user.id, amount=500, reason="parse_spend",
        ref_key=f"job:{job_id}:file:0:part:0",
    )
    assert await _balance(session, user.id) == 0
    moved = await credit_service.refund_job_parse(session, user_id=user.id, job_id=job_id)
    assert moved is True
    assert await _balance(session, user.id) == 100, "只退实际扣掉的，不退名义全额"
    await _assert_invariant(session, user.id)


@pytest.mark.asyncio
async def test_build_failure_refunds_charged_pages(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = await _seed_job(session, storage_root, filename="书.pdf", data=_pdf(2), pages=2)

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        system = str(kwargs["messages"][0]["content"])
        if "文档转写引擎" in system:
            numbers = _page_numbers(kwargs["messages"])
            payload = {
                "pages": [{"page": n, "markdown": f"第 {n} 页正文"} for n in numbers]
            }
            return json.dumps(payload, ensure_ascii=False), 10, None
        # 建库步永久失败（质量契约）。
        return "这不是 JSON", 10, None

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)
    monkeypatch.setattr(self_build_tasks.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(
        self_build_tasks, "get_session_factory", lambda: (lambda: session)
    )

    result = await self_build_tasks._run(job.id)
    assert result["ok"] is False
    assert job.status == "failed"
    assert job.charged_pages == 0, "退款后已扣页数清零，展示与账本一致"
    assert await _balance(session, job.user_id) == 15000, "建库失败应退还已扣费用"
    await _assert_invariant(session, job.user_id)


# ---------------------------------------------------------------------------
# 5. Multi-file retry quota pre-check reads files_json
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_retry_precheck_reads_files_json_when_broke(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.auth import get_user_by_email

    auth = await _auth(client, session, "sb-robust-retry@example.com")
    user = await get_user_by_email(session, "sb-robust-retry@example.com")
    assert user is not None
    wallet = await get_or_create_account(session, user_id=user.id)
    wallet.balance = 0
    wallet.spent_total = 15000
    await session.flush()

    job = ParseJob(
        user_id=user.id,
        title="多文件重试",
        filename="a.pdf 等 2 个文件",
        storage_key="selfbuild/a/a.pdf",
        status="failed",
        stage="parsing",
        error_code="network",
        error_detail="连接中断",
        files_json=[
            {"index": 0, "filename": "a.pdf", "storage_key": "selfbuild/a/a.pdf",
             "pages": 30, "done": False},
            {"index": 1, "filename": "b.pdf", "storage_key": "selfbuild/a/b.pdf",
             "pages": 30, "done": False},
        ],
    )
    session.add(job)
    await session.flush()
    dispatched: list[str] = []
    monkeypatch.setattr(
        self_build_tasks.run_self_build, "delay", lambda job_id: dispatched.append(job_id)
    )
    resp = await client.post(f"{_PREFIX}/self-build/jobs/{job.id}/retry", headers=auth)
    assert resp.status_code == 400, "余额不足时多文件重试应被额度预检拦下"
    assert "Credits" in resp.json()["msg"]
    assert dispatched == [], "被拦下就不该重新派发"


@pytest.mark.asyncio
async def test_retry_precheck_files_json_allows_when_affordable(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.auth import get_user_by_email

    auth = await _auth(client, session, "sb-robust-retry-ok@example.com")
    user = await get_user_by_email(session, "sb-robust-retry-ok@example.com")
    assert user is not None
    await get_or_create_account(session, user_id=user.id)

    job = ParseJob(
        user_id=user.id,
        title="多文件重试可负担",
        filename="a.pdf 等 2 个文件",
        storage_key="selfbuild/a/a.pdf",
        status="failed",
        stage="parsing",
        error_code="network",
        error_detail="连接中断",
        files_json=[
            {"index": 0, "filename": "a.pdf", "storage_key": "selfbuild/a/a.pdf",
             "pages": 30, "done": True},
            {"index": 1, "filename": "b.pdf", "storage_key": "selfbuild/a/b.pdf",
             "pages": 30, "done": False},
        ],
    )
    session.add(job)
    await session.flush()
    dispatched: list[str] = []
    monkeypatch.setattr(
        self_build_tasks.run_self_build, "delay", lambda job_id: dispatched.append(job_id)
    )
    resp = await client.post(f"{_PREFIX}/self-build/jobs/{job.id}/retry", headers=auth)
    assert resp.status_code == 200, resp.text
    assert dispatched == [str(job.id)]
