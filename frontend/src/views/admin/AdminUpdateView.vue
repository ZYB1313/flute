<script setup lang="ts">
/**
 * v4.0.1 后台「系统更新」：一键把网站更新到 GitHub 最新版本。
 *
 * 给零基础运营用，所以每一处都回答三个问题：现在在做什么、网站现在正常吗、
 * 我该点哪个按钮。真正执行的是服务器上的 flute-updater 执行器，本页只提交申请、
 * 每 2 秒读一次进度。切换版本的十几秒里本页自己的接口也会暂时不可用，
 * 这时安静等待、不弹错误，恢复后自动接上。
 */
import { NButton, NInput, NModal, NSpin, NTag, useMessage } from "naive-ui";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

import {
  checkForUpdates,
  cleanupBuildCache,
  getUpdateLog,
  getUpdateOverview,
  startRollback,
  startUpdate,
  type JobState,
  type StepStatus,
  type UpdateAction,
  type UpdateOverview,
} from "@/api/adminUpdates";
import { toApiError } from "@/api/client";

const message = useMessage();
const view = ref<UpdateOverview | null>(null);
const loading = ref(true);
/** 接口暂时连不上（多半是正在切换版本）。 */
const unreachable = ref(false);
const submitting = ref(false);

const executor = computed(() => view.value?.executor);
const status = computed(() => view.value?.status ?? null);
const check = computed(() => view.value?.check ?? null);
const running = computed(() => status.value?.state === "running" || (view.value?.pending.length ?? 0) > 0);
const canAct = computed(() => !!executor.value?.online && !running.value && !submitting.value);
const behind = computed(() => check.value?.behind ?? 0);

const ACTION_TITLES: Record<UpdateAction, string> = {
  check: "检查更新",
  update: "一键更新",
  rollback: "退回上一版本",
  cleanup: "清理构建缓存",
};

const STATE_TEXT: Record<JobState, { text: string; type: "info" | "success" | "error" | "warning" | "default" }> = {
  running: { text: "进行中", type: "info" },
  done: { text: "已完成", type: "success" },
  noop: { text: "已是最新", type: "success" },
  failed: { text: "未成功", type: "error" },
  rolled_back: { text: "已自动退回旧版本", type: "warning" },
};

// ------------------------------------------------------------------ 轮询

let timer: number | undefined;

async function refresh(): Promise<void> {
  try {
    view.value = await getUpdateOverview();
    unreachable.value = false;
  } catch (err) {
    const e = toApiError(err);
    // 503（升级中）或网络断开：网站正在切换版本，安静等待。
    if (!e.httpStatus || e.httpStatus === 503 || e.httpStatus === 502) unreachable.value = true;
    else if (!view.value) message.error(e.message);
  } finally {
    loading.value = false;
    schedule();
  }
}

function schedule(): void {
  window.clearTimeout(timer);
  const fast = running.value || unreachable.value || submitting.value;
  timer = window.setTimeout(refresh, fast ? 2000 : 15000);
}

onMounted(refresh);
onBeforeUnmount(() => window.clearTimeout(timer));

// 任务结束时提示一次结论；更新成功后提醒刷新以加载新版后台。
const justFinished = ref(false);
watch(
  () => status.value?.state,
  (now, before) => {
    if (before === "running" && now && now !== "running") {
      justFinished.value = status.value?.action === "update" || status.value?.action === "rollback";
      const text = status.value?.conclusion || "任务结束";
      if (now === "done" || now === "noop") message.success(text, { duration: 6000 });
      else message.warning(text, { duration: 8000 });
    }
  },
);

// ------------------------------------------------------------------ 动作

async function submit(action: UpdateAction, confirm?: { password?: string; code?: string }): Promise<boolean> {
  submitting.value = true;
  try {
    if (action === "check") await checkForUpdates();
    else if (action === "cleanup") await cleanupBuildCache();
    else if (action === "update") await startUpdate(confirm ?? {});
    else await startRollback(confirm ?? {});
    justFinished.value = false;
    message.success(`已提交「${ACTION_TITLES[action]}」，进度见下方`);
    await refresh();
    return true;
  } catch (err) {
    message.error(toApiError(err).message, { duration: 6000 });
    return false;
  } finally {
    submitting.value = false;
  }
}

