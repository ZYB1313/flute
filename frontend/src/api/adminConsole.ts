/**
 * I7–I19 后台管理接口封装。
 *
 * 与既有 `adminApi.ts` 分开而不是往里塞：那个模块是「站点配置 + 两条销售通道 +
 * 上传」，本模块是「书籍内容治理 + 通道 + 激活码 + 系统状态」。两组的页面不同、
 * 生命周期不同，混在一个文件里会让后来者找不到某个端点属于哪一页。
 *
 * **泄漏门禁（门禁一）在这里的体现**：本模块没有任何函数的返回类型里含
 * `base_url` 或明文 Key。类型定义在 `adminConsoleTypes.ts`，是**显式白名单**，
 * 后端就算多返回一个字段，TypeScript 侧也不会把它渲染出来 —— 但真正的防线在
 * 后端的 `_channel_out`，前端类型只是第二道。
 */
import { adminDelete, adminGet, adminPatch, adminPost, adminPut, adminUpload } from "@/api/adminClient";
import type {
  ActivationBatch,
  ActivationCodeRow,
  AdminUserPage,
  ApkCheckOut,
  BatchFailureList,
  BatchProgress,
  ChannelCreatePayload,
  ChannelRow,
  ChannelBalanceOut,
  ChannelBalanceRow,
  ChannelProbeOut,
  ChannelProbeRow,
  ChannelUsageRow,
  CodeBatchCreatePayload,
  CodeBatchResult,
  ImportReplaceResult,
  SpaceCreatePayload,
  SpaceDetail,
  SpaceRow,
  SpaceTagRow,
  SelfBuildProbeRow,
  SolvePoolProbeRow,
  SolvePoolStatus,
  SpaceTreeNode,
  SystemStatus,
  TagMutationResult,
} from "@/api/adminConsoleTypes";

// ---------------------------------------------------------------------------
// I9 书籍列表 / 新建
// ---------------------------------------------------------------------------

/** 全部书籍（含每行统计）。 */
export function listSpaces(): Promise<SpaceRow[]> {
  return adminGet<SpaceRow[]>("/admin/spaces");
}

/** 新建书。重名或同标识会被后端拒绝，不会覆盖已有书籍。 */
export function createSpace(payload: SpaceCreatePayload): Promise<SpaceRow> {
  return adminPost<SpaceRow>("/admin/spaces", payload as unknown as Record<string, unknown>);
}

/** 书籍详情 + 实时统计。 */
export function getSpace(spaceId: string): Promise<SpaceDetail> {
  return adminGet<SpaceDetail>(`/admin/spaces/${spaceId}`);
}

/** v1.6 需求9：删除整本知识库（级联，不可恢复；UI 需二次确认）。 */
/** v4.7.0：书籍改名（slug 不变）。站长的书在站长的书里唯一。 */
export function renameSpace(
  spaceId: string,
  name: string,
): Promise<{ id: string; slug: string; name: string; changed: boolean }> {
  return adminPatch(`/admin/spaces/${spaceId}`, { name });
}

export function deleteSpace(
  spaceId: string,
): Promise<{ deleted: boolean; slug: string; name: string; kept_student_data?: boolean }> {
  return adminDelete<{ deleted: boolean; slug: string; name: string; kept_student_data?: boolean }>(`/admin/spaces/${spaceId}`);
}

/** v1.6 需求11：把任意用户余额调整到指定值（可加可减，写审计）。 */
export function adjustUserCredits(
  userId: string,
  balance: number,
  note = "",
): Promise<{ user_id: string; balance: number }> {
  return adminPost<{ user_id: string; balance: number }>(
    `/admin/self-build/credits/${userId}/adjust`,
    { balance, note },
  );
}

/** 管理端文件树（**含已软删节点**，前端灰显）。 */
export function getSpaceTree(spaceId: string): Promise<{ items: SpaceTreeNode[] }> {
  return adminGet<{ items: SpaceTreeNode[] }>(`/admin/spaces/${spaceId}/tree`);
}

// ---------------------------------------------------------------------------
// I13 / I14 节点：软删 / 恢复 / 替换 / 版本
// ---------------------------------------------------------------------------

/** 软删节点及其子树，返回该书重算后的计数。 */
export function softDeleteNode(nodeId: string): Promise<{ deleted: string; documents: number }> {
  return adminDelete<{ deleted: string; documents: number }>(`/admin/nodes/${nodeId}`);
}

