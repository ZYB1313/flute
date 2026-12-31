<script setup lang="ts">
/**
 * 大题陪写控制台：陪写 AI 通道 / 模型池 / 超时与反馈。
 *
 * 范式与 AdminSelfBuildView 相同：挂载时 getAllConfig + listChannels 并行拉取，
 * 表单只提交本页的 solve_* 子集，保存走 PUT /admin/config 批量写。
 *
 * v2.0.4：模型池从「手写 JSON」改成傻瓜式行表单（接口地址 / 通道名称 / 模型名 /
 * 独立 Key / 深度思考开关 / 并发上限 / 权重），并展示网关实时繁忙度。池条目可配
 * 独立 Key，已配置的 Key 只回显掩码 ***set***，原样提交＝保持不变（后端按索引还原）。
 *
 * v2.1.1（契约9）：APK 镜像整块挪到站点配置页（AdminConfigView），本页不再
 * 展示或提交任何 apk_* 键。
 *
 * 关键语义（与后端约定一致，文案里向运营讲清楚）：
 * - 通道留空＝跟随默认路由（成本感知分配），不是「禁用陪写」。
 * - 模型池留空＝单通道；池非空时网关按繁忙度（在途/权重）分配，限流自动冷却换模。
 * - 判分与出大题共用这个池（同一专用模型池）。
 */
import { NButton, NInput, NInputNumber, NSelect, NSpin, NSwitch, NTag, useMessage } from "naive-ui";
import { computed, onMounted, ref } from "vue";

import { getAllConfig, putConfig } from "@/api/adminApi";
import {
  getSolveEconomics,
  getSolveInkStatus,
  getSolvePoolStatus,
  listChannels,
  listSolvePoolProbes,
  probeSolvePool,
} from "@/api/adminConsole";
import type { SolveEconomics } from "@/api/adminConsole";
import type { ChannelRow, SolvePoolProbeRow, SolvePoolStatusEntry } from "@/api/adminConsoleTypes";
import { toApiError } from "@/api/client";

const message = useMessage();

/**
 * v2.0.4：池条目＝接口地址＋通道名称＋模型名＋独立 Key＋深度思考＋并发上限＋权重。
 * Key 留空共用主通道 Key；已配置的 Key 只回显掩码，原样提交＝保持不变。
 */
interface SolvePoolEntry {
  model: string;
  weight: number | null;
  label: string;
  api_key: string;
  base_url: string;
  enable_thinking: boolean;
  max_concurrency: number | null;
}

interface SolveConfig {
  /** 空串＝跟随默认路由。 */
  solve_ai_channel_id: string;
  /** 行表单；空数组＝单通道。 */
  solve_model_pool: SolvePoolEntry[];
  solve_gen_timeout_seconds: number | null;
  solve_hint_timeout_seconds: number | null;
  solve_feedback_enabled: boolean;
  solve_system_prompt: string;
  solve_practice_price_credits: number | null;
  solve_correction_price_credits: number | null;
  solve_ink_enabled: boolean;
  solve_ink_price_credits: number | null;
  solve_earn_enabled: boolean;
  solve_earn_times: number | null;
  /** v4.6.0 商业化：按利润率自动定价 / 手动价。 */
  solve_pricing_mode: "auto" | "manual";
  /** 表单里用百分数（30 = 30%），保存时换成 0.30。 */
  solve_target_margin_pct: number | null;
  solve_cost_safety: number | null;
  solve_amortize_free: boolean;
  solve_expected_calls: number | null;
  solve_input_cost_per_m: number | null;
  solve_output_cost_per_m: number | null;
  solve_daily_free: number | null;
  solve_daily_free_global_cap: number | null;
  solve_ink_included: number | null;
  solve_ink_unit_cost: number | null;
  solve_ink_expected: number | null;
  solve_pass_enabled: boolean;
  solve_pass_days: number | null;
  solve_pass_daily_cap: number | null;
  /** 百分数。 */
  solve_pass_expected_ratio_pct: number | null;
  solve_pass_price_credits: number | null;
}

function emptyConfig(): SolveConfig {
  return {
    solve_ai_channel_id: "",
    solve_model_pool: [],
    solve_gen_timeout_seconds: 90,
    solve_hint_timeout_seconds: 30,
    solve_feedback_enabled: true,
    solve_system_prompt: "",
    solve_practice_price_credits: 170,
    solve_correction_price_credits: 130,
    solve_ink_enabled: true,
    solve_ink_price_credits: 45,
    solve_earn_enabled: true,
    solve_earn_times: 2,
    solve_pricing_mode: "auto",
    solve_target_margin_pct: 30,
    solve_cost_safety: 1.2,
    solve_amortize_free: true,
    solve_expected_calls: 8,
    solve_input_cost_per_m: 2,
    solve_output_cost_per_m: 8,
    solve_daily_free: 2,
    solve_daily_free_global_cap: 1000,
    solve_ink_included: 5,
    solve_ink_unit_cost: 0.04,
    solve_ink_expected: 1.5,
    solve_pass_enabled: true,
    solve_pass_days: 14,
    solve_pass_daily_cap: 20,
    solve_pass_expected_ratio_pct: 35,
    solve_pass_price_credits: 9900,
  };
}

