<script setup lang="ts">
/**
 * PBL 运营设置：模型通道、逐项 Credits 计费、试用访问规则。
 *
 * 全部复用 `/admin/config` 的既有白名单批量写入；后端 `pbl/settings.py`
 * 与 `pbl/billing.py` 是真正的执行方，这个表单只负责把运营的选择送过去。
 */
import { onMounted, ref } from "vue";

import { getAllConfig, putConfig } from "@/api/adminApi";
import { listChannels } from "@/api/adminConsole";
import type { ChannelRow } from "@/api/adminConsoleTypes";
import { toApiError } from "@/api/client";

interface FeatureRow {
  key: string;
  label: string;
  hint: string;
  defaultPrice: number;
  student: boolean;
}

interface SettingsRow extends FeatureRow {
  price: number;
  trial_allowed: boolean;
  trial_limit: number;
}

const FEATURES: FeatureRow[] = [
  { key: "start", label: "开始 / 重做微项目", hint: "新建或重做一轮；继续未完成的会话不重复计费", defaultPrice: 0, student: true },
  { key: "predict", label: "提交预判", hint: "第一幕写下自己的答案与把握程度", defaultPrice: 0, student: true },
  { key: "thread_check", label: "检查思路", hint: "提交排序或连线并请系统判定", defaultPrice: 0, student: true },
  { key: "hint", label: "查看提示", hint: "逐步求助中的一条提示", defaultPrice: 0, student: true },
  { key: "step_check", label: "检查步骤", hint: "每一次有效提交判定（没读懂的不计费）", defaultPrice: 0, student: true },
  { key: "step_answer", label: "查看步骤答案", hint: "每一步每轮第一次展开答案；同一步重看不重复扣费", defaultPrice: 0, student: true },
  { key: "delivery", label: "提交交付", hint: "第三幕收尾的一句话说明", defaultPrice: 0, student: true },
  { key: "coach", label: "问教练", hint: "每一步的自由提问；原有的每题次数上限继续生效", defaultPrice: 0, student: true },
  { key: "retry", label: "错步回练", hint: "在复习页重做先前卡住的步骤", defaultPrice: 0, student: true },
  { key: "l4_demo", label: "相似题示范", hint: "收费前仍受原有免费示范次数约束", defaultPrice: 3, student: true },
  { key: "path_review", label: "路径结项评审", hint: "完成一条路径后的长文评审", defaultPrice: 12, student: true },
];

const loading = ref(true);
const loaded = ref(false);
const saving = ref(false);
const error = ref("");
const saved = ref("");
const enabled = ref(true);
const trialEnabled = ref(true);
/** v4.9.0 PBL 专属通道池（通道 id）：空 = 跟随默认路由。 */
const pool = ref<string[]>([]);
const channels = ref<ChannelRow[]>([]);
const rows = ref<SettingsRow[]>([]);
/** 不在当前表单里、但已经存过的价格键（例如历史 card_draft）原样保留。 */
const extraPrices = ref<Record<string, unknown>>({});

