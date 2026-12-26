"""Enumerations shared by models, schemas and services.

Every value is a ``StrEnum`` so it can be used directly in JSON payloads,
URL query strings and SQL comparisons without conversion. Values are the
wire format: they appear in the API and in the database, and once shipped
they must not be renamed.
"""

from __future__ import annotations

from enum import StrEnum

__all__ = [
    "ActivationCodeStatus",
    "AfdianOrderStatus",
    "AuditAction",
    "CallbackDirection",
    "CallbackResult",
    "CodeKind",
    "EntryType",
    "HighlightStatus",
    "LicenseStatus",
    "LinkKind",
    "NodeKind",
    "PaymentChannel",
    "PaymentOrderStatus",
    "PblMicroStatus",
    "PblSessionStatus",
    "PblSourceStatus",
    "PblTakedownStatus",
    "PropertyType",
    "PublishStatus",
    "ResultView",
    "SolveAttemptStatus",
    "SolveErrorStage",
    "SolveProblemStatus",
    "SolveVerdict",
    "SpaceVisibility",
    "SponsorCredentialType",
    "SponsorLookupStatus",
    "TokenAudience",
    "UploadSource",
    "UploadStatus",
    "UserRole",
    "UserStatus",
    "VisibleScope",
]


class UserRole(StrEnum):
    """Account role. Only ``admin`` can reach ``/admin`` (E1)."""

    USER = "user"
    ADMIN = "admin"


class UserStatus(StrEnum):
    """Account lifecycle state."""

    ACTIVE = "active"
    DISABLED = "disabled"
    DELETED = "deleted"


class CodeKind(StrEnum):
    """Activation code entitlement tier (A3 / decision Q6).

    Tiers differ only in visible spaces, validity period and whether
    attachments may be downloaded. No pricing semantics exist anywhere.
    """

    FULL = "full"
    TRIAL = "trial"
    INTERNAL = "internal"


class LicenseStatus(StrEnum):
    """Derived licence state (A6).

    ``expired`` still permits login; it only blocks content, which is why
    the status is stored rather than inferred from the timestamp alone --
    a revoked licence must not silently come back when its date passes.
    """

    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class SponsorCredentialType(StrEnum):
    """「已赞助，查询激活码」的凭据类型（D6）。

    表结构不绑定任何平台字段：订单号或邮箱只是两种可配置的自证凭据，
    具体规则以管理员录入的对照数据为准。
    """

    ORDER_NO = "order_no"
    EMAIL = "email"


class SponsorLookupStatus(StrEnum):
    """赞助发码对照行的发放状态（D6）。

    ``unused`` 是「待发放」空槽（凭据已录入、码未补录）；``issued`` 已发码
    未兑换；``redeemed`` 已被兑换。状态由码的真实状态派生同步，不手工维护。
    """

    UNUSED = "unused"
    ISSUED = "issued"
    REDEEMED = "redeemed"


class EntryType(StrEnum):
    """学习记录的产生来源（C1）。

    五个取值一一对应五种入口，**不是可自由填写的分类标签**。区分它们不是为了
    好看，而是因为 C1 与 F5 对其中两类有完全不同的处理规则：

    * ``widget_quiz`` 是书内组件的答题记录。F5 明令它「不并入 AI 命题模式的
      掌握度主计算」，所以聚合掌握度时必须把它排除在外 —— 排除的依据就是这个
      枚举值，而不是靠 payload 里的某个标记位。
    * ``quiz`` 是 AI 命题模式（E4）的作答记录，它才是掌握度的主计算输入。

    两者若混为一谈，用户点「记录这道题」就会悄悄改变掌握度色块，而这正是 F5
    要求「两套 UI 与数据完全区分」的原因。

    ``weakness`` / ``concept`` 来自费曼收尾清单（D7），前者是薄弱点、后者是
    概念记录；``feynman`` 是费曼过程本身的落库（A10 要求每轮答完即落库）。
    """

    WEAKNESS = "weakness"
    CONCEPT = "concept"
    QUIZ = "quiz"
    FEYNMAN = "feynman"
    WIDGET_QUIZ = "widget_quiz"
    #: 1.2（F73/冲突⑤）：费曼收尾判**正确**且复测/唱反调守住的概念。新 skill 要求
    #: 「无论有无薄弱点都写看板」，全对轮次也是有效巩固。与 weakness 一样只追加，
    #: 聚合时按「最新一次事件定状态」把对应概念翻 🟢 并计一次答对。
    FEYNMAN_PASS = "feynman_pass"
    #: 1.8.0 对话树：整轮探究轨迹（主干+分叉+偏航+关联）一行落库，round_id 幂等。
    #: 独立类型避免污染看板 feynman_rounds（只数 FEYNMAN 快照行）；聚合掌握度
    #: 不读它，仅供看板探究轨迹/追问热点/偏航统计/概念网络四板块。
    FEYNMAN_TREE = "feynman_tree"
    #: V2.0.0（V-C2）：大题刷题一次完整作答的**汇总**行。步骤级事件不进本表
    #: （solve_events 单独 append-only），这里每会话只落一条，避免 C6 的
    #: 300 条预算被步骤事件吃光。聚合掌握度不读它（与 feynman_tree 同理）。
    SOLVE = "solve"


