<script setup lang="ts">
/**
 * 模型通道页（I16）：加通道、改 Key、启停、删除（v2.0.4），外加一张只读用量表。
 *
 * 泄漏防线（门禁一）
 * ----------------
 * 模板里**没有任何一处**渲染 base_url 或完整 Key。列表只渲染 `key_mask`；
 * 新增表单里的地址与 Key 输入框在提交成功后立即清空，且用 type=password，
 * 这样它们既不进 DOM 文本、也不留在输入框的 value 里。
 *
 * 为什么不做「编辑通道」
 * --------------------
 * I16 把可操作项写死成三件事。路由、降级、配额全部写死在代码里（A11/A13），
 * 做成可配置项等于把「1 并发的免费通道被塞进 30 个并发」这种事故交给运营。
 * 上游能力字段因此只在**新增时**填一次，之后要改就停用旧的、加一条新的。
 */
import { computed, onMounted, ref } from "vue";
import { NButton, NInput, NInputNumber, NPopconfirm, NSelect, NSpin, NSwitch, NTag, useMessage } from "naive-ui";

import {
  createChannel,
  deleteChannel,
  getChannelBalance,
  listChannelBalances,
  listChannelProbes,
  listChannelUsage,
  listChannels,
  probeChannel,
  rotateChannelKey,
  toggleChannel,
} from "@/api/adminConsole";
import type {
  ChannelBalanceOut,
  ChannelProbeOut,
  ChannelRow,
  ChannelUsageRow,
} from "@/api/adminConsoleTypes";
import { toApiError } from "@/api/client";

const message = useMessage();

const channels = ref<ChannelRow[]>([]);
const usage = ref<ChannelUsageRow[]>([]);
const loading = ref(false);
const usageDay = ref("");

/**
 * 各通道最新一次查到的余额。键为通道 id。
 *
 * 只在进页与点「刷新」时查，不自动轮询：余额接口是**付费上游的真实查询**，
 * 有些服务商对查询也限流，自动轮询等于自己给自己制造 429。
 */
const balances = ref<Record<string, ChannelBalanceOut>>({});
const balanceLoading = ref("");

/** v2.0.5：各通道最近一次连通性探测结果（读缓存，不打上游）。键为通道 id。 */
const probes = ref<Record<string, ChannelProbeOut>>({});
const probeLoading = ref("");

/** 新增表单。提交后整体清空，绝不把凭据留在内存或 DOM 里。 */
const adding = ref(false);
const draft = ref(emptyDraft());

/** 改 Key 面板：一次只开一条。 */
const rotatingId = ref("");
const rotateValue = ref("");

function emptyDraft() {
  return {
    name: "",
    provider: "zhipu",
    model: "",
    base_url: "",
    api_key: "",
    upstream_max_concurrency: 1,
    upstream_max_rpm: 60,
    upstream_max_tpm: 100000,
    weight: 1,
    tier: "free" as "free" | "paid",
  };
}

/** 免费/付费分类选项（站主要求：接入 API 时区分）。新增时选定，之后不可改。 */
const tierOptions = [
  { label: "免费模型", value: "free" },
  { label: "付费模型", value: "paid" },
];

const enabledCount = computed(() => channels.value.filter((c) => c.enabled).length);

async function refresh(): Promise<void> {
  loading.value = true;
  try {
    const [channelData, usageData] = await Promise.all([
      listChannels(),
      listChannelUsage(usageDay.value || undefined),
    ]);
    channels.value = channelData.items;
    usage.value = usageData.items;
    // 余额是顺带的一次批量查询；失败只让余额列显示「—」，不让整页报错。
    try {
      const b = await listChannelBalances();
      const map: Record<string, ChannelBalanceOut> = {};
      for (const item of b.items) {
        map[item.channel_id] = {
          supported: item.balance !== null,
          currency: item.currency,
          balance: item.balance,
          floor_cny: b.floor_cny,
          auto_disabled_reason: item.auto_disabled_reason,
          enabled: item.enabled,
        };
      }
      balances.value = map;
    } catch {
      balances.value = {};
    }
    // 连通性结果顺带读缓存；失败只让徽标缺席（显示「未检测」），不整页报错。
    try {
      const p = await listChannelProbes();
      const map: Record<string, ChannelProbeOut> = {};
      for (const item of p.items) {
        map[item.channel_id] = item;
      }
      probes.value = map;
    } catch {
      probes.value = {};
    }
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    loading.value = false;
  }
}

onMounted(refresh);

