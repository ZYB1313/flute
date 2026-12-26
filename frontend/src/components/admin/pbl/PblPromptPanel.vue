<script setup lang="ts">
/**
 * PBL 提示词版本：已保存的版本只读，新增就是新版本；可把任一版本切为生效。
 * 安全守卫由服务端恒追加，这里只显示，编辑正文删不掉它。
 */
import { computed, onMounted, ref } from "vue";

import {
  activatePblPrompt,
  addPblPrompt,
  listPblPrompts,
  type PblPromptDomain,
  type PblPromptRow,
} from "@/api/adminPbl";
import { toApiError } from "@/api/client";

const emit = defineEmits<{ changed: [] }>();

const items = ref<PblPromptRow[]>([]);
const loading = ref(true);
const error = ref("");
const flash = ref("");
const actionError = ref("");
const busyKey = ref("");
const selectedName = ref("");
/** v3.9.0：数学类与工程类（机器人等）各有一组教练提示词。 */
const domain = ref<PblPromptDomain>("math");

const version = ref("");
const content = ref("");
const activate = ref(true);

const selected = computed(() => items.value.find((item) => item.name === selectedName.value) ?? null);
const canAdd = computed(
  () => Boolean(selected.value) && version.value.trim().length > 0 && content.value.trim().length >= 20 && !busyKey.value,
);

