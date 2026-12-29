<script setup lang="ts">
/**
 * 用户账号管理页。
 *
 * 补的是一个**界面缺口**，不是新功能：后端 `admin/users.py` 的四个端点一直都在，
 * 但控制台从来没有对应页面，《管理员使用指南》§3.3 写的「后台 → 用户管理 →
 * 强制登出」在界面上根本点不到。管理员只能去 curl 或改数据库。
 *
 * 三个破坏性操作全部二次确认
 * ------------------------
 * 禁用、强制登出、延长许可都会立刻影响一个真实用户，且都会写审计。确认文案里
 * 带上邮箱而不是只说「该用户」—— 表格翻页后点错行是这类页面最常见的事故，
 * 把邮箱念一遍能让操作者自己发现点错了。
 *
 * 不提供「删除账号」
 * ----------------
 * 后端 status 端点接受 deleted，但本页刻意不暴露：删除不可逆，而禁用已经能达到
 * 「不让这个人再用」的全部效果。需要真删时走后端接口，那应该是一次有意的操作。
 */
import { computed, onMounted, ref } from "vue";
import { NButton, NInput, NInputNumber, NModal, NSelect, NSpin, NTag, useMessage } from "naive-ui";

import {
  adjustUserCredits,
  extendUserLicense,
  extendUserTrial,
  forceLogoutUser,
  getTrialFunnel,
  getUserActivity,
  listUsers,
  setUserRole,
  setUserStatus,
  type TrialFunnel,
  type UserActivity,
} from "@/api/adminConsole";
import type { AdminUserRow } from "@/api/adminConsoleTypes";
import { toApiError } from "@/api/client";

const message = useMessage();

const users = ref<AdminUserRow[]>([]);
const loading = ref(false);
const page = ref(1);
const size = ref(20);
const total = ref(0);
const pages = ref(1);

/** 按邮箱片段搜索；账号一多，靠翻页找人不现实。 */
const emailQuery = ref("");

