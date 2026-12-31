<script setup lang="ts">
/**
 * 「我的学习」（v3.3.0）：费曼对话树是主体，其余只留能指导下一步的内容。
 *
 * 从上到下：统计一行 → 我的费曼学习树（左树右对话，可直接在这里继续追问）→ 今日待复习
 * （没掌握的知识点，点一下就到对应的分叉）→ 章节表现 → 已掌握 / 改版前记录（折叠）。
 *
 * 数据每次进入实时聚合，前端不缓存（C2 / C8）；一律按书查看，跨书混算没有意义。
 */
import { NButton, NSelect, NSpin } from "naive-ui";
import { computed, nextTick, onMounted, ref, watch } from "vue";

import { toApiError } from "@/api/client";
import { isNotesSlug } from "@/utils/noteText";
import {
  signedExportUrl,
  fetchAnswerHistory,
  fetchDashboard,
  fetchOverallStats,
  listFeynmanSessions,
  purgeLearningData,
  type AnswerHistoryItem,
  type Dashboard,
  type DashboardWeakness,
  type FeynmanSummary,
  type OverallStats,
} from "@/api/feynman";
import FeynmanTalk from "@/components/ai/FeynmanTalk.vue";
import FeynmanTree from "@/components/ai/FeynmanTree.vue";
import DetachedDataPanel from "@/components/common/DetachedDataPanel.vue";
import EmptyState from "@/components/common/EmptyState.vue";
import { useReaderStore } from "@/stores/reader";
import { useViewport } from "@/composables/useViewport";
import { useFeynmanStore } from "@/stores/feynman";
import { legacyNodes } from "@/utils/feynmanTree";
import { zhLevel, zhStatus } from "@/utils/zhLabels";

const store = useReaderStore();
const feynman = useFeynmanStore();

const slug = ref<string | null>(null);
const dashboard = ref<Dashboard | null>(null);
const trees = ref<FeynmanSummary[]>([]);
const loading = ref(false);
const errorMsg = ref<string | null>(null);
/** 清空进行中标记（防连点造成两次删除请求）。 */
const purging = ref(false);
/** 二次确认框的显隐。 */
const confirming = ref(false);

/**
 * 跨书总统计（v1.2.4）：与选哪本书无关，挂载时拉一次；清空成功后刷新。
 * 失败静默隐藏统计条——它是增强信息，不该把按书看板一起拖进错误态。
 */
const overall = ref<OverallStats | null>(null);
async function loadOverall(): Promise<void> {
  try {
    overall.value = await fetchOverallStats();
  } catch {
    overall.value = null;
  }
}

/** 历史弹层：从统计行打开，分页看过去答过的题与自己的答案。 */
const historyOpen = ref(false);
const historyLoading = ref(false);
const historyItems = ref<AnswerHistoryItem[]>([]);
const historyTotal = ref(0);
const historyPage = ref(1);
/** 与 api 层 fetchAnswerHistory 的默认页大小一致（后端默认 20）。 */
const HISTORY_PAGE_SIZE = 20;
/** 弹层过滤口径：all=全部；correct/wrong 只过滤**当前页**（后端无 filter 参数）。 */
const historyFilter = ref<"all" | "correct" | "wrong">("all");
const historyError = ref<string | null>(null);

const historyShown = computed(() => {
  if (historyFilter.value === "all") return historyItems.value;
  const want = historyFilter.value === "correct";
  return historyItems.value.filter((item) => item.correct === want);
});
const historyHasPrev = computed(() => historyPage.value > 1);
const historyHasNext = computed(
  () => historyPage.value * HISTORY_PAGE_SIZE < historyTotal.value,
);

async function loadHistoryPage(): Promise<void> {
  historyLoading.value = true;
  historyError.value = null;
  try {
    const out = await fetchAnswerHistory(historyPage.value);
    historyItems.value = out.items;
    historyTotal.value = out.total;
  } catch (err) {
    historyError.value = toApiError(err).message;
  } finally {
    historyLoading.value = false;
  }
}

const HISTORY_FILTERS = { all: "全部", correct: "答对", wrong: "答错" } as const;

function openHistory(): void {
  historyFilter.value = "all";
  historyPage.value = 1;
  historyOpen.value = true;
  void loadHistoryPage();
}

