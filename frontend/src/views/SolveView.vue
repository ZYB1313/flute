<script setup lang="ts">
/**
 * V2.0.0 大题刷题（V-A1）：选书 → 题列表 → 分步作答 → 收尾汇总。
 *
 * 判定纪律（V-D2）：correct 绿 / incorrect 红 / uncertain 灰「待确认」。
 * uncertain 不扣分、不进错题队列，徽标旁给「申诉复核」出口。
 *
 * 防泄露（V-F3）：页面只渲染后端投影的题面与公开参考步骤；类型里没有
 * first_error_idx / 标准错因 / 标准答案，DOM 自然写不进去。参考步骤默认
 * 折叠（details），学生先自己写，写完才展开对照 —— 答案不预先糊在脸上。
 *
 * 平板/电脑适配：tokens.css 变量 + useViewport 断点；触控目标 ≥44px；
 * ≤900 单列，≤640 工具条换行。
 */
import { NButton, NSelect, NSpin } from "naive-ui";
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import { renderMarkdown } from "@/composables/useMarkdown";
import { useViewport } from "@/composables/useViewport";
import EmptyState from "@/components/common/EmptyState.vue";
import LatexStepEditor from "@/components/solve/LatexStepEditor.vue";
import SolveModeTabs from "@/components/solve/SolveModeTabs.vue";
import SolveQuotaModal from "@/components/solve/SolveQuotaModal.vue";
import { useReaderStore } from "@/stores/reader";
import { useSolveStore } from "@/stores/solve";
import type { SolveVerdict } from "@/api/solve";

const store = useSolveStore();
const reader = useReaderStore();
const router = useRouter();
const { isCompact } = useViewport();

const slug = ref<string | null>(null);

const spaceOptions = computed(() =>
  reader.spaces.map((space) => ({ value: space.slug, label: space.name })),
);

/** 题面渲染（本地 KaTeX，无 CDN）。 */
function statementHtml(md: string): string {
  return renderMarkdown(md);
}

/** 参考步骤渲染。 */
function refStepHtml(md: string): string {
  return renderMarkdown(md);
}

const VERDICT_LABEL: Record<SolveVerdict, string> = {
  correct: "正确",
  incorrect: "错误",
  uncertain: "待确认",
};

function verdictClass(verdict: SolveVerdict | null): string {
  if (!verdict) return "";
  return `solve__verdict--${verdict}`;
}

async function onSpaceChange(next: string): Promise<void> {
  slug.value = next;
  await store.loadProblems(next);
}

async function onStart(problemId: string): Promise<void> {
  await store.startProblem(problemId);
}

async function onSubmitStep(ordinal: number): Promise<void> {
  await store.submitStep(ordinal);
}

async function onComplete(): Promise<void> {
  await store.completeAttempt();
}

function onLeave(): void {
  store.leaveProblem();
}

function goCorrect(): void {
  void router.push({ name: "correct" });
}

/** 申诉复核：把该步与参考答案再查一次（uncertain 的出口，不扣分）。 */
const appealing = ref<number | null>(null);
async function onAppeal(ordinal: number): Promise<void> {
  const step = store.steps.find((s) => s.ordinal === ordinal);
  const problem = store.currentProblem;
  if (!step || !problem) return;
  const refStep = problem.ref_steps.find((r) => r.ordinal === ordinal);
  if (!refStep) return;
  appealing.value = ordinal;
  try {
    // 参考步骤 md 里的公式段交给后端同一套白名单解析；这里直接传 md，
    // 后端 step_latex_from_md 同口径抽取。
    const verdict = await store.appealCheck(step.latex, refStep.step_md);
    step.verdict = verdict;
  } finally {
    appealing.value = null;
  }
}

onMounted(async () => {
  void store.loadQuota();
  if (reader.spaces.length === 0) {
    await reader.loadSpaces();
  }
  slug.value = reader.currentSpaceSlug ?? reader.spaces[0]?.slug ?? null;
  if (slug.value) await store.loadProblems(slug.value);
});
</script>

