<script setup lang="ts">
/**
 * 自建库控制台（v1.3）：令牌与拥堵、解析任务、用户额度、用量估算。
 *
 * 为什么不显示「余额」
 * ------------------
 * MinerU 免费内测，没有货币余额可查。编一个数字会让运营据此做错决策。所以这里
 * 显示真正会让链路断掉的东西：**今日额度余量**与**令牌到期**（到期后每次请求都失败，
 * 必须提前预警）。Qwen 侧的费用明确标注「估算」，实际账单以阿里云控制台为准。
 *
 * 同账号共享额度
 * ------------
 * 站主的三把 token 属同一账号，每日优先额度是**一份**。所以拥堵按 account_group
 * 汇总展示，而不是把三把 token 的余量相加（那会把容量高估三倍）。
 *
 * 泄漏纪律
 * --------
 * 模板里没有任何一处渲染令牌明文或密文；只显示「已配置/未配置」。轮换输入框用
 * type=password，提交后立即清空。
 */
import { NButton, NInput, NInputNumber, NSelect, NSpin, NSwitch, NTag, useMessage } from "naive-ui";
import { onBeforeUnmount, onMounted, ref } from "vue";

import { getAllConfig, putConfig } from "@/api/adminApi";
import {
  cancelSelfBuildJob,
  createMineruToken,
  deleteMineruToken,
  listMineruTokens,
  listMineruTokenProbes,
  listSelfBuildJobs,
  listSelfBuildQuotas,
  patchSelfBuildQuota,
  probeMineruTokens,
  signSelfBuildFile,
  updateMineruToken,
  type AdminJobSummary,
  type AdminQuotaRow,
  type MineruGroupRow,
  type MineruTokenProbeRow,
  type MineruTokenRow,
} from "@/api/adminSelfBuild";
import { listSelfBuildProbes, probeSelfBuild } from "@/api/adminConsole";
import type { SelfBuildProbeRow } from "@/api/adminConsoleTypes";
import { adminHttp } from "@/api/adminClient";
import { toApiError } from "@/api/client";

const message = useMessage();

// ---------------------------------------------------------------------------
// v1.2.4：自建库 AI 配置（从「站点配置」页整体迁来）。复用 /admin/config 读写，
// 只提交 selfbuild_* 子集；secret 掩码原样回传＝保持不变（后端语义）。
// ---------------------------------------------------------------------------
/** v1.2.5：池条目＝名称＋模型＋独立 Key（可选）＋接口地址（可选）＋权重。
 * Key 留空共用主通道 Key；已配置的 Key 只回显掩码，原样提交＝保持不变。 */
interface PoolEntry {
  model: string;
  weight: number | null;
  label: string;
  api_key: string;
  base_url: string;
}
interface SelfBuildAiConfig {
  selfbuild_parse_engine: string;
  selfbuild_model: string;
  selfbuild_base_url: string;
  selfbuild_api_key: string;
  selfbuild_image_vision_enabled: boolean;
  selfbuild_split_pages: number | null;
  selfbuild_model_pool: PoolEntry[];
  selfbuild_max_concurrency: number | null;
  selfbuild_quality_mode: string;
}
const QUALITY_OPTIONS = [
  { label: "宽松（默认，推荐）：风格问题只记录，不拦建库、不花修复钱", value: "lenient" },
  { label: "严格：风格问题自动修复两轮（旧行为）", value: "strict" },
  { label: "关闭：完全跳过质量检查", value: "off" },
];
const ENGINE_OPTIONS = [
  { label: "全视觉模型（推荐）：PDF/PPT 解析与建库全部由视觉模型完成", value: "vision" },
  { label: "MinerU 优先 + 视觉回退：先走 MinerU，失败自动改视觉", value: "mineru_vision" },
  { label: "仅 MinerU（旧通道）：需配置有效令牌", value: "mineru" },
];
function emptyAiConfig(): SelfBuildAiConfig {
  return {
    selfbuild_parse_engine: "vision",
    selfbuild_model: "qwen3.8-flash",
    selfbuild_base_url: "",
    selfbuild_api_key: "",
    selfbuild_image_vision_enabled: true,
    selfbuild_split_pages: 200,
    selfbuild_model_pool: [],
    selfbuild_max_concurrency: 1,
    selfbuild_quality_mode: "lenient",
  };
}
const aiCfg = ref<SelfBuildAiConfig>(emptyAiConfig());
const aiSaving = ref(false);

/** v2.0.5：主通道＋模型池最近一次连通性探测结果（读缓存；手动按钮实时打上游）。 */
const sbProbes = ref<SelfBuildProbeRow[]>([]);
const sbProbeLoading = ref(false);

/** v2.0.6（需求⑩）：MinerU 令牌最近一次健康探测结果（读缓存；手动按钮实时打上游）。 */
const tokenProbes = ref<MineruTokenProbeRow[]>([]);
const tokenProbeLoading = ref(false);

