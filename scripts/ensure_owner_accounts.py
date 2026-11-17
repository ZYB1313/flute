r"""Guarantee the site owner's reader and administrator accounts exist.

上线时保证站主的两个账号都在，且读者账号持**永久**权限。空库部署后它们不会
自己出现，所以需要一个幂等的初始化脚本（I7：管理员只能由 seed 脚本或首次部署
初始化流程创建）。

两个账号
--------
* 读者 ``1820768@qq.com``：role=user、无口令（走邮箱验证码登录），并持一条
  ``expire_at IS NULL`` 的 licence。**永久权限是 licences 行，不是 users 上的
  字段** —— 只建账号不建授权，站主登录后看不到任何付费内容。
* 管理员 ``zhangyiboflute1820768@admin.com``：role=admin、有 bcrypt 口令哈希。

口令怎么给
----------
只从环境变量 ``OWNER_ADMIN_PASSWORD`` 读，**不接受命令行参数**（会留在 shell
history 与进程列表里），也不写进代码（I7 禁止硬编码管理员口令后门）。未设置就
报错退出，不生成随机口令 —— 那样账号建了但站主不知道密码，脚本还报告成功。

口令必须过既有强度校验（``validate_password_strength``）：含站名、admin、
password 等易猜内容的会被拒绝。**这不是可以为本账号绕过的门禁**，被拒时换一个
口令，而不是给脚本开例外分支。

幂等语义
--------
* 账号已存在 → 不新建、**不覆盖已有口令**（站主改过密码后不该被脚本重置）。
* 读者授权缺失 → 补回永久授权（pg_restore 漏建表后可能出现「账号在、授权没了」）。
* 已有授权 → 不动它的期限与状态，避免把站主后来调整过的授权改回去。
* 其他账号一律不碰。

用法::

    # 先预演，只看它打算做什么（不写库）
    OWNER_ADMIN_PASSWORD='...' python scripts/ensure_owner_accounts.py --dry-run

    # 真正执行
    OWNER_ADMIN_PASSWORD='...' python scripts/ensure_owner_accounts.py

    # 容器内（完整生产栈不挂载 scripts/，需先 docker cp 进去）
    docker cp scripts/ensure_owner_accounts.py kbsite-app:/app/scripts/
    docker exec -e OWNER_ADMIN_PASSWORD='...' kbsite-app \\
        python -m scripts.ensure_owner_accounts
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.security import hash_password, validate_password_strength  # noqa: E402
from app.models.activation import License  # noqa: E402
from app.models.enums import LicenseStatus, UserRole, UserStatus  # noqa: E402
from app.models.user import User  # noqa: E402

#: 站主的读者账号。永久权限，走邮箱验证码登录。
OWNER_READER_EMAIL = "1820768@qq.com"

#: 站主的管理员账号。邮箱按站主给定的字面保留大小写书写，入库统一小写
#: （users.email 的既有约定，见 app/models/user.py）。
OWNER_ADMIN_EMAIL = "zhangyiboflute1820768@admin.com"

#: 口令的唯一来源。名字写在这里也方便部署手册与测试引用同一个字面。
#: S105 豁免：这是**环境变量的名字**，不是口令本身。值恰好含 PASSWORD 一词才触发
#: 该规则；真正的口令只从 os.environ 读，源码里没有任何口令字面量。
PASSWORD_ENV_VAR = "OWNER_ADMIN_PASSWORD"  # noqa: S105


@dataclass
class BootstrapReport:
    """What the run actually changed, so the operator can verify it.

    Attributes:
        reader_created: whether the reader account was newly inserted.
        admin_created: whether the administrator account was newly inserted.
        licence_created: whether a lifetime licence was newly granted.
        skipped: human-readable notes about what was deliberately left alone.
    """

    reader_created: bool = False
    admin_created: bool = False
    licence_created: bool = False
    skipped: list[str] | None = None

    def notes(self) -> list[str]:
        """Return the skip notes as a list, never None.

        Returns:
            list[str]: recorded notes, empty when nothing was skipped.
        """
        return self.skipped or []


async def ensure_owner_accounts(
    session: AsyncSession,
    *,
    admin_password: str,
) -> BootstrapReport:
    """Create the owner's two accounts if absent, and repair a missing licence.

    幂等：已存在的账号不重建、已有口令不覆盖、已有授权不改期。调用方负责提交
    事务 —— 这样测试能在自己的回滚事务里驱动它，而 CLI 在外面提交。

    Args:
        session: an open async session bound to the target database.
        admin_password: cleartext administrator password, already validated by
            the caller. Hashed here with the shared bcrypt helper.

    Returns:
        BootstrapReport: what changed, for the operator to verify.
    """
    report = BootstrapReport(skipped=[])
    assert report.skipped is not None

    reader = await session.scalar(select(User).where(User.email == OWNER_READER_EMAIL))
    if reader is None:
        reader = User(
            email=OWNER_READER_EMAIL,
            role=UserRole.USER,
            status=UserStatus.ACTIVE,
        )
        session.add(reader)
        await session.flush()
        report.reader_created = True
    else:
        report.skipped.append(f"读者账号已存在，未改动：{OWNER_READER_EMAIL}")

    # 永久权限 = expire_at IS NULL 的 licence。code_id 留空：这不是兑换来的，
    # 而 user_activations 的 code_id 是 NOT NULL，所以不能往那张表写。
    licence = await session.scalar(select(License).where(License.user_id == reader.id))
    if licence is None:
        session.add(
            License(
                user_id=reader.id,
                code_id=None,
                start_at=datetime.now(UTC),
                expire_at=None,
                status=LicenseStatus.ACTIVE,
                space_ids=None,
                allow_download=True,
            )
        )
        await session.flush()
        report.licence_created = True
    else:
        report.skipped.append("读者授权已存在，未改动期限与状态")

    admin = await session.scalar(select(User).where(User.email == OWNER_ADMIN_EMAIL))
    if admin is None:
        session.add(
            User(
                email=OWNER_ADMIN_EMAIL,
                role=UserRole.ADMIN,
                status=UserStatus.ACTIVE,
                password_hash=hash_password(admin_password),
            )
        )
        await session.flush()
        report.admin_created = True
    else:
        # 已存在就一律不动口令：站主可能已经改过密码，脚本不该把它重置回去。
        report.skipped.append(f"管理员账号已存在，未覆盖口令：{OWNER_ADMIN_EMAIL}")

    return report


def _read_password() -> str | None:
    """Read the administrator password from the environment only.

    Returns:
        str | None: the password, or None when the variable is unset or blank.
    """
    value = os.environ.get(PASSWORD_ENV_VAR, "")
    return value if value.strip() else None


def _parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse command-line arguments.

    Args:
        argv: arguments after the program name.

    Returns:
        argparse.Namespace: contains ``dry_run``.
    """
    parser = argparse.ArgumentParser(
        description="Ensure the site owner's reader and admin accounts exist (idempotent).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would happen without writing to the database",
    )
    return parser.parse_args(argv)