class SolveProblemStatus(StrEnum):
    """抽取题目的审核状态机（V2.0.0 管理端审核闭环）。

    ``needs_review`` 是抽取任务的落点：启发式切题不保证切对，必须经管理员
    审核才对学生可见（``published``）。``rejected`` 是终态，保留行供审计。
    """

    DRAFT = "draft"
    NEEDS_REVIEW = "needs_review"
    PUBLISHED = "published"
    REJECTED = "rejected"


class SolveVerdict(StrEnum):
    """单步判定四态（V-D2：严禁冤枉）。

    ``uncertain`` 不是错误态而是诚实态：符号检查超时、白名单外表达式、
    数值抽样不一致都落它——不扣分、可申诉，绝不把「判不了」当成「答错」。

    ``skipped``（V2.0.5）：学生经二次确认后主动跳过的关键步。与 uncertain
    同属「不惩罚」阵营——不扣分、不产错题；区别是它由学生显式选择而非
    系统判不了，完成汇总里单独计数。
    """

    CORRECT = "correct"
    INCORRECT = "incorrect"
    UNCERTAIN = "uncertain"
    SKIPPED = "skipped"


class SolveAttemptStatus(StrEnum):
    """一次大题作答的生命周期。"""

    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


class SolveErrorStage(StrEnum):
    """改错题三台阶进度（V-A1）。

    ``none`` 尚未开始；``located`` 完成第一步（定位错步）；``explained``
    完成第二步（错因解释）；``corrected`` 完成第三步（订正通过）。
    """

    NONE = "none"
    LOCATED = "located"
    EXPLAINED = "explained"
    CORRECTED = "corrected"


class SolveErrorSource(StrEnum):
    """错题条目的来源（V2.0.0 补充需求）。

    ``attempt`` 来自大题陪写的真实作答；``auto`` 是系统自动命制的改错题
    （关键步骤被改成概念性错误，等待学生指出），attempt_id 为空。
    """

    ATTEMPT = "attempt"
    AUTO = "auto"


class HighlightStatus(StrEnum):
    """画线锚点的回找结果（I2）。

    只有两态，且 ``mismatch`` 不是错误态而是**诚实态**：I2 要求原文变动后
    「前端标灰显示原文已变动、保留数据不假装在原位」。如果这里没有 mismatch
    这一态，画线就只能二选一 —— 要么假装还在原位（骗用户），要么删掉数据
    （丢用户批注）。两态并存才让「数据留着、位置承认找不到」成为可表达的。

    ``active`` 表示锚点精确命中或经上下文消歧后唯一命中。I2 还规定文档被替换
    后重新解析成功要自动恢复 ``active``，所以这是可来回切换的，不是一次性终态。
    """

    ACTIVE = "active"
    MISMATCH = "mismatch"


class SpaceVisibility(StrEnum):
    """Who may see a space at all (F2 row-level scope)."""

    PRIVATE = "private"
    LICENSED = "licensed"
    PUBLIC = "public"