function applySelfBuildConfig(items: { key: string; value: unknown }[]): void {
  const next = emptyAiConfig();
  for (const item of items) {
    switch (item.key) {
      case "selfbuild_parse_engine":
      case "selfbuild_model":
      case "selfbuild_base_url":
      case "selfbuild_api_key":
      case "selfbuild_quality_mode":
        if (typeof item.value === "string") next[item.key] = item.value;
        break;
      case "selfbuild_image_vision_enabled":
        next.selfbuild_image_vision_enabled = Boolean(item.value);
        break;
      case "selfbuild_split_pages":
        if (typeof item.value === "number") next.selfbuild_split_pages = item.value;
        break;
      case "selfbuild_model_pool":
        if (Array.isArray(item.value)) {
          next.selfbuild_model_pool = item.value
            .filter(
              (e): e is {
                model: string;
                weight?: number;
                label?: string;
                api_key?: string;
                base_url?: string;
              } =>
                typeof e === "object" && e !== null && typeof (e as { model?: unknown }).model === "string",
            )
            .map((e) => ({
              model: e.model,
              weight: typeof e.weight === "number" ? e.weight : 1,
              label: typeof e.label === "string" ? e.label : "",
              api_key: typeof e.api_key === "string" ? e.api_key : "",
              base_url: typeof e.base_url === "string" ? e.base_url : "",
            }));
        }
        break;
      case "selfbuild_max_concurrency":
        if (typeof item.value === "number") next.selfbuild_max_concurrency = item.value;
        break;
    }
  }
  aiCfg.value = next;
}

/** v1.2.4 J：池编辑行操作。空行保存时过滤，不阻塞保存。 */
function addPoolRow(): void {
  aiCfg.value.selfbuild_model_pool.push({
    model: "",
    weight: 1,
    label: "",
    api_key: "",
    base_url: "",
  });
}
function removePoolRow(index: number): void {
  aiCfg.value.selfbuild_model_pool.splice(index, 1);
}

/**
 * v1.2.4 J：一键切换解析模式。立即提交当前表单（含池/并发），成功后回读，
 * 让下拉与按钮态和服务器实际生效值一致——「一键」不是只改本地状态。
 */
async function switchEngine(engine: "vision" | "mineru_vision"): Promise<void> {
  aiCfg.value.selfbuild_parse_engine = engine;
  await saveAiConfig();
}

async function saveAiConfig(): Promise<void> {
  const cfg = aiCfg.value;
  if (!cfg.selfbuild_model.trim()) {
    message.warning("请填写模型名称");
    return;
  }
  const poolHasKey = cfg.selfbuild_model_pool.some((e) => e.model.trim() && e.api_key.trim());
  if (cfg.selfbuild_parse_engine === "vision" && !cfg.selfbuild_api_key.trim() && !poolHasKey) {
    message.warning("全视觉模式需要配置 API Key（主通道或模型池条目）");
    return;
  }
  aiSaving.value = true;
  try {
    await putConfig({
      selfbuild_parse_engine: cfg.selfbuild_parse_engine,
      selfbuild_model: cfg.selfbuild_model.trim(),
      selfbuild_base_url: cfg.selfbuild_base_url.trim(),
      selfbuild_api_key: cfg.selfbuild_api_key.trim(),
      selfbuild_image_vision_enabled: cfg.selfbuild_image_vision_enabled,
      selfbuild_split_pages: cfg.selfbuild_split_pages ?? 200,
      selfbuild_model_pool: cfg.selfbuild_model_pool
        .filter((e) => e.model.trim())
        .map((e) => {
          const row: Record<string, unknown> = {
            model: e.model.trim(),
            weight: Math.max(1, e.weight ?? 1),
          };
          if (e.label.trim()) row.label = e.label.trim();
          // 掩码原样回传＝保留旧 Key（后端按索引还原）；空＝共用主 Key。
          if (e.api_key.trim()) row.api_key = e.api_key.trim();
          if (e.base_url.trim()) row.base_url = e.base_url.trim();
          return row;
        }),
      selfbuild_max_concurrency: Math.max(1, Math.min(8, cfg.selfbuild_max_concurrency ?? 1)),
      selfbuild_quality_mode: cfg.selfbuild_quality_mode,
    });
    message.success("已保存自建库 AI 配置");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    aiSaving.value = false;
  }
}

const tokens = ref<MineruTokenRow[]>([]);
const groups = ref<MineruGroupRow[]>([]);
const summary = ref<AdminJobSummary | null>(null);
const quotas = ref<AdminQuotaRow[]>([]);
const loading = ref(false);
const errorMsg = ref<string | null>(null);

const adding = ref(false);
const draft = ref(emptyDraft());
const rotatingId = ref("");
const rotateValue = ref("");
const bonusId = ref("");
const bonusValue = ref(0);

function emptyDraft() {
  return {
    name: "",
    token: "",
    account_group: "default",
    daily_priority_pages: 2000,
    expires_at: "",
    enabled: true,
  };
}

