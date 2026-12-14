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
import { NButton, NSelect, NSpin } from "naive-ui";
import { computed, onMounted, ref } from "vue";

import type { SolveVerdict } from "@/api/solve";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import EmptyState from "@/components/common/EmptyState.vue";
import LatexStepEditor from "@/components/solve/LatexStepEditor.vue";
import SolveModeTabs from "@/components/solve/SolveModeTabs.vue";
import SolveQuotaModal from "@/components/solve/SolveQuotaModal.vue";
import { renderMarkdown } from "@/composables/useMarkdown";
import { useReaderStore } from "@/stores/reader";
import { useSolveStore } from "@/stores/solve";

const store = useSolveStore();
const reader = useReaderStore();

const slug = ref<string | null>(null);

const spaceOptions = computed(() =>
  reader.spaces.map((space) => ({ value: space.slug, label: space.name })),
);

const STAGE_LABEL: Record<string, string> = {
  none: "待定位",
  located: "已定位",
  explained: "已解释",
  corrected: "已订正",
};

const VERDICT_LABEL: Record<SolveVerdict, string> = {
  correct: "正确",
  incorrect: "错误",
  uncertain: "待确认",
  skipped: "已跳过",
};

function statementHtml(md: string): string {
  return renderMarkdown(md);
}

async function onSpaceChange(next: string): Promise<void> {
  slug.value = next;
  store.closeErrorItem();
  await store.loadErrorItems(next);
}

function onOpen(itemId: string): void {
  store.openErrorItem(itemId);
}

function onClose(): void {
  store.closeErrorItem();
}

async function onGuess(idx: number): Promise<void> {
  if (!store.currentItemId) return;
  await store.submitStep1(store.currentItemId, idx);
}

async function onExplain(): Promise<void> {
  if (!store.currentItemId) return;
  await store.runStep2(store.currentItemId);
}