async def _run(*, dry_run: bool, password: str) -> int:
    """Open a session, run the bootstrap, and commit unless dry-running.

    Args:
        dry_run: when True, roll back instead of committing.
        password: the validated administrator password.

    Returns:
        int: process exit code.
    """
    settings = get_settings()
    engine = create_async_engine(settings.sqlalchemy_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            report = await ensure_owner_accounts(session, admin_password=password)
            if dry_run:
                await session.rollback()
            else:
                await session.commit()
    finally:
        await engine.dispose()

    prefix = "[dry-run]" if dry_run else "[ok]"
    reader_state = "新建" if report.reader_created else "已存在"
    licence_state = "新建（expire_at=NULL）" if report.licence_created else "已存在"
    admin_state = "新建" if report.admin_created else "已存在"
    print(f"{prefix} 读者账号 {OWNER_READER_EMAIL}：{reader_state}")
    print(f"{prefix} 永久授权：{licence_state}")
    print(f"{prefix} 管理员账号 {OWNER_ADMIN_EMAIL}：{admin_state}")
    for note in report.notes():
        print(f"       {note}")
    if dry_run:
        print("[dry-run] 未写入数据库。去掉 --dry-run 即真正执行。")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point: validate the password, then run the bootstrap.

    口令校验放在连库**之前**：缺口令或口令太弱时不该产生任何数据库连接，也不该
    留下「账号建了一半」的状态。

    Args:
        argv: arguments after the program name, defaults to ``sys.argv[1:]``.

    Returns:
        int: process exit code. 1 on a missing or rejected password.
    """
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    password = _read_password()
    if password is None:
        print(f"[error] 环境变量 {PASSWORD_ENV_VAR} 未设置或为空。")
        print("        管理员口令只能从环境变量读取，不写进代码、不走命令行参数。")
        print(f"        用法：{PASSWORD_ENV_VAR}='你的口令' \\")
        print("              python scripts/ensure_owner_accounts.py")
        return 1

    weakness = validate_password_strength(password)
    if weakness is not None:
        print(f"[error] 口令被安全策略拒绝：{weakness}")
        print("        请换一个口令（这道门禁不为任何账号开例外）。")
        return 1

    return asyncio.run(_run(dry_run=args.dry_run, password=password))


if __name__ == "__main__":
    raise SystemExit(main())