class NodeKind(StrEnum):
    """Tree entry type.

    ``folder`` is an addition to the ``md|base`` pair in the spec: a file
    tree cannot render directories that have no row, and folders must
    carry their own ``sort_order`` for drag sorting (B1).
    """

    MD = "md"
    BASE = "base"
    FOLDER = "folder"
    ASSET = "asset"


class PublishStatus(StrEnum):
    """Publication workflow state (E4)."""

    DRAFT = "draft"
    PUBLISHED = "published"
    HIDDEN = "hidden"


class VisibleScope(StrEnum):
    """Audience of a published node (E4)."""

    ALL = "all"
    BATCH = "batch"
    USERS = "users"


class LinkKind(StrEnum):
    """Inter-document reference type (B3 / B4).

    ``embed`` is ``![[...]]``; ``ref`` covers plain markdown links that
    resolve to a known node.
    """

    WIKILINK = "wikilink"
    EMBED = "embed"
    REF = "ref"


class PropertyType(StrEnum):
    """Inferred type of a frontmatter/.base property (D1 / D6).

    Determines which of the four ``PropertyValue`` columns is populated
    and which filter control the UI renders.
    """

    TEXT = "text"
    SELECT = "select"
    MULTI = "multi"
    DATE = "date"
    NUMBER = "number"
    BOOL = "bool"


class UploadSource(StrEnum):
    """Where an import batch came from (E2 / E3)."""

    ZIP = "zip"
    GIT = "git"
    SINGLE = "single"