function historyPrev(): void {
  if (!historyHasPrev.value || historyLoading.value) return;
  historyPage.value -= 1;
  void loadHistoryPage();
}

function historyNext(): void {
  if (!historyHasNext.value || historyLoading.value) return;
  historyPage.value += 1;
  void loadHistoryPage();
}

function closeHistory(): void {
  historyOpen.value = false;
}

/** 正在右侧展开的那棵树（只认当前这本书的）。 */
const openTree = computed(() =>
  feynman.spaceSlug === slug.value && feynman.status !== "setup" ? feynman.session : null,
);

/** 点开一棵树；nodeId 给定时直接停在那个分叉上。 */
async function showTree(id: string, nodeId: string | null = null): Promise<void> {
  const current = slug.value;
  if (current === null) return;
  await feynman.openSession(current, id, nodeId);
}

/** 小屏上对话在树的下面：点了节点就把对话带进视野，否则像没反应。 */
const { isCompact } = useViewport();
const talkBlock = ref<HTMLElement | null>(null);
function onTreeSelect(id: string): void {
  void feynman.focusOn(id);
  if (isCompact.value) {
    void nextTick(() =>
      talkBlock.value?.scrollIntoView?.({ block: "start", behavior: "smooth" }),
    );
  }
}

/** 从待复习跳到对应分叉，并把树滚进视野。 */
const treeBlock = ref<HTMLElement | null>(null);
async function goToFork(item: DashboardWeakness): Promise<void> {
  if (!item.session_id) return;
  await showTree(item.session_id, item.node_id ?? null);
  (isCompact.value ? talkBlock : treeBlock).value?.scrollIntoView?.({ block: "start", behavior: "smooth" });
}

// 在本页学完一轮、弄懂一个分叉后，列表与统计跟着更新。
watch(
  () => feynman.inFlight,
  (busy, before) => {
    if (before && !busy && openTree.value !== null) void refreshQuietly();
  },
);

function treeDate(value: string | null): string {
  return value ? new Date(value).toLocaleDateString("zh-CN") : "";
}

/** 今日待复习：没掌握的知识点，配上最近一次的问题所在。 */
const reviewItems = computed(() => {
  const detail = new Map((dashboard.value?.weaknesses ?? []).map((w) => [w.concept_name, w]));
  return (dashboard.value?.concepts ?? [])
    .filter((c) => c.status !== "mastered")
    .map((c) => ({ ...c, detail: detail.get(c.concept_name) ?? null }));
});
const mastered = computed(() =>
  (dashboard.value?.concepts ?? []).filter((c) => c.status === "mastered"),
);
const legacy = computed(() =>
  (dashboard.value?.feynman_tracks ?? [])
    .map((track) => ({ track, nodes: legacyNodes(track) }))
    .filter((item) => item.nodes.length > 0),
);

/** 书籍下拉选项。 */
const spaceOptions = computed(() =>
  store.spaces.map((space) => ({ value: space.slug, label: space.name })),
);

/** 正确率展示（后端已算好百分比，这里只负责显示，不重算）。 */
const accuracyText = computed(() => {
  const stats = dashboard.value?.stats;
  if (!stats || stats.total_attempts === 0) {
    return "—";
  }
  return `${stats.accuracy_pct}%`;
});

/** 拉取当前书的看板与费曼树；互不依赖，并发发出。 */
async function load(): Promise<void> {
  const current = slug.value;
  dashboard.value = null;
  trees.value = [];
  if (!current) return;
  loading.value = true;
  errorMsg.value = null;
  try {
    const [board, sessions] = await Promise.all([
      fetchDashboard(current),
      listFeynmanSessions(current),
    ]);
    if (slug.value !== current) return;
    dashboard.value = board;
    trees.value = sessions;
  } catch (err) {
    if (slug.value === current) errorMsg.value = toApiError(err).message;
    return;
  } finally {
    if (slug.value === current) loading.value = false;
  }
  // 从阅读页过来时，正在学的那棵树直接接上；否则展开最近一棵。
  // 面板已关掉的那棵可能是旧镜像，重新取一次。
  const kept = openTree.value;
  if (kept !== null && feynman.status !== "idle") return;
  const id = kept?.id ?? trees.value[0]?.id;
  if (id !== undefined) await showTree(id);
}

