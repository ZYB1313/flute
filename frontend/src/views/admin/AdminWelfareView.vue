<script setup lang="ts">
/** 发福利：站长设定弹窗文案、Credits 数量、对象与截止时间，并控制发放轮次。 */
import {
  NButton,
  NDatePicker,
  NInput,
  NInputNumber,
  NPopconfirm,
  NSelect,
  NSpin,
  NSwitch,
  useMessage,
} from "naive-ui";
import { onMounted, ref } from "vue";

import { getAllConfig, putConfig } from "@/api/adminApi";
import { toApiError } from "@/api/client";

interface WelfareConfig {
  welfare_enabled: boolean;
  welfare_campaign_id: string;
  welfare_title: string;
  welfare_message: string;
  welfare_button_text: string;
  welfare_credits: number | null;
  welfare_audience: "all" | "trial" | "activated";
  welfare_expires_at: number | null;
}

const audienceOptions = [
  { label: "全部登录用户", value: "all" },
  { label: "试用期用户", value: "trial" },
  { label: "已激活用户", value: "activated" },
];

function emptyConfig(): WelfareConfig {
  return {
    welfare_enabled: false,
    welfare_campaign_id: "",
    welfare_title: "福利来啦",
    welfare_message: "感谢你的支持，点击领取专属 Credits 福利。",
    welfare_button_text: "领取福利",
    welfare_credits: 200,
    welfare_audience: "all",
    welfare_expires_at: null,
  };
}

const cfg = ref<WelfareConfig>(emptyConfig());
const loading = ref(false);
const saving = ref(false);
const errorMsg = ref<string | null>(null);
const message = useMessage();

