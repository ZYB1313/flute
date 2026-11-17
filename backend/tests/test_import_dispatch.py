"""上传导入改为后台派发：请求立刻返回，重活交给 worker。

为什么需要这个文件
----------------
2G 机器上最大的风险点：此前上传 zip 是在**接待读者的那个 API 进程里**当场
解压、解析、入库。一个 200MB 的包既吃内存，又让所有读者的请求排队等它做完。

改成后台派发后，要守住几条性质（每条都对应一种真实事故）：

1. **请求不再当场跑导入**：端点必须派发任务并立刻返回 batch_id，而不是等
   导入完成。否则改了等于没改。
2. **批次先落库再派发**：调用方拿到的 id 必须已经能查到，否则前端拿着 id
   去轮询会 404。
3. **文件落在共享卷上**：worker 是另一个容器，只有共享卷里的路径它才读得到。
   落在容器本地临时目录 = worker 必然 FileNotFoundError。
4. **派发失败要落痕**： broker 挂了不能让批次永远停在 queued，也不能把
   已落盘的文件变成孤儿。
5. **同步模式仍可保留**：小库或测试场景下允许显式要求当场导入。
"""

from __future__ import annotations

import io
import uuid
import zipfile

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import UploadSource, UploadStatus
from app.models.space import Space
from app.models.upload import UploadBatch

pytestmark = pytest.mark.asyncio


def _zip_bytes() -> bytes:
    """造一个最小合法 zip，含一篇 Markdown。

    Returns:
        bytes: zip 归档字节。
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("note.md", "# 标题\n\n正文内容。\n")
    return buf.getvalue()


async def _space(session: AsyncSession) -> Space:
    """建一个测试用知识库。

    Args:
        session: 数据库会话。

    Returns:
        Space: 已落库的空间。
    """
    space = Space(
        id=uuid.uuid4(),
        name=f"s-{uuid.uuid4().hex[:6]}",
        slug=f"sl-{uuid.uuid4().hex[:8]}",
    )
    session.add(space)
    await session.flush()
    return space


async def test_dispatch_creates_batch_and_returns_id(session: AsyncSession, tmp_path) -> None:
    """派发函数必须先建批次、落盘、再派发，并返回可查的 batch_id。

    会因为这个改动而失败的实现：先派发后建批次（调用方拿到 id 却查不到），
    或压根不建批次。
    """
    from app.services.import_dispatch import dispatch_zip_import

    space = await _space(session)
    dispatched: list[tuple[str, str, str]] = []

    def _fake_delay(batch_id: str, space_id: str, file_path: str) -> None:
        dispatched.append((batch_id, space_id, file_path))

    result = await dispatch_zip_import(
        session,
        space_id=space.id,
        zip_bytes=_zip_bytes(),
        label="note.zip",
        created_by=None,
        publish=True,
        upload_dir=str(tmp_path),
        delay=_fake_delay,
    )

    bid = result["batch_id"]
    row = (
        await session.execute(select(UploadBatch).where(UploadBatch.id == uuid.UUID(bid)))
    ).scalar_one()
    assert row.source == UploadSource.ZIP
    assert row.status in (UploadStatus.QUEUED, UploadStatus.PENDING)
    assert len(dispatched) == 1
    assert dispatched[0][0] == bid


async def test_file_lands_in_shared_upload_dir(session: AsyncSession, tmp_path) -> None:
    """上传的字节必须落在传入的共享目录里，worker 才读得到。

    会因为这个改动而失败的实现：写进容器本地 tempdir 或只传内存流。
    """
    import pathlib

    from app.services.import_dispatch import dispatch_zip_import

    space = await _space(session)
    seen: list[str] = []

    def _fake_delay(batch_id: str, space_id: str, file_path: str) -> None:
        seen.append(file_path)

    payload = _zip_bytes()
    await dispatch_zip_import(
        session,
        space_id=space.id,
        zip_bytes=payload,
        label="note.zip",
        created_by=None,
        publish=True,
        upload_dir=str(tmp_path),
        delay=_fake_delay,
    )

    assert len(seen) == 1
    landed = pathlib.Path(seen[0])
    assert landed.parent == tmp_path
    assert landed.read_bytes() == payload


async def test_same_archive_short_circuits_without_dispatch(
    session: AsyncSession, tmp_path
) -> None:
    """同一归档已成功导入过时，必须秒回无变更且**不派发**。

    会因为这个改动而失败的实现：派发前不查哈希。那样重复上传同一本书会让
    worker 白跑一遍完整管道 —— 2G 机器上纯浪费。
    """
    from app.services.import_dispatch import dispatch_zip_import

    space = await _space(session)
    payload = _zip_bytes()
    calls: list[str] = []

    def _fake_delay(batch_id: str, space_id: str, file_path: str) -> None:
        calls.append(batch_id)

    first = await dispatch_zip_import(
        session,
        space_id=space.id,
        zip_bytes=payload,
        label="book.zip",
        created_by=None,
        publish=True,
        upload_dir=str(tmp_path),
        delay=_fake_delay,
    )
    # 把首批标成 SUCCESS，模拟 worker 已完成。
    row = (
        await session.execute(
            select(UploadBatch).where(UploadBatch.id == uuid.UUID(first["batch_id"]))
        )
    ).scalar_one()
    row.status = UploadStatus.SUCCESS
    await session.flush()

    second = await dispatch_zip_import(
        session,
        space_id=space.id,
        zip_bytes=payload,
        label="book.zip",
        created_by=None,
        publish=True,
        upload_dir=str(tmp_path),
        delay=_fake_delay,
    )

    assert second.get("unchanged") is True
    assert second["batch_id"] == first["batch_id"]
    assert len(calls) == 1, "二次上传不应再派发"


async def test_dispatch_failure_marks_batch_failed(session: AsyncSession, tmp_path) -> None:
    """派发失败必须把批次标为 failed，不能永远停在 queued。

    会因为这个改动而失败的实现：派发异常直接向上抛，批次留在 queued，
    前端永远转圈。
    """
    from app.services.import_dispatch import dispatch_zip_import

    space = await _space(session)

    def _boom(batch_id: str, space_id: str, file_path: str) -> None:
        raise RuntimeError("broker down")

    result = await dispatch_zip_import(
        session,
        space_id=space.id,
        zip_bytes=_zip_bytes(),
        label="note.zip",
        created_by=None,
        publish=True,
        upload_dir=str(tmp_path),
        delay=_boom,
    )

    row = (
        await session.execute(
            select(UploadBatch).where(UploadBatch.id == uuid.UUID(result["batch_id"]))
        )
    ).scalar_one()
    assert row.status == UploadStatus.FAILED
    assert result.get("dispatched") is False
