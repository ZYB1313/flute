/**
 * I7–I19 后台管理的 wire 类型。
 *
 * **这些 interface 是显式白名单，不是后端模型的镜像。**
 * 门禁一要求「前端抓包与 DOM 内不存在 Key 与 base_url」，所以 `ChannelRow`
 * 里根本没有 `base_url` 字段，也没有任何形式的完整 Key —— 只有 `key_mask`。
 * 后端多返回一个字段不会让它自动出现在页面上：模板只渲染这里声明过的字段。
 *
 * 真正的防线在后端的 `_channel_out`（它也是白名单）。两层白名单的意义是：
 * 任何一层被误改，另一层仍然挡得住。
 */

/** 书籍列表的一行（I9 要求的全部列）。 */
export interface SpaceRow {
  id: string;
  slug: string;
  name: string;
  description: string | null;
  visibility: string;
  node_count: number;
  is_archived: boolean;
  documents: number;
  tags: number;
  graph_nodes: number;
  size_bytes: number;
  last_import_at: string | null;
}

/** 新建书的入参。 */
export interface SpaceCreatePayload {
  name: string;
  slug?: string;
  description?: string;
  visibility?: string;
}

/** 书籍详情。 */
export interface SpaceDetail extends Omit<SpaceRow, "node_count"> {
  node_count?: number;
}

/** 管理端文件树的一个节点。**含已软删节点**。 */
export interface SpaceTreeNode {
  id: string;
  parent_id: string | null;
  path: string;
  title: string;
  kind: string;
  size: number;
  published_status: string;
  /** 非空表示已软删：前端灰显并给出「恢复」按钮（I13）。 */
  deleted_at: string | null;
  updated_at: string | null;
}

/** 该书的一个标签。 */
export interface SpaceTagRow {
  name: string;
  slug: string;
  node_count: number;
}

/** 标签增删改后返回的重算结果。 */
export interface TagMutationResult {
  name?: string;
  removed?: number;
  documents: number;
  tags: number;
  graph_nodes: number;
}

/** I12 写死的任务状态集合。 */
export type BatchStatus = "queued" | "running" | "success" | "partial_success" | "failed";

/** 四段进度（I10）。 */
export interface BatchProgress {
  batch_id: string;
  status: BatchStatus;
  stages: string[];
  current_stage: string;
  completed_stages: number;
  processed: number;
  added: number;
  updated: number;
  skipped: number;
  failed: number;
}

/** 失败清单（I12：可一键复制）。 */
export interface BatchFailureList {
  items: { path: string; reason: string }[];
  /** 预先拼好的整段文本，复制按钮直接用它。 */
  text: string;
  /** 失败发生在哪一段：extract 或 persist。 */
  stage: string;
}

/** 替换单文档的结果。 */
export interface ImportReplaceResult {
  node_id: string;
  sha256: string;
  bytes: number;
}

/**
 * 通道列表的一行（I16）。
 *
 * 刻意**没有** base_url、没有 key_encrypted、没有 api_key。
 */
export interface ChannelRow {
  id: string;
  name: string;
  provider: string;
  model: string;
  /** 形如 sk-****abcd。空串表示未配置。 */
  key_mask: string;
  key_configured: boolean;
  weight: number;
  /** 免费/付费分类（新增时选定）。路由按它做成本感知分配。 */
  tier: "free" | "paid";
  upstream_max_concurrency: number;
  upstream_max_rpm: number;
  upstream_max_tpm: number;
  health_score: number;
  cooldown_until: string | null;
  success_count: number;
  fail_count: number;
  enabled: boolean;
  /**
   * 余额看门狗自动停用的原因（目前仅 "balance_low"）。null 表示正常启用或
   * 人工停用——界面据此区分「机器因余额停的」和「你自己停的」。
   */
  auto_disabled_reason: string | null;
  created_at: string | null;
}

/** 单通道余额查询结果。 */
export interface ChannelBalanceOut {
  supported: boolean;
  currency: string | null;
  /** 字符串形式的金额，避免 JS 浮点误差；null 表示查不到。 */
  balance: string | null;
  floor_cny: string;
  auto_disabled_reason: string | null;
  enabled: boolean;
}

/** 全通道余额列表的一项。 */
export interface ChannelBalanceRow {
  channel_id: string;
  name: string;
  provider: string;
  enabled: boolean;
  auto_disabled_reason: string | null;
  currency: string | null;
  balance: string | null;
}

/**
 * v2.0.5 连通性探测结果（固定形状）。
 *
 * 泄漏门禁同样适用：只有状态/延迟/固定文案，**没有** base_url、Key、上游原文。
 */
export interface ChannelProbeOut {
  ok: boolean;
  /** 网络可达但业务失败（限流/Key 无效/上游报错）也算 reachable。 */
  reachable: boolean;
  latency_ms: number | null;
  error_kind: string;
  message: string;
  checked_at: string | null;
  status: number | null;
}

/** 通道列表用的探测结果（带通道 id）。 */
export interface ChannelProbeRow extends ChannelProbeOut {
  channel_id: string;
}

/** 自建库主通道/模型池条目的探测结果。 */
export interface SelfBuildProbeRow extends ChannelProbeOut {
  /** "main" 或 "pool:{index}"。 */
  target: string;
  model: string;
  label: string;
}

/** v2.0.6：大题陪写专用模型池条目的探测结果（需求⑧）。只有名称/模型，无地址与 Key。 */
export interface SolvePoolProbeRow extends ChannelProbeOut {
  /** 条目名称（缺省为模型名）。 */
  label: string;
  model: string;
}