/** 恢复软删节点及其子树。 */
export function restoreNode(nodeId: string): Promise<{ restored: string; nodes: number }> {
  return adminPost<{ restored: string; nodes: number }>(`/admin/nodes/${nodeId}/restore`);
}

/** 替换单文档：覆盖 + 存版本（留 3 版）+ 重建索引 + 重定位画线。 */
export function replaceNode(nodeId: string, file: File): Promise<ImportReplaceResult> {
  const form = new FormData();
  form.append("file", file);
  return adminUpload<ImportReplaceResult>(`/admin/imports/replace/${nodeId}`, form, {
    timeoutMs: 120_000,
  });
}

/** 版本历史（后端已按 J5 只留 3 版）。 */
export function listVersions(nodeId: string): Promise<{ items: unknown[] }> {
  return adminGet<{ items: unknown[] }>(`/admin/versions/${nodeId}`);
}

// ---------------------------------------------------------------------------
// I10 / I12 任务进度、失败清单、重试、清理
// ---------------------------------------------------------------------------

/** 四段进度与当前条目数（轮询用）。 */
export function getBatchProgress(batchId: string): Promise<BatchProgress> {
  return adminGet<BatchProgress>(`/admin/imports/${batchId}/progress`);
}

/** 失败清单，含可直接复制的整段文本。 */
export function getBatchFailures(batchId: string): Promise<BatchFailureList> {
  return adminGet<BatchFailureList>(`/admin/imports/${batchId}/failures`);
}

/** 断点续跑：重新排队，已成功的文件在再次上传时自动跳过。 */
export function retryBatch(batchId: string): Promise<{ status: string; message: string }> {
  return adminPost<{ status: string; message: string }>(`/admin/imports/${batchId}/retry`);
}

/** 清理残留临时目录（走 Celery，不在请求线程里跑）。 */
export function cleanupTemp(): Promise<{ dispatched: boolean; message: string }> {
  return adminPost<{ dispatched: boolean; message: string }>("/admin/imports/cleanup-temp");
}

// ---------------------------------------------------------------------------
// I15 标签管理
// ---------------------------------------------------------------------------

/** 该书标签列表 + 实时计数。 */
export function listSpaceTags(spaceId: string): Promise<{ items: SpaceTagRow[] }> {
  return adminGet<{ items: SpaceTagRow[] }>(`/admin/spaces/${spaceId}/tags`);
}

/** 手动新增标签。 */
export function createTag(spaceId: string, name: string): Promise<TagMutationResult> {
  return adminPost<TagMutationResult>(`/admin/spaces/${spaceId}/tags`, { name });
}

/** 重命名标签（同时迁移全部使用处）。 */
export function renameTag(
  spaceId: string,
  oldName: string,
  name: string,
): Promise<TagMutationResult> {
  return adminPatch<TagMutationResult>(
    `/admin/spaces/${spaceId}/tags/${encodeURIComponent(oldName)}`,
    { name },
  );
}

/** 从本书移除标签。 */
export function deleteTag(spaceId: string, name: string): Promise<TagMutationResult> {
  return adminDelete<TagMutationResult>(
    `/admin/spaces/${spaceId}/tags/${encodeURIComponent(name)}`,
  );
}

// ---------------------------------------------------------------------------
// I16 模型通道：加通道 / 改 Key / 启停 / 删除 + 只读用量表
// ---------------------------------------------------------------------------

/** 通道列表（Key 掩码，**无 base_url**）。 */
export function listChannels(): Promise<{ items: ChannelRow[] }> {
  return adminGet<{ items: ChannelRow[] }>("/admin/channels");
}

/** 新增通道。base_url 只在**入参**里出现，响应不含它。 */
export function createChannel(payload: ChannelCreatePayload): Promise<ChannelRow> {
  return adminPost<ChannelRow>("/admin/channels", payload as unknown as Record<string, unknown>);
}

/** 改 Key。免重启生效：网关每次准入都重新查库解密。 */
export function rotateChannelKey(
  channelId: string,
  apiKey: string,
): Promise<{ id: string; key_mask: string }> {
  return adminPut<{ id: string; key_mask: string }>(`/admin/channels/${channelId}/key`, {
    api_key: apiKey,
  });
}