/** v4.6.0：配置里按数字存的商业化键（表单字段同名）。 */
const NUMBER_KEYS = [
  "solve_cost_safety",
  "solve_expected_calls",
  "solve_input_cost_per_m",
  "solve_output_cost_per_m",
  "solve_daily_free",
  "solve_daily_free_global_cap",
  "solve_ink_included",
  "solve_ink_unit_cost",
  "solve_ink_expected",
  "solve_pass_days",
  "solve_pass_daily_cap",
  "solve_pass_price_credits",
] as const;
type NumberKey = (typeof NUMBER_KEYS)[number];

function clamp(value: number | null, low: number, high: number, fallback: number): number {
  const n = typeof value === "number" && Number.isFinite(value) ? value : fallback;
  return Math.max(low, Math.min(high, n));
}

const cfg = ref<SolveConfig>(emptyConfig());
const channels = ref<ChannelRow[]>([]);
/** v2.0.4：池实时繁忙度（只读展示；拉取失败不影响配置编辑）。 */
const poolStatus = ref<SolvePoolStatusEntry[]>([]);
/** v2.0.6（需求⑧）：池条目最近一次健康探测结果（读缓存；手动按钮实时打上游）。 */
const poolProbes = ref<SolvePoolProbeRow[]>([]);
const poolProbeLoading = ref(false);
const loading = ref(false);
const saving = ref(false);
const errorMsg = ref<string | null>(null);

/** 通道下拉：label 带名称＋模型＋档位（＋停用标记），value＝通道 id。 */
const channelOptions = computed(() =>
  channels.value.map((c) => ({
    value: c.id,
    label:
      `${c.name}（${c.model} · ${c.tier === "free" ? "免费" : "付费"}` +
      `${c.enabled ? "" : " · 已停用"}）`,
  })),
);

function applyConfig(items: { key: string; value: unknown }[]): void {
  const next = emptyConfig();
  for (const item of items) {
    switch (item.key) {
      case "solve_ai_channel_id":
      case "solve_system_prompt":
        if (typeof item.value === "string") next[item.key] = item.value;
        break;
      case "solve_model_pool":
        if (Array.isArray(item.value)) {
          next.solve_model_pool = item.value
            .filter(
              (e): e is {
                model: string;
                weight?: number;
                label?: string;
                api_key?: string;
                base_url?: string;
                enable_thinking?: boolean;
                max_concurrency?: number;
              } =>
                typeof e === "object" && e !== null && typeof (e as { model?: unknown }).model === "string",
            )
            .map((e) => ({
              model: e.model,
              weight: typeof e.weight === "number" ? e.weight : 1,
              label: typeof e.label === "string" ? e.label : "",
              api_key: typeof e.api_key === "string" ? e.api_key : "",
              base_url: typeof e.base_url === "string" ? e.base_url : "",
              enable_thinking: Boolean(e.enable_thinking),
              max_concurrency: typeof e.max_concurrency === "number" ? e.max_concurrency : 1,
            }));
        }
        break;
      case "solve_gen_timeout_seconds":
        if (typeof item.value === "number") next.solve_gen_timeout_seconds = item.value;
        break;
      case "solve_hint_timeout_seconds":
        if (typeof item.value === "number") next.solve_hint_timeout_seconds = item.value;
        break;
      case "solve_feedback_enabled":
        next.solve_feedback_enabled = Boolean(item.value);
        break;
      case "solve_practice_price_credits":
        if (typeof item.value === "number") next.solve_practice_price_credits = item.value;
        break;
      case "solve_correction_price_credits":
        if (typeof item.value === "number") next.solve_correction_price_credits = item.value;
        break;
      case "solve_earn_enabled":
        next.solve_earn_enabled = Boolean(item.value);
        break;
      case "solve_earn_times":
        if (typeof item.value === "number") next.solve_earn_times = item.value;
        break;
      case "solve_ink_enabled":
        next.solve_ink_enabled = Boolean(item.value);
        break;
      case "solve_ink_price_credits":
        if (typeof item.value === "number") next.solve_ink_price_credits = item.value;
        break;
      case "solve_pricing_mode":
        next.solve_pricing_mode = item.value === "manual" ? "manual" : "auto";
        break;
      case "solve_target_margin":
        if (typeof item.value === "number") next.solve_target_margin_pct = Math.round(item.value * 1000) / 10;
        break;
      case "solve_pass_expected_ratio":
        if (typeof item.value === "number") next.solve_pass_expected_ratio_pct = Math.round(item.value * 1000) / 10;
        break;
      case "solve_amortize_free":
        next.solve_amortize_free = Boolean(item.value);
        break;
      case "solve_pass_enabled":
        next.solve_pass_enabled = Boolean(item.value);
        break;
      default:
        if ((NUMBER_KEYS as readonly string[]).includes(item.key) && typeof item.value === "number") {
          next[item.key as NumberKey] = item.value;
        }
    }
  }
  cfg.value = next;
}

