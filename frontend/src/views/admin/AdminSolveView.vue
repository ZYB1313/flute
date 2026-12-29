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
  getSolveInkStatus,
  getSolvePoolStatus,
  listChannels,
  listSolvePoolProbes,
  probeSolvePool,
} from "@/api/adminConsole";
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
  };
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
    }
  }
  cfg.value = next;
}

/** SimpleTex 凭据只入不出：留空表示保持不变，保存后立即清空输入框。 */
const inkAppId = ref("");
const inkAppSecret = ref("");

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

      <section class="asv__block" data-test="solve-group-pricing">
        <h2 class="asv__block-title">Credits 定价</h2>
        <p class="asv__hint">
          每次成功新建一道题扣一次，失败不扣；低于 40% 毛利保本线时后端会拒绝生成。
          建议 170 / 130：已含判定、提示、补写和「说动作」的模型费用。
          手写识别单独收费，不含在题价里：成功识别才扣，点选修改不扣；试用账号同价、
          累计 3 次。轻量模型每次约 0.01–0.04 元，按 40% 毛利建议 45，月用量稳定超过
          5000 次后可降到 12 左右。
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
