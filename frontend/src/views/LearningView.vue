<script setup lang="ts">
/**
 * 「我的学习」页（C8）：看板 + 薄弱点清单 + 复习队列 + 导出 + 一键清空。
 *
 * 看板是**每次进来实时聚合**，不是读某个生成好的文件
 * ------------------------------------------------
 * C2 明令学习数据不落文件，C8 要求看板由查询实时聚合。所以这个页面每次挂载都
 * `fetchDashboard()` 重新算，前端不缓存跨会话的统计值 —— 缓存会让「刚做完一轮
 * 费曼」的用户看到旧数字，而后端根本没有可失效的缓存文件。
 *
 * 为什么按书取而不是全站一次取
 * --------------------------
 * 后端端点是 `/learning/spaces/{slug}/...`，学习记录带 space_id（C3 双键）。
 * 跨书混算会把两本书的「极限」当成同一个概念，正确率也就失去意义。所以这里先选书，
 * 再看这本书的看板。
 *
 * 一键清空的两次确认（假设⑧）
 * ------------------------
 * 不可逆操作，且清的是用户自己的全部学习痕迹。所以：先弹确认框说明清什么、不清什么
 * （账号与激活码不动），确认后才带 `confirm=true` 调后端。服务端的 `confirm` 参数是
 * 第二道闸，不是唯一一道 —— 前端不给确认机会的话，那个参数就形同虚设。
 */
import { NButton, NSelect, NSpin } from "naive-ui";
import { computed, onMounted, ref } from "vue";

import { toApiError } from "@/api/client";
import {
  signedExportUrl,
  fetchAnswerHistory,
  fetchDashboard,
  fetchOverallStats,
  fetchReviewDue,
  purgeLearningData,
  type AnswerHistoryItem,
  type Dashboard,
  type FeynmanTrack,
  type OverallStats,
  type ReviewDue,
} from "@/api/feynman";
import EmptyState from "@/components/common/EmptyState.vue";
import { useReaderStore } from "@/stores/reader";
import {
  isForkNode,
  layoutTree,
  verdictLabel,
  type LaidOutEdge,
  type TreeLayout,
} from "@/utils/feynmanTree";
import { zhLevel, zhStatus } from "@/utils/zhLabels";

const store = useReaderStore();

const slug = ref<string | null>(null);
const dashboard = ref<Dashboard | null>(null);
const reviewDue = ref<ReviewDue | null>(null);
const loading = ref(false);
const errorMsg = ref<string | null>(null);
/** 清空进行中标记（防连点造成两次删除请求）。 */
const purging = ref(false);
/** 清空结果提示（成功条数，让用户知道到底清掉了什么）。 */
const purgeNotice = ref<string | null>(null);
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

/** 历史弹层：点「累计作答/答对/答错」打开，分页看过去答过的题与自己的答案。 */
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