/** SimpleTex 凭据只入不出：留空表示保持不变，保存后立即清空输入框。 */
const inkAppId = ref("");
const inkAppSecret = ref("");

/** v4.6.0 商业化看板（只读）：定价明细与最近 30 天利润率。 */
const economics = ref<SolveEconomics | null>(null);

function pct(value: number | null | undefined): string {
  return typeof value === "number" ? `${(value * 100).toFixed(1)}%` : "—";
}

function yuan(value: number | null | undefined): string {
  return typeof value === "number" ? `${value.toFixed(value < 1 ? 4 : 2)} 元` : "—";
}

/** 手写识别可用状态：只知道服务器读没读到密钥，不回显密钥。 */
const inkStatus = ref<{ switched_on: boolean; has_credentials: boolean } | null>(null);

async function refresh(): Promise<void> {
  loading.value = true;
  errorMsg.value = null;
  try {
    const [config, channelList] = await Promise.all([getAllConfig(), listChannels()]);
    applyConfig(config.items);
    channels.value = channelList.items;
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
  try {
    inkStatus.value = await getSolveInkStatus();
  } catch {
    inkStatus.value = null;
  }
  try {
    economics.value = await getSolveEconomics();
  } catch {
    economics.value = null;
  }
  // 繁忙度是顺带展示：失败只清空状态行，不让整页报错。
  try {
    poolStatus.value = (await getSolvePoolStatus()).entries;
  } catch {
    poolStatus.value = [];
  }
  try {
    poolProbes.value = (await listSolvePoolProbes()).items;
  } catch {
    poolProbes.value = [];
  }
}

/** 按模型名匹配繁忙度；同名多条时按出现顺序取，取完移除避免重复。 */
function statusForEntry(entry: SolvePoolEntry, index: number): SolvePoolStatusEntry | null {
  const sameModel = poolStatus.value.filter((s) => s.model === entry.model.trim());
  const priorSame = cfg.value.solve_model_pool
    .slice(0, index)
    .filter((e) => e.model.trim() === entry.model.trim()).length;
  return sameModel[priorSame] ?? null;
}

/** 池行状态文案：冷却中 / 忙碌（在途 N）/ 空闲。 */
function statusText(entry: SolvePoolEntry, index: number): string {
  const s = statusForEntry(entry, index);
  if (!s) return "未运行";
  if (s.cooldown_remaining > 0) return `冷却中（${Math.ceil(s.cooldown_remaining)} 秒后可用）`;
  if (s.inflight > 0) return `忙碌（在途 ${s.inflight} / 上限 ${s.max_concurrency}）`;
  return "空闲";
}

/** v2.0.4：池编辑行操作。空行（模型名没填）保存时过滤，不阻塞保存。 */
function addPoolRow(): void {
  cfg.value.solve_model_pool.push({
    model: "",
    weight: 1,
    label: "",
    api_key: "",
    base_url: "",
    enable_thinking: false,
    max_concurrency: 1,
  });
}

function removePoolRow(index: number): void {
  cfg.value.solve_model_pool.splice(index, 1);
}

async function save(): Promise<void> {
  const c = cfg.value;
  saving.value = true;
  try {
    await putConfig({
      // NSelect clearable 清空时回传 null：兜底为空串＝跟随默认路由。
      solve_ai_channel_id: (c.solve_ai_channel_id ?? "").trim(),
      solve_model_pool: c.solve_model_pool
        .filter((e) => e.model.trim())
        .map((e) => {
          const row: Record<string, unknown> = {
            model: e.model.trim(),
            weight: Math.max(1, e.weight ?? 1),
            enable_thinking: e.enable_thinking,
            max_concurrency: Math.max(1, Math.min(8, e.max_concurrency ?? 1)),
          };
          if (e.label.trim()) row.label = e.label.trim();
          // 掩码原样回传＝保留旧 Key（后端按索引还原）；空＝共用主通道 Key。
          if (e.api_key.trim()) row.api_key = e.api_key.trim();
          if (e.base_url.trim()) row.base_url = e.base_url.trim();
          return row;
        }),
      solve_gen_timeout_seconds: Math.max(30, Math.min(180, c.solve_gen_timeout_seconds ?? 90)),
      solve_hint_timeout_seconds: Math.max(10, Math.min(60, c.solve_hint_timeout_seconds ?? 30)),
      solve_feedback_enabled: c.solve_feedback_enabled,
      solve_system_prompt: c.solve_system_prompt,
      solve_practice_price_credits: Math.max(
        1,
        Math.min(100000, Math.round(c.solve_practice_price_credits ?? 170)),
      ),
      solve_correction_price_credits: Math.max(
        1,
        Math.min(100000, Math.round(c.solve_correction_price_credits ?? 130)),
      ),
      ...(inkAppId.value.trim() ? { simpletex_app_id: inkAppId.value.trim() } : {}),
      ...(inkAppSecret.value.trim() ? { simpletex_app_secret: inkAppSecret.value.trim() } : {}),
      solve_earn_enabled: c.solve_earn_enabled,
      solve_earn_times: Math.max(1, Math.min(5, Math.round(c.solve_earn_times ?? 2))),
      solve_ink_enabled: c.solve_ink_enabled,
      solve_ink_price_credits: Math.max(
        1,
        Math.min(100000, Math.round(c.solve_ink_price_credits ?? 45)),
      ),
      // v4.6.0 商业化。
      solve_pricing_mode: c.solve_pricing_mode,
      solve_target_margin: clamp(c.solve_target_margin_pct, 10, 80, 30) / 100,
      solve_cost_safety: clamp(c.solve_cost_safety, 1, 3, 1.2),
      solve_amortize_free: c.solve_amortize_free,
      solve_expected_calls: clamp(c.solve_expected_calls, 0, 60, 8),
      solve_input_cost_per_m: clamp(c.solve_input_cost_per_m, 0.000001, 1000, 2),
      solve_output_cost_per_m: clamp(c.solve_output_cost_per_m, 0.000001, 1000, 8),
      solve_daily_free: Math.round(clamp(c.solve_daily_free, 0, 20, 2)),
      solve_daily_free_global_cap: Math.round(clamp(c.solve_daily_free_global_cap, 0, 1000000, 1000)),
      solve_ink_included: Math.round(clamp(c.solve_ink_included, 0, 50, 5)),
      solve_ink_unit_cost: clamp(c.solve_ink_unit_cost, 0, 10, 0.04),
      solve_ink_expected: clamp(c.solve_ink_expected, 0, 50, 1.5),
      solve_pass_enabled: c.solve_pass_enabled,
      solve_pass_days: Math.round(clamp(c.solve_pass_days, 1, 120, 14)),
      solve_pass_daily_cap: Math.round(clamp(c.solve_pass_daily_cap, 1, 200, 20)),
      solve_pass_expected_ratio: clamp(c.solve_pass_expected_ratio_pct, 5, 100, 35) / 100,
      solve_pass_price_credits: Math.round(clamp(c.solve_pass_price_credits, 1, 10000000, 9900)),
    });
    inkAppId.value = "";
    inkAppSecret.value = "";
    message.success("已保存大题陪写配置");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    saving.value = false;
  }
}

/**
 * v2.0.6（需求⑧）：手动检测池全部条目（真实打一次上游，最小请求）。
 * 探通的条目立即解除冷却恢复分配；探测后刷新繁忙度让运营马上看到。
 */
async function onProbePool(): Promise<void> {
  poolProbeLoading.value = true;
  try {
    poolProbes.value = (await probeSolvePool()).items;
    message.success("检测完成");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    poolProbeLoading.value = false;
  }
}

onMounted(() => {
  void refresh();
});
</script>

<template>
  <section class="asv">
    <header class="asv__head">
      <div>
        <h1 class="asv__title">大题陪写</h1>
        <p class="asv__subtitle">
          陪写 AI 通道与模型池、生成/提示超时、讲后反馈、系统提示词与 Credits 定价
        </p>
      </div>
      <NButton size="small" secondary data-test="solve-refresh" @click="refresh">刷新</NButton>
    </header>

    <p v-if="errorMsg" class="asv__error" role="alert">{{ errorMsg }}</p>
    <NSpin v-if="loading" />

    <template v-else>
      <!-- 陪写 AI -->
      <section class="asv__block" data-test="solve-group-ai">
        <h2 class="asv__block-title">陪写 AI</h2>
        <div class="asv__form">
          <label class="asv__field asv__field--wide">
            <span>陪写通道（留空＝跟随默认路由）</span>
            <NSelect
              v-model:value="cfg.solve_ai_channel_id"
              :options="channelOptions"
              clearable
              placeholder="跟随默认路由（成本感知分配）"
              data-test="solve-channel-select"
            />
          </label>
          <label class="asv__field">
            <span>整题生成超时（30–180 秒）</span>
            <NInputNumber
              v-model:value="cfg.solve_gen_timeout_seconds"
              :min="30"
              :max="180"
              data-test="solve-gen-timeout"
            />
          </label>
          <label class="asv__field">
            <span>提示生成超时（10–60 秒）</span>
            <NInputNumber
              v-model:value="cfg.solve_hint_timeout_seconds"
              :min="10"
              :max="60"
              data-test="solve-hint-timeout"
            />
          </label>
          <label class="asv__field">
            <span>讲后反馈（AI 点评用户讲述）</span>
            <NSwitch v-model:value="cfg.solve_feedback_enabled" data-test="solve-feedback" />
          </label>
          <label class="asv__field asv__field--wide">
            <span>系统提示词（留空＝内置默认）</span>
            <NInput
              v-model:value="cfg.solve_system_prompt"
              type="textarea"
              :autosize="{ minRows: 3, maxRows: 10 }"
              placeholder="留空使用内置默认提示词"
              data-test="solve-system-prompt"
            />
          </label>
        </div>
      </section>

      <!-- 模型池（v2.0.4：傻瓜式行表单，判分与出大题共用此池） -->
      <section class="asv__block" data-test="solve-group-pool">
        <div class="asv__pool-head">
          <h2 class="asv__block-title">模型池（判分与出题共用）</h2>
          <NButton size="tiny" secondary data-test="solve-pool-add" @click="addPoolRow">
            添加模型
          </NButton>
          <NButton
            size="tiny"
            secondary
            data-test="solve-pool-probe"
            :loading="poolProbeLoading"
            @click="onProbePool"
          >
            检测健康
          </NButton>
        </div>
        <p class="asv__hint">
          直接填表即可，不用写 JSON。配置多个模型后，网关按繁忙程度自动分配任务：
          在途调用少、权重高的模型优先承接；调用失败的条目立即换用其余条目重试，
          瞬时故障短暂冷却，「检测健康」探通即恢复分配。
          池为空＝单通道（只走上方通道）。每条可配独立接口地址与 API Key（留空共用主通道）；
          已配置的 Key 显示 ***set***，原样保存即保持不变。深度思考可按条目单独开关，
          并发上限限制同时调用数（1–8）。
        </p>
        <!-- v2.0.6：池健康探测结果。只回状态/延迟/固定文案，无地址与 Key。 -->
        <ul v-if="poolProbes.length" class="asv__probes" data-test="solve-pool-probe-list">
          <li v-for="p in poolProbes" :key="p.label" data-test="solve-pool-probe-row">
            <NTag size="small" :type="p.ok ? 'success' : p.reachable ? 'warning' : 'error'">
              {{ p.ok ? "健康" : p.reachable ? "可达但异常" : "不可达" }}
            </NTag>
            <span>{{ p.label }}（{{ p.model }}）</span>
            <span class="asv__hint">
              {{ p.message }}{{ p.latency_ms != null ? ` · ${p.latency_ms}ms` : "" }}
            </span>
          </li>
        </ul>
        <div
          v-for="(entry, i) in cfg.solve_model_pool"
          :key="i"
          class="asv__pool-row"
          data-test="solve-pool-row"
        >
          <NInput
            v-model:value="entry.base_url"
            data-test="solve-pool-url"
            placeholder="通道接口地址（留空用默认）"
          />
          <NInput
            v-model:value="entry.label"
            data-test="solve-pool-label"
            placeholder="通道名称，如 千问A（区分同名模型）"
          />
          <NInput
            v-model:value="entry.model"
            data-test="solve-pool-model"
            placeholder="调用模型名称，如 qwen3.8-flash"
          />
          <NInput
            v-model:value="entry.api_key"
            data-test="solve-pool-key"
            type="password"
            show-password-on="click"
            placeholder="API Key（留空共用主 Key）"
          />
          <label class="asv__pool-switch">
            <span>深度思考</span>
            <NSwitch v-model:value="entry.enable_thinking" data-test="solve-pool-thinking" />
          </label>
          <label class="asv__pool-num">
            <span>并发上限</span>
            <NInputNumber
              v-model:value="entry.max_concurrency"
              :min="1"
              :max="8"
              data-test="solve-pool-concurrency"
            />
          </label>
          <label class="asv__pool-num">
            <span>权重</span>
            <NInputNumber
              v-model:value="entry.weight"
              :min="1"
              :max="100"
              data-test="solve-pool-weight"
            />
          </label>
          <span class="asv__pool-status" data-test="solve-pool-status">
            {{ statusText(entry, i) }}
          </span>
          <NButton
            size="tiny"
            quaternary
            data-test="solve-pool-remove"
            @click="removePoolRow(i)"
          >
            移除
          </NButton>
        </div>
        <p v-if="!cfg.solve_model_pool.length" class="asv__hint" data-test="solve-pool-empty">
          未配置模型池：出题、判分与填充全部走上方通道（单通道）。
        </p>
      </section>

      <section class="asv__block" data-test="solve-group-earn">
        <h2 class="asv__block-title">会了才省</h2>
        <p class="asv__hint">
          同一类常规步骤（代入、化简、求导等），学生独立做对几次之后，AI 才替他补写。看过提示或跳过的不计数；
          极限、多层分式这类难输入的步骤不受限制，仍由 AI 补写。
        </p>
        <div class="asv__form">
          <label class="asv__field">
            <span>启用（关闭后 AI 照旧补写全部常规步）</span>
            <NSwitch v-model:value="cfg.solve_earn_enabled" data-test="solve-earn-enabled" />
          </label>
          <label class="asv__field">
            <span>同类要独立做对几次（1–5）</span>
            <NInputNumber v-model:value="cfg.solve_earn_times" :min="1" :max="5" data-test="solve-earn-times" />
          </label>
        </div>
      </section>

      <section class="asv__block" data-test="solve-group-economics">
        <h2 class="asv__block-title">商业化：收「记住你」的钱，不收「每判一次」的钱</h2>
        <p class="asv__hint">
          一道题的价格已经含了判定、提示、补过程、考场标准、整页批改和前几次手写识别，题里不再按次收钱。
          自动定价：题价 = 每道题成本 × 安全系数 ÷ 每 Credit 收入 ÷ (1 − 目标利润率)。成本先用估计值，
          最近 30 天攒够 30 道题后改用实测；打开「免费成本摊进付费价」时，每日免费题的成本按实测比例摊进付费价，
          保证整体不亏。手动定价低于成本（利润率 &lt; 0）时后端拒绝出题。
        </p>
        <div v-if="economics" class="asv__econ" data-test="solve-economics">
          <div class="asv__econ-card">
            <strong>大题陪写 · {{ economics.practice.price }} Credits / 道</strong>
            <span>成本 {{ yuan(economics.practice.estimated_cost_cny) }}（{{ economics.practice.cost_source === "measured" ? `实测 ${economics.practice.samples} 道` : "估计" }}）</span>
            <span>利润率 {{ pct(economics.practice.margin) }} · 目标 {{ pct(economics.practice.target_margin) }}</span>
            <span v-if="economics.practice.below_cost" class="asv__warn">低于成本，已暂停出题</span>
          </div>
          <div class="asv__econ-card">
            <strong>改错题 · {{ economics.correction.price }} Credits / 道</strong>
            <span>利润率 {{ pct(economics.correction.margin) }}</span>
            <span>额外手写识别 {{ economics.ink_extra_price }} Credits / 次</span>
          </div>
          <div class="asv__econ-card">
            <strong>通行证 · {{ economics.pass.price }} Credits</strong>
            <span>{{ economics.pass.days }} 天 × 每天 {{ economics.pass.daily_cap }} 道，预计用 {{ pct(economics.pass.expected_ratio) }}（{{ economics.pass.ratio_source === "measured" ? "实测" : "估计" }}）</span>
            <span>预计利润率 {{ pct(economics.pass.margin) }}</span>
            <span class="asv__muted" data-test="solve-pass-worst">
              个别学生每天都做满 {{ economics.pass.daily_cap }} 道时，这一张的利润率是 {{ pct(economics.pass.worst_margin) }}；整体看预计利润率，攒够 5 张到期后按实测使用率自动调价。想压住单张风险，就调低每天上限或调高预计使用率。
            </span>
          </div>
          <div class="asv__econ-card" :class="{ 'asv__econ-card--warn': economics.last_30_days.below_target }">
            <strong>最近 30 天 · 利润率 {{ pct(economics.last_30_days.margin) }}</strong>
            <span>付费 {{ economics.last_30_days.paid_problems }} · 免费 {{ economics.last_30_days.free_problems }} · 通行证 {{ economics.last_30_days.pass_problems }} 道，卖出通行证 {{ economics.last_30_days.passes_sold }} 张</span>
            <span>收入 {{ yuan(economics.last_30_days.revenue_cny) }} · 成本 {{ yuan(economics.last_30_days.cost_cny) }}（成本为估算）</span>
            <span v-if="economics.last_30_days.below_target" class="asv__warn">低于目标利润率：可以调高利润率、减少每日免费题或打开免费成本摊入。</span>
          </div>
        </div>
        <div class="asv__form">
          <label class="asv__field">
            <span>定价方式</span>
            <NSelect
              v-model:value="cfg.solve_pricing_mode"
              :options="[
                { value: 'auto', label: '按目标利润率自动定价（推荐）' },
                { value: 'manual', label: '手动定价（用下面的手动价）' },
              ]"
              data-test="solve-pricing-mode"
            />
          </label>
          <label class="asv__field">
            <span>目标利润率（%，10–80）</span>
            <NInputNumber v-model:value="cfg.solve_target_margin_pct" :min="10" :max="80" :step="1" data-test="solve-target-margin" />
          </label>
          <label class="asv__field">
            <span>成本安全系数（1–3）</span>
            <NInputNumber v-model:value="cfg.solve_cost_safety" :min="1" :max="3" :step="0.1" data-test="solve-cost-safety" />
          </label>
          <label class="asv__field">
            <span>免费成本摊进付费价</span>
            <NSwitch v-model:value="cfg.solve_amortize_free" data-test="solve-amortize-free" />
          </label>
          <label class="asv__field">
            <span>每人每天免费题（0–20）</span>
            <NInputNumber v-model:value="cfg.solve_daily_free" :min="0" :max="20" data-test="solve-daily-free" />
          </label>
          <label class="asv__field">
            <span>全站每天免费题上限</span>
            <NInputNumber v-model:value="cfg.solve_daily_free_global_cap" :min="0" :max="1000000" :step="100" data-test="solve-daily-free-cap" />
          </label>
          <label class="asv__field">
            <span>每道题含几次手写识别</span>
            <NInputNumber v-model:value="cfg.solve_ink_included" :min="0" :max="50" data-test="solve-ink-included" />
          </label>
          <label class="asv__field">
            <span>出题外每题预计调用模型几次</span>
            <NInputNumber v-model:value="cfg.solve_expected_calls" :min="0" :max="60" data-test="solve-expected-calls" />
          </label>
          <label class="asv__field">
            <span>输入单价（元 / 百万 tokens）</span>
            <NInputNumber v-model:value="cfg.solve_input_cost_per_m" :min="0" :max="1000" :step="0.1" data-test="solve-input-cost" />
          </label>
          <label class="asv__field">
            <span>输出单价（元 / 百万 tokens）</span>
            <NInputNumber v-model:value="cfg.solve_output_cost_per_m" :min="0" :max="1000" :step="0.1" data-test="solve-output-cost" />
          </label>
          <label class="asv__field">
            <span>手写识别每次成本（元）</span>
            <NInputNumber v-model:value="cfg.solve_ink_unit_cost" :min="0" :max="10" :step="0.01" data-test="solve-ink-unit-cost" />
          </label>
          <label class="asv__field">
            <span>每题预计手写识别次数</span>
            <NInputNumber v-model:value="cfg.solve_ink_expected" :min="0" :max="50" :step="0.5" data-test="solve-ink-expected" />
          </label>
        </div>
        <h3 class="asv__block-title">考试季通行证</h3>
        <div class="asv__form">
          <label class="asv__field">
            <span>开放通行证</span>
            <NSwitch v-model:value="cfg.solve_pass_enabled" data-test="solve-pass-enabled" />
          </label>
          <label class="asv__field">
            <span>天数</span>
            <NInputNumber v-model:value="cfg.solve_pass_days" :min="1" :max="120" data-test="solve-pass-days" />
          </label>
          <label class="asv__field">
            <span>每天最多几道</span>
            <NInputNumber v-model:value="cfg.solve_pass_daily_cap" :min="1" :max="200" data-test="solve-pass-cap" />
          </label>
          <label class="asv__field">
            <span>预计使用率（%，定价用；攒够 5 张后改用实测）</span>
            <NInputNumber v-model:value="cfg.solve_pass_expected_ratio_pct" :min="5" :max="100" data-test="solve-pass-ratio" />
          </label>
          <label class="asv__field">
            <span>手动价（Credits，仅手动定价时生效）</span>
            <NInputNumber v-model:value="cfg.solve_pass_price_credits" :min="1" :max="10000000" :step="100" data-test="solve-pass-price" />
          </label>
        </div>
      </section>

      <section class="asv__block" data-test="solve-group-pricing">
        <h2 class="asv__block-title">手动价与手写识别</h2>
        <p class="asv__hint">
          下面三个价格只在「手动定价」时生效；自动定价时按上面的利润率计算。手写识别：每道题前几次含在题价里，
          超出的和不在做题时的识别按次收，成功才扣，点选修改不扣。
        </p>
        <div class="asv__form">
          <label class="asv__field">
            <span>大题陪写 · 每道（Credits）</span>
            <NInputNumber
              v-model:value="cfg.solve_practice_price_credits"
              :min="1"
              :max="100000"
              :step="10"
              data-test="solve-practice-price"
            />
          </label>
          <label class="asv__field">
            <span>改错题 · 每道（Credits）</span>
            <NInputNumber
              v-model:value="cfg.solve_correction_price_credits"
              :min="1"
              :max="100000"
              :step="10"
              data-test="solve-correction-price"
            />
          </label>
          <label class="asv__field">
            <span>手写识别 · 每次成功（Credits）</span>
            <NInputNumber
              v-model:value="cfg.solve_ink_price_credits"
              :min="1"
              :max="100000"
              :step="5"
              data-test="solve-ink-price"
            />
          </label>
          <label class="asv__field">
            <span>开放手写识别（关闭后前台提示尚未开通）</span>
            <NSwitch v-model:value="cfg.solve_ink_enabled" data-test="solve-ink-enabled" />
          </label>
        </div>
        <p v-if="inkStatus" class="asv__hint" role="status" data-test="solve-ink-status">
          <template v-if="!inkStatus.has_credentials">
            手写识别当前不可用：还没有 SimpleTex 密钥。请在下面填写 APP ID 和 APP Secret 并保存。
          </template>
          <template v-else-if="!inkStatus.switched_on">手写识别当前已关闭，密钥正常。</template>
          <template v-else>手写识别可用：密钥已读取，开关已打开。</template>
        </p>
        <div class="asv__form">
          <label class="asv__field">
            <span>SimpleTex APP ID</span>
            <NInput
              v-model:value="inkAppId"
              type="password"
              :input-props="{ autocomplete: 'off' }"
              :placeholder="inkStatus?.has_credentials ? '已设置（留空保持不变）' : '粘贴 APP ID'"
              data-test="solve-ink-app-id"
            />
          </label>
          <label class="asv__field">
            <span>SimpleTex APP Secret</span>
            <NInput
              v-model:value="inkAppSecret"
              type="password"
              :input-props="{ autocomplete: 'new-password' }"
              :placeholder="inkStatus?.has_credentials ? '已设置（留空保持不变）' : '粘贴 APP Secret'"
              data-test="solve-ink-app-secret"
            />
          </label>
        </div>
        <p class="asv__hint">
          在 simpletex.cn 用户中心的「应用列表」创建应用后获得，两项要来自同一个应用。加密保存，
          保存后不再显示，立即生效，无需重启；这里没填时才使用服务器 .env 里的值。
        </p>
      </section>

      <div class="asv__save">
        <NButton
          type="primary"
          :loading="saving"
          data-test="solve-save"
          @click="save"
        >
          保存配置
        </NButton>
      </div>
    </template>
  </section>
