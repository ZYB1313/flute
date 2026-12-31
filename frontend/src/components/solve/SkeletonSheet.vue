<script setup lang="ts">
/**
 * v4.6.0「你写骨架，AI 补间隙」：学生用自己的方法、自己的步子写，AI 跟着他的路线走.
 *
 * * 不预先挖空。学生写下的每一行就是关键步，跳过的就是间隙。
 * * 每写一行，行首亮一个点：绿＝成立，红＝推不出来，黄＝我没把握（不算错），灰＝正在批。
 * * 红点先给三级提示（位置 → 错因类型 → 自己能做的检验），都看过还想看才给示范；用了示范那次不算自己改对。
 * * 想省掉的过程：点「展开」，AI 把上一行到这一行之间补出来（标着 AI 补写）。
 * * 打开「考场标准」：期末阅卷会因为没写而扣分的跳步，标出要补什么、约扣几分；可以让 AI 补，也可以自己补。
 * * 觉得被判错是冤枉的：点「我觉得我是对的」，复核改判就退这道题的钱（每道题一次）。
 * * 写完点「交卷」：整份解答再批一次，进错题本和掌握度。
 *
 * 输入沿用陪写的同一个输入框（打字、用中文说式子、说这一步做什么、手写）。
 */
import { NButton } from "naive-ui";
import { computed, onMounted, ref, watch } from "vue";

import { toApiError } from "@/api/client";
import {
  fetchSkeleton,
  finishSkeleton,
  saveSkeleton,
  skeletonAppeal,
  skeletonAssist,
  type SkeletonFinishResult,
  type SkeletonLine,
  type SkeletonState,
} from "@/api/solve";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import StepComposer from "@/components/solve/StepComposer.vue";
import { renderTex } from "@/composables/tex";

const props = defineProps<{ attemptId: string }>();
const emit = defineEmits<{ finished: [result: SkeletonFinishResult] }>();

const EXAM_KEY = "kbsite.solve.examMode";
const MAX_LINES = 40;

const state = ref<SkeletonState | null>(null);
const loading = ref(true);
const busy = ref(false);
const error = ref<string | null>(null);
const notice = ref<string | null>(null);
const draft = ref("");
/** 正在改第几行（null 为写新的一行）。 */
const editIndex = ref<number | null>(null);
/** 在第几行之前自己补一段（null 为接在最后）。 */
const insertAt = ref<number | null>(null);
const hintLevel = ref<Record<number, number>>({});
const fixes = ref<Record<number, { latex: string; why: string }>>({});
const direction = ref<string | null>(null);
const appealing = ref<number | null>(null);
const appealReason = ref("");
const finishResult = ref<SkeletonFinishResult | null>(null);
const examMode = ref(readExamMode());

function readExamMode(): boolean {
  try {
    return globalThis.localStorage?.getItem(EXAM_KEY) === "1";
  } catch {
    return false;
  }
}

watch(examMode, (on) => {
  try {
    globalThis.localStorage?.setItem(EXAM_KEY, on ? "1" : "0");
  } catch {
    /* 隐私模式写不进去也不要紧 */
  }
});

const lines = computed<SkeletonLine[]>(() => state.value?.lines ?? []);
const latexList = computed(() => lines.value.map((line) => line.latex));
const ownCount = computed(() => lines.value.filter((line) => !line.ai).length);
const aiCount = computed(() => lines.value.length - ownCount.value);
const fixedCount = computed(
  () => lines.value.filter((l) => !l.ai && l.was_wrong && l.verdict === "ok" && !l.shown).length,
);
const examCount = computed(() => lines.value.filter((line) => line.exam_required).length);
const finished = computed(() => !!finishResult.value || !!state.value?.finished);

const submitLabel = computed(() => {
  if (editIndex.value !== null) return `改好第 ${editIndex.value + 1} 行`;
  if (insertAt.value !== null) return `补到第 ${insertAt.value + 1} 行前`;
  return lines.value.length ? "写下这一行" : "写下第一行";
});

