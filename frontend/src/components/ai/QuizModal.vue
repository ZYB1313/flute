<script setup lang="ts">
/**
 * 命题测验浮窗（E1/E5）：居中 modal，一次一轮（单章速测自选 1-12 题；综合组卷的
 * 题数由重点知识点数决定）、每题 4 个单选项，点选即高亮，
 * 全部作答后才可点「提交批改」；移动端退化为全屏抽屉。
 *
 * 防泄题的组件纪律（E3 第二层，quiz-leak-guard.spec.ts 用金丝雀值钉死）
 * --------------------------------------------------------------
 * 提交**之前**，DOM 里只出现题干与四个选项的文字——`correct_index`、`explain`、
 * `concept_name` 三个字段**一个都不渲染**（不进文本、不进属性、不进 data-*、
 * 不用 v-html）。它们只活在 store 的内存变量里。`submitted` 之后结果视图才渲染
 * 讲解与正确答案。选项的选中态只有 `--selected` 一个类，绝没有「正确项」类。
 *
 * 题号进度（E5 的「第 2/4 题」）
 * --------------------------
 * 逐屏呈现（上一题/下一题 + 可点的题号条），头部常驻 `progressLabel`。逐屏而不是
 * 平铺：移动端全屏抽屉里连排要滚很久，且「第 2/4 题」这种当前题指示
 * 只有逐屏才有意义（与 K3 费曼模式的「第 3/6 题」同一形状）。
 *
 * 关闭浮窗（v2.0.1 需求7a）= 只隐藏，不中断
 * --------------------------------------
 * 点关闭调 `store.hideWindow()`：SSE 继续生成、会话保留（含 generating 活会话），
 * 再次打开直接恢复，不重建流。只有「重新命题」（store.restart）与切书/切模式
 * 才真 abort。降级态关闭时先把通知与对话正文转给对话面板（`aiStore.receiveNotice`），
 * 再隐藏——「降级为普通对话」的会话延续发生在对话面板里，输入框与草稿始终在
 * ai store，不受影响。
 */
import { computed, ref, watch } from "vue";

import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import ChapterMultiSelect from "@/components/ai/ChapterMultiSelect.vue";
import QuizBlueprint from "@/components/ai/QuizBlueprint.vue";
import QuizNotePicker from "@/components/ai/QuizNotePicker.vue";
import { QUIZ_LEVEL_LABELS, SESSION_TYPE_LABELS, type QuizSessionType } from "@/api/quiz";
import { useAiStore } from "@/stores/ai";
import { QUIZ_MAX_COUNT, useQuizStore, type JudgedAnswer } from "@/stores/quiz";

const store = useQuizStore();
const aiStore = useAiStore();

const emit = defineEmits<{ close: [] }>();

/** 会话类型三选一的固定顺序（前置条，D3）。 */
const SESSION_ORDER: QuizSessionType[] = ["diagnostic", "specialized", "review"];
const SESSION_HINTS: Record<QuizSessionType, string> = {
  diagnostic: "先摸底，看看哪里不稳",
  specialized: "专攻薄弱概念，换新情境重考",
  review: "各难度均匀，巩固全篇",
};

/** 题量快捷档；加减号可以定到 1-12 的任意数。 */
const COUNT_PRESETS = [4, 8, 12];

/** 当前题（active 态渲染的唯一定制数据源：刻意只取题干与选项两个字段）。 */
const currentStem = computed(() => store.questions[store.currentIndex]?.stem ?? "");
const currentOptions = computed(() => store.questions[store.currentIndex]?.options ?? []);

/** 层次与分值：只说题型，不透露考点名（E3）。 */
const currentTag = computed(() => {
  const q = store.questions[store.currentIndex];
  if (!q?.level) return "";
  const label = QUIZ_LEVEL_LABELS[q.level];
  return q.score === undefined ? label : `${label} · ${q.score} 分`;
});

