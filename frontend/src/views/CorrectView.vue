<script setup lang="ts">
/**
 * V2.0.0 改错题（V-A1 三台阶）：定位错步 → 错因解释 → 订正验证。
 * V2.0.4：默认不选书；点「自动命制」先弹选书窗，选定后才出改错题。
 *
 * 防泄露（V-F3）：页面只渲染学生自己的作答快照与题面。标准答案、标准错因、
 * first_error_idx 在 API 类型层就不存在 —— 即使后端误传，这里也没有渲染它们
 * 的字段入口。台阶一只回 accepted，猜错不扣分（V-D2）。
 *
 * 台阶二是 solve 唯一的 AI 入口（SSE）；失败降级「已记录暂不判定」，
 * 学生仍可继续台阶三，不被一次网络抖动卡死。
 */
import { renderTex } from "@/composables/tex";
import { NButton, NSelect, NSpin } from "naive-ui";
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";

import type { SolveErrorItem, SolveGenerateOptions } from "@/api/solve";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import EmptyState from "@/components/common/EmptyState.vue";
import DrawnCheck from "@/components/solve/fx/DrawnCheck.vue";
import ErrorSlip from "@/components/solve/fx/ErrorSlip.vue";
import { canAnimate } from "@/components/solve/fx/paperPhysics";
import ErrorLineFix from "@/components/solve/ErrorLineFix.vue";
import GeneratePicker from "@/components/solve/GeneratePicker.vue";
import SolveModeTabs from "@/components/solve/SolveModeTabs.vue";
import SolveQuotaModal from "@/components/solve/SolveQuotaModal.vue";
import { renderMarkdown } from "@/composables/useMarkdown";
import { hasTouchInput } from "@/composables/useTouchDevice";
import { useReaderStore } from "@/stores/reader";
import { useSolveStore } from "@/stores/solve";

const store = useSolveStore();
const reader = useReaderStore();
const route = useRoute();

const slug = ref<string | null>(null);

/** v3.2.0：改错题成功命制一道新题的 Credits 定价（与后端扣费同源）。 */
const correctPriceText = computed(() => {
  const pricing = store.quota?.pricing;
  if (!pricing) return "";
  return store.quota?.trial
    ? `试用额度内免费 · 激活后 ${pricing.correction} Credits / 道`
    : `AI 命制 1 道：${pricing.correction} Credits · 生成失败不扣`;
});

/** 手写识别不含在题价里，进题前就说清楚；没有触屏的设备不会用到，不打扰。 */
const inkNote = computed(() => {
  const price = store.quota?.pricing?.ink;
  if (!price || !hasTouchInput()) return "";
  const trial = store.quota?.trial ? "试用期共 3 次，同样扣费。" : "";
  return `每次成功识别 ${price} Credits，没认出来不扣；认出后点选修改不再收费。${trial}键盘、口述和「点哪改哪」都免费。`;
});

const spaceOptions = computed(() =>
  reader.spaces.map((space) => ({ value: space.slug, label: space.name })),
);

const STAGE_LABEL: Record<string, string> = {
  none: "待定位",
  located: "已定位",
  explained: "已解释",
  corrected: "已订正",
};

function statementHtml(md: string): string {
  return renderMarkdown(md);
}

/**
 * V2.0.6：步骤公式走 KaTeX 渲染（throwOnError:false、trust:false），
 * 渲染异常时回退为转义后的原文，绝不把 LaTeX 源码裸露在界面上。
 */
function stepHtml(latex: string): string {
  try {
    return renderTex(latex, { throwOnError: false, trust: false });
  } catch {
    const escaped = latex
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
    return `<code>${escaped}</code>`;
  }
}

async function onSpaceChange(next: string): Promise<void> {
  slug.value = next;
  store.closeErrorItem();
  await store.loadErrorItems(next);
}

function onOpen(itemId: string): void {
  store.openErrorItem(itemId);
}

// ---- v4.5.0 错题本：按时重做 + 同类找茬 ---------------------------------------

/** 到了该重做的时间：先归零再打开，从找错步开始重来一遍。 */
async function onRedo(itemId: string): Promise<void> {
  await store.restartErrorItem(itemId);
  store.openErrorItem(itemId);
}

/** 照这一类错出一道找茬题：自己栽过的坑，换一道题再认一次。 */
async function onTargeted(rule: string): Promise<void> {
  if (!slug.value) return;
  store.closeErrorItem();
  await store.generateCorrection(slug.value, { target_rule: rule });
}

function dueText(item: SolveErrorItem): string {
  if (item.mastered) return "已掌握";
  if (item.review_due) return "今天该重做";
  if (!item.review_due_at) return "";
  const when = new Date(item.review_due_at);
  const round = `${(item.review_round ?? 0) + 1}/${item.review_rounds ?? 3}`;
  return `第 ${round} 轮 · ${when.getMonth() + 1}月${when.getDate()}日再来`;
}

function onClose(): void {
  store.closeErrorItem();
}

/** 摇摇头：告诉学生「不是这个」，不用红色也不用警告音。 */
function shakeHead(el: Element | null | undefined): void {
  if (!el || !canAnimate()) return;
  el.animate(
    [0, -7, 6, -4, 3, 0].map((x) => ({ translate: `${x}px 0`, rotate: `${x * 0.12}deg` })),
    { duration: 420, easing: "ease-out" },
  );
}

async function onGuess(idx: number, event: MouseEvent): Promise<void> {
  if (!store.currentItemId) return;
  const row = event.currentTarget as Element;
  await store.submitStep1(store.currentItemId, idx);
  if (!entry.value?.located) shakeHead(row);
  await nextTick();
  zoomRef.value?.[0]?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
}