class UploadStatus(StrEnum):
    """Import batch lifecycle.

    ``partial`` means some files imported and others failed; the report
    lists both, which is the normal outcome for a large vault.
    """

    PENDING = "pending"
    #: I12 names the initial state ``queued``. ``pending`` is kept because rows
    #: written before this stage carry it; the API maps it onto ``queued`` on
    #: the way out so the wire contract is exactly I12's set.
    QUEUED = "queued"
    RUNNING = "running"
    SUCCESS = "success"
    PARTIAL = "partial"
    #: I12's spelling of "some files imported, others failed". Same reasoning as
    #: QUEUED above: ``partial`` stays readable, ``partial_success`` is what the
    #: console shows.
    PARTIAL_SUCCESS = "partial_success"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AuditAction(StrEnum):
    """Audit trail verb (E10 / F7).

    Kept as an enum rather than free text so the admin filter dropdown is
    a fixed, queryable set instead of an ever-growing pile of strings.
    """

    LOGIN = "login"
    LOGIN_FAILED = "login_failed"
    LOGOUT = "logout"
    CODE_SENT = "code_sent"
    REGISTER = "register"
    TOKEN_REFRESH = "token_refresh"
    SESSION_KICKED = "session_kicked"
    NODE_READ = "node_read"
    NODE_CREATE = "node_create"
    NODE_UPDATE = "node_update"
    NODE_DELETE = "node_delete"
    NODE_PUBLISH = "node_publish"
    NODE_ROLLBACK = "node_rollback"
    IMPORT_START = "import_start"
    IMPORT_DONE = "import_done"
    GIT_SYNC = "git_sync"
    CODE_GENERATE = "code_generate"
    CODE_REVOKE = "code_revoke"
    CODE_EXTEND = "code_extend"
    USER_DISABLE = "user_disable"
    # Enabling an account is audited under its OWN verb rather than reusing
    # USER_DISABLE with a detail flag. An operator filtering the audit log for
    # "who re-enabled this account" needs one dropdown value that means exactly
    # that; if enable and disable shared a verb, the filter would return both
    # and the answer would live in a JSON detail field nobody queries. A
    # compliance log whose verbs mean the opposite of what they say is worse
    # than one with a gap in it.
    USER_ENABLE = "user_enable"
    LICENSE_EXTEND = "license_extend"
    CONFIG_UPDATE = "config_update"
    VIEW_SHARE = "view_share"
    #: An admin force-revoking a public share link. Distinct from VIEW_SHARE,
    #: which records a share being CREATED. The distinction is the point of the
    #: verb: "show me every share link an operator killed" is a security
    #: question (a leak was reported, what did we do about it), and answering it
    #: from the same verb that covers publishing would require reading detail
    #: payloads row by row.
    VIEW_SHARE_REVOKED = "view_share_revoked"
    SHARE_CREATE = "share_create"
    ASSET_DOWNLOAD = "asset_download"
    ACCOUNT_DELETE = "account_delete"
    RATE_LIMITED = "rate_limited"
    DEVTOOLS_ALERT = "devtools_alert"
    BURST_ALERT = "burst_alert"
    # Sales-channel (afdian) events. Recorded separately from CODE_GENERATE
    # so an operator can answer "which codes came from paid orders?" without
    # cross-referencing batches by hand.
    AFDIAN_ORDER_RECEIVED = "afdian_order_received"
    AFDIAN_CODE_ISSUED = "afdian_code_issued"
    AFDIAN_EMAIL_BOUND = "afdian_email_bound"
    AFDIAN_WEBHOOK_REJECTED = "afdian_webhook_rejected"
    # Payment-channel events. Kept distinct from the afdian verbs above so an
    # operator filtering the audit log can separate the two sales channels
    # without guessing from the target_type.
    #
    # Adding a member here REQUIRES a matching Alembic migration to widen the
    # ``audit_logs.action`` CHECK constraint (see 0006_audit_action_payment).
    # ``tests/test_migration_model_parity.py`` enforces this; without the
    # migration every write of the new verb fails at the database and aborts
    # the caller's transaction.
    PAYMENT_ORDER_CREATED = "payment_order_created"
    PAYMENT_NOTIFY_REJECTED = "payment_notify_rejected"
    PAYMENT_PAID = "payment_paid"
    PAYMENT_CANCELLED = "payment_cancelled"
    CODE_POOL_LOCKED = "code_pool_locked"
    CODE_POOL_RELEASED = "code_pool_released"
    ACTIVATION_BRUTE_FORCE_BLOCKED = "activation_brute_force_blocked"
    # Admin-console security events. Deliberately distinct from the generic
    # LOGIN_FAILED / RATE_LIMITED verbs rather than reusing them with a detail
    # field: an operator investigating "is someone attacking the console right
    # now" needs one filter that excludes the far noisier reader-side traffic.
    # The console is the highest-value target on the site, so its failures are
    # worth their own vocabulary.
    ADMIN_LOGIN_FAILED = "admin_login_failed"
    ADMIN_BRUTE_FORCE_BLOCKED = "admin_brute_force_blocked"
    ADMIN_PASSWORD_CHANGED = "admin_password_changed"
    # Two-step verification lifecycle. Grouped with the console verbs above so
    # the whole admin-security story is one filter.
    ADMIN_TOTP_ENABLED = "admin_totp_enabled"
    ADMIN_TOTP_DISABLED = "admin_totp_disabled"
    ADMIN_TOTP_FAILED = "admin_totp_failed"
    # A rejected upload: dangerous extension, zip bomb, or oversized archive.
    # Worth auditing despite being attacker-triggerable, because the endpoint is
    # already behind admin authentication -- so volume stays low and every row
    # means a real operator account tried it.
    UPLOAD_REJECTED = "upload_rejected"
    # I13 / I14 / I16 / I19: admin-console content and channel operations.
    #
    # Soft delete gets its OWN verb rather than reusing NODE_DELETE. I19 asks
    # "who deleted what", and a soft delete is recoverable while a hard delete
    # is not -- collapsing them would make the log unable to answer whether a
    # document can still be restored. Same reasoning for restore vs. update.
    NODE_SOFT_DELETE = "node_soft_delete"
    NODE_RESTORE = "node_restore"
    NODE_REPLACE = "node_replace"
    CHANNEL_CREATE = "channel_create"
    #: Key rotation. I19 requires the log to record THAT a Key changed, never
    #: the Key itself -- ``detail_json`` carries the channel id and nothing else.
    CHANNEL_KEY_ROTATE = "channel_key_rotate"
    CHANNEL_TOGGLE = "channel_toggle"
    #: The balance watchdog suspending or restoring a paid channel. Kept apart
    #: from CHANNEL_TOGGLE because an operator filtering for "who switched this
    #: channel off" must not get automated budget actions mixed in -- those are
    #: not a person's decision and should be trivially separable.
    CHANNEL_BALANCE_GUARD = "channel_balance_guard"
    #: v2.0.4：管理员硬删模型通道（站主要求「模型通道里可以删除模型」）。
    #: 与 CHANNEL_TOGGLE 分开——停用可恢复、删除不可恢复，审计必须能单独
    #: 过滤「谁删了哪条通道」。detail 只记 name/model，绝不记 Key 与地址。
    CHANNEL_DELETE = "channel_delete"
    #: V2.3.0 Micro PBL 后台动作（迁移 0050 同步扩 CHECK）。发布与编辑分开记：
    #: 「谁放行了这个微项目」是内容安全问题，不能和改错别字混在一个动词里。
    PBL_MICRO_EDIT = "pbl_micro_edit"
    PBL_MICRO_REVIEW = "pbl_micro_review"
    PBL_IMPORT = "pbl_import"
    PBL_SOURCE_REVIEW = "pbl_source_review"
    PBL_PATH_EDIT = "pbl_path_edit"
    PBL_PROMPT_UPDATE = "pbl_prompt_update"
    PBL_TAKEDOWN = "pbl_takedown"
    #: v4.0.0 AI 课程工作室（迁移 0057 同步扩 CHECK）：新建 / 确认大纲 / 对话改动 / 回退 /
    #: 分支 / 模拟学生 / 保存 / 删除都记这一个动词，detail 里写具体动作。
    PBL_STUDIO = "pbl_studio"
    #: The pool watchdog topping up available codes on its own. Separate from
    #: CODE_GENERATE so "how many codes did the system mint without a human
    #: asking" is one filter, not a guess over detail payloads.
    CODE_AUTO_RESTOCK = "code_auto_restock"
    #: An operator handing a code to a specific account by hand (offline transfer,
    #: a dropped callback, a gift). Kept apart from CODE_BIND -- which is the
    #: payment callback's own binding -- so "which licences did a human grant
    #: without a payment" is one filter. This is the audit that makes manual
    #: issuance accountable.
    CODE_ADMIN_BIND = "code_admin_bind"
    TAG_CREATE = "tag_create"
    TAG_UPDATE = "tag_update"
    TAG_DELETE = "tag_delete"
    TEMP_CLEANUP = "temp_cleanup"
    IMPORT_RETRY = "import_retry"
    #: v1.6 需求9：管理员删除整本知识库（硬删，级联）。与 NODE_DELETE 分开：
    #: 「谁删了哪本书」是独立的安全问题，不该淹没在文档级删除里。
    SPACE_DELETE = "space_delete"
    #: v1.6 需求11：管理员自定义任意用户 Credits（可加可减）。与支付/邀请
    #: 的自动 grant 分开，人工调整必须能单独过滤审计。
    CREDIT_ADJUST = "credit_adjust"
    # ---------------- free trial & sponsor lookup (v1.9) ----------------
    #: 免激活码试用注册成功。与 REGISTER（激活码注册）分开，转化漏斗与
    #: 「谁在什么时候开始试用」都能单独过滤。
    TRIAL_REGISTER = "trial_register"
    #: 管理员对单个用户手动延长试用 N 天（D5，送博主/内测）。
    TRIAL_EXTEND = "trial_extend"
    #: 已登录用户用激活码直接兑换开通（试用中购买/到期后激活的闭环路径）。
    TRIAL_REDEEM = "trial_redeem"
    #: 赞助凭据查询命中。留痕只记凭据类型与哈希前 8 位 + IP，绝不记明文。
    SPONSOR_LOOKUP = "sponsor_lookup"
    #: 管理员录入/导入赞助发码对照（D6）。
    SPONSOR_IMPORT = "sponsor_import"
    #: 管理员删除对照行。
    SPONSOR_DELETE = "sponsor_delete"
    #: 每日定时任务：到期提醒邮件发送（去重标记防重发）。
    TRIAL_MAIL_SENT = "trial_mail_sent"
    #: 每日定时任务：超 30 天未激活账号的学习数据逻辑删除（D3）。
    TRIAL_DATA_PURGE = "trial_data_purge"
    #: 管理员查看用户发给 AI 的内容（1.2.1 任务B，站主改约 I20）。
    AI_CONTENT_VIEW = "ai_content_view"
    #: 管理员导出用户 AI 内容为 .md。
    AI_CONTENT_EXPORT = "ai_content_export"
    #: 管理员下载用户自建库上传的原始文件。
    SELF_BUILD_FILE_DOWNLOAD = "self_build_file_download"
    #: V2.0.0：管理员审核抽取题目（发布/驳回）。与 NODE_PUBLISH 分开——
    #: 「谁放行了哪道练习题」是独立的内容安全问题，不该淹没在文档发布里。
    SOLVE_REVIEW = "solve_review"