/** 启停通道。 */
export function toggleChannel(
  channelId: string,
  enabled: boolean,
): Promise<{ id: string; enabled: boolean }> {
  return adminPut<{ id: string; enabled: boolean }>(`/admin/channels/${channelId}/enabled`, {
    enabled,
  });
}

/**
 * v2.0.4：删除通道（级联删用量，不可恢复；UI 需二次确认）。
 *
 * 后端写审计（channel_delete，只记名称/模型，不记 Key 与地址）。
 */
export function deleteChannel(channelId: string): Promise<{ id: string; deleted: boolean }> {
  return adminDelete<{ id: string; deleted: boolean }>(`/admin/channels/${channelId}`);
}

/** 按天只读用量表。 */
export function listChannelUsage(day?: string): Promise<{ items: ChannelUsageRow[] }> {
  return adminGet<{ items: ChannelUsageRow[] }>("/admin/channels/usage", day ? { day } : undefined);
}

/** 单通道实时余额。点「刷新余额」按钮时调用。 */
export function getChannelBalance(channelId: string): Promise<ChannelBalanceOut> {
  return adminGet<ChannelBalanceOut>(`/admin/channels/${channelId}/balance`);
}

/** 所有通道余额一次拉取，用于整页刷新。 */
export function listChannelBalances(): Promise<{
  items: ChannelBalanceRow[];
  floor_cny: string;
}> {
  return adminGet<{ items: ChannelBalanceRow[]; floor_cny: string }>(
    "/admin/channels/balances",
  );
}

// ---------------------------------------------------------------------------
// v2.0.5 连通性检测：手动探测（真实打上游）＋读缓存（自动巡检每 5 分钟写入）
// ---------------------------------------------------------------------------

/** 手动检测单通道连通性。结果同时写入后端缓存，列表刷新即可见。 */
export function probeChannel(channelId: string): Promise<{ id: string } & ChannelProbeOut> {
  return adminPost<{ id: string } & ChannelProbeOut>(`/admin/channels/${channelId}/probe`);
}

/** 全部通道最近一次探测结果（读缓存，不打上游）。未探测过的通道缺席。 */
export function listChannelProbes(): Promise<{ items: ChannelProbeRow[] }> {
  return adminGet<{ items: ChannelProbeRow[] }>("/admin/channels/probes");
}

/** 手动检测自建库主通道与模型池全部条目（真实打上游）。 */
export function probeSelfBuild(): Promise<{ items: SelfBuildProbeRow[] }> {
  return adminPost<{ items: SelfBuildProbeRow[] }>("/admin/channels/selfbuild/probe");
}

/** 自建库通道最近一次探测结果（读缓存，不打上游）。 */
export function listSelfBuildProbes(): Promise<{ items: SelfBuildProbeRow[] }> {
  return adminGet<{ items: SelfBuildProbeRow[] }>("/admin/channels/selfbuild/probes");
}

// ---------------------------------------------------------------------------
// 大题陪写：APK 镜像更新检查
// ---------------------------------------------------------------------------

/**
 * 触发一次 APK 上游版本检查（GitHub Releases → 镜像）。
 *
 * 后端端点由另一条工作线补齐；未上线时这里会以 404 报错，页面把错误如实
 * 显示给运营，而不是假装检查成功。
 */
export function getSolveInkStatus(): Promise<{ switched_on: boolean; has_credentials: boolean }> {
  return adminGet<{ switched_on: boolean; has_credentials: boolean }>("/admin/solve/ink-status");
}

/** v4.6.0 大题陪写商业化看板：一种题的定价明细。 */
export interface SolvePricingView {
  mode: string;
  price: number;
  pricing_mode: "auto" | "manual";
  estimated_cost_cny: number;
  break_even_credits: number;
  floor_credits: number;
  target_margin: number;
  margin: number;
  below_cost: boolean;
  cost_source: "measured" | "estimated";
  estimated_raw_cny: number | null;
  measured_raw_cny: number | null;
  samples: number;
  amortize_factor: number;
}