// 二次确认弹窗（一键更新 / 退回）
const confirmFor = ref<"update" | "rollback" | null>(null);
const secret = ref("");
const confirmLabel = computed(() => (view.value?.confirm_with === "code" ? "两步验证动态码" : "管理员登录密码"));

function openConfirm(action: "update" | "rollback"): void {
  secret.value = "";
  confirmFor.value = action;
}

async function doConfirm(): Promise<void> {
  if (!confirmFor.value || !secret.value.trim()) return;
  const body = view.value?.confirm_with === "code" ? { code: secret.value.trim() } : { password: secret.value };
  if (await submit(confirmFor.value, body)) confirmFor.value = null;
}

function retry(): void {
  const action = status.value?.action;
  if (!action) return;
  if (action === "update" || action === "rollback") openConfirm(action);
  else void submit(action);
}

// ------------------------------------------------------------------ 日志

const logOpen = ref(false);
const logText = ref("");
const logLoading = ref(false);

async function openLog(jobId?: string): Promise<void> {
  const id = jobId ?? status.value?.id;
  if (!id) return;
  logOpen.value = true;
  logLoading.value = true;
  try {
    logText.value = (await getUpdateLog(id)).text || "（这次任务没有留下日志）";
  } catch (err) {
    logText.value = `读取日志失败：${toApiError(err).message}`;
  } finally {
    logLoading.value = false;
  }
}

async function copyError(): Promise<void> {
  const s = status.value;
  if (!s?.error) return;
  const text = [
    `【Flute 一键更新报错】任务 ${s.id}（${ACTION_TITLES[s.action]}）`,
    `问题：${s.error.title}（${s.error.code}，步骤 ${s.error.step}）`,
    `版本：${s.from_sha?.slice(0, 7) ?? "?"} → ${s.to_sha?.slice(0, 7) ?? "?"}`,
    "日志末尾：",
    s.error.detail,
  ].join("\n");
  try {
    await navigator.clipboard.writeText(text);
    message.success("已复制，可以直接发给开发者");
  } catch {
    message.warning("浏览器不允许复制，请点「查看完整日志」手动复制");
  }
}

// ------------------------------------------------------------------ 展示

const STEP_ICON: Record<StepStatus, string> = {
  pending: "○",
  running: "",
  done: "✓",
  failed: "✕",
  skipped: "–",
};

function when(iso?: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString("zh-CN", { hour12: false });
}

function duration(a?: string | null, b?: string | null): string {
  if (!a || !b) return "";
  const s = Math.max(0, Math.round((new Date(b).getTime() - new Date(a).getTime()) / 1000));
  return s < 60 ? `${s} 秒` : `${Math.floor(s / 60)} 分 ${s % 60} 秒`;
}

const doneCount = computed(() => status.value?.steps.filter((s) => s.status === "done" || s.status === "skipped").length ?? 0);
const progress = computed(() => {
  const total = status.value?.steps.length ?? 0;
  return total ? Math.round((doneCount.value / total) * 100) : 0;
});

const showCommits = ref(false);
const shownCommits = computed(() => (showCommits.value ? check.value?.commits ?? [] : (check.value?.commits ?? []).slice(0, 5)));

function reload(): void {
  window.location.reload();
}
</script>

