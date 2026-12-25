<script setup lang="ts">
/**
 * 系统状态页（I18）：只读、纯数字、无图表、无阈值编辑框。
 *
 * 「无阈值编辑框」是硬约束而不是风格偏好
 * ------------------------------------
 * 页面里**一个 input 都没有**。可调项全部走环境变量或 config 表（A13/J7）。
 * 让运营在凌晨三点顺手把磁盘水位从 80% 调到 95%，等于把 2GB/40GB 机器的最后
 * 一道防线交出去。所以这里只显示「阈值是多少 / 是否已触发 / 触发后做了什么」。
 *
 * 未采集到的数字显示「未采集」而不是 0：开发机没有 /proc/meminfo，
 * 编一个 0 会让运营以为内存耗尽了。
 */
import { onMounted, ref } from "vue";
import { NButton, NSpin, NTag, useMessage } from "naive-ui";

import { getSystemStatus } from "@/api/adminConsole";
import type { SystemStatus } from "@/api/adminConsoleTypes";
import { toApiError } from "@/api/client";
import DiskCleanup from "@/components/admin/DiskCleanup.vue";

const message = useMessage();
const status = ref<SystemStatus | null>(null);
const loading = ref(false);

async function refresh(): Promise<void> {
  loading.value = true;
  try {
    status.value = await getSystemStatus();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    loading.value = false;
  }
}

onMounted(refresh);

