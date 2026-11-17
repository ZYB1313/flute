"""后台导入必须尊重 publish 开关，并在结束后清掉落盘归档。

为什么需要这个文件
----------------
把导入挪到后台后，出现两个只有异步路径才有的缺口：

1. **publish 丢失**：站长选"先存草稿再审核"，但后台任务没把这个开关传下去，
   于是节点被直接发布 —— 未审核内容提前对读者可见。这是内容事故，不是小瑕疵。
2. **归档不清理**：每次上传都往共享卷写一份 zip。同步路径用的是内存流，不留
   文件；异步路径落了盘却没人删，40GB 磁盘迟早被上传包塞满。

两条都要在**任务层**守住，因为端点已经把活交出去了。
"""

from __future__ import annotations

import uuid

import pytest

pytestmark = pytest.mark.asyncio


async def test_task_forwards_publish_flag(tmp_path, monkeypatch) -> None:
    """publish=False 必须传到服务层，否则草稿会被直接发布。

    会因为这个改动而失败的实现：任务签名不带 publish，服务层用默认 True。
    """
    from app.tasks import import_tasks

    seen: dict[str, object] = {}

    class _Report:
        def to_dict(self) -> dict[str, object]:
            return {"added": [], "updated": [], "skipped": [], "failed": []}

    async def _fake_import(session, **kwargs):
        seen.update(kwargs)
        return None, _Report()

    monkeypatch.setattr("app.services.import_service.import_zip", _fake_import)

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def commit(self):
            return None

        async def rollback(self):
            return None

        async def execute(self, *a, **k):
            return None

    monkeypatch.setattr(import_tasks, "get_task_session_factory", lambda: (lambda: _FakeSession()))

    archive = tmp_path / "a.zip"
    archive.write_bytes(b"PK\x03\x04")

    await import_tasks._run_zip_import_async(
        uuid.uuid4(), uuid.uuid4(), str(archive), publish=False
    )

    assert seen.get("publish") is False


async def test_task_removes_uploaded_archive(tmp_path, monkeypatch) -> None:
    """导入结束后必须删掉落盘归档，否则共享卷被上传包塞满。

    会因为这个改动而失败的实现：任务读完文件就不管了。
    """
    from app.tasks import import_tasks

    class _Report:
        def to_dict(self) -> dict[str, object]:
            return {"added": [], "updated": [], "skipped": [], "failed": []}

    async def _fake_import(session, **kwargs):
        return None, _Report()

    monkeypatch.setattr("app.services.import_service.import_zip", _fake_import)

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def commit(self):
            return None

        async def rollback(self):
            return None

        async def execute(self, *a, **k):
            return None

    monkeypatch.setattr(import_tasks, "get_task_session_factory", lambda: (lambda: _FakeSession()))

    archive = tmp_path / "b.zip"
    archive.write_bytes(b"PK\x03\x04")

    await import_tasks._run_zip_import_async(uuid.uuid4(), uuid.uuid4(), str(archive))

    assert not archive.exists()
