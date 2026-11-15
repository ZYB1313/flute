"""Seed a demonstrable Chinese knowledge base into the dev database.

Why this exists: the content API cannot be exercised end to end against an
empty database, and a frontend built against fabricated JSON tends to discover
its assumptions only at integration time. This script writes one realistic
library -- three folders, eight published notes with genuine Chinese prose,
wikilinks between them, tags, one admin, one licensed reader, and two
activation codes -- so every read route has something true to return.

Two deliberate properties:

* **Search actually works.** ``search_vector`` is a STORED generated column
  over ``kb_bigram_tokenize(body)`` (migration 0002), so it is never assigned
  here; inserting the body is enough for the database to index it. Queries
  such as ``极限`` or ``特征值`` therefore match on first run.
* **F2 is visible, not just tested.** One extra document is left in ``draft``
  status. Non-admin scopes only ever see ``published`` rows, so the reader
  token returns eight documents while the admin sees nine -- a difference you
  can observe in the browser rather than infer from a unit test.

The script is create-if-absent by default and never deletes anything. Passing
``--reset`` removes ONLY rows belonging to the demo space slug and the two demo
accounts, which is dev data this script itself created.

Run from the repository root::

    python scripts/seed_demo.py            # seed
    python scripts/seed_demo.py --reset    # drop the demo rows, then seed
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
for entry in (str(BACKEND), str(ROOT / "scripts")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from _b5_support import make_settings  # noqa: E402
from sqlalchemy import delete, select, update  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.security import (  # noqa: E402
    generate_activation_code,
    hash_activation_code,
    hash_password,
    sha256_hex,
)
from app.models.activation import ActivationCode, License  # noqa: E402
from app.models.enums import (  # noqa: E402
    CodeKind,
    LicenseStatus,
    LinkKind,
    NodeKind,
    PublishStatus,
    SpaceVisibility,
    UserRole,
    UserStatus,
    VisibleScope,
)
from app.models.link import Link  # noqa: E402
from app.models.node import Frontmatter, Node, NodeContent  # noqa: E402
from app.models.space import Space  # noqa: E402
from app.models.tag import NodeTag, Tag  # noqa: E402
from app.models.user import User, UserStar  # noqa: E402

#: Space slug. Doubles as the marker that identifies demo rows for --reset.
SPACE_SLUG = "math-analysis"
SPACE_NAME = "高等数学"
ADMIN_EMAIL = "admin@example.com"
READER_EMAIL = "demo@example.com"
READER_PASSWORDLESS = True  # readers never have a password (A4)

FOLDERS: list[tuple[str, int]] = [
    ("数学分析", 1),
    ("线性代数", 2),
    ("概率论", 3),
]

# (folder, filename, title, sort_order, tags, published, body)
DOCS: list[tuple[str, str, str, int, list[str], bool, str]] = [
    (
        "数学分析",
        "极限与连续.md",
        "极限与连续",
        1,
        ["数学/分析", "重点"],
        True,
        """# 极限与连续

## 数列极限的定义

设 {aₙ} 是一个数列，A 是一个确定的实数。如果对于任意给定的正数 ε，
总存在正整数 N，使得当 n > N 时恒有 |aₙ − A| < ε 成立，
则称数列 {aₙ} 收敛于 A，记作 lim aₙ = A。

这就是著名的 ε-N 定义。它的核心思想是：无论要求的精度多高（ε 多小），
都能找到从某一项开始（N 之后）所有项都落在这个精度范围内。

## 函数极限

函数极限有 x→x₀ 与 x→∞ 两种基本形式，定义结构与数列极限一致，
只是把「n > N」换成了「0 < |x − x₀| < δ」，即所谓的 ε-δ 定义。

## 连续函数

设函数 f 在点 x₀ 的某邻域内有定义。若 lim(x→x₀) f(x) = f(x₀)，
则称 f 在 x₀ 处连续。直观上说，函数图像在该点不断裂。

连续函数在闭区间上有两条重要性质：有界性定理与最值定理，以及介值定理。
它们是后续讨论导数与积分的基础。
""",
    ),
    (
        "数学分析",
        "导数与微分.md",
        "导数与微分",
        2,
        ["数学/分析", "重点"],
        True,
        """# 导数与微分

