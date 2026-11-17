"""Gate tests for the owner-account bootstrap script (deploy-time init).

站主要求：上线后**他的读者账号与管理员账号都必须存在**，且读者账号保持永久权限。
本文件把这个要求拆成可测的语义，每条都对应一个真实的错误做法。

为什么需要独立脚本而不是复用 create_admin
----------------------------------------
``create_admin`` 只管一个管理员，不碰读者账号、也不管永久授权（``licenses`` 行）。
而站主的读者账号 ``1820768@qq.com`` 的永久权限是 ``expire_at IS NULL`` 的 licence，
不是 users 上的某个字段 —— 空库部署后它不会自己出现。I7 又规定管理员只能由 seed
脚本或首次部署初始化流程创建、密码从环境变量读、未设置则报错退出。所以需要一个
**幂等**的初始化脚本，一次把两个账号都保证到位。

红线（这些测试存在的理由）
------------------------
1. **不得把密码写进代码或仓库**。脚本只能从环境变量取，缺失必须报错退出。
2. **不得放宽密码策略**。站主最初给的口令含站名与 admin 字样，被既有策略拒绝；
   正确处置是换口令，而不是给这个账号开后门。
3. **幂等**：重复执行不新建第二个同名账号、不覆盖已有密码、不把已有授权改短。
4. **不得动其他账号**：尤其不能把演示账号提成管理员，或给别人的授权改期。
"""

from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys
import uuid
from pathlib import Path
from types import ModuleType

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.activation import License
from app.models.enums import LicenseStatus, UserRole, UserStatus
from app.models.user import User

ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT = ROOT / "scripts" / "ensure_owner_accounts.py"

OWNER_EMAIL = "1820768@qq.com"
ADMIN_EMAIL = "zhangyiboflute1820768@admin.com"

#: 口令来源的环境变量名。写死在测试里而不是从脚本导入，否则脚本改错名字时
#: 测试会跟着改、断言恒真（自证循环）。
PASSWORD_ENV_NAME = "OWNER_ADMIN_PASSWORD"