<template>
  <section class="solve" aria-label="刷题 · 大题陪写">
    <div class="solve__inner">
      <header class="solve__head">
        <h1 class="solve__title">刷题</h1>
        <NSelect
          class="solve__space"
          :value="slug"
          :options="spaceOptions"
          placeholder="选择一本书"
          @update:value="onSpaceChange"
        />
      </header>

      <SolveModeTabs />

      <p class="solve__intro">
        按步骤写出你的推导，每一步即时判定。<strong>「待确认」不是错误</strong>：
        判不了的步骤不扣分，可以申诉复核。
      </p>

      <!-- 功能未开放 / 加载失败 -->
      <EmptyState
        v-if="store.featureDisabled"
        variant="no-access"
        title="功能未开放"
        description="大题刷题暂未开放，请联系站主开启。"
      />
      <EmptyState
        v-else-if="store.problemsError"
        variant="error"
        title="加载失败"
        :description="store.problemsError"
      />

      <NSpin v-else-if="store.problemsLoading" class="solve__spin" />

      <!-- 题列表 -->
      <template v-else-if="!store.attemptId">
        <EmptyState
          v-if="store.problems.length === 0"
          variant="empty"
          title="本书暂无可刷的题目"
          description="题目由系统从本书练习页自动命制，上传自定义题库的功能后续开放。"
        />
        <ul v-else class="solve__list" data-test="solve-problem-list">
          <li v-for="problem in store.problems" :key="problem.id" class="solve__problem">
            <div class="solve__problem-head">
              <span class="solve__problem-ordinal">第 {{ problem.ordinal }} 题</span>
              <h2 class="solve__problem-title">{{ problem.title }}</h2>
              <NButton
                size="small"
                type="primary"
                :disabled="store.starting"
                :data-test="`solve-start-${problem.id}`"
                @click="onStart(problem.id)"
              >
                开始作答
              </NButton>
            </div>
            <div class="solve__statement" v-html="statementHtml(problem.statement_md)" />
          </li>
        </ul>
      </template>

      <!-- 作答区 -->
      <template v-else>
        <div class="solve__attempt-head">
          <h2 class="solve__attempt-title">
            {{ store.currentProblem?.title ?? "作答" }}
          </h2>
          <NButton size="small" secondary data-test="solve-leave" @click="onLeave">
            返回题列表
          </NButton>
        </div>

        <div
          v-if="store.currentProblem"
          class="solve__statement"
          v-html="statementHtml(store.currentProblem.statement_md)"
        />

        <p v-if="store.attemptError" class="solve__error" role="alert">
          {{ store.attemptError }}
        </p>

        <ol class="solve__steps" data-test="solve-steps">
          <li v-for="step in store.steps" :key="step.ordinal" class="solve__step">
            <div class="solve__step-head">
              <span class="solve__step-ordinal">步骤 {{ step.ordinal }}</span>
              <span
                v-if="step.verdict"
                class="solve__verdict"
                :class="verdictClass(step.verdict)"
                :data-test="`solve-verdict-${step.ordinal}`"
              >
                {{ VERDICT_LABEL[step.verdict] }}
              </span>
              <NButton
                v-if="step.verdict === 'uncertain'"
                size="tiny"
                quaternary
                :disabled="appealing === step.ordinal"
                :data-test="`solve-appeal-${step.ordinal}`"
                @click="onAppeal(step.ordinal)"
              >
                申诉复核
              </NButton>
            </div>
            <LatexStepEditor
              :model-value="step.latex"
              :disabled="step.busy || !!store.summary"
              @update:model-value="(v: string) => store.setStepLatex(step.ordinal, v)"
            />
            <div class="solve__step-actions">
              <NButton
                size="small"
                type="primary"
                :disabled="step.busy || !step.latex.trim() || !!store.summary"
                :data-test="`solve-submit-${step.ordinal}`"
                @click="onSubmitStep(step.ordinal)"
              >
                {{ step.busy ? "判定中…" : "提交本步" }}
              </NButton>
            </div>
          </li>
        </ol>

        <div class="solve__footer">
          <NButton size="small" secondary :disabled="!!store.summary" @click="store.addStep()">
            追加一步
          </NButton>
          <NButton
            size="small"
            type="primary"
            :disabled="store.completing || !!store.summary"
            data-test="solve-complete"
            @click="onComplete"
          >
            {{ store.completing ? "收尾中…" : "完成本题" }}
          </NButton>
        </div>

        <!-- 收尾汇总：uncertain 单列，绝不并入错误数 -->
        <div v-if="store.summary" class="solve__summary" data-test="solve-summary">
          <h3 class="solve__summary-title">本题完成</h3>
          <p class="solve__summary-line">
            共 {{ store.summary.steps_total }} 步：
            <span class="solve__verdict solve__verdict--correct">
              正确 {{ store.summary.correct }}
            </span>
            <span class="solve__verdict solve__verdict--incorrect">
              错误 {{ store.summary.incorrect }}
            </span>
            <span class="solve__verdict solve__verdict--uncertain">
              待确认 {{ store.summary.uncertain }}
            </span>
          </p>
          <p v-if="store.summary.incorrect > 0" class="solve__summary-note">
            错误步骤已进入改错队列。
            <button type="button" class="solve__link" @click="goCorrect">去改错题</button>
          </p>
          <p v-else class="solve__summary-note">没有需要订正的步骤，继续保持。</p>
        </div>

        <!-- 参考步骤：默认折叠，写完再看（V-F3 不预先糊答案） -->
        <details v-if="store.currentProblem" class="solve__refs">
          <summary class="solve__refs-summary">
            查看参考步骤（{{ store.currentProblem.ref_steps.length }} 步）
          </summary>
          <ol class="solve__refs-list">
            <li
              v-for="refStep in store.currentProblem.ref_steps"
              :key="refStep.ordinal"
              class="solve__ref-step"
            >
              <span class="solve__step-ordinal">步骤 {{ refStep.ordinal }}</span>
              <div v-html="refStepHtml(refStep.step_md)" />
            </li>
          </ol>
        </details>
      </template>

      <p v-if="isCompact" class="solve__compact-note">
        平板模式：编辑器单列排布，符号面板按钮已加大触控区。
      </p>
    </div>

    <SolveQuotaModal />
  </section>