/** 后台刷新：不闪加载态，失败就保留旧数据。 */
async function refreshQuietly(): Promise<void> {
  const current = slug.value;
  if (!current) return;
  try {
    const [board, sessions] = await Promise.all([
      fetchDashboard(current),
      listFeynmanSessions(current),
    ]);
    if (slug.value === current) {
      dashboard.value = board;
      trees.value = sessions;
    }
  } catch {
    // 统计晚一步更新不影响继续学。
  }
}

/**
 * 切换书籍并重新聚合。
 *
 * Args:
 *   next: 书的 slug。
 */
function onSpaceChange(next: string): void {
  slug.value = next;
  void load();
}

/** 导出进行中标记（防连点造成两次签发）。 */
const exporting = ref(false);

/**
 * 导出学习数据（v1.8）：先签发短期签名 URL，再交浏览器流式下载。
 *
 * 浏览器直连带不了 Authorization 头，裸 URL 只会 401「需要授权」。
 */
async function onExport(): Promise<void> {
  const current = slug.value;
  if (!current || exporting.value) return;
  exporting.value = true;
  try {
    const url = await signedExportUrl(current);
    const link = document.createElement("a");
    link.href = url;
    link.rel = "noopener";
    document.body.append(link);
    link.click();
    link.remove();
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  } finally {
    exporting.value = false;
  }
}

/** 打开清空确认框（不直接删）。 */
function askPurge(): void {
  confirming.value = true;
}

/** 取消清空。 */
function cancelPurge(): void {
  confirming.value = false;
}

/** 执行清空：带 confirm=true，完成后重新聚合（看板应立刻归零）。 */
async function doPurge(): Promise<void> {
  const current = slug.value;
  if (!current || purging.value) {
    return;
  }
  confirming.value = false;
  purging.value = true;
  errorMsg.value = null;
  try {
    // V2.0.1 需求12：不再展示「已清空 X 条…」通知，只消费成功与否。
    // 删除范围＝学习记录（含刷题用户态）；划线保留不受影响，确认框已如实告知。
    await purgeLearningData(current);
    // 树也一并清掉了，手里的镜像不能留着。
    if (feynman.spaceSlug === current) feynman.reset();
    // 先按书重新聚合（看板应立刻归零），再刷新跨书总数。
    // 顺序由 learning-view.spec.ts 钉住：load() → loadOverall()。
    await load();
    // 跨书总数也要跟着归零，否则用户清完还看着旧数字（v1.2.4）。
    await loadOverall();
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  } finally {
    purging.value = false;
  }
}

/** 手动指定后，当前书的看板和跨书总数都可能变了。 */
async function onDetachedAssigned(): Promise<void> {
  await load();
  await loadOverall();
}

onMounted(async () => {
  if (store.spaces.length === 0) {
    await store.loadSpaces();
  }
  // 默认选当前正在读的书；没有就选第一本，避免页面空着。
  slug.value = store.currentSpaceSlug ?? store.spaces[0]?.slug ?? null;
  // 跨书统计与书无关：和按书看板并发拉，切书时不重拉。
  void loadOverall();
  await load();
});
</script>