/**
 * V2.1.1（契约5）：分级错因解释。首次无 explanation 时按钮是「生成错因解释」，
 * 之后变「进一步解释」——level 按已解释层数 +1 递增，封顶 3（L3 最直白）。
 */
const explainLevel = computed(() => {
  const item = store.currentItem;
  if (!item) return 1;
  const prev = item.explanation_level ?? (entry.value?.explanation ? 1 : 0);
  return Math.min(prev + 1, 3);
});

/** 解释角标文案：L1/3 形式（文本分级，不用颜色深浅——防泄露纪律延伸）。 */
const explainBadge = computed(() => {
  const item = store.currentItem;
  if (!item) return "";
  const level = item.explanation_level ?? (entry.value?.explanation ? 1 : 0);
  return level > 0 ? `L${level}/3` : "";
});

/** 已解释到最直白（L3）后不再重复请求。 */
const explainMaxed = computed(() => (store.currentItem?.explanation_level ?? 0) >= 3);

async function onExplain(): Promise<void> {
  if (!store.currentItemId) return;
  await store.runStep2(store.currentItemId, explainLevel.value);
}

/** 改对之后的话：说清楚做到了什么，不空喊「真棒」。 */
const VICTORY_LINES = [
  "改对了，错误已经撕掉！",
  "找得准，改得也准。",
  "就是这里，这一步通了。",
  "漂亮，整道题重新成立了。",
];
/** 正在撕纸：勾等碎片散开再画。 */
const tearing = ref(false);
/** 本次刚改对时的祝贺语；重新打开旧题时为空，只显示静态小勾。 */
const victory = ref<string | null>(null);
/** 本次打开页面以来改对的题数。 */
const streak = ref(0);

async function onCorrect(): Promise<void> {
  const id = store.currentItemId;
  if (!id) return;
  tearing.value = true;
  await store.submitStep3(id);
  if (store.currentItem?.stage === "corrected") {
    streak.value += 1;
    return;
  }
  tearing.value = false;
  if (entry.value?.correctedVerdict === "incorrect") {
    shakeHead(zoomRef.value?.[0]?.querySelector('[data-test="error-slip"]'));
  }
}

function onTorn(): void {
  if (!tearing.value) return;
  tearing.value = false;
  victory.value = VICTORY_LINES[(streak.value - 1) % VICTORY_LINES.length]!;
}

watch(
  () => [store.currentItemId, store.currentItem?.stage] as const,
  ([id, stage], [oldId]) => {
    if (id !== oldId || stage !== "corrected") victory.value = null;
  },
);

/** V2.2.1（需求③）：AI 填写参考式进订正框（只填写，提交仍由学生确认）。 */
async function onAssist(): Promise<void> {
  if (!store.currentItemId) return;
  await store.assistCorrect(store.currentItemId);
}

/**
 * 自动命制一道改错题（概念性错误，非低级计算错误）。
 *
 * V2.0.1 契约二选一：保留既有 POST /solve/corrections/generate 通路，
 * 不切 generate(mode=correct)——改错三台阶依赖 error-item 投影（错步/
 * stage），corrections/generate 直接返回 item，语义零改动。
 */
// ---- V2.0.4 出题选书弹窗：默认不选书，点「自动命制」先选知识库 --------------
const pickOpen = ref(false);
const pickedSlug = ref<string | null>(null);

/** 点「自动命制一道改错题」：先弹选书窗，选定后才真正命制。 */
function onGenerate(): void {
  pickedSlug.value = slug.value;
  pickOpen.value = true;
}

function onPickCancel(): void {
  pickOpen.value = false;
}

/** 弹窗里点一本书：关窗 → 同步顶部选书 → 按该书命制并打开新条目。 */
async function onPickGenerate(target: string, options?: SolveGenerateOptions): Promise<void> {
  pickOpen.value = false;
  slug.value = target;
  if (options) await store.generateCorrection(target, options);
  else await store.generateCorrection(target);
}

/** 当前条目的本地进度（不存在时给空态，模板不写空指针）。 */
const entry = computed(() =>
  store.currentItemId ? store.progressFor(store.currentItemId) : null,
);

/** 已找对的错行下标：该行原地放大修改；未找对或旧后端未下发时为 null。 */
const lineIdx = computed(() =>
  entry.value?.located && entry.value.guessIdx !== null ? entry.value.guessIdx : null,
);
const zoomRef = ref<HTMLElement[] | null>(null);

// ---- V2.0.6 分级 AI 提示：不在步骤上直接标对错，点题旁小球逐级给提示 --------
const hintState = computed(() =>
  store.currentItemId ? store.errorHintFor(store.currentItemId) : null,
);

const hintMaxed = computed(() => {
  const s = hintState.value;
  return !!s && s.max_level > 0 && s.level >= s.max_level;
});

async function onHint(): Promise<void> {
  if (!store.currentItemId) return;
  await store.requestErrorHint(store.currentItemId);
}

// ---- V2.1.2 / V2.2.0：任意进度都可「再做一遍」，清空上一轮记录从头重走 --------
async function onRestart(): Promise<void> {
  if (!store.currentItemId) return;
  await store.restartErrorItem(store.currentItemId);
}

// ---- V2.1.1（契约1）：未选书时的「最近新出」区（V2.2.0 起不再展示解答题） ----

/** 点最近新出的一道改错题：按投影 space_slug 加载该书队列后打开条目。 */
async function onOpenRecent(item: SolveErrorItem): Promise<void> {
  const target = item.space_slug;
  if (!target) return;
  if (slug.value !== target) {
    slug.value = target;
    store.closeErrorItem();
    await store.loadErrorItems(target);
  }
  if (store.errorItems.some((i) => i.id === item.id)) {
    store.openErrorItem(item.id);
  }
}