<template>
  <div class="upd">
    <n-spin :show="loading" class="upd__spin">
      <!-- 切换版本期间：本页接口暂时不可用，安静等待 -->
      <div v-if="unreachable" class="upd__banner upd__banner--info" role="status">
        <span class="upd__pulse" aria-hidden="true" />
        网站正在切换到新版本，后台会暂时连不上（通常不超过一分钟）。不用做任何操作，本页会自动恢复。
      </div>

      <div v-if="view?.pending.length && !unreachable" class="upd__banner upd__banner--info" role="status">
        <span class="upd__pulse" aria-hidden="true" />
        已提交申请，服务器上的执行器几秒内会开始执行，进度会显示在下方。
      </div>

      <div v-if="justFinished && status && (status.state === 'done' || status.state === 'rolled_back')" class="upd__banner upd__banner--ok">
        网站已切换完成。点右边按钮刷新本页，加载最新版后台。
        <n-button size="small" type="primary" @click="reload">刷新本页</n-button>
      </div>

      <!-- ① 执行器未安装 / 离线 -->
      <section v-if="executor && !executor.online" class="upd__card upd__card--warn">
        <h2 class="upd__title">{{ executor.installed ? "一键更新执行器没有响应" : "服务器上还没有安装一键更新执行器" }}</h2>
        <p class="upd__muted">
          一键更新需要服务器上的一个小程序配合。它不在线时，本页只能看、不能操作；网站本身不受影响。
        </p>
        <ol class="upd__guide">
          <li>用 SSH 登录服务器，进入网站目录：<code>cd /opt/mywebsite</code></li>
          <li v-if="!executor.installed">执行安装（只需一次）：<code>sudo bash scripts/install_updater.sh</code></li>
          <li v-else>查看执行器状态：<code>sudo bash scripts/install_updater.sh --status</code>；如已停止，重新执行一次安装命令即可。</li>
          <li>回到本页，几秒后这里会变成「在线」。</li>
        </ol>
      </section>

      <div class="upd__grid">
        <!-- ② 当前版本 -->
        <section class="upd__card">
          <div class="upd__card-head">
            <h2 class="upd__title">当前线上版本</h2>
            <n-tag v-if="executor" size="small" round :type="executor.online ? 'success' : 'warning'" :bordered="false">
              执行器{{ executor.online ? "在线" : executor.installed ? "离线" : "未安装" }}
            </n-tag>
          </div>
          <template v-if="view?.version || check?.current">
            <p class="upd__sha">{{ (view?.version ?? check?.current)?.short }}</p>
            <p class="upd__subject">{{ view?.version?.subject ?? check?.current?.subject }}</p>
            <p v-if="view?.version?.deployed_at" class="upd__muted">上线于 {{ when(view.version.deployed_at) }}</p>
          </template>
          <p v-else class="upd__muted">还没有通过一键更新上线过。点「检查更新」可以看到当前版本。</p>
        </section>

        <!-- ③ GitHub 新版本 -->
        <section class="upd__card">
          <div class="upd__card-head">
            <h2 class="upd__title">GitHub 上的新版本</h2>
            <n-button size="small" :disabled="!canAct" :loading="submitting && !confirmFor" @click="submit('check')">
              检查更新
            </n-button>
          </div>
          <p v-if="!check" class="upd__muted">点「检查更新」，看看有没有新版本。检查不会改动网站。</p>
          <template v-else>
            <p v-if="check.error" class="upd__error-text">{{ check.error }}</p>
            <template v-else>
              <p v-if="behind === 0" class="upd__big upd__big--ok">已经是最新版本</p>
              <p v-else class="upd__big">有 <strong>{{ behind }}</strong> 个新提交可以更新</p>
              <p class="upd__muted">检查于 {{ when(check.checked_at) }}</p>
              <ul v-if="behind > 0" class="upd__facts">
                <li>最新：<code>{{ check.latest?.short }}</code> {{ check.latest?.subject }}</li>
                <li>数据库结构变化：{{ check.migrations?.length ? `${check.migrations.length} 处（只新增，不删数据）` : "无" }}</li>
              </ul>
              <div v-for="n in check.notices ?? []" :key="n" class="upd__notice">⚠ {{ n }}</div>
            </template>
          </template>
          <div class="upd__actions">
            <n-button type="primary" :disabled="!canAct || behind === 0 || !!check?.error" @click="openConfirm('update')">
              一键更新
            </n-button>
            <span class="upd__muted upd__actions-hint">全程约 15–30 分钟，其中网站只停 15–40 秒</span>
          </div>
        </section>
      </div>

      <!-- ④ 更新日志 -->
      <section v-if="behind > 0 && check?.commits?.length" class="upd__card">
        <h2 class="upd__title">这次会更新的内容</h2>
        <ol class="upd__commits kb-stagger">
          <li v-for="c in shownCommits" :key="c.sha">
            <code>{{ c.short }}</code>
            <span class="upd__commit-subject">{{ c.subject }}</span>
            <span class="upd__muted">{{ when(c.date) }}</span>
          </li>
        </ol>
        <n-button v-if="(check.commits?.length ?? 0) > 5" text size="small" @click="showCommits = !showCommits">
          {{ showCommits ? "收起" : `展开全部 ${check.commits?.length} 条` }}
        </n-button>
      </section>

      <!-- ⑤ 当前 / 最近一次任务的详细进度 -->
      <section v-if="status" class="upd__card" :class="{ 'upd__card--live': status.state === 'running' }">
        <div class="upd__card-head">
          <h2 class="upd__title">
            {{ ACTION_TITLES[status.action] }}
            <n-tag size="small" round :bordered="false" :type="STATE_TEXT[status.state].type">
              {{ STATE_TEXT[status.state].text }}
            </n-tag>
          </h2>
          <n-button text size="small" @click="openLog()">查看完整日志</n-button>
        </div>
        <p class="upd__muted">
          由 {{ status.requested_by }} 于 {{ when(status.started_at) }} 发起
          <template v-if="status.from_sha && status.to_sha">
            · <code>{{ status.from_sha.slice(0, 7) }}</code> → <code>{{ status.to_sha.slice(0, 7) }}</code>
          </template>
          <template v-if="status.finished_at"> · 用时 {{ duration(status.started_at, status.finished_at) }}</template>
        </p>

        <div v-if="status.steps.length > 1" class="upd__bar" role="progressbar" :aria-valuenow="progress" aria-valuemin="0" aria-valuemax="100">
          <span :style="{ width: `${progress}%` }" />
        </div>

        <ol class="upd__steps">
          <li v-for="(s, i) in status.steps" :key="s.key" class="upd__step" :class="`is-${s.status}`">
            <span class="upd__step-icon" aria-hidden="true">
              <span v-if="s.status === 'running'" class="upd__spinner" />
              <template v-else>{{ STEP_ICON[s.status] }}</template>
            </span>
            <div class="upd__step-body">
              <div class="upd__step-line">
                <strong>{{ i + 1 }}. {{ s.label }}</strong>
                <span v-if="s.status === 'done' || s.status === 'failed'" class="upd__muted">{{ duration(s.started_at, s.finished_at) }}</span>
                <span v-if="s.status === 'skipped'" class="upd__muted">跳过</span>
              </div>
              <p class="upd__step-hint">{{ s.hint }}</p>
              <p v-if="s.note" class="upd__step-note">{{ s.note }}</p>
            </div>
          </li>
        </ol>

        <!-- 出错：发生了什么 / 网站现在正常吗 / 该点什么 -->
        <div v-if="status.error && status.state !== 'running' && !view?.pending.length" class="upd__fail" role="alert">
          <h3>{{ status.error.title }}</h3>
          <p class="upd__site" :class="status.error.site_ok ? 'is-ok' : 'is-bad'">
            {{ status.error.site_ok ? "● 网站目前正常运行，数据完好" : "● 网站可能受到影响，请尽快联系技术人员" }}
          </p>
          <p>{{ status.error.advice }}</p>
          <div class="upd__actions">
            <n-button v-if="status.error.retryable" type="primary" :disabled="!canAct" @click="retry">重试</n-button>
            <n-button v-if="status.error.code === 'disk'" :disabled="!canAct" @click="submit('cleanup')">清理构建缓存</n-button>
            <n-button secondary @click="copyError">复制错误信息（发给开发者）</n-button>
            <n-button text @click="openLog()">查看完整日志</n-button>
          </div>
        </div>
        <p v-else-if="status.conclusion && status.state !== 'running'" class="upd__conclusion">{{ status.conclusion }}</p>

        <details v-if="status.recent_log.length" class="upd__log" :open="status.state === 'running'">
          <summary>实时记录（最近 {{ status.recent_log.length }} 条）</summary>
          <pre>{{ status.recent_log.slice().reverse().join("\n") }}</pre>
        </details>
      </section>

      <!-- ⑥ 其他操作 -->
      <section class="upd__card upd__card--quiet">
        <h2 class="upd__title">其他操作</h2>
        <div class="upd__more">
          <div>
            <strong>退回上一版本</strong>
            <p class="upd__muted">新版本有问题时用。只换回程序，不回退数据：期间用户写入的内容都会保留。</p>
          </div>
          <n-button :disabled="!canAct" @click="openConfirm('rollback')">退回上一版本</n-button>
        </div>
        <div class="upd__more">
          <div>
            <strong>清理构建缓存</strong>
            <p class="upd__muted">磁盘不够时用。只删编译留下的临时文件，不涉及任何网站数据。</p>
          </div>
          <n-button :disabled="!canAct" @click="submit('cleanup')">清理</n-button>
        </div>
      </section>

      <!-- ⑦ 历史 -->
      <section v-if="view?.history.length" class="upd__card upd__card--quiet">
        <h2 class="upd__title">最近记录</h2>
        <table class="upd__table">
          <thead>
            <tr><th>时间</th><th>操作</th><th>结果</th><th>说明</th><th /></tr>
          </thead>
          <tbody>
            <tr v-for="h in view.history" :key="h.id">
              <td>{{ when(h.started_at) }}</td>
              <td>{{ ACTION_TITLES[h.action] }}</td>
              <td><n-tag size="tiny" :bordered="false" :type="STATE_TEXT[h.state]?.type ?? 'default'">{{ STATE_TEXT[h.state]?.text ?? h.state }}</n-tag></td>
              <td class="upd__muted">{{ h.error || h.conclusion }}</td>
              <td><n-button text size="tiny" @click="openLog(h.id)">日志</n-button></td>
            </tr>
          </tbody>
        </table>
      </section>
    </n-spin>

    <!-- 二次确认 -->
    <n-modal
      :show="confirmFor !== null"
      preset="card"
      :title="confirmFor === 'update' ? '确认一键更新' : '确认退回上一版本'"
      style="max-width: 480px"
      :mask-closable="!submitting"
      @update:show="(v: boolean) => { if (!v) confirmFor = null; }"
    >
      <ul class="upd__confirm-list">
        <template v-if="confirmFor === 'update'">
          <li>先自动备份数据库、附件和配置，备份验证可读后才继续。</li>
          <li>构建新版本约 10–25 分钟，这期间网站照常使用。</li>
          <li>切换时网站会显示“升级中”约 15–40 秒，然后自动恢复。</li>
          <li>任何一步出问题都会停下或自动退回旧版本，数据不会丢。</li>
        </template>
        <template v-else>
          <li>把网站程序换回上一次成功上线的版本。</li>
          <li>不回退数据库：期间用户写入的内容都会保留。</li>
          <li>切换时网站会显示“升级中”约 15–40 秒。</li>
        </template>
      </ul>
      <label class="upd__confirm-label">
        请输入{{ confirmLabel }}确认
        <n-input
          v-model:value="secret"
          :type="view?.confirm_with === 'code' ? 'text' : 'password'"
          :placeholder="view?.confirm_with === 'code' ? '验证器 App 上的 6 位数字' : '登录后台用的密码'"
          :input-props="{ autocomplete: view?.confirm_with === 'code' ? 'one-time-code' : 'current-password' }"
          @keyup.enter="doConfirm"
        />
      </label>
      <template #footer>
        <div class="upd__confirm-foot">
          <n-button :disabled="submitting" @click="confirmFor = null">取消</n-button>
          <n-button type="primary" :loading="submitting" :disabled="!secret.trim()" @click="doConfirm">
            {{ confirmFor === "update" ? "开始更新" : "开始退回" }}
          </n-button>
        </div>
      </template>
    </n-modal>

    <!-- 完整日志 -->
    <n-modal v-model:show="logOpen" preset="card" title="完整日志" style="max-width: 860px">
      <n-spin :show="logLoading">
        <pre class="upd__full-log">{{ logText }}</pre>
      </n-spin>
    </n-modal>
  </div>