class TokenAudience(StrEnum):
    """JWT audience, isolating admin and user sessions (A4 / E1).

    A user access token carries the ``user`` audience and is rejected by
    admin routes, and vice versa. Isolating by audience rather than by a
    role claim means a leaked user token cannot be replayed against
    ``/admin`` even if the role check were ever bypassed.
    """

    USER = "kb-site-user"
    ADMIN = "kb-site-admin"


class ResultView(StrEnum):
    """Result presentation mode (D3)."""

    LIST = "list"
    CARDS = "cards"
    TABLE = "table"
    GRAPH = "graph"


class AfdianOrderStatus(StrEnum):
    """Lifecycle of an afdian order as *this site* tracks it.

    Deliberately not the platform's own ``status`` field (where ``2`` means
    paid): that number describes the payment, while this enum describes what
    the site has *done* about it. Keeping them separate is what makes the
    "paid but the buyer left no email" case representable -- a state the
    platform has no word for, because from its side the transaction simply
    succeeded.

    Members:
        UNPAID: the platform has not reported ``status == 2`` yet. Recorded
            so a later webhook for the same order is recognisable, but no
            code is minted.
        PENDING_EMAIL: paid, but no address could be parsed from the order
            remark. Parks here until an admin binds an email by hand.
        ISSUED: paid and bound to an email; an activation code has been
            minted and shown to the buyer once.
        REDEEMED: the minted code has since been consumed by a registration.
        MANUAL: created by an admin rather than by the platform, e.g. to
            honour a payment that arrived outside afdian.
    """

    UNPAID = "unpaid"
    PENDING_EMAIL = "pending_email"
    ISSUED = "issued"
    REDEEMED = "redeemed"
    MANUAL = "manual"