function newCampaignId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `wf-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function applyConfig(items: { key: string; value: unknown }[]): void {
  const next = emptyConfig();
  for (const item of items) {
    switch (item.key) {
      case "welfare_enabled":
        next.welfare_enabled = Boolean(item.value);
        break;
      case "welfare_campaign_id":
      case "welfare_title":
      case "welfare_message":
      case "welfare_button_text":
        if (typeof item.value === "string") next[item.key] = item.value;
        break;
      case "welfare_credits":
        if (typeof item.value === "number") next.welfare_credits = item.value;
        break;
      case "welfare_audience":
        if (item.value === "all" || item.value === "trial" || item.value === "activated") {
          next.welfare_audience = item.value;
        }
        break;
      case "welfare_expires_at":
        if (typeof item.value === "number" && item.value > 0) next.welfare_expires_at = item.value;
        break;
    }
  }
  cfg.value = next;
}

async function refresh(): Promise<void> {
  loading.value = true;
  errorMsg.value = null;
  try {
    applyConfig((await getAllConfig()).items);
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

async function persist(): Promise<void> {
  const c = cfg.value;
  if (c.welfare_enabled && !c.welfare_campaign_id.trim()) {
    c.welfare_campaign_id = newCampaignId();
  }
  saving.value = true;
  try {
    await putConfig({
      welfare_enabled: c.welfare_enabled,
      welfare_campaign_id: c.welfare_campaign_id.trim(),
      welfare_title: c.welfare_title.trim(),
      welfare_message: c.welfare_message.trim(),
      welfare_button_text: c.welfare_button_text.trim(),
      welfare_credits: Math.max(1, Math.min(1_000_000, Math.round(c.welfare_credits ?? 200))),
      welfare_audience: c.welfare_audience,
      welfare_expires_at: c.welfare_expires_at ?? null,
    });
    message.success("已保存福利配置");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    saving.value = false;
  }
}

async function newRound(): Promise<void> {
  cfg.value.welfare_campaign_id = newCampaignId();
  cfg.value.welfare_enabled = true;
  await persist();
}

onMounted(() => {
  void refresh();
});
</script>

<template>
  <section class="awf">
    <header class="awf__head">
      <div>
        <h1 class="awf__title">发福利</h1>
        <p class="awf__subtitle">
          用户打开站点时自动弹出领取提醒；每轮每个符合条件的账号只能领取一次 Credits。
        </p>
      </div>
      <NButton size="small" secondary data-test="welfare-refresh" @click="refresh">刷新</NButton>
    </header>

    <p v-if="errorMsg" class="awf__error" role="alert">{{ errorMsg }}</p>
    <NSpin v-if="loading" />

    <template v-else>
      <section class="awf__block" data-test="welfare-group-content">
        <h2 class="awf__block-title">福利弹窗</h2>
        <div class="awf__form">
          <label class="awf__field">
            <span>打开站点弹窗</span>
            <NSwitch v-model:value="cfg.welfare_enabled" data-test="welfare-enabled" />
          </label>
          <label class="awf__field">
            <span>每份 Credits（1–1,000,000）</span>
            <NInputNumber
              v-model:value="cfg.welfare_credits"
              :min="1"
              :max="1000000"
              :step="50"
              data-test="welfare-credits"
            />
          </label>
          <label class="awf__field">
            <span>发放对象</span>
            <NSelect
              v-model:value="cfg.welfare_audience"
              :options="audienceOptions"
              data-test="welfare-audience"
            />
          </label>
          <label class="awf__field">
            <span>领取截止时间（留空＝长期有效）</span>
            <NDatePicker
              v-model:value="cfg.welfare_expires_at"
              type="datetime"
              clearable
              format="yyyy-MM-dd HH:mm"
              data-test="welfare-expires"
            />
          </label>
          <label class="awf__field">
            <span>弹窗标题</span>
            <NInput v-model:value="cfg.welfare_title" maxlength="80" data-test="welfare-title" />
          </label>
          <label class="awf__field">
            <span>按钮文字</span>
            <NInput
              v-model:value="cfg.welfare_button_text"
              maxlength="30"
              data-test="welfare-button-text"
            />
          </label>
          <label class="awf__field awf__field--wide">
            <span>福利说明</span>
            <NInput
              v-model:value="cfg.welfare_message"
              type="textarea"
              :autosize="{ minRows: 3, maxRows: 8 }"
              maxlength="1000"
              data-test="welfare-message"
            />
          </label>
        </div>
      </section>

      <section class="awf__block" data-test="welfare-group-round">
        <h2 class="awf__block-title">发放轮次</h2>
        <p class="awf__hint">
          当前编号：<code>{{ cfg.welfare_campaign_id || "尚未发布" }}</code><br />
          「保存设置」只更新文案、数量等参数，不改变已经领过的记录。点「发布新一轮」会给所有符合条件的人（包括以前领过的）再发一次；请确认 Credits 数量后再操作。
        </p>
        <div class="awf__actions">
          <NButton type="primary" :loading="saving" data-test="welfare-save" @click="persist">
            保存设置
          </NButton>
          <NPopconfirm @positive="newRound">
            <template #trigger>
              <NButton type="warning" secondary :loading="saving" data-test="welfare-new-round">
                发布新一轮
              </NButton>
            </template>
            会开启弹窗并生成新轮次，所有符合条件的用户（含已领过的）都能再领取一次。确认发布？
          </NPopconfirm>
        </div>
      </section>
    </template>
  </section>
</template>

<style scoped>
.awf {
  max-width: 980px;
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.awf__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.awf__title {
  margin: 0 0 6px;
  font-size: 24px;
}

.awf__subtitle,
.awf__hint {
  margin: 0;
  color: var(--c-text-muted);
  font-size: 13px;
  line-height: 1.7;
}

.awf__error {
  margin: 0;
  color: var(--c-danger);
}

.awf__block {
  padding: 18px 20px;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg, 14px);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}

.awf__block-title {
  margin: 0 0 14px;
  font-size: 16px;
}

.awf__form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px 18px;
}

.awf__field {
  display: flex;
  flex-direction: column;
  gap: 7px;
  font-size: 13px;
  color: var(--c-text-muted);
}

.awf__field--wide {
  grid-column: 1 / -1;
}

.awf__actions {
  display: flex;
  gap: 10px;
  margin-top: 16px;
}

@media (max-width: 720px) {
  .awf__form {
    grid-template-columns: 1fr;
  }
}
</style>
