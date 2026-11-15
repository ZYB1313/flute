"""AI model channel registry, usage ledger, and the A4 seed rows.

AI 通道注册表与用量账本，并按 A4 种入初始两条通道。

首行刻意用英文：alembic 会把迁移 docstring 的首行当作 revision message 写进日志
（``Running upgrade ... -> 0010, <首行>``），而 ``test_migration_model_parity.py``
用平台 locale 编码（中文 Windows 上是 GBK）捕获这条子进程输出。中文首行会让它抛
``UnicodeDecodeError``（在 reader 线程里，表现为一个 pytest warning）。项目里所有
既有迁移首行都是英文，正是这个原因。正文继续用中文，因为那才是给人读的推理。

Revision ID: 0010_ai_model_channels
Revises: 0009_audit_action_enable_revoke
Create Date: 2026-11-09 00:00:00 UTC

建了什么
--------
1. ``model_channels`` —— 上游通道注册表，每个 Key 一行。含 A4 强制的三个上游真实
   能力字段 ``upstream_max_concurrency`` / ``upstream_max_rpm`` / ``upstream_max_tpm``。
2. ``channel_usage`` —— 按天 × 通道 × model 的用量账本，``requests_queued`` 独立成列。
3. A4 的初始两行种子数据。

A4 种子数值与依据（禁止猜大值，所以逐条写明来源）
------------------------------------------------
====================== ===================== ========= ========== ==========
name                   model                 并发       rpm        tpm
====================== ===================== ========= ========== ==========
GLM-4.7-Flash          glm-4.7-flash         **1**     60         100000
GLM-4-Flash-250414     glm-4-flash-250414    **30**    1800       500000
====================== ===================== ========= ========== ==========

* **并发数 1 与 30 是 A4 钉死的权威值**，不是推测：A4 原文「GLM-4.7-Flash 填 1 并发，
  GLM-4-Flash-250414 填 30 并发」，PROJECT_OVERVIEW §6 与之一致（4.7-Flash 官方限
  1 并发；4-Flash 30 并发 / 30 QPS）。阶段验收门禁第三条直接断言这两个数。
* **GLM-4-Flash-250414 的 rpm=1800** 由 PROJECT_OVERVIEW §6 记录的「30 QPS」换算
  得到（30 × 60 = 1800），是项目文档里的事实，不是猜的。
* **其余三项（4.7-Flash 的 rpm、两者的 tpm）官方未公开固定数字**。已核实智谱开放
  平台《速率限制》文档：它只说明「速率限制按用户权益等级与模型维度划分，不同模型
  设有独立并发上限」，具体数值要到控制台「速率限制」页按账号查看，文档没有给出
  可引用的固定 rpm/tpm。

  A4 规定「数值必须来自官方文档或控制台实测，禁止留空或猜大值」。在既无文档数值、
  又无法在迁移里做控制台实测的情况下，唯一符合 A4 精神的做法是填**偏小的保守值**，
  理由是这两个方向的代价不对称：

  * 填小了 → A6 的本地预判提前拦截，请求进自建队列，用户看到「正在排队」（A5）。
    这是设计内的正常行为，无数据损坏、无安全问题。
  * 填大了 → 请求真的打到上游吃 429，而 A7 明确区分「上游 429」与「本地预判拒绝」：
    上游 429 **会计入失败率并触发熔断**（A3）。等于用自己的错误数据把自己熔断。

  保守方向安全，且 A8 规定了自愈路径：「通道能力与官方公布值不符时，以首次探测到
  的真实 429 行为为准自动降档，并写日志提示我到后台改数」。所以初值偏保守会被自动
  修正，偏乐观则会持续造成故障。

  ⚠️ **这三项需要你用控制台实测值替换**，见本阶段交付的假设清单第 1 条。改法是在
  I16 的模型通道页改数（A13 要求阈值不改代码即可线上调整），不需要新迁移。

种子的幂等性
------------
用 ``WHERE NOT EXISTS`` 而不是 ``ON CONFLICT``：``model`` 上**没有**唯一约束（A13 与
C1 都要求同一 model 允许多行，多 Key 轮询），所以没有可用于 ON CONFLICT 的冲突目标。
以 ``name``（唯一约束所在列）判断存在性，重复执行不会产生第二行。

这让 down → up 循环与「已部署库再次执行」都安全，是阶段验收门禁第一条要求的。

为什么种子行不填 Key
--------------------
C7 要求 API Key 加密入库、前端永不出现 Key 与 base_url。明文 Key 只应存在于运营
在 I16「改 Key」表单提交的那一瞬间，绝不进迁移脚本 —— 迁移文件是提交进版本库的
文本，把 Key 写在这里等于把凭证提交进 Git。所以种子行的 ``base_url`` 与
``key_encrypted`` 都是空串，表示「登记了能力但尚未配置」。

⚠️ 网关阶段选通道时**必须跳过未配置 Key 的行**：拿空 Key 请求上游必然失败，而失败
会计入 ``fail_count``，连续 3 次就把一条本来健康的通道熔断了（A3）—— 自己把自己
关掉。这个判断属于网关阶段（W1：本阶段只建表）。

fillfactor=80（J5）
-------------------
J5 规定「高频写表 fillfactor=80」。``channel_usage`` 是本阶段唯一的高频**更新**表
（Celery 每小时 upsert 同一天同一行），留 20% 页内空间让 UPDATE 能走 HOT 路径、
不产生新元组版本，直接减少 WAL 与 vacuum 压力 —— 而 J5 同时要求 max_wal_size 收到
512MB 至 1GB，两者是配套的。

现在设是零成本（CREATE TABLE 的一个选项），上线后再改需要重写整张表，所以必须在
建表时就定下来。``model_channels`` 是低频表（运营手工维护），不设。

索引取舍
--------
只建两个索引，都不为报表而为热路径：

* ``ix_model_channels_model_enabled`` —— A11 的路由查询「按 model 找 enabled 通道」
  是**每次 AI 请求都要走**的路径。表虽只有几行，但单 worker + 2GB 内存的机器上，
  每请求一次全表扫描的累积成本不值得省。
* ``ix_channel_usage_date`` 与 ``ix_channel_usage_channel_date`` —— I16 的用量表按
  日期筛选，J9 的告警按天算 429 率。这张表会随时间线性增长（每天每通道每 model
  一行），一年后按 PROJECT_OVERVIEW §6 的两条通道算约 730 行，十年 7300 行，没有
  日期索引则每次告警计算都全表扫描。

刻意**不建** GIN 或任何全文索引：这两张表都不参与检索（C2 的纪律只约束
learning_entries 与 highlights，但这两张表同样没有检索需求）。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010_ai_model_channels"
down_revision: str | None = "0009_audit_action_enable_revoke"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: A4 的初始两行。数值依据见模块 docstring，改动前请先读那段。
#:
#: 顺序即展示顺序（I16 的表按 created_at 排）：费曼与命题优先用的 4.7-Flash 在前。
_A4_SEED: tuple[dict[str, object], ...] = (
    {
        "name": "GLM-4.7-Flash",
        "provider": "zhipu",
        "model": "glm-4.7-flash",
        "base_url": "",
        "key_encrypted": "",
        "upstream_max_concurrency": 1,
        "upstream_max_rpm": 60,
        "upstream_max_tpm": 100000,
        "weight": 10,
        "enabled": True,
        "health_score": 100,
    },
    {
        "name": "GLM-4-Flash-250414",
        "provider": "zhipu",
        "model": "glm-4-flash-250414",
        "base_url": "",
        "key_encrypted": "",
        "upstream_max_concurrency": 30,
        "upstream_max_rpm": 1800,
        "upstream_max_tpm": 500000,
        "weight": 10,
        "enabled": True,
        "health_score": 100,
    },
)


def upgrade() -> None:
    """建两张表、索引，并幂等种入 A4 的初始两行。"""
    # --- model_channels -----------------------------------------------------
    # 三个 upstream_max_* 字段 nullable=False：A4 明令「禁止留空或猜大值」，可空就
    # 等于允许留空，那 A5 的 min() 与 A6 的三维预判会拿到 None 而静默退化成「不限
    # 制」—— 那正是 429 的来源。缺数据时应该在迁移里报错，而不是让网关裸奔。
    op.create_table(
        "model_channels",
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("provider", sa.String(length=60), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("base_url", sa.String(length=400), nullable=False),
        sa.Column("key_encrypted", sa.String(length=1000), nullable=False),
        # 自设额度三列可空：空表示「不自设，直接用 upstream_max_* 扣 A6 的 20% 余量」。
        sa.Column("qps_limit", sa.Integer(), nullable=True),
        sa.Column("rpm_limit", sa.Integer(), nullable=True),
        sa.Column("tpm_limit", sa.Integer(), nullable=True),
        # 上游真实能力三列非空（A4）。
        sa.Column(
            "upstream_max_concurrency",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "upstream_max_rpm", sa.Integer(), server_default=sa.text("60"), nullable=False
        ),
        sa.Column(
            "upstream_max_tpm",
            sa.Integer(),
            server_default=sa.text("100000"),
            nullable=False,
        ),
        sa.Column("weight", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "health_score", sa.Integer(), server_default=sa.text("100"), nullable=False
        ),
        sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "success_count", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("fail_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_model_channels")),
        sa.UniqueConstraint("name", name=op.f("uq_model_channels_name")),
        comment="上游 AI 模型通道注册表（每 Key 一行）",
    )
    op.create_index(
        op.f("ix_model_channels_model"), "model_channels", ["model"], unique=False
    )
    op.create_index(
        "ix_model_channels_model_enabled",
        "model_channels",
        ["model", "enabled"],
        unique=False,
    )

    # --- channel_usage ------------------------------------------------------
    # fillfactor=80 见模块 docstring（J5）。
    op.create_table(
        "channel_usage",
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("channel_id", sa.Uuid(), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column(
            "requests_ok", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "requests_429", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "requests_fail", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        # A7 要求「本地预判拦下的记为 queued，不计入失败率、不触发熔断」。独立成列
        # 让这个区分在表结构层面就无法混淆 —— 混在一列的话，自己的限流会污染自己的
        # 熔断率，网关会在流量高峰把自己关掉。
        sa.Column(
            "requests_queued", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("tokens_in", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "tokens_out", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("p95_first_token_ms", sa.Integer(), nullable=True),
        sa.Column("avg_latency_ms", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["channel_id"],
            ["model_channels.id"],
            name=op.f("fk_channel_usage_channel_id_model_channels"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_channel_usage")),
        # Celery 每小时 upsert 同一天同一通道同一 model，靠这个约束幂等。少了它，
        # 任务重跑一次（I12 的断点续跑语义允许重跑）就会插入重复行，I16 的用量数字
        # 翻倍，J9 的「429 率 > 10%」告警基于错数据触发。
        sa.UniqueConstraint(
            "date",
            "channel_id",
            "model",
            name=op.f("uq_channel_usage_date_channel_model"),
        ),
        comment="AI 通道按天用量聚合（Celery 每小时落库）",
    )
    # J5 要求高频写表 fillfactor=80。
    #
    # 用 ALTER TABLE 而不是 create_table 的 postgresql_with 参数：本项目 SQLAlchemy
    # 2.0.54 的 postgresql 方言只为 **Index** 注册了 ``with`` 选项，Table 没有
    # （实测 dialect.construct_arguments 里 Table 只有 tablespace / partition_by /
    # with_oids / on_commit / inherits / using），传 postgresql_with 会直接抛
    # ArgumentError: Argument 'postgresql_with' is not accepted by dialect。
    #
    # 空表上执行是零成本的：fillfactor 只影响之后的写入布局，SET 不会重写已有页。
    # 必须在建表时就设 —— 上线后再改需要重写整张表（VACUUM FULL），而 J5 同时要求
    # max_wal_size 收到 512MB 至 1GB，重写产生的 WAL 正是它要避免的。
    op.execute("ALTER TABLE channel_usage SET (fillfactor = 80)")
    op.create_index("ix_channel_usage_date", "channel_usage", ["date"], unique=False)
    op.create_index(
        "ix_channel_usage_channel_date",
        "channel_usage",
        ["channel_id", "date"],
        unique=False,
    )

    # --- A4 种子 ------------------------------------------------------------
    # 幂等：以 name 判断存在性。不能用 ON CONFLICT，因为 model 上没有唯一约束
    # （A13 / C1 要求同一 model 允许多行），没有可用的冲突目标。
    for row in _A4_SEED:
        op.execute(
            sa.text(
                """
                INSERT INTO model_channels (
                    id, name, provider, model, base_url, key_encrypted,
                    upstream_max_concurrency, upstream_max_rpm, upstream_max_tpm,
                    weight, enabled, health_score, success_count, fail_count
                )
                SELECT
                    gen_random_uuid(), :name, :provider, :model, :base_url, :key_encrypted,
                    :upstream_max_concurrency, :upstream_max_rpm, :upstream_max_tpm,
                    :weight, :enabled, :health_score, 0, 0
                WHERE NOT EXISTS (
                    SELECT 1 FROM model_channels WHERE name = :name
                )
                """
            ).bindparams(**row)
        )


def downgrade() -> None:
    """按依赖反序删除两张表。

    ``channel_usage`` 先删：它持有指向 ``model_channels`` 的外键。虽然 FK 是
    CASCADE，但先删子表能避免依赖级联行为 —— 显式顺序在 down 脚本里永远更安全，
    因为 downgrade 常常在数据已经不符合预期时才被执行。

    用量历史随表消失。这是可接受的：``channel_usage`` 是派生的聚合账本，源头是
    网关的运行时计数（Redis），表没了重新跑一段时间就能再聚合出来；而 A3 的熔断
    状态本来就在 Redis 与进程内，不在这里。
    """
    op.drop_index("ix_channel_usage_channel_date", table_name="channel_usage")
    op.drop_index("ix_channel_usage_date", table_name="channel_usage")
    op.drop_table("channel_usage")

    op.drop_index("ix_model_channels_model_enabled", table_name="model_channels")
    op.drop_index(op.f("ix_model_channels_model"), table_name="model_channels")
    op.drop_table("model_channels")