function gb(bytes: number | null): string {
  return bytes === null ? "未采集" : `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

function num(value: number | null | undefined, suffix = ""): string {
  return value === null || value === undefined ? "未采集" : `${value}${suffix}`;
}
</script>

<template>
  <div class="sys-view">
    <header class="sys-head">
      <div>
        <h1 class="sys-title">系统状态</h1>
        <p class="sys-sub">只读数字。阈值走环境变量与配置表，本页不提供任何编辑入口。</p>
      </div>
      <NButton size="small" @click="refresh">刷新</NButton>
    </header>

    <NSpin :show="loading">
      <template v-if="status">
        <section class="sys-card">
          <h2 class="sys-section">磁盘</h2>
          <div class="sys-numbers">
            <div class="sys-num"><span>占用</span><strong data-test="disk-percent">{{ num(status.disk.used_percent, "%") }}</strong></div>
            <div class="sys-num"><span>已用</span><strong>{{ gb(status.disk.used_bytes) }}</strong></div>
            <div class="sys-num"><span>可用</span><strong>{{ gb(status.disk.free_bytes) }}</strong></div>
            <div class="sys-num"><span>总量</span><strong>{{ gb(status.disk.total_bytes) }}</strong></div>
          </div>
          <ul class="sys-lines">
            <li
              v-for="line in status.disk.watermarks"
              :key="line.threshold_percent"
              data-test="disk-line"
              class="sys-line"
              :class="{ 'sys-line--triggered': line.triggered }"
            >
              <span class="sys-line__threshold">{{ line.threshold_percent }}%</span>
              <NTag :type="line.triggered ? 'error' : 'default'" size="small">
                {{ line.triggered ? "已触发" : "未触发" }}
              </NTag>
              <span class="sys-line__action">{{ line.action }}</span>
            </li>
          </ul>
          <DiskCleanup @cleaned="refresh" />
        </section>

        <section class="sys-card">
          <h2 class="sys-section">内存</h2>
          <div class="sys-numbers">
            <div class="sys-num"><span>可用</span><strong data-test="mem-available">{{ num(status.memory.available_mb, " MB") }}</strong></div>
            <div class="sys-num"><span>总量</span><strong>{{ num(status.memory.total_mb, " MB") }}</strong></div>
          </div>
          <ul class="sys-lines">
            <li
              v-for="line in status.memory.watermarks"
              :key="line.threshold_mb"
              data-test="mem-line"
              class="sys-line"
              :class="{ 'sys-line--triggered': line.triggered }"
            >
              <span class="sys-line__threshold">{{ line.threshold_mb }} MB</span>
              <NTag :type="line.triggered ? 'error' : 'default'" size="small">
                {{ line.triggered ? "已触发" : "未触发" }}
              </NTag>
              <span class="sys-line__action">{{ line.action }}</span>
            </li>
          </ul>
        </section>

        <section class="sys-card">
          <h2 class="sys-section">AI 网关</h2>
          <div class="sys-numbers">
            <div class="sys-num"><span>全局并发阀</span><strong data-test="ai-valve">{{ num(status.ai.global_valve) }}</strong></div>
            <div class="sys-num"><span>在途</span><strong>{{ num(status.ai.in_flight) }}</strong></div>
            <div class="sys-num"><span>队列长度</span><strong>{{ num(status.ai.queue_length) }}</strong></div>
            <div class="sys-num"><span>启用通道</span><strong>{{ status.ai.enabled_channels }}</strong></div>
            <div class="sys-num"><span>成功</span><strong>{{ status.ai.requests_ok }}</strong></div>
            <div class="sys-num"><span>429</span><strong>{{ status.ai.requests_429 }}</strong></div>
            <div class="sys-num"><span>失败</span><strong>{{ status.ai.requests_fail }}</strong></div>
            <div class="sys-num"><span>排队</span><strong>{{ status.ai.requests_queued }}</strong></div>
            <div class="sys-num"><span>429 率</span><strong data-test="ai-429-rate">{{ status.ai.rate_429_percent }}%</strong></div>
            <div class="sys-num"><span>首字 P95</span><strong>{{ num(status.ai.p95_first_token_ms, " ms") }}</strong></div>
            <div class="sys-num"><span>熔断触发</span><strong>{{ num(status.ai.breaker_open_count) }}</strong></div>
            <div class="sys-num">
              <span>内存降级</span>
              <strong>{{ status.ai.degraded === null ? "未采集" : status.ai.degraded ? "生效中" : "未生效" }}</strong>
            </div>
          </div>
        </section>

        <section class="sys-card">
          <h2 class="sys-section">告警历史</h2>
          <p v-if="status.ai.alerts.length === 0" class="sys-empty">暂无告警。</p>
          <ul v-else class="sys-alerts">
            <li v-for="(alert, i) in status.ai.alerts" :key="i" data-test="alert-row">
              <code>{{ JSON.stringify(alert) }}</code>
            </li>
          </ul>
        </section>
      </template>
    </NSpin>
  </div>
</template>

<style scoped>
.sys-view { padding: var(--sp-5); overflow-y: auto; height: 100%; }
.sys-head { display: flex; align-items: flex-end; justify-content: space-between; gap: var(--sp-3); padding-bottom: var(--sp-3); border-bottom: 1px solid var(--c-border); }
.sys-title { margin: 0; font-size: var(--fs-xl); }
.sys-sub { margin: var(--sp-1) 0 0; font-size: var(--fs-sm); color: var(--c-text-muted); }

.sys-card { margin-top: var(--sp-4); padding: var(--sp-4); background: var(--c-bg-elev); border: 1px solid var(--c-border); border-radius: var(--r-md); }
.sys-section { margin: 0 0 var(--sp-3); font-size: var(--fs-lg); }

.sys-numbers { display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: var(--sp-3); }
.sys-num { display: flex; flex-direction: column; gap: 2px; }
.sys-num > span { font-size: var(--fs-xs); color: var(--c-text-muted); }
.sys-num > strong { font-size: var(--fs-lg); font-variant-numeric: tabular-nums; }

.sys-lines { padding: 0; margin: var(--sp-4) 0 0; list-style: none; }
.sys-line { display: flex; gap: var(--sp-3); align-items: center; padding: var(--sp-2) 0; border-top: 1px solid var(--c-border); font-size: var(--fs-sm); }
.sys-line--triggered .sys-line__action { color: var(--c-danger); font-weight: 600; }
.sys-line__threshold { min-width: 72px; font-variant-numeric: tabular-nums; color: var(--c-text-muted); }
.sys-line__action { color: var(--c-text); }

.sys-alerts { padding-left: var(--sp-4); margin: 0; font-size: var(--fs-xs); }
.sys-empty { margin: 0; font-size: var(--fs-sm); color: var(--c-text-faint); }
</style>