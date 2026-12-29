<script setup lang="ts">
/**
 * V2.1.2（需求6「做」/PBL）：项目工作台。
 *
 * 视觉方案 §5.3 的落地：三栏＝左卡点清单（窄栏）/中工程画布（表面B，
 * 30px 点阵）/右项目日志＋AI 教练栏（--w-project-rail，可折叠）。
 * 画布是结构化卡片流而非自由白板：每个卡点一张卡，内嵌演算区（复用
 * LatexStepEditor 与公式管线）与引用 chip；卡状态左边线复用 callout
 * 语法（琥珀待解决/蓝求助中/绿已解决），学生零学习成本。
 *
 * V2.5.0：项目本按账号同步（离线仍写本机缓存），可导出/导入备份；卡点教练
 * 复用现有 AI 网关围绕当前草稿追问，回答里的好想法可收成 AI 想法卡进入画板。
 * 防泄露纪律同样生效：卡点卡不预置标准解法，AI 提示也不是标准答案。
 *
 * 滚动纪律：外壳锁定＋页面自滚动（height:100%; overflow-y:auto;
 * overscroll-behavior:contain），底部留 env(safe-area-inset-bottom)。
 * 断点只用既有 900/640：≤900 右栏折叠为抽屉，≤640 左栏变横向 chip 条。
 */
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";

import EmptyState from "@/components/common/EmptyState.vue";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import ProjectBookDialog from "@/components/project/ProjectBookDialog.vue";
import ProjectCoachPanel from "@/components/project/ProjectCoachPanel.vue";
import LatexStepEditor from "@/components/solve/LatexStepEditor.vue";
import { useAuthStore } from "@/stores/auth";
import {
  BLOCKER_STATUS_LABELS,
  useProjectStore,
  type BlockerStatus,
  type ProjectBlocker,
} from "@/stores/project";

const store = useProjectStore();
const route = useRoute();
const auth = useAuthStore();

/* ---------------- 项目选择与新建 ---------------- */

/** 新建项目表单开关（空态按钮与顶栏「新建项目」共用）。 */
const creating = ref(false);
const draftTitle = ref("");
const draftSource = ref("");

function openCreate(): void {
  creating.value = true;
  draftTitle.value = "";
  draftSource.value = "";
}

function submitCreate(): void {
  const id = store.createProject(draftTitle.value, draftSource.value);
  if (!id) return;
  creating.value = false;
}

function cancelCreate(): void {
  creating.value = false;
}

const hasProjects = computed(() => store.projects.length > 0);
const project = computed(() => store.activeProject);

/* ---------------- 项目本管理（v2.4.0） ---------------- */

const bookOpen = ref(false);
const bookTrigger = ref<HTMLButtonElement | null>(null);

function setBookOpen(open: boolean): void {
  bookOpen.value = open;
  if (!open) void nextTick(() => bookTrigger.value?.focus());
}

function selectBook(id: string): void {
  store.selectProject(id);
  setBookOpen(false);
}

function deleteBook(id: string): void {
  store.removeProject(id);
  // Store selects the next remaining project (or null). Closing after the last
  // deletion lets the empty state take over without a dangling dialog.
  if (store.projects.length === 0) setBookOpen(false);
}

/* ---------------- 卡点 ---------------- */

const addingBlocker = ref(false);
const blockerTitle = ref("");
const blockerSource = ref("");

function submitBlocker(): void {
  const pid = store.activeProjectId;
  if (!pid) return;
  const id = store.addBlocker(pid, blockerTitle.value, blockerSource.value);
  if (!id) return;
  addingBlocker.value = false;
  blockerTitle.value = "";
  blockerSource.value = "";
}

/** 演算区 v-model：写回 store（随写随存）。 */
function workModel(blocker: ProjectBlocker) {
  return computed({
    get: () => blocker.work,
    set: (value: string) => {
      const pid = store.activeProjectId;
      if (pid) store.updateBlockerWork(pid, blocker.id, value);
    },
  });
}

function onNextInput(blocker: ProjectBlocker, event: Event): void {
  const pid = store.activeProjectId;
  if (pid) store.updateBlockerNextStep(pid, blocker.id, (event.target as HTMLInputElement).value);
}

function setStatus(blocker: ProjectBlocker, status: BlockerStatus): void {
  const pid = store.activeProjectId;
  if (pid) store.setBlockerStatus(pid, blocker.id, status);
}

/** 引用 chip：手动填写「知识点 · 书名」，后续接图谱/笔记引用。 */
const refDraft = ref<Record<string, string>>({});