def _load_script() -> ModuleType:
    """Import the bootstrap script by file path (it lives outside the package).

    Returns:
        ModuleType: the loaded module.

    Raises:
        AssertionError: the script is missing, which the first test also pins.
    """
    assert SCRIPT.is_file(), f"缺少初始化脚本：{SCRIPT}"
    spec = importlib.util.spec_from_file_location("ensure_owner_accounts", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # 必须先注册再 exec：否则脚本里的 __module__ 查找失败，dataclass 解析字符串
    # 注解时会报「'NoneType' has no attribute '__dict__'」——那是关于测试脚手架的
    # 错误，不是脚本的错误，很容易误导。与既有 seed 测试同一处理。
    sys.modules["ensure_owner_accounts"] = module
    spec.loader.exec_module(module)
    return module


def test_the_bootstrap_script_exists() -> None:
    """脚本必须存在于仓库根的 scripts/ 下（与 create_admin 同处）。

    会让这条测试失败的生产改动：把脚本写到 backend/scripts/ 或只写在文档里。
    部署手册引用的路径必须真的存在，否则站长照抄命令会得到「文件不存在」。
    """
    assert SCRIPT.is_file(), f"缺少初始化脚本：{SCRIPT}"


def test_the_script_hardcodes_no_password() -> None:
    """脚本源码里不得出现任何明文口令或哈希赋值。

    会让这条测试失败的生产改动：把站主给的口令直接写进脚本当默认值。那等于把
    管理员凭据提交进 git —— I7 明令禁止硬编码管理员口令后门，且仓库是私有的
    也仍然是泄露（克隆者、备份、CI 日志都会拿到）。
    """
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    forbidden = {"password", "password_plain", "password_hash", "secret"}
    # 只在**被赋的值是字符串字面量**时才算硬编码。只看变量名会把
    # ``password = _read_password()`` 这种正常写法误判成泄露 —— 那是从环境变量
    # 取值，恰恰是 I7 要求的做法。判据必须落在「值」上，不是「名字」上。
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            if not isinstance(node.value.value, str):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assert target.id.lower() not in forbidden, f"疑似硬编码口令：{target.id}"
        if (
            isinstance(node, ast.keyword)
            and node.arg is not None
            and node.arg.lower() in forbidden
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            raise AssertionError(f"疑似把口令写成字面量：{node.arg}")
    source = SCRIPT.read_text(encoding="utf-8")
    assert "ZYB20080623" not in source, "站主给过的口令不得留在源码里"


def test_the_script_reads_the_password_from_the_environment() -> None:
    """口令只能来自环境变量（I7：密码从环境变量读取）。

    会让这条测试失败的生产改动：改成命令行参数传密码（会留在 shell history 与
    进程列表里），或交互输入（部署脚本无法非交互执行）。
    """
    source = SCRIPT.read_text(encoding="utf-8")
    assert "os.environ" in source or "getenv" in source, "必须从环境变量取口令"
    assert "OWNER_ADMIN_PASSWORD" in source, "环境变量名必须是 OWNER_ADMIN_PASSWORD"


def test_the_script_refuses_to_run_without_a_password() -> None:
    """未设置口令环境变量 → 报错退出，不建账号（I7 的字面要求）。

    会让这条测试失败的生产改动：缺口令时自动生成一个随机口令继续跑。那样站长
    不知道密码是什么，账号建了却登不进去，而脚本还报告「成功」。
    """
    # PYTHONIOENCODING 是必须的：脚本的提示是中文，而 Windows 上子进程默认按
    # locale（GBK）编码 stdout，父进程用 utf-8 解码会在 reader 线程里抛
    # UnicodeDecodeError，stdout/stderr 变成 None —— 表现为一条与被测行为无关的
    # TypeError。钉住编码才能让这条测试在两个平台上测同一件事。
    # 继承真实环境、只摘掉口令变量。**不能把 PATH 清空**：Windows 上 asyncio 导入
    # _overlapped 需要系统目录在搜索路径里，清空后脚本在「还没跑到口令检查」时就
    # 抛 WinError 10106，测试于是测到了平台故障而不是被测行为（实测踩过）。
    env = dict(os.environ)
    env.pop(PASSWORD_ENV_NAME, None)
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), "--dry-run"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=str(ROOT),
        check=False,
    )
    assert result.returncode != 0, "缺口令时必须非零退出"
    combined = (result.stdout or "") + (result.stderr or "")
    assert PASSWORD_ENV_NAME in combined, "必须明确告诉站长缺哪个环境变量"


def test_the_script_never_weakens_the_password_policy() -> None:
    """脚本必须调用既有强度校验，不得绕过它。

    会让这条测试失败的生产改动：为了收下含站名的口令而跳过
    ``validate_password_strength``，或给它加一个「这个账号例外」的分支。
    门禁一旦为单个账号开口子，就不再是门禁。
    """
    source = SCRIPT.read_text(encoding="utf-8")
    assert "validate_password_strength" in source, "必须复用既有密码强度校验"
    assert "hash_password" in source, "必须复用既有 bcrypt 哈希函数"


def test_the_script_targets_exactly_the_two_owner_accounts() -> None:
    """脚本只认站主的两个邮箱，不接受任意邮箱参数。

    会让这条测试失败的生产改动：加一个 --email 参数让它能给任意邮箱建管理员。
    那就不再是「保证站主账号存在」的初始化脚本，而是一个通用提权工具。
    """
    source = SCRIPT.read_text(encoding="utf-8").lower()
    assert OWNER_EMAIL in source
    assert ADMIN_EMAIL in source


@pytest.mark.asyncio
async def test_ensuring_accounts_creates_both_and_grants_lifetime(
    session: AsyncSession,
) -> None:
    """空库上执行 → 两个账号都在，读者持永久授权，管理员可登录。

    会让这条测试失败的生产改动：只建管理员不建读者账号；或给读者建了账号却没建
    ``licenses`` 行（那样他登录后看不到任何付费内容 —— 永久权限不是 users 上的
    字段，而是 expire_at IS NULL 的 licence）。
    """
    script = _load_script()
    await script.ensure_owner_accounts(session, admin_password="Str0ng-Owner-Key-9x")

    owner = await session.scalar(select(User).where(User.email == OWNER_EMAIL))
    admin = await session.scalar(select(User).where(User.email == ADMIN_EMAIL))
    assert owner is not None, "站主读者账号必须存在"
    assert admin is not None, "站主管理员账号必须存在"
    assert owner.role is UserRole.USER
    assert owner.status is UserStatus.ACTIVE
    assert admin.role is UserRole.ADMIN
    assert admin.status is UserStatus.ACTIVE
    assert admin.password_hash is not None, "管理员必须有口令才能登录"
    assert owner.password_hash is None, "读者账号走邮箱验证码登录，不该有口令"

    licence = await session.scalar(select(License).where(License.user_id == owner.id))
    assert licence is not None, "读者账号必须有授权行"
    assert licence.expire_at is None, "永久权限必须是 expire_at IS NULL"
    assert licence.status is LicenseStatus.ACTIVE
    assert licence.allow_download is True


@pytest.mark.asyncio
async def test_ensuring_accounts_is_idempotent(session: AsyncSession) -> None:
    """重复执行不新建第二个账号、不改已有口令、不缩短授权。

    会让这条测试失败的生产改动：每次都新建行（邮箱唯一约束会直接报错，部署脚本
    第二次跑就崩），或每次重写管理员口令哈希（站长改过密码后被脚本重置回去）。
    """
    script = _load_script()
    await script.ensure_owner_accounts(session, admin_password="Str0ng-Owner-Key-9x")
    admin = await session.scalar(select(User).where(User.email == ADMIN_EMAIL))
    assert admin is not None
    first_hash = admin.password_hash
    first_id = admin.id

    await script.ensure_owner_accounts(session, admin_password="An0ther-Valid-Key-7z")

    total = await session.scalar(
        select(func.count()).select_from(User).where(User.email.in_([OWNER_EMAIL, ADMIN_EMAIL]))
    )
    assert total == 2, "重复执行不得新建账号"
    again = await session.scalar(select(User).where(User.email == ADMIN_EMAIL))
    assert again is not None
    assert again.id == first_id
    assert again.password_hash == first_hash, "已存在的管理员口令不得被覆盖"


@pytest.mark.asyncio
async def test_ensuring_accounts_repairs_a_missing_licence(
    session: AsyncSession,
) -> None:
    """读者账号已存在但授权丢了 → 补回永久授权。

    会让这条测试失败的生产改动：见到账号已存在就整段跳过。那样一个「账号在、
    授权没了」的库永远修不回来，而这正是 pg_restore 漏建表之后可能出现的形态。
    """
    script = _load_script()
    session.add(
        User(
            id=uuid.uuid4(),
            email=OWNER_EMAIL,
            role=UserRole.USER,
            status=UserStatus.ACTIVE,
        )
    )
    await session.flush()

    await script.ensure_owner_accounts(session, admin_password="Str0ng-Owner-Key-9x")

    owner = await session.scalar(select(User).where(User.email == OWNER_EMAIL))
    assert owner is not None
    licence = await session.scalar(select(License).where(License.user_id == owner.id))
    assert licence is not None, "缺失的授权必须被补回"
    assert licence.expire_at is None


@pytest.mark.asyncio
async def test_ensuring_accounts_leaves_other_accounts_alone(
    session: AsyncSession,
) -> None:
    """其他账号的角色、口令、授权一律不动。

    会让这条测试失败的生产改动：用「把所有 user 提成 admin」或「给所有 licence
    改成永久」这类图省事的写法。那会把演示账号变成管理员，是实打实的提权漏洞。
    """
    script = _load_script()
    other = User(
        id=uuid.uuid4(),
        email="someone-else@example.com",
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
    )
    session.add(other)
    await session.flush()

    await script.ensure_owner_accounts(session, admin_password="Str0ng-Owner-Key-9x")

    refreshed = await session.scalar(select(User).where(User.email == other.email))
    assert refreshed is not None
    assert refreshed.role is UserRole.USER, "不得把其他账号提成管理员"
    assert refreshed.password_hash is None
    assert await session.scalar(select(License).where(License.user_id == other.id)) is None