export interface SolveEconomics {
  settings: {
    pricing_mode: "auto" | "manual";
    target_margin: number;
    cost_safety: number;
    amortize_free: boolean;
    daily_free: number;
    ink_included: number;
  };
  yuan_per_credit: number;
  practice: SolvePricingView;
  correction: SolvePricingView;
  ink_extra_price: number;
  pass: {
    enabled: boolean;
    days: number;
    daily_cap: number;
    price: number;
    expected_ratio: number;
    ratio_source: "measured" | "estimated";
    margin: number;
    worst_margin: number;
  };
  last_30_days: {
    paid_problems: number;
    free_problems: number;
    pass_problems: number;
    passes_sold: number;
    problems: number;
    revenue_credits: number;
    revenue_cny: number;
    cost_cny: number;
    margin: number | null;
    below_target: boolean;
  };
}

export function getSolveEconomics(): Promise<SolveEconomics> {
  return adminGet<SolveEconomics>("/admin/solve/economics");
}

export function checkSolveApkUpdate(): Promise<ApkCheckOut> {
  return adminPost<ApkCheckOut>("/admin/solve/apk-check", {});
}

/**
 * v2.0.4：大题模型池实时繁忙度（在途数/冷却剩余），供配置页展示分配状态。
 *
 * 返回类型是显式白名单：只有 has_own_endpoint / has_own_key 布尔标记，
 * **不含 base_url 或任何形式的 Key**（门禁一）。
 */
export function getSolvePoolStatus(): Promise<SolvePoolStatus> {
  return adminGet<SolvePoolStatus>("/admin/solve/pool-status");
}

/**
 * v2.0.6（需求⑧）：手动检测大题专用模型池全部条目（真实打上游，最小请求）。
 *
 * 探通的条目立即解除冷却恢复分配；结果只含状态/延迟/固定文案，无地址与 Key。
 */
export function probeSolvePool(): Promise<{ items: SolvePoolProbeRow[] }> {
  return adminPost<{ items: SolvePoolProbeRow[] }>("/admin/solve/pool-probe", {});
}

/** 大题模型池最近一次探测结果（读缓存，不打上游）。未探测过的条目缺席。 */
export function listSolvePoolProbes(): Promise<{ items: SolvePoolProbeRow[] }> {
  return adminGet<{ items: SolvePoolProbeRow[] }>("/admin/solve/pool-probes");
}

// ---------------------------------------------------------------------------
// I17 激活码批次
// ---------------------------------------------------------------------------

/** 生成批次。**明文只在这一次响应里出现**，之后无法再取。 */
export function createCodeBatch(payload: CodeBatchCreatePayload): Promise<CodeBatchResult> {
  return adminPost<CodeBatchResult>(
    "/admin/activation-codes/batches",
    payload as unknown as Record<string, unknown>,
  );
}

/** 批次列表（已用数 / 总数 / 状态）。 */
export function listCodeBatches(): Promise<{ items: ActivationBatch[] }> {
  return adminGet<{ items: ActivationBatch[] }>("/admin/activation-codes/batches");
}

/** 批次内的激活码明细（只有前缀，无明文无哈希）。 */
export function listCodes(batch?: string): Promise<{ items: ActivationCodeRow[] }> {
  return adminGet<{ items: ActivationCodeRow[] }>(
    "/admin/activation-codes",
    batch ? { batch } : undefined,
  );
}

/** 吊销单个激活码。 */
export function revokeCode(codeId: string): Promise<ActivationCodeRow> {
  return adminPost<ActivationCodeRow>(`/admin/activation-codes/${codeId}/revoke`);
}

/**
 * 站长手动把一张码发给指定邮箱（线下转账、回调丢失、赠送）。
 *
 * 后端会拒绝已吊销的码、以及已绑给别人的码；对同一邮箱重复提交是幂等的。
 */
export function bindCodeToAccount(codeId: string, email: string): Promise<ActivationCodeRow> {
  return adminPost<ActivationCodeRow>(`/admin/activation-codes/${codeId}/bind`, { email });
}

/** 自动补货的开关与水位。 */
export interface RestockConfig {
  enabled: boolean;
  threshold: number;
  target: number;
}

/** 读回自动补货设置。 */
export function getRestockConfig(): Promise<RestockConfig> {
  return adminGet<RestockConfig>("/admin/activation-codes/restock-config");
}

/** 保存自动补货设置。target 必须不小于 threshold，否则后端拒绝。 */
export function putRestockConfig(payload: RestockConfig): Promise<RestockConfig> {
  return adminPut<RestockConfig>(
    "/admin/activation-codes/restock-config",
    payload as unknown as Record<string, unknown>,
  );
}

