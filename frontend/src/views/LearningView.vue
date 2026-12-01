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
  fetchDashboard,
  fetchReviewDue,
  purgeLearningData,
  type Dashboard,
  type ReviewDue,
} from "@/api/feynman";
import EmptyState from "@/components/common/EmptyState.vue";
import { useReaderStore } from "@/stores/reader";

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
              <td>{{ row.level }}</td>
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
</style>