onMounted(async () => {
  void store.loadQuota();
  if (reader.spaces.length === 0) {
    await reader.loadSpaces();
  }
  // V2.1.1（契约1）：未选书时默认展示「最近新出」区（V2.2.0 起不展示解答题）。
  void store.loadRecent();
  // 首页「去订正」带 space/item 参数直达订正面板。
  const qSpace = route.query.space;
  const qItem = route.query.item;
  if (typeof qSpace === "string" && qSpace && typeof qItem === "string" && qItem) {
    slug.value = qSpace;
    await store.loadErrorItems(qSpace);
    if (store.errorItems.some((i) => i.id === qItem)) {
      store.openErrorItem(qItem);
    }
  }
  // V2.0.4：默认不选书、不自动加载队列；命制走选书弹窗，浏览队列手动选书。
});
</script>

<template>
  <section class="correct" aria-label="刷题 · 改错题">
    <div class="correct__inner">
      <header class="correct__head">
        <h1 class="correct__title">刷题</h1>
        <NSelect
          class="correct__space"
          :value="slug"
          :options="spaceOptions"
          placeholder="选择一本书"
          @update:value="onSpaceChange"
        />
      </header>

      <SolveModeTabs />

      <p class="correct__intro">
        找错 → 看错因 → 重写，猜错不扣分。
      </p>

      <EmptyState
        v-if="store.errorListError === '功能未开放'"
        variant="no-access"
        title="功能未开放"
        description="改错题暂未开放，请联系站主开启。"
      />
      <EmptyState
        v-else-if="store.errorListError"
        variant="error"
        title="加载失败"
        :description="store.errorListError"
      />

      <NSpin v-else-if="store.errorLoading" class="correct__spin" />

      <!-- 队列（订正面板打开时隐藏，面板是全屏覆盖层） -->
      <template v-else>
        <div class="correct__queue-tools">
          <NButton
            size="small"
            type="primary"
            secondary
            :loading="store.generating"
            :disabled="store.generating"
            data-test="correct-generate"
            @click="onGenerate"
          >
            {{ store.generating ? "命制中…" : "自动命制一道改错题" }}
          </NButton>
          <span
            v-if="correctPriceText"
            class="correct__queue-price"
            data-test="correct-generate-price"
          >
            {{ correctPriceText }}
          </span>
          <span class="correct__queue-hint">
            找茬题会优先造你自己常犯的那类错；你自己做错的题按 1 天、3 天、7 天提醒重做。
          </span>
        </div>
        <p v-if="store.generateError" class="correct__generate-error" role="alert">
          {{ store.generateError }}
        </p>
        <!-- V2.1.1（契约1）：未选书默认展示「最近新出」，点题进入（V2.2.0 移除解答题区）。 -->
        <template v-if="!slug">
          <p class="correct__recent-guide">
            先选一本书，或直接命制；也可以从下面的最近动态接着练。
          </p>
          <NSpin v-if="store.recentLoading" class="correct__spin" />
          <template v-else>
            <section
              v-if="store.recentErrorItems.length"
              class="correct__recent"
              aria-label="最近新出"
              data-test="correct-recent-errors"
            >
              <h2 class="correct__recent-title">最近新出</h2>
              <ul class="correct__recent-list">
                <li v-for="item in store.recentErrorItems" :key="item.id">
                  <button
                    type="button"
                    class="correct__recent-item"
                    :data-test="`correct-recent-error-${item.id}`"
                    :disabled="store.errorLoading"
                    @click="onOpenRecent(item)"
                  >
                    <span class="correct__recent-name">{{ item.problem_title }}</span>
                    <span class="correct__recent-meta">
                      {{ item.space_name ?? "" }} ·
                      {{ STAGE_LABEL[item.stage] ?? item.stage }}
                    </span>
                  </button>
                </li>
              </ul>
            </section>
            <EmptyState
              v-if="!store.recentErrorItems.length"
              variant="empty"
              title="先选一本书，或直接命制"
              description="在上方选择一本书可浏览待订正错题；点「自动命制一道改错题」，在弹窗里选书后即刻开始。"
            />
          </template>
        </template>
        <EmptyState
          v-else-if="store.errorItems.length === 0"
          variant="empty"
          title="暂无待订正的错题"
          description="点击上方按钮自动命制一道；大题陪写中答错的步骤也会自动进入这里。"
        />
        <section
          v-if="slug && store.reviewSummary && store.reviewSummary.own_total > 0"
          class="correct__review"
          data-test="correct-review"
        >
          <p class="correct__review-line">
            <strong v-if="store.reviewSummary.due">今天该重做 {{ store.reviewSummary.due }} 道</strong>
            <span v-else>今天没有要重做的</span>
            · 我的错题 {{ store.reviewSummary.own_total }} 道，已掌握 {{ store.reviewSummary.mastered }} 道
          </p>
          <div v-if="store.reviewSummary.weak.length" class="correct__weak">
            <span class="correct__weak-label">常犯的错：</span>
            <button
              v-for="weak in store.reviewSummary.weak"
              :key="weak.rule"
              type="button"
              class="correct__weak-chip"
              :disabled="store.generating"
              :title="`照「${weak.label}」出一道找茬题`"
              :data-test="`correct-weak-${weak.rule}`"
              @click="onTargeted(weak.rule)"
            >
              {{ weak.label }} ×{{ weak.count }} · 来道同类找茬
            </button>
          </div>
        </section>
        <ul v-if="slug && store.errorItems.length" class="correct__list" data-test="correct-list">
          <li
            v-for="item in store.errorItems"
            :key="item.id"
            class="correct__item"
            :class="{ 'correct__item--due': item.review_due }"
          >
            <div class="correct__item-head">
              <h2 class="correct__item-title">{{ item.problem_title }}</h2>
              <span
                v-if="item.source === 'auto'"
                class="correct__source"
                :data-test="`correct-source-${item.id}`"
              >
                自动命制
              </span>
              <span v-else class="correct__source correct__source--own">我的错</span>
              <span v-if="item.self_fixed" class="correct__tag">当场改对过</span>
              <span v-if="item.error_label" class="correct__tag">{{ item.error_label }}</span>
              <span class="correct__stage" :data-test="`correct-stage-${item.id}`">
                {{ STAGE_LABEL[item.stage] ?? item.stage }}
              </span>
              <span v-if="dueText(item)" class="correct__due" :data-test="`correct-due-${item.id}`">
                {{ dueText(item) }}
              </span>
              <NButton
                v-if="item.review_due"
                size="small"
                type="primary"
                :data-test="`correct-redo-${item.id}`"
                @click="onRedo(item.id)"
              >
                今天重做
              </NButton>
              <NButton
                v-else
                size="small"
                type="primary"
                :data-test="`correct-open-${item.id}`"
                @click="onOpen(item.id)"
              >
                开始订正
              </NButton>
            </div>
          </li>
        </ul>
      </template>

    </div>

    <!-- V2.0.6 全屏订正面板：米色点状纸背景，与大题陪写同款；进入放大、离开缩小。 -->
    <Transition name="correct-panel">
      <div
        v-if="store.currentItem"
        class="correct-panel"
        role="dialog"
        aria-modal="true"
        aria-label="订正面板"
        data-test="correct-panel"
      >
        <div class="correct-panel__scroll">
          <div class="correct-panel__content">
            <div class="correct-panel__top">
              <button
                type="button"
                class="correct-panel__back"
                aria-label="返回队列"
                data-test="correct-back"
                @click="onClose"
              >
                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                  <path
                    d="M15 5l-7 7 7 7"
                    stroke="currentColor"
                    stroke-width="2"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                  />
                </svg>
              </button>
              <span class="correct-panel__top-label">订正中 · 猜错不扣分</span>
              <NButton
                type="primary"
                size="small"
                class="correct__restart"
                data-test="correct-restart"
                @click="onRestart"
              >
                再做一遍
              </NButton>
            </div>

            <div class="correct__mode-card" data-test="correct-mode-card">
              <h3 class="correct__mode-card-title">改错题怎么玩</h3>
              <ul class="correct__mode-card-list">
                <li><strong>点哪改哪</strong>：点出第一个错步，选对后这一行会放大，点分子就改分子，点指数就改指数。</li>
                <li><strong>错因解释</strong>：不确定为什么错，随时可以看下面的错因解释。</li>
                <li><strong>不直接标对错</strong>：步骤上不会预先标注「正确 / 错误」，要你自己判断。</li>
                <li><strong>分级 AI 提示</strong>：卡住时点题目旁的 AI 小球，提示一级比一级直白，最多三级。</li>
                <li v-if="inkNote" data-test="ink-note"><strong>手写识别单独收费：</strong>{{ inkNote }}</li>
                <li><strong>猜错不扣分</strong>：判不了的步骤也不扣分，放心大胆猜。</li>
              </ul>
            </div>

            <h2 class="correct__detail-title">{{ store.currentItem.problem_title }}</h2>
            <div class="correct__statement" v-html="statementHtml(store.currentItem.statement_md)" />

            <!-- v4.5.0：订正完了，告诉学生下一次什么时候再来，并可以照这类错再练一道找茬。 -->
            <section
              v-if="store.currentItem.stage === 'corrected'"
              class="correct__after"
              data-test="correct-after"
            >
              <p v-if="store.currentItem.source !== 'auto'">
                {{
                  store.currentItem.mastered
                    ? "这道错题已经按时重做了三轮，算掌握了。"
                    : store.currentItem.review_due_at
                      ? `订正完成。${dueText(store.currentItem)}——隔几天再做一遍，记得更牢。`
                      : "订正完成。"
                }}
              </p>
              <p v-else>找到了！这类错在你自己的作答里出现时，也要能一眼认出来。</p>
              <NButton
                v-if="store.currentItem.error_rule"
                size="small"
                secondary
                type="primary"
                :loading="store.generating"
                data-test="correct-targeted"
                @click="onTargeted(store.currentItem.error_rule)"
              >
                照「{{ store.currentItem.error_label ?? "这类错" }}」再来一道找茬
              </NButton>
            </section>

            <!-- 台阶一：定位错步。只展示学生自己的作答快照（V-F3）。 -->
            <section class="correct__stage-block" aria-label="第一步：定位错步">
          <h3 class="correct__stage-title">
            第一步 · 点出第一个出错的步骤，当场改对
            <span v-if="entry?.located" class="correct__done">已完成</span>
          </h3>
          <div class="correct__stage-row">
            <div class="correct__stage-main">
              <ol class="correct__steps" data-test="correct-steps">
            <li
              v-for="(step, idx) in store.currentItem.steps"
              :key="step.ordinal"
              class="correct__step"
            >
              <!-- V2.2.0：关键步骤之间的推理过程文字，只读不可点击。 -->
              <div
                v-if="step.lead_md"
                class="correct__step-lead"
                data-test="correct-step-lead"
                v-html="statementHtml(step.lead_md)"
              />
              <!-- V3.5.0：选对出错的行 → 这一行原地放大，点哪改哪。 -->
              <div
                v-if="entry && lineIdx === idx"
                ref="zoomRef"
                class="correct__zoom"
                :class="{ 'correct__zoom--done': store.currentItem.stage === 'corrected' }"
                :data-test="`correct-zoom-${idx}`"
              >
                <!-- 错误步骤写在纸条上；改对后撕碎飘落，原处画上绿勾。 -->
                <ErrorSlip
                  :key="store.currentItem.id"
                  :html="stepHtml(step.latex)"
                  :ordinal="step.ordinal"
                  :torn="store.currentItem.stage === 'corrected'"
                  @torn="onTorn"
                />
                <div
                  v-if="store.currentItem.stage === 'corrected'"
                  class="correct__victory"
                  :class="{ 'correct__victory--fresh': victory || tearing }"
                  role="status"
                  data-test="correct-victory"
                >
                  <!-- 撕纸期间先占住位置，下方的式子不会跳动。 -->
                  <DrawnCheck v-if="!tearing" :size="victory ? 104 : 44" :still="!victory" />
                  <div v-if="!tearing">
                    <p class="correct__victory-title">{{ victory ?? "这一步已订正" }}</p>
                    <p v-if="victory && streak > 1" class="correct__victory-streak">
                      这次已经改对 {{ streak }} 道
                    </p>
                  </div>
                </div>
                <ErrorLineFix
                  :entry="entry"
                  :stage="store.currentItem.stage"
                  :original="step.latex"
                  @change="entry.correctedLatex = $event"
                  @submit="onCorrect"
                  @assist="onAssist"
                />
              </div>
              <button
                v-else
                type="button"
                class="correct__step-btn"
                :class="{
                  'correct__step-btn--picked': entry?.guessIdx === idx,
                }"
                :disabled="entry?.located"
                :data-test="`correct-guess-${idx}`"
                @click="onGuess(idx, $event)"
              >
                <span class="correct__step-ordinal">步骤 {{ step.ordinal }}</span>
                <span class="correct__step-latex" v-html="stepHtml(step.latex)" />
              </button>
            </li>
              </ol>
            </div>
            <div class="correct__orb-col">
              <button
                type="button"
                class="correct__hint-orb"
                :disabled="hintState?.busy || hintMaxed"
                :aria-label="hintMaxed ? '提示已给完' : '获取提示'"
                data-test="correct-hint"
                @click="onHint"
              >
                <span class="correct__orb-core" aria-hidden="true">AI</span>
              </button>
              <span class="correct__orb-label" aria-hidden="true">
                {{
                  hintMaxed
                    ? "已是最直白提示"
                    : hintState?.busy
                      ? "提示生成中…"
                      : hintState?.level
                        ? `提示 ${hintState.level}/${hintState.max_level} · 再直白一点`
                        : "提示"
                }}
              </span>
            </div>
          </div>

          <!-- 分级提示气泡：一级比一级直白，布局内占位不遮挡步骤。 -->
          <div
            v-if="hintState?.hint_md"
            class="correct__bubble correct__bubble--hint"
            data-test="correct-hint-md"
          >
            <span class="correct__bubble-tag">
              提示 {{ hintState.level }}/{{ hintState.max_level }}
            </span>
            <AiMarkdown :text="hintState.hint_md" />
          </div>
          <p v-if="hintState?.error" class="correct__hint-error" role="alert">
            {{ hintState.error }}
          </p>

          <p v-if="store.step1Feedback" class="correct__feedback" role="status">
            {{ store.step1Feedback }}
          </p>
            </section>

        <!-- 台阶二：错因解释（SSE，唯一 AI 入口） -->
        <section
          v-if="entry?.located"
          class="correct__stage-block"
          aria-label="第二步：错因解释"
        >
          <h3 class="correct__stage-title">
            第二步 · 看看这一步为什么错（可选）
            <span
              v-if="store.currentItem.stage === 'explained' || store.currentItem.stage === 'corrected'"
              class="correct__done"
            >
              已完成
            </span>
          </h3>
          <!-- V2.1.1（契约5）：分级解释——首次「生成错因解释」，之后「进一步解释」，
               L3 到顶后禁用（已是最直白解释）。 -->
          <NButton
            size="small"
            type="primary"
            :disabled="entry.explaining || explainMaxed"
            data-test="correct-explain"
            @click="onExplain"
          >
            {{
              entry.explaining
                ? "解释生成中…"
                : explainMaxed
                  ? "已是最直白解释"
                  : entry.explanation
                    ? "进一步解释"
                    : "生成错因解释"
            }}
          </NButton>
          <!-- 错因解释含公式/加粗：走 AiMarkdown（KaTeX + DOMPurify）而非裸文本。 -->
          <div
            v-if="entry.explanation"
            class="correct__explanation"
            data-test="correct-explanation"
          >
            <!-- 等级角标 L1/3：文本分级，不用颜色深浅（防泄露纪律的视觉延伸）。 -->
            <span
              v-if="explainBadge"
              class="correct__explain-badge"
              data-test="correct-explain-level"
            >
              {{ explainBadge }}
            </span>
            <AiMarkdown :text="entry.explanation" />
          </div>
        </section>

        <!-- 台阶三兜底：旧后端恢复的进度不知道是哪一行，面板放在这里。 -->
        <section
          v-if="entry?.located && lineIdx === null"
          class="correct__stage-block"
          aria-label="订正验证"
        >
          <h3 class="correct__stage-title">
            写出正确的步骤
            <span v-if="store.currentItem.stage === 'corrected'" class="correct__done">已订正</span>
          </h3>
          <ErrorLineFix
            :entry="entry"
            :stage="store.currentItem.stage"
            original=""
            @change="entry.correctedLatex = $event"
            @submit="onCorrect"
            @assist="onAssist"
          />
        </section>
          </div>
        </div>
      </div>
    </Transition>

    <!-- V2.0.4 出题选书弹窗：点「自动命制」先在这里选知识库。 -->
    <Transition name="correct-pick">
      <div
        v-if="pickOpen"
        class="correct-pick"
        role="dialog"
        aria-modal="true"
        aria-label="选择出题书籍"
        data-test="correct-pick-modal"
      >
        <div class="correct-pick__backdrop" data-test="correct-pick-backdrop" @click="onPickCancel" />
        <div class="correct-pick__card">
          <h3 class="correct-pick__title">命制一道找茬题</h3>
          <p class="correct-pick__desc">AI 会在解答里藏一处概念性错误，等你来指出。</p>
          <GeneratePicker
            :spaces="reader.spaces"
            :loading="reader.spacesLoading"
            :picked-slug="pickedSlug"
            test-prefix="correct-pick"
            @generate="onPickGenerate"
          />
          <div class="correct-pick__actions">
            <NButton size="small" secondary data-test="correct-pick-cancel" @click="onPickCancel">
              取消
            </NButton>
          </div>
        </div>
      </div>
    </Transition>

    <SolveQuotaModal />
  </section>