class PaymentChannel(StrEnum):
    """Which sales channel placed an order.

    Recorded on the order row rather than inferred from the order number's
    shape, because afdian orders live in their own table and this enum exists
    for the channels that share ``payment_orders``. Keeping the discriminator
    explicit means a second gateway can be added without touching existing
    rows or the queries that filter on it.
    """

    # v2.2.1 历史兼容：虎皮椒渠道已下线，不再新建此渠道订单；保留枚举值
    # 供历史订单行读取。
    HUPIJIAO = "hupijiao"
    AFDIAN = "afdian"
    # v1.4: own QR code, usable after ICP filing. A personal收款码 has NO payment
    # callback, so settlement is manual: the buyer quotes the order number and the
    # operator confirms receipt in the console. Kept in this enum (rather than a
    # separate table) so the existing order list, audit and idempotency apply.
    MANUAL = "manual"


class PaymentOrderStatus(StrEnum):
    """Lifecycle of a payment order (state machine: pending → paid / cancelled).

    Both terminal states are one-way. Nothing moves a ``paid`` order back to
    ``pending``, and nothing reopens a ``cancelled`` one: a refund is recorded
    on the platform side and surfaced through ``platform_status``, not by
    rewinding this field. That restriction is what makes the callback handler
    idempotent — a repeated notification arriving after the order is terminal
    is recognisable as a duplicate without consulting the platform again.

    Members:
        PENDING: created and awaiting payment. Holds a locked activation code
            until the daily cleanup cancels it.
        PAID: the platform reported ``status == OD`` and the amount matched.
            The code is bound to the buyer's email.
        CANCELLED: never paid within the retention window, or explicitly
            abandoned. Its locked code has been returned to the pool.
    """

    PENDING = "pending"
    PAID = "paid"
    CANCELLED = "cancelled"
    #: v1.4: buyer claims to have paid via the operator's own QR code. There is no
    #: gateway callback for a personal收款码, so the order waits here until the
    #: operator confirms receipt in the console. Distinct from PENDING because the
    #: daily stale-order cleanup must NOT cancel an order somebody says they paid.
    PENDING_MANUAL = "pending_manual"