function openHistory(filter: "all" | "correct" | "wrong"): void {
  historyFilter.value = filter;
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

/**
 * v1.8 四新板块 + 概念掌握：全部来自后端聚合，前端不重算。
 * 旧后端可能整体缺这些键 → ?? 兜底空态，不报错（硬红线）。
 */
const tracks = computed<FeynmanTrack[]>(() => dashboard.value?.feynman_tracks ?? []);
const hotspots = computed(() => dashboard.value?.followup_hotspots ?? []);
const driftStats = computed(
  () =>
    dashboard.value?.drift_stats ?? {
      total_drifts: 0,
      top_concepts: [],
      per_round: [],
      mainline_completion_pct: 0,
    },
);
const network = computed(
  () => dashboard.value?.concept_network ?? { nodes: [], edges: [] },
);

/** 探究轨迹：点某轮入口展开该轮全树（确定性布局，与实时树同一套几何）。 */
const selectedTrack = ref<FeynmanTrack | null>(null);
const trackLayout = computed<TreeLayout>(() => layoutTree(selectedTrack.value?.tree ?? []));

function selectTrack(track: FeynmanTrack): void {
  // v2.0：再点同一轮收起（展开/收起可逆）。
  selectedTrack.value = selectedTrack.value?.round_id === track.round_id ? null : track;
}

/** v2.0：轨迹画布宽度按标签估算——无分叉的窄树不再裁掉概念名。 */
const trackCanvasWidth = computed<number>(() => {
  const labelReserve = 240;
  return Math.max(trackLayout.value.width + labelReserve, 560);
});

function trackDate(track: FeynmanTrack): string {
  return track.created_at ? track.created_at.slice(0, 10) : "日期未知";
}

/** 轨迹树节点配色：判定→霓虹色（蓝=正确、紫=部分正确、偏航橙描边、★金）。 */
const TRACK_COLORS: Record<string, string> = {
  correct: "#5b8cff",
  partial: "#9b6bff",
  wrong: "#ff6b6b",
  vague: "#ffa94d",
  unanswered: "#8a93a6",
};

function trackNodeColor(verdict: string | null): string {
  if (verdict === null) {
    return "#5a6272";
  }
  return TRACK_COLORS[verdict] ?? "#5a6272";
}

const trackPoints = computed(() => {
  const map = new Map<number, { x: number; y: number }>();
  for (const p of trackLayout.value.nodes) {
    map.set(p.data.index, { x: p.x, y: p.y });
  }
  return map;
});

function trackEdgeCoords(edge: LaidOutEdge): { x1: number; y1: number; x2: number; y2: number } {
  const from = trackPoints.value.get(edge.from) ?? { x: 0, y: 0 };
  const to = trackPoints.value.get(edge.to) ?? { x: 0, y: 0 };
  return { x1: from.x, y1: from.y, x2: to.x, y2: to.y };
}

/** 概念网络：确定性网格（每行 4 个节点），不用力导，同数据同布局。 */
const NETWORK_COLS = 4;
const NETWORK_DX = 120;
const NETWORK_DY = 80;

function networkPos(i: number): { x: number; y: number } {
  return {
    x: 60 + (i % NETWORK_COLS) * NETWORK_DX,
    y: 40 + Math.floor(i / NETWORK_COLS) * NETWORK_DY,
  };
}

const networkIndex = computed(() => {
  const map = new Map<string, number>();
  network.value.nodes.forEach((n, i) => map.set(n.concept, i));
  return map;
});

const networkWidth = computed(
  () => Math.min(Math.max(network.value.nodes.length, 1), NETWORK_COLS) * NETWORK_DX + 40,
);
const networkHeight = computed(
  () => Math.max(Math.ceil(network.value.nodes.length / NETWORK_COLS), 1) * NETWORK_DY + 20,
);

const networkEdges = computed(() => {
  const out: { x1: number; y1: number; x2: number; y2: number; key: string }[] = [];
  for (const e of network.value.edges) {
    const a = networkIndex.value.get(e.from);
    const b = networkIndex.value.get(e.to);
    if (a === undefined || b === undefined) {
      continue;
    }
    const p = networkPos(a);
    const q = networkPos(b);
    out.push({ x1: p.x, y1: p.y, x2: q.x, y2: q.y, key: `${e.from}-${e.to}` });
  }
  return out;
});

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

/**
 * 拉取当前书的看板与待复习（每次调用都实时聚合）。
 *
 * 两个请求并发发出：它们互不依赖，串行只会让页面多等一个往返。
 */
async function load(): Promise<void> {
  const current = slug.value;
  if (!current) {
    dashboard.value = null;
    reviewDue.value = null;
    return;
  }
  loading.value = true;
  errorMsg.value = null;
  purgeNotice.value = null;
  selectedTrack.value = null;
  try {
    const [board, due] = await Promise.all([
      fetchDashboard(current),
      fetchReviewDue(current),
    ]);
    dashboard.value = board;
    reviewDue.value = due;
  } catch (err) {
    errorMsg.value = toApiError(err).message;
    dashboard.value = null;
    reviewDue.value = null;
  } finally {
    loading.value = false;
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
    const result = await purgeLearningData(current);
    const notice = `已清空学习记录 ${result.learning_entries} 条、画线 ${result.highlights} 条。账号与激活码未受影响。`;
    // 先重新聚合，**再**设提示：load() 开头会清掉 purgeNotice（它要清掉上一次的
    // 旧提示），所以反过来写会让这条成功提示在同一个 tick 内被自己抹掉 ——
    // 用户点了不可逆的清空却看不到任何反馈。顺序由 learning-view.spec.ts 钉住。
    await load();
    // 跨书总数也要跟着归零，否则用户清完还看着旧数字（v1.2.4）。
    await loadOverall();
    purgeNotice.value = notice;
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  } finally {
    purging.value = false;
  }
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

    <!-- 跨书总统计（v1.2.4）：与选书无关；点前三个数字弹历史层。
         独立类名 learning__overall-*，不复用按书统计的 .learning__stat-value。 -->
    <div v-if="overall" class="learning__overall" aria-label="跨书总统计">
      <button
        type="button"
        class="learning__overall-stat"
        @click="openHistory('all')"
      >
        <span class="learning__overall-value">{{ overall.answered }}</span>
        <span class="learning__overall-label">累计作答</span>
      </button>
      <button
        type="button"
        class="learning__overall-stat"
        @click="openHistory('correct')"
      >
        <span class="learning__overall-value">{{ overall.correct }}</span>
        <span class="learning__overall-label">累计答对</span>
      </button>
      <button
        type="button"
        class="learning__overall-stat"
        @click="openHistory('wrong')"
      >
        <span class="learning__overall-value">{{ overall.wrong }}</span>
        <span class="learning__overall-label">累计答错</span>
      </button>
      <div class="learning__overall-stat learning__overall-stat--static">
        <span class="learning__overall-value">{{ overall.accuracy }}%</span>
        <span class="learning__overall-label">总正确率</span>
      </div>
    </div>

    <!-- 答题历史弹层：过去答过的题、自己的答案、对错与来源书名，分页可翻。 -->
    <div v-if="historyOpen" class="learning__history" role="dialog" aria-label="答题历史">
      <div class="learning__history-head">
        <h2 class="learning__history-title">答题历史（全部书籍）</h2>
        <NButton size="small" secondary class="learning__history-close" @click="closeHistory">
          关闭
        </NButton>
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
        将永久删除这本书的全部学习记录与画线，无法恢复。账号、授权与激活码不受影响。确定继续吗？
      </p>
      <div class="learning__confirm-actions">
        <NButton size="small" secondary @click="cancelPurge">取消</NButton>
        <NButton size="small" type="error" @click="doPurge">确认清空</NButton>
      </div>
    </div>

    <p v-if="purgeNotice" class="learning__notice">{{ purgeNotice }}</p>
    <p v-if="errorMsg" class="learning__error" role="alert">{{ errorMsg }}</p>

    <NSpin v-if="loading" class="learning__spin" />

    <template v-else-if="dashboard">
      <!-- 统计条：全部来自后端聚合，前端不重算。 -->
      <div class="learning__stats">
        <div class="learning__stat">
          <span class="learning__stat-value">{{ dashboard.stats.total_attempts }}</span>
          <span class="learning__stat-label">累计作答</span>
        </div>
        <div class="learning__stat">
          <span class="learning__stat-value">{{ accuracyText }}</span>
          <span class="learning__stat-label">正确率</span>
        </div>
        <div class="learning__stat">
          <span class="learning__stat-value">{{ dashboard.stats.feynman_rounds }}</span>
          <span class="learning__stat-label">费曼轮次</span>
        </div>
        <div class="learning__stat">
          <span class="learning__stat-value">{{ dashboard.stats.weak_concept_count }}</span>
          <span class="learning__stat-label">薄弱概念</span>
        </div>
        <div class="learning__stat">
          <span class="learning__stat-value">{{ dashboard.stats.half_concept_count ?? 0 }}</span>
          <span class="learning__stat-label">半掌握</span>
        </div>
        <div class="learning__stat">
          <span class="learning__stat-value">{{ dashboard.stats.mastered_concept_count }}</span>
          <span class="learning__stat-label">已掌握</span>
        </div>
      </div>

      <!-- 今日待复习（C8）。 -->
      <section class="learning__block">
        <h2 class="learning__block-title">
          今日待复习
          <span class="learning__badge">{{ reviewDue?.count ?? 0 }}</span>
        </h2>
        <EmptyState
          v-if="!reviewDue || reviewDue.items.length === 0"
          description="今天没有需要复习的概念。"
        />
        <ul v-else class="learning__list">
          <li v-for="(item, index) in reviewDue.items" :key="index" class="learning__row">
            <span class="learning__concept">{{ item.concept_name }}</span>
            <span v-if="item.chapter" class="learning__chapter">{{ item.chapter }}</span>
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

      <!-- 薄弱点清单（费曼 D7 落库后的样子）。 -->
      <section class="learning__block">
        <h2 class="learning__block-title">薄弱点清单</h2>
        <EmptyState
          v-if="dashboard.weaknesses.length === 0"
          description="暂无薄弱点记录。"
        />
        <ol v-else class="learning__weak-list">
          <li v-for="(item, index) in dashboard.weaknesses" :key="index" class="learning__weak">
            <div class="learning__weak-head">
              <span class="learning__concept">{{ item.concept_name }}</span>
              <span class="learning__severity" :data-severity="item.severity">
                {{ item.severity }}
              </span>
              <!-- 1.1（N08）：来源标注。费曼与命题共用这份薄弱点数据面，
                   标出来源用户才知道该回哪种模式重练。旧记录无来源则不显示。 -->
              <span v-if="item.source" class="learning__source" :data-source="item.source">
                {{ item.source === "feynman" ? "费曼讲解" : "命题测验" }}
              </span>
              <span v-if="item.chapter" class="learning__chapter">{{ item.chapter }}</span>
            </div>
            <p class="learning__evidence">{{ item.evidence }}</p>
            <p class="learning__suggestion">{{ item.suggestion }}</p>
            <p v-if="item.ref_node_title" class="learning__ref">
              延伸阅读：{{ item.ref_node_title }}
            </p>
          </li>
        </ol>
      </section>

      <!-- v1.8 概念掌握：状态中文映射 + 探究深度维度（后端判定，前端只展示）。 -->
      <section class="learning__block" data-test="board-concepts">
        <h2 class="learning__block-title">概念掌握</h2>
        <EmptyState v-if="dashboard.concepts.length === 0" description="暂无概念掌握记录。" />
        <table v-else class="learning__table">
          <thead>
            <tr>
              <th>概念</th>
              <th>章节</th>
              <th>作答</th>
              <th>状态</th>
              <th>探究深度</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in dashboard.concepts"
              :key="row.concept_name"
              class="learning__concept-row"
            >
              <td>{{ row.concept_name }}</td>
              <td>{{ row.chapter ?? "—" }}</td>
              <td>{{ row.attempts }}</td>
              <td>{{ zhStatus(row.status) }}</td>
              <td>{{ row.depth ?? "—" }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <!-- v1.8 探究轨迹：每轮一个入口，点开看该轮全树；旧数据无轨迹给逐字文案。 -->
      <section class="learning__block" data-test="board-trails">
        <h2 class="learning__block-title">探究轨迹</h2>
        <EmptyState v-if="tracks.length === 0" description="还没有费曼探究记录。" />
        <template v-else>
          <ul class="learning__track-list">
            <li v-for="track in tracks" :key="track.round_id">
              <button
                type="button"
                class="learning__track-item"
                :data-active="selectedTrack?.round_id === track.round_id ? 'true' : 'false'"
                @click="selectTrack(track)"
              >
                <span class="learning__track-chapter">{{ track.chapter ?? "综合" }}</span>
                <span class="learning__track-date">{{ trackDate(track) }}</span>
                <span class="learning__track-count">{{ track.tree.length }} 个节点</span>
              </button>
            </li>
          </ul>
          <Transition name="track-expand">
            <div v-if="selectedTrack" class="learning__track-detail">
              <p v-if="!selectedTrack.has_trace" class="learning__track-empty">
                该轮无轨迹记录
              </p>
              <div v-else class="learning__track-scroll">
                <svg
                  class="learning__track-tree"
                  :width="trackCanvasWidth"
                  :height="trackLayout.height"
                  role="img"
                  aria-label="该轮费曼探究轨迹树"
                >
                  <line
                    v-for="edge in trackLayout.edges"
                    :key="`${edge.from}-${edge.to}-${edge.kind}`"
                    :class="`learning__track-edge learning__track-edge--${edge.kind}`"
                    v-bind="trackEdgeCoords(edge)"
                  />
                  <g v-for="p in trackLayout.nodes" :key="p.data.index">
                    <circle
                      :cx="p.x"
                      :cy="p.y"
                      r="10"
                      :fill="trackNodeColor(p.data.verdict)"
                      :stroke="p.data.drift ? '#ff9f43' : 'transparent'"
                      stroke-width="2"
                    />
                    <text :x="p.x + 16" :y="p.y - 2" class="learning__track-label">
                      {{ p.data.concept }}
                    </text>
                    <text :x="p.x + 16" :y="p.y + 14" class="learning__track-verdict">
                      {{ verdictLabel(p.data.verdict) }}
                    </text>
                    <text
                      v-if="isForkNode(p.data)"
                      :x="p.x"
                      :y="p.y + 4"
                      text-anchor="middle"
                      class="learning__track-fork"
                    >
                      ★
                    </text>
                  </g>
                </svg>
              </div>
            </div>
          </Transition>
        </template>
      </section>

      <!-- v1.8 追问热点：被追问最多的概念排行（后端聚合，前 10）。 -->
      <section class="learning__block" data-test="board-hotspots">
        <h2 class="learning__block-title">追问热点</h2>
        <EmptyState v-if="hotspots.length === 0" description="还没有分叉追问记录。" />
        <ol v-else class="learning__hotspot-list">
          <li v-for="item in hotspots" :key="item.concept" class="learning__hotspot">
            <span class="learning__concept">{{ item.concept }}</span>
            <span class="learning__hotspot-count">追问 {{ item.count }} 次</span>
          </li>
        </ol>
      </section>

      <!-- v1.8 偏航统计：总次数、主线完成率（已判定主线节点占比）、Top 与逐轮明细。 -->
      <section class="learning__block" data-test="board-drift">
        <h2 class="learning__block-title">偏航统计</h2>
        <div class="learning__drift-summary">
          <div class="learning__drift-stat">
            <span class="learning__drift-value">{{ driftStats.total_drifts }}</span>
            <span class="learning__drift-label">偏航总次数</span>
          </div>
          <div class="learning__drift-stat">
            <span class="learning__drift-value">{{ driftStats.mainline_completion_pct }}%</span>
            <span class="learning__drift-label">主线完成率</span>
          </div>
        </div>
        <EmptyState v-if="driftStats.total_drifts === 0" description="还没有偏航记录，主线走得很稳。" />
        <template v-else>
          <ul class="learning__list">
            <li v-for="item in driftStats.top_concepts" :key="item.concept" class="learning__row">
              <span class="learning__concept">{{ item.concept }}</span>
              <span class="learning__chapter">偏航 {{ item.count }} 次</span>
            </li>
          </ul>
          <ul class="learning__drift-rounds">
            <li
              v-for="item in driftStats.per_round"
              :key="item.round_id"
              class="learning__drift-round"
            >
              轮次 {{ item.round_id }}：偏航 {{ item.drift_count }} 次
            </li>
          </ul>
        </template>
      </section>

      <!-- v1.8 概念网络：跨章关联小图谱，确定性网格布局（每行 4 节点），虚线为关联边。 -->
      <section class="learning__block" data-test="board-network">
        <h2 class="learning__block-title">概念网络</h2>
        <EmptyState v-if="network.nodes.length === 0" description="还没有跨章概念关联。" />
        <svg
          v-else
          class="learning__network"
          :width="networkWidth"
          :height="networkHeight"
          role="img"
          aria-label="跨章概念关联网络"
        >
          <line
            v-for="edge in networkEdges"
            :key="edge.key"
            class="learning__network-edge"
            :x1="edge.x1"
            :y1="edge.y1"
            :x2="edge.x2"
            :y2="edge.y2"
          />
          <g
            v-for="(node, i) in network.nodes"
            :key="node.concept"
            class="learning__network-node"
          >
            <circle
              :cx="networkPos(i).x"
              :cy="networkPos(i).y"
              r="10"
              class="learning__network-dot"
            />
            <text
              :x="networkPos(i).x"
              :y="networkPos(i).y + 26"
              text-anchor="middle"
              class="learning__network-label"
            >
              {{ node.concept }}
            </text>
          </g>
        </svg>
      </section>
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
  max-width: 960px;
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
  min-width: 180px;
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

.learning__notice {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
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

.learning__list,
.learning__weak-list {
  margin: 0;
  padding-left: var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.learning__row,
.learning__weak-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.learning__concept {
  font-weight: 600;
}

.learning__chapter,
.learning__ref {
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

.learning__source[data-source="quiz_review_queue"] {
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
}

.learning__evidence,
.learning__suggestion,
.learning__ref {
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

/* 跨书总统计条（v1.2.4）：前三个数字是按钮（点开历史层），正确率是静态格。 */
.learning__overall {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
  gap: var(--sp-3);
}

.learning__overall-stat {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  padding: var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--sp-3);
  background: var(--c-bg-elev);
  font: inherit;
  color: inherit;
  text-align: left;
  cursor: pointer;
}

.learning__overall-stat:not(.learning__overall-stat--static):hover {
  border-color: var(--c-accent);
}

.learning__overall-stat--static {
  cursor: default;
}

.learning__overall-value {
  font-size: var(--fs-lg);
  font-weight: 600;
}

.learning__overall-label {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

/* 答题历史弹层：页内卡片式，随外层滚动，不另起 fixed 遮罩。 */
.learning__history {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: var(--sp-3);
  background: var(--c-bg-elev);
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

/* v1.8 探究轨迹：轮次入口按钮 + 内联全树 SVG（确定性布局，与实时树同一套几何）。 */
.learning__track-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.learning__track-item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--sp-2);
  background: var(--c-bg-elev);
  font: inherit;
  color: inherit;
  text-align: left;
  cursor: pointer;
}

.learning__track-item:hover,
.learning__track-item[data-active="true"] {
  border-color: var(--c-accent);
}

.learning__track-chapter {
  font-weight: 600;
  font-size: var(--fs-sm);
}

.learning__track-date,
.learning__track-count {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.learning__track-count {
  margin-left: auto;
}

.learning__track-empty {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.learning__track-detail {
  margin-top: var(--sp-3);
}

/* v2.0：窄屏/平板横向滚动看全树，不再压缩裁切标签。 */
.learning__track-scroll {
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
}

.learning__track-tree {
  display: block;
  border: 1px solid var(--c-border);
  border-radius: var(--sp-3);
  background: var(--c-bg-elev);
}

/* v2.0：展开/收起动效（高度+透明度+轻位移）。 */
.track-expand-enter-active,
.track-expand-leave-active {
  transition:
    opacity 0.22s ease,
    transform 0.22s ease;
  overflow: hidden;
}

.track-expand-enter-from,
.track-expand-leave-to {
  opacity: 0;
  transform: translateY(-6px);
}

@media (prefers-reduced-motion: reduce) {
  .track-expand-enter-active,
  .track-expand-leave-active {
    transition: none;
  }
}

.learning__track-edge {
  stroke: rgba(91, 140, 255, 0.55);
  stroke-width: 2;
}

.learning__track-edge--followup {
  stroke: rgba(155, 107, 255, 0.65);
}

.learning__track-edge--drift {
  stroke: rgba(255, 159, 67, 0.8);
}

.learning__track-edge--related {
  stroke: rgba(155, 107, 255, 0.45);
  stroke-dasharray: 4 4;
}

.learning__track-label {
  font-size: 12px;
  fill: var(--c-text);
}

.learning__track-verdict {
  font-size: 10px;
  fill: var(--c-text-muted);
}

.learning__track-fork {
  font-size: 12px;
  fill: #ffd76a;
}

/* v1.8 追问热点 / 偏航统计。 */
.learning__hotspot-list {
  margin: 0;
  padding-left: var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.learning__hotspot {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.learning__hotspot-count {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.learning__drift-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: var(--sp-3);
}

.learning__drift-stat {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  padding: var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--sp-3);
}

.learning__drift-value {
  font-size: var(--fs-lg);
  font-weight: 600;
}

.learning__drift-label {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.learning__drift-rounds {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.learning__drift-round {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

/* v1.8 概念网络：确定性网格小图谱，虚线为跨章关联边。 */
.learning__network {
  max-width: 100%;
  border: 1px solid var(--c-border);
  border-radius: var(--sp-3);
  background: var(--c-bg-elev);
}

.learning__network-edge {
  stroke: rgba(155, 107, 255, 0.5);
  stroke-width: 1.5;
  stroke-dasharray: 5 4;
}

.learning__network-dot {
  fill: rgba(91, 140, 255, 0.85);
}

.learning__network-label {
  font-size: 11px;
  fill: var(--c-text);
}
</style>
