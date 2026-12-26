<script setup lang="ts">
/**
 * PBL 内容工作台：登记来源、编辑微项目、人工审核、发布与投诉处理。
 *
 * 页面只做编排。每个分区的数据由自己的组件加载，动作完成后通知这里重取计数，
 * 避免一个页面的状态刷新顺带重置其它页面正在编辑的草稿。
 */
import { computed, onMounted, ref } from "vue";

import { getPblMeta, type PblMeta, type PblMicroPack } from "@/api/adminPbl";
import { toApiError } from "@/api/client";
import PblDraftPanel from "@/components/admin/pbl/PblDraftPanel.vue";
import PblImportPanel from "@/components/admin/pbl/PblImportPanel.vue";
import PblMicroPanel from "@/components/admin/pbl/PblMicroPanel.vue";
import PblOverview from "@/components/admin/pbl/PblOverview.vue";
import PblPathPanel from "@/components/admin/pbl/PblPathPanel.vue";
import PblPromptPanel from "@/components/admin/pbl/PblPromptPanel.vue";
import PblSettingsPanel from "@/components/admin/pbl/PblSettingsPanel.vue";
import PblSourcePanel from "@/components/admin/pbl/PblSourcePanel.vue";
import PblStudioPanel from "@/components/admin/pbl/PblStudioPanel.vue";
import PblTakedownPanel from "@/components/admin/pbl/PblTakedownPanel.vue";
import "@/styles/pbl-admin.css";

type TabKey =
  | "overview"
  | "micros"
  | "sources"
  | "drafts"
  | "studio"
  | "paths"
  | "prompts"
  | "settings"
  | "transfer"
  | "takedowns";

const TABS: { key: TabKey; label: string }[] = [
  { key: "overview", label: "试点总览" },
  { key: "micros", label: "微项目" },
  { key: "sources", label: "内容源" },
  { key: "drafts", label: "AI 拆解草稿" },
  { key: "studio", label: "AI 课程工作室" },
  { key: "paths", label: "学习路径" },
  { key: "prompts", label: "教练提示词" },
  { key: "settings", label: "模型与权限" },
  { key: "transfer", label: "导入与导出" },
  { key: "takedowns", label: "版权投诉" },
];

const active = ref<TabKey>("overview");
const meta = ref<PblMeta | null>(null);
const loading = ref(true);
const error = ref("");
const incomingDraft = ref<{ pack: PblMicroPack; nonce: number } | null>(null);
let draftNonce = 0;

const pendingMicros = computed(() => meta.value?.counts.pending ?? 0);

function tabCount(key: TabKey): number | null {
  if (!meta.value) return null;
  if (key === "micros") return meta.value.counts.pending;
  if (key === "sources") return meta.value.sources_pending;
  if (key === "takedowns") return meta.value.cases_open;
  return null;
}

function selectTab(key: TabKey): void {
  active.value = key;
}

async function refreshMeta(): Promise<void> {
  try {
    meta.value = await getPblMeta();
    error.value = "";
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

function openDraft(pack: PblMicroPack): void {
  incomingDraft.value = { pack: JSON.parse(JSON.stringify(pack)) as PblMicroPack, nonce: ++draftNonce };
  active.value = "micros";
}

onMounted(refreshMeta);
</script>

<template>
  <div class="pblx">
    <header class="pblx-hero">
      <div>
        <p class="pblx-mono pblx-muted" data-test="pbl-format">
          FLUTE · PBL 内容工作台<template v-if="meta"> · {{ meta.format }}</template>
        </p>
        <h1>让一个好问题，走到学生面前。</h1>
        <p class="pblx-hero__lead">
          从登记出处、编辑三幕到人工审核，内容只在这里进入平台。导入、AI 草稿与修改都会先停在待审核；
          正式发布前，学生端看不到它。
        </p>
      </div>
      <div v-if="meta" class="pblx-hero__signals" aria-label="待处理事项">
        <button
          type="button"
          class="pblx-signal"
          data-test="pbl-signal-micros"
          @click="selectTab('micros')"
        >
          <strong>{{ pendingMicros }}</strong>
          <span>个微项目待审核</span>
        </button>
        <button
          type="button"
          class="pblx-signal"
          data-test="pbl-signal-sources"
          @click="selectTab('sources')"
        >
          <strong>{{ meta.sources_pending }}</strong>
          <span>个内容源待审核</span>
        </button>
        <button
          type="button"
          class="pblx-signal"
          data-test="pbl-signal-cases"
          @click="selectTab('takedowns')"
        >
          <strong>{{ meta.cases_open }}</strong>
          <span>件版权投诉未结</span>
        </button>
      </div>
    </header>

    <div v-if="loading" class="pblx-loading" role="status">
      <span class="pblx-spinner" aria-hidden="true" />
      正在打开内容工作台…
    </div>
    <div v-else-if="error && !meta" class="pblx-empty" role="alert">
      <strong>内容工作台没有加载出来</strong>
      <span>{{ error }}</span>
      <button type="button" class="pblx-btn" data-test="pbl-meta-retry" @click="refreshMeta">
        再试一次
      </button>
    </div>
    <template v-else-if="meta">
      <p v-if="error" class="pblx-notice pblx-notice--warning" role="alert">
        顶部计数刷新失败：{{ error }}。当前列表仍可使用。
      </p>
      <nav class="pblx-tabs" role="tablist" aria-label="PBL 管理分区">
        <button
          v-for="tab in TABS"
          :id="`pbl-tab-${tab.key}`"
          :key="tab.key"
          type="button"
          role="tab"
          class="pblx-tab"
          :aria-selected="active === tab.key"
          :aria-controls="`pbl-panel-${tab.key}`"
          :data-test="`pbl-tab-${tab.key}`"
          @click="selectTab(tab.key)"
        >
          {{ tab.label }}
          <span
            v-if="tabCount(tab.key) !== null"
            class="pblx-tab__count"
            :aria-label="`${tabCount(tab.key)} 项待处理`"
          >
            {{ tabCount(tab.key) }}
          </span>
        </button>
      </nav>

      <section
        :id="`pbl-panel-${active}`"
        role="tabpanel"
        :aria-labelledby="`pbl-tab-${active}`"
        tabindex="0"
      >
        <PblOverview v-if="active === 'overview'" :meta="meta" @open-tab="selectTab" />
        <PblMicroPanel
          v-else-if="active === 'micros'"
          :meta="meta"
          :incoming-draft="incomingDraft"
          @draft-consumed="incomingDraft = null"
          @changed="refreshMeta"
        />
        <PblSourcePanel
          v-else-if="active === 'sources'"
          :meta="meta"
          @changed="refreshMeta"
        />
        <PblDraftPanel
          v-else-if="active === 'drafts'"
          :meta="meta"
          @edit="openDraft"
          @changed="refreshMeta"
        />
        <PblStudioPanel
          v-else-if="active === 'studio'"
          @saved="refreshMeta"
        />
        <PblPathPanel v-else-if="active === 'paths'" @changed="refreshMeta" />
        <PblPromptPanel v-else-if="active === 'prompts'" @changed="refreshMeta" />
        <PblSettingsPanel v-else-if="active === 'settings'" />
        <PblImportPanel
          v-else-if="active === 'transfer'"
          :meta="meta"
          @changed="refreshMeta"
        />
        <PblTakedownPanel
          v-else-if="active === 'takedowns'"
          @changed="refreshMeta"
        />
      </section>
    </template>
  </div>
</template>