</template>

<style scoped>
.upd {
  max-width: 980px;
}

.upd__spin {
  display: block;
}

.upd__spin :deep(.n-spin-content) {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.upd__grid {
  display: grid;
  grid-template-columns: minmax(0, 0.85fr) minmax(0, 1.15fr);
  gap: var(--sp-4);
}

.upd__card {
  padding: var(--sp-4) var(--sp-5);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  animation: kb-rise-in 320ms var(--ease-out-soft) both;
  box-shadow: var(--nm-raised);
}

.upd__card--warn {
  border-color: color-mix(in srgb, var(--c-warning) 50%, var(--c-border));
  background: color-mix(in srgb, var(--c-warning) 7%, var(--c-bg-elev));
}

.upd__card--live {
  border-color: color-mix(in srgb, var(--c-accent) 45%, var(--c-border));
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--c-accent) 10%, transparent);
}

.upd__card--quiet {
  background: transparent;
}

.upd__card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  margin-bottom: var(--sp-2);
}

.upd__title {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-lg);
  font-weight: 650;
}

.upd__card-head .upd__title {
  margin: 0;
}

.upd__muted {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.6;
}

.upd__sha {
  margin: var(--sp-2) 0 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 26px;
  font-weight: 650;
  letter-spacing: 0.02em;
}