/** v2.0.1 需求7b：当前题位尚未命制到 → 显示「第 x 题命制中…」占位。 */
const isPlaceholder = computed(() => store.currentIndex >= store.questions.length);

/** 提交按钮禁用原因（需求7b：命制未完/未答完，文案要说清楚）。 */
const submitHint = computed(() => {
  if (store.pendingCount > 0) {
    return `还有 ${store.pendingCount} 题命制中，收齐并全部作答后可提交`;
  }
  const unanswered = store.answers.filter((a) => a === null).length;
  if (unanswered > 0) {
    return `还有 ${unanswered} 题未作答`;
  }
  return "";
});

/** 1.2.1 需求5：切题滑动方向（下一题向左滑、上一题向右滑）。 */
const slideName = ref("quiz-slide-left");

function goNext(): void {
  slideName.value = "quiz-slide-left";
  store.next();
}

function goTo(index: number): void {
  slideName.value = index < store.currentIndex ? "quiz-slide-right" : "quiz-slide-left";
  store.goTo(index);
}

function goPrev(): void {
  slideName.value = "quiz-slide-right";
  store.prev();
}

/** 结果视图的四元组（题号 / 你的答案 / 正确答案 / 结果），仅 submitted 后存在。 */
const judgedList = computed<JudgedAnswer[]>(() => store.results ?? []);

/** v1.6 需求1：出题等待期的真实进度（正在命制第 xx 题 / 排队位次）。 */
const generatingLabel = computed(() => {
  if (store.queuePosition !== null) {
    return `正在排队…前面约 ${store.queuePosition} 个请求`;
  }
  if (store.generatedCount > 0) {
    return `正在命制第 ${Math.min(store.generatedCount + 1, store.total)} 题（已命制 ${store.generatedCount}/${store.total}）`;
  }
  return "正在命制第 1 题…";
});

/** 难度中文（结果视图里的小徽标）。 */
const DIFFICULTY_LABELS: Record<string, string> = {
  easy: "容易",
  medium: "中等",
  hard: "困难",
};

/**
 * 关闭浮窗（v2.0.1 需求7a）：只隐藏，不 abort——SSE 继续生成、会话保留。
 * 降级态先把通知转给对话面板（E6「降级为普通对话并提示用户」的落点）。
 * 输入框与草稿在 ai store 里，这里从不触碰。
 */
function onClose(): void {
  if (store.status === "degraded") {
    const parts = [store.notice, store.degradedReply].filter((t) => t && t.length > 0);
    if (parts.length > 0) {
      aiStore.receiveNotice(parts.join("\n\n"));
    }
  }
  store.hideWindow();
  emit("close");
}

/** 开始出题（前置条 → generating）。 */
function onStart(): void {
  void store.start();
}

/** v1.7 需求6：切换测试模式（综合测试保留已选章节）。 */
function onMode(m: "single" | "comprehensive"): void {
  store.setMode(m, m === "comprehensive" ? store.chapters : []);
}

/** 多选章节绑定代理。 */
const chaptersModel = computed<string[]>({
  get: () => store.chapters,
  set: (value) => store.setMode("comprehensive", value),
});

/** 综合模式需 >=2 章、且每篇都有正文才可开始。 */
const compReady = computed(
  () =>
    store.mode !== "comprehensive" ||
    (store.chapters.length >= 2 && !store.blueprint?.chapters.some((c) => c.missing)),
);

const startLabel = computed(() => {
  if (store.mode === "single") return `开始出题（${store.count} 题）`;
  return store.blueprint ? `开始组卷（${store.blueprint.count} 题）` : "开始组卷";
});

/** 选篇、模式、会话类型一变就重算题量说明。 */
watch(
  () => [store.status, store.mode, store.noteTitle, store.note?.path, store.chapters.join("|"), store.sessionType],
  () => {
    if (store.status === "choosing") void store.loadBlueprint();
  },
  { immediate: true },
);