/** v1.9 访问状态筛选与转化漏斗。 */
const accessFilter = ref("");
const filterOptions = [
  { label: "全部状态", value: "" },
  { label: "试用中", value: "trial" },
  { label: "已到期未激活", value: "expired" },
  { label: "已激活", value: "activated" },
];
const funnel = ref<TrialFunnel | null>(null);
async function loadFunnel(): Promise<void> {
  try {
    funnel.value = await getTrialFunnel();
  } catch {
    funnel.value = null;
  }
}
/** V2.2.0（需求⑫）用户活度卡：按真实学习行为计，与转化漏斗并列。 */
const activity = ref<UserActivity | null>(null);
async function loadActivity(): Promise<void> {
  try {
    activity.value = await getUserActivity();
  } catch {
    activity.value = null;
  }
}
/** 每个用户各自的延长试用天数。 */
const trialDays = ref<Record<string, number>>({});
async function onExtendTrial(row: AdminUserRow): Promise<void> {
  const days = trialDays.value[row.id] ?? 7;
  if (!Number.isFinite(days) || days < 1) {
    message.warning("天数至少为 1");
    return;
  }
  if (!window.confirm(`确定给 ${row.email} 延长 ${days} 天试用？会记入审计日志。`)) return;
  try {
    const result = await extendUserTrial(row.id, days);
    message.success(`试用已延长至 ${fmtDate(result.new_trial_end)}`);
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}
/** 访问状态列文案。 */
function accessLabel(row: AdminUserRow): string {
  if (row.access_state === "trial") return `试用中 · 剩 ${row.trial_days_left ?? 0} 天`;
  if (row.access_state === "expired") {
    return `已到期 · 数据保留至 ${fmtDate(row.data_expires_at ?? null)}`;
  }
  return "已激活";
}
function accessTagType(row: AdminUserRow): "success" | "warning" | "error" {
  if (row.access_state === "trial") return "warning";
  if (row.access_state === "expired") return "error";
  return "success";
}

/** 每个用户各自的天数输入，避免共用一个值导致改 A 却填了 B 的天数。 */
const extendDays = ref<Record<string, number>>({});

const hasPrev = computed(() => page.value > 1);
const hasNext = computed(() => page.value < pages.value);

async function refresh(): Promise<void> {
  loading.value = true;
  try {
    const data = await listUsers(
      page.value,
      size.value,
      accessFilter.value,
      emailQuery.value.trim(),
    );
    confirmWith.value = data.confirm_with ?? "password";
    myId.value = data.me ?? "";
    users.value = data.items;
    total.value = data.meta.total;
    pages.value = data.meta.pages;
    for (const u of data.items) {
      if (extendDays.value[u.id] === undefined) extendDays.value[u.id] = 30;
      if (trialDays.value[u.id] === undefined) trialDays.value[u.id] = 7;
    }
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    loading.value = false;
  }
}

async function onFilterChange(): Promise<void> {
  page.value = 1;
  await refresh();
}

onMounted(() => {
  void refresh();
  void loadFunnel();
  void loadActivity();
});

async function goPage(delta: number): Promise<void> {
  page.value += delta;
  await refresh();
}

async function onToggle(row: AdminUserRow): Promise<void> {
  const disabling = row.status === "active";
  const verb = disabling ? "禁用" : "启用";
  const effect = disabling ? "禁用后该账号将无法登录。" : "启用后该账号可以重新登录。";
  if (!window.confirm(`确定${verb}账号 ${row.email}？${effect}`)) return;
  try {
    await setUserStatus(row.id, disabling ? "disabled" : "active");
    message.success(`已${verb}`);
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function onExtend(row: AdminUserRow): Promise<void> {
  const days = extendDays.value[row.id] ?? 30;
  if (!Number.isFinite(days) || days < 1) {
    message.warning("天数至少为 1");
    return;
  }
  if (
    !window.confirm(
      `确定给 ${row.email} 延长 ${days} 天访问权限？这等于免费赠送，会记入审计日志。`,
    )
  ) {
    return;
  }
  try {
    const result = await extendUserLicense(row.id, days);
    message.success(`已延长至 ${fmtDate(result.new_expire_at)}`);
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function onForceLogout(row: AdminUserRow): Promise<void> {
  if (!window.confirm(`确定强制 ${row.email} 下线？该账号所有设备都需要重新登录。`)) return;
  try {
    const result = await forceLogoutUser(row.id);
    // 0 也照实说：说明这次处置针对的怀疑并没有实际会话支撑，这本身是信息。
    message.success(`已撤销 ${result.sessions_revoked} 个会话`);
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

/** v4.1.1 改角色：提升为管理员 / 取消管理员，需再验证一次操作者本人。 */
const roleTarget = ref<AdminUserRow | null>(null);
const roleNewPassword = ref("");
const roleConfirm = ref("");
const roleBusy = ref(false);
const roleError = ref("");
const confirmWith = ref<"code" | "password">("password");
const myId = ref("");
const promoting = computed(() => roleTarget.value?.role !== "admin");

function openRole(row: AdminUserRow): void {
  roleTarget.value = row;
  roleNewPassword.value = "";
  roleConfirm.value = "";
  roleError.value = "";
}

/** 返回 false 让弹窗保持打开：填错密码不该把已填的内容清掉。 */
async function onChangeRole(): Promise<boolean> {
  const row = roleTarget.value;
  if (!row || roleBusy.value) return false;
  if (promoting.value && !roleNewPassword.value) {
    roleError.value = "请为对方设置后台初始密码";
    return false;
  }
  if (!roleConfirm.value.trim()) {
    roleError.value = confirmWith.value === "code" ? "请输入你的动态码" : "请输入你的登录密码";
    return false;
  }
  roleBusy.value = true;
  roleError.value = "";
  const toAdmin = promoting.value;
  try {
    await setUserRole(row.id, {
      role: toAdmin ? "admin" : "user",
      ...(toAdmin ? { new_password: roleNewPassword.value } : {}),
      ...(confirmWith.value === "code"
        ? { code: roleConfirm.value.trim() }
        : { password: roleConfirm.value }),
    });
    message.success(toAdmin ? `${row.email} 已成为管理员` : `已取消 ${row.email} 的管理员身份`);
    roleTarget.value = null;
    await refresh();
    return true;
  } catch (err) {
    roleError.value = toApiError(err).message;
    return false;
  } finally {
    roleBusy.value = false;
  }
}

/** v1.6 需求11：自定义任意用户 Credits（可加可减，写审计）。 */
const creditTarget = ref<AdminUserRow | null>(null);
const creditValue = ref<number>(0);
const creditBusy = ref(false);

function openCredits(row: AdminUserRow): void {
  creditTarget.value = row;
  creditValue.value = 0;
}

async function onAdjustCredits(): Promise<void> {
  const row = creditTarget.value;
  if (!row) return;
  const value = creditValue.value;
  if (!Number.isFinite(value) || value < 0) {
    message.warning("Credits 数必须是不小于 0 的整数");
    return;
  }
  creditBusy.value = true;
  try {
    const result = await adjustUserCredits(row.id, Math.floor(value), "后台自定义");
    message.success(`已将 ${row.email} 的 Credits 调整为 ${result.balance}`);
    creditTarget.value = null;
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    creditBusy.value = false;
  }
}

function fmtDate(iso: string | null): string {
  return iso ? new Date(iso).toLocaleDateString("zh-CN") : "—";
}

/** 到期日已过期的标红，让「谁掉权限了」一眼可见。 */
function isExpired(iso: string | null): boolean {
  return iso !== null && new Date(iso).getTime() < Date.now();
}
</script>

<template>
  <div class="us-view">
    <header class="us-head">
      <h1 class="us-title">用户管理</h1>
      <p class="us-sub">
        共 {{ total }} 个账号。禁用、强制下线、延长权限、更改管理员身份都会记入审计日志。
      </p>
    </header>

    <!-- v1.9 转化漏斗卡。 -->
    <div v-if="funnel" class="us-funnel" data-test="trial-funnel">
      <div class="us-funnel-item"><span class="us-funnel-num">{{ funnel.total_registered }}</span><span>总注册</span></div>
      <div class="us-funnel-item"><span class="us-funnel-num">{{ funnel.in_trial }}</span><span>试用中</span></div>
      <div class="us-funnel-item"><span class="us-funnel-num">{{ funnel.expired_unactivated }}</span><span>已到期未激活</span></div>
      <div class="us-funnel-item"><span class="us-funnel-num">{{ funnel.activated }}</span><span>已激活</span></div>
      <div class="us-funnel-item"><span class="us-funnel-num">{{ (funnel.last_7_days.rate * 100).toFixed(1) }}%</span><span>近7天转化</span></div>
      <div class="us-funnel-item"><span class="us-funnel-num">{{ (funnel.last_30_days.rate * 100).toFixed(1) }}%</span><span>近30天转化</span></div>
    </div>

    <!-- V2.2.0（需求⑫）用户活度卡：按真实学习行为计，不含登录/浏览。 -->
    <div v-if="activity" class="us-funnel" data-test="user-activity">
      <div class="us-funnel-item"><span class="us-funnel-num">{{ activity.dau }}</span><span>日活 DAU</span></div>
      <div class="us-funnel-item"><span class="us-funnel-num">{{ activity.wau }}</span><span>周活 WAU</span></div>
      <div class="us-funnel-item"><span class="us-funnel-num">{{ activity.mau }}</span><span>月活 MAU</span></div>
      <div class="us-funnel-item"><span class="us-funnel-num">{{ (activity.stickiness * 100).toFixed(1) }}%</span><span>粘性 DAU/MAU</span></div>
      <div class="us-funnel-item"><span class="us-funnel-num">{{ activity.actions_per_active_user_7d }}</span><span>近7天人均行为</span></div>
      <p class="us-activity-note">
        口径：近 1/7/30 天内有学习行为（大题陪写事件、学习记录、AI 问答输入）的去重用户；
        登录与浏览不计。粘性 = DAU÷MAU；人均行为 = 近 7 天行为总数÷WAU。
      </p>
    </div>

    <div class="us-filter">
      <NInput
        v-model:value="emailQuery"
        size="small"
        clearable
        placeholder="按邮箱搜索，回车查找"
        :style="{ width: '220px' }"
        data-test="user-search"
        @keyup.enter="onFilterChange"
        @clear="onFilterChange"
      />
      <NSelect
        v-model:value="accessFilter"
        :options="filterOptions"
        size="small"
        :style="{ width: '180px' }"
        data-test="user-access-filter"
        @update:value="onFilterChange"
      />
    </div>

    <NSpin :show="loading">
      <table class="us-table">
        <thead>
          <tr>
            <th>邮箱</th>
            <th>角色</th>
            <th>账号状态</th>
            <th>访问状态</th>
            <th>访问权限</th>
            <th>到期</th>
            <th>最近登录</th>
            <th>登录次数</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="u in users" :key="u.id" data-test="user-row">
            <td class="us-email">{{ u.email }}</td>
            <td>{{ u.role === "admin" ? "管理员" : "读者" }}</td>
            <td>
              <NTag size="small" :type="u.status === 'active' ? 'success' : 'error'">
                {{ u.status === "active" ? "正常" : "已禁用" }}
              </NTag>
            </td>
            <td>
              <NTag size="small" :type="accessTagType(u)" data-test="user-access-state">
                {{ accessLabel(u) }}
              </NTag>
            </td>
            <td>{{ u.license_status ?? "未开通" }}</td>
            <td :class="{ 'us-expired': isExpired(u.license_expire_at) }">
              {{ fmtDate(u.license_expire_at) }}
            </td>
            <td>{{ fmtDate(u.last_login_at) }}</td>
            <td>{{ u.login_count }}</td>
            <td class="us-ops">
              <NButton
                size="tiny"
                :type="u.status === 'active' ? 'error' : 'primary'"
                secondary
                data-test="user-toggle"
                @click="onToggle(u)"
              >
                {{ u.status === "active" ? "禁用" : "启用" }}
              </NButton>
              <NButton size="tiny" secondary data-test="user-force-logout" @click="onForceLogout(u)">
                强制下线
              </NButton>
              <NButton
                v-if="u.id !== myId"
                size="tiny"
                secondary
                :type="u.role === 'admin' ? 'warning' : 'info'"
                data-test="user-role"
                @click="openRole(u)"
              >
                {{ u.role === "admin" ? "取消管理员" : "设为管理员" }}
              </NButton>
              <NButton size="tiny" secondary data-test="user-credits" @click="openCredits(u)">
                Credits
              </NButton>
              <span class="us-extend">
                <NInputNumber
                  v-model:value="extendDays[u.id]"
                  size="tiny"
                  :min="1"
                  :max="3650"
                  :style="{ width: '84px' }"
                  data-test="user-extend-days"
                />
                <NButton size="tiny" secondary data-test="user-extend" @click="onExtend(u)">
                  延长天数
                </NButton>
              </span>
              <span v-if="u.access_state === 'trial' || u.access_state === 'expired'" class="us-extend">
                <NInputNumber
                  v-model:value="trialDays[u.id]"
                  size="tiny"
                  :min="1"
                  :max="365"
                  :style="{ width: '72px' }"
                  data-test="user-trial-days"
                />
                <NButton size="tiny" secondary data-test="user-extend-trial" @click="onExtendTrial(u)">
                  延长试用
                </NButton>
              </span>
            </td>
          </tr>
          <tr v-if="users.length === 0">
            <td colspan="9" class="us-empty">还没有注册用户。</td>
          </tr>
        </tbody>
      </table>

      <div class="us-pager">
        <NButton size="small" :disabled="!hasPrev" data-test="user-prev" @click="goPage(-1)">
          上一页
        </NButton>
        <span class="us-page-num">第 {{ page }} / {{ pages }} 页</span>
        <NButton size="small" :disabled="!hasNext" data-test="user-next" @click="goPage(1)">
          下一页
        </NButton>
      </div>
    </NSpin>

    <!-- v4.1.1：改角色。管理员能看到全部用户与配置，所以要再验证一次操作者。 -->
    <NModal
      :show="roleTarget !== null"
      preset="dialog"
      :title="promoting ? '设为管理员' : '取消管理员'"
      :positive-text="promoting ? '确认提升' : '确认取消'"
      negative-text="返回"
      :positive-button-props="{ loading: roleBusy }"
      data-test="user-role-dialog"
      @positive-click="onChangeRole"
      @negative-click="roleTarget = null"
      @close="roleTarget = null"
      @mask-click="roleTarget = null"
    >
      <div class="us-role">
        <p v-if="promoting">
          <strong>{{ roleTarget?.email }}</strong>
          将拥有和你相同的后台权限，可以管理用户、内容和站点配置。
        </p>
        <p v-else>
          <strong>{{ roleTarget?.email }}</strong>
          将无法再进入后台，所有设备会立即下线。读者账号和学习数据保留。
        </p>
        <label v-if="promoting" class="us-role-field">
          <span>给对方设置后台初始密码（至少 12 位）</span>
          <NInput
            v-model:value="roleNewPassword"
            type="password"
            show-password-on="click"
            :input-props="{ autocomplete: 'new-password' }"
            placeholder="请通过安全的方式告诉对方"
            data-test="user-role-new-password"
          />
        </label>
        <label class="us-role-field">
          <span>{{ confirmWith === "code" ? "你的两步验证动态码" : "你自己的登录密码" }}</span>
          <NInput
            v-model:value="roleConfirm"
            :type="confirmWith === 'code' ? 'text' : 'password'"
            :input-props="{ autocomplete: confirmWith === 'code' ? 'one-time-code' : 'current-password' }"
            placeholder="用于确认是你本人在操作"
            data-test="user-role-confirm"
          />
        </label>
        <p v-if="roleError" class="us-role-error" role="alert">{{ roleError }}</p>
      </div>
    </NModal>

    <!-- v1.6 需求11：自定义任意用户 Credits。 -->
    <NModal
      :show="creditTarget !== null"
      preset="dialog"
      title="自定义 Credits"
      :content="`将 ${creditTarget?.email ?? ''} 的余额调整到指定值（可加可减，记入审计）。`"
      positive-text="保存"
      negative-text="取消"
      :positive-button-props="{ loading: creditBusy }"
      data-test="user-credits-dialog"
      @positive-click="onAdjustCredits"
      @negative-click="creditTarget = null"
      @close="creditTarget = null"
    >
      <NInputNumber
        v-model:value="creditValue"
        :min="0"
        :max="100000000"
        :precision="0"
        data-test="user-credits-input"
        placeholder="目标 Credits 数"
      />
    </NModal>
  </div>
</template>

<style scoped>
.us-view { padding: var(--sp-5); overflow-y: auto; height: 100%; }
.us-head { padding-bottom: var(--sp-3); border-bottom: 1px solid var(--c-border); }
.us-title { margin: 0; font-size: var(--fs-xl); }
.us-sub { margin: var(--sp-1) 0 0; font-size: var(--fs-sm); color: var(--c-text-muted); }

.us-table { width: 100%; margin-top: var(--sp-4); font-size: var(--fs-sm); border-collapse: collapse; }
.us-table th,
.us-table td { padding: var(--sp-2); text-align: left; border-bottom: 1px solid var(--c-border); }
.us-table th { color: var(--c-text-muted); font-weight: 600; white-space: nowrap; }
.us-email { word-break: break-all; }
.us-expired { color: var(--c-danger); }
.us-empty { color: var(--c-text-faint); text-align: center; }

.us-ops { display: flex; flex-wrap: wrap; gap: var(--sp-2); align-items: center; }
.us-funnel { display: flex; flex-wrap: wrap; gap: var(--sp-3); margin-top: var(--sp-4); }
.us-funnel-item {
  display: flex; flex-direction: column; gap: 2px;
  padding: var(--sp-2) var(--sp-4);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  font-size: var(--fs-xs); color: var(--c-text-muted);
  box-shadow: var(--nm-inset-sm);
}
.us-funnel-num { font-size: var(--fs-lg); font-weight: 700; color: var(--c-text); }
.us-activity-note {
  flex-basis: 100%; margin: 0;
  font-size: var(--fs-xs); color: var(--c-text-faint); line-height: var(--lh-tight);
}
.us-filter { display: flex; flex-wrap: wrap; gap: var(--sp-2); margin-top: var(--sp-3); }
.us-role { display: flex; flex-direction: column; gap: var(--sp-3); }
.us-role p { margin: 0; line-height: 1.6; }
.us-role-field { display: flex; flex-direction: column; gap: var(--sp-1); font-size: var(--fs-sm); }
.us-role-error { color: var(--c-danger); font-size: var(--fs-sm); }
.us-extend { display: inline-flex; gap: var(--sp-1); align-items: center; }

.us-pager { display: flex; gap: var(--sp-3); align-items: center; justify-content: center; margin-top: var(--sp-4); }
.us-page-num { font-size: var(--fs-sm); color: var(--c-text-muted); }
</style>