.upd__subject {
  margin: var(--sp-1) 0;
  line-height: 1.5;
}

.upd__big {
  margin: var(--sp-2) 0 var(--sp-1);
  font-size: var(--fs-xl);
}

.upd__big strong {
  color: var(--c-accent);
}

.upd__big--ok {
  color: var(--c-success);
}

.upd__facts {
  margin: var(--sp-3) 0 0;
  padding-left: 1.2em;
  line-height: 1.8;
}

.upd__notice {
  margin-top: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--c-warning) 10%, transparent);
  color: var(--c-warning);
  font-size: var(--fs-sm);
}

.upd__error-text {
  margin: var(--sp-2) 0;
  color: var(--c-danger);
}

.upd__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  margin-top: var(--sp-4);
}

.upd__actions-hint {
  font-size: var(--fs-xs);
}

code {
  padding: 1px 5px;
  border-radius: var(--r-sm);
  background: var(--c-bg-sunken);
  font-size: 0.9em;
  box-shadow: var(--nm-inset-sm);
}

.upd__guide {
  margin: var(--sp-3) 0 0;
  padding-left: 1.3em;
  line-height: 2;
}

.upd__commits {
  margin: 0 0 var(--sp-2);
  padding: 0;
  list-style: none;
}

.upd__commits li {
  display: flex;
  align-items: baseline;
  gap: var(--sp-3);
  padding: 7px 0;
  border-bottom: 1px dashed var(--c-border);
}