async function load(): Promise<void> {
  loading.value = true;
  error.value = null;
  try {
    state.value = await fetchSkeleton(props.attemptId);
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

onMounted(load);
watch(
  () => props.attemptId,
  () => {
    finishResult.value = null;
    hintLevel.value = {};
    fixes.value = {};
    direction.value = null;
    void load();
  },
);

async function save(next: string[], message?: string): Promise<void> {
  busy.value = true;
  error.value = null;
  try {
    state.value = await saveSkeleton(props.attemptId, next.slice(0, MAX_LINES));
    if (message) notice.value = message;
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = false;
  }
}

function resetComposer(): void {
  draft.value = "";
  editIndex.value = null;
  insertAt.value = null;
}

async function onSubmit(): Promise<void> {
  const added = draft.value
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
  if (!added.length) return;
  const next = [...latexList.value];
  if (editIndex.value !== null) next.splice(editIndex.value, 1, ...added);
  else if (insertAt.value !== null) next.splice(insertAt.value, 0, ...added);
  else next.push(...added);
  direction.value = null;
  const target = editIndex.value;
  resetComposer();
  if (target !== null) {
    delete fixes.value[target];
    delete hintLevel.value[target];
  }
  await save(next);
}

function onEdit(index: number): void {
  editIndex.value = index;
  insertAt.value = null;
  draft.value = lines.value[index]?.latex ?? "";
}

function onInsertHere(index: number): void {
  insertAt.value = index;
  editIndex.value = null;
  draft.value = "";
}

async function onRemove(index: number): Promise<void> {
  const next = latexList.value.filter((_, i) => i !== index);
  if (editIndex.value === index) resetComposer();
  await save(next);
}

function onHint(index: number): void {
  const max = lines.value[index]?.hints.length ?? 0;
  hintLevel.value = { ...hintLevel.value, [index]: Math.min(max, (hintLevel.value[index] ?? 0) + 1) };
}

async function assist(action: "expand" | "fix" | "direction", index = 0): Promise<void> {
  busy.value = true;
  error.value = null;
  try {
    const out = await skeletonAssist(props.attemptId, action, index);
    state.value = out.state;
    if (action === "fix" && out.latex) {
      fixes.value = { ...fixes.value, [index]: { latex: out.latex, why: out.why ?? "" } };
    } else if (action === "direction") {
      direction.value = out.text ?? null;
    } else if (action === "expand") {
      notice.value = out.inserted ? `AI 补了 ${out.inserted} 行过程` : "这里没有可以再补的了";
      hintLevel.value = {};
      fixes.value = {};
    }
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = false;
  }
}

async function useFix(index: number): Promise<void> {
  const fix = fixes.value[index];
  if (!fix) return;
  const next = [...latexList.value];
  next.splice(index, 1, fix.latex);
  delete fixes.value[index];
  await save(next, "已换成示范的写法（这一处不算自己改对）");
}

function openAppeal(index: number): void {
  appealing.value = index;
  appealReason.value = "";
}

async function sendAppeal(): Promise<void> {
  const index = appealing.value;
  if (index === null) return;
  busy.value = true;
  error.value = null;
  try {
    const out = await skeletonAppeal(props.attemptId, index, appealReason.value.trim());
    state.value = out.state;
    appealing.value = null;
    if (out.overturned) {
      notice.value = out.refunded
        ? `你是对的，是我判错了。已退回这道题的 ${out.refunded} Credits。${out.reason}`
        : `你是对的，是我判错了。${out.reason}`;
    } else {
      notice.value = `复核后还是不成立：${out.reason}`;
    }
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = false;
  }
}

async function onFinish(): Promise<void> {
  busy.value = true;
  error.value = null;
  try {
    const out = await finishSkeleton(props.attemptId);
    finishResult.value = out;
    emit("finished", out);
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = false;
  }
}

const CJK = /[\u4e00-\u9fff]/;

function lineHtml(latex: string): string | null {
  if (CJK.test(latex)) return null;
  return renderTex(latex, { displayMode: false, throwOnError: false, output: "html", strict: false, trust: false });
}

const DOT_LABEL: Record<string, string> = {
  ok: "这一行成立",
  wrong: "这一行推不出来",
  unsure: "这一行我没把握，先不算错",
  pending: "正在批",
};

function showExamBand(line: SkeletonLine): boolean {
  return examMode.value && line.exam_required && !line.ai;
}
</script>

<template>
  <section class="skel" data-test="skeleton-sheet" aria-label="骨架作答">
    <header class="skel__bar">
      <span class="skel__count" data-test="skeleton-count">
        自己写 {{ ownCount }} 行 · AI 补 {{ aiCount }} 行<template v-if="fixedCount"> · 自己改对 {{ fixedCount }} 处</template>
      </span>
      <label class="skel__exam" data-test="skeleton-exam-toggle">
        <input v-model="examMode" type="checkbox" />
        <span>考场标准</span>
        <span v-if="examMode && examCount" class="skel__exam-badge">{{ examCount }} 处要补</span>
      </label>
    </header>

    <p v-if="loading" class="skel__muted">正在打开…</p>
    <p v-if="error" class="skel__error" role="alert" data-test="skeleton-error">{{ error }}</p>
    <p v-if="notice" class="skel__notice" data-test="skeleton-notice" @click="notice = null">{{ notice }}</p>

    <p v-if="!loading && !lines.length && !finished" class="skel__empty" data-test="skeleton-empty">
      用你自己的方法写，想跳步就跳。每写一行，行首会亮一个点：绿色是成立，红色是推不出来，黄色是我没把握（不算错）。
    </p>

    <ol class="skel__lines" data-test="skeleton-lines">
      <template v-for="(line, i) in lines" :key="`${i}-${line.latex}`">
        <li v-if="showExamBand(line)" class="skel__band" :data-test="`skeleton-exam-${i}`">
          <span class="skel__band-text">
            考试要写：{{ line.note || "这里省掉的过程" }}<template v-if="line.points">（不写约扣 {{ line.points }} 分）</template>
          </span>
          <span v-if="!finished" class="skel__band-actions">
            <button type="button" class="skel__link" :disabled="busy" @click="assist('expand', i)">让 AI 补上</button>
            <button type="button" class="skel__link" :disabled="busy" @click="onInsertHere(i)">我自己补</button>
          </span>
        </li>
        <li
          class="skel__line"
          :class="[`skel__line--${line.verdict}`, { 'skel__line--ai': line.ai, 'skel__line--editing': editIndex === i }]"
          :data-test="`skeleton-line-${i}`"
        >
          <span
            class="skel__dot"
            :class="`skel__dot--${line.verdict}`"
            :title="DOT_LABEL[line.verdict]"
            :aria-label="DOT_LABEL[line.verdict]"
            role="img"
          />
          <span class="skel__no">{{ i + 1 }}</span>
          <div class="skel__body">
            <span v-if="line.ai" class="skel__tag">AI 补写</span>
            <span v-if="lineHtml(line.latex) !== null" class="skel__tex" v-html="lineHtml(line.latex)" />
            <span v-else class="skel__text">{{ line.latex }}</span>
            <p v-if="line.verdict === 'unsure' && line.note" class="skel__muted">{{ line.note }}</p>

            <div v-if="line.verdict === 'wrong' && !finished" class="skel__help" :data-test="`skeleton-help-${i}`">
              <ol v-if="hintLevel[i]" class="skel__hints">
                <li v-for="(hint, h) in line.hints.slice(0, hintLevel[i])" :key="h">{{ hint }}</li>
              </ol>
              <div class="skel__help-actions">
                <button
                  v-if="(hintLevel[i] ?? 0) < line.hints.length"
                  type="button"
                  class="skel__link"
                  :data-test="`skeleton-hint-${i}`"
                  @click="onHint(i)"
                >
                  {{ hintLevel[i] ? "再给一级提示" : "哪里不对？" }}（{{ hintLevel[i] ?? 0 }}/{{ line.hints.length }}）
                </button>
                <button
                  v-else-if="!fixes[i]"
                  type="button"
                  class="skel__link"
                  :disabled="busy"
                  :data-test="`skeleton-fix-${i}`"
                  @click="assist('fix', i)"
                >
                  看示范（这一处不算自己改对）
                </button>
                <button type="button" class="skel__link" :data-test="`skeleton-edit-${i}`" @click="onEdit(i)">自己改</button>
                <button
                  v-if="(state?.appeals_left ?? 0) > 0"
                  type="button"
                  class="skel__link skel__link--quiet"
                  :data-test="`skeleton-appeal-${i}`"
                  @click="openAppeal(i)"
                >
                  我觉得我是对的
                </button>
              </div>
              <div v-if="fixes[i]" class="skel__fix" :data-test="`skeleton-fixed-${i}`">
                <span class="skel__tex" v-html="lineHtml(fixes[i]!.latex) ?? fixes[i]!.latex" />
                <p v-if="fixes[i]!.why" class="skel__muted">{{ fixes[i]!.why }}</p>
                <button type="button" class="skel__link" :disabled="busy" @click="useFix(i)">用这个写法</button>
              </div>
            </div>

            <div v-if="appealing === i" class="skel__appeal" :data-test="`skeleton-appeal-form-${i}`">
              <textarea
                v-model="appealReason"
                class="skel__appeal-input"
                rows="2"
                maxlength="400"
                placeholder="说说你为什么觉得这一行是对的（可以不写）"
              />
              <span class="skel__help-actions">
                <NButton size="small" type="primary" :loading="busy" data-test="skeleton-appeal-send" @click="sendAppeal">请老师复核</NButton>
                <button type="button" class="skel__link skel__link--quiet" @click="appealing = null">算了</button>
              </span>
            </div>
          </div>
          <span v-if="!finished" class="skel__line-actions">
            <button
              v-if="i > 0 && !line.ai && line.verdict !== 'wrong'"
              type="button"
              class="skel__mini"
              :disabled="busy"
              title="让 AI 把上一行到这一行之间省掉的过程补出来"
              :data-test="`skeleton-expand-${i}`"
              @click="assist('expand', i)"
            >
              展开
            </button>
            <button
              v-if="line.verdict !== 'wrong' && !line.ai"
              type="button"
              class="skel__mini"
              :data-test="`skeleton-edit-${i}`"
              @click="onEdit(i)"
            >
              改
            </button>
            <button
              type="button"
              class="skel__mini"
              :aria-label="`删掉第 ${i + 1} 行`"
              :data-test="`skeleton-remove-${i}`"
              @click="onRemove(i)"
            >
              ✕
            </button>
          </span>
        </li>
      </template>
    </ol>

    <p v-if="direction" class="skel__direction" data-test="skeleton-direction">{{ direction }}</p>

    <div v-if="!finished" class="skel__composer">
      <p v-if="editIndex !== null || insertAt !== null" class="skel__muted">
        {{ editIndex !== null ? `正在改第 ${editIndex + 1} 行` : `在第 ${insertAt! + 1} 行之前补写` }}
        <button type="button" class="skel__link" @click="resetComposer">取消</button>
      </p>
      <StepComposer
        v-model="draft"
        :attempt-id="props.attemptId"
        :ordinal="1"
        :lines="latexList"
        :busy="busy"
        :submit-label="submitLabel"
        hint-label="给个方向"
        :hint-busy="busy"
        :active="true"
        @submit="onSubmit"
        @hint="assist('direction')"
      />
      <div class="skel__finish">
        <NButton
          type="primary"
          :disabled="busy || !lines.length"
          :loading="busy && !!lines.length"
          data-test="skeleton-finish"
          @click="onFinish"
        >
          交卷
        </NButton>
        <span class="skel__muted">交卷后整份解答再批一次，错的进错题本，按时提醒重做。</span>
      </div>
    </div>

    <div v-if="finishResult" class="skel__summary" data-test="skeleton-summary">
      <h3 class="skel__summary-title">这道题交卷了</h3>
      <p>
        你自己写了 <strong>{{ finishResult.summary.own_lines }}</strong> 行，AI 补了 {{ finishResult.summary.ai_lines }} 行<template
          v-if="finishResult.summary.self_fixed"
        >，自己改对了 <strong>{{ finishResult.summary.self_fixed }}</strong> 处</template>。
      </p>
      <p v-if="finishResult.summary.wrong_left" class="skel__summary-warn">
        还有 {{ finishResult.summary.wrong_left }} 行没改对，已经进了错题本，过一天会提醒你重做。
      </p>
      <div v-if="finishResult.summary.exam_notes.length" class="skel__summary-exam">
        <strong>按期末阅卷标准，这些过程考试时要写出来：</strong>
        <ul>
          <li v-for="note in finishResult.summary.exam_notes" :key="note.line">
            第 {{ note.line }} 行前：{{ note.note }}<template v-if="note.points">（约 {{ note.points }} 分）</template>
          </li>
        </ul>
      </div>
      <AiMarkdown v-if="finishResult.summary.comment_md" :text="finishResult.summary.comment_md" />
      <p v-if="!finishResult.summary.graded" class="skel__muted">整体批改暂时没成功，逐行的判定已经保存。</p>
    </div>
  </section>
</template>

<style scoped>
.skel {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  margin-top: var(--sp-4);
}

.skel__bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.skel__exam {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 44px;
  cursor: pointer;
  color: var(--c-text);
}

.skel__exam-badge {
  padding: 2px 8px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--c-warning) 18%, transparent);
  color: var(--c-text);
  font-size: var(--fs-xs, 12px);
}

