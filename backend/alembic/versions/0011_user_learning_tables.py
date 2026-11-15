"""Account extension, redemption ledger, and the two user-state tables.

账号扩展、兑换账本，以及两张用户态表（learning_entries / highlights）。

首行刻意用英文，理由见 0010 同段注释：alembic 把 docstring 首行当日志 message，
而既有 parity 测试用 GBK 捕获子进程输出，中文首行会触发 UnicodeDecodeError 告警。

Revision ID: 0011_user_learning_tables
Revises: 0010_ai_model_channels
Create Date: 2026-11-09 00:00:00 UTC

============================================================================
纪律（写死在这里，改本文件前请先读完这一段）
============================================================================

``learning_entries`` 与 ``highlights`` 是**用户态数据**，以下四条是纪律而非漏做
（I20 用了同样的措辞来描述后台「永远看不到」的内容清单）：

1. **不进 search_vector。** 两张表不得有 tsvector 列；``node_contents.search_vector``
   的生成表达式与所有 ``kb_*`` 检索函数（0002 建立）不得引用它们。全文检索面是全站
   共享的，用户 A 的错题或批注一旦进入检索，就会出现在用户 B 的搜索结果里 —— 而
   I6 要求画线一律带 user_id 过滤、越权 403，I20 规定后台永远看不到用户学习记录。
   检索面无法按用户隔离，所以只能从结构上禁止。

2. **不进 links 图谱。** 不得有任何外键**指向**这两张表，否则 ``links`` 可以把错题
   或画线当成图谱节点，用户的私有数据就会出现在图谱页与标签计数里（H5 的隔离测试
   会直接判失败）。允许的方向是反过来的：``highlights.node_id`` 指向 ``nodes``
   （I2 的锚点必须认得节点），但 ``nodes`` 永远不知道谁在它身上画了线。这个单向性
   就是「不污染正文链路」。

3. **不进 Redis。** H4 明令这两张表不进缓存。缓存键若不含 user_id 就会串号（H4 的
   前半句），而这两张表恰恰全是用户态数据。C8 要求「我的学习」页由查询实时聚合渲染
   —— 有 (user_id, space_id) 复合索引的实时聚合是廉价的，缓存反而带来串号风险与
   常驻内存占用，而 J7 规定可用内存低于 150MB 就要降级。

4. **不进 version_service。** J5 规定「两张用户态表永不进版本表」。错题与画线存成
   3 个历史版本毫无意义，只会白占 J10 磁盘预算里 PG 那 3GB 的份额。

5. **绝不写入原书正文**（C2）。这两张表与 ``nodes`` / ``node_contents`` 之间不存在
   任何写路径；画线是对正文的**引用**（锚点四要素），不是对正文的修改。

``learning_entries`` 额外一条：**只追加**（C1）。结构上强制 —— 该表没有
``updated_at`` 也没有 ``deleted_at``，所以「修改一条学习记录」在物理上无处可写。
C6 的超限处理是「归档老条目」而非改或删，与此一致。

``tests/test_stage_p1_1_tables.py`` 对上述每条都有断言，且每条「不存在 X」的断言都
配了正对照（证明检测 SQL 本身有效，不会因为写坏了而恒返回 0）。

============================================================================
建了什么
============================================================================

1. ``users.username`` —— B1 要求的字段。可空且唯一，理由见下。
2. ``activation_codes.space_id`` 与 ``valid_from`` —— B2 要求的「绑定某本书或全站」
   与「有效期」起点。
3. ``user_activations`` —— B3 的兑换事件账本，含防重复兑换的唯一约束。
4. ``learning_entries`` —— C1 的学习记录（只追加）。
5. ``highlights`` —— C1 的画线与批注。

============================================================================
向后兼容：为什么每一列都可空
============================================================================

本阶段只建表（W1），不改任何既有流程。三处对**已有表**的改动全部可空、无默认值
回填，所以：

* 既有账号（邮箱注册的、seed 出来的管理员）不会因为 ``username`` NOT NULL 而失效；
* 既有激活码不会因为缺 ``space_id`` 而失效，``is_redeemable`` 的行为一字不改 ——
  这个 property 驱动着支付池的分配决策，在建表阶段改动它会影响线上支付行为；
* ``valid_from`` 为 NULL 语义即「立即生效」，正是所有既有码现在的行为。

``users.username`` 用「唯一且可空」而非「唯一且非空」：PostgreSQL 默认把 NULL 视为
互不相等，所以这正好表达「填了就不得撞名，没填的人随便多少个」。这是想要的语义，
**不需要** NULLS NOT DISTINCT（那个特性是给 ``user_activations`` 用的，那里恰恰需要
NULL 相等 —— 见下）。

============================================================================
B2 字段对照：为什么不是全部新建
============================================================================

B2 列了 11 个字段，本项目既有 ``activation_codes`` 已覆盖其中 9 个，只是命名不同：

============= ===================== =========================================
B2 字段       既有列                说明
============= ===================== =========================================
code_hash     ``code_hash``         完全对应，只存哈希不存明文（B2）
批次          ``batch``             完全对应
max_uses      ``seats``             每码可用次数
used_count    ``seats_used``        已用次数
valid_until   ``expire_at``         兑换截止
bound_user_id ``used_by_user_id``   绑定账号
status        ``status``            0005 建的池状态枚举
created_at    ``created_at``        完全对应
revoked_at    ``revoked_at``        完全对应
============= ===================== =========================================

**刻意不改名对齐 B2 的字面用词**：``seats`` / ``seats_used`` 正被
``code_pool_service``、afdian webhook 与支付回调读写，改名会破坏在跑的支付流程，
而 B2 关心的是语义齐备，不是列名字面。真正缺的只有两列（``space_id`` /
``valid_from``），本迁移只补这两列。

============================================================================
user_activations 的唯一约束：NULLS NOT DISTINCT 是全部意义所在
============================================================================

B3 要求「加唯一约束防重复兑换」。朴素的 ``UNIQUE(user_id, code_id, space_id)``
**挡不住全站码**：PostgreSQL 默认语义是「NULL 与 NULL 不相等」，而全站码的
``space_id`` 正是 NULL（B2 的「绑定 space_id 或全站」），所以同一个用户可以无限次
插入 ``(u, c, NULL)`` —— 约束看着在、实际形同虚设，而全站码恰恰是 I17 表单里最常用
的选项之一。

``NULLS NOT DISTINCT``（PostgreSQL 15+，本项目实测 16.15）把 NULL 视为相等，才真正
挡住。测试直接插入两行 ``space_id=NULL`` 来验证行为，而不是只读约束定义 —— 因为
「定义看着对而行为不对」正是这个特性的经典陷阱。

启用 NULLS NOT DISTINCT 后有个连带后果，它决定了 ``code_id`` 必须 NOT NULL：
任何可空列都会参与相等判定。若 ``code_id`` 可空且 FK 用 ``SET NULL``，那么码被删后
多行会变成 ``(user, NULL, space)`` 而互相冲突，用户第二次兑换同一本书会莫名失败 ——
一个只在删码后出现、报错信息（唯一约束冲突）与真实原因完全无关的 bug。所以
``code_id`` 设 NOT NULL，FK 动作相应改为 CASCADE（NOT NULL 与 SET NULL 互斥）。

为什么还要独立主键：B3 只列了四字段没列 ``id``，但复合主键 ``(user_id, code_id,
space_id)`` 在这里**不合法** —— 主键列不允许 NULL，而 ``space_id`` 必须可空才能表达
全站码。所以用独立 UUID 主键，唯一性交给显式唯一约束。

============================================================================
索引与 fillfactor
============================================================================

两张用户态表各建一个 (user_id, space_id) 打头的**复合** B-tree 索引（C3 要求所有
用户态读写一律双键过滤）。刻意不用两个单列索引：查询永远是「某用户在某本书里」，
单列索引会让 PG 走 bitmap and，按 C6（单用户单书 300 条）× PROJECT_OVERVIEW §7
（200 人）算是 6 万行起步，在 J7 的 150MB 降级线附近，慢查询吃掉的正是那块内存。

这与纪律 1（不进 GIN 链路）不矛盾：GIN 是全文检索与图谱的索引类型，这里是普通
B-tree，只服务双键等值过滤，不参与任何检索面。

``fillfactor=80``（J5 要求高频写表如此）：
* ``highlights`` 是**真正受益**的那张 —— ``status`` 会在 active 与 mismatch 之间翻转
  （I2 的回找与恢复），留 20% 页内空间让 UPDATE 走 HOT 路径、不产生新元组版本，直接
  减少 WAL 与 vacuum 压力，而 J5 同时要求 max_wal_size 收到 512MB 至 1GB，两者配套。
* ``learning_entries`` 是只追加表，严格说 HOT 收益有限（没有 UPDATE）。仍按 J5 的
  规则设 80：J5 是硬约束，且 C6 的「归档老条目」在实现上很可能不是 DELETE 而是打
  标记或搬到归档表，届时会有 UPDATE。多花的 20% 空间按 C6 上限算是每用户每书
  300 行的 20%，在 J10 的 3GB PG 预算里可忽略。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0011_user_learning_tables"
down_revision: str | None = "0010_ai_model_channels"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# ---------------------------------------------------------------------------
# 枚举取值清单。必须与 app/models/enums.py 的声明顺序一致 ——
# tests/test_migration_model_parity.py 会拿迁移后库里的 CHECK 约束与模型声明的
# 成员集合逐列比对，多一个少一个都判失败。
#
# 约束「名字组件」而非渲染后的名字：项目 naming_convention 是
# ck_%(table_name)s_%(constraint_name)s（见 app/db/base.py），所以传
# "entrytype_enum" 会渲染成 ck_learning_entries_entrytype_enum，与 str_enum 在
# 模型里给出的名字一致。传已渲染的全名会破坏这一点，且失败是静默的
# （列会接受任意字符串），正是 0005 注释里警告过的坑。
# ---------------------------------------------------------------------------

#: :class:`~app.models.enums.EntryType` 的成员值。
_ENTRY_TYPE_VALUES: tuple[str, ...] = (
    "weakness",
    "concept",
    "quiz",
    "feynman",
    "widget_quiz",
)

#: :class:`~app.models.enums.HighlightStatus` 的成员值。
_HIGHLIGHT_STATUS_VALUES: tuple[str, ...] = ("active", "mismatch")


def upgrade() -> None:
    """扩展账号表，建兑换账本与两张用户态表。"""
    # --- B1: users.username -------------------------------------------------
    # 可空 + 唯一。既有账号全部落在 NULL，注册流程一字不改。
    op.add_column("users", sa.Column("username", sa.String(length=120), nullable=True))
    op.create_unique_constraint(op.f("uq_users_username"), "users", ["username"])

    # --- B2: activation_codes.space_id / valid_from --------------------------
    op.add_column(
        "activation_codes", sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("activation_codes", sa.Column("space_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_activation_codes_space_id_spaces"),
        "activation_codes",
        "spaces",
        ["space_id"],
        ["id"],
        # CASCADE 而非 SET NULL：绑定某本书的码，书没了就失去了定义它的东西。SET NULL
        # 会把它**静默扩大成全站码** —— 授予比运营当初授权的更多访问权，方向恰好反了。
        ondelete="CASCADE",
    )
    op.create_index(
        op.f("ix_activation_codes_space_id"), "activation_codes", ["space_id"], unique=False
    )

    # --- B3: user_activations ------------------------------------------------
    op.create_table(
        "user_activations",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_id", sa.Uuid(), nullable=False),
        sa.Column("space_id", sa.Uuid(), nullable=True),
        sa.Column(
            "activated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_activations_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["code_id"],
            ["activation_codes.id"],
            name=op.f("fk_user_activations_code_id_activation_codes"),
            # NOT NULL + CASCADE 是配套的，理由见模块 docstring 的 NULLS NOT DISTINCT 段。
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["space_id"],
            ["spaces.id"],
            name=op.f("fk_user_activations_space_id_spaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_activations")),
        # B3 的「唯一约束防重复兑换」。NULLS NOT DISTINCT 让全站码（space_id IS NULL）
        # 也受约束，否则形同虚设 —— 详见模块 docstring。
        sa.UniqueConstraint(
            "user_id",
            "code_id",
            "space_id",
            name=op.f("uq_user_activations_user_code_space"),
            postgresql_nulls_not_distinct=True,
        ),
        comment="激活码兑换事件账本（每用户可多行）",
    )
    op.create_index(
        "ix_user_activations_user_space", "user_activations", ["user_id", "space_id"], unique=False
    )
    # B2 的限次使用与 I17 的批次「已用数 / 总数」。虽然 activation_codes.seats_used
    # 也记这个数，但那是可被并发写坏的计数器，本索引让运营能随时用 count(*) 核对真实值。
    op.create_index(
        "ix_user_activations_code", "user_activations", ["code_id", "activated_at"], unique=False
    )

    # --- C1: learning_entries（只追加）---------------------------------------
    # 刻意不含 updated_at 与 deleted_at：这是「只追加」在结构上的落地，不是遗漏。
    op.create_table(
        "learning_entries",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("space_id", sa.Uuid(), nullable=False),
        sa.Column("chapter", sa.String(length=500), nullable=True),
        sa.Column(
            "entry_type",
            sa.Enum(
                *_ENTRY_TYPE_VALUES,
                name="entrytype_enum",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("concept_name", sa.String(length=200), nullable=True),
        # severity 刻意是普通 VARCHAR 而非带 CHECK 的枚举：它的值来自**模型输出**
        # （D7 的费曼收尾清单），比审计动词更容易出现集合外的值。若数据库有 CHECK，
        # 模型某次把「含糊」写成「表述含糊」的后果不是这条记录分类失败，而是整个请求
        # 500（且违反 K4 的「错误提示人话化」）。取值校验放在服务层，那里能按 D7
        # 要求「记日志并重试一次格式纠正」，重试失败也只是这一条降级，不会炸请求。
        # 本项目已吃过同类亏：audit_logs.action 是 VARCHAR + CHECK，加枚举成员而忘配
        # 迁移时，拒绝发生在调用方事务内，会连带回滚整个请求。
        sa.Column("severity", sa.String(length=24), nullable=True),
        # 不加 ::jsonb cast：那是 PostgreSQL 专有语法，SQLite 会以 unrecognized token
        # 拒绝，进而让整个测试套件的 create_all 失败。不加 cast 时 PostgreSQL 会从列
        # 类型推断出 jsonb（既有 frontmatters.data 已实测确认），SQLite 当普通字符串。
        #
        # with_variant(JSONB) 是必须的，不能只写 sa.JSON()：模型的 JsonDict 是
        # JSON().with_variant(JSONB, "postgresql")，而 sa.JSON() 在 PostgreSQL 上落成
        # `json` 而非 `jsonb` —— 那样 C8 的掌握度聚合无法用 GIN/jsonb 路径，且
        # tests/test_stage_p1_1_tables.py 会断言 data_type='jsonb' 而失败。既有 0001
        # 的每一处 json 列都是这个写法，保持一致。
        sa.Column(
            "payload",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("tokens_used", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_learning_entries_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["space_id"],
            ["spaces.id"],
            name=op.f("fk_learning_entries_space_id_spaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_learning_entries")),
        comment="用户学习记录（只追加）；不进检索/图谱/缓存/版本链路",
    )
    # J5 要求高频写表 fillfactor=80。用 ALTER TABLE 而非 create_table 的
    # postgresql_with：本项目 SQLAlchemy 2.0.54 的 postgresql 方言只为 Index 注册了
    # ``with`` 选项，Table 没有，传 postgresql_with 会抛 ArgumentError（详见 0010 的
    # 同段注释）。空表上执行零成本：fillfactor 只影响之后的写入布局，SET 不重写已有页。
    #
    # learning_entries 是只追加表，严格说 HOT 收益有限（没有 UPDATE），仍按 J5 设 80：
    # J5 是硬约束，且 C6 的「归档老条目」在实现上很可能不是 DELETE 而是打标记或搬到
    # 归档表，届时会有 UPDATE。多花的 20% 空间按 C6 上限算是每用户每书 300 行的 20%，
    # 在 J10 的 3GB PG 预算里可忽略。
    op.execute("ALTER TABLE learning_entries SET (fillfactor = 80)")
    # C3 的双键过滤主索引。
    op.create_index(
        "ix_learning_entries_user_space_created",
        "learning_entries",
        ["user_id", "space_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_learning_entries_concept_name"),
        "learning_entries",
        ["concept_name"],
        unique=False,
    )
    # C8 的薄弱概念清单：部分索引只覆盖 weakness 类，体积不随错题总数增长。
    op.create_index(
        "ix_learning_entries_weak_concept",
        "learning_entries",
        ["user_id", "concept_name"],
        unique=False,
        postgresql_where=sa.text("entry_type = 'weakness'"),
    )

    # --- C1: highlights ------------------------------------------------------
    # 刻意不含 updated_at：C1 只列了 created_at。本表的更新只发生在 status 一列，
    # 而 I2 关心的是「锚点还找不找得到」，不是「这行什么时候被动过」。
    op.create_table(
        "highlights",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("space_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False),
        # I2 要求锚点 = node_id + anchor_text + 前后各 50 字上下文 + **落库时固化的**
        # chapter_path。刻意冗余存一份而不读取时从 nodes.path 现算：现算的话文档被
        # 移动或改名后用户看到的章节会变成新位置，而 I2 的 mismatch 判定需要拿落库
        # 当时的位置与现在比对才能得出「原文已变动」，现算会让该判定恒真或恒假。
        sa.Column("chapter_path", sa.String(length=500), nullable=False),
        # I2 的锚点文本（F6 要求归一化后的纯文本，LaTeX 源码归一化后参与匹配）。
        sa.Column("anchor_text", sa.Text(), nullable=False),
        # 前后上下文各 50 字，列宽 200 留余量：中英混排与 LaTeX 归一化后 50「字」可能
        # 展开成更多字符，而截断上下文会让编辑距离消歧失效（上下文越短，同章内重复句
        # 越难区分）。200 字符在 UTF-8 下最多 800 字节，对 J10 的磁盘预算可忽略。
        #
        # 不设 server_default，与模型保持一致：空串默认值由 ORM 侧的 default="" 提供
        # （见 app/models/highlight.py）。迁移与模型在「谁负责给默认值」上必须一致，
        # 否则 create_all 建的测试库与迁移建的生产库行为会有细微差别 —— 那种差别只在
        # 绕过 ORM 的写入路径上暴露，而绕过 ORM 的写入（脚本、psql）恰恰是最需要
        # 明确默认值的地方。
        sa.Column("context_before", sa.String(length=200), nullable=False),
        sa.Column("context_after", sa.String(length=200), nullable=False),
        # 与 anchor_text 分列：anchor_text 是**用于回找的归一化文本**（参与编辑距离），
        # highlighted_text 是**给用户看的原文**（I4 导出四要素之一，必须原样呈现）。
        # 合成一列的话，要么导出给用户的是归一化过的句子（丢格式），要么回找时拿渲染
        # 文本去匹配纯文本正文（永远匹配不上）。
        sa.Column("highlighted_text", sa.Text(), nullable=False),
        # 可空：I5 规定触屏降级为「长按整段收藏」，此时 annotation 为空而 status 仍为
        # active，所以「无批注」是合法状态，不是数据缺失。
        sa.Column("annotation", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                *_HIGHLIGHT_STATUS_VALUES,
                name="highlightstatus_enum",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_highlights_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["space_id"],
            ["spaces.id"],
            name=op.f("fk_highlights_space_id_spaces"),
            ondelete="CASCADE",
        ),
        # 指向 nodes 是允许的（I2 锚点必须认得节点），且方向是单向的：nodes 不持有
        # 任何指回 highlights 的外键，这正是纪律 2 要求的「不污染正文链路」。
        sa.ForeignKeyConstraint(
            ["node_id"],
            ["nodes.id"],
            name=op.f("fk_highlights_node_id_nodes"),
            # CASCADE 而非 SET NULL。⚠️ I13 要求的软删（nodes.deleted_at）目前尚不
            # 存在 —— 那是 I 组（后台与画线阶段）的工作，本阶段只建表不改 nodes。所以
            # 在软删落地前，任何物理删除节点的路径都会触发这里。
            # 即便如此 CASCADE 仍是当前唯一正确选择：节点行被物理删除后，I2 的恢复条件
            # （文档被替换后重新解析成功）永远无法满足，这条画线只会永久停在 mismatch，
            # 仍出现在画线栏（I4）里却再也点不进去 —— 留着是给用户添堵，不是保护数据。
            # 若要「删文档但保留画线」，正确做法是先实现 I13 的软删，而不是改成
            # SET NULL（后者需要 node_id 可空，而 I2 的锚点定义里 node_id 是必备要素，
            # 可空的 node_id 会让回找算法无从下手）。
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_highlights")),
        comment="用户画线与批注；不进检索/图谱/缓存/版本链路",
    )
    # 同上（J5）。highlights 是这两张表里**真正受益**于 fillfactor 的一张：status 会在
    # active 与 mismatch 之间翻转（I2 的回找与恢复），留 20% 页内空间让 UPDATE 走 HOT
    # 路径、不产生新元组版本，直接减少 WAL 与 vacuum 压力。
    op.execute("ALTER TABLE highlights SET (fillfactor = 80)")
    op.create_index(
        "ix_highlights_user_space_created",
        "highlights",
        ["user_id", "space_id", "created_at"],
        unique=False,
    )
    # I2 的回找与 I14 的「失效相关画线锚点并触发重定位」都按 node + user 取锚点。
    op.create_index(
        "ix_highlights_node_user", "highlights", ["node_id", "user_id"], unique=False
    )
    # I4 的批量勾选与「按书筛选」需要按状态过滤。部分索引只覆盖 mismatch 行：绝大多数
    # 画线是 active 且不需要被这个查询扫到。
    op.create_index(
        "ix_highlights_mismatch",
        "highlights",
        ["user_id", "space_id"],
        unique=False,
        postgresql_where=sa.text("status = 'mismatch'"),
    )


def downgrade() -> None:
    """按依赖反序删除。

    删除顺序：两张用户态表 → 兑换账本 → 对既有表的改动。子表先删，避免依赖外键的
    级联行为 —— downgrade 常常在数据已不符合预期时才被执行，显式顺序永远更安全。

    ⚠️ 删 ``learning_entries`` 与 ``highlights`` 会**永久丢失全部用户学习记录与画线
    批注**。这是 downgrade 的固有语义（回退就是不要这些表），但在生产库上执行前必须
    先按 J4 做一次 pg_dump。本迁移的 downgrade 是为了满足阶段验收门禁「可反复 up 与
    down 不报错」而必须完备，不是鼓励在有数据的库上执行。
    """
    op.drop_index("ix_highlights_mismatch", table_name="highlights")
    op.drop_index("ix_highlights_node_user", table_name="highlights")
    op.drop_index("ix_highlights_user_space_created", table_name="highlights")
    op.drop_table("highlights")

    op.drop_index("ix_learning_entries_weak_concept", table_name="learning_entries")
    op.drop_index(
        op.f("ix_learning_entries_concept_name"), table_name="learning_entries"
    )
    op.drop_index("ix_learning_entries_user_space_created", table_name="learning_entries")
    op.drop_table("learning_entries")

    op.drop_index("ix_user_activations_code", table_name="user_activations")
    op.drop_index("ix_user_activations_user_space", table_name="user_activations")
    op.drop_table("user_activations")

    op.drop_index(op.f("ix_activation_codes_space_id"), table_name="activation_codes")
    op.drop_constraint(
        op.f("fk_activation_codes_space_id_spaces"), "activation_codes", type_="foreignkey"
    )
    op.drop_column("activation_codes", "space_id")
    op.drop_column("activation_codes", "valid_from")

    op.drop_constraint(op.f("uq_users_username"), "users", type_="unique")
    op.drop_column("users", "username")