const roundLine = computed(() => {
  const r = store.roundScore;
  const paper = judgedList.value.some((item) => item.question.score !== undefined);
  return paper
    ? `本卷得分 ${r.score} / 100，答对 ${r.right} / ${r.count} 题`
    : `本轮答对 ${r.right} / ${r.count} 题`;
});

/** 按考察层次汇总，看得出是概念没清楚还是不会用。 */
const levelRows = computed(() =>
  (["understand", "apply", "integrate"] as const)
    .map((level) => {
      const own = judgedList.value.filter((item) => item.question.level === level);
      return { level, right: own.filter((item) => item.correct).length, count: own.length };
    })
    .filter((row) => row.count > 0),
);

/**
 * 加入复习队列（E5：答错项一键加入）。
 *
 * Args:
 *   index: 题号（0 起）。
 */
function onAddReview(index: number): void {
  void store.addReview(index);
}
</script>

<template>
  <div class="quiz-modal" role="dialog" aria-modal="true" aria-label="命题测验">
    <header class="quiz-modal__header">
      <span class="quiz-modal__title">命题测验</span>
      <span v-if="store.status === 'active'" class="quiz-modal__progress">
        {{ store.progressLabel }}
      </span>
      <button
        class="quiz-modal__close"
        type="button"
        aria-label="隐藏测验浮窗（命题继续，可再次打开）"
        @click="onClose"
      >
        关闭
      </button>
    </header>

    <!-- 前置条：会话类型三选一（D3：控件注入参数，模型不追问）。 -->
    <section v-if="store.status === 'choosing'" class="quiz-modal__body">
      <!-- v1.7 需求6 / V2.3.0：单章速测（选一篇、定题数）与综合组卷（题数看重点）。 -->
      <div class="quiz-modal__mode" role="radiogroup" aria-label="命题方式">
        <button
          type="button"
          role="radio"
          :aria-checked="store.mode === 'single'"
          class="quiz-modal__mode-btn"
          :class="{ 'quiz-modal__mode-btn--active': store.mode === 'single' }"
          data-test="quiz-mode-single"
          @click="onMode('single')"
        >
          单章速测
        </button>
        <button
          type="button"
          role="radio"
          :aria-checked="store.mode === 'comprehensive'"
          class="quiz-modal__mode-btn"
          :class="{ 'quiz-modal__mode-btn--active': store.mode === 'comprehensive' }"
          data-test="quiz-mode-comp"
          @click="onMode('comprehensive')"
        >
          综合组卷
        </button>
      </div>

      <template v-if="store.mode === 'single'">
        <h3 class="quiz-modal__label">考哪一篇</h3>
        <QuizNotePicker />
        <h3 class="quiz-modal__label">出几题</h3>
        <div class="quiz-modal__count" role="group" aria-label="题目数量">
          <button
            type="button"
            class="quiz-modal__step"
            aria-label="少一题"
            data-test="quiz-count-minus"
            :disabled="store.count <= 1"
            @click="store.setCount(store.count - 1)"
          >
            −
          </button>
          <output class="quiz-modal__count-value" data-test="quiz-count">{{ store.count }}</output>
          <button
            type="button"
            class="quiz-modal__step"
            aria-label="多一题"
            data-test="quiz-count-plus"
            :disabled="store.count >= QUIZ_MAX_COUNT"
            @click="store.setCount(store.count + 1)"
          >
            +
          </button>
          <button
            v-for="n in COUNT_PRESETS"
            :key="n"
            type="button"
            class="quiz-modal__preset"
            :class="{ 'quiz-modal__preset--on': store.count === n }"
            :data-test="`quiz-count-${n}`"
            @click="store.setCount(n)"
          >
            {{ n }} 题
          </button>
        </div>
      </template>
      <ChapterMultiSelect v-else v-model="chaptersModel" />
      <QuizBlueprint />

      <h3 class="quiz-modal__label">怎么出</h3>
      <div class="quiz-modal__choices">
        <button
          v-for="type in SESSION_ORDER"
          :key="type"
          type="button"
          class="quiz-modal__choice"
          :class="{ 'quiz-modal__choice--active': store.sessionType === type }"
          :aria-pressed="store.sessionType === type"
          @click="store.choose(type)"
        >
          <span>{{ SESSION_TYPE_LABELS[type] }}</span>
          <small>{{ SESSION_HINTS[type] }}</small>
        </button>
      </div>
      <!-- 1.2.1 任务二：习题章节强触发的拦截提示（开轮前第二道闸）。 -->
      <p v-if="store.error" class="quiz-modal__notice" role="alert" data-test="quiz-setup-error">
        {{ store.error }}
      </p>
      <button
        type="button"
        class="quiz-modal__primary"
        :disabled="store.sessionType === null || !compReady"
        @click="onStart"
      >
        {{ startLabel }}
      </button>
    </section>

    <!-- 出题中：排队动效 + 逐题命制进度（v1.6 需求1），绝不静态死文字。
         v2.0.1 需求8：spinner 在文案右边行内排列，不再居中独占一行。 -->
    <section v-else-if="store.status === 'generating'" class="quiz-modal__body">
      <div class="quiz-modal__generating-row">
        <p class="quiz-modal__hint" data-test="quiz-generating-label">{{ generatingLabel }}</p>
        <span class="quiz-modal__spinner" aria-hidden="true" />
      </div>
      <div class="quiz-modal__dots" aria-hidden="true">
        <span
          v-for="n in store.total"
          :key="n"
          class="quiz-modal__dot"
          :class="{ 'quiz-modal__dot--answered': n <= store.generatedCount }"
        />
      </div>
    </section>

    <!-- 作答态：只有题干与选项文本；答案位置、讲解、考点名一律不渲染（E3）。 -->
    <section v-else-if="store.status === 'active'" class="quiz-modal__body">
      <!-- v2.0.1 需求7b：题号按总题数渲染（含尚未命制到的占位题位），点号直达。 -->
      <div class="quiz-modal__dots" role="group" aria-label="题号">
        <button
          v-for="index in store.total"
          :key="index"
          type="button"
          class="quiz-modal__dot quiz-modal__dot--nav"
          :class="{
            'quiz-modal__dot--current': index - 1 === store.currentIndex,
            'quiz-modal__dot--answered': store.answers[index - 1] != null,
          }"
          :aria-label="`第 ${index} 题${store.answers[index - 1] != null ? '，已答' : ''}`"
          :aria-current="index - 1 === store.currentIndex ? 'true' : undefined"
          @click="goTo(index - 1)"
        >
          {{ index }}
        </button>
      </div>
      <p v-if="store.notice" class="quiz-modal__hint quiz-modal__hint--sub" data-test="quiz-shortfall">
        {{ store.notice }}
      </p>
      <p v-if="currentTag" class="quiz-modal__hint quiz-modal__hint--sub">{{ currentTag }}</p>
      <!-- 1.2.1 需求5：题干+选项按题号 keyed 叠放滑动切换；导航静止不随题滑动。
           v1.7 需求4：题干走 markdown/数学渲染；仍只渲染 stem 字段（E3 不变）。 -->
      <div class="quiz-modal__slide">
        <transition :name="slideName">
          <div :key="store.currentIndex" class="quiz-modal__q">
            <!-- v2.0.1 需求7b：未命制到的题位显示占位（含小 spinner），到达后自动可答。 -->
            <div
              v-if="isPlaceholder"
              class="quiz-modal__pending"
              data-test="quiz-pending-placeholder"
              role="status"
            >
              <span>第 {{ store.currentIndex + 1 }} 题命制中…</span>
              <span class="quiz-modal__spinner quiz-modal__spinner--sm" aria-hidden="true" />
            </div>
            <template v-else>
              <div class="quiz-modal__stem"><AiMarkdown inline :text="currentStem" /></div>
              <div class="quiz-modal__options">
                <button
                  v-for="(option, optionIndex) in currentOptions"
                  :key="optionIndex"
                  type="button"
                  class="quiz-modal__option"
                  :class="{
                    'quiz-modal__option--selected': store.answers[store.currentIndex] === optionIndex,
                  }"
                  @click="store.select(optionIndex)"
                >
                  <AiMarkdown inline :text="option" />
                </button>
              </div>
            </template>
          </div>
        </transition>
      </div>
      <!-- 逐题展示：已上屏的题目可先作答，其余题目仍在命制时如实提示进度。 -->
      <p
        v-if="store.isGenerating"
        class="quiz-modal__hint quiz-modal__hint--sub"
        data-test="quiz-more-coming"
        role="status"
      >
        已命制 {{ store.generatedCount }}/{{ store.total }} 题，其余题目命制中，可先作答…
      </p>
      <div class="quiz-modal__nav">
        <button
          type="button"
          class="quiz-modal__navbtn"
          :disabled="store.currentIndex === 0"
          @click="goPrev()"
        >
          上一题
        </button>
        <!-- v2.0.1 需求7b：导航上限按总题数常量，答完第 1 题即可进占位题位。 -->
        <button
          v-if="store.currentIndex < store.total - 1"
          type="button"
          class="quiz-modal__navbtn"
          @click="goNext()"
        >
          下一题
        </button>
        <button
          v-else
          type="button"
          class="quiz-modal__primary"
          :disabled="!store.allAnswered"
          @click="void store.submit()"
        >
          提交批改
        </button>
      </div>
      <!-- 提交禁用原因说清楚（需求7b）：还有几题命制中 / 还有几题未作答。 -->
      <p
        v-if="submitHint"
        class="quiz-modal__hint quiz-modal__hint--sub"
        data-test="quiz-submit-hint"
        role="status"
      >
        {{ submitHint }}
      </p>
      <button
        type="button"
        class="quiz-modal__regen"
        data-test="quiz-regen"
        @click="store.restart()"
      >
        重新命题
      </button>
    </section>

    <!-- 结果态：讲解/正确答案/概念名只在这里出现（E3 第三层：提交后才渲染）。 -->
    <section v-else-if="store.status === 'submitted'" class="quiz-modal__body">
      <div class="quiz-modal__score" data-test="quiz-round-score">
        <strong>{{ roundLine }}</strong>
        <span v-for="row in levelRows" :key="row.level">
          {{ QUIZ_LEVEL_LABELS[row.level] }} {{ row.right }}/{{ row.count }}
        </span>
      </div>
      <div
        v-for="(judged, index) in judgedList"
        :key="index"
        class="quiz-modal__result"
        :class="{
          'quiz-modal__result--right': judged.correct,
          'quiz-modal__result--wrong': !judged.correct,
        }"
      >
        <p class="quiz-modal__result-head">
          <span>第 {{ index + 1 }} 题</span>
          <span class="quiz-modal__badge" :class="judged.correct ? 'is-right' : 'is-wrong'">
            {{ judged.correct ? "✓ 答对" : "✗ 答错" }}
          </span>
          <span class="quiz-modal__concept">{{ judged.question.concept_name }}</span>
          <span v-if="judged.question.level" class="quiz-modal__difficulty">
            {{ QUIZ_LEVEL_LABELS[judged.question.level] }}
          </span>
          <span class="quiz-modal__difficulty">
            {{ DIFFICULTY_LABELS[judged.question.difficulty] ?? judged.question.difficulty }}
          </span>
          <span v-if="judged.question.chapter" class="quiz-modal__chapter-tag">
            {{ judged.question.chapter }}
          </span>
        </p>
        <div class="quiz-modal__stem quiz-modal__stem--result">
          <AiMarkdown inline :text="judged.question.stem" />
        </div>
        <div class="quiz-modal__answers">
          你的答案：
          <AiMarkdown
            inline
            :text="judged.selected === null ? '未作答' : judged.question.options[judged.selected]"
          />
          <template v-if="!judged.correct">
            ｜正确答案：
            <AiMarkdown inline :text="judged.question.options[judged.question.correct_index]" />
          </template>
        </div>
        <!-- v1.7 需求4：讲解走 markdown/数学渲染；仅 submitted 后渲染（E3 不变）。 -->
        <div class="quiz-modal__explain"><AiMarkdown :text="judged.question.explain" /></div>
        <button
          v-if="!judged.correct"
          type="button"
          class="quiz-modal__review"
          :disabled="store.reviewAdded.includes(index)"
          @click="onAddReview(index)"
        >
          {{ store.reviewAdded.includes(index) ? "已加入复习队列" : "加入复习队列" }}
        </button>
      </div>
      <!-- 每一层都要可选链：原来只护了 mastery，stats 缺失时读 .accuracy 直接
           抛 TypeError，整个结果页白屏 —— 用户刚答完四题却什么都看不到，
           而本地判分其实已经算完了。统计缺失只该让这一行显示占位，
           不该连讲解与对错一起消失。 -->
      <p class="quiz-modal__hint quiz-modal__hint--sub">
        本书累计正确率 {{ store.mastery?.stats?.accuracy ?? "-" }}%
        （答对 {{ store.mastery?.stats?.total_correct ?? 0 }} /
        共 {{ store.mastery?.stats?.total_attempts ?? 0 }} 题）
      </p>
      <button
        type="button"
        class="quiz-modal__regen"
        data-test="quiz-regen"
        @click="store.restart()"
      >
        重新命题
      </button>
    </section>

    <!-- 降级态：E6 的人话通知 + 普通对话正文（关闭时转给对话面板）。 -->
    <section v-else-if="store.status === 'degraded'" class="quiz-modal__body">
      <p class="quiz-modal__notice">{{ store.notice }}</p>
      <!-- V2.0.1 需求5/14：降级对话正文走统一渲染管线（markdown+KaTeX+净化）。 -->
      <AiMarkdown class="quiz-modal__degraded-reply" :text="store.degradedReply" />
      <button type="button" class="quiz-modal__primary" @click="onClose">
        回到对话
      </button>
    </section>

    <!-- 错误态：K4 人话，不暴露 traceback。 -->
    <section v-else-if="store.status === 'error'" class="quiz-modal__body">
      <p class="quiz-modal__notice">{{ store.error }}</p>
      <button type="button" class="quiz-modal__primary" @click="onClose">关闭</button>
    </section>
  </div>