.upd__commit-subject {
  flex: 1;
  min-width: 0;
}

/* ---- 进度 ---- */
.upd__bar {
  height: 6px;
  margin: var(--sp-3) 0 var(--sp-4);
  border-radius: 3px;
  background: var(--c-bg-sunken);
  overflow: hidden;
  box-shadow: var(--nm-inset-sm);
}

.upd__bar span {
  display: block;
  height: 100%;
  border-radius: 3px;
  background: linear-gradient(90deg, var(--c-accent), color-mix(in srgb, var(--c-accent) 60%, var(--c-success)));
  transition: width 600ms var(--ease-out-soft);
}

.upd__steps {
  margin: 0;
  padding: 0;
  list-style: none;
}

.upd__step {
  position: relative;
  display: flex;
  gap: var(--sp-3);
  padding-bottom: var(--sp-3);
}

/* 步骤之间的竖线 */
.upd__step:not(:last-child)::before {
  content: "";
  position: absolute;
  left: 11px;
  top: 26px;
  bottom: 2px;
  width: 2px;
  background: var(--c-border);
}

.upd__step.is-done:not(:last-child)::before {
  background: color-mix(in srgb, var(--c-success) 45%, var(--c-border));
}

.upd__step-icon {
  flex: none;
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border: 2px solid var(--c-border-strong);
  border-radius: 50%;
  background: var(--c-bg-elev);
  color: var(--c-text-faint);
  font-size: 12px;
  font-weight: 700;
  transition:
    border-color 240ms ease,
    background-color 240ms ease,
    color 240ms ease;
}

.is-done .upd__step-icon {
  border-color: var(--c-success);
  background: var(--c-success);
  color: var(--c-text-inverse);
  animation: upd-pop 320ms var(--ease-out-soft);
}

.is-failed .upd__step-icon {
  border-color: var(--c-danger);
  background: var(--c-danger);
  color: var(--c-text-inverse);
}

.is-running .upd__step-icon {
  border-color: var(--c-accent);
}