</template>

<style scoped>
/* 外壳主区 overflow:hidden + body 锁滚：页面自己必须是全高滚动容器
   （与 HomeView / SolveView 同惯例），否则整页滚不动。 */
.correct {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--sp-5) var(--sp-4);
}

.correct__inner {
  max-width: var(--prose-max);
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.correct__head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.correct__title {
  margin: 0;
  font-size: var(--fs-xl);
  font-weight: 700;
  color: var(--c-text);
}

.correct__space {
  min-width: 180px;
  flex: 1;
  max-width: 320px;
}

.correct__intro {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  line-height: var(--lh-prose);
}

.correct__spin {
  margin: var(--sp-6) auto;
}

.correct__queue-tools {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.correct__queue-hint {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.correct__queue-price {
  font-size: var(--fs-xs);
  font-weight: 650;
  color: var(--c-accent);
  white-space: nowrap;
}

.correct__generate-error {
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--r-md);
  background: var(--co-danger-bg);
  color: var(--co-danger-title);
  font-size: var(--fs-sm);
}

.correct__source {
  flex: none;
  font-size: var(--fs-xs);
  padding: 2px 10px;
  border-radius: 999px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
}

.correct__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.correct__review {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3);
  border-radius: 12px;
  background: var(--c-bg-sunken);
  font-size: var(--fs-sm);
}

.correct__review-line {
  margin: 0;
}

.correct__weak {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.correct__weak-label {
  color: var(--c-text-muted);
}

.correct__weak-chip {
  min-height: 32px;
  padding: 0 12px;
  border: 1px solid var(--c-accent);
  border-radius: 999px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
}

.correct__item--due {
  border-color: var(--c-accent) !important;
}

.correct__tag,
.correct__due {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
}

.correct__item--due .correct__due {
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-weight: 650;
}

.correct__after {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-3);
  border-radius: 12px;
  background: var(--c-accent-soft);
  font-size: var(--fs-sm);
}

.correct__after p {
  margin: 0;
  flex: 1 1 16em;
}

.correct__item {
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-1);
}