async function load(keepSelection = true): Promise<void> {
  loading.value = true;
  error.value = "";
  try {
    const data = await listPblPrompts(domain.value);
    items.value = data.items;
    if (!keepSelection || !data.items.some((item) => item.name === selectedName.value)) {
      selectedName.value = data.items[0]?.name ?? "";
    }
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

function switchDomain(next: PblPromptDomain): void {
  if (domain.value === next) return;
  domain.value = next;
  flash.value = "";
  actionError.value = "";
  void load(false);
}

function choose(name: string): void {
  selectedName.value = name;
  flash.value = "";
  actionError.value = "";
  version.value = "";
  content.value = "";
  activate.value = true;
}

async function activateVersion(row: PblPromptRow, target: string): Promise<void> {
  if (busyKey.value) return;
  busyKey.value = `${row.name}:${target}`;
  actionError.value = "";
  flash.value = "";
  try {
    await activatePblPrompt(row.name, target);
    flash.value = `「${row.label}」已切换到 ${target}，下一次调用生效。`;
    await load();
    emit("changed");
  } catch (err) {
    actionError.value = toApiError(err).message;
  } finally {
    busyKey.value = "";
  }
}

async function addVersion(): Promise<void> {
  const row = selected.value;
  if (!row || busyKey.value) return;
  const nextVersion = version.value.trim();
  if (!nextVersion || content.value.trim().length < 20) return;
  busyKey.value = `${row.name}:add`;
  actionError.value = "";
  flash.value = "";
  try {
    const result = await addPblPrompt(row.name, {
      version: nextVersion,
      content: content.value.trim(),
      activate: activate.value,
    });
    flash.value = `已新增「${row.label}」${result.version}${result.active ? "，并设为生效版本" : "（未切换生效版本）"}。旧版本仍保留，可随时回退。`;
    version.value = "";
    content.value = "";
    await load();
    emit("changed");
  } catch (err) {
    actionError.value = toApiError(err).message;
  } finally {
    busyKey.value = "";
  }
}

function fmtTime(iso: string | null): string {
  if (!iso) return "随代码内置";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString("zh-CN", { hour12: false });
}

onMounted(() => load(false));
</script>

<template>
  <div class="pblx-panel" data-test="pbl-prompt-panel">
    <div class="pblx-panel__head">
      <div>
        <h2>教练提示词</h2>
        <p>提示源按版本管理：改文案不是改旧版，而是冻结旧版、新增一个版本。可回退任一历史版本，无需重新部署。</p>
      </div>
      <button type="button" class="pblx-btn" :disabled="loading" @click="load()">刷新</button>
    </div>

    <div class="pblx-prompt-domain" role="tablist" aria-label="提示词所属学科">
      <button
        type="button"
        role="tab"
        class="pblx-btn"
        :class="{ 'pblx-btn--primary': domain === 'math' }"
        :aria-selected="domain === 'math'"
        data-test="pbl-prompt-domain-math"
        @click="switchDomain('math')"
      >
        数学类
      </button>
      <button
        type="button"
        role="tab"
        class="pblx-btn"
        :class="{ 'pblx-btn--primary': domain === 'engineering' }"
        :aria-selected="domain === 'engineering'"
        data-test="pbl-prompt-domain-engineering"
        @click="switchDomain('engineering')"
      >
        工程类（机器人等）
      </button>
    </div>

    <p v-if="flash" class="pblx-notice pblx-notice--success" role="status" data-test="pbl-prompt-flash">{{ flash }}</p>
    <p v-if="actionError" class="pblx-notice pblx-notice--error" role="alert" data-test="pbl-prompt-error">{{ actionError }}</p>

    <div v-if="loading" class="pblx-loading" role="status">
      <span class="pblx-spinner" aria-hidden="true" />正在读取提示词版本…
    </div>
    <div v-else-if="error" class="pblx-empty" role="alert">
      <strong>提示词没有加载出来</strong>
      <span>{{ error }}</span>
      <button type="button" class="pblx-btn" @click="load()">重试</button>
    </div>
    <div v-else-if="items.length === 0" class="pblx-empty">没有找到 PBL 提示词。</div>
    <div v-else class="pblx-split">
      <nav class="pblx-card pblx-stack--sm" aria-label="提示词列表" style="display: flex; flex-direction: column; gap: 4px">
        <button
          v-for="item in items"
          :key="item.name"
          type="button"
          class="pblx-prompt-pick"
          :aria-pressed="item.name === selectedName"
          :data-test="`pbl-prompt-pick-${item.name}`"
          @click="choose(item.name)"
        >
          <strong>{{ item.label }}</strong>
          <small class="pblx-mono">{{ item.name }} · 生效 {{ item.active }}</small>
        </button>
      </nav>

      <div v-if="selected" class="pblx-stack" aria-live="polite">
        <section class="pblx-card">
          <div class="pblx-section-title">
            <h3>{{ selected.label }}</h3>
            <span class="pblx-badge pblx-badge--ok">生效版本 {{ selected.active }}</span>
          </div>
          <p class="pblx-mono pblx-muted" style="margin-bottom: 16px">{{ selected.name }}</p>

          <details class="pblx-details" style="margin-bottom: 16px">
            <summary>安全守卫 · 服务端恒追加，不可在这里删改</summary>
            <pre class="pblx-json-preview" style="margin: 12px; white-space: pre-wrap">{{ selected.guard }}</pre>
          </details>

          <div class="pblx-section-title">
            <h3>版本历史</h3>
            <span class="pblx-muted">{{ selected.versions.length }} 个版本 · 旧版只读</span>
          </div>
          <ul class="pblx-version-list">
            <li
              v-for="item in selected.versions"
              :key="item.version"
              class="pblx-version"
              :data-active="item.version === selected.active"
            >
              <div>
                <strong class="pblx-mono">v{{ item.version }}</strong>
                <span v-if="item.version === selected.active" class="pblx-badge pblx-badge--ok" style="margin-left: 8px">生效中</span>
                <span v-if="item.builtin" class="pblx-badge" style="margin-left: 8px">代码内置</span>
                <div class="pblx-hint">{{ fmtTime(item.created_at) }}</div>
              </div>
              <div class="pblx-actions">
                <button
                  v-if="item.version !== selected.active"
                  type="button"
                  class="pblx-btn pblx-btn--small"
                  :disabled="Boolean(busyKey)"
                  :data-test="`pbl-prompt-activate-${item.version}`"
                  @click="activateVersion(selected, item.version)"
                >
                  {{ busyKey === `${selected.name}:${item.version}` ? "切换中…" : "设为生效" }}
                </button>
              </div>
              <details class="pblx-details" style="flex-basis: 100%">
                <summary>查看此版本正文（{{ item.content.length }} 字）</summary>
                <pre class="pblx-json-preview" style="margin: 12px">{{ item.content }}</pre>
              </details>
            </li>
          </ul>
        </section>

        <section class="pblx-card pblx-card--accent">
          <div class="pblx-section-title">
            <h3>新增版本</h3>
            <span class="pblx-muted">版本一经保存不可修改</span>
          </div>
          <form class="pblx-stack" @submit.prevent="addVersion">
            <div class="pblx-form-grid">
              <div class="pblx-field">
                <label for="pbl-prompt-version">新版本号 *</label>
                <input
                  id="pbl-prompt-version"
                  v-model="version"
                  class="pblx-input pblx-mono"
                  data-test="pbl-prompt-version"
                  maxlength="32"
                  placeholder="例如 1.1.0 或 2026-12-20"
                  autocomplete="off"
                />
                <span class="pblx-field__help">字母、数字、点、横线、下划线；不能与内置或已有版本重复。</span>
              </div>
              <div class="pblx-field">
                <span class="pblx-field__label">生效方式</span>
                <label class="pblx-check">
                  <input v-model="activate" type="checkbox" data-test="pbl-prompt-activate-new" />
                  保存后立即切到这个版本
                </label>
              </div>
              <div class="pblx-field pblx-span-2">
                <label for="pbl-prompt-content">新版本正文 *（至少 20 字，不含自动追加的守卫）</label>
                <textarea
                  id="pbl-prompt-content"
                  v-model="content"
                  class="pblx-textarea"
                  data-test="pbl-prompt-content"
                  rows="8"
                  maxlength="6000"
                  placeholder="写下这个版本的完整角色说明。守卫由服务端追加，不要在这里重复或尝试删改。"
                />
                <span class="pblx-field__help">{{ content.trim().length }} 字。保存前请自测一次学生端对话，留意是否直接给出了答案。</span>
              </div>
            </div>
            <div class="pblx-actions">
              <button type="submit" class="pblx-btn pblx-btn--primary" :disabled="!canAdd" data-test="pbl-prompt-add">
                {{ busyKey === `${selected.name}:add` ? "正在保存新版本…" : "保存为新版本" }}
              </button>
              <span class="pblx-hint">旧版本不会改变；需要回退时在版本历史里点“设为生效”。</span>
            </div>
          </form>
        </section>
      </div>
    </div>
  </div>
</template>
