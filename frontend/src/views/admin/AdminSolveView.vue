<script setup lang="ts">
/**
 * 大题陪写控制台：陪写 AI 通道 / 模型池 / 超时与反馈 / APK 镜像。
 *
 * 范式与 AdminSelfBuildView 相同：挂载时 getAllConfig + listChannels 并行拉取，
 * 表单只提交本页的 solve_* / apk_* 子集，保存走 PUT /admin/config 批量写。
 * 本页没有 secret 键，所以不需要「掩码原样回传＝保持不变」的语义。
 *
 * 关键语义（与后端约定一致，文案里向运营讲清楚）：
 * - 通道留空＝跟随默认路由（成本感知分配），不是「禁用陪写」。
 * - 模型池留空＝单通道；池内模型密钥恒用主通道 Key，池条目只配 model+weight。
 * - apk_current_version 只读：版本号由镜像流程写，运营不能手改；
 *   「立即检查更新」调 POST /admin/solve/apk-check（端点由另一条工作线落地，
 *   未上线时如实报错，不假装成功）。
 */
import { NButton, NInput, NInputNumber, NSelect, NSpin, NSwitch, useMessage } from "naive-ui";
import { computed, onMounted, ref } from "vue";

import { getAllConfig, putConfig } from "@/api/adminApi";
import { checkSolveApkUpdate, listChannels } from "@/api/adminConsole";
import type { ChannelRow } from "@/api/adminConsoleTypes";
import { toApiError } from "@/api/client";

const message = useMessage();

interface SolveConfig {
  /** 空串＝跟随默认路由。 */
  solve_ai_channel_id: string;
  /** JSON 文本：list[{model, weight}]；空＝单通道。 */
  solve_model_pool_json: string;
  solve_gen_timeout_seconds: number | null;
  solve_hint_timeout_seconds: number | null;
  solve_feedback_enabled: boolean;
  solve_system_prompt: string;
  apk_mirror_enabled: boolean;
  apk_github_repo: string;
}

function emptyConfig(): SolveConfig {
  return {
    solve_ai_channel_id: "",
    solve_model_pool_json: "",
    solve_gen_timeout_seconds: 90,
    solve_hint_timeout_seconds: 30,
    solve_feedback_enabled: true,
    solve_system_prompt: "",
    apk_mirror_enabled: false,
    apk_github_repo: "",
  };
}

const cfg = ref<SolveConfig>(emptyConfig());
/** 只读展示：镜像当前固定的 APK 版本（由镜像流程写入，不在本页提交）。 */
const apkCurrentVersion = ref("");
const channels = ref<ChannelRow[]>([]);
const loading = ref(false);
const saving = ref(false);
const checking = ref(false);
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

/** 把 JSON 值转成可编辑文本；空数组显示为空（＝单通道）。 */
function poolToText(value: unknown): string {
  if (Array.isArray(value) && value.length > 0) return JSON.stringify(value, null, 2);
  return "";
}

function applyConfig(items: { key: string; value: unknown }[]): void {
  const next = emptyConfig();
  for (const item of items) {
    switch (item.key) {
      case "solve_ai_channel_id":
      case "solve_system_prompt":
      case "apk_github_repo":
        if (typeof item.value === "string") next[item.key] = item.value;
        break;
      case "solve_model_pool":
        next.solve_model_pool_json = poolToText(item.value);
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
      case "apk_mirror_enabled":
        next.apk_mirror_enabled = Boolean(item.value);
        break;
      case "apk_current_version":
        if (typeof item.value === "string") apkCurrentVersion.value = item.value;
        break;
    }
  }
  cfg.value = next;
}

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
}

/** 校验并解析模型池 JSON；非法时返回 null（调用方阻止保存）。 */
function parsePool(): { model: string; weight: number }[] | null {
  const raw = cfg.value.solve_model_pool_json.trim();
  if (!raw) return [];
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    message.warning("模型池不是合法 JSON，请检查格式");
    return null;
  }
  if (!Array.isArray(parsed)) {
    message.warning("模型池必须是数组：[{\"model\": \"...\", \"weight\": 1}]");
    return null;
  }
  const rows: { model: string; weight: number }[] = [];
  for (const entry of parsed) {
    if (typeof entry !== "object" || entry === null) {
      message.warning("模型池每条必须是对象：{\"model\": \"...\", \"weight\": 1}");
      return null;
    }
    const model = (entry as { model?: unknown }).model;
    const weight = (entry as { weight?: unknown }).weight;
    if (typeof model !== "string" || !model.trim()) {
      message.warning("模型池每条必须含非空 model 字段");
      return null;
    }
    rows.push({
      model: model.trim(),
      weight: typeof weight === "number" && weight >= 1 ? Math.round(weight) : 1,
    });
  }
  return rows;
}