## 导数的定义

设函数 y = f(x) 在点 x₀ 的某邻域内有定义，当自变量在 x₀ 处取得增量 Δx 时，
若极限 lim(Δx→0) [f(x₀ + Δx) − f(x₀)] / Δx 存在，
则称 f 在 x₀ 处可导，该极限值即为导数 f′(x₀)。

导数的本质是瞬时变化率，几何上是曲线在该点切线的斜率。
它完全建立在极限概念之上，参见极限与连续。

## 可导与连续的关系

可导一定连续，但连续未必可导。经典反例是 y = |x| 在 x = 0 处：
函数连续，但左导数为 −1、右导数为 1，两者不相等，故不可导。

## 微分

若函数增量可以写成 Δy = A·Δx + o(Δx)，则称 f 在 x₀ 处可微，
其中 A·Δx 称为微分，记作 dy。可以证明 A 就是导数 f′(x₀)。

## 求导法则

- 四则运算法则：(u ± v)′ = u′ ± v′，(uv)′ = u′v + uv′
- 复合函数求导（链式法则）：dy/dx = dy/du · du/dx
- 隐函数求导与参数方程求导
- 高阶导数：莱布尼茨公式
""",
    ),
    (
        "数学分析",
        "微分中值定理.md",
        "微分中值定理",
        3,
        ["数学/分析", "考试"],
        True,
        """# 微分中值定理

## 罗尔定理

若函数 f 在闭区间 [a, b] 上连续，在开区间 (a, b) 内可导，且 f(a) = f(b)，
则至少存在一点 ξ ∈ (a, b)，使得 f′(ξ) = 0。

几何解释：两端等高的光滑曲线，中间必有水平切线。

## 拉格朗日中值定理

去掉 f(a) = f(b) 的条件，则存在 ξ ∈ (a, b) 使得
f′(ξ) = [f(b) − f(a)] / (b − a)。

这是罗尔定理的推广，也是把函数整体增量与局部导数联系起来的核心工具，
其前提条件依赖导数与微分一章的可导性讨论。

## 柯西中值定理

对两个函数 f、g 同时施加条件，存在 ξ 使得
f′(ξ)/g′(ξ) = [f(b) − f(a)] / [g(b) − g(a)]。

## 洛必达法则

由柯西中值定理可以推出洛必达法则，用于计算 0/0 与 ∞/∞ 型未定式极限，
而极限的严格定义见极限与连续。

## 泰勒公式

带拉格朗日余项的泰勒公式是中值定理的高阶推广，
它用多项式逼近函数并给出误差估计。
""",
    ),
    (
        "数学分析",
        "内部草稿-待整理.md",
        "内部草稿（未发布）",
        9,
        ["数学/分析"],
        False,
        """# 内部草稿（未发布）

这篇笔记处于 draft 状态，用于验证行级权限（F2）：
普通读者作用域只会看到 published 状态的文档，因此它在读者视角下不存在，
而管理员可以看到它。若前端两侧都显示了它，说明权限过滤失效。
""",
    ),
    (
        "线性代数",
        "矩阵运算.md",
        "矩阵运算",
        1,
        ["数学/代数"],
        True,
        """# 矩阵运算

## 基本运算

矩阵加法要求同型，对应元素相加。数乘是每个元素乘以同一个数。
矩阵乘法要求左矩阵的列数等于右矩阵的行数，结果元素是行与列的内积。

## 乘法不满足交换律

一般地 AB ≠ BA。这是矩阵代数与实数运算最重要的区别之一。
甚至可能出现 AB = 0 而 A、B 均非零的情况。

## 转置与逆

转置满足 (AB)ᵀ = Bᵀ Aᵀ。逆矩阵满足 A A⁻¹ = E，且 (AB)⁻¹ = B⁻¹ A⁻¹。
方阵可逆的充要条件是其行列式不为零。

## 秩

矩阵的秩是其最高阶非零子式的阶数，也等于行（列）向量组的
极大线性无关组所含向量个数。秩在判断线性方程组解的结构时起决定作用。
""",
    ),
    (
        "线性代数",
        "行列式.md",
        "行列式",
        2,
        ["数学/代数", "重点"],
        True,
        """# 行列式