.skel__empty,
.skel__muted {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.skel__error {
  margin: 0;
  color: var(--c-danger);
}

.skel__notice {
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border-radius: 10px;
  background: var(--c-accent-soft);
  color: var(--c-text);
  cursor: pointer;
}

.skel__lines {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.skel__line {
  display: grid;
  grid-template-columns: 14px 22px 1fr auto;
  align-items: start;
  gap: var(--sp-2);
  padding: 10px var(--sp-2);
  border: 1px solid transparent;
  border-radius: 10px;
}

.skel__line--wrong {
  border-color: color-mix(in srgb, var(--c-danger) 35%, transparent);
}

.skel__line--ai {
  background: var(--c-bg-sunken);
}

.skel__line--editing {
  border-color: var(--c-accent);
}

.skel__dot {
  width: 12px;
  height: 12px;
  margin-top: 6px;
  border-radius: 50%;
  background: var(--c-border-strong);
}

.skel__dot--ok {
  background: var(--c-success);
}

.skel__dot--wrong {
  background: var(--c-danger);
}

.skel__dot--unsure {
  background: var(--c-warning);
}

.skel__dot--pending {
  animation: skel-pulse 1.2s ease-in-out infinite;
}

@keyframes skel-pulse {
  50% {
    opacity: 0.35;
  }
}

@media (prefers-reduced-motion: reduce) {
  .skel__dot--pending {
    animation: none;
  }
}

.skel__no {
  color: var(--c-text-faint);
  font-size: var(--fs-sm);
  line-height: 24px;
  text-align: right;
}

.skel__body {
  min-width: 0;
  overflow-x: auto;
}

.skel__tag {
  margin-right: 6px;
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: var(--fs-xs, 12px);
}

.skel__tex,
.skel__text {
  line-height: 24px;
}

.skel__line-actions {
  display: inline-flex;
  gap: 4px;
}

.skel__mini {
  min-width: 36px;
  min-height: 32px;
  padding: 0 8px;
  border: 1px solid var(--c-border);
  border-radius: 999px;
  background: transparent;
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-xs, 12px);
  cursor: pointer;
}

.skel__help {
  margin-top: var(--sp-2);
}

.skel__hints {
  margin: 0 0 var(--sp-2);
  padding-left: 1.2em;
  color: var(--c-text);
  font-size: var(--fs-sm);
}

.skel__help-actions {
  display: inline-flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.skel__link {
  min-height: 32px;
  padding: 0 4px;
  border: none;
  background: none;
  color: var(--c-accent);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.skel__link--quiet {
  color: var(--c-text-muted);
}

.skel__link:disabled,
.skel__mini:disabled {
  opacity: 0.5;
  cursor: default;
}

.skel__fix {
  margin-top: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-radius: 10px;
  background: var(--c-bg-sunken);
}

.skel__appeal {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  margin-top: var(--sp-2);
}

.skel__appeal-input {
  width: 100%;
  padding: var(--sp-2);
  border: 1px solid var(--c-border);
  border-radius: 10px;
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  resize: vertical;
}

.skel__band {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin: 4px 0 0 36px;
  padding: 6px var(--sp-3);
  border-left: 3px solid var(--c-warning);
  border-radius: 6px;
  background: color-mix(in srgb, var(--c-warning) 10%, transparent);
  font-size: var(--fs-sm);
}

.skel__direction {
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border-radius: 10px;
  background: var(--c-accent-soft);
}

.skel__composer {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.skel__finish {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-3);
  margin-top: var(--sp-2);
}

.skel__summary {
  padding: var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: 14px;
  background: var(--c-bg-elev);
}

.skel__summary-title {
  margin: 0 0 var(--sp-2);
}

.skel__summary-warn {
  color: var(--c-danger);
}

.skel__summary-exam ul {
  margin: var(--sp-1, 4px) 0 0;
  padding-left: 1.2em;
}
</style>