.correct__item-head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.correct__item-title {
  margin: 0;
  flex: 1;
  font-size: var(--fs-base);
  font-weight: 650;
}

.correct__stage {
  flex: none;
  font-size: var(--fs-xs);
  padding: 2px 10px;
  border-radius: 999px;
  background: var(--co-hint-bg);
  color: var(--co-hint-title);
}

.correct__detail-title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 650;
}

.correct__statement {
  font-size: var(--fs-base);
  line-height: var(--lh-prose);
  overflow-wrap: break-word;
}

.correct__stage-block {
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  box-shadow: var(--nm-raised-sm);
}

.correct__stage-title {
  margin: 0;
  font-size: var(--fs-base);
  font-weight: 650;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.correct__done {
  font-size: var(--fs-xs);
  padding: 2px 10px;
  border-radius: 999px;
  background: var(--co-answer-bg);
  color: var(--co-answer-title);
}

.correct__steps {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

/* V2.2.0：关键步骤之间的推理过程文字——只读排版，无点击语义。 */
.correct__step-lead {
  margin: 0 0 var(--sp-1);
  padding: 0 var(--sp-2);
  font-size: var(--fs-sm);
  line-height: var(--lh-prose);
  color: var(--c-text-muted);
  user-select: text;
}

.correct__step-lead :deep(p) {
  margin: 0;
}

.correct__step-btn {
  width: 100%;
  min-height: 44px;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.correct__step-btn:hover:not(:disabled) {
  border-color: var(--c-accent);
}

.correct__step-btn--picked {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.correct__zoom {
  padding: var(--sp-4);
  border: 2px solid var(--c-accent);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-2);
  animation: correct-zoom-in 240ms ease-out;
  transform-origin: top center;
}

.correct__zoom--done {
  border-color: var(--c-success);
}

.correct__victory {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--sp-4);
  padding: var(--sp-2) 0 var(--sp-4);
}

.correct__victory--fresh {
  min-height: 164px;
}

.correct__victory p {
  margin: 0;
}

.correct__victory-title {
  font-size: var(--fs-lg);
  font-weight: 650;
  color: var(--co-answer-title);
}

.correct__victory--fresh .correct__victory-title {
  font-size: var(--fs-xl);
  animation: correct-say 420ms 620ms cubic-bezier(0.2, 0.9, 0.3, 1.2) both;
}

.correct__victory-streak {
  margin-top: var(--sp-1);
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  animation: correct-say 420ms 820ms ease-out both;
}

@keyframes correct-say {
  from {
    opacity: 0;
    transform: translateX(-12px);
  }
}

@keyframes correct-zoom-in {
  from {
    opacity: 0.4;
    transform: scale(0.94);
  }
}

@media (prefers-reduced-motion: reduce) {
  .correct__zoom,
  .correct__victory--fresh .correct__victory-title,
  .correct__victory-streak {
    animation: none;
  }
}

.correct__step-btn:disabled {
  cursor: default;
  opacity: 0.85;
}

.correct__step-ordinal {
  flex: none;
  font-size: var(--fs-xs);
  font-weight: 650;
  color: var(--c-text-muted);
}

.correct__step-latex {
  flex: 1;
  min-width: 0;
  font-size: var(--fs-sm);
  overflow-wrap: anywhere;
}

.correct__step-latex :deep(.katex-display) {
  margin: 0;
}

.correct__feedback {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.correct__explanation {
  padding: var(--sp-3);
  border-radius: var(--r-md);
  background: var(--co-hint-bg);
  color: var(--c-text);
  font-size: var(--fs-sm);
  line-height: var(--lh-prose);
  white-space: pre-wrap;
}

/* V2.1.1（契约5）：解释等级角标 L1/3——文本分级，中性提示档，不用颜色深浅。 */
.correct__explain-badge {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  margin-bottom: var(--sp-1);
  padding: 0 10px;
  border-radius: 999px;
  font-size: var(--fs-xs);
  font-weight: 650;
  background: var(--co-hint-bg);
  color: var(--co-hint-title);
  border: 1px solid color-mix(in srgb, var(--co-hint-edge) 35%, transparent);
}

/* ---- V2.1.1（契约1）：未选书时的最近两区（与陪写页 solve__recent-* 同范式） ---- */
.correct__recent-guide {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.correct__recent {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.correct__recent-title {
  margin: 0;
  font-size: var(--fs-base);
  font-weight: 650;
  color: var(--c-text);
}

.correct__recent-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.correct__recent-item {
  width: 100%;
  min-height: 44px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color 160ms ease;
  box-shadow: var(--nm-raised);
}

.correct__recent-item:hover:not(:disabled) {
  border-color: var(--c-accent);
}

.correct__recent-item:disabled {
  opacity: 0.6;
  cursor: default;
}

.correct__recent-name {
  font-weight: 650;
  overflow-wrap: anywhere;
}

.correct__recent-meta {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

/* ---- V2.0.6 全屏订正面板：米色点状纸背景（与大题陪写 .solve-panel 同配方） ---- */
.correct-panel {
  position: fixed;
  inset: 0;
  /* 高于外壳（header/drawer/overlay），低于选书弹窗（+60）与额度购买弹窗。 */
  z-index: calc(var(--z-overlay) + 40);
  /* V2.2.0：显式文字色，避免继承外壳在深浅色切换后玩法卡读不出。 */
  color: var(--c-text);
  background-color: var(--c-paper-bg, var(--c-bg));
  background-image: radial-gradient(
    var(--c-paper-dot, var(--c-border)) 1px,
    transparent 1.4px
  );
  background-size: 22px 22px;
}

.correct-panel__scroll {
  height: 100%;
  overflow-y: auto;
  overflow-x: auto;
  overscroll-behavior: contain;
}

.correct-panel__content {
  max-width: 860px;
  margin: 0 auto;
  padding: var(--sp-5) var(--sp-5) calc(var(--sp-7) + env(safe-area-inset-bottom, 0px));
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.correct-panel__top {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
}

.correct-panel__back {
  flex: none;
  width: 44px;
  height: 44px;
  border-radius: 50%;
  border: 1px solid var(--nm-edge);
  background: var(--c-bg-elev);
  color: var(--c-text);
  display: grid;
  place-items: center;
  cursor: pointer;
  box-shadow: var(--shadow-1);
}

.correct-panel__back:hover {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.correct-panel__top-label {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

/* V2.1.2 / V2.2.0：再做一遍——任意进度可用的醒目实底主按钮。 */
.correct__restart {
  margin-left: auto;
  background: var(--c-accent);
  color: var(--c-on-accent);
  border-radius: 10px;
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.correct__restart:hover {
  filter: brightness(1.08);
}

/* 面板内卡片：圆角 16px、细边框，与陪写面板一致。 */
.correct-panel .correct__statement,
.correct-panel .correct__stage-block {
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: 16px;
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-1);
}

.correct-panel .correct__stage-block {
  background: color-mix(in srgb, var(--c-bg-elev) 92%, transparent);
}

/* 进入动效：0.92 缩放 + 透明 → 1；离开缩小消失（reduced-motion 关闭）。 */
.correct-panel-enter-active {
  transition: opacity 340ms ease-out, transform 340ms ease-out;
}

.correct-panel-leave-active {
  transition: opacity 200ms ease-in, transform 200ms ease-in;
}

.correct-panel-enter-from,
.correct-panel-leave-to {
  opacity: 0;
  transform: scale(0.92);
}

/* ---- 模式说明卡（配方同陪写 .solve__mode-card） ---- */
.correct__mode-card {
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid color-mix(in srgb, var(--c-accent) 35%, transparent);
  border-radius: var(--r-lg);
  background: var(--c-accent-soft);
}

.correct-panel .correct__mode-card {
  border-radius: 16px;
  box-shadow: var(--shadow-1);
}

.correct__mode-card-title {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-base);
  font-weight: 650;
  color: var(--c-text);
}

.correct__mode-card-list {
  margin: 0;
  padding-left: var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  font-size: var(--fs-sm);
  line-height: var(--lh-prose);
  color: var(--c-text);
}

/* ---- 台阶一行：步骤列表 + 题旁 AI 提示球 ---- */
.correct__stage-row {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-3);
}

.correct__stage-main {
  flex: 1;
  min-width: 0;
}

.correct__orb-col {
  flex: none;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--sp-1);
  width: 96px;
  padding-top: var(--sp-1);
}

.correct__hint-orb {
  width: 48px;
  height: 48px;
  min-width: 44px;
  min-height: 44px;
  border: 0;
  border-radius: 50%;
  cursor: pointer;
  display: grid;
  place-items: center;
  color: var(--c-text-inverse);
  background: linear-gradient(
    135deg,
    var(--c-accent),
    color-mix(in srgb, var(--c-accent) 55%, var(--co-summary-edge))
  );
  animation: correct-orb-glow 2.6s ease-in-out infinite;
}

.correct__hint-orb:hover:not(:disabled) {
  filter: brightness(1.08);
}

.correct__hint-orb:disabled {
  cursor: default;
  animation: none;
  filter: grayscale(0.55);
  opacity: 0.6;
}

.correct__orb-core {
  font-size: var(--fs-xs);
  font-weight: 750;
  letter-spacing: 0.04em;
}

.correct__orb-label {
  font-size: var(--fs-xs);
  line-height: var(--lh-tight);
  color: var(--c-text-muted);
  text-align: center;
}

@keyframes correct-orb-glow {
  0%,
  100% {
    box-shadow: 0 0 0 0 color-mix(in srgb, var(--c-accent) 35%, transparent);
  }
  50% {
    box-shadow: 0 0 18px 5px color-mix(in srgb, var(--c-accent) 38%, transparent);
  }
}

/* ---- 分级提示气泡：布局内占位，带小尾巴，随主题纸感/玻璃感 ---- */
.correct__bubble {
  position: relative;
  margin-top: var(--sp-2);
  margin-left: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: 14px;
  font-size: var(--fs-sm);
  line-height: var(--lh-prose);
  color: var(--c-text);
  background: color-mix(in srgb, var(--c-bg-elev) 82%, transparent);
  backdrop-filter: blur(14px) saturate(1.3);
  -webkit-backdrop-filter: blur(14px) saturate(1.3);
}

.correct__bubble::before {
  content: "";
  position: absolute;
  top: -6px;
  left: 22px;
  width: 10px;
  height: 10px;
  transform: rotate(45deg);
  background: inherit;
  border-left: 1px solid var(--c-border);
  border-top: 1px solid var(--c-border);
}

.correct__bubble-tag {
  display: inline-block;
  margin-bottom: var(--sp-1);
  font-size: var(--fs-xs);
  font-weight: 650;
  color: var(--c-text-muted);
}

.correct__bubble--hint {
  background: color-mix(in srgb, var(--co-hint-bg) 86%, transparent);
  border-color: color-mix(in srgb, var(--co-hint-edge) 35%, transparent);
}

.correct__bubble--hint .correct__bubble-tag {
  color: var(--co-hint-title);
}

.correct__hint-error {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--co-danger-title);
}

/* V2.0.4 出题选书弹窗（遮罩/卡片配方与刷题页一致）。 */
.correct-pick {
  position: fixed;
  inset: 0;
  z-index: calc(var(--z-overlay) + 60);
  display: grid;
  place-items: center;
  padding: var(--sp-4);
}

.correct-pick__backdrop {
  position: absolute;
  inset: 0;
  background: color-mix(in srgb, var(--c-bg-sunken) 62%, transparent);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}

.correct-pick__card {
  position: relative;
  width: min(440px, 100%);
  max-height: min(70vh, 560px);
  overflow-y: auto;
  padding: var(--sp-5);
  border: 1px solid var(--nm-edge);
  border-radius: 16px;
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-3);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.correct-pick__title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 700;
}

.correct-pick__desc {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  line-height: var(--lh-prose);
}

.correct-pick__spin {
  margin: var(--sp-4) auto;
}

.correct-pick__empty {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.correct-pick__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.correct-pick__item {
  width: 100%;
  min-height: 44px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.correct-pick__item:hover {
  border-color: var(--c-accent);
}

.correct-pick__item--picked {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.correct-pick__name {
  font-weight: 650;
  overflow-wrap: anywhere;
}

.correct-pick__count {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.correct-pick__actions {
  display: flex;
  justify-content: flex-end;
}

@media (prefers-reduced-motion: reduce) {
  .correct-panel-enter-active,
  .correct-panel-leave-active {
    transition: none;
  }

  .correct__hint-orb {
    animation: none;
  }
}

/* V2.1.1（契约14）：平板/触屏主操作按钮（解释/提交订正）触控 ≥44px。 */
@media (pointer: coarse) {
  .correct__stage-block :deep(.n-button) {
    min-height: 44px;
  }

  .correct__restart {
    min-height: 44px;
  }
}

@media (max-width: 900px) {
  .correct {
    padding: var(--sp-4) var(--sp-3);
  }

  .correct__space {
    max-width: none;
  }

  .correct-panel__content {
    padding: var(--sp-4) var(--sp-3) calc(var(--sp-6) + env(safe-area-inset-bottom, 0px));
    gap: var(--sp-3);
  }

  .correct-panel .correct__statement {
    font-size: var(--fs-sm);
  }
}

@media (max-width: 640px) {
  .correct__head {
    flex-direction: column;
    align-items: stretch;
  }

  .correct__zoom :deep(.n-button) {
    min-height: 44px;
    flex: 1;
  }

  .correct-panel__content {
    padding: var(--sp-3) var(--sp-2) calc(var(--sp-6) + env(safe-area-inset-bottom, 0px));
  }

  .correct__stage-row {
    flex-direction: column;
  }

  .correct__orb-col {
    flex-direction: row;
    width: auto;
    gap: var(--sp-2);
  }

  .correct__orb-label {
    text-align: left;
  }

  .correct__bubble {
    margin-left: var(--sp-1);
  }
}
</style>