async function refresh(): Promise<void> {
  loading.value = true;
  errorMsg.value = null;
  try {
    const [t, j, q, cfg] = await Promise.all([
      listMineruTokens(),
      listSelfBuildJobs(),
      listSelfBuildQuotas(),
      getAllConfig(),
    ]);
    tokens.value = t.tokens;
    groups.value = t.groups;
    summary.value = j;
    quotas.value = q;
    applySelfBuildConfig(cfg.items);
    // 连通性结果顺带读缓存；失败只让列表缺席，不整页报错。
    try {
      sbProbes.value = (await listSelfBuildProbes()).items;
    } catch {
      sbProbes.value = [];
    }
    try {
      tokenProbes.value = (await listMineruTokenProbes()).items;
    } catch {
      tokenProbes.value = [];
    }
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

/** v2.0.5：手动检测主通道与模型池全部条目（真实打一次上游，最小请求）。 */
async function onProbeSelfBuild(): Promise<void> {
  sbProbeLoading.value = true;
  try {
    sbProbes.value = (await probeSelfBuild()).items;
    message.success("检测完成");
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    sbProbeLoading.value = false;
  }
}

/**
 * v2.0.6（需求⑩）：手动检测全部 MinerU 令牌的健康度（真实打一次上游）。
 * 不消耗页数配额；探通的令牌立即解除冷却，所以探测后刷新令牌表让运营马上看到。
 */
async function onProbeTokens(): Promise<void> {
  tokenProbeLoading.value = true;
  try {
    tokenProbes.value = (await probeMineruTokens()).items;
    message.success("检测完成");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    tokenProbeLoading.value = false;
  }
}

async function submitDraft(): Promise<void> {
  if (!draft.value.name.trim() || !draft.value.token.trim()) {
    message.warning("请填写名称与令牌内容");
    return;
  }
  try {
    await createMineruToken({
      name: draft.value.name.trim(),
      token: draft.value.token.trim(),
      account_group: draft.value.account_group.trim() || "default",
      daily_priority_pages: draft.value.daily_priority_pages,
      expires_at: draft.value.expires_at || null,
      enabled: draft.value.enabled,
    });
    // 凭据绝不留在内存或 DOM 里。
    draft.value = emptyDraft();
    adding.value = false;
    message.success("已新增令牌");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function submitRotate(row: MineruTokenRow): Promise<void> {
  if (!rotateValue.value.trim()) {
    message.warning("请填写新令牌");
    return;
  }
  try {
    await updateMineruToken(row.id, { token: rotateValue.value.trim() });
    rotateValue.value = "";
    rotatingId.value = "";
    message.success("已轮换令牌");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function toggle(row: MineruTokenRow, enabled: boolean): Promise<void> {
  try {
    await updateMineruToken(row.id, { enabled });
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function remove(row: MineruTokenRow): Promise<void> {
  try {
    await deleteMineruToken(row.id);
    message.success("已删除令牌");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function submitBonus(row: AdminQuotaRow): Promise<void> {
  try {
    await patchSelfBuildQuota(row.user_id, bonusValue.value);
    bonusId.value = "";
    message.success("已调整赠额");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

function statusLabel(status: string): string {
  const map: Record<string, string> = {
    pending: "排队中",
    running: "进行中",
    success: "已完成",
    failed: "未完成",
    cancelled: "已取消",
  };
  return map[status] ?? status;
}

/** v1.2.5：耗时展示（秒→「X分Y秒」/「X秒」）；未开始显示占位。 */
function formatDuration(seconds: number | null): string {
  if (seconds === null || seconds === undefined || seconds < 0) return "—";
  if (seconds < 60) return `${Math.round(seconds)}秒`;
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  return s ? `${m}分${s}秒` : `${m}分`;
}

// ---------------------------------------------------------------------------
// v2.0.1：任务细进度（阶段中文＋页/批＋最近活动＋重试/错误）。数据来自后端
// report_json.progress_detail；旧任务无此字段时回退粗阶段。
// ---------------------------------------------------------------------------
const STAGE_ZH: Record<string, string> = {
  uploaded: "上传",
  splitting: "拆分",
  parsing: "解析",
  merging: "合并",
  building: "建库",
  importing: "入库",
  done: "完成",
};

/** 最近活动距今多久（读后端心跳 last_progress_at）。 */
const nowMs = ref(Date.now());
let nowTimer: ReturnType<typeof setInterval> | null = null;

function activityText(iso: string | undefined): string {
  if (!iso) return "";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "";
  const sec = Math.max(0, Math.floor((nowMs.value - t) / 1000));
  if (sec < 60) return `${sec}秒前`;
  const m = Math.floor(sec / 60);
  if (m < 60) return `${m}分钟前`;
  return `${Math.floor(m / 60)}小时${m % 60}分前`;
}

/** 有任务在跑时轻量自动刷新列表，让细进度/最近活动持续前进（30 秒一拍）。 */
let jobsTimer: ReturnType<typeof setInterval> | null = null;

async function refreshJobs(): Promise<void> {
  try {
    summary.value = await listSelfBuildJobs();
  } catch {
    // 自动刷新失败不打断控制台；手动刷新会显式报错。
  }
}

/** v1.2.5：管理员取消任务。终态幂等；v2.0.2 按已消耗 token 结算并播报扣费。 */
const cancellingId = ref("");
async function onCancelJob(jobId: string): Promise<void> {
  cancellingId.value = jobId;
  try {
    const res = await cancelSelfBuildJob(jobId);
    const info = res.cancel_info;
    message.success(
      info
        ? `已取消该任务：${info.was_running ? "此前正常进行" : "已停滞"}，`
          + `已消耗 ${info.consumed_pages} 页，扣除 `
          + `${info.charged_credits ?? info.cancel_charge_credits} Credits`
        : "已取消该任务",
    );
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    cancellingId.value = "";
  }
}

/** 1.2.1 任务A：下载用户上传的原始文件（先签名再浏览器直连）。 */
async function onDownloadFile(jobId: string, fileIndex: number): Promise<void> {
  try {
    const { url } = await signSelfBuildFile(jobId, fileIndex);
    const base = adminHttp.defaults.baseURL ?? "";
    const href = url.startsWith(base) ? url : `${base}${url.replace(/^\/api\/v1/, "")}`;
    const link = document.createElement("a");
    link.href = href;
    link.rel = "noopener";
    document.body.append(link);
    link.click();
    link.remove();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

onMounted(() => {
  void refresh();
  nowTimer = setInterval(() => {
    nowMs.value = Date.now();
  }, 15000);
  jobsTimer = setInterval(() => {
    const busy = summary.value?.jobs.some(
      (j) => j.status === "running" || j.status === "pending",
    );
    if (busy) void refreshJobs();
  }, 30000);
});

onBeforeUnmount(() => {
  if (nowTimer) clearInterval(nowTimer);
  if (jobsTimer) clearInterval(jobsTimer);
});
</script>

<template>
  <section class="asb">
    <header class="asb__head">
      <div>
        <h1 class="asb__title">自建库</h1>
        <p class="asb__subtitle">
          解析引擎与 AI 模型、MinerU 令牌与拥堵、解析任务、用户额度与用量估算
        </p>
      </div>
      <NButton size="small" secondary @click="refresh">刷新</NButton>
    </header>

    <p v-if="errorMsg" class="asb__error" role="alert">{{ errorMsg }}</p>
    <NSpin v-if="loading" />

    <template v-else>
      <!-- v1.2.4：自建库 AI 配置（原「站点配置」页的自建库组迁来） -->
      <section class="asb__block">
        <h2 class="asb__block-title">解析引擎与 AI 模型</h2>
        <p class="asb__hint">
          一键切换解析引擎：全视觉＝PDF 逐页渲染后由视觉模型转写、PPT 本地抽取后由该模型整理；
          MinerU 优先＋视觉回退＝先走 MinerU，失败自动改视觉兜底。模型需支持图片输入（OpenAI
          兼容接口）。接口地址与 Key 只入不出：显示 ***set*** 表示已配置，保持原样提交即不变。
        </p>
        <div class="asb__form">
          <label class="asb__field asb__field--wide">
            <span>解析引擎</span>
            <NSelect
              v-model:value="aiCfg.selfbuild_parse_engine"
              :options="ENGINE_OPTIONS"
            />
          </label>
          <!-- v1.2.4 J：一键切换两种工作模式（立即保存并回读确认）。 -->
          <div class="asb__engine-switch" role="group" aria-label="一键切换解析模式">
            <NButton
              size="small"
              :type="aiCfg.selfbuild_parse_engine === 'vision' ? 'primary' : 'default'"
              secondary
              data-test="engine-switch-vision"
              :loading="aiSaving"
              @click="switchEngine('vision')"
            >
              一键：全视觉模型
            </NButton>
            <NButton
              size="small"
              :type="aiCfg.selfbuild_parse_engine === 'mineru_vision' ? 'primary' : 'default'"
              secondary
              data-test="engine-switch-mineru_vision"
              :loading="aiSaving"
              @click="switchEngine('mineru_vision')"
            >
              一键：MinerU＋视觉回退
            </NButton>
          </div>
          <label class="asb__field">
            <span>模型名称</span>
            <NInput
              v-model:value="aiCfg.selfbuild_model"
              placeholder="需支持图片输入的视觉模型"
            />
          </label>
          <label class="asb__field">
            <span>接口地址（留空用默认）</span>
            <NInput
              v-model:value="aiCfg.selfbuild_base_url"
              type="password"
              show-password-on="click"
              placeholder="OpenAI 兼容接口根地址"
            />
          </label>
          <label class="asb__field">
            <span>API Key</span>
            <NInput
              v-model:value="aiCfg.selfbuild_api_key"
              type="password"
              show-password-on="click"
              placeholder="模型服务密钥"
            />
          </label>
          <label class="asb__field">
            <span>分片页数（20–600）</span>
            <NInputNumber
              v-model:value="aiCfg.selfbuild_split_pages"
              :min="20"
              :max="600"
            />
          </label>
          <label class="asb__field">
            <span>图片视觉细判（关闭更省额度）</span>
            <NSwitch v-model:value="aiCfg.selfbuild_image_vision_enabled" />
          </label>
          <label class="asb__field" data-test="sb-concurrency">
            <span>模型并发上限（1–8，跨任务同时调用数）</span>
            <NInputNumber
              v-model:value="aiCfg.selfbuild_max_concurrency"
              :min="1"
              :max="8"
            />
          </label>
          <label class="asb__field asb__field--wide" data-test="sb-quality-mode">
            <span>建库质量校验</span>
            <NSelect
              v-model:value="aiCfg.selfbuild_quality_mode"
              :options="QUALITY_OPTIONS"
            />
          </label>
          <p class="asb__hint">
            宽松（默认）：笔记行数、练习题量等风格问题只记入报告，不再拦下整本书、不额外花修复费用；
            严格：保留旧的自动修复两轮；关闭：完全跳过检查。任何档位下，无法解析的输出仍会修复或报错。
          </p>
          <NButton size="small" type="primary" :loading="aiSaving" @click="saveAiConfig">
            保存配置
          </NButton>
        </div>
        <!-- v1.2.4 J：模型池。按繁忙度（在途数/权重）分配，限流自动冷却换模。 -->
        <div class="asb__pool">
          <div class="asb__block-head">
            <h3 class="asb__pool-title">模型池（可选）</h3>
            <NButton size="tiny" secondary data-test="pool-add" @click="addPoolRow">
              添加模型
            </NButton>
            <NButton
              size="tiny"
              secondary
              data-test="selfbuild-probe"
              :loading="sbProbeLoading"
              @click="onProbeSelfBuild"
            >
              检测连通性
            </NButton>
          </div>
          <p class="asb__hint">
            配置多个模型后，任务按繁忙程度自动分配：在途调用少、权重高的模型优先承接；
            被限流的模型短暂冷却，期间自动换用其他模型。池为空＝只用上方主模型。
            每条可配独立 API Key（留空共用上方主 Key）；已配置的 Key 显示 ***set***，
            原样提交即保持不变。同名模型配多条时请用不同条目名称区分。需支持图片输入。
          </p>
          <!-- v2.0.5：连通性探测结果（主通道＋池条目）。只回状态/延迟/固定文案。 -->
          <ul v-if="sbProbes.length" class="asb__probes" data-test="selfbuild-probe-list">
            <li v-for="p in sbProbes" :key="p.target" data-test="selfbuild-probe-row">
              <NTag size="small" :type="p.ok ? 'success' : p.reachable ? 'warning' : 'error'">
                {{ p.ok ? "连通" : p.reachable ? "可达但异常" : "不可达" }}
              </NTag>
              <span>{{ p.label }}（{{ p.model }}）</span>
              <span class="asb__hint">
                {{ p.message }}{{ p.latency_ms != null ? ` · ${p.latency_ms}ms` : "" }}
              </span>
            </li>
          </ul>
          <div
            v-for="(entry, i) in aiCfg.selfbuild_model_pool"
            :key="i"
            class="asb__pool-row"
            data-test="pool-row"
          >
            <NInput v-model:value="entry.label" placeholder="条目名称，如 千问A（区分同名模型）" />
            <NInput v-model:value="entry.model" placeholder="模型名称，如 qwen3.8-flash" />
            <NInput
              v-model:value="entry.api_key"
              type="password"
              show-password-on="click"
              placeholder="API Key（留空共用主 Key）"
            />
            <NInput v-model:value="entry.base_url" placeholder="接口地址（留空用默认）" />
            <NInputNumber v-model:value="entry.weight" :min="1" :max="100" />
            <NButton size="tiny" quaternary @click="removePoolRow(i)">移除</NButton>
          </div>
          <p v-if="!aiCfg.selfbuild_model_pool.length" class="asb__hint">
            未配置模型池：全部任务走主模型（单通道）。
          </p>
        </div>
        <p v-if="summary" class="asb__hint">
          用量：累计 {{ summary.total_pages }} 页 / {{ summary.total_tokens }} tokens，
          估算费用 ≈{{ summary.estimated_cost_cny }} 元（估算口径，实际账单以模型服务商控制台为准）。
        </p>
      </section>

      <!-- 账号组拥堵：同账号共享一份额度 -->
      <section class="asb__block">
        <h2 class="asb__block-title">今日解析额度（按账号共享）</h2>
        <p class="asb__hint">
          同一账号的多个令牌<strong>共享</strong>一份每日优先额度；用满后仍可解析，但会降级排队。
        </p>
        <ul class="asb__groups">
          <li v-for="g in groups" :key="g.group" class="asb__group">
            <span class="asb__group-name">{{ g.group }}</span>
            <span>{{ g.used }} / {{ g.budget }} 页</span>
            <span>余 {{ g.headroom }}</span>
            <NTag size="small" :type="g.congested ? 'warning' : 'success'">
              {{ g.congested ? "已用满，降级排队" : "额度充足" }}
            </NTag>
            <span class="asb__hint">{{ g.tokens }} 个令牌</span>
          </li>
        </ul>
        <p v-if="!groups.length" class="asb__hint">尚未配置令牌，用户暂时无法解析。</p>
      </section>

      <!-- 令牌表 -->
      <section class="asb__block">
        <div class="asb__block-head">
          <h2 class="asb__block-title">MinerU 令牌</h2>
          <NButton size="small" type="primary" secondary @click="adding = !adding">
            {{ adding ? "取消新增" : "新增令牌" }}
          </NButton>
          <NButton
            size="small"
            secondary
            data-test="mineru-probe"
            :loading="tokenProbeLoading"
            @click="onProbeTokens"
          >
            检测健康
          </NButton>
        </div>
        <p class="asb__hint">
          「检测健康」对每把已配置令牌发一次最小请求（不消耗页数配额）：探通即解除冷却、
          恢复参与分配；任务中失败的令牌也会立即换用其余令牌重试。结果只含状态与固定文案。
        </p>
        <!-- v2.0.6：令牌健康探测结果（手动探测或自动巡检写入）。无令牌明文/密文。 -->
        <ul v-if="tokenProbes.length" class="asb__probes" data-test="mineru-probe-list">
          <li v-for="p in tokenProbes" :key="p.token_id" data-test="mineru-probe-row">
            <NTag size="small" :type="p.ok ? 'success' : p.reachable ? 'warning' : 'error'">
              {{ p.ok ? "健康" : p.reachable ? "可达但异常" : "不可达" }}
            </NTag>
            <span>{{ p.name }}</span>
            <span class="asb__hint">
              {{ p.message }}{{ p.latency_ms != null ? ` · ${p.latency_ms}ms` : "" }}
            </span>
          </li>
        </ul>

        <div v-if="adding" class="asb__form" data-test="token-add-form">
          <label class="asb__field">
            <span>名称</span>
            <NInput v-model:value="draft.name" placeholder="例如 mineru-1" />
          </label>
          <label class="asb__field">
            <span>令牌</span>
            <NInput
              v-model:value="draft.token"
              type="password"
              show-password-on="click"
              placeholder="粘贴 API token"
            />
          </label>
          <label class="asb__field">
            <span>账号组（同组共享额度）</span>
            <NInput v-model:value="draft.account_group" />
          </label>
          <label class="asb__field">
            <span>每日优先页数</span>
            <NInputNumber v-model:value="draft.daily_priority_pages" :min="1" :max="100000" />
          </label>
          <label class="asb__field">
            <span>到期时间（ISO，可留空）</span>
            <NInput v-model:value="draft.expires_at" placeholder="2026-12-31T00:00:00Z" />
          </label>
          <NButton size="small" type="primary" @click="submitDraft">保存</NButton>
        </div>

        <table v-if="tokens.length" class="asb__table">
          <thead>
            <tr>
              <th>名称</th>
              <th>状态</th>
              <th>账号组</th>
              <th>今日页数</th>
              <th>成功/失败</th>
              <th>到期</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in tokens" :key="row.id">
              <td>{{ row.name }}</td>
              <td>
                <NTag size="small" :type="row.enabled ? 'success' : 'default'">
                  {{ row.enabled ? "启用" : "停用" }}
                </NTag>
                <NTag v-if="row.cooling" size="small" type="warning">冷却中</NTag>
                <span class="asb__hint">{{ row.configured }}</span>
              </td>
              <td>{{ row.account_group }}</td>
              <td>{{ row.day_pages }} / {{ row.daily_priority_pages }}</td>
              <td>
                {{ row.success_count }} / {{ row.fail_count }}
                <span class="asb__hint">（{{ row.fail_rate }}%）</span>
              </td>
              <td>
                <span v-if="!row.expires_at" class="asb__hint">未设置</span>
                <NTag v-else-if="row.expired" size="small" type="error">已过期</NTag>
                <NTag v-else-if="row.expires_soon" size="small" type="warning">即将到期</NTag>
                <span v-else>{{ row.expires_at.slice(0, 10) }}</span>
              </td>
              <td class="asb__ops">
                <NSwitch
                  size="small"
                  :value="row.enabled"
                  @update:value="(v: boolean) => toggle(row, v)"
                />
                <NButton size="tiny" secondary @click="rotatingId = row.id; rotateValue = ''">
                  轮换
                </NButton>
                <NButton size="tiny" quaternary @click="remove(row)">删除</NButton>
              </td>
            </tr>
          </tbody>
        </table>

        <div v-if="rotatingId" class="asb__form">
          <label class="asb__field">
            <span>新令牌</span>
            <NInput v-model:value="rotateValue" type="password" show-password-on="click" />
          </label>
          <NButton
            size="small"
            type="primary"
            @click="submitRotate(tokens.find((t) => t.id === rotatingId)!)"
          >
            确认轮换
          </NButton>
          <NButton size="small" quaternary @click="rotatingId = ''; rotateValue = ''">
            取消
          </NButton>
        </div>
        <p v-if="tokens.some((t) => t.last_error)" class="asb__hint">
          最近错误：{{ tokens.filter((t) => t.last_error).map((t) => `${t.name}: ${t.last_error}`).join("；") }}
        </p>
      </section>

      <!-- 用量与成本 -->
      <section v-if="summary" class="asb__block">
        <h2 class="asb__block-title">用量与成本</h2>
        <div class="asb__stats">
          <div><strong>{{ summary.total_pages }}</strong><span>累计解析页数</span></div>
          <div><strong>{{ summary.total_tokens }}</strong><span>模型 tokens</span></div>
          <div>
            <strong>≈{{ summary.estimated_cost_cny }} 元</strong>
            <span>估算费用</span>
          </div>
          <div><strong>{{ summary.counters.failed ?? 0 }}</strong><span>未完成任务</span></div>
        </div>
        <p class="asb__hint">{{ summary.price_note }}</p>
      </section>

      <!-- 任务监控 -->
      <section v-if="summary && summary.jobs.length" class="asb__block">
        <h2 class="asb__block-title">解析任务</h2>
        <table class="asb__table">
          <thead>
            <tr>
              <th>用户</th>
              <th>书名</th>
              <th>上传文件</th>
              <th>页数/分片</th>
              <th>阶段</th>
              <th>状态</th>
              <th>耗时</th>
              <th>重试</th>
              <th>扣页</th>
              <th>错误</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="job in summary.jobs" :key="job.id">
              <td>{{ job.user_email }}</td>
              <td>{{ job.title }}</td>
              <td class="asb__files-cell">
                <!-- 1.2.1 任务A：管理员可见上传文件并下载原始文件。 -->
                <template v-if="job.files && job.files.length">
                  <div v-for="file in job.files" :key="file.index" class="asb__file-row">
                    <span class="asb__file-name" :title="file.filename">
                      {{ file.index + 1 }}. {{ file.filename }}（{{ file.pages }}页）
                    </span>
                    <button
                      type="button"
                      class="asb__file-dl"
                      :data-test="`asb-file-dl-${job.id}-${file.index}`"
                      @click="onDownloadFile(job.id, file.index)"
                    >
                      下载
                    </button>
                  </div>
                </template>
                <span v-else class="asb__file-name">{{ job.filename }}</span>
              </td>
              <td>{{ job.page_count }} / {{ job.part_count }}</td>
              <td class="asb__stage-cell" :data-test="`job-stage-${job.id}`">
                <div>
                  {{ job.progress_detail?.stage_label || STAGE_ZH[job.stage] || job.stage }}（{{ job.progress }}%）
                </div>
                <template v-if="job.progress_detail && (job.progress_detail.pages_total ?? 0) > 0">
                  <div class="asb__detail-line">
                    页 {{ job.progress_detail.pages_done ?? 0 }}/{{ job.progress_detail.pages_total }}
                    <template v-if="(job.progress_detail.batches_total ?? 0) > 0">
                      · 批 {{ job.progress_detail.batches_done ?? 0 }}/{{ job.progress_detail.batches_total }}
                    </template>
                    <template v-if="(job.progress_detail.current_batch ?? 0) > 0 && job.status === 'running'">
                      （当前第 {{ job.progress_detail.current_batch }} 批）
                    </template>
                  </div>
                  <div v-if="job.progress_detail.last_progress_at" class="asb__detail-line">
                    最近活动 {{ activityText(job.progress_detail.last_progress_at) }}
                    <template v-if="job.progress_detail.model"> · {{ job.progress_detail.model }}</template>
                  </div>
                  <div
                    v-if="(job.progress_detail.retries ?? 0) > 0 || job.progress_detail.last_error"
                    class="asb__detail-line asb__detail-line--warn"
                  >
                    <template v-if="(job.progress_detail.retries ?? 0) > 0">
                      重试 {{ job.progress_detail.retries }} 次
                    </template>
                    <template v-if="job.progress_detail.last_error">
                      · 最近错误 {{ job.progress_detail.last_error }}
                    </template>
                  </div>
                </template>
              </td>
              <td>{{ statusLabel(job.status) }}</td>
              <td>{{ formatDuration(job.duration_seconds) }}</td>
              <td>{{ job.retry_count }}</td>
              <td>{{ job.charged_pages }}</td>
              <td class="asb__err-cell">{{ job.error_code }}</td>
              <td>
                <NButton
                  v-if="job.status === 'pending' || job.status === 'running'"
                  size="tiny"
                  secondary
                  type="warning"
                  :data-test="`job-cancel-${job.id}`"
                  :loading="cancellingId === job.id"
                  @click="onCancelJob(job.id)"
                >
                  取消任务
                </NButton>
              </td>
            </tr>
          </tbody>
        </table>
      </section>

      <!-- 用户额度 -->
      <section v-if="quotas.length" class="asb__block">
        <h2 class="asb__block-title">用户额度</h2>
        <p class="asb__hint">
          终身授予额不可改（保持可审计）；额外页数写入「赠额」，用于客服补偿与活动。
        </p>
        <table class="asb__table">
          <thead>
            <tr>
              <th>用户</th>
              <th>终身</th>
              <th>赠额</th>
              <th>已用</th>
              <th>剩余</th>
              <th>本月</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in quotas" :key="row.user_id">
              <td>{{ row.user_email }}</td>
              <td>{{ row.lifetime_pages }}</td>
              <td>{{ row.bonus_pages }}</td>
              <td>{{ row.used_pages }}</td>
              <td>{{ row.remaining_pages }}</td>
              <td>{{ row.month_pages }}</td>
              <td class="asb__ops">
                <template v-if="bonusId === row.user_id">
                  <NInputNumber v-model:value="bonusValue" size="small" :min="0" :max="100000" />
                  <NButton size="tiny" type="primary" @click="submitBonus(row)">保存</NButton>
                  <NButton size="tiny" quaternary @click="bonusId = ''">取消</NButton>
                </template>
                <NButton
                  v-else
                  size="tiny"
                  secondary
                  @click="bonusId = row.user_id; bonusValue = row.bonus_pages"
                >
                  调整赠额
                </NButton>
              </td>
            </tr>
          </tbody>
        </table>
      </section>
    </template>
  </section>
</template>

<style scoped>
.asb {
  display: flex;
  flex-direction: column;
  gap: var(--sp-5);
}

.asb__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-4);
}

.asb__title {
  margin: 0;
  font-size: var(--fs-xl);
}

.asb__subtitle {
  margin: var(--sp-1) 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.asb__block {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.asb__block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
}

.asb__block-title {
  margin: 0;
  font-size: var(--fs-md);
}

.asb__hint {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  line-height: 1.7;
}

.asb__error {
  margin: 0;
  padding: var(--sp-3);
  border-radius: var(--r-sm);
  background: color-mix(in srgb, var(--c-danger) 12%, transparent);
  color: var(--c-danger);
  font-size: var(--fs-sm);
}

.asb__groups {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.asb__group {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
  padding: var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  font-size: var(--fs-sm);
}

.asb__group-name {
  font-weight: 640;
}

.asb__form {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: var(--sp-3);
  padding: var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}

.asb__field {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  min-width: 12rem;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

/* v1.2.4：引擎选择项文案较长，独占一行更宽。 */
.asb__field--wide {
  min-width: 26rem;
  flex: 1 1 100%;
}

/* v1.2.4 J：一键切换按钮组与模型池编辑区。 */
.asb__engine-switch {
  display: flex;
  gap: var(--sp-2);
  flex-wrap: wrap;
  flex: 1 1 100%;
}

.asb__pool {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3);
  border: 1px dashed var(--c-border);
  border-radius: var(--r-sm);
}

.asb__pool-title {
  margin: 0;
  font-size: var(--fs-sm);
}

.asb__pool-row {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.asb__pool-row :deep(.n-input) {
  min-width: 16rem;
  flex: 1 1 16rem;
}

.asb__table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--fs-sm);
}

.asb__table th,
.asb__table td {
  padding: var(--sp-2) var(--sp-3);
  border-bottom: 1px solid var(--c-border);
  text-align: left;
  vertical-align: middle;
}

.asb__table th {
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.asb__ops {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.asb__err-cell {
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
}

/* v2.0.1：阶段列细进度行。 */
.asb__stage-cell {
  min-width: 180px;
}
.asb__detail-line {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  line-height: 1.6;
}
.asb__detail-line--warn {
  color: var(--c-warning, #d48806);
}

/* 1.2.1 任务A：上传文件列与下载按钮。 */
.asb__files-cell { max-width: 280px; }
.asb__file-row { display: flex; align-items: center; gap: 6px; margin: 2px 0; }
.asb__file-name {
  font-size: var(--fs-xs); word-break: break-all; color: var(--c-text);
}
.asb__file-dl {
  flex: none; border: 1px solid var(--c-border); border-radius: var(--r-sm);
  background: var(--c-bg-elev); color: var(--c-accent); font: inherit;
  font-size: var(--fs-xs); padding: 1px 8px; cursor: pointer;
}
.asb__file-dl:hover { background: var(--c-bg-hover); }

.asb__stats {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-5);
}

.asb__stats div {
  display: flex;
  flex-direction: column;
}

.asb__stats strong {
  font-size: var(--fs-lg);
}

.asb__stats span {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

/* v2.0.5：连通性探测结果列表。 */
.asb__probes {
  list-style: none;
  margin: var(--sp-2) 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.asb__probes li {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  font-size: var(--fs-sm);
}
</style>