<template>
  <section class="learning" aria-label="我的学习">
    <div class="learning__inner">
    <header class="learning__head">
      <h1 class="learning__title">我的学习</h1>
      <NSelect
        class="learning__space"
        :value="slug"
        :options="spaceOptions"
        placeholder="选择一本书"
        @update:value="onSpaceChange"
      />
      <div class="learning__head-actions">
        <NButton
          v-if="!isNotesSlug(slug)"
          class="learning__export"
          size="small"
          secondary
          :disabled="!slug || exporting"
          @click="onExport"
        >
          导出学习数据
        </NButton>
        <NButton
          class="learning__purge"
          size="small"
          secondary
          type="error"
          :disabled="!slug || purging"
          @click="askPurge"
        >
          一键清空
        </NButton>
      </div>
    </header>

    <!-- v4.7.0：已删除知识库留下的学习数据；没有就不显示。 -->
    <DetachedDataPanel :spaces="store.spaces" @assigned="onDetachedAssigned" />

    <!-- 答题历史弹层：过去答过的题、自己的答案、对错与来源书名，分页可翻。 -->
    <div v-if="historyOpen" class="learning__history" role="dialog" aria-label="答题历史">
      <div class="learning__history-head">
        <h2 class="learning__history-title">答题历史（全部书籍）</h2>
        <NButton size="small" secondary class="learning__history-close" @click="closeHistory">
          关闭
        </NButton>
      </div>
      <div class="learning__history-filters" role="group" aria-label="筛选">
        <button
          v-for="(label, key) in HISTORY_FILTERS"
          :key="key"
          type="button"
          class="learning__history-filter"
          :aria-pressed="historyFilter === key"
          :data-test="`history-${key}`"
          @click="historyFilter = key"
        >
          {{ label }}
        </button>
      </div>
      <p v-if="historyFilter !== 'all'" class="learning__history-filter-note">
        仅显示当前页中{{ historyFilter === "correct" ? "答对" : "答错" }}的记录（翻页可查看更多）。
      </p>
      <NSpin v-if="historyLoading" class="learning__spin" />
      <p v-else-if="historyError" class="learning__error" role="alert">{{ historyError }}</p>
      <template v-else>
        <EmptyState v-if="historyShown.length === 0" description="这一页没有符合条件的作答记录。" />
        <ul v-else class="learning__history-list">
          <li v-for="item in historyShown" :key="item.id" class="learning__history-item">
            <div class="learning__history-meta">
              <span class="learning__history-book">{{ item.space_name }}</span>
              <span
                class="learning__history-verdict"
                :data-correct="item.correct ? 'true' : 'false'"
              >
                {{ item.correct ? "答对" : "答错" }}
              </span>
            </div>
            <p class="learning__history-question">{{ item.question }}</p>
            <p class="learning__history-answer">我的答案：{{ item.user_answer }}</p>
          </li>
        </ul>
        <div class="learning__history-pager">
          <NButton
            size="small"
            secondary
            class="learning__history-prev"
            :disabled="!historyHasPrev || historyLoading"
            @click="historyPrev"
          >
            上一页
          </NButton>
          <span class="learning__history-page">第 {{ historyPage }} 页 · 共 {{ historyTotal }} 条</span>
          <NButton
            size="small"
            secondary
            class="learning__history-next"
            :disabled="!historyHasNext || historyLoading"
            @click="historyNext"
          >
            下一页
          </NButton>
        </div>
      </template>
    </div>

    <!-- 二次确认：说清删什么、不删什么（假设⑧）。 -->
    <div v-if="confirming" class="learning__confirm" role="alertdialog">
      <p class="learning__confirm-text">
        将永久删除这本书的全部学习记录（含费曼对话树、刷题作答与错题），无法恢复；划线保留，不受影响。账号、授权与激活码不受影响。确定继续吗？
      </p>
      <div class="learning__confirm-actions">
        <NButton size="small" secondary @click="cancelPurge">取消</NButton>
        <NButton size="small" type="error" @click="doPurge">确认清空</NButton>
      </div>
    </div>

    <p v-if="errorMsg" class="learning__error" role="alert">{{ errorMsg }}</p>

    <NSpin v-if="loading" class="learning__spin" />

    <template v-else-if="dashboard">
      <!-- 统计：全部来自后端聚合，前端不重算。 -->
      <div class="learning__stats">
        <div class="learning__stat">
          <span class="learning__stat-value">{{ dashboard.stats.feynman_rounds }}</span>
          <span class="learning__stat-label">费曼轮次</span>
        </div>
        <div class="learning__stat">
          <span class="learning__stat-value">{{ dashboard.stats.mastered_concept_count }}</span>
          <span class="learning__stat-label">已掌握</span>
        </div>
        <div class="learning__stat">
          <span class="learning__stat-value">{{ dashboard.stats.half_concept_count ?? 0 }}</span>
          <span class="learning__stat-label">半掌握</span>
        </div>
        <div class="learning__stat">
          <span class="learning__stat-value">{{ dashboard.stats.weak_concept_count }}</span>
          <span class="learning__stat-label">薄弱概念</span>
        </div>
        <div class="learning__stat">
          <span class="learning__stat-value">{{ accuracyText }}</span>
          <span class="learning__stat-label">正确率（{{ dashboard.stats.total_attempts }} 次作答）</span>
        </div>
        <!-- 跨书累计：点开看全部书的答题历史。 -->
        <button
          v-if="overall"
          type="button"
          class="learning__stat learning__stat--link"
          data-test="open-history"
          @click="openHistory"
        >
          <span class="learning__stat-value">{{ overall.answered }}</span>
          <span class="learning__stat-label">全部书籍做题，对 {{ overall.accuracy }}% · 看历史</span>
        </button>
      </div>

      <!-- 我的费曼学习树：选一次学习，左边看树，右边接着学。 -->
      <section ref="treeBlock" class="learning__block" data-test="board-trees">
        <h2 class="learning__block-title">我的费曼学习树</h2>
        <EmptyState
          v-if="trees.length === 0"
          description="还没有费曼学习记录。打开一篇笔记，在 AI 胶囊里选「费曼」就能开始。"
        />
        <template v-else>
          <div class="learning__tree-tabs" role="tablist" aria-label="费曼学习记录">
            <button
              v-for="item in trees"
              :key="item.id"
              type="button"
              role="tab"
              class="learning__tree-tab"
              :aria-selected="openTree?.id === item.id"
              :data-test="`tree-tab-${item.id}`"
              @click="showTree(item.id)"
            >
              <span class="learning__tree-name">{{ item.title }}</span>
              <span class="learning__tree-meta">
                {{ treeDate(item.created_at) }} · 讲清 {{ item.mastered }}/{{ item.total }}
                <template v-if="item.status === 'active'"> · 未完成</template>
                <template v-if="item.branches_open > 0"> · {{ item.branches_open }} 条分叉</template>
              </span>
            </button>
          </div>
          <p v-if="openTree === null && feynman.error" class="learning__error" role="alert">
            {{ feynman.error }}
          </p>
          <div v-if="openTree" class="learning__tree" data-test="open-tree">
            <div class="learning__tree-map">
              <FeynmanTree
                :nodes="feynman.nodes"
                :active-id="feynman.focusId ?? feynman.currentMain?.id"
                @select="onTreeSelect"
              />
            </div>
            <div ref="talkBlock" class="learning__tree-talk">
            <FeynmanTalk>
              <p v-if="feynman.status === 'closed' && feynman.focusId === null" class="learning__hint">
                这一轮已经结束。点左边任意节点看当时的问答，点分叉可以继续追问。
              </p>
            </FeynmanTalk>
            </div>
          </div>
        </template>
      </section>

      <!-- 今日待复习：没掌握的知识点 + 差在哪 + 去哪补。 -->
      <section class="learning__block" data-test="board-review">
        <h2 class="learning__block-title">
          今日待复习
          <span class="learning__badge">{{ reviewItems.length }}</span>
        </h2>
        <EmptyState v-if="reviewItems.length === 0" description="今天没有需要复习的知识点。" />
        <ul v-else class="learning__review-list">
          <li v-for="item in reviewItems" :key="item.concept_name" class="learning__review">
            <div class="learning__review-head">
              <span class="learning__concept">{{ item.concept_name }}</span>
              <span class="learning__severity" :data-status="item.status">
                {{ item.detail?.severity ?? zhStatus(item.status) }}
              </span>
              <!-- 来源标注：用户据此知道该回哪种模式重练；旧记录无来源则不显示。 -->
              <span v-if="item.detail?.source" class="learning__source">
                {{ item.detail.source === "feynman" ? "费曼讲解" : "命题测验" }}
              </span>
              <span v-if="item.chapter" class="learning__chapter">{{ item.chapter }}</span>
              <NButton
                v-if="item.detail?.session_id"
                class="learning__review-go"
                size="tiny"
                data-test="go-fork"
                @click="goToFork(item.detail)"
              >
                去弄懂
              </NButton>
            </div>
            <p v-if="item.detail?.evidence" class="learning__evidence">{{ item.detail.evidence }}</p>
            <p v-if="item.detail?.suggestion && !item.detail.session_id" class="learning__suggestion">
              {{ item.detail.suggestion }}
            </p>
          </li>
        </ul>
      </section>

      <!-- 章节正确率。 -->
      <section class="learning__block">
        <h2 class="learning__block-title">章节表现</h2>
        <EmptyState
          v-if="dashboard.chapters.length === 0"
          description="还没有作答记录。去做一轮命题测验或费曼讲解吧。"
        />
        <table v-else class="learning__table">
          <thead>
            <tr>
              <th>章节</th>
              <th>作答</th>
              <th>正确</th>
              <th>正确率</th>
              <th>掌握度</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in dashboard.chapters" :key="row.chapter">
              <td>{{ row.chapter }}</td>
              <td>{{ row.attempts }}</td>
              <td>{{ row.correct }}</td>
              <td>{{ row.accuracy }}%</td>
              <td>{{ zhLevel(row.level) }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <details v-if="mastered.length > 0" class="learning__fold" data-test="board-mastered">
        <summary>已掌握的知识点（{{ mastered.length }}）</summary>
        <p class="learning__mastered">{{ mastered.map((c) => c.concept_name).join("、") }}</p>
      </details>

      <details v-if="legacy.length > 0" class="learning__fold" data-test="board-legacy">
        <summary>改版前的费曼记录（{{ legacy.length }}，只能查看）</summary>
        <div v-for="item in legacy" :key="item.track.round_id" class="learning__legacy">
          <p class="learning__tree-meta">
            {{ item.track.chapter ?? "综合" }} · {{ treeDate(item.track.created_at) }}
          </p>
          <FeynmanTree :nodes="item.nodes" readonly />
        </div>
      </details>
    </template>

    <EmptyState v-else-if="!errorMsg" description="选择一本书查看学习看板。" />
    </div>
  </section>
</template>

<style scoped>
/* 双层结构（与 HomeView 同款）：外层是页面级滚动锁要求的全高滚动容器，
   内层才是居中排版列。合在一层时 max-width+margin:auto 会把滚动条一起居中，
   且 .learning 按内容长高、超出被 reader-layout__main 的 overflow:hidden 裁掉，
   表现为「看板不可下滑」。拆开后外层 height:100% 承接布局给定的高度并内滚。 */
.learning {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.learning__inner {
  padding: var(--sp-5);
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  max-width: 1120px;
  margin: 0 auto;
}

.learning__head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.learning__title {
  margin: 0;
  font-size: var(--fs-lg);
}

.learning__space {
  flex: 0 1 280px;
  width: auto;
}

.learning__head-actions {
  margin-left: auto;
  display: flex;
  gap: var(--sp-2);
}

.learning__confirm {
  padding: var(--sp-3);
  border: 1px solid var(--c-danger);
  border-radius: var(--sp-3);
  background: var(--c-bg-elev);
}

.learning__confirm-text {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.learning__confirm-actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-2);
}

.learning__error {
  margin: 0;
  color: var(--c-danger);
  font-size: var(--fs-sm);
}

.learning__stats {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
  gap: var(--sp-3);
}

.learning__stat {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  padding: var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--sp-3);
}