## 定义

n 阶行列式是 n! 项的代数和，每一项取自不同行不同列的 n 个元素的乘积，
符号由列标排列的逆序数决定。

## 性质

- 行列式与其转置行列式相等
- 交换两行（列），行列式变号
- 某行（列）乘以常数 k，行列式变为原来的 k 倍
- 把某行的 k 倍加到另一行，行列式不变

## 展开定理

行列式等于某一行各元素与其对应代数余子式乘积之和，即按行展开。
这一定理是递归计算行列式的基础。

## 克拉默法则

当系数行列式 D ≠ 0 时，线性方程组有唯一解，且 xⱼ = Dⱼ / D。

行列式为零是矩阵不可逆的充要条件，与矩阵运算一章的结论互为印证。
""",
    ),
    (
        "线性代数",
        "特征值与特征向量.md",
        "特征值与特征向量",
        3,
        ["数学/代数", "考试"],
        True,
        """# 特征值与特征向量

## 定义

设 A 是 n 阶方阵，若存在数 λ 和非零向量 x 使得 Ax = λx，
则称 λ 是 A 的特征值，x 是对应的特征向量。

## 求解

特征值由特征方程 |A − λE| = 0 求得，这是一个关于 λ 的 n 次多项式，
其展开依赖行列式的计算。求出 λ 后，解齐次方程组 (A − λE)x = 0
得到特征向量。

## 相似对角化

若 A 有 n 个线性无关的特征向量，则 A 可对角化：P⁻¹AP = Λ，
其中 P 的列是特征向量，Λ 是对角线上为特征值的对角矩阵。
这里的求逆与乘法都是矩阵运算的内容。

## 应用

特征值在微分方程组求解、二次型标准化、主成分分析中都有核心作用。
""",
    ),
    (
        "概率论",
        "随机事件与概率.md",
        "随机事件与概率",
        1,
        ["数学/概率"],
        True,
        """# 随机事件与概率

## 基本概念

随机试验的每一个可能结果称为样本点，全体样本点构成样本空间 Ω。
样本空间的子集称为随机事件。

## 概率的公理化定义

设 Ω 是样本空间，P 是定义在事件域上的实值函数，若满足：

- 非负性：对任意事件 A，有 P(A) ≥ 0
- 规范性：P(Ω) = 1
- 可列可加性：两两互斥事件序列的并的概率等于各概率之和

则称 P 为概率。

## 古典概型

若样本空间有限且每个样本点等可能，则
P(A) = A 包含的样本点数 / 总样本点数。

## 加法公式

P(A ∪ B) = P(A) + P(B) − P(AB)。
对立事件满足 P(Ā) = 1 − P(A)，这在计算「至少一次」类问题时极为常用。
""",
    ),
    (
        "概率论",
        "条件概率.md",
        "条件概率",
        2,
        ["数学/概率", "重点"],
        True,
        """# 条件概率

## 定义

在事件 A 已经发生的条件下，事件 B 发生的概率称为条件概率，记作
P(B|A) = P(AB) / P(A)，其中 P(A) > 0。

## 乘法公式

由定义立得 P(AB) = P(A)·P(B|A)。推广到多个事件即得链式乘法公式。

## 全概率公式

若 B₁, B₂, …, Bₙ 是样本空间的一个划分，则对任意事件 A 有
P(A) = Σ P(Bᵢ)·P(A|Bᵢ)。

全概率公式的思想是「由因求果」：把复杂事件按原因分解后分别计算，
其中每一步都用到随机事件与概率的基本性质。

## 贝叶斯公式

P(Bⱼ|A) = P(Bⱼ)P(A|Bⱼ) / Σ P(Bᵢ)P(A|Bᵢ)。

它是「由果溯因」的公式，在统计推断、机器学习与医学诊断中应用极广。

## 独立性