function defaultRows(): SettingsRow[] {
  return FEATURES.map((row) => ({
    ...row,
    price: row.defaultPrice,
    trial_allowed: true,
    trial_limit: -1,
  }));
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function applyConfig(items: { key: string; value: unknown }[]): void {
  const byKey = new Map(items.map((item) => [item.key, item.value]));
  enabled.value = byKey.get("pbl_enabled") !== false;
  trialEnabled.value = byKey.get("pbl_trial_enabled") !== false;
  const rawPool = byKey.get("pbl_model_pool");
  const rawChannel = byKey.get("pbl_ai_channel_id");
  const ids = Array.isArray(rawPool)
    ? rawPool.map((id) => String(id ?? "").trim()).filter(Boolean)
    : [];
  // 旧版只存一条「优先通道」：没有池子时把它当成池里唯一的一条。
  if (!ids.length && typeof rawChannel === "string" && rawChannel.trim()) ids.push(rawChannel.trim());
  pool.value = [...new Set(ids)];

  const storedPrices = asRecord(byKey.get("pbl_credit_prices"));
  const knownKeys = new Set(FEATURES.map((row) => row.key));
  extraPrices.value = Object.fromEntries(
    Object.entries(storedPrices).filter(([key]) => !knownKeys.has(key)),
  );
  const storedRules = asRecord(byKey.get("pbl_access_rules"));
  rows.value = defaultRows().map((row) => {
    const value = storedPrices[row.key];
    const raw = asRecord(storedRules[row.key]);
    return {
      ...row,
      price:
        typeof value === "number" && Number.isFinite(value) && value >= 0
          ? Math.min(10_000, Math.trunc(value))
          : row.defaultPrice,
      trial_allowed: raw.trial_allowed !== false,
      trial_limit:
        typeof raw.trial_limit === "number" && Number.isFinite(raw.trial_limit)
          ? Math.max(-1, Math.min(100_000, Math.trunc(raw.trial_limit)))
          : -1,
    };
  });
}

async function load(): Promise<void> {
  loading.value = true;
  error.value = "";
  try {
    const [config, channelList] = await Promise.all([getAllConfig(), listChannels()]);
    channels.value = channelList.items;
    applyConfig(config.items);
    loaded.value = true;
  } catch (err) {
    if (!rows.value.length) loaded.value = false;
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

function cleanPrice(value: unknown): number {
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed < 0) return 0;
  return Math.min(10_000, Math.trunc(parsed));
}

function cleanLimit(value: unknown): number {
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed < 0) return -1;
  return Math.min(100_000, Math.trunc(parsed));
}

async function save(): Promise<void> {
  if (saving.value) return;
  saving.value = true;
  error.value = "";
  saved.value = "";
  try {
    const nextPrices = Object.fromEntries(
      rows.value.map((row) => [row.key, cleanPrice(row.price)]),
    );
    const nextRules = Object.fromEntries(
      rows.value
        .filter((row) => row.student)
        .map((row) => [
          row.key,
          {
            trial_allowed: Boolean(row.trial_allowed),
            trial_limit: cleanLimit(row.trial_limit),
          },
        ]),
    );
    await putConfig({
      pbl_enabled: enabled.value,
      pbl_model_pool: [...pool.value],
      // 旧的单条通道并入池子后清空，免得清空池子时它又冒出来。
      pbl_ai_channel_id: "",
      pbl_credit_prices: { ...extraPrices.value, ...nextPrices },
      pbl_trial_enabled: trialEnabled.value,
      pbl_access_rules: nextRules,
    });
    await load();
    saved.value = "已保存。专属通道池、计费与试用权限立即生效。";
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    saving.value = false;
  }
}

onMounted(() => void load());
</script>

<template>
  <div class="pblx-panel" data-test="pbl-settings">
    <div class="pblx-panel__head">
      <div>
        <h2>模型通道、计费与试用权限</h2>
        <p>
          Credits 设为 0 表示免费；试用次数填 -1 表示不限。保存后立即影响学生端，但不会改动已有作答记录。
        </p>
      </div>
      <button type="button" class="pblx-btn pblx-btn--small" :disabled="loading" @click="load">
        重新加载
      </button>
    </div>

    <p v-if="loading" class="pblx-loading" role="status">正在读取 PBL 设置…</p>
    <template v-else>
      <p v-if="error" class="pblx-notice pblx-notice--error" role="alert" data-test="pbl-settings-error">
        {{ error }}
      </p>
      <div v-if="!loaded" class="pblx-empty">
        <strong>设置还没有加载出来</strong>
        <span>为了避免用空表单覆盖线上设置，加载成功前不显示保存按钮。</span>
        <button type="button" class="pblx-btn" @click="load">再试一次</button>
      </div>
      <template v-else>
      <p v-if="saved" class="pblx-notice pblx-notice--success" role="status" data-test="pbl-settings-saved">
        {{ saved }}
      </p>

      <section class="pblx-card" aria-labelledby="pbl-settings-route-title">
        <div class="pblx-section-title">
          <h3 id="pbl-settings-route-title">模型与入口</h3>
        </div>
        <div class="pblx-form-grid">
          <div class="pblx-field" data-test="pbl-settings-pool">
            <span class="pblx-field__label">PBL 专属通道池</span>
            <label v-for="channel in channels" :key="channel.id" class="pblx-check">
              <input
                v-model="pool"
                type="checkbox"
                :value="channel.id"
                :data-test="`pbl-settings-pool-${channel.id}`"
              />
              {{ channel.name }}（{{ channel.model }} · {{ channel.tier === "free" ? "免费" : "付费" }}{{ channel.enabled ? "" : " · 已停用" }}）
            </label>
            <span v-if="!channels.length" class="pblx-muted">还没有模型通道，请先到「模型通道」添加。</span>
            <span class="pblx-field__help">
              {{ pool.length ? `已选 ${pool.length} 条：` : "一条都不选 = 跟随默认路由。" }}选中的通道只给 PBL（课程工作室写课、判定、教练、路径评审）用，PBL 也只走这些通道，不和其他功能混用排队；长内容更稳定。建议单独建一条长输出能力强的通道放进来。
            </span>
          </div>
          <div class="pblx-field">
            <span class="pblx-field__label">入口与试用总开关</span>
            <label class="pblx-check">
              <input v-model="enabled" type="checkbox" data-test="pbl-settings-enabled" />
              开放 PBL 项目入口
            </label>
            <label class="pblx-check">
              <input v-model="trialEnabled" type="checkbox" data-test="pbl-settings-trial-enabled" />
              允许试用账号访问 PBL（关闭后仅激活账号可用）
            </label>
          </div>
        </div>
      </section>

      <section class="pblx-card" aria-labelledby="pbl-settings-rules-title">
        <div class="pblx-section-title">
          <h3 id="pbl-settings-rules-title">各步骤 Credits 与试用权限</h3>
          <span class="pblx-muted">试用次数按账号在整个试用期内累计</span>
        </div>
        <div class="pblx-settings-table-wrap">
          <table class="pblx-settings-table">
            <thead>
              <tr>
                <th scope="col">功能 / 步骤</th>
                <th scope="col">Credits / 次</th>
                <th scope="col">试用可用</th>
                <th scope="col">试用可用次数</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in rows" :key="row.key">
                <th scope="row">
                  <strong>{{ row.label }}</strong>
                  <span>{{ row.hint }}</span>
                </th>
                <td>
                  <input
                    v-model.number="row.price"
                    class="pblx-input pblx-settings-number"
                    type="number"
                    min="0"
                    max="10000"
                    step="1"
                    :aria-label="`${row.label} Credits`"
                    :data-test="`pbl-settings-price-${row.key}`"
                  />
                </td>
                <template v-if="row.student">
                  <td>
                    <label class="pblx-check">
                      <input
                        v-model="row.trial_allowed"
                        type="checkbox"
                        :aria-label="`试用可使用${row.label}`"
                        :data-test="`pbl-settings-allowed-${row.key}`"
                      />
                      <span>{{ row.trial_allowed ? "允许" : "禁用" }}</span>
                    </label>
                  </td>
                  <td>
                    <input
                      v-model.number="row.trial_limit"
                      class="pblx-input pblx-settings-number"
                      type="number"
                      min="-1"
                      max="100000"
                      step="1"
                      :aria-label="`${row.label} 试用可用次数`"
                      :data-test="`pbl-settings-limit-${row.key}`"
                    />
                    <span class="pblx-field__help">-1 为不限</span>
                  </td>
                </template>
                <template v-else>
                  <td colspan="2" class="pblx-muted">仅管理员使用，不参与试用权限</td>
                </template>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <div class="pblx-actions">
        <button
          type="button"
          class="pblx-btn pblx-btn--primary"
          :disabled="saving"
          data-test="pbl-settings-save"
          @click="save"
        >
          {{ saving ? "正在保存…" : "保存 PBL 设置" }}
        </button>
        <span class="pblx-hint">
          保存会写入 pbl_enabled、pbl_model_pool、pbl_credit_prices、pbl_trial_enabled、pbl_access_rules。
        </span>
      </div>
      </template>
    </template>
  </div>
</template>