function submitRef(blocker: ProjectBlocker): void {
  const pid = store.activeProjectId;
  if (!pid) return;
  store.addRef(pid, blocker.id, refDraft.value[blocker.id] ?? "");
  refDraft.value[blocker.id] = "";
}

function removeRef(blocker: ProjectBlocker, index: number): void {
  const pid = store.activeProjectId;
  if (pid) store.removeRef(pid, blocker.id, index);
}

function removeBlocker(blocker: ProjectBlocker): void {
  const pid = store.activeProjectId;
  if (pid) store.removeBlocker(pid, blocker.id);
}

/* ---------------- 右栏（日志＋AI 教练） ---------------- */

const railOpen = ref(true);

function toggleRail(): void {
  railOpen.value = !railOpen.value;
}

/** 日志倒序：最新在上。 */
const logEntries = computed(() => [...(project.value?.log ?? [])].reverse());

function logTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return `${d.getMonth() + 1}月${d.getDate()}日 ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

/* ---------------- v2.5.0：账号同步、导出备份、卡点教练 ---------------- */

const initialCloudLoading = computed(
  () =>
    !!auth.user?.id &&
    store.cloudRevision === null &&
    (store.cloudState === "local" || store.cloudState === "syncing") &&
    store.projects.length === 0,
);

// ReaderLayout owns the initial per-account load. When returning to this view
// after the first load, refresh once to pick up edits made on another device.
watch(
  () => auth.user?.id,
  (id) => {
    if (!id) return;
    store.prepareAccount(id);
    if (store.cloudRevision !== null) void store.loadFromCloud(id);
  },
  { immediate: true },
);

const syncLabel = computed(() => {
  switch (store.cloudState) {
    case "syncing":
      return "正在同步到账号…";
    case "synced":
      return "已同步到账号";
    case "offline":
      return "离线：更改已保存在本机";
    case "conflict":
      return "云端与本机都有新更改";
    case "error":
      return "同步未完成：更改仍在本机";
    default:
      return "仅保存在本机";
  }
});

const syncMessage = ref("");
const syncMessageIsError = ref(false);
const importInput = ref<HTMLInputElement | null>(null);

function exportProjects(): void {
  if (!store.projects.length) return;
  const blob = new Blob([store.exportBackup()], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  const stamp = new Date().toISOString().slice(0, 10).replace(/-/g, "");
  anchor.href = url;
  anchor.download = `flute-project-book-${stamp}.json`;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
  syncMessageIsError.value = false;
  syncMessage.value = `已导出 ${store.projects.length} 个项目（含卡点演算和 AI 想法卡）。`;
}

function pickImport(): void {
  importInput.value?.click();
}

async function onImportFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  try {
    if (file.size > 2 * 1024 * 1024) throw new Error("备份文件超过 2MB，请检查是否选对了文件");
    const result = store.importBackup(await file.text());
    syncMessageIsError.value = false;
    syncMessage.value = `已导入 ${result.total} 个项目：新增 ${result.added} 个，按备份更新 ${result.updated} 个；其他本机项目保留。`;
  } catch (err) {
    syncMessageIsError.value = true;
    syncMessage.value = err instanceof Error ? err.message : "导入失败，请检查备份文件";
  } finally {
    input.value = "";
  }
}

function retrySync(): void {
  void store.retryCloudSync();
}

function resolveConflict(choice: "cloud" | "local"): void {
  void store.resolveCloudConflict(choice);
}

const coachBlocker = computed<ProjectBlocker | null>(() => {
  const current = project.value;
  if (!current) return null;
  return (
    current.blockers.find((item) => item.id === store.activeBlockerId) ??
    current.blockers.find((item) => item.status !== "resolved") ??
    current.blockers[0] ??
    null
  );
});

function saveCoachIdea(payload: { content: string; blockerId: string }): void {
  const pid = store.activeProjectId;
  if (!pid) return;
  const id = store.addIdea(pid, payload);
  if (id) {
    syncMessageIsError.value = false;
    syncMessage.value = "已把这条 AI 想法收进画板，你可以继续编辑卡点或把它设为下一步。";
  }
}

function useIdea(ideaId: string): void {
  const pid = store.activeProjectId;
  if (pid && store.useIdeaAsNextStep(pid, ideaId)) {
    syncMessageIsError.value = false;
    syncMessage.value = "已把想法设为关联卡点的下一步。";
  }
}

function removeIdea(ideaId: string): void {
  const pid = store.activeProjectId;
  if (pid) store.removeIdea(pid, ideaId);
}

onMounted(() => {
  // 深链 ?project=<id>（首页项目条带参直达）。
  const q = route.query.project;
  if (typeof q === "string" && q) store.selectProject(q);
});
</script>

<template>
  <div class="project">
    <!-- 无项目：空态＋新建入口（EmptyState 统一空态规范）。 -->
    <div v-if="!hasProjects && !creating && !initialCloudLoading" class="project__empty">
      <EmptyState
        variant="empty"
        title="还没有项目"
        description="围绕一个真实问题开工：把卡住你的地方记成卡点，边做边查知识库，AI 陪你一步步推进。"
      >
        <template #action>
          <button
            class="project__btn project__btn--primary"
            type="button"
            data-test="project-create-empty"
            @click="openCreate"
          >
            新建一个项目
          </button>
          <button class="project__btn" type="button" data-test="backup-import-empty" @click="pickImport">
            导入备份
          </button>
        </template>
      </EmptyState>
    </div>

    <div v-if="initialCloudLoading" class="project__sync-loading" data-test="project-sync-loading">
      <span class="project__sync-spinner" aria-hidden="true" />
      正在载入你账号里的项目本…
    </div>

    <!-- 新建项目表单（空态与顶栏入口共用）。 -->
    <div v-if="creating" class="project__create" data-test="project-create-form">
      <h2 class="project__create-title">新建项目</h2>
      <label class="project__field">
        <span class="project__field-label">项目名称</span>
        <input
          v-model="draftTitle"
          class="project__input"
          type="text"
          maxlength="40"
          placeholder="例如：电赛电源设计"
          data-test="project-title-input"
        />
      </label>
      <label class="project__field">
        <span class="project__field-label">来源场景（可选）</span>
        <input
          v-model="draftSource"
          class="project__input"
          type="text"
          maxlength="40"
          placeholder="例如：电赛·电源纹波"
          data-test="project-source-input"
        />
      </label>
      <div class="project__create-actions">
        <button class="project__btn" type="button" data-test="project-create-cancel" @click="cancelCreate">
          取消
        </button>
        <button
          class="project__btn project__btn--primary"
          type="button"
          :disabled="!draftTitle.trim()"
          data-test="project-create-submit"
          @click="submitCreate"
        >
          创建项目
        </button>
      </div>
    </div>

    <!-- 三栏工作台：左清单 / 中画布 / 右日志。 -->
    <div v-if="hasProjects && project" class="project__work">
      <header class="project__head">
        <h1 class="project__title">
          <button
            ref="bookTrigger"
            type="button"
            class="project__switch project__book-trigger"
            aria-haspopup="dialog"
            :aria-expanded="bookOpen"
            data-test="project-switch"
            @click="bookOpen = true"
          >
            <span class="project__book-name">{{ project.title }}</span>
            <span class="project__book-meta">我的项目本 · {{ store.projects.length }}</span>
            <svg viewBox="0 0 12 12" width="11" height="11" fill="none" aria-hidden="true">
              <path d="m2.5 4.5 3.5 3.5 3.5-3.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </h1>
        <span v-if="project.source" class="project__source">{{ project.source }}</span>
        <span class="project__head-spacer" />
        <button class="project__btn" type="button" data-test="project-new" @click="openCreate">
          新建项目
        </button>
        <button
          class="project__btn project__rail-toggle"
          type="button"
          :aria-expanded="railOpen"
          data-test="project-rail-toggle"
          @click="toggleRail"
        >
          {{ railOpen ? "收起助手" : "项目助手" }}
        </button>
      </header>

      <section class="project__syncbar" aria-label="项目本同步与备份">
        <span class="project__sync-state" :class="`project__sync-state--${store.cloudState}`">
          <i aria-hidden="true" />{{ syncLabel }}
        </span>
        <span
          v-if="syncMessage"
          class="project__sync-message"
          :class="{ 'project__sync-message--error': syncMessageIsError }"
          role="status"
        >
          {{ syncMessage }}
        </span>
        <span class="project__head-spacer" />
        <button
          v-if="store.cloudState === 'offline' || store.cloudState === 'error'"
          class="project__btn project__btn--small"
          type="button"
          data-test="project-sync-retry"
          @click="retrySync"
        >
          重试同步
        </button>
        <button
          class="project__btn project__btn--small"
          type="button"
          data-test="project-export"
          @click="exportProjects"
        >
          导出备份
        </button>
        <button
          class="project__btn project__btn--small"
          type="button"
          data-test="project-import"
          @click="pickImport"
        >
          导入备份
        </button>
      </section>

      <section
        v-if="store.cloudState === 'conflict' && store.cloudConflict"
        class="project__conflict"
        role="alert"
        data-test="project-sync-conflict"
      >
        <div class="project__conflict-copy">
          <strong>云端和这台设备都有新更改，需要你选一下</strong>
          <p>
            云端项目本版本 {{ store.cloudConflict.revision }}，本机也有尚未上传的修改。
            这里不会自动覆盖：选择云端会丢弃本机这些修改；选择本机会用本机内容覆盖云端。
          </p>
        </div>
        <button
          class="project__btn project__btn--small"
          type="button"
          data-test="project-conflict-cloud"
          @click="resolveConflict('cloud')"
        >
          使用云端版本
        </button>
        <button
          class="project__btn project__btn--small project__btn--primary"
          type="button"
          data-test="project-conflict-local"
          @click="resolveConflict('local')"
        >
          用本机版本覆盖云端
        </button>
      </section>

      <div class="project__body">
        <!-- 左栏：卡点清单（≤640 变顶部横向 chip 条）。 -->
        <nav class="project__list" aria-label="卡点清单">
          <button
            v-for="b in project.blockers"
            :key="b.id"
            class="project__list-item"
            :class="[
              `project__list-item--${b.status}`,
              { 'project__list-item--active': store.activeBlockerId === b.id },
            ]"
            type="button"
            :data-test="`project-list-item-${b.id}`"
            @click="store.selectBlocker(b.id)"
          >
            <span class="project__list-dot" aria-hidden="true" />
            <span class="project__list-title">{{ b.title }}</span>
            <span class="project__list-status">{{ BLOCKER_STATUS_LABELS[b.status] }}</span>
          </button>
          <button
            class="project__list-add"
            type="button"
            data-test="project-add-blocker"
            @click="addingBlocker = true"
          >
            ＋ 新建卡点
          </button>
        </nav>

        <!-- 中栏：工程画布（表面B，30px 点阵），结构化卡片流。 -->
        <main class="project__canvas" data-test="project-canvas">
          <div v-if="addingBlocker" class="project__blocker-form" data-test="blocker-form">
            <input
              v-model="blockerTitle"
              class="project__input"
              type="text"
              maxlength="60"
              placeholder="卡住你的问题，例如：输出纹波压不下来"
              data-test="blocker-title-input"
            />
            <input
              v-model="blockerSource"
              class="project__input"
              type="text"
              maxlength="40"
              placeholder="来源场景（可选），例如：电赛·电源纹波"
              data-test="blocker-source-input"
            />
            <div class="project__create-actions">
              <button class="project__btn" type="button" @click="addingBlocker = false">取消</button>
              <button
                class="project__btn project__btn--primary"
                type="button"
                :disabled="!blockerTitle.trim()"
                data-test="blocker-create-submit"
                @click="submitBlocker"
              >
                记下卡点
              </button>
            </div>
          </div>

          <EmptyState
            v-if="!project.blockers.length && !addingBlocker"
            variant="empty"
            title="先记下第一个卡点"
            description="把真实问题里卡住你的那一步写下来，演算、查资料、逐个推进。"
          >
            <template #action>
              <button
                class="project__btn project__btn--primary"
                type="button"
                data-test="blocker-create-empty"
                @click="addingBlocker = true"
              >
                新建卡点
              </button>
            </template>
          </EmptyState>

          <article
            v-for="b in project.blockers"
            :key="b.id"
            class="project-card"
            :class="`project-card--${b.status}`"
            :data-test="`project-card-${b.id}`"
          >
            <header class="project-card__head">
              <span v-if="b.source" class="project-card__source">{{ b.source }}</span>
              <h2 class="project-card__title">{{ b.title }}</h2>
              <span class="project-card__status">{{ BLOCKER_STATUS_LABELS[b.status] }}</span>
            </header>

            <div class="project-card__editor">
              <LatexStepEditor
                :model-value="workModel(b).value"
                placeholder="写下你的演算；不会写公式就用中文写思路，AI 能看懂…"
                @update:model-value="workModel(b).value = $event"
              />
            </div>

            <label class="project-card__next">
              <span class="project-card__next-label">下一步</span>
              <input
                class="project__input"
                type="text"
                maxlength="80"
                :value="b.nextStep"
                placeholder="接下来打算做什么"
                :data-test="`blocker-next-${b.id}`"
                @input="onNextInput(b, $event)"
              />
            </label>

            <div class="project-card__refs">
              <span
                v-for="(r, i) in b.refs"
                :key="`${r}-${i}`"
                class="project-card__ref"
              >
                {{ r }}
                <button
                  class="project-card__ref-x"
                  type="button"
                  :aria-label="`移除引用 ${r}`"
                  @click="removeRef(b, i)"
                >
                  ×
                </button>
              </span>
              <input
                v-model="refDraft[b.id]"
                class="project__input project-card__ref-input"
                type="text"
                maxlength="60"
                placeholder="引用知识点，如：纹波电流 · 电力电子"
                :data-test="`blocker-ref-input-${b.id}`"
                @keyup.enter="submitRef(b)"
              />
              <button
                class="project__btn project__btn--small"
                type="button"
                :data-test="`blocker-ref-add-${b.id}`"
                @click="submitRef(b)"
              >
                引用
              </button>
            </div>

            <footer class="project-card__actions">
              <button
                v-if="b.status === 'open'"
                class="project__btn project__btn--ask"
                type="button"
                data-test="blocker-ask"
                @click="setStatus(b, 'asking')"
              >
                求助中
              </button>
              <button
                v-if="b.status !== 'resolved'"
                class="project__btn project__btn--resolve"
                type="button"
                data-test="blocker-resolve"
                @click="setStatus(b, 'resolved')"
              >
                标记已解决
              </button>
              <button
                v-if="b.status === 'resolved'"
                class="project__btn"
                type="button"
                data-test="blocker-reopen"
                @click="setStatus(b, 'open')"
              >
                重新打开
              </button>
              <span class="project__head-spacer" />
              <button
                class="project__btn project__btn--danger-ghost"
                type="button"
                :data-test="`blocker-remove-${b.id}`"
                @click="removeBlocker(b)"
              >
                移除卡点
              </button>
            </footer>
          </article>

          <article
            v-for="idea in project.ideas"
            :key="idea.id"
            class="project-card project-card--idea"
            :data-test="`project-idea-${idea.id}`"
          >
            <header class="project-card__head">
              <span class="project-card__source">AI 想法</span>
              <h2 class="project-card__title">{{ idea.title }}</h2>
              <span class="project-card__status">想法卡</span>
            </header>
            <div class="project-idea__body">
              <AiMarkdown :text="idea.content" />
            </div>
            <footer class="project-card__actions">
              <button
                class="project__btn project__btn--ask"
                type="button"
                :data-test="`project-idea-next-${idea.id}`"
                @click="useIdea(idea.id)"
              >
                设为下一步
              </button>
              <span class="project__head-spacer" />
              <button
                class="project__btn project__btn--danger-ghost"
                type="button"
                :data-test="`project-idea-remove-${idea.id}`"
                @click="removeIdea(idea.id)"
              >
                移除想法
              </button>
            </footer>
          </article>
        </main>

        <!-- 右栏：项目日志＋AI 教练（--w-project-rail，可折叠；≤900 抽屉）。 -->
        <aside
          class="project__rail"
          :class="{ 'project__rail--closed': !railOpen }"
          data-test="project-rail"
        >
          <ProjectCoachPanel
            class="project__coach"
            :project="project"
            :blocker="coachBlocker"
            @save-idea="saveCoachIdea"
          />
          <section class="project__log">
            <h2 class="project__rail-title">项目日志</h2>
            <p v-if="!logEntries.length" class="project__log-empty">还没有记录。</p>
            <ol v-else class="project__log-list">
              <li v-for="e in logEntries" :key="e.id" class="project__log-item">
                <span class="project__log-time">{{ logTime(e.at) }}</span>
                <span class="project__log-text">{{ e.text }}</span>
              </li>
            </ol>
          </section>
        </aside>
      </div>
    </div>

    <ProjectBookDialog
      :open="bookOpen"
      :projects="store.projects"
      :active-id="store.activeProjectId"
      @update:open="setBookOpen"
      @select="selectBook"
      @delete="deleteBook"
    />
    <input
      ref="importInput"
      class="project__file-input"
      type="file"
      accept=".json,application/json"
      tabindex="-1"
      aria-hidden="true"
      data-test="project-import-file"
      @change="onImportFile"
    />
  </div>
</template>

<style scoped>
/* 外壳锁定＋页面自滚动（全站滚动纪律）。 */
.project {
  height: 100%;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--sp-5) var(--sp-5) calc(var(--sp-7) + env(safe-area-inset-bottom, 0px));
}

.project__empty {
  display: grid;
  place-items: center;
  min-height: 60vh;
}

.project__sync-loading {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  min-height: 58vh;
  color: var(--c-text-muted);
  font-size: var(--fs-base);
}

.project__sync-spinner {
  width: 16px;
  height: 16px;
  border: 2px solid var(--c-border-strong);
  border-top-color: var(--c-project);
  border-radius: 50%;
  animation: project-sync-spin 720ms linear infinite;
}

.project__file-input {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  clip-path: inset(50%);
  white-space: nowrap;
  opacity: 0;
  pointer-events: none;
}

/* ---------------- 通用按钮/输入 ---------------- */

.project__btn {
  min-height: 36px;
  padding: 0 var(--sp-4);
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-md);
  background: var(--c-bg-elevated);
  color: var(--c-text);
  font-size: var(--fs-base);
  cursor: pointer;
  transition: background-color 160ms ease, border-color 160ms ease, transform 160ms ease;
}

.project__btn:hover {
  border-color: var(--c-project);
}

.project__btn:active {
  transform: scale(0.96);
}

.project__btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.project__btn--primary {
  border-color: var(--c-project);
  background: var(--c-project);
  color: #fff;
}

.project__btn--primary:hover {
  filter: brightness(1.06);
}

.project__btn--small {
  min-height: 30px;
  padding: 0 var(--sp-3);
  font-size: var(--fs-sm);
}

.project__btn--ask {
  border-color: var(--co-hint-edge);
  color: var(--co-hint-edge);
}

.project__btn--resolve {
  border-color: var(--co-answer-edge);
  color: var(--co-answer-edge);
}

.project__btn--danger-ghost {
  border-color: transparent;
  color: var(--c-text-faint);
}

.project__btn--danger-ghost:hover {
  border-color: var(--c-border-strong);
  color: var(--c-text-muted);
}

.project__input {
  width: 100%;
  min-height: 36px;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-md);
  background: var(--c-bg-elevated);
  color: var(--c-text);
  font-size: var(--fs-base);
}

.project__input:focus {
  outline: none;
  border-color: var(--c-project);
}

/* ---------------- 新建项目表单 ---------------- */

.project__create {
  max-width: 34rem;
  margin: var(--sp-6) auto;
  padding: var(--sp-5);
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: var(--c-bg-elevated);
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  animation: project-pop-in 340ms ease-out;
}

.project__create-title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 640;
}

.project__field {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.project__field-label {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.project__create-actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-3);
}

/* ---------------- 工作台头 ---------------- */

.project__work {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  height: 100%;
}

.project__head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.project__title {
  margin: 0;
  font-size: var(--fs-xl);
  font-weight: 680;
}

.project__switch {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  max-width: 100%;
  min-height: 36px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-md);
  background: var(--c-bg-elevated);
  color: var(--c-text);
  font-family: inherit;
  font-size: var(--fs-base);
  font-weight: 620;
  text-align: left;
  cursor: pointer;
}

.project__book-trigger {
  transition: border-color 200ms ease, background 200ms ease;
}

.project__book-trigger:hover,
.project__book-trigger[aria-expanded="true"] {
  border-color: var(--c-project);
  background: color-mix(in srgb, var(--c-project) 8%, var(--c-bg-elevated));
}

.project__book-trigger:focus-visible {
  outline: 2px solid var(--c-project);
  outline-offset: 2px;
}

.project__book-name {
  overflow: hidden;
  max-width: 24rem;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.project__book-meta {
  flex: none;
  padding: 2px 7px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--c-project) 13%, transparent);
  color: var(--c-project);
  font-size: 11px;
  font-weight: 650;
}

.project__source {
  padding: 2px var(--sp-2);
  border-radius: var(--r-sm);
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  box-shadow: var(--nm-inset-sm);
}

.project__head-spacer {
  flex: 1;
}

/* ---------------- v2.5.0：账号同步条 / 冲突选择 ---------------- */

.project__syncbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 6px 8px 6px 10px;
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  font-size: var(--fs-xs);
  box-shadow: var(--nm-inset-sm);
}

.project__sync-state {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: none;
  color: var(--c-text-muted);
  font-weight: 600;
}

.project__sync-state i {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--c-text-faint);
}

.project__sync-state--synced i {
  background: var(--co-answer-edge);
}

.project__sync-state--syncing i {
  background: var(--co-hint-edge);
  animation: project-sync-pulse 900ms ease-in-out infinite alternate;
}

.project__sync-state--offline i,
.project__sync-state--error i {
  background: var(--c-accent);
}

.project__sync-state--conflict {
  color: var(--co-notice-edge);
}

.project__sync-state--conflict i {
  background: var(--co-notice-edge);
}

.project__sync-message {
  min-width: 0;
  color: var(--c-text-muted);
  line-height: 1.5;
}

.project__sync-message--error {
  color: var(--c-danger);
}

.project__conflict {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--co-notice-edge) 40%, var(--c-border));
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--co-notice-edge) 8%, var(--c-bg-elevated));
}

.project__conflict-copy {
  flex: 1 1 18rem;
  min-width: 0;
}

.project__conflict-copy strong {
  color: var(--c-text);
  font-size: var(--fs-sm);
}

.project__conflict-copy p {
  margin: 3px 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.6;
}

/* ---------------- 三栏 ---------------- */

.project__body {
  display: flex;
  gap: var(--sp-4);
  align-items: stretch;
  min-height: 0;
  flex: 1;
}

.project__list {
  flex: 0 0 220px;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  overflow-y: auto;
  overscroll-behavior: contain;
}

.project__list-item {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elevated);
  color: var(--c-text);
  font-size: var(--fs-sm);
  text-align: left;
  cursor: pointer;
  transition: border-color 160ms ease, background-color 160ms ease;
}

.project__list-item--active {
  border-color: var(--c-project);
  background: var(--c-project-soft);
}

.project__list-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: none;
}

.project__list-item--open .project__list-dot {
  background: var(--co-notice-edge);
}

.project__list-item--asking .project__list-dot {
  background: var(--co-hint-edge);
}

.project__list-item--resolved .project__list-dot {
  background: var(--co-answer-edge);
}

.project__list-title {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.project__list-status {
  flex: none;
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
}

.project__list-add {
  padding: var(--sp-2) var(--sp-3);
  border: 1px dashed var(--c-border-strong);
  border-radius: var(--r-md);
  background: transparent;
  color: var(--c-project);
  font-size: var(--fs-sm);
  cursor: pointer;
}

/* 中栏画布：表面B 米色点纸，点阵放大到 30px 档（工程坐标纸）。 */
.project__canvas {
  flex: 1;
  min-width: 0;
  padding: var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background-color: var(--c-paper-bg);
  background-image: radial-gradient(var(--c-paper-dot) 1px, transparent 1.4px);
  background-size: var(--paper-dot-gap-canvas) var(--paper-dot-gap-canvas);
  overflow-y: auto;
  overscroll-behavior: contain;
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  padding-bottom: calc(var(--sp-6) + env(safe-area-inset-bottom, 0px));
}

.project__blocker-form {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elevated);
}

/* ---------------- 卡点卡（callout 边线语法） ---------------- */

.project-card {
  border: 1px solid var(--c-border);
  border-left: 4px solid var(--co-notice-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elevated);
  padding: var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  animation: project-pop-in 340ms ease-out;
}

.project-card--asking {
  border-left-color: var(--co-hint-edge);
}

.project-card--resolved {
  border-left-color: var(--co-answer-edge);
}

.project-card--idea {
  border-left-color: var(--c-project);
  background:
    linear-gradient(
      135deg,
      color-mix(in srgb, var(--c-project) 7%, var(--c-bg-elevated)),
      var(--c-bg-elevated) 42%
    );
}

.project-card--idea .project-card__status {
  color: var(--c-project);
  font-weight: 650;
}

.project-idea__body {
  min-width: 0;
  color: var(--c-text);
  font-size: var(--fs-base);
  line-height: 1.75;
  overflow-wrap: anywhere;
}

.project-idea__body :deep(.ai-md) {
  line-height: 1.75;
}

.project-idea__body :deep(.ai-md > :last-child) {
  margin-bottom: 0;
}

.project-card__head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.project-card__source {
  padding: 2px var(--sp-2);
  border-radius: var(--r-sm);
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  box-shadow: var(--nm-inset-sm);
}

.project-card__title {
  margin: 0;
  flex: 1;
  font-size: var(--fs-lg);
  font-weight: 640;
}

.project-card__status {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.project-card--open .project-card__status {
  color: var(--co-notice-edge);
}

.project-card--asking .project-card__status {
  color: var(--co-hint-edge);
}

.project-card--resolved .project-card__status {
  color: var(--co-answer-edge);
}

.project-card__next {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
}

.project-card__next-label {
  flex: none;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.project-card__refs {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.project-card__ref {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  padding: 2px var(--sp-2);
  border: 1px solid var(--c-project);
  border-radius: 999px;
  background: var(--c-project-soft);
  color: var(--c-project);
  font-size: var(--fs-sm);
}

.project-card__ref-x {
  border: none;
  background: transparent;
  color: inherit;
  cursor: pointer;
  font-size: var(--fs-base);
  line-height: 1;
  padding: 0 2px;
}

.project-card__ref-input {
  flex: 1;
  min-width: 12rem;
}

.project-card__actions {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

/* ---------------- 右栏：日志＋AI 教练 ---------------- */

.project__rail {
  flex: 0 0 var(--w-project-rail);
  width: var(--w-project-rail);
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  overflow-y: auto;
  overscroll-behavior: contain;
  transition: flex-basis 200ms ease, width 200ms ease, opacity 200ms ease;
}

.project__rail--closed {
  flex-basis: 0;
  width: 0;
  opacity: 0;
  overflow: hidden;
  pointer-events: none;
}

.project__rail-title {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-base);
  font-weight: 640;
}

.project__coach {
  padding: var(--sp-4);
  border: 1px solid var(--c-project);
  border-radius: var(--r-md);
  background: var(--c-project-soft);
}

.project__coach-note {
  margin: 0;
  font-size: var(--fs-sm);
  line-height: 1.7;
  color: var(--c-text-muted);
}

.project__log {
  padding: var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elevated);
}

.project__log-empty {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-faint);
}

.project__log-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.project__log-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.project__log-time {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.project__log-text {
  font-size: var(--fs-sm);
  line-height: 1.6;
}

/* ---------------- 动效规范：340ms 进入 / 200ms 离开 ---------------- */

@keyframes project-pop-in {
  from {
    opacity: 0;
    transform: scale(0.92);
  }
  to {
    opacity: 1;
    transform: scale(1);
  }
}

@keyframes project-sync-spin {
  to {
    transform: rotate(360deg);
  }
}

@keyframes project-sync-pulse {
  from {
    opacity: 0.35;
  }
  to {
    opacity: 1;
  }
}

/* ---------------- 平板/手机（既有断点，不新增第四档） ---------------- */

@media (max-width: 900px) {
  /* 右栏折叠为抽屉：默认收起，点「项目日志」覆盖展开。 */
  .project__rail {
    position: fixed;
    top: 0;
    right: 0;
    bottom: 0;
    z-index: calc(var(--z-overlay) + 40);
    width: min(var(--w-project-rail), 86vw);
    flex-basis: auto;
    padding: var(--sp-4);
    background: var(--c-bg-elevated);
    border-left: 1px solid var(--c-border);
    box-shadow: var(--shadow-lg, 0 8px 32px rgb(0 0 0 / 0.18));
    transform: translateX(0);
    transition: transform 200ms ease, opacity 200ms ease;
  }

  .project__rail--closed {
    width: min(var(--w-project-rail), 86vw);
    flex-basis: auto;
    opacity: 1;
    transform: translateX(105%);
    pointer-events: none;
  }
}

@media (max-width: 640px) {
  .project {
    padding: var(--sp-3) var(--sp-3) calc(var(--sp-6) + env(safe-area-inset-bottom, 0px));
  }

  .project__body {
    flex-direction: column;
  }

  /* 左栏变顶部横向滚动 chip 条；画布卡片单列。 */
  .project__list {
    flex: none;
    flex-direction: row;
    overflow-x: auto;
    overflow-y: hidden;
    padding-bottom: var(--sp-1);
  }

  .project__list-item {
    flex: none;
    max-width: 14rem;
  }

  .project__list-add {
    flex: none;
  }

  .project__canvas {
    padding: var(--sp-3);
  }
}

/* 触控：主操作按钮 ≥44px（全站规范）。 */
@media (pointer: coarse) {
  .project__btn,
  .project__list-item,
  .project__list-add,
  .project__input,
  .project__switch {
    min-height: 44px;
  }
}

/* reduced-motion：全部 scale/位移动效关闭。 */
@media (prefers-reduced-motion: reduce) {
  .project__create,
  .project-card,
  .project__sync-spinner,
  .project__sync-state--syncing i {
    animation: none;
  }

  .project__btn:active {
    transform: none;
  }

  .project__rail,
  .project__rail--closed {
    transition: none;
  }
}
</style>