</template>

<style scoped>
.asv__econ {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
  margin: 12px 0;
}

.asv__econ-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px;
  border: 1px solid var(--c-border);
  border-radius: 12px;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.asv__econ-card strong {
  color: var(--c-text);
}

.asv__econ-card--warn {
  border-color: var(--c-warning);
}

.asv__warn {
  color: var(--c-danger);
}

.asv__muted {
  color: var(--c-text-muted);
  font-size: var(--fs-xs, 12px);
  line-height: 1.5;
}

.asv {
  display: flex;
  flex-direction: column;
  gap: var(--sp-5);
}

.asv__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-4);
}

.asv__title {
  margin: 0;
  font-size: var(--fs-xl);
}

.asv__subtitle {
  margin: var(--sp-1) 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.asv__block {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.asv__block-title {
  margin: 0;
  font-size: var(--fs-md);
}

.asv__hint {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  line-height: 1.7;
}

.asv__error {
  margin: 0;
  padding: var(--sp-3);
  border-radius: var(--r-sm);
  background: color-mix(in srgb, var(--c-danger) 12%, transparent);
  color: var(--c-danger);
  font-size: var(--fs-sm);
}

.asv__form {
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

.asv__field {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  min-width: 12rem;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.asv__field--wide {
  min-width: 26rem;
  flex: 1 1 100%;
}

.asv__pool-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
}

.asv__pool-row {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: var(--sp-2);
  padding: var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}

.asv__pool-row :deep(.n-input) {
  flex: 1 1 12rem;
  min-width: 10rem;
}

.asv__pool-switch,
.asv__pool-num {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.asv__pool-num {
  width: 6.5rem;
}

.asv__pool-status {
  align-self: center;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  white-space: nowrap;
}

/* v2.0.6：池健康探测结果列表（与自建库控制台 asb__probes 同范式）。 */
.asv__probes {
  list-style: none;
  margin: var(--sp-2) 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.asv__probes li {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  font-size: var(--fs-sm);
}

.asv__save {
  display: flex;
  justify-content: flex-start;
}
</style>