若 P(AB) = P(A)P(B)，则称 A 与 B 相互独立。
独立与互斥是两个完全不同的概念，不可混淆。
""",
    ),
]

#: (source title, target title, link kind). Dangling targets are never listed.
LINKS: list[tuple[str, str, str]] = [
    ("导数与微分", "极限与连续", "wikilink"),
    ("微分中值定理", "导数与微分", "wikilink"),
    ("微分中值定理", "极限与连续", "ref"),
    ("矩阵运算", "行列式", "wikilink"),
    ("矩阵运算", "特征值与特征向量", "wikilink"),
    ("行列式", "矩阵运算", "wikilink"),
    ("特征值与特征向量", "行列式", "wikilink"),
    ("特征值与特征向量", "矩阵运算", "wikilink"),
    ("条件概率", "随机事件与概率", "wikilink"),
]

#: The reader pins two notes so the star state is non-empty on first load.
STARRED_TITLES = ["极限与连续", "特征值与特征向量"]


def tag_slug(name: str) -> str:
    """Convert a hierarchical tag name to its URL form.

    Args:
        name: tag text, e.g. ``数学/分析``.

    Returns:
        str: slug with ``/`` replaced by ``--``.
    """
    return name.replace("/", "--")


def all_tags() -> list[str]:
    """Every tag referenced by any document.

    Returns:
        list[str]: sorted unique tag names.
    """
    seen: set[str] = set()
    for _folder, _fn, _title, _sort, tags, _pub, _body in DOCS:
        seen.update(tags)
    return sorted(seen)


async def reset_demo(session: AsyncSession) -> None:
    """Delete only the rows this script creates.

    Scoped by the demo space slug and the two demo email addresses; nothing
    else in the database is touched. Child tables cascade or are deleted
    explicitly first to respect foreign keys.

    Args:
        session: open database session.
    """
    space = (
        await session.execute(select(Space).where(Space.slug == SPACE_SLUG))
    ).scalar_one_or_none()
    if space is not None:
        node_ids = [
            r[0]
            for r in (
                await session.execute(select(Node.id).where(Node.space_id == space.id))
            ).all()
        ]
        if node_ids:
            await session.execute(delete(UserStar).where(UserStar.node_id.in_(node_ids)))
            await session.execute(delete(NodeTag).where(NodeTag.node_id.in_(node_ids)))
            await session.execute(
                delete(Link).where(Link.src_id.in_(node_ids) | Link.dst_id.in_(node_ids))
            )
            await session.execute(delete(Frontmatter).where(Frontmatter.node_id.in_(node_ids)))
            await session.execute(delete(NodeContent).where(NodeContent.node_id.in_(node_ids)))
            # Children before parents: the self-referential FK needs folders
            # gone only after their documents are.
            await session.execute(
                delete(Node).where(Node.space_id == space.id, Node.parent_id.is_not(None))
            )
            await session.execute(delete(Node).where(Node.space_id == space.id))
        await session.execute(delete(Space).where(Space.id == space.id))

    demo_users = [
        r[0]
        for r in (
            await session.execute(
                select(User.id).where(User.email.in_([ADMIN_EMAIL, READER_EMAIL]))
            )
        ).all()
    ]
    if demo_users:
        await session.execute(delete(License).where(License.user_id.in_(demo_users)))
        await session.execute(
            delete(ActivationCode).where(
                ActivationCode.used_by_user_id.in_(demo_users)
                | ActivationCode.created_by.in_(demo_users)
            )
        )
        await session.execute(delete(User).where(User.id.in_(demo_users)))

    tag_names = all_tags()
    if tag_names:
        await session.execute(delete(NodeTag).where(NodeTag.tag_name.in_(tag_names)))
        await session.execute(delete(Tag).where(Tag.name.in_(tag_names)))
    await session.commit()
    print(f"[reset] removed demo rows for space '{SPACE_SLUG}' and the demo accounts")


async def seed(session: AsyncSession, settings: object) -> dict[str, str]:
    """Insert the demo library.

    Args:
        session: open database session.
        settings: application settings, for the admin seed password.

    Returns:
        dict[str, str]: human-readable facts to print -- the two activation
        codes and the admin password.
    """
    now = datetime.now(UTC)
    admin_password = str(getattr(settings, "seed_admin_password", "Replace-Me-Before-Launch"))

    admin = User(
        email=ADMIN_EMAIL,
        role=UserRole.ADMIN,
        status=UserStatus.ACTIVE,
        password_hash=hash_password(admin_password),
    )
    # Readers have no password: they authenticate with email codes only (A4).
    reader = User(email=READER_EMAIL, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add_all([admin, reader])
    await session.flush()

    # A redeemed code backing the reader's licence, so `scope.batch` is real
    # rather than None and the `batch` visible-scope path stays exercisable.
    redeemed_raw = generate_activation_code(16, "KB")
    redeemed = ActivationCode(
        code_hash=hash_activation_code(redeemed_raw),
        code_prefix=redeemed_raw[:8],
        batch="demo-2026",
        kind=CodeKind.FULL,
        seats=1,
        seats_used=1,
        expire_at=now + timedelta(days=365),
        used_by_user_id=reader.id,
        used_at=now,
        created_by=admin.id,
        note="已用于 demo 读者账号",
    )
    spare_raw = generate_activation_code(16, "KB")
    spare = ActivationCode(
        code_hash=hash_activation_code(spare_raw),
        code_prefix=spare_raw[:8],
        batch="demo-2026",
        kind=CodeKind.FULL,
        seats=50,
        seats_used=0,
        expire_at=now + timedelta(days=365),
        created_by=admin.id,
        note="可用于注册新读者账号",
    )
    session.add_all([redeemed, spare])
    await session.flush()

    session.add(
        License(
            user_id=reader.id,
            code_id=redeemed.id,
            start_at=now,
            expire_at=now + timedelta(days=365),
            status=LicenseStatus.ACTIVE,
            space_ids=None,  # None == every licensed space (F2 gate 2)
            allow_download=True,
        )
    )

    space = Space(
        name=SPACE_NAME,
        slug=SPACE_SLUG,
        description="高等数学课程笔记：数学分析、线性代数与概率论",
        visibility=SpaceVisibility.LICENSED,
        protection_level=False,
        owner_id=admin.id,
        sort_order=1,
    )
    session.add(space)
    await session.flush()

    folders: dict[str, Node] = {}
    for name, order in FOLDERS:
        folder = Node(
            space_id=space.id,
            parent_id=None,
            path=name,
            title=name,
            kind=NodeKind.FOLDER,
            published_status=PublishStatus.PUBLISHED,
            visible_scope=VisibleScope.ALL,
            sort_order=order,
            created_by=admin.id,
            updated_by=admin.id,
            backlink_count=0,
        )
        session.add(folder)
        folders[name] = folder
    await session.flush()

    by_title: dict[str, Node] = {}
    for folder_name, filename, title, order, _tags, published, body in DOCS:
        parent = folders[folder_name]
        node = Node(
            space_id=space.id,
            parent_id=parent.id,
            path=f"{folder_name}/{filename}",
            title=title,
            kind=NodeKind.MD,
            mime="text/markdown",
            size=len(body.encode("utf-8")),
            sha256=sha256_hex(body),
            published_status=PublishStatus.PUBLISHED if published else PublishStatus.DRAFT,
            visible_scope=VisibleScope.ALL,
            publish_at=now if published else None,
            sort_order=order,
            created_by=admin.id,
            updated_by=admin.id,
            backlink_count=0,
        )
        session.add(node)
        by_title[title] = node
    await session.flush()

    for _folder_name, _filename, title, _order, _tags, _published, body in DOCS:
        node = by_title[title]
        session.add(
            NodeContent(
                node_id=node.id,
                body=body,
                body_sha256=sha256_hex(body),
                truncated=False,
                word_count=len(body),
            )
        )
        session.add(
            Frontmatter(
                node_id=node.id,
                data={
                    "title": title,
                    "course": SPACE_NAME,
                    "difficulty": "本科",
                    "updated": now.date().isoformat(),
                },
            )
        )
    await session.flush()

    for name in all_tags():
        session.add(
            Tag(
                name=name,
                slug=tag_slug(name),
                parent_name=name.rsplit("/", 1)[0] if "/" in name else None,
                depth=name.count("/"),
                node_count=0,
            )
        )
    await session.flush()

    tag_rows: list[NodeTag] = []
    for _folder_name, _filename, title, _order, tags, _published, _body in DOCS:
        for tag_name in tags:
            tag_rows.append(NodeTag(node_id=by_title[title].id, tag_name=tag_name, source="seed"))
    session.add_all(tag_rows)
    await session.flush()

    # Cached counts reflect the whole vault; list_tags recomputes over the
    # visible set so these numbers cannot leak hidden-collection sizes.
    for name in all_tags():
        count = sum(1 for r in tag_rows if r.tag_name == name)
        await session.execute(update(Tag).where(Tag.name == name).values(node_count=count))

    degrees: dict[uuid.UUID, int] = {}
    for src_title, dst_title, kind in LINKS:
        src, dst = by_title[src_title], by_title[dst_title]
        session.add(
            Link(
                src_id=src.id,
                dst_id=dst.id,
                kind=LinkKind(kind),
                dst_title=dst.title,
                dst_path=dst.path,
                display=dst.title,
            )
        )
        degrees[dst.id] = degrees.get(dst.id, 0) + 1
    await session.flush()

    for node_id, degree in degrees.items():
        await session.execute(update(Node).where(Node.id == node_id).values(backlink_count=degree))

    await session.execute(update(Space).where(Space.id == space.id).values(node_count=len(DOCS) + len(FOLDERS)))

    for title in STARRED_TITLES:
        session.add(UserStar(user_id=reader.id, node_id=by_title[title].id))

    await session.commit()
    return {
        "admin_password": admin_password,
        "reader_activation_code": redeemed_raw,
        "spare_activation_code": spare_raw,
    }


async def main(argv: list[str]) -> int:
    """Entry point.

    Args:
        argv: command-line arguments after the program name.

    Returns:
        int: process exit code.
    """
    # 127.0.0.1, not localhost: on this Windows host localhost resolves to
    # IPv6 ::1 first while compose maps only 127.0.0.1:5432, so a localhost
    # DSN hangs. Same trap as the Redis pinning in _b5_support.
    # Prefer the container's own env (POSTGRES_HOST=postgres in the compose
    # network) so this works when run INSIDE the app container; fall back to the
    # host-mapped dev defaults when run on the developer machine.
    settings = make_settings(
        postgres_host=os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        postgres_port=int(os.environ.get("POSTGRES_PORT", "5432")),
        postgres_user=os.environ.get("POSTGRES_USER", "kbsite"),
        postgres_password=os.environ.get("POSTGRES_PASSWORD", "kbsite_dev_password"),
        postgres_db=os.environ.get("POSTGRES_DB", "kbsite"),
    )
    engine = create_async_engine(settings.sqlalchemy_url, poolclass=NullPool)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)

    try:
        async with factory() as session:
            existing = (
                await session.execute(select(Space).where(Space.slug == SPACE_SLUG))
            ).scalar_one_or_none()

            if existing is not None and "--reset" not in argv:
                print(
                    f"[skip] space '{SPACE_SLUG}' already exists; nothing was changed.\n"
                    "       re-run with --reset to rebuild the demo library."
                )
                return 0

            if existing is not None:
                await reset_demo(session)

            facts = await seed(session, settings)

        print("\n" + "=" * 68)
        print(f"demo library seeded into {settings.postgres_db}@{settings.postgres_host}")
        print("=" * 68)
        print(f"space        : {SPACE_NAME}  (slug={SPACE_SLUG})")
        print(f"folders      : {len(FOLDERS)}    published notes : {sum(1 for d in DOCS if d[5])}")
        print(f"draft notes  : {sum(1 for d in DOCS if not d[5])} (invisible to readers -- F2)")
        print(f"links        : {len(LINKS)}    tags            : {len(all_tags())}")
        print("-" * 68)
        print(f"admin        : {ADMIN_EMAIL}  /  {facts['admin_password']}")
        print(f"reader       : {READER_EMAIL}  (email code login, no password)")
        print(f"reader code  : {facts['reader_activation_code']}  [already redeemed]")
        print(f"spare code   : {facts['spare_activation_code']}  [50 seats, for new signups]")
        print("=" * 68)
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