async function save(): Promise<void> {
  const pool = parsePool();
  if (pool === null) return;
  const c = cfg.value;
  saving.value = true;
  try {
    await putConfig({
      // NSelect clearable 清空时回传 null：兜底为空串＝跟随默认路由。
      solve_ai_channel_id: (c.solve_ai_channel_id ?? "").trim(),
      solve_model_pool: pool,
      solve_gen_timeout_seconds: Math.max(30, Math.min(180, c.solve_gen_timeout_seconds ?? 90)),
      solve_hint_timeout_seconds: Math.max(10, Math.min(60, c.solve_hint_timeout_seconds ?? 30)),
      solve_feedback_enabled: c.solve_feedback_enabled,
      solve_system_prompt: c.solve_system_prompt,
      apk_mirror_enabled: c.apk_mirror_enabled,
      apk_github_repo: c.apk_github_repo.trim(),
    });
    message.success("已保存大题陪写配置");
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    saving.value = false;
  }
}

/** 立即检查 APK 上游更新。端点未上线时如实报错。 */
async function checkApkUpdate(): Promise<void> {
  checking.value = true;
  try {
    const res = await checkSolveApkUpdate();
    if (typeof res.current_version === "string" && res.current_version) {
      apkCurrentVersion.value = res.current_version;
    }
    message.success(
      res.message ??
        (res.update_available
          ? `发现新版本 ${res.latest_version ?? ""}，镜像流程将自动跟进`
          : "已是最新版本"),
    );
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    checking.value = false;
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
          陪写 AI 通道与模型池、生成/提示超时、讲后反馈开关、系统提示词、APK 镜像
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

      <!-- 模型池 -->
      <section class="asv__block" data-test="solve-group-pool">
        <h2 class="asv__block-title">模型池（可选）</h2>
        <p class="asv__hint">
          JSON 数组，每条 {"model": "模型名", "weight": 权重}。留空＝单通道（只走上方通道）；
          池内模型的密钥<strong>恒用主通道 Key</strong>，不需要也不能在池里配 Key。
        </p>
        <div class="asv__form">
          <label class="asv__field asv__field--wide">
            <span>模型池 JSON</span>
            <NInput
              v-model:value="cfg.solve_model_pool_json"
              type="textarea"
              :autosize="{ minRows: 3, maxRows: 12 }"
              placeholder='[{"model": "qwen3.8-flash", "weight": 2}]'
              data-test="solve-pool-json"
            />
          </label>
        </div>
      </section>

      <!-- APK 镜像 -->
      <section class="asv__block" data-test="solve-group-apk">
        <h2 class="asv__block-title">APK 镜像</h2>
        <p class="asv__hint">
          开启后从指定 GitHub 仓库镜像安卓安装包，供站内下载；版本号由镜像流程写入，
          此处只读。「立即检查更新」触发一次上游版本核对（接口未上线时会如实报错）。
        </p>
        <div class="asv__form">
          <label class="asv__field">
            <span>启用 APK 镜像</span>
            <NSwitch v-model:value="cfg.apk_mirror_enabled" data-test="apk-enabled" />
          </label>
          <label class="asv__field asv__field--wide">
            <span>GitHub 仓库（owner/repo）</span>
            <NInput
              v-model:value="cfg.apk_github_repo"
              placeholder="例如 HKUDS/DeepTutor"
              data-test="apk-repo"
            />
          </label>
          <div class="asv__field">
            <span>当前镜像版本（只读）</span>
            <span class="asv__readonly" data-test="apk-version">
              {{ apkCurrentVersion || "尚未镜像" }}
            </span>
          </div>
          <NButton
            size="small"
            secondary
            :loading="checking"
            data-test="apk-check"
            @click="checkApkUpdate"
          >
            立即检查更新
          </NButton>
        </div>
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
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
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

.asv__readonly {
  padding: var(--sp-2) var(--sp-3);
  border: 1px dashed var(--c-border);
  border-radius: var(--r-sm);
  color: var(--c-text);
  font-size: var(--fs-sm);
}

.asv__save {
  display: flex;
  justify-content: flex-start;
}
</style>