.learning__stat-value {
  font-size: var(--fs-lg);
  font-weight: 600;
}

.learning__stat-label {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.learning__block {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.learning__block-title {
  margin: 0;
  font-size: var(--fs-md);
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.learning__badge {
  padding: 0 var(--sp-2);
  border-radius: var(--sp-2);
  background: var(--c-accent-soft);
  font-size: var(--fs-xs);
}

.learning__concept {
  font-weight: 600;
}

.learning__chapter {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.learning__severity {
  padding: 0 var(--sp-2);
  border-radius: var(--sp-2);
  background: var(--c-bg-elev);
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.learning__source {
  padding: 0 var(--sp-2);
  border-radius: var(--sp-2);
  background: var(--c-accent-soft);
  font-size: var(--fs-xs);
  color: var(--c-accent);
}

.learning__evidence,
.learning__suggestion {
  margin: var(--sp-1) 0 0;
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.learning__suggestion {
  color: var(--c-text-muted);
}

.learning__table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--fs-sm);
}

.learning__table th,
.learning__table td {
  padding: var(--sp-2);
  border-bottom: 1px solid var(--c-border);
  text-align: left;
}

.learning__table th {
  color: var(--c-text-muted);
  font-weight: 500;
}

.learning__spin {
  align-self: center;
}

/* 答题历史弹层：页内卡片式，随外层滚动，不另起 fixed 遮罩。 */
.learning__history {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--sp-3);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}

.learning__history-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}

.learning__history-title {
  margin: 0;
  font-size: var(--fs-md);
}

.learning__history-filter-note {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.learning__history-filters {
  display: flex;
  gap: var(--sp-2);
}
.learning__history-filter {
  min-height: 32px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: 999px;
  background: none;
  color: inherit;
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
}
.learning__history-filter[aria-pressed="true"] {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.learning__history-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.learning__history-item {
  padding: var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--sp-2);
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.learning__history-meta {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.learning__history-book {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.learning__history-verdict {
  padding: 0 var(--sp-2);
  border-radius: var(--sp-2);
  font-size: var(--fs-xs);
}

.learning__history-verdict[data-correct="true"] {
  background: var(--c-accent-soft);
  color: var(--c-success);
}

.learning__history-verdict[data-correct="false"] {
  background: var(--c-bg-elev);
  color: var(--c-danger);
}

.learning__history-question {
  margin: 0;
  font-weight: 600;
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.learning__history-answer {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  line-height: 1.7;
}

.learning__history-pager {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--sp-3);
}

.learning__history-page {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.learning__stat--link {
  background: none;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.learning__stat--link:hover {
  border-color: var(--c-accent);
}

/* 费曼学习树：上面选哪一次，下面左树右对话。 */
.learning__tree-tabs {
  display: flex;
  gap: var(--sp-2);
  overflow-x: auto;
  padding-bottom: var(--sp-1);
}
.learning__tree-tab {
  flex: none;
  max-width: 260px;
  min-height: 48px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  box-shadow: var(--nm-raised-sm);
}
.learning__tree-tab:hover,
.learning__tree-tab[aria-selected="true"] {
  border-color: var(--c-accent);
}
.learning__tree-tab[aria-selected="true"] {
  background: var(--c-accent-soft);
}
.learning__tree-name {
  overflow: hidden;
  font-size: var(--fs-sm);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.learning__tree-meta {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
}
.learning__tree {
  display: grid;
  grid-template-columns: minmax(260px, 2fr) 3fr;
  height: min(560px, 66vh);
  overflow: hidden;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}
.learning__tree-map {
  overflow-y: auto;
  padding: var(--sp-4) var(--sp-3);
  border-right: 1px solid var(--c-border);
}
.learning__tree-talk {
  min-width: 0;
  min-height: 0;
}
/* 对话滚到头后把滚动交还给页面，不把人困在这块区域里。 */
.learning__tree-talk :deep(.talk__log) {
  overscroll-behavior: auto;
}
.learning__hint {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.7;
}
@media (max-width: 900px) {
  .learning__tree {
    /* 小屏只留页面这一个滚动条：树和对话按内容铺开，手指落在哪都能滑。 */
    grid-template-columns: minmax(0, 1fr);
    height: auto;
  }
  .learning__tree-map,
  .learning__tree-talk :deep(.talk__log) {
    overflow: visible;
  }
  .learning__tree-talk :deep(.talk) {
    height: auto;
  }
  .learning__tree-map {
    border-right: 0;
    border-bottom: 1px solid var(--c-border);
  }
}

.learning__review-list {
  margin: 0;
  padding: 0;
  list-style: none;
}
.learning__review {
  padding: var(--sp-3) 0;
  border-bottom: 1px solid var(--c-border);
}
.learning__review-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}
.learning__review-go {
  margin-left: auto;
}
.learning__severity[data-status="weak"] {
  background: var(--co-danger-bg);
  color: var(--co-danger-title);
}
.learning__severity[data-status="half"] {
  background: var(--co-notice-bg);
  color: var(--co-notice-title);
}

.learning__fold summary {
  min-height: 44px;
  display: flex;
  align-items: center;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  cursor: pointer;
}
.learning__mastered {
  margin: 0;
  font-size: var(--fs-sm);
  line-height: 1.9;
}
.learning__legacy {
  padding: var(--sp-3) 0;
}
</style>