/** 单通道实时刷新：用户点「刷新」时才打上游。 */
async function onRefreshBalance(channelId: string): Promise<void> {
  balanceLoading.value = channelId;
  try {
    balances.value = { ...balances.value, [channelId]: await getChannelBalance(channelId) };
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    balanceLoading.value = "";
  }
}

/** v2.0.5：手动检测单通道连通性（真实打一次上游，最小请求）。 */
async function onProbe(channelId: string): Promise<void> {
  probeLoading.value = channelId;
  try {
    probes.value = { ...probes.value, [channelId]: await probeChannel(channelId) };
    const p = probes.value[channelId];
    message.success(p.ok ? "通道连通" : p.message);
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    probeLoading.value = "";
  }
}

/** 余额是否已低于后端给的下限（后端回 floor_cny，前端不硬编码）。 */
function isLowBalance(channelId: string): boolean {
  const b = balances.value[channelId];
  if (!b || b.balance === null) return false;
  return Number(b.balance) <= Number(b.floor_cny);
}

async function onCreate(): Promise<void> {
  const d = draft.value;
  if (!d.name || !d.model || !d.base_url || !d.api_key) {
    message.warning("名称、模型、接口地址与 Key 都要填");
    return;
  }
  try {
    await createChannel({ ...d });
    // 立刻清空：这两个字段是本次会话里唯一持有明文凭据的地方。
    draft.value = emptyDraft();
    adding.value = false;
    message.success("通道已添加");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

function openRotate(id: string): void {
  rotatingId.value = id;
  rotateValue.value = "";
}

async function onRotate(): Promise<void> {
  if (!rotateValue.value.trim()) {
    message.warning("请填入新的 Key");
    return;
  }
  try {
    await rotateChannelKey(rotatingId.value, rotateValue.value.trim());
    rotateValue.value = "";
    rotatingId.value = "";
    message.success("Key 已更新，下次请求即生效（无需重启）");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function onToggle(row: ChannelRow, next: boolean): Promise<void> {
  try {
    await toggleChannel(row.id, next);
    row.enabled = next;
    message.success(next ? "已启用" : "已停用");
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

/** v2.0.4：删除通道。UI 用 NPopconfirm 二次确认；后端级联删用量并写审计。 */
async function onDelete(row: ChannelRow): Promise<void> {
  try {
    await deleteChannel(row.id);
    message.success(`通道「${row.name}」已删除`);
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function onUsageFilter(): Promise<void> {
  await refresh();
}

function fmtDate(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString("zh-CN", { hour12: false }) : "—";
}
</script>

<template>
  <div class="ch-view">
    <header class="ch-head">
      <div>
        <h1 class="ch-title">模型通道</h1>
        <p class="ch-sub">
          启用中 {{ enabledCount }} / 共 {{ channels.length }} 条 ·
          可操作项「加通道 / 改 Key / 启停 / 删除」，路由与配额写死在代码里
        </p>
      </div>
      <NButton type="primary" data-test="channel-add" @click="adding = !adding">
        {{ adding ? "收起" : "加通道" }}
      </NButton>
    </header>

    <section v-if="adding" class="ch-form" data-test="channel-form">
      <div class="ch-form__grid">
        <label class="ch-field">
          <span>名称</span>
          <NInput v-model:value="draft.name" data-test="channel-name-input" placeholder="GLM-4-Flash" />
        </label>
        <label class="ch-field">
          <span>供应商</span>
          <NInput v-model:value="draft.provider" data-test="channel-provider-input" />
        </label>
        <label class="ch-field">
          <span>模型</span>
          <NInput v-model:value="draft.model" data-test="channel-model-input" placeholder="glm-4-flash-250414" />
        </label>
        <label class="ch-field">
          <span>接口地址（只入不出）</span>
          <NInput
            v-model:value="draft.base_url"
            data-test="channel-url-input"
            type="password"
            placeholder="https://…"
          />
        </label>
        <label class="ch-field">
          <span>API Key（只入不出）</span>
          <NInput
            v-model:value="draft.api_key"
            data-test="channel-newkey-input"
            type="password"
            placeholder="sk-…"
          />
        </label>
        <label class="ch-field">
          <span>上游并发（官方实测值）</span>
          <NInputNumber v-model:value="draft.upstream_max_concurrency" :min="1" :max="1000" />
        </label>
        <label class="ch-field">
          <span>上游 RPM</span>
          <NInputNumber v-model:value="draft.upstream_max_rpm" :min="1" :max="100000" />
        </label>
        <label class="ch-field">
          <span>上游 TPM</span>
          <NInputNumber v-model:value="draft.upstream_max_tpm" :min="1" :max="100000000" />
        </label>
        <label class="ch-field">
          <span>权重</span>
          <NInputNumber v-model:value="draft.weight" :min="1" :max="100" />
        </label>
        <label class="ch-field">
          <span>分类（免费/付费）</span>
          <NSelect
            v-model:value="draft.tier"
            data-test="channel-tier-select"
            :options="tierOptions"
          />
        </label>
      </div>
      <div class="ch-form__actions">
        <NButton data-test="channel-create-save" type="primary" @click="onCreate">保存通道</NButton>
      </div>
    </section>

    <NSpin :show="loading">
      <table class="ch-table">
        <thead>
          <tr>
            <th>名称</th><th>模型</th><th>分类</th><th>Key</th><th>权重</th>
            <th>上游并发</th><th>RPM</th><th>TPM</th>
            <th>健康分</th><th>冷却剩余</th><th>成功/失败</th>
            <th>余额</th><th>启停</th><th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in channels" :key="row.id" data-test="channel-row">
            <td>
              {{ row.name }}
              <NTag
                v-if="row.auto_disabled_reason === 'balance_low'"
                size="small"
                type="error"
                class="ch-auto-tag"
                :bordered="false"
              >
                余额不足已自动停用
              </NTag>
              <NTag
                v-if="probes[row.id]"
                size="small"
                :type="probes[row.id].ok ? 'success' : probes[row.id].reachable ? 'warning' : 'error'"
                class="ch-auto-tag"
                :bordered="false"
                data-test="channel-probe-status"
                :title="probes[row.id].message"
              >
                {{ probes[row.id].ok ? "连通" : probes[row.id].reachable ? "可达但异常" : "不可达" }}
              </NTag>
              <span v-else class="ch-probe-na" data-test="channel-probe-status">未检测</span>
            </td>
            <td>{{ row.model }}</td>
            <td>
              <NTag size="small" :type="row.tier === 'paid' ? 'warning' : 'success'" :bordered="false">
                {{ row.tier === "paid" ? "付费" : "免费" }}
              </NTag>
            </td>
            <td>
              <code v-if="row.key_configured">{{ row.key_mask }}</code>
              <NTag v-else size="small" type="warning">未配置</NTag>
            </td>
            <td>{{ row.weight }}</td>
            <td>{{ row.upstream_max_concurrency }}</td>
            <td>{{ row.upstream_max_rpm }}</td>
            <td>{{ row.upstream_max_tpm }}</td>
            <td>{{ row.health_score }}</td>
            <td>{{ row.cooldown_until ? fmtDate(row.cooldown_until) : "—" }}</td>
            <td>{{ row.success_count }} / {{ row.fail_count }}</td>
            <td class="ch-balance-cell" data-test="channel-balance">
              <template v-if="balances[row.id]?.balance != null">
                <span :class="{ 'ch-balance-low': isLowBalance(row.id) }">
                  ¥ {{ balances[row.id]?.balance }}
                </span>
              </template>
              <span v-else class="ch-balance-na">—</span>
              <NButton
                size="tiny"
                quaternary
                data-test="channel-balance-refresh"
                :loading="balanceLoading === row.id"
                title="实时刷新余额"
                @click="onRefreshBalance(row.id)"
              >
                刷新
              </NButton>
            </td>
            <td>
              <NSwitch
                :value="row.enabled"
                data-test="channel-toggle"
                @update:value="(v: boolean) => onToggle(row, v)"
              />
            </td>
            <td class="ch-ops">
              <NButton
                size="tiny"
                quaternary
                data-test="channel-probe"
                :loading="probeLoading === row.id"
                title="检测连通性（真实请求一次上游）"
                @click="onProbe(row.id)"
              >
                检测
              </NButton>
              <NButton size="tiny" data-test="channel-rotate" @click="openRotate(row.id)">
                改 Key
              </NButton>
              <NPopconfirm @positive-click="onDelete(row)">
                <template #trigger>
                  <NButton size="tiny" quaternary type="error" data-test="channel-delete">
                    删除
                  </NButton>
                </template>
                删除通道「{{ row.name }}」？其用量记录将一并删除，不可恢复。
              </NPopconfirm>
            </td>
          </tr>
          <tr v-if="channels.length === 0">
            <td colspan="14" class="ch-empty">还没有通道，点右上「加通道」。</td>
          </tr>
        </tbody>
      </table>
    </NSpin>

    <section v-if="rotatingId" class="ch-rotate" data-test="channel-rotate-panel">
      <h2 class="ch-section">改 Key</h2>
      <p class="ch-hint">保存后下一次请求即用新 Key，无需重启服务。旧 Key 立即失效。</p>
      <NInput
        v-model:value="rotateValue"
        data-test="channel-key-input"
        type="password"
        placeholder="新的 API Key"
      />
      <div class="ch-form__actions">
        <NButton @click="rotatingId = ''">取消</NButton>
        <NButton type="primary" data-test="channel-key-save" @click="onRotate">保存</NButton>
      </div>
    </section>

    <section class="ch-usage">
      <h2 class="ch-section">按天用量（只读）</h2>
      <div class="ch-usage__filter">
        <input v-model="usageDay" class="ch-date" type="date" data-test="usage-day" />
        <NButton size="small" @click="onUsageFilter">筛选</NButton>
      </div>
      <table class="ch-table">
        <thead>
          <tr>
            <th>日期</th><th>模型</th><th>成功</th><th>429</th><th>失败</th><th>排队</th>
            <th>tokens 入</th><th>tokens 出</th><th>首字 P95(ms)</th><th>平均延迟(ms)</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(u, i) in usage" :key="`${u.date}-${u.channel_id}-${i}`" data-test="usage-row">
            <td>{{ u.date ?? "—" }}</td>
            <td>{{ u.model }}</td>
            <td>{{ u.requests_ok }}</td>
            <td>{{ u.requests_429 }}</td>
            <td>{{ u.requests_fail }}</td>
            <td>{{ u.requests_queued }}</td>
            <td>{{ u.tokens_in }}</td>
            <td>{{ u.tokens_out }}</td>
            <td>{{ u.p95_first_token_ms ?? "—" }}</td>
            <td>{{ u.avg_latency_ms ?? "—" }}</td>
          </tr>
          <tr v-if="usage.length === 0">
            <td colspan="10" class="ch-empty">暂无用量数据（每小时由任务落库）。</td>
          </tr>
        </tbody>
      </table>
    </section>
  </div>
</template>

<style scoped>
.ch-view {
  padding: var(--sp-5);
  overflow-y: auto;
  height: 100%;
}

.ch-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--sp-3);
  padding-bottom: var(--sp-3);
  border-bottom: 1px solid var(--c-border);
}

.ch-title { margin: 0; font-size: var(--fs-xl); }
.ch-sub { margin: var(--sp-1) 0 0; font-size: var(--fs-sm); color: var(--c-text-muted); }
.ch-section { margin: var(--sp-5) 0 var(--sp-2); font-size: var(--fs-lg); }
.ch-hint { margin: 0 0 var(--sp-2); font-size: var(--fs-sm); color: var(--c-text-muted); }

.ch-form,
.ch-rotate {
  margin-top: var(--sp-4);
  padding: var(--sp-4);
  background: var(--c-bg-elev);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  box-shadow: var(--nm-raised);
}

.ch-form__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: var(--sp-3);
}

.ch-field { display: flex; flex-direction: column; gap: var(--sp-1); font-size: var(--fs-sm); }
.ch-field > span { color: var(--c-text-muted); }
.ch-form__actions { display: flex; gap: var(--sp-2); justify-content: flex-end; margin-top: var(--sp-3); }

.ch-table {
  width: 100%;
  margin-top: var(--sp-3);
  font-size: var(--fs-sm);
  border-collapse: collapse;
}

.ch-table th,
.ch-table td {
  padding: var(--sp-2);
  text-align: left;
  border-bottom: 1px solid var(--c-border);
  white-space: nowrap;
}

.ch-table th { color: var(--c-text-muted); font-weight: 600; }
.ch-empty { color: var(--c-text-faint); text-align: center; }
.ch-usage__filter { display: flex; gap: var(--sp-2); align-items: center; }

.ch-date {
  height: 30px;
  padding: 0 var(--sp-2);
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--c-text);
  background: var(--c-bg-elev);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-sm);
  box-shadow: var(--nm-raised);
}

.ch-balance-cell {
  display: flex;
  align-items: center;
  gap: var(--sp-1);
  white-space: nowrap;
}

.ch-balance-low {
  color: var(--c-danger);
  font-weight: 640;
}

.ch-balance-na {
  color: var(--c-text-faint);
}

.ch-auto-tag {
  margin-left: var(--sp-1);
  vertical-align: middle;
}

.ch-probe-na {
  margin-left: var(--sp-1);
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.ch-ops {
  display: flex;
  align-items: center;
  gap: var(--sp-1);
}
</style>