</template>

<style scoped>
.quiz-modal {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  background: rgb(0 0 0 / 42%);
}

/* 居中面板（E1）；小屏变全屏抽屉（E5），并适配安全区。 */
.quiz-modal::before {
  content: "";
  position: absolute;
  inset: 0;
}

.quiz-modal > * {
  position: relative;
}

.quiz-modal__header,
.quiz-modal__body {
  background: var(--c-bg);
  border: 1px solid var(--c-border);
  border-radius: var(--sp-3);
}

.quiz-modal__header {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  width: min(560px, 92vw);
  margin-bottom: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
}

.quiz-modal__title {
  font-weight: 600;
  color: var(--c-text);
}

.quiz-modal__progress {
  flex: 1;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.quiz-modal__close {
  min-height: 32px;
  padding: 0 var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--sp-2);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.quiz-modal__body {
  width: min(560px, 92vw);
  max-height: 80vh;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-4);
}

.quiz-modal__hint {
  color: var(--c-text);
  font-size: var(--fs-sm);
}

.quiz-modal__hint--sub {
  color: var(--c-text-muted);
}

.quiz-modal__choices {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.quiz-modal__choice {
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--sp-2);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  text-align: left;
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.quiz-modal__choice small {
  display: block;
  color: var(--c-text-muted);
}

.quiz-modal__label {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  font-weight: 600;
}

.quiz-modal__count {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.quiz-modal__step,
.quiz-modal__preset {
  min-width: 44px;
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--sp-2);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  font: inherit;
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.quiz-modal__step:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.quiz-modal__preset--on {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.quiz-modal__count-value {
  min-width: 2.2em;
  font-size: var(--fs-xl);
  font-weight: 600;
  text-align: center;
  font-variant-numeric: tabular-nums;
}

.quiz-modal__score {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--sp-1) var(--sp-4);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.quiz-modal__score strong {
  flex-basis: 100%;
  color: var(--c-text);
  font-size: var(--fs-lg);
}

.quiz-modal__choice--active {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.quiz-modal__primary {
  min-height: 44px;
  padding: 0 var(--sp-4);
  border: none;
  border-radius: var(--sp-2);
  background: var(--c-accent);
  color: #fff;
  cursor: pointer;
  /* v1.8：吸底，选完章节后开始按钮始终可见，不被长列表挤出视口。 */
  position: sticky;
  bottom: 0;
  z-index: 1;
  box-shadow: 0 -8px 16px var(--c-bg);
}

.quiz-modal__primary:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

/* v2.0.1 需求8：spinner 行内排在命制文案右边（inline-flex），不再居中。 */
.quiz-modal__generating-row {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.quiz-modal__spinner {
  flex: none;
  width: 18px;
  height: 18px;
  border: 2px solid var(--c-border);
  border-top-color: var(--c-text-muted);
  border-radius: 50%;
  animation: quiz-modal-spin 0.8s linear infinite;
}

.quiz-modal__spinner--sm {
  width: 14px;
  height: 14px;
}

/* v2.0.1 需求7b：未命制题位的占位行（文案 + 小 spinner 行内排列）。 */
.quiz-modal__pending {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.7;
}

@keyframes quiz-modal-spin {
  to {
    transform: rotate(360deg);
  }
}

.quiz-modal__dots {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.quiz-modal__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--c-border);
}

.quiz-modal__dot--answered {
  background: var(--c-accent);
}

.quiz-modal__dot--nav {
  width: 34px;
  height: 34px;
  border: 1px solid transparent;
  border-radius: var(--r-sm);
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.quiz-modal__dot--nav.quiz-modal__dot--answered {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
  color: var(--c-text);
}

@media (pointer: coarse) {
  .quiz-modal__dot--nav {
    width: 44px;
    height: 44px;
  }
}

.quiz-modal__dot--current {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

.quiz-modal__stem {
  color: var(--c-text);
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

.quiz-modal__stem--result {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.quiz-modal__options {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

/* 选项触控区不小于 44px（E5）。 */
.quiz-modal__option {
  min-height: 44px;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--sp-2);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  text-align: left;
  line-height: 1.6;
  cursor: pointer;
  word-break: break-word;
  box-shadow: var(--nm-inset-sm);
}

.quiz-modal__option--selected {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.quiz-modal__nav {
  display: flex;
  justify-content: space-between;
  gap: var(--sp-2);
}

.quiz-modal__navbtn {
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--sp-2);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.quiz-modal__navbtn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.quiz-modal__result {
  border: 1px solid var(--c-border);
  border-radius: var(--sp-2);
  padding: var(--sp-3);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.quiz-modal__result--right {
  border-left: 4px solid var(--c-safe, #2f9e44);
}

.quiz-modal__result--wrong {
  border-left: 4px solid var(--c-danger, #e03131);
}

.quiz-modal__result-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  color: var(--c-text);
  font-size: var(--fs-sm);
}

.quiz-modal__badge.is-right {
  color: #2f9e44;
}

.quiz-modal__badge.is-wrong {
  color: #e03131;
}

.quiz-modal__concept,
.quiz-modal__difficulty {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.quiz-modal__concept {
  margin-left: auto;
}

/* v1.7 需求6：模式切换与综合章节色签。 */
.quiz-modal__mode {
  display: flex;
  gap: 8px;
}
.quiz-modal__mode-btn {
  flex: 1;
  min-height: 40px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: var(--c-bg-sunken);
  color: var(--c-text);
  cursor: pointer;
  font-size: 14px;
  box-shadow: var(--nm-inset-sm);
}
.quiz-modal__mode-btn--active {
  background: var(--c-accent);
  border-color: var(--c-accent);
  color: #fff;
}
.quiz-modal__chapter-tag {
  background: var(--c-accent-soft);
  color: var(--c-accent);
  border-radius: 999px;
  padding: 1px 8px;
  font-size: 12px;
}

.quiz-modal__answers {
  color: var(--c-text);
  font-size: var(--fs-sm);
  /* v1.7 需求4：内联渲染块与文字混排。 */
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.25em;
}

.quiz-modal__explain {
  color: var(--c-text);
  line-height: 1.7;
  font-size: var(--fs-sm);
}

.quiz-modal__review {
  align-self: flex-start;
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--sp-2);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.quiz-modal__review:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.quiz-modal__regen {
  align-self: center;
  min-height: 36px;
  padding: 0 var(--sp-3);
  border: 1px dashed var(--c-border);
  border-radius: var(--sp-2);
  background: transparent;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  cursor: pointer;
}

.quiz-modal__regen:hover {
  color: var(--c-text);
  border-color: var(--c-text-muted);
}

.quiz-modal__notice {
  color: var(--c-text);
  line-height: 1.7;
}

.quiz-modal__degraded-reply {
  color: var(--c-text);
  line-height: 1.8;
  white-space: pre-wrap;
}

/* 1.2.1 需求5：切题滑动——新旧题叠放同一格，旧题滑出、新题滑入，方向随导航。 */
.quiz-modal__slide {
  display: grid;
  overflow: hidden;
}
.quiz-modal__slide > * {
  grid-area: 1 / 1;
  min-width: 0;
}
.quiz-modal__q {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}
.quiz-slide-left-enter-active,
.quiz-slide-right-enter-active {
  transition:
    opacity 220ms cubic-bezier(0.25, 1, 0.35, 1),
    transform 260ms cubic-bezier(0.25, 1, 0.35, 1);
}
.quiz-slide-left-leave-active,
.quiz-slide-right-leave-active {
  transition:
    opacity 160ms ease,
    transform 200ms ease;
  pointer-events: none;
}
.quiz-slide-left-enter-from {
  opacity: 0;
  transform: translateX(36px);
}
.quiz-slide-left-leave-to {
  opacity: 0;
  transform: translateX(-36px);
}
.quiz-slide-right-enter-from {
  opacity: 0;
  transform: translateX(-36px);
}
.quiz-slide-right-leave-to {
  opacity: 0;
  transform: translateX(36px);
}
@media (prefers-reduced-motion: reduce) {
  .quiz-slide-left-enter-active,
  .quiz-slide-left-leave-active,
  .quiz-slide-right-enter-active,
  .quiz-slide-right-leave-active {
    transition-duration: 1ms;
  }
  .quiz-slide-left-enter-from,
  .quiz-slide-left-leave-to,
  .quiz-slide-right-enter-from,
  .quiz-slide-right-leave-to {
    transform: none;
  }
}

/* 移动端全屏抽屉（E5），适配安全区。 */
@media (max-width: 768px) {
  .quiz-modal {
    align-items: stretch;
    justify-content: stretch;
  }

  .quiz-modal__header,
  .quiz-modal__body {
    width: 100%;
    max-height: none;
    border-radius: 0;
    padding-top: max(var(--sp-3), env(safe-area-inset-top));
    padding-bottom: max(var(--sp-3), env(safe-area-inset-bottom));
  }
}
</style>