async function onCorrect(): Promise<void> {
  if (!store.currentItemId) return;
  await store.submitStep3(store.currentItemId);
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
async function onPickGenerate(target: string): Promise<void> {
  pickOpen.value = false;
  slug.value = target;
  await store.generateCorrection(target);
}

/** 当前条目的本地进度（不存在时给空态，模板不写空指针）。 */
const entry = computed(() =>
  store.currentItemId ? store.progressFor(store.currentItemId) : null,
);

onMounted(async () => {
  void store.loadQuota();
  if (reader.spaces.length === 0) {
    await reader.loadSpaces();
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
        三步订正：先自己找出第一个错步，再看错因解释，最后写出正确步骤。
        猜错不扣分，判不了的步骤不扣分。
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

      <!-- 队列 -->
      <template v-else-if="!store.currentItem">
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
          <span class="correct__queue-hint">
            点击后在弹窗里选一本书，系统把关键步骤改成概念性错误，等你来指出。
          </span>
        </div>
        <p v-if="store.generateError" class="correct__generate-error" role="alert">
          {{ store.generateError }}
        </p>
        <EmptyState
          v-if="!slug"
          variant="empty"
          title="先选一本书，或直接命制"
          description="在上方选择一本书可浏览待订正错题；点「自动命制一道改错题」，在弹窗里选书后即刻开始。"
        />
        <EmptyState
          v-else-if="store.errorItems.length === 0"
          variant="empty"
          title="暂无待订正的错题"
          description="点击上方按钮自动命制一道；大题陪写中答错的步骤也会自动进入这里。"
        />
        <ul v-else class="correct__list" data-test="correct-list">
          <li v-for="item in store.errorItems" :key="item.id" class="correct__item">
            <div class="correct__item-head">
              <h2 class="correct__item-title">{{ item.problem_title }}</h2>
              <span
                v-if="item.source === 'auto'"
                class="correct__source"
                :data-test="`correct-source-${item.id}`"
              >
                自动命制
              </span>
              <span class="correct__stage" :data-test="`correct-stage-${item.id}`">
                {{ STAGE_LABEL[item.stage] ?? item.stage }}
              </span>
              <NButton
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

      <!-- 三台阶 -->
      <template v-else>
        <div class="correct__detail-head">
          <h2 class="correct__detail-title">{{ store.currentItem.problem_title }}</h2>
          <NButton size="small" secondary data-test="correct-back" @click="onClose">
            返回队列
          </NButton>
        </div>

        <div class="correct__statement" v-html="statementHtml(store.currentItem.statement_md)" />

        <!-- 台阶一：定位错步。只展示学生自己的作答快照（V-F3）。 -->
        <section class="correct__stage-block" aria-label="第一步：定位错步">
          <h3 class="correct__stage-title">
            第一步 · 找出第一个出错的步骤
            <span v-if="entry?.located" class="correct__done">已完成</span>
          </h3>
          <ol class="correct__steps" data-test="correct-steps">
            <li
              v-for="(step, idx) in store.currentItem.steps"
              :key="step.ordinal"
              class="correct__step"
            >
              <button
                type="button"
                class="correct__step-btn"
                :class="{
                  'correct__step-btn--picked': entry?.guessIdx === idx,
                  'correct__step-btn--located': entry?.located && entry?.guessIdx === idx,
                }"
                :disabled="entry?.located"
                :data-test="`correct-guess-${idx}`"
                @click="onGuess(idx)"
              >
                <span class="correct__step-ordinal">步骤 {{ step.ordinal }}</span>
                <code class="correct__step-latex">{{ step.latex }}</code>
                <span
                  class="correct__mini-verdict"
                  :class="`correct__mini-verdict--${step.verdict}`"
                >
                  {{ VERDICT_LABEL[step.verdict] }}
                </span>
              </button>
            </li>
          </ol>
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
            第二步 · 看看这一步为什么错
            <span
              v-if="store.currentItem.stage === 'explained' || store.currentItem.stage === 'corrected'"
              class="correct__done"
            >
              已完成
            </span>
          </h3>
          <NButton
            size="small"
            type="primary"
            :disabled="entry.explaining"
            data-test="correct-explain"
            @click="onExplain"
          >
            {{ entry.explaining ? "解释生成中…" : entry.explanation ? "重新生成解释" : "生成错因解释" }}
          </NButton>
          <!-- 错因解释含公式/加粗：走 AiMarkdown（KaTeX + DOMPurify）而非裸文本。 -->
          <div
            v-if="entry.explanation"
            class="correct__explanation"
            data-test="correct-explanation"
          >
            <AiMarkdown :text="entry.explanation" />
          </div>
        </section>

        <!-- 台阶三：订正验证（符号检查，零模型） -->
        <section
          v-if="entry?.located && (store.currentItem.stage === 'explained' || store.currentItem.stage === 'corrected' || entry.explanation)"
          class="correct__stage-block"
          aria-label="第三步：订正验证"
        >
          <h3 class="correct__stage-title">
            第三步 · 写出正确的步骤
            <span v-if="store.currentItem.stage === 'corrected'" class="correct__done">
              已订正
            </span>
          </h3>
          <LatexStepEditor
            :model-value="entry.correctedLatex"
            :disabled="entry.correcting || store.currentItem.stage === 'corrected'"
            placeholder="写出这一步正确的 LaTeX 表达式…"
            compact
            @update:model-value="(v: string) => { if (entry) entry.correctedLatex = v; }"
          />
          <div class="correct__stage-actions">
            <NButton
              size="small"
              type="primary"
              :disabled="entry.correcting || !entry.correctedLatex.trim() || store.currentItem.stage === 'corrected'"
              data-test="correct-submit"
              @click="onCorrect"
            >
              {{ entry.correcting ? "验证中…" : "提交订正" }}
            </NButton>
            <span
              v-if="entry.correctedVerdict"
              class="correct__verdict"
              :class="`correct__verdict--${entry.correctedVerdict}`"
              data-test="correct-verdict"
            >
              {{ VERDICT_LABEL[entry.correctedVerdict] }}
            </span>
          </div>
          <p v-if="entry.correctedVerdict === 'uncertain'" class="correct__note">
            这一步暂时判不了，不扣分。可以换个等价写法再试。
          </p>
          <p v-if="entry.correctedVerdict === 'incorrect'" class="correct__note">
            与参考思路不一致，再想想这一步的依据。
          </p>
        </section>
      </template>
    </div>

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
          <h3 class="correct-pick__title">选一本书，命制一道改错题</h3>
          <p class="correct-pick__desc">系统会把所选书籍题目的关键步骤改成概念性错误，等你来指出。</p>
          <NSpin v-if="reader.spacesLoading" class="correct-pick__spin" />
          <p v-else-if="reader.spaces.length === 0" class="correct-pick__empty">
            还没有可用的书籍，先去首页创建或导入知识库。
          </p>
          <ul v-else class="correct-pick__list">
            <li v-for="space in reader.spaces" :key="space.slug">
              <button
                type="button"
                class="correct-pick__item"
                :class="{ 'correct-pick__item--picked': pickedSlug === space.slug }"
                :data-test="`correct-pick-${space.slug}`"
                @click="onPickGenerate(space.slug)"
              >
                <span class="correct-pick__name">{{ space.name }}</span>
                <span class="correct-pick__count">{{ space.node_count }} 个节点</span>
              </button>
            </li>
          </ul>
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

.correct__item {
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--c-border);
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

.correct__detail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  flex-wrap: wrap;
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
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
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

.correct__step-btn {
  width: 100%;
  min-height: 44px;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.correct__step-btn:hover:not(:disabled) {
  border-color: var(--c-accent);
}

.correct__step-btn--picked {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.correct__step-btn--located {
  border-color: var(--c-success);
  background: var(--co-answer-bg);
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
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: var(--fs-sm);
  overflow-wrap: anywhere;
}

.correct__mini-verdict {
  flex: none;
  font-size: var(--fs-xs);
  padding: 1px 8px;
  border-radius: 999px;
}

.correct__mini-verdict--correct {
  background: var(--co-answer-bg);
  color: var(--co-answer-title);
}

.correct__mini-verdict--incorrect {
  background: var(--co-danger-bg);
  color: var(--co-danger-title);
}

.correct__mini-verdict--uncertain {
  background: var(--co-neutral-bg);
  color: var(--co-neutral-title);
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

.correct__stage-actions {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.correct__verdict {
  font-size: var(--fs-xs);
  font-weight: 650;
  padding: 2px 10px;
  border-radius: 999px;
}

.correct__verdict--correct {
  background: var(--co-answer-bg);
  color: var(--co-answer-title);
}

.correct__verdict--incorrect {
  background: var(--co-danger-bg);
  color: var(--co-danger-title);
}

.correct__verdict--uncertain {
  background: var(--co-neutral-bg);
  color: var(--co-neutral-title);
}

.correct__note {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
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
  border: 1px solid var(--c-border);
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
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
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

@media (max-width: 900px) {
  .correct {
    padding: var(--sp-4) var(--sp-3);
  }

  .correct__space {
    max-width: none;
  }
}

@media (max-width: 640px) {
  .correct__head {
    flex-direction: column;
    align-items: stretch;
  }

  .correct__stage-actions :deep(.n-button) {
    min-height: 44px;
    flex: 1;
  }
}
</style>