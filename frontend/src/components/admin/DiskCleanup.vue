<script setup lang="ts">
/** 一键清理：点一次先看清楚能清什么，再点一次才动手。 */
import { NButton } from "naive-ui";
import { computed, onBeforeUnmount, onMounted, ref } from "vue";

import { toApiError } from "@/api/client";
import { getCleanup, startCleanup, type CleanupState } from "@/api/diskCleanup";

const emit = defineEmits<{ cleaned: [] }>();
const INSTALL = "cd /opt/mywebsite && bash scripts/disk_cleaner.sh --install";
const NAMES: Record<string, string> = {
  backups: "旧备份",
  cache: "Docker 构建缓存",
  images: "Docker 废弃镜像",
  logs: "系统日志",
};
const CHECKS: Record<string, string> = { database: "数据库", certificate: "证书", site: "网站" };

const state = ref<CleanupState | null>(null);
const error = ref<string | null>(null);
/** 这次打开页面后自己点的；旧结果只当记录看。 */
const asked = ref<string | null>(null);
let timer: ReturnType<typeof setTimeout> | null = null;
let gone = false;

const result = computed(() => state.value?.result ?? null);
const busy = computed(() => state.value?.busy === true);
const total = computed(() => result.value?.items.reduce((sum, i) => sum + (i.state === "ok" ? i.bytes : 0), 0) ?? 0);
const ready = computed(
  () => !busy.value && result.value?.action === "preview" && result.value.state === "done" && asked.value === "preview",
);
const working = computed(() => {
  if (!busy.value) return "";
  const action = state.value?.pending ?? result.value?.action;
  if (state.value?.pending) return "已提交，服务器一分钟内开始…";
  return action === "clean" ? "正在清理，大约几分钟，可以离开这个页面…" : "正在检查…";
});

const size = (bytes: number): string =>
  bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} GB` : `${Math.round(bytes / 1024 ** 2)} MB`;

const summary = computed(() => {
  const r = result.value;
  if (!r) return "";
  const when = asked.value === "clean" ? "清理完成" : `上次清理（${new Date(r.at * 1000).toLocaleString("zh-CN", { hour12: false })}）`;
  return `${when}，释放 ${size(Math.max(0, (r.before?.used ?? 0) - (r.after?.used ?? 0)))}`;
});

async function load(): Promise<void> {
  if (timer) clearTimeout(timer);
  try {
    const was = busy.value;
    state.value = await getCleanup();
    error.value = null;
    if (was && !busy.value && result.value?.action === "clean") emit("cleaned");
  } catch (err) {
    error.value = toApiError(err).message;
  }
  if (busy.value && !gone) timer = setTimeout(() => void load(), 4000);
}

async function start(action: "preview" | "clean"): Promise<void> {
  error.value = null;
  try {
    state.value = await startCleanup(action, action === "clean" ? result.value?.id : undefined);
    asked.value = action;
  } catch (err) {
    error.value = toApiError(err).message;
  }
  void load();
}

onMounted(load);
onBeforeUnmount(() => {
  gone = true;
  if (timer) clearTimeout(timer);
});
</script>

<template>
  <div v-if="state" class="dc" data-test="disk-cleanup">
    <h3>释放空间</h3>
    <template v-if="!state.online">
      <p>清理要在服务器上动手，需要先装一次清理程序。用 root 登录服务器，执行下面这行，一分钟后刷新本页：</p>
      <code data-test="cleanup-install">{{ INSTALL }}</code>
    </template>
    <template v-else>
      <p>会清理旧备份（每类留最新几份）、Docker 构建缓存、废弃镜像和旧日志。数据库、用户上传的文件和证书不会动。</p>
      <p v-if="working" role="status">{{ working }}</p>
      <template v-else-if="result && (ready || result.action === 'clean')">
        <h4 v-if="ready">最多可以释放 {{ size(total) }}</h4>
        <h4 v-else-if="result.state === 'lost'">上次清理没有返回结果，请查看服务器上的 /var/log/kbsite-cleaner.log</h4>
        <h4 v-else>{{ summary }}</h4>
        <ul class="dc__items">
          <li v-for="item in result.items" :key="item.key" :data-state="item.state" data-test="cleanup-item">
            <b>{{ NAMES[item.key] ?? item.key }}</b>
            <span>{{ item.state === "ok" ? (item.key === "images" && ready ? "" : size(item.bytes)) : item.state === "skip" ? "已跳过" : "没有清理" }}</span>
            <small>{{ item.note }}</small>
          </li>
        </ul>
        <details v-if="result.files.length">
          <summary>{{ ready ? "将删除" : "已删除" }} {{ result.files.length }} 个备份文件</summary>
          <ul class="dc__files"><li v-for="f in result.files" :key="f.name">{{ f.name }}（{{ size(f.bytes) }}）</li></ul>
        </details>
        <p v-if="result.checks.length" data-test="cleanup-checks">
          清理后检查：<span v-for="c in result.checks" :key="c.key" :class="{ dc__bad: !c.ok }">{{ CHECKS[c.key] ?? c.key }}{{ c.ok ? "正常" : "异常，请马上查看" }}　</span>
        </p>
      </template>
      <p v-if="ready">删掉的备份找不回来。请先看一眼上面的清单。</p>
      <div v-if="!busy" class="dc__row">
        <NButton v-if="ready" type="error" data-test="cleanup-confirm" @click="start('clean')">确认清理</NButton>
        <NButton :type="ready ? 'default' : 'primary'" data-test="cleanup-start" @click="start('preview')">{{ ready ? "重新检查" : "一键清理" }}</NButton>
      </div>
    </template>
    <p v-if="error" class="dc__bad" role="alert">{{ error }}</p>
  </div>
</template>

<style scoped>
.dc {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  margin-top: var(--sp-4);
  padding-top: var(--sp-4);
  border-top: 1px solid var(--c-border);
  font-size: var(--fs-sm);
}

.dc h3,
.dc h4,
.dc p,
.dc ul {
  margin: 0;
  padding: 0;
}

.dc h4 {
  font-size: var(--fs-lg);
}

.dc code {
  padding: var(--sp-3);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  overflow-wrap: anywhere;
  user-select: all;
  box-shadow: var(--nm-inset-sm);
}

.dc__items {
  list-style: none;
}

.dc__items li {
  display: grid;
  grid-template-columns: minmax(120px, auto) 90px 1fr;
  gap: var(--sp-3);
  align-items: baseline;
  padding: var(--sp-2) 0;
  border-top: 1px solid var(--c-border);
}

.dc small {
  color: var(--c-text-muted);
  font-size: inherit;
}

.dc__items li[data-state="fail"] span,
.dc__bad {
  color: var(--c-danger);
}

.dc summary {
  cursor: pointer;
}

.dc .dc__files {
  padding: var(--sp-2) 0 0 var(--sp-5);
}

.dc__row {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

@media (max-width: 640px) {
  .dc__items li {
    grid-template-columns: 1fr auto;
  }

  .dc__items small {
    grid-column: 1 / -1;
  }
}
</style>