class ActivationCodeStatus(StrEnum):
    """Where a code is in the pool.

    Until this column existed, redeemability was derived from three nullable
    timestamps (``used_at``, ``revoked_at``, ``expire_at``). That worked for
    the afdian flow, which mints a code *after* payment, but it cannot express
    the state a pre-generated pool needs: a code that is neither used nor
    revoked, yet must not be handed out because an unpaid order is holding it.
    ``LOCKED`` is that state, and it is the reason the pool can be pre-filled
    without risking double-issue.

    The existing ``is_redeemable`` property remains the authority for whether a
    *buyer* may consume a code; this enum is the authority for whether the pool
    may *allocate* one. They agree because a locked code is also unusable.

    Members:
        AVAILABLE: in the pool, unallocated, not expired.
        LOCKED: held by a pending order. Returns to AVAILABLE if that order
            is cancelled or times out.
        USED: consumed. Terminal — never deleted, kept indefinitely so a buyer
            can always be looked up by code.
        EXPIRED: past ``expire_at``. Terminal.
        REVOKED: withdrawn by an admin. Terminal.
    """

    AVAILABLE = "available"
    LOCKED = "locked"
    USED = "used"
    EXPIRED = "expired"
    REVOKED = "revoked"


class CallbackDirection(StrEnum):
    """How a payment status reached us.

    Distinguishing these matters for diagnosis: a paid order whose only record is
    a ``query`` entry means the gateway's notification was lost, which is worth
    knowing about even though the buyer was served correctly. A ``manual`` entry
    means no machine verified anything -- an operator asserted the payment and is
    accountable for it, which is exactly what the row must say later.
    """

    NOTIFY = "notify"
    QUERY = "query"
    MANUAL = "manual"


class CallbackResult(StrEnum):
    """Outcome of handling one payment status report.

    Written to ``payment_callbacks`` for every attempt, including the rejected
    ones. This is the table an operator reads when a buyer says they paid and
    got nothing: the raw payload plus this verdict answers whether the
    notification never arrived, failed its signature check, failed the amount
    comparison, or was a duplicate of one already processed.

    Note that a rejected callback still gets an HTTP ``success`` response — the
    platform retries anything else six times, and a forged or mismatched
    notification should be *logged*, not amplified. The rejection is recorded
    here and in the audit trail, not in the status code.
    """

    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    REJECTED_SIGNATURE = "rejected_signature"
    REJECTED_AMOUNT = "rejected_amount"
    REJECTED_STATUS = "rejected_status"
    NOT_FOUND = "not_found"
    ERROR = "error"


class PblMicroStatus(StrEnum):
    """Lifecycle of one Micro PBL (V2.3.0).

    Only ``published`` rows are visible to students. ``pending`` is the human
    review gate: nothing generated by a model or bulk-imported can skip it.
    """

    DRAFT = "draft"
    PENDING = "pending"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class PblSourceStatus(StrEnum):
    """Review state of a registered content source (V2.3.0)."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class PblSessionStatus(StrEnum):
    """Where one learner stands in one Micro PBL run (V2.3.0)."""

    ACTIVE = "active"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


class PblTakedownStatus(StrEnum):
    """Copyright complaint workflow (V2.3.0, 规划 §五-6).

    received -> suspended (content hidden) -> reviewing -> restored | removed.
    """

    RECEIVED = "received"
    SUSPENDED = "suspended"
    REVIEWING = "reviewing"
    RESTORED = "restored"
    REMOVED = "removed"