// ---------------------------------------------------------------------------
// I18 系统状态（只读纯数字）
// ---------------------------------------------------------------------------

/** 磁盘 / 内存水位与已触发动作、AI 计数、告警历史。 */
export function getSystemStatus(): Promise<SystemStatus> {
  return adminGet<SystemStatus>("/admin/system/status");
}

// ---------------------------------------------------------------------------
// 用户账号管理
//
// 后端 `admin/users.py` 早就有这四个端点，但控制台一直没有对应页面 ——
// 《管理员使用指南》§3.3 写的「后台 → 用户管理 → 强制登出」在界面上找不到入口。
// 这组封装把已有的后端能力接上界面，不新增任何后端逻辑。
// ---------------------------------------------------------------------------

/** 用户列表（分页，含许可证状态；v1.9 可按访问状态筛选）。 */
export function listUsers(
  page = 1,
  size = 20,
  accessState = "",
  q = "",
): Promise<AdminUserPage> {
  const params: Record<string, unknown> = { page, size };
  if (accessState) params.access_state = accessState;
  if (q) params.q = q;
  return adminGet<AdminUserPage>("/admin/users", params);
}

/** v1.9 延长试用 N 天（D5）：只顺延 trial_end，绝不改写试用起点。 */
export function extendUserTrial(
  userId: string,
  days: number,
): Promise<{ user_id: string; new_trial_end: string; extended_days: number; trial_extended_by: number }> {
  return adminPost<{ user_id: string; new_trial_end: string; extended_days: number; trial_extended_by: number }>(
    `/admin/users/${userId}/extend-trial?days=${days}`,
  );
}

/** v1.9 转化漏斗卡数据。 */
export interface TrialFunnel {
  total_registered: number;
  in_trial: number;
  expired_unactivated: number;
  activated: number;
  last_7_days: { started: number; converted: number; rate: number };
  last_30_days: { started: number; converted: number; rate: number };
}
export function getTrialFunnel(): Promise<TrialFunnel> {
  return adminGet<TrialFunnel>("/admin/trial/funnel");
}

/** V2.2.0（需求⑫）用户活度卡数据：按真实学习行为计（不含登录/浏览）。 */
export interface UserActivity {
  dau: number;
  wau: number;
  mau: number;
  /** DAU/MAU，0–1；MAU 为 0 时后端记 0。 */
  stickiness: number;
  actions_7d: number;
  actions_per_active_user_7d: number;
  basis: string;
}
export function getUserActivity(): Promise<UserActivity> {
  return adminGet<UserActivity>("/admin/users/activity");
}

/**
 * 启用 / 禁用账号。
 *
 * 后端按变更**方向**记不同的审计动作（user_enable / user_disable），所以
 * 「谁把这个账号重新打开了」能单独筛出来。禁用后该用户无法登录。
 */
export function setUserStatus(
  userId: string,
  status: "active" | "disabled",
): Promise<{ id: string; status: string }> {
  return adminPatch<{ id: string; status: string }>(
    `/admin/users/${userId}/status?status=${status}`,
  );
}

/**
 * 延长许可证 N 天。
 *
 * 已过期的从**现在**起算而不是从旧到期日续，所以用户总能拿到完整的 N 天。
 * 这等于免费送访问权限，后端会记 license_extend 审计（含前后两个日期）。
 */
export function extendUserLicense(
  userId: string,
  days: number,
): Promise<{ user_id: string; new_expire_at: string; extended_days: number }> {
  return adminPost<{ user_id: string; new_expire_at: string; extended_days: number }>(
    `/admin/users/${userId}/extend-license?days=${days}`,
  );
}

/** 提升为管理员 / 取消管理员。提升时必须带初始后台密码（读者账号没有密码）。 */
export function setUserRole(
  userId: string,
  payload: { role: "admin" | "user"; new_password?: string; password?: string; code?: string },
): Promise<{ id: string; role: string }> {
  return adminPatch<{ id: string; role: string }>(`/admin/users/${userId}/role`, payload);
}

/** 强制登出：撤销该用户所有未失效会话。 */
export function forceLogoutUser(
  userId: string,
): Promise<{ user_id: string; sessions_revoked: number }> {
  return adminPost<{ user_id: string; sessions_revoked: number }>(
    `/admin/users/${userId}/force-logout`,
  );
}