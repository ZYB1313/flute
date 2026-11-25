"""Credits currency, product dimension on orders, and the manual-pay channel.

Revision ID: 0024_credits_and_shop
Revises: 0023_self_build_tables
Create Date: 2026-11-24

============================================================================
为什么把「页数」换成 Credits
============================================================================

v1.3 用页数计量自建库。这只够一个功能用：将来任何第二个付费功能（更长的费曼
会话、导出、更大上传）都得各自再加一个计数器、一个商品、一套退款规则，用户面前
会出现三个互不相干的余额。

Credits 把**买什么**和**花在哪**分开：购买永远加 Credits，各功能自己声明单价，
换算率放配置里。于是「页数」变成一个**派生视图**（``quota_view`` 仍按页返回，
既有前端语义不变），而账本只有一份。

============================================================================
存量数据怎么迁
============================================================================

``parse_quotas`` 里已有真实用户数据（终身授予/赠额/已用/本月）。**不能丢**，
所以本迁移按 ``credits_per_page`` 默认 10 逐行折算：

    balance      = (lifetime_pages + bonus_pages - used_pages) * 10
    granted_total= (lifetime_pages + bonus_pages) * 10
    spent_total  = used_pages * 10
    month_spent  = month_pages * 10

并为每个账户写一条 ``migration_seed`` 流水，使「余额 = 流水之和」这条不变量
从第一天就成立（有专门测试校验）。``parse_quotas`` 表**保留不删**：它是历史
审计凭据，且 downgrade 要能还原。

============================================================================
三渠道齐备缺的两块地基
============================================================================

1. ``payment_orders`` 没有商品维度：现在金额取单一 ``hupijiao_price``，只能卖
   一种东西。加 ``product_id`` / ``credits_amount`` / ``user_id``，让「卖 Credits
   套餐」与「卖激活码」共用同一条下单→回调→幂等链路。
2. 自有收款码（ICP 备案后）**没有支付回调能力**，只能人工核销。故
   ``PaymentChannel`` 加 ``manual``、``PaymentOrderStatus`` 加 ``pending_manual``。
   这两个是 **CHECK 约束**，必须 DROP+ADD（项目已有踩坑记录：只改 Python 枚举
   不改 CHECK，写入会被数据库拒绝）。新集合是旧集合的超集，不改写任何存量行。

``user_id`` 可空：买激活码时用户还没有账号，买 Credits 套餐时已登录。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0024_credits_and_shop"
down_revision: str | None = "0023_self_build_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Must match ``DEFAULT_CREDITS_PER_PAGE`` at the time of this revision. A literal
#: on purpose: importing the live constant would let a later rate change silently
#: rewrite what this historical migration computed.
_RATE = 10

_CHANNEL_OLD = ("hupijiao", "afdian")
_CHANNEL_NEW = ("hupijiao", "afdian", "manual")
_STATUS_OLD = ("pending", "paid", "cancelled")
_STATUS_NEW = ("pending", "paid", "cancelled", "pending_manual")


def _sql_in(values: tuple[str, ...]) -> str:
    """Render a CHECK IN list from literals defined in this file."""
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    """Create the wallet + ledger, seed from pages, and widen orders."""
    op.create_table(
        "credit_accounts",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("balance", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "granted_total", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "spent_total", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "month_spent", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("month_key", sa.String(length=7), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_credit_accounts_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_credit_accounts")),
        sa.UniqueConstraint("user_id", name="uq_credit_accounts_user_id"),
        comment="用户 Credits 余额（平台通用货币）",
    )

    op.create_table(
        "credit_transactions",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("delta", sa.Integer(), nullable=False),
        sa.Column("balance_after", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=40), nullable=False),
        sa.Column("ref_key", sa.String(length=120), nullable=False),
        sa.Column("detail", sa.JSON(), server_default=sa.text("'{}'"), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_credit_transactions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_credit_transactions")),
        sa.UniqueConstraint("user_id", "ref_key", name="uq_credit_tx_user_ref"),
        comment="Credits 流水（只追加，不修改不删除）",
    )
    op.create_index(
        "ix_credit_tx_user_created",
        "credit_transactions",
        ["user_id", "created_at"],
        unique=False,
    )

    # ---- Seed wallets from the existing page ledger -------------------------
    # Done in SQL so it works on a database with real users, not just an empty one.
    # gen_random_uuid() is built in on PG13+; the deployment is PG16.
    # The rate is a BOUND PARAMETER, not interpolated text: same result, and no
    # string-built SQL for a scanner (or a future editor) to worry about.
    op.execute(
        sa.text(
            """
            INSERT INTO credit_accounts
                (id, user_id, balance, granted_total, spent_total, month_spent,
                 month_key, created_at, updated_at)
            SELECT
                gen_random_uuid(),
                q.user_id,
                GREATEST(0, (q.lifetime_pages + q.bonus_pages - q.used_pages)) * :rate,
                (q.lifetime_pages + q.bonus_pages) * :rate,
                q.used_pages * :rate,
                q.month_pages * :rate,
                to_char(q.month_key, 'YYYY-MM'),
                now(), now()
            FROM parse_quotas q
            WHERE NOT EXISTS (
                SELECT 1 FROM credit_accounts c WHERE c.user_id = q.user_id
            )
            """
        ).bindparams(rate=_RATE)
    )
    # One opening ledger row per wallet, so balance == SUM(delta) holds from day one.
    op.execute(
        sa.text(
            """
            INSERT INTO credit_transactions
                (id, user_id, delta, balance_after, reason, ref_key, detail,
                 created_at, updated_at)
            SELECT
                gen_random_uuid(),
                c.user_id,
                c.granted_total - c.spent_total,
                c.balance,
                'migration_seed',
                'migration:0024',
                '{}'::json,
                now(), now()
            FROM credit_accounts c
            WHERE NOT EXISTS (
                SELECT 1 FROM credit_transactions t
                WHERE t.user_id = c.user_id AND t.ref_key = 'migration:0024'
            )
            """
        )
    )

    # ---- Orders gain a product dimension -----------------------------------
    op.add_column(
        "payment_orders",
        sa.Column("product_id", sa.String(length=40), nullable=False, server_default="licence"),
    )
    op.add_column(
        "payment_orders",
        sa.Column("credits_amount", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "payment_orders",
        sa.Column("user_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_payment_orders_user_id_users"),
        "payment_orders",
        "users",
        ["user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_payment_orders_user_product",
        "payment_orders",
        ["user_id", "product_id"],
        unique=False,
    )

    # ---- Widen the two CHECK constraints (superset; no row rewrite) ---------
    op.drop_constraint("paymentchannel_enum", "payment_orders", type_="check")
    op.create_check_constraint(
        "paymentchannel_enum",
        "payment_orders",
        f"channel IN ({_sql_in(_CHANNEL_NEW)})",
    )
    op.drop_constraint("paymentorderstatus_enum", "payment_orders", type_="check")
    op.create_check_constraint(
        "paymentorderstatus_enum",
        "payment_orders",
        f"status IN ({_sql_in(_STATUS_NEW)})",
    )
    # payment_callbacks.channel uses the SAME enum. Widening only the orders table
    # left the callback table rejecting 'manual' — caught by the enum-parity gate,
    # which is exactly what that gate exists for.
    op.drop_constraint("paymentchannel_enum", "payment_callbacks", type_="check")
    op.create_check_constraint(
        "paymentchannel_enum",
        "payment_callbacks",
        f"channel IN ({_sql_in(_CHANNEL_NEW)})",
    )


def downgrade() -> None:
    """Narrow the CHECKs back, drop order columns, then the wallet tables.

    Rows using the new enum values would violate the restored CHECK, so they are
    normalised first (manual -> afdian is wrong semantically, hence those orders
    are cancelled instead of relabelled).
    """
    op.execute(
        sa.text(
            "UPDATE payment_orders SET status = 'cancelled' "
            "WHERE status = 'pending_manual'"
        )
    )
    op.execute(
        sa.text(
            "UPDATE payment_orders SET status = 'cancelled', channel = 'hupijiao' "
            "WHERE channel = 'manual'"
        )
    )
    op.drop_constraint("paymentorderstatus_enum", "payment_orders", type_="check")
    op.create_check_constraint(
        "paymentorderstatus_enum",
        "payment_orders",
        f"status IN ({_sql_in(_STATUS_OLD)})",
    )
    op.drop_constraint("paymentchannel_enum", "payment_orders", type_="check")
    op.create_check_constraint(
        "paymentchannel_enum",
        "payment_orders",
        f"channel IN ({_sql_in(_CHANNEL_OLD)})",
    )
    op.execute(
        sa.text("DELETE FROM payment_callbacks WHERE channel = 'manual'")
    )
    op.drop_constraint("paymentchannel_enum", "payment_callbacks", type_="check")
    op.create_check_constraint(
        "paymentchannel_enum",
        "payment_callbacks",
        f"channel IN ({_sql_in(_CHANNEL_OLD)})",
    )
    op.drop_index("ix_payment_orders_user_product", table_name="payment_orders")
    op.drop_constraint(
        op.f("fk_payment_orders_user_id_users"), "payment_orders", type_="foreignkey"
    )
    op.drop_column("payment_orders", "user_id")
    op.drop_column("payment_orders", "credits_amount")
    op.drop_column("payment_orders", "product_id")
    op.drop_index("ix_credit_tx_user_created", table_name="credit_transactions")
    op.drop_table("credit_transactions")
    op.drop_table("credit_accounts")