.is-skipped .upd__step-icon,
.is-skipped .upd__step-body {
  opacity: 0.55;
}

.upd__spinner {
  width: 12px;
  height: 12px;
  border: 2px solid color-mix(in srgb, var(--c-accent) 30%, transparent);
  border-top-color: var(--c-accent);
  border-radius: 50%;
  animation: upd-spin 0.8s linear infinite;
}

.upd__step-body {
  flex: 1;
  min-width: 0;
}

.upd__step-line {
  display: flex;
  align-items: baseline;
  gap: var(--sp-2);
}

.is-pending .upd__step-line strong {
  color: var(--c-text-muted);
  font-weight: 550;
}

.is-running .upd__step-line strong {
  color: var(--c-accent);
}

.upd__step-hint {
  margin: 2px 0 0;
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
  line-height: 1.6;
}

.upd__step-note {
  margin: 4px 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.is-failed .upd__step-note {
  color: var(--c-danger);
}

.upd__fail {
  margin-top: var(--sp-3);
  padding: var(--sp-4);
  border: 1px solid color-mix(in srgb, var(--c-danger) 35%, var(--c-border));
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--c-danger) 6%, transparent);
}

.upd__fail h3 {
  margin: 0 0 var(--sp-2);
  color: var(--c-danger);
  font-size: var(--fs-lg);
}

.upd__fail p {
  margin: 0 0 var(--sp-2);
  line-height: 1.7;
}

.upd__site {
  font-weight: 600;
}

.upd__site.is-ok {
  color: var(--c-success);
}

.upd__site.is-bad {
  color: var(--c-danger);
}

.upd__conclusion {
  margin: var(--sp-3) 0 0;
  padding: var(--sp-3);
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--c-success) 9%, transparent);
  line-height: 1.6;
}

.upd__log {
  margin-top: var(--sp-3);
}

.upd__log summary {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  cursor: pointer;
}

.upd__log pre,
.upd__full-log {
  margin: var(--sp-2) 0 0;
  padding: var(--sp-3);
  max-height: 320px;
  overflow: auto;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  font-size: var(--fs-xs);
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-all;
  box-shadow: var(--nm-inset-sm);
}

.upd__full-log {
  max-height: 65vh;
  margin: 0;
}

.upd__more {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-4);
  padding: var(--sp-3) 0;
  border-top: 1px solid var(--c-border);
}

.upd__more:first-of-type {
  border-top: 0;
}

.upd__table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--fs-sm);
}

.upd__table th,
.upd__table td {
  padding: 8px 6px;
  border-bottom: 1px solid var(--c-border);
  text-align: left;
  vertical-align: top;
}

.upd__table th {
  color: var(--c-text-faint);
  font-weight: 550;
}

.upd__banner {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border-radius: var(--r-md);
  line-height: 1.6;
  animation: kb-rise-in 300ms var(--ease-out-soft) both;
}

.upd__banner--info {
  background: var(--c-accent-soft);
  color: var(--c-accent);
}

.upd__banner--ok {
  justify-content: space-between;
  background: color-mix(in srgb, var(--c-success) 12%, transparent);
  color: var(--c-success);
}

.upd__pulse {
  flex: none;
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: currentColor;
  animation: upd-pulse 1.2s ease-in-out infinite;
}

.upd__confirm-list {
  margin: 0 0 var(--sp-4);
  padding-left: 1.2em;
  line-height: 1.9;
}

.upd__confirm-label {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  font-weight: 600;
}

.upd__confirm-foot {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-2);
}

@keyframes upd-spin {
  to {
    transform: rotate(360deg);
  }
}

@keyframes upd-pop {
  0% {
    scale: 0.6;
  }
  70% {
    scale: 1.12;
  }
  100% {
    scale: 1;
  }
}

@keyframes upd-pulse {
  50% {
    opacity: 0.3;
  }
}

@media (max-width: 860px) {
  .upd__grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .upd__more {
    flex-direction: column;
    align-items: flex-start;
  }
}

@media (prefers-reduced-motion: reduce) {
  .upd__card,
  .upd__banner,
  .is-done .upd__step-icon {
    animation: none;
  }
  .upd__spinner,
  .upd__pulse {
    animation-duration: 3s;
  }
}
</style>
