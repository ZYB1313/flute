"""P1-1（数据层建表）阶段的验收门禁测试。

为什么每条断言都跑在「真实执行 alembic 迁移」的临时库上，而不是 conftest 那个
``Base.metadata.create_all`` 库：模型是活的、迁移是冻结文本，两者会漂移。上线的
schema 由迁移决定，所以门禁必须验证迁移的产物。``test_migration_model_parity.py``
的模块注释里记录了一个这样漏网的真实缺陷（枚举 CHECK 约束），本文件沿用同一思路。

**每条「不存在 X」的断言都配一条正对照**，证明检测 SQL 本身是有效的。否则一条写
坏的查询（永远返回 0）会让门禁用一片绿掩盖真实违规 —— 这个项目已经吃过「测试全
绿但功能不可用」的亏，不能只靠断言通过就认为守住了纪律。

覆盖的门禁（阶段短提示词 + 总纲）：
  * 迁移可反复 up 与 down 不报错；
  * ``model_channels`` 含三个上游能力字段，且 A4 初始两行数值为 1 与 30；
  * ``users`` 含 role / password_hash / status（B1）；
  * ``activation_codes`` 与 ``user_activations`` 就位，后者唯一约束能防重复兑换，
    包括 ``space_id`` 为 NULL 的「全站码」这一最容易被漏掉的场景（B2 / B3）；
  * ``learning_entries`` 与 ``highlights`` 就位，前者为只追加形态（C1）；
  * 两张用户态表零触发器、零 GIN 索引、零 tsvector 列，不被任何外键反向引用，
    也不出现在检索函数的源码与生成列表达式里（C2 / H4）。
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

#: 后端根目录：本文件位于 ``backend/tests/``。
_BACKEND_DIR = Path(__file__).resolve().parent.parent

#: 迁移脚本目录，用于校验「纪律写死在注释里」。
_VERSIONS_DIR = _BACKEND_DIR / "alembic" / "versions"

#: C2 / H4 点名不得进入检索与图谱链路的两张用户态表。
USER_STATE_TABLES: tuple[str, ...] = ("learning_entries", "highlights")

#: A4 写死的初始通道并发能力。权威值，测试与迁移都必须以此为准。
A4_EXPECTED_CONCURRENCY: dict[str, int] = {
    "glm-4.7-flash": 1,
    "glm-4-flash-250414": 30,
}

#: C1 要求的 model_channels 字段全集。
MODEL_CHANNELS_COLUMNS: frozenset[str] = frozenset(
    {
        "id",
        "name",
        "provider",
        "model",
        "base_url",
        "key_encrypted",
        "qps_limit",
        "rpm_limit",
        "tpm_limit",
        "upstream_max_concurrency",
        "upstream_max_rpm",
        "upstream_max_tpm",
        "weight",
        "enabled",
        "health_score",
        "cooldown_until",
        "success_count",
        "fail_count",
        "created_at",
    }
)

#: C1 要求的 channel_usage 字段全集。
CHANNEL_USAGE_COLUMNS: frozenset[str] = frozenset(
    {
        "id",
        "date",
        "channel_id",
        "model",
        "requests_ok",
        "requests_429",
        "requests_fail",
        "requests_queued",
        "tokens_in",
        "tokens_out",
        "p95_first_token_ms",
        "avg_latency_ms",
    }
)

#: C1 要求的 learning_entries 字段全集。
LEARNING_ENTRIES_COLUMNS: frozenset[str] = frozenset(
    {
        "id",
        "user_id",
        "space_id",
        "chapter",
        "entry_type",
        "concept_name",
        "severity",
        "payload",
        "tokens_used",
        "created_at",
    }
)

#: C1 要求的 highlights 字段全集。
HIGHLIGHTS_COLUMNS: frozenset[str] = frozenset(
    {
        "id",
        "user_id",
        "space_id",
        "node_id",
        "chapter_path",
        "anchor_text",
        "context_before",
        "context_after",
        "highlighted_text",
        "annotation",
        "status",
        "created_at",
    }
)

#: 迁移注释里必须写死的纪律关键词（阶段短提示词要求）。
DISCIPLINE_KEYWORDS: tuple[str, ...] = (
    "search_vector",
    "links",
    "Redis",
    "version_service",
    "只追加",
)

#: 匹配「创建某张表」的 op.create_table 调用。
#:
#: 用「是否创建」而不是「是否提到」来定位迁移：0010 的注释里出于对比也会写到
#: ``learning_entries``（说明 fillfactor 取舍时拿它举例），若按提及来筛选，纪律
#: 检查就会去要求一个跟这两张表毫无关系的迁移也写满四条纪律 —— 那既不合理，也会
#: 让人以为纪律没写全。真正必须写死纪律的是**建表的那个迁移**。
_CREATE_TABLE_RE = re.compile(r'op\.create_table\(\s*"([a-z_]+)"')


# ---------------------------------------------------------------------------
# 临时库与迁移执行
# ---------------------------------------------------------------------------


def _swap_database(url: str, dbname: str) -> str:
    """把 URL 的库名换成 ``dbname``，其余部分原样保留。"""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{dbname}", parts.query, parts.fragment))


async def _create_db(admin_url: str, name: str) -> None:
    """在维护库上创建一个新数据库。"""
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await engine.dispose()


async def _drop_db(admin_url: str, name: str) -> None:
    """断开残留连接并删除数据库，避免失败时泄漏。"""
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :db AND pid <> pg_backend_pid()"
                ),
                {"db": name},
            )
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
    finally:
        await engine.dispose()


def _alembic(dsn: str, *args: str) -> tuple[int, str]:
    """在 ``backend/`` 下执行一条 alembic 子命令，返回退出码与合并输出。"""
    env = {**os.environ, "DATABASE_URL": dsn, "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run(  # noqa: S603 - 固定 argv，无 shell，无外部输入
        [sys.executable, "-m", "alembic", *args],
        cwd=str(_BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
        check=False,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _admin_url() -> str:
    """维护库（默认 ``postgres``）的异步 URL。"""
    from app.core.config import get_settings, reset_settings_cache

    reset_settings_cache()
    url = get_settings().sqlalchemy_url
    return _swap_database(url, os.environ.get("POSTGRES_MAINT_DB", "postgres"))


@pytest.fixture(scope="module")
def migrated_url() -> Iterator[str]:
    """建一个临时库、跑 ``alembic upgrade head``，用完后删掉。

    Yields:
        Iterator[str]: 已完成迁移的库的异步 URL。
    """
    admin = _admin_url()
    scratch = f"kbsite_p11_{uuid.uuid4().hex[:10]}"
    url = _swap_database(admin, scratch)

    asyncio.run(_create_db(admin, scratch))
    try:
        code, out = _alembic(url, "upgrade", "head")
        assert code == 0, f"alembic upgrade head 失败:\n{out[-3000:]}"
        yield url
    finally:
        asyncio.run(_drop_db(admin, scratch))


async def _rows(url: str, sql: str, **params: Any) -> list[Any]:
    """执行查询并返回所有行。"""
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            return list((await conn.execute(text(sql), params)).fetchall())
    finally:
        await engine.dispose()


async def _one(url: str, sql: str, **params: Any) -> Any:
    """执行查询并返回第一行第一列。"""
    rows = await _rows(url, sql, **params)
    return rows[0][0] if rows else None


async def _columns(url: str, table: str) -> set[str]:
    """返回一张表的列名集合。"""
    rows = await _rows(
        url,
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = :t",
        t=table,
    )
    return {r[0] for r in rows}


async def _table_exists(url: str, table: str) -> bool:
    """表是否存在。"""
    return bool(await _one(url, "SELECT to_regclass(:q) IS NOT NULL", q=f"public.{table}"))


# ---------------------------------------------------------------------------
# 门禁一：迁移可反复 up 与 down
# ---------------------------------------------------------------------------


async def test_migration_up_and_down_are_repeatable() -> None:
    """``upgrade head`` → ``downgrade base`` → ``upgrade head`` 三步都不报错。

    用独立的临时库，不复用 ``migrated_url``：本测试会把 schema 拆到底，若与
    其它断言共库，结果就取决于测试执行顺序 —— 那种偶发失败最难查。

    降级后必须证明新表真的消失（否则 downgrade 是空壳），再升级后必须证明
    表与 A4 种子数据都回来了（否则 up 不可重复执行）。
    """
    admin = _admin_url()
    scratch = f"kbsite_p11_cycle_{uuid.uuid4().hex[:10]}"
    url = _swap_database(admin, scratch)
    # 这里是 async 测试（pytest-asyncio auto 模式已在跑事件循环），所以必须
    # **await** 而不是 asyncio.run —— 后者在已有事件循环里会抛
    # RuntimeError: asyncio.run() cannot be called from a running event loop。
    # 模块级 fixture ``migrated_url`` 是同步的，那里才需要 asyncio.run。
    await _create_db(admin, scratch)
    try:
        code, out = _alembic(url, "upgrade", "head")
        assert code == 0, f"第一次 upgrade head 失败:\n{out[-3000:]}"
        assert await _table_exists(url, "model_channels"), "upgrade 后 model_channels 不存在"

        code, out = _alembic(url, "downgrade", "base")
        assert code == 0, f"downgrade base 失败:\n{out[-3000:]}"
        for table in ("model_channels", "channel_usage", "user_activations", *USER_STATE_TABLES):
            assert not await _table_exists(url, table), f"downgrade 后 {table} 仍然存在"

        code, out = _alembic(url, "upgrade", "head")
        assert code == 0, f"第二次 upgrade head 失败:\n{out[-3000:]}"
        for table in ("model_channels", "channel_usage", "user_activations", *USER_STATE_TABLES):
            assert await _table_exists(url, table), f"再次 upgrade 后 {table} 不存在"

        # 种子必须可重复生成，且不因二次执行而翻倍。
        seeded = await _one(url, "SELECT count(*) FROM model_channels")
        assert seeded == len(A4_EXPECTED_CONCURRENCY), f"A4 种子行数应为 2，实际 {seeded}"
    finally:
        await _drop_db(admin, scratch)


# ---------------------------------------------------------------------------
# 门禁二：C 组四张表与 A4 种子
# ---------------------------------------------------------------------------


async def test_c_group_four_tables_exist(migrated_url: str) -> None:
    """C1 的四张表都必须由迁移建出来。"""
    for table in ("model_channels", "channel_usage", "learning_entries", "highlights"):
        assert await _table_exists(migrated_url, table), f"C1 要求的表 {table} 不存在"


async def test_model_channels_declares_upstream_capability(migrated_url: str) -> None:
    """A4：三个上游真实能力字段必须在场且非空可写。

    这三个字段是 A5 双层舱壁与 A6 三维滑动窗口预判的唯一输入。缺任何一个，
    网关就只能退回「固定全局阀」，而那正是 A5 明令禁止的做法。
    """
    columns = await _columns(migrated_url, "model_channels")
    missing = MODEL_CHANNELS_COLUMNS - columns
    assert not missing, f"model_channels 缺少 C1 字段: {sorted(missing)}"

    for col in ("upstream_max_concurrency", "upstream_max_rpm", "upstream_max_tpm"):
        nullable = await _one(
            migrated_url,
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_name = 'model_channels' AND column_name = :c",
            c=col,
        )
        assert nullable == "NO", f"{col} 允许为空：A4 禁止上游能力留空"


async def test_model_channels_seeded_with_a4_values(migrated_url: str) -> None:
    """门禁三：A4 初始两行，GLM-4.7-Flash 填 1、GLM-4-Flash-250414 填 30。

    按 ``lower(model)`` 匹配，因为路由（A11）用的是 API 侧的模型标识，而展示
    名可能带大小写差异；用模型名而不是主键或插入顺序来断言，才不会因为种子
    写法调整而误报。
    """
    rows = await _rows(
        migrated_url,
        "SELECT lower(model), upstream_max_concurrency, enabled FROM model_channels",
    )
    assert len(rows) == len(A4_EXPECTED_CONCURRENCY), f"A4 要求初始两行，实际 {len(rows)} 行"

    found = {model: (concurrency, enabled) for model, concurrency, enabled in rows}
    for model, expected in A4_EXPECTED_CONCURRENCY.items():
        assert model in found, f"A4 种子缺少通道 {model}，实际有 {sorted(found)}"
        concurrency, enabled = found[model]
        assert concurrency == expected, (
            f"{model} 的 upstream_max_concurrency 应为 {expected}，实际 {concurrency}"
        )
        assert enabled is True, f"{model} 初始应为 enabled，否则 A5 全局阀会算成 0"


async def test_channel_usage_tracks_queued_separately(migrated_url: str) -> None:
    """C1：``requests_queued`` 必须独立成列。

    A7 要求「本地预判拦下的记为 queued，不计入失败率、不触发熔断」。如果排队
    数与失败数混在一列，熔断率就被自己的限流污染 —— 这正是 A7 要防止的事，
    而它必须在表结构层面就无法混淆。
    """
    columns = await _columns(migrated_url, "channel_usage")
    missing = CHANNEL_USAGE_COLUMNS - columns
    assert not missing, f"channel_usage 缺少 C1 字段: {sorted(missing)}"
    assert "requests_queued" in columns and "requests_fail" in columns


async def test_channel_usage_unique_per_day_channel_model(migrated_url: str) -> None:
    """按天 × 通道 × model 聚合，所以这三元组必须唯一。

    没有这个约束，Celery 每小时落库的任务一旦重跑（I12 的断点续跑语义）就会
    插入重复行，用量统计随之翻倍，而 J9 的 429 率告警会基于错数据触发。
    """
    dup = await _one(
        migrated_url,
        """
        SELECT count(*) FROM pg_constraint c
          JOIN pg_class t ON t.oid = c.conrelid
         WHERE t.relname = 'channel_usage'
           AND c.contype IN ('u', 'p')
           AND (SELECT count(*) FROM unnest(c.conkey) AS k) = 3
        """,
    )
    assert dup >= 1, "channel_usage 缺少 (date, channel_id, model) 三元唯一约束"


# ---------------------------------------------------------------------------
# 门禁三：B 组账号与激活码
# ---------------------------------------------------------------------------


async def test_users_carries_role_password_hash_status(migrated_url: str) -> None:
    """B1：users 必须含 role / password_hash / status。

    ``role`` 是 I7 后台中间件守卫的唯一依据，``status`` 是 B1 的封禁位。这两列
    缺失会让后台权限退化成「每个 handler 自己判」，正是 I7 明令禁止的写法。
    """
    columns = await _columns(migrated_url, "users")
    for col in ("role", "password_hash", "status"):
        assert col in columns, f"B1 要求 users.{col} 存在"

    nullable = await _one(
        migrated_url,
        "SELECT is_nullable FROM information_schema.columns "
        "WHERE table_name = 'users' AND column_name = 'role'",
    )
    assert nullable == "NO", "B1 要求 role 非空"

    # role 的取值必须被 CHECK 约束锁死为 admin/user，否则任意字符串都能提权。
    allowed = await _one(
        migrated_url,
        """
        SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c
          JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
         WHERE c.conrelid = 'users'::regclass AND c.contype = 'c' AND a.attname = 'role'
        """,
    )
    assert allowed and "admin" in allowed and "user" in allowed, (
        f"users.role 的 CHECK 约束异常: {allowed}"
    )


async def test_users_has_username(migrated_url: str) -> None:
    """B1：users 必须含 username。

    现有表以 email 为身份主键，这是既有功能不能动的部分；但 B1 的字段清单里
    明确列了 username。两者并存：email 继续做唯一身份与登录凭证，username 做
    展示名，可空且唯一 —— 可空是必须的，否则既有账号（以及所有只用邮箱注册的
    账号）会因为 NOT NULL 而无法存在，那就破坏了现有注册流程。
    """
    columns = await _columns(migrated_url, "users")
    assert "username" in columns, "B1 要求 users.username 存在"
    assert "email" in columns, "email 是既有身份主键，不得在补 username 时被移除"

    row = await _one(
        migrated_url,
        "SELECT is_nullable FROM information_schema.columns "
        "WHERE table_name = 'users' AND column_name = 'username'",
    )
    assert row == "YES", "username 必须可空，否则既有账号与邮箱注册流程会被破坏"


async def test_activation_codes_carry_validity_window_and_space(migrated_url: str) -> None:
    """B2：activation_codes 必须能表达「批次 / 绑书或全站 / 有效期 / 限次 / 状态」。

    本项目的既有列已经覆盖了 B2 的大部分语义，只是命名不同，不能为了对齐字面
    就改名（那会破坏 code_pool_service 与 afdian / 支付回调等在用代码）：

    ============ ============================ =========================
    B2 字段      既有列                        说明
    ============ ============================ =========================
    批次         ``batch``                     完全对应
    max_uses     ``seats``                     每码可用次数
    used_count   ``seats_used``                已用次数
    valid_until  ``expire_at``                 兑换截止
    bound_user_id ``used_by_user_id``          绑定账号
    ============ ============================ =========================

    真正缺的只有两列，本测试就盯这两列：``space_id``（绑某本书还是全站）与
    ``valid_from``（生效起点）。缺 ``valid_from`` 的话，I17 的「有效期」表单
    只能表达截止、不能表达「下个月才生效」，运营就无法预生成下学期批次。
    """
    columns = await _columns(migrated_url, "activation_codes")
    for col in ("space_id", "valid_from"):
        assert col in columns, f"B2 要求 activation_codes.{col}"

    # 既有语义列必须仍在：补新列不能以删旧列为代价。
    for col in ("batch", "seats", "seats_used", "expire_at", "used_by_user_id", "status"):
        assert col in columns, f"既有列 {col} 消失了，本阶段破坏了现有功能"


async def test_activation_tables_exist(migrated_url: str) -> None:
    """B2 / B3：activation_codes 与 user_activations 都必须就位。"""
    for table in ("activation_codes", "user_activations"):
        assert await _table_exists(migrated_url, table), f"{table} 不存在"

    columns = await _columns(migrated_url, "user_activations")
    for col in ("user_id", "code_id", "space_id", "activated_at"):
        assert col in columns, f"B3 要求 user_activations.{col}"


async def test_activation_code_binds_to_a_space_or_whole_site(migrated_url: str) -> None:
    """B2：码必须能「绑定某本书或全站」，靠 ``space_id`` 可空表达。

    ``space_id`` 为 NULL 即全站码。这一列缺失的话，I17 的「绑定某本书还是全站」
    表单就没有落点，只能退化成全站码。
    """
    nullable = await _one(
        migrated_url,
        "SELECT is_nullable FROM information_schema.columns "
        "WHERE table_name = 'activation_codes' AND column_name = 'space_id'",
    )
    assert nullable == "YES", "B2 的全站码语义要求 activation_codes.space_id 可空"

    fk = await _one(
        migrated_url,
        """
        SELECT count(*) FROM pg_constraint c
          JOIN pg_class dst ON dst.oid = c.confrelid
         WHERE c.conrelid = 'activation_codes'::regclass
           AND c.contype = 'f' AND dst.relname = 'spaces'
        """,
    )
    assert fk == 1, "activation_codes.space_id 必须有指向 spaces 的外键"


async def test_duplicate_redemption_is_rejected(migrated_url: str) -> None:
    """B3：同一用户对同一码在同一本书只能兑换一次。

    这是数据库层的强制，不是服务层的一句 if：兑换是并发入口（两个请求同时提交
    同一个码），只有唯一约束能挡住第二个。

    **必须覆盖 ``space_id IS NULL`` 的全站码**。PostgreSQL 默认把 NULL 视为互不
    相等，一个普通的 UNIQUE(user_id, code_id, space_id) 会让全站码被同一用户
    无限次兑换 —— 约束看着在、实际形同虚设。这里直接插入两行 NULL 来验证。
    """
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            user_id = (
                await conn.execute(
                    text(
                        "INSERT INTO users (id, email, role, status) "
                        "VALUES (gen_random_uuid(), :email, 'user', 'active') RETURNING id"
                    ),
                    {"email": f"p11-{uuid.uuid4().hex[:12]}@example.com"},
                )
            ).scalar_one()
            code_id = (
                await conn.execute(
                    text(
                        "INSERT INTO activation_codes "
                        "(id, code_hash, code_prefix, batch, kind, seats, status, space_id) "
                        "VALUES (gen_random_uuid(), :h, 'P11TEST', 'p1-1', 'full', 5, "
                        "'available', NULL) RETURNING id"
                    ),
                    {"h": uuid.uuid4().hex},
                )
            ).scalar_one()

            insert = text(
                "INSERT INTO user_activations (id, user_id, code_id, space_id) "
                "VALUES (gen_random_uuid(), :u, :c, NULL)"
            )
            await conn.execute(insert, {"u": user_id, "c": code_id})

            with pytest.raises(IntegrityError):
                await conn.execute(insert, {"u": user_id, "c": code_id})
    finally:
        await engine.dispose()


async def test_same_code_in_different_spaces_is_allowed(migrated_url: str) -> None:
    """唯一约束不能过头：同一码绑不同书必须是两次合法兑换。

    与上一条配成一对。只测「重复被拒」不测「不同书被允许」，就无法区分
    「约束精确」和「约束过宽」—— 后者会让用户兑换第二本书时莫名失败，而
    那种 bug 在只测拒绝的用例下永远是绿的。
    """
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            user_id = (
                await conn.execute(
                    text(
                        "INSERT INTO users (id, email, role, status) "
                        "VALUES (gen_random_uuid(), :email, 'user', 'active') RETURNING id"
                    ),
                    {"email": f"p11-{uuid.uuid4().hex[:12]}@example.com"},
                )
            ).scalar_one()
            code_id = (
                await conn.execute(
                    text(
                        "INSERT INTO activation_codes "
                        "(id, code_hash, code_prefix, batch, kind, seats, status) "
                        "VALUES (gen_random_uuid(), :h, 'P11TEST', 'p1-1', 'full', 5, "
                        "'available') RETURNING id"
                    ),
                    {"h": uuid.uuid4().hex},
                )
            ).scalar_one()
            space_ids = [
                (
                    await conn.execute(
                        text(
                            "INSERT INTO spaces (id, name, slug, visibility) "
                            "VALUES (gen_random_uuid(), :n, :s, 'licensed') RETURNING id"
                        ),
                        {"n": f"书{i}", "s": f"p11-book-{uuid.uuid4().hex[:8]}"},
                    )
                ).scalar_one()
                for i in range(2)
            ]

            for space_id in space_ids:
                await conn.execute(
                    text(
                        "INSERT INTO user_activations (id, user_id, code_id, space_id) "
                        "VALUES (gen_random_uuid(), :u, :c, :s)"
                    ),
                    {"u": user_id, "c": code_id, "s": space_id},
                )
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 门禁四：learning_entries 与 highlights
# ---------------------------------------------------------------------------


async def test_learning_entries_columns(migrated_url: str) -> None:
    """C1：learning_entries 字段齐全，payload 必须是 jsonb。

    ``payload`` 用 jsonb 而非 text：D7 的费曼收尾清单与 E4 的逐题作答结果都是
    结构化数据，存成 text 就没法用 SQL 直接聚合，C8 的掌握度只能把整表捞进
    内存再算 —— 在 2GB 内存的机器上那是事故。
    """
    columns = await _columns(migrated_url, "learning_entries")
    missing = LEARNING_ENTRIES_COLUMNS - columns
    assert not missing, f"learning_entries 缺少 C1 字段: {sorted(missing)}"

    payload_type = await _one(
        migrated_url,
        "SELECT data_type FROM information_schema.columns "
        "WHERE table_name = 'learning_entries' AND column_name = 'payload'",
    )
    assert payload_type == "jsonb", f"payload 应为 jsonb，实际 {payload_type}"


async def test_learning_entries_is_append_only_shaped(migrated_url: str) -> None:
    """C1「只追加」在表结构上的落地：没有 updated_at。

    只追加不是注释里的一句愿望，而是**结构上无法表达修改**：没有 updated_at
    就没有「这条记录被改过」的位置。C6 的超限处理是「归档老条目」而不是改或删。

    v1.9 D3 起 ``deleted_at`` 是**账号清退**的逻辑删除标记（到期超 30 天未
    激活，同 highlights），属合规清退而非学习过程中的修改/撤回，与只追加
    不冲突——故本门禁只禁 updated_at，deleted_at 必须存在且可空。
    """
    columns = await _columns(migrated_url, "learning_entries")
    assert "updated_at" not in columns, "learning_entries 出现 updated_at，违反只追加"
    assert "deleted_at" in columns, "v1.9 D3 账号清退需要 deleted_at 逻辑删除标记"
    assert "created_at" in columns, "只追加表仍必须有 created_at 用于排序与归档"


async def test_highlights_columns(migrated_url: str) -> None:
    """C1：highlights 字段齐全。

    ``anchor_text`` + ``context_before`` + ``context_after`` + ``chapter_path``
    四件套是 I2 锚点回找的全部输入，且 I2 明令禁止字符位置与 DOM 坐标，所以
    这四列一个都不能少。``status`` 承载 active / mismatch 两态。
    """
    columns = await _columns(migrated_url, "highlights")
    missing = HIGHLIGHTS_COLUMNS - columns
    assert not missing, f"highlights 缺少 C1 字段: {sorted(missing)}"


async def test_user_state_indexes_cover_the_double_key(migrated_url: str) -> None:
    """C3：两张表都要有以 (user_id, space_id) 打头的索引。

    C3 规定所有用户态读写一律双键过滤。没有这个索引，「我的学习」页每次打开
    都是全表扫描 —— 而 C6 说单用户单书上限 300 条，全站 200 人就是 6 万行起步，
    在 2GB 内存的机器上全表扫描会直接把可用内存吃穿（J7 的 150MB 降级线）。

    注意这与「不进 GIN 链路」不矛盾：GIN 是全文检索与图谱的索引，双键过滤用的
    是普通 B-tree。门禁禁的是前者，C3 要求的是后者。
    """
    for table in USER_STATE_TABLES:
        leading = await _one(
            migrated_url,
            """
            SELECT count(*)
              FROM pg_index i
              JOIN pg_class ic ON ic.oid = i.indexrelid
              JOIN pg_class t  ON t.oid  = i.indrelid
              JOIN pg_am am    ON am.oid = ic.relam
             WHERE t.relname = :t
               AND am.amname = 'btree'
               AND (SELECT array_to_string(
                        array_agg(a.attname ORDER BY k.ord), ','
                    )
                    FROM unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
                    JOIN pg_attribute a
                      ON a.attrelid = i.indrelid AND a.attnum = k.attnum
                   ) LIKE 'user_id,space_id%'
            """,
            t=table,
        )
        assert leading >= 1, f"{table} 缺少以 (user_id, space_id) 打头的 B-tree 索引"


# ---------------------------------------------------------------------------
# 门禁五：两张用户态表不进检索与图谱链路（C2 / H4）
# ---------------------------------------------------------------------------


async def test_user_state_tables_have_no_triggers(migrated_url: str) -> None:
    """门禁二：两张用户态表上不存在任何触发器。

    只统计 ``NOT tgisinternal``：唯一约束与外键在 pg_trigger 里会留下内部触发器
    条目，那些是约束的实现细节，不是业务触发器，算进来会产生永久误报。

    正对照证明检测有效 —— 本项目 search_vector 用的是生成列而非触发器，所以
    这里改用「建一个真触发器再查」的方式自证，见
    :func:`test_trigger_detection_sql_is_effective`。
    """
    for table in USER_STATE_TABLES:
        count = await _one(
            migrated_url,
            """
            SELECT count(*)
              FROM pg_trigger tg
              JOIN pg_class c ON c.oid = tg.tgrelid
             WHERE c.relname = :t AND NOT tg.tgisinternal
            """,
            t=table,
        )
        assert count == 0, f"{table} 上存在 {count} 个触发器，违反 C2"


async def test_trigger_detection_sql_is_effective(migrated_url: str) -> None:
    """正对照：触发器检测 SQL 必须能查出真触发器。

    在临时 schema 里建一张表加一个触发器，用与上一条完全相同的查询去数。若这里
    数不出 1，说明上面那条「零触发器」断言是空转的，门禁等于没有。
    """
    probe = f"p11_probe_{uuid.uuid4().hex[:8]}"
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"CREATE TABLE {probe} (id int)"))
            await conn.execute(
                text(f"CREATE FUNCTION {probe}_fn() RETURNS trigger LANGUAGE plpgsql AS $$ "
                     "BEGIN RETURN NEW; END $$")
            )
            await conn.execute(
                text(f"CREATE TRIGGER {probe}_tg BEFORE INSERT ON {probe} "
                     f"FOR EACH ROW EXECUTE FUNCTION {probe}_fn()")
            )
            found = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM pg_trigger tg "
                        "JOIN pg_class c ON c.oid = tg.tgrelid "
                        "WHERE c.relname = :t AND NOT tg.tgisinternal"
                    ),
                    {"t": probe},
                )
            ).scalar_one()
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP TABLE IF EXISTS {probe} CASCADE"))
            await conn.execute(text(f"DROP FUNCTION IF EXISTS {probe}_fn() CASCADE"))
        await engine.dispose()

    assert found == 1, f"检测 SQL 失效：自建触发器应被数出 1 个，实际 {found}"


async def test_user_state_tables_have_no_gin_index(migrated_url: str) -> None:
    """门禁二：两张用户态表上不存在任何 GIN 索引。

    GIN 在本项目里就是全文检索与图谱那条链路（0002 建的
    ``ix_node_contents_search_vector`` 等）。用户态数据一旦挂上 GIN，就等于进了
    检索面 —— C2 与 I20 都明令后台与检索看不到用户的学习痕迹。
    """
    for table in USER_STATE_TABLES:
        count = await _one(
            migrated_url,
            """
            SELECT count(*)
              FROM pg_index i
              JOIN pg_class ic ON ic.oid = i.indexrelid
              JOIN pg_class t  ON t.oid  = i.indrelid
              JOIN pg_am am    ON am.oid = ic.relam
             WHERE t.relname = :t AND am.amname = 'gin'
            """,
            t=table,
        )
        assert count == 0, f"{table} 上存在 {count} 个 GIN 索引，违反 C2"

    # 正对照：内容表上确实有 GIN，证明上面的检测不是恒为 0。
    control = await _one(
        migrated_url,
        """
        SELECT count(*)
          FROM pg_index i
          JOIN pg_class ic ON ic.oid = i.indexrelid
          JOIN pg_class t  ON t.oid  = i.indrelid
          JOIN pg_am am    ON am.oid = ic.relam
         WHERE t.relname = 'node_contents' AND am.amname = 'gin'
        """,
    )
    assert control >= 1, "正对照失败：node_contents 上本该有 GIN 索引，检测 SQL 可能无效"


async def test_user_state_tables_have_no_tsvector_column(migrated_url: str) -> None:
    """C2：两张表不得有 tsvector 列 —— 那是 search_vector 的载体。"""
    for table in USER_STATE_TABLES:
        count = await _one(
            migrated_url,
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name = :t AND data_type = 'tsvector'",
            t=table,
        )
        assert count == 0, f"{table} 有 tsvector 列，违反 C2"

    # 正对照：node_contents.search_vector 确实是 tsvector。
    control = await _one(
        migrated_url,
        "SELECT data_type FROM information_schema.columns "
        "WHERE table_name = 'node_contents' AND column_name = 'search_vector'",
    )
    assert control == "tsvector", f"正对照失败：search_vector 应为 tsvector，实际 {control}"


async def test_search_vector_expression_ignores_user_state(migrated_url: str) -> None:
    """C2：生成列表达式与检索函数源码都不得提到两张用户态表。

    这是「不进 search_vector」最硬的证明：不是看有没有索引，而是看生成表达式与
    ``kb_*`` 函数体里有没有引用它们。索引可以后补，表达式一旦被改坏，用户的学习
    痕迹就会混进全站检索结果，而 I20 说那是纪律不是漏做。
    """
    expr = await _one(
        migrated_url,
        """
        SELECT pg_get_expr(ad.adbin, ad.adrelid)
          FROM pg_attrdef ad
          JOIN pg_attribute a ON a.attrelid = ad.adrelid AND a.attnum = ad.adnum
          JOIN pg_class c     ON c.oid = ad.adrelid
         WHERE c.relname = 'node_contents' AND a.attname = 'search_vector'
        """,
    )
    assert expr, "node_contents.search_vector 的生成表达式读不到，0002 可能被改坏"
    assert "kb_bigram_tokenize" in expr, f"正对照失败：表达式应含分词函数，实际 {expr}"
    for table in USER_STATE_TABLES:
        assert table not in expr, f"search_vector 生成表达式引用了 {table}"

    funcs = await _rows(
        migrated_url,
        "SELECT proname, prosrc FROM pg_proc WHERE proname LIKE 'kb\\_%'",
    )
    assert funcs, "正对照失败：读不到任何 kb_* 检索函数"
    for name, source in funcs:
        for table in USER_STATE_TABLES:
            assert table not in source, f"检索函数 {name} 的源码引用了 {table}"


async def test_content_pipeline_does_not_reference_user_state(migrated_url: str) -> None:
    """C2：没有任何外键指向这两张表，即它们不在图谱与版本链路上。

    links（图谱的边）与 node_versions（version_service）要卷入用户态数据，唯一
    的办法就是持有指向它的外键。断言入边为零，比逐个列举内容表更稳 —— 将来新增
    内容表也自动被覆盖。

    允许的方向是反过来的：highlights 持有指向 nodes 的外键（I2 的锚点要认节点），
    但 nodes 永远不知道谁在它身上画了线。这个单向性正是「不污染正文链路」。
    """
    for table in USER_STATE_TABLES:
        inbound = await _one(
            migrated_url,
            """
            SELECT count(*)
              FROM pg_constraint c
              JOIN pg_class dst ON dst.oid = c.confrelid
             WHERE c.contype = 'f' AND dst.relname = :t
            """,
            t=table,
        )
        assert inbound == 0, f"有 {inbound} 个外键指向 {table}，它已被卷入内容链路"

    # 正对照：links 确实持有指向 nodes 的外键，证明上面的查询不是恒为 0。
    control = await _one(
        migrated_url,
        """
        SELECT count(*)
          FROM pg_constraint c
          JOIN pg_class src ON src.oid = c.conrelid
          JOIN pg_class dst ON dst.oid = c.confrelid
         WHERE c.contype = 'f' AND src.relname = 'links' AND dst.relname = 'nodes'
        """,
    )
    assert control >= 1, "正对照失败：links 本该有指向 nodes 的外键，检测 SQL 可能无效"

    # highlights 反向引用 nodes 是允许且必要的（I2 锚点）。
    hl_fk = await _one(
        migrated_url,
        """
        SELECT count(*)
          FROM pg_constraint c
          JOIN pg_class src ON src.oid = c.conrelid
          JOIN pg_class dst ON dst.oid = c.confrelid
         WHERE c.contype = 'f' AND src.relname = 'highlights' AND dst.relname = 'nodes'
        """,
    )
    assert hl_fk == 1, "highlights 必须有指向 nodes 的外键，否则画线锚点认不到节点"


# ---------------------------------------------------------------------------
# 门禁六：纪律写死在迁移注释里
# ---------------------------------------------------------------------------


def _migrations_creating(table: str) -> list[Path]:
    """返回**创建**了 ``table`` 的迁移文件（用 op.create_table 定位，而非提及）。"""
    if not _VERSIONS_DIR.is_dir():
        return []
    out: list[Path] = []
    for path in sorted(_VERSIONS_DIR.glob("*.py")):
        body = path.read_text(encoding="utf-8")
        if table in _CREATE_TABLE_RE.findall(body):
            out.append(path)
    return out


def test_migration_comments_pin_the_discipline() -> None:
    """阶段要求：迁移注释里写死四条纪律与「只追加」。

    注释是唯一的长期护栏。将来有人给 learning_entries 加 GIN「顺便优化一下检索」
    时，挡在他面前的不是这条测试，而是迁移文件顶上那段写死的纪律 —— 测试只能
    在 CI 里报错，注释能在编辑器的当前屏里直接被人读到。

    只检查**创建这两张表的迁移**（0011），不检查任何提到它们的迁移：0010 出于
    fillfactor 取舍的对比会写到 learning_entries，但它跟这两张表无关，不该被要求
    写满纪律。
    """
    for table in USER_STATE_TABLES:
        files = _migrations_creating(table)
        assert files, f"没有任何迁移创建 {table}"
        for path in files:
            body = path.read_text(encoding="utf-8")
            missing = [kw for kw in DISCIPLINE_KEYWORDS if kw not in body]
            assert not missing, f"{path.name} 的注释缺少纪律关键词: {missing}"


def test_no_model_registers_user_state_into_search_or_version() -> None:
    """源码级护栏：检索与版本模块不得 import 或提到这两张表的模型。

    数据库层的断言证明「现在没接上」，这条证明「代码里也没有准备接上的引用」。
    两者互补：只查数据库，一个已经写好但尚未迁移的 join 会漏网；只查源码，
    一条手写 SQL 会漏网。
    """
    watch = (
        _BACKEND_DIR / "app" / "services" / "version_service.py",
        _BACKEND_DIR / "app" / "services" / "parse_pipeline.py",
    )
    for path in watch:
        if not path.is_file():
            continue
        body = path.read_text(encoding="utf-8")
        for token in ("LearningEntry", "Highlight", *USER_STATE_TABLES):
            assert token not in body, f"{path.name} 引用了 {token}，违反 C2"


#: 检索与图谱的真实实现文件。本项目没有 ``services/search/`` 子目录（交付计划里
#: 规划过，实际落地成了单文件），全文检索在 ``content.py`` 与 ``filter_service.py``，
#: 索引重建在 ``tasks/index_tasks.py``，图谱聚合在 ``content.py`` 与
#: ``parse_pipeline.py``。列成显式清单而不是扫目录：扫目录在文件改名后会静默
#: 变成空扫描，而空扫描永远通过 —— 那比没有测试更糟。
SEARCH_AND_GRAPH_MODULES: tuple[str, ...] = (
    "app/services/content.py",
    "app/services/filter_service.py",
    "app/services/parse_pipeline.py",
    "app/tasks/index_tasks.py",
    "app/db/functions.py",
)


def test_search_and_graph_modules_never_touch_user_state() -> None:
    """检索与图谱模块不得提到两张用户态表，也不得 import 它们的模型。

    数据库层断言证明「现在没接上」，这条证明「代码里也没有准备接上的引用」，
    两者互补：只查数据库，一段已写好但尚未迁移的 join 会漏网；只查源码，一条
    手写 SQL 会漏网。

    **清单必须全部存在**，否则测试会因为文件改名而静默失去覆盖面。这是把
    「扫不到就当通过」变成「扫不到就报错」。

    用 ``learning_entries`` / ``highlights`` 两个表名与 ``LearningEntry`` /
    ``Highlight`` 两个类名做匹配。已核实现有代码只用 ``highlighting``（小写、
    指搜索命中高亮）一词，不含 ``Highlight`` 类名，所以不会误报。
    """
    offenders: list[str] = []
    for rel in SEARCH_AND_GRAPH_MODULES:
        path = _BACKEND_DIR / rel
        assert path.is_file(), f"{rel} 不存在：清单已过期，本测试失去覆盖面"
        body = path.read_text(encoding="utf-8")
        for token in (*USER_STATE_TABLES, "LearningEntry", "Highlight"):
            if token in body:
                offenders.append(f"{rel}:{token}")
    assert not offenders, f"检索/图谱模块引用了用户态表: {offenders}"