/** 新增通道的入参。base_url 只进不出。 */
export interface ChannelCreatePayload {
  name: string;
  provider: string;
  model: string;
  base_url: string;
  api_key: string;
  upstream_max_concurrency: number;
  upstream_max_rpm: number;
  upstream_max_tpm: number;
  weight?: number;
  /** 不填默认免费，与后端默认一致。 */
  tier?: "free" | "paid";
  enabled?: boolean;
}

/** 按天只读用量。 */
export interface ChannelUsageRow {
  date: string | null;
  channel_id: string | null;
  model: string;
  requests_ok: number;
  requests_429: number;
  requests_fail: number;
  requests_queued: number;
  tokens_in: number;
  tokens_out: number;
  p95_first_token_ms: number | null;
  avg_latency_ms: number | null;
}

/** 生成批次的入参（B2 四个旋钮全在）。 */
export interface CodeBatchCreatePayload {
  count: number;
  label: string;
  kind?: string;
  seats?: number;
  space_id?: string | null;
  expire_days?: number;
  valid_from_days?: number;
}

/** 生成批次的结果。**codes 是明文，只出现这一次。** */
export interface CodeBatchResult {
  batch: string;
  count: number;
  codes: string[];
}

/** 批次列表的一行。 */
export interface ActivationBatch {
  batch: string;
  total: number;
  used: number;
  revoked: number;
  seats: number;
  created_at: string | null;
  expire_at: string | null;
}

/** 单个激活码（只有前缀）。 */
export interface ActivationCodeRow {
  id: string;
  code_prefix: string;
  batch: string;
  kind: string;
  status: string;
  space_id: string | null;
  seats: number;
  seats_used: number;
  valid_from: string | null;
  expire_at: string | null;
  revoked_at: string | null;
  created_at: string | null;
}

/** 一条水位线及其已触发的处置动作。 */
export interface WatermarkLine {
  threshold_percent?: number;
  threshold_mb?: number;
  triggered: boolean;
  action: string;
}

/** I18 系统状态：纯数字，无图表数据、无阈值可改项。 */
export interface SystemStatus {
  disk: {
    total_bytes: number | null;
    used_bytes: number | null;
    free_bytes: number | null;
    used_percent: number | null;
    watermarks: WatermarkLine[];
  };
  memory: {
    total_mb: number | null;
    available_mb: number | null;
    watermarks: WatermarkLine[];
  };
  ai: {
    global_valve: number | null;
    in_flight: number | null;
    queue_length: number | null;
    degraded: boolean | null;
    breaker_open_count: number | null;
    alerts: unknown[];
    enabled_channels: number;
    requests_ok: number;
    requests_429: number;
    requests_fail: number;
    requests_queued: number;
    rate_429_percent: number;
    p95_first_token_ms: number | null;
  };
}

// ---------------------------------------------------------------------------
// 用户账号管理
// ---------------------------------------------------------------------------

/**
 * 用户列表的一行。
 *
 * 与后端 `admin/users.py::list_users` 的白名单逐字对应。**没有** password_hash、
 * totp_secret 之类的字段 —— 后端不返回，这里也不声明，两层各自独立挡一次。
 */
export interface AdminUserRow {
  id: string;
  email: string;
  role: string;
  /** active / disabled。deleted 的用户后端已过滤掉，不会出现在列表里。 */
  status: string;
  /** 许可证的有效状态；没买过的用户为 null。 */
  license_status: string | null;
  license_expire_at: string | null;
  last_login_at: string | null;
  login_count: number;
  /** v1.9 派生访问状态：activated / trial / expired。 */
  access_state?: string;
  trial_end?: string | null;
  trial_days_left?: number;
  trial_extended_by?: number | null;
  data_expires_at?: string | null;
}

/** 分页元信息，后端 `ok()` 包装里的 meta。 */
export interface AdminUserPage {
  items: AdminUserRow[];
  meta: { page: number; size: number; total: number; pages: number };
  /** 改角色时操作者要填哪种凭据：开了两步验证填动态码，否则填登录密码。 */
  confirm_with?: "code" | "password";
  /** 当前登录的管理员 id：自己那一行不提供改角色。 */
  me?: string;
}

// ---------------------------------------------------------------------------
// 大题陪写：APK 镜像更新检查
// ---------------------------------------------------------------------------

/**
 * `POST /admin/solve/apk-check` 的结果。字段全部可选：后端端点由另一条工作线
 * 落地，形状未冻结前前端只取能用的字段展示，多余字段不渲染（白名单纪律）。
 */
export interface ApkCheckOut {
  /** 仍在后台下载（v3.5.0）：页面稍后再查一次。 */
  pending?: boolean;
  /** GitHub 上游最新版本号；查不到为 null。 */
  latest_version?: string | null;
  /** 当前镜像已固定的版本。 */
  current_version?: string | null;
  /** 是否有新版本可镜像。 */
  update_available?: boolean;
  /** 给运营看的一句话结论。 */
  message?: string;
}

// ---------------------------------------------------------------------------
// 大题陪写：模型池实时繁忙度（v2.0.4）
// ---------------------------------------------------------------------------

/**
 * 池繁忙度的一项。与后端 `solve/pool.py::pool_status` 的白名单逐字对应：
 * **只有布尔标记（has_own_endpoint / has_own_key），没有 base_url 或 Key**。
 */
export interface SolvePoolStatusEntry {
  label: string;
  model: string;
  weight: number;
  /** 当前在途调用数（进程内计数，驱动选路）。 */
  inflight: number;
  /** 限流冷却剩余秒数；0 表示不在冷却。 */
  cooldown_remaining: number;
  max_concurrency: number;
  enable_thinking: boolean;
  has_own_endpoint: boolean;
  has_own_key: boolean;
}

/** GET /admin/solve/pool-status 的结果。 */
export interface SolvePoolStatus {
  configured: boolean;
  entries: SolvePoolStatusEntry[];
}