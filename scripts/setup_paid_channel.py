r"""Register the paid DeepSeek fallback channel (idempotent, key from env only).

站主要求：GLM 免费通道不可用时自动落到付费通道。本脚本把那条通道写进
``model_channels``，密钥**只从环境变量** ``DEEPSEEK_API_KEY`` 读取，绝不写进代码、
迁移或任何提交物（C7 的密钥纪律与 I7 的「密码从环境变量读取」一致）。

幂等：按 ``name`` 判断是否已建过。重复运行只会刷新密钥与 base_url，不会建第二行
（同一 model 允许多行，但同一 name 唯一，运营靠 name 认行）。

用法（密钥只在这一条命令的环境里存在，进程结束即消失）::

    DEEPSEEK_API_KEY=sk-... python scripts/setup_paid_channel.py

Windows PowerShell::

    $env:DEEPSEEK_API_KEY="sk-..."; python scripts\\setup_paid_channel.py

未设置环境变量时脚本**报错退出**，不会建一条没有密钥的通道。
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))

from sqlalchemy import select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.security import derive_fernet_key, encrypt_secret  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.models.ai_channel import ModelChannel  # noqa: E402

try:
    from app.services.ai_gateway.routing import MODEL_DEEPSEEK_FLASH
except ImportError:
    # 容器镜像还没重建到包含该常量的版本时兜底。值必须与 routing.py 里的
    # MODEL_DEEPSEEK_FLASH 逐字一致（实测可用的型号标识）。
    MODEL_DEEPSEEK_FLASH = "deepseek-flash"

#: 运营在后台认行用的名字。带上站主给的字面型号，便于追溯「为什么是这个 model」。
CHANNEL_NAME = "deepseek-paid-fallback"

#: DeepSeek 的 OpenAI 兼容根地址。stream.py 会自己拼 ``/chat/completions``。
BASE_URL = "https://api.deepseek.com"

#: 付费通道没有公开的并发/RPM 承诺，保守登记。A6 的三维窗口会在此基础上再留
#: 20% 余量，所以实际同时在途最多 4。宁可排队，不吃超限罚款。
UPSTREAM_MAX_CONCURRENCY = 5
UPSTREAM_MAX_RPM = 60
UPSTREAM_MAX_TPM = 200_000

#: 权重参与 A5 的槽位计算。给得比免费通道高：它是付费的，本来就该扛更多。
WEIGHT = 30


async def main() -> int:
    """Create or refresh the paid fallback channel.

    创建或刷新付费后备通道。

    Returns:
        int: 0 on success, 2 when the key is missing from the environment.
    """
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        print(
            "[refused] DEEPSEEK_API_KEY 未设置。密钥不进代码也不进文档，"
            "请在命令行以环境变量形式传入后重试。",
            file=sys.stderr,
        )
        return 2

    settings = get_settings()
    fernet = derive_fernet_key(settings.secret_key)
    factory = get_session_factory()

    async with factory() as session:
        row = (
            await session.execute(
                select(ModelChannel).where(ModelChannel.name == CHANNEL_NAME)
            )
        ).scalar_one_or_none()

        if row is None:
            row = ModelChannel(
                name=CHANNEL_NAME,
                provider="deepseek",
                model=MODEL_DEEPSEEK_FLASH,
                base_url=BASE_URL,
                key_encrypted=encrypt_secret(key, fernet),
                upstream_max_concurrency=UPSTREAM_MAX_CONCURRENCY,
                upstream_max_rpm=UPSTREAM_MAX_RPM,
                upstream_max_tpm=UPSTREAM_MAX_TPM,
                weight=WEIGHT,
                enabled=True,
            )
            session.add(row)
            await session.commit()
            print(f"[created] {CHANNEL_NAME} model={MODEL_DEEPSEEK_FLASH}")
            return 0

        refreshed = False
        if row.base_url != BASE_URL:
            row.base_url = BASE_URL
            refreshed = True
        if row.model != MODEL_DEEPSEEK_FLASH:
            row.model = MODEL_DEEPSEEK_FLASH
            refreshed = True
        row.key_encrypted = encrypt_secret(key, fernet)
        refreshed = True
        await session.commit()
        if refreshed:
            print(f"[updated] {CHANNEL_NAME} (key 已刷新, model={row.model})")
        else:
            print(f"[noop] {CHANNEL_NAME}")
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
