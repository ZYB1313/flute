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
import { NButton, NInput, NInputNumber, NSpin, NSwitch, NTag, useMessage } from "naive-ui";
import { onMounted, ref } from "vue";

import {
  createMineruToken,
  deleteMineruToken,
  listMineruTokens,
  listSelfBuildJobs,
  listSelfBuildQuotas,
  patchSelfBuildQuota,
  signSelfBuildFile,
  updateMineruToken,
  type AdminJobSummary,
  type AdminQuotaRow,
  type MineruGroupRow,
  type MineruTokenRow,
} from "@/api/adminSelfBuild";
import { adminHttp } from "@/api/adminClient";
import { toApiError } from "@/api/client";

const message = useMessage();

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
    const [t, j, q] = await Promise.all([
      listMineruTokens(),
      listSelfBuildJobs(),
      listSelfBuildQuotas(),
    ]);
    tokens.value = t.tokens;
    groups.value = t.groups;
    summary.value = j;
    quotas.value = q;
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  } finally {
    loading.value = false;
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

onMounted(refresh);
</script>

<template>
  <section class="asb">
    <header class="asb__head">
      <div>
        <h1 class="asb__title">自建库</h1>
        <p class="asb__subtitle">
          MinerU 令牌与拥堵、解析任务、用户额度与用量估算
        </p>
      </div>
      <NButton size="small" secondary @click="refresh">刷新</NButton>
    </header>

    <p v-if="errorMsg" class="asb__error" role="alert">{{ errorMsg }}</p>
    <NSpin v-if="loading" />

    <template v-else>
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
        </div>

        <div v-if="adding" class="asb__form">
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
              <th>重试</th>
              <th>扣页</th>
              <th>错误</th>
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
              <td>{{ job.stage }}（{{ job.progress }}%）</td>
              <td>{{ statusLabel(job.status) }}</td>
              <td>{{ job.retry_count }}</td>
              <td>{{ job.charged_pages }}</td>
              <td class="asb__err-cell">{{ job.error_code }}</td>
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
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
}

.asb__field {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  min-width: 12rem;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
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
</style>