</template>

<style scoped>
.solve {
  padding: var(--sp-5) var(--sp-4);
}

.solve__inner {
  max-width: var(--prose-max);
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.solve__head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.solve__title {
  margin: 0;
  font-size: var(--fs-xl);
  font-weight: 700;
  color: var(--c-text);
}

.solve__space {
  min-width: 180px;
  flex: 1;
  max-width: 320px;
}

.solve__intro {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  line-height: var(--lh-prose);
}

.solve__spin {
  margin: var(--sp-6) auto;
}

.solve__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.solve__problem {
  padding: var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-1);
}

.solve__problem-head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.solve__problem-ordinal {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--c-accent);
  border: 1px solid color-mix(in srgb, var(--c-accent) 40%, transparent);
  border-radius: 999px;
  padding: 2px 10px;
}

.solve__problem-title {
  margin: 0;
  flex: 1;
  font-size: var(--fs-lg);
  font-weight: 650;
  color: var(--c-text);
}

.solve__statement {
  margin-top: var(--sp-3);
  font-size: var(--fs-base);
  line-height: var(--lh-prose);
  color: var(--c-text);
  overflow-wrap: break-word;
}

.solve__attempt-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.solve__attempt-title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 650;
}

.solve__error {
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--r-md);
  background: var(--co-danger-bg);
  color: var(--co-danger-title);
  font-size: var(--fs-sm);
}

.solve__steps {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.solve__step {
  padding: var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.solve__step-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.solve__step-ordinal {
  font-size: var(--fs-xs);
  font-weight: 650;
  color: var(--c-text-muted);
}

.solve__verdict {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  padding: 0 10px;
  border-radius: 999px;
  font-size: var(--fs-xs);
  font-weight: 650;
}

.solve__verdict--correct {
  background: var(--co-answer-bg);
  color: var(--co-answer-title);
}

.solve__verdict--incorrect {
  background: var(--co-danger-bg);
  color: var(--co-danger-title);
}

.solve__verdict--uncertain {
  background: var(--co-neutral-bg);
  color: var(--co-neutral-title);
}

.solve__step-actions {
  display: flex;
  justify-content: flex-end;
}

.solve__footer {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.solve__summary {
  padding: var(--sp-4);
  border: 1px solid color-mix(in srgb, var(--c-accent) 35%, transparent);
  border-radius: var(--r-lg);
  background: var(--c-accent-soft);
}

.solve__summary-title {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-lg);
}

.solve__summary-line {
  margin: 0;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  font-size: var(--fs-sm);
}

.solve__summary-note {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.solve__link {
  border: 0;
  background: none;
  padding: 0;
  color: var(--c-accent);
  font: inherit;
  cursor: pointer;
  text-decoration: underline;
}

.solve__refs {
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  padding: var(--sp-3);
}

.solve__refs-summary {
  cursor: pointer;
  font-size: var(--fs-sm);
  font-weight: 650;
  color: var(--c-text-muted);
  min-height: 32px;
  display: flex;
  align-items: center;
}

.solve__refs-list {
  margin: var(--sp-2) 0 0;
  padding-left: var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.solve__ref-step {
  font-size: var(--fs-sm);
  line-height: var(--lh-prose);
}

.solve__compact-note {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

@media (max-width: 900px) {
  .solve {
    padding: var(--sp-4) var(--sp-3);
  }

  .solve__space {
    max-width: none;
  }
}

@media (max-width: 640px) {
  .solve__head {
    flex-direction: column;
    align-items: stretch;
  }

  .solve__footer {
    justify-content: stretch;
  }

  .solve__footer :deep(.n-button),
  .solve__step-actions :deep(.n-button) {
    min-height: 44px;
    flex: 1;
  }
}
</style>