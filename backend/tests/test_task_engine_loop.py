"""任务引擎不能跨事件循环复用连接池。

为什么需要这个文件
----------------
``run_async`` 每次调用都 ``asyncio.run()`` 建一个**新的事件循环**并在结束时
关闭它。但任务引擎是**进程级全局缓存**，它的 asyncpg 连接池绑定在第一次那个
loop 上。于是同一个 worker 进程里**第二个**任务必然报：

    got Future ... attached to a different loop

这是一直存在的基础设施缺陷，只是此前 ``run_zip_import`` 没有调用方，从未跑到
第二次，所以没暴露。把导入接上后台后它立刻现形。

要守住的性质：**连续两次** ``run_async`` 都能真正查库成功。一次成功不算通过
—— 那正是缺陷的表现形态（首次好、第二次炸）。
"""

from __future__ import annotations

from app.tasks.celery_app import run_async


def test_two_sequential_task_loops_can_both_query() -> None:
    """连续两次任务循环都必须能查库，第二次不得报跨 loop 错误。

    会因为这个改动而失败的实现：全局引擎池不在 loop 结束时释放。
    """
    from sqlalchemy import text

    async def _query() -> int:
        from app.tasks.celery_app import task_session

        async with task_session() as session:
            return int((await session.execute(text("SELECT 1"))).scalar_one())

    assert run_async(_query()) == 1
    # 第二次是关键：新 loop + 旧池 = 缺陷现场。
    assert run_async(_query()) == 1


def test_third_loop_still_works() -> None:
    """第三次也要正常，确认不是"只修好了第二次"的偶然。

    会因为这个改动而失败的实现：只 dispose 一次而非每次收尾都 dispose。
    """
    from sqlalchemy import text

    async def _query() -> int:
        from app.tasks.celery_app import task_session

        async with task_session() as session:
            return int((await session.execute(text("SELECT 2"))).scalar_one())

    for _ in range(3):
        assert run_async(_query()) == 2
