"""ORM models.

Alembic's ``env.py`` imports this package so ``Base.metadata`` is fully
populated before autogenerate runs. **Every model must be imported here** --
a model defined but not imported is invisible to migrations, and the
resulting table silently never gets created.

Batch 13's test suite asserts that the set of mapped classes matches the
set of tables in the spec, so an omission fails loudly rather than showing
up as a missing table in production.
"""

from __future__ import annotations

from app.models.activation import ActivationCode, License
from app.models.afdian import AfdianOrder
from app.models.ai_channel import ChannelUsage, ModelChannel
from app.models.ai_chart import AiChart
from app.models.ai_message import AiUserMessage
from app.models.credit import CreditAccount, CreditTransaction
from app.models.detached_space import DetachedSpace
from app.models.feynman_tree import FeynmanNode, FeynmanSession
from app.models.highlight import Highlight
from app.models.learning import LearningEntry
from app.models.link import Link
from app.models.log import AccessLog, AuditLog
from app.models.node import Frontmatter, Node, NodeContent, NodeVersion
from app.models.note_ai import NoteAiResult
from app.models.payment import PaymentCallback, PaymentOrder
from app.models.payment_cancel import PaymentCancelUsage
from app.models.pbl import (
    ContentSource,
    PblAuthoringMessage,
    PblAuthoringRevision,
    PblAuthoringSession,
    PblEvent,
    PblL4Unlock,
    PblMastery,
    PblMicro,
    PblMicroKnowledge,
    PblPath,
    PblPathReview,
    PblSession,
    PblTakedown,
)
from app.models.project_workspace import ProjectWorkspace
from app.models.prompt_template import PromptTemplate
from app.models.property_index import PropertyIndex, PropertyValue
from app.models.self_build import MinerUToken, ParseJob, ParseQuota
from app.models.session import LoginSession, VerificationCode
from app.models.share import ShareLink
from app.models.site_config import CONFIG_KEYS, SiteConfig
from app.models.solve import (
    SolveAttempt,
    SolveErrorItem,
    SolveEvent,
    SolveProblem,
    SolveRefStep,
    SolveStep,
)
from app.models.space import Space
from app.models.sponsor_lookup import SponsorLookup
from app.models.tag import NodeTag, Tag
from app.models.trial import AiDailyUsage
from app.models.upload import UploadBatch
from app.models.user import User, UserStar
from app.models.user_activation import UserActivation
from app.models.view import View

__all__ = [
    # identity & access
    "User",
    "UserStar",
    "ActivationCode",
    "License",
    "UserActivation",
    "LoginSession",
    "VerificationCode",
    # content
    "Space",
    "DetachedSpace",
    "Node",
    "NodeContent",
    "NodeVersion",
    "Frontmatter",
    "Tag",
    "NodeTag",
    "Link",
    # filtering & presentation
    "PropertyIndex",
    "PropertyValue",
    "View",
    "ShareLink",
    # operations
    "UploadBatch",
    "AccessLog",
    "AuditLog",
    "SiteConfig",
    "CONFIG_KEYS",
    # sales channel
    "AfdianOrder",
    "PaymentOrder",
    "PaymentCallback",
    "PaymentCancelUsage",
    # AI gateway (A 组) -- 通道注册与用量账本
    "ModelChannel",
    "ChannelUsage",
    # AI 交互图解（v2.4.0）-- 仅语义 JSON，与用户文字回答绑定保存
    "AiChart",
    # 账号同步的「我的项目本」快照（v2.5.0）
    "ProjectWorkspace",
    # skill 转写 (D 组) -- 压缩提示的版本与内容哈希，配置类不属用户态
    "PromptTemplate",
    # Credits (v1.4) -- 平台通用货币与只追加流水
    "CreditAccount",
    "CreditTransaction",
    # 自建库 (v1.3) -- 解析额度、MinerU 令牌池、解析任务
    "ParseQuota",
    "MinerUToken",
    "ParseJob",
    # user learning state (C 组) -- 两张用户态表
    #
    # 刻意单独成组并留这条注释：C2 / H4 / J5 规定它们不进 search_vector、不进
    # links 图谱、不进 Redis、不进 version_service。把它们与内容类模型分开列，
    # 是为了让下次有人往这一组里加东西时，先看见这条纪律。
    "LearningEntry",
    "Highlight",
    # 费曼对话树 (v3.3.0) -- 同属用户态，可更新、可续学
    "FeynmanSession",
    "FeynmanNode",
    # 试用与赞助发码 (v1.9) -- 每日 AI 计数台账与凭据对照表
    "AiDailyUsage",
    "SponsorLookup",
    # 用户→AI 输入台账 (1.2.1 任务B) -- 站主改约 I20，管理端可见可导出
    "AiUserMessage",
    # V3.6.0 笔记的 AI 结果 -- 另存，不写回笔记正文
    "NoteAiResult",
    # V2.0.0 大题刷题与改错题 -- 内容态两表 + 用户态四表（V-C1/V-C2 纪律见模块）
    "SolveProblem",
    "SolveRefStep",
    "SolveAttempt",
    "SolveStep",
    "SolveEvent",
    "SolveErrorItem",
    # V2.3.0 Micro PBL -- 内容态四表 + 用户态五表 + 投诉单（纪律见模块 docstring）
    "ContentSource",
    "PblMicro",
    "PblMicroKnowledge",
    "PblPath",
    "PblSession",
    "PblEvent",
    "PblMastery",
    "PblL4Unlock",
    "PblPathReview",
    "PblTakedown",
    "PblAuthoringMessage",
    "PblAuthoringRevision",
    "PblAuthoringSession",
]
