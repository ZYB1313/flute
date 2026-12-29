<script setup lang="ts">
/**
 * 微项目工作区：一个真实问题，三幕走完。
 *
 * 第一幕读情境写预判 → 第二幕把思路排通 → 第三幕逐步落子 → 交付一句话，
 * 最后把交付和当初的预判摆在一起看。
 *
 * 进度全在服务端：刷新、换设备、隔几天再来，都从停下的地方继续。画布改动自动保存，
 * 步骤作答在「检查」时保存；没检查的草稿留在本机，免得误关页面白写。
 */
import { NSpin } from "naive-ui";
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";
import { useRouter } from "vue-router";

import {
  askHelp,
  checkStep,
  checkThread,
  deferStep,
  skipChallenge,
  deliver,
  FAMILIARITY_LABELS,
  fetchMicro,
  fetchRun,
  MASTERY_LABELS,
  reportMicro,
  savePrediction,
  saveThread,
  startRun,
  type Familiarity,
  type MicroDetail,
  type OpenStep,
  type Run,
  type SimAnswer,
  type StepAnswer,
  type StepResult,
} from "@/api/pbl";
import { ApiError, toApiError } from "@/api/client";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import CoachRail from "@/components/pbl/CoachRail.vue";
import FloatingPanel from "@/components/pbl/FloatingPanel.vue";
import CourseFilm from "@/components/pbl/film/CourseFilm.vue";
import { filmFor } from "@/components/pbl/film";
import MicroCard from "@/components/pbl/MicroCard.vue";
import StepAnswerPanel from "@/components/pbl/StepAnswer.vue";
import StepInput from "@/components/pbl/StepInput.vue";
import ExplainStep from "@/components/pbl/steps/ExplainStep.vue";
import ThreadCanvas from "@/components/pbl/ThreadCanvas.vue";

const props = defineProps<{ code: string }>();
const router = useRouter();

const micro = ref<MicroDetail | null>(null);
const run = ref<Run | null>(null);
const loading = ref(true);
const loadError = ref("");
const busy = ref(false);
const actionError = ref("");
const root = ref<HTMLElement | null>(null);
const scenarioOpen = ref(false);
const coachOpen = ref(false);
/** v4.1.0：这节课的讲解动画（有的课才有）；做题时可以随时打开回看。 */
const film = computed(() => filmFor(props.code));
const filmOpen = ref(false);

const act = computed(() => (run.value ? run.value.act : 1));
const done = computed(() => run.value?.status === "completed");
const ACTS = ["读情境", "理思路", "落子"];

/* ---------------- 载入 ---------------- */

async function load(): Promise<void> {
  loading.value = true;
  loadError.value = "";
  micro.value = null;
  run.value = null;
  resetInputs();
  try {
    const detail = await fetchMicro(props.code);
    const current = detail.active ? await fetchRun(detail.active.id) : null;
    micro.value = detail;
    if (current) adopt(current);
  } catch (err) {
    loadError.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

/** 换上服务端给的新状态，并把画布与当前步的输入对齐到它。 */
function adopt(next: Run): void {
  run.value = next;
  if (next.thread) {
    placed.value = [...next.thread.placed];
    excluded.value = [...next.thread.excluded];
  }
}

/** 统一的动作外壳：防连点，错误就地说明；别处改动了进度就重新拉一次。 */
async function act$(work: () => Promise<void>): Promise<void> {
  if (busy.value) return;
  busy.value = true;
  actionError.value = "";
  try {
    await work();
  } catch (err) {
    const api = toApiError(err);
    actionError.value = api.message;
    if (api instanceof ApiError && api.httpStatus === 409 && run.value) {
      try {
        adopt(await fetchRun(run.value.id));
      } catch {
        /* 重新拉取失败时保留原提示。 */
      }
    }
  } finally {
    busy.value = false;
  }
}

async function toTop(selector?: string): Promise<void> {
  await nextTick();
  const target = selector ? root.value?.querySelector(selector) : root.value;
  if (selector) target?.scrollIntoView?.({ block: "start", behavior: "smooth" });
  else root.value?.scrollTo?.({ top: 0 });
}

/** 提交完当前自测，把下一个可作答的输入框滚到视口中间。 */
async function scrollToCurrentInput(): Promise<void> {
  await nextTick();
  const item = root.value?.querySelector<HTMLElement>(".steps__item--now");
  const target =
    item?.querySelector<HTMLElement>("textarea:not([disabled]), input:not([disabled]), .solve-editor__input") ??
    item?.querySelector<HTMLElement>(".step-input") ??
    item;
  if (target && typeof target.scrollIntoView === "function") {
    target.scrollIntoView({ block: "center", behavior: "smooth" });
  } else {
    await toTop();
  }
}

/* ---------------- 第一幕 ---------------- */

const guess = ref("");
const ratings = ref<Record<string, Familiarity>>({});

function submitGuess(): Promise<void> {
  return act$(async () => {
    const opened = run.value ?? (await startRun(props.code));
    run.value = opened;
    adopt(await savePrediction(opened.id, { text: guess.value.trim(), ratings: ratings.value }));
    await toTop();
  });
}

/* ---------------- 第二幕 ---------------- */

const placed = ref<string[]>([]);
const excluded = ref<string[]>([]);
const ask = ref("");
const at = ref<number | null>(null);
const glow = ref<string | null>(null);
let saveTimer: ReturnType<typeof setTimeout> | null = null;

function onCanvas(nextPlaced: string[], nextExcluded: string[]): void {
  placed.value = nextPlaced;
  excluded.value = nextExcluded;
  ask.value = "";
  at.value = null;
  glow.value = null;
  if (saveTimer) clearTimeout(saveTimer);
  saveTimer = setTimeout(flushCanvas, 800);
}

function flushCanvas(): void {
  saveTimer = null;
  if (!run.value || act.value !== 2) return;
  // 自动保存失败不打扰：下一次改动或「检查」会带上完整的画布。
  void saveThread(run.value.id, { placed: placed.value, excluded: excluded.value }).catch(
    () => undefined,
  );
}

function dropTimer(): void {
  if (saveTimer) clearTimeout(saveTimer);
  saveTimer = null;
}

function submitThread(): Promise<void> {
  return act$(async () => {
    if (!run.value) return;
    dropTimer();
    const result = await checkThread(run.value.id, {
      placed: placed.value,
      excluded: excluded.value,
    });
    if (result.passed && result.session) {
      ask.value = "";
      at.value = null;
      glow.value = null;
      adopt(result.session);
      await scrollToCurrentInput();
      return;
    }
    ask.value = result.ask;
    at.value = result.at;
    glow.value = result.card;
  });
}

/* ---------------- 第三幕 ---------------- */

const current = computed<OpenStep | null>(
  () =>
    (run.value?.steps.find((s) => !s.locked && s.status === "open") as OpenStep | undefined) ??
    null,
);
const stepsDone = computed(
  () => run.value?.steps.filter((s) => !s.locked && s.status !== "open").length ?? 0,
);
const answer = ref<StepAnswer>(null);
const feedback = ref<StepResult | null>(null);

function draftKey(): string {
  return `kbsite.pbl.draft.${run.value?.id}.${current.value?.id}`;
}

watch(
  () => current.value?.id,
  (id) => {
    feedback.value = null;
    if (!id || !current.value) {
      answer.value = null;
      return;
    }
    answer.value = current.value.answer ?? null;
    try {
      const kept = localStorage.getItem(draftKey());
      if (kept) answer.value = JSON.parse(kept) as StepAnswer;
    } catch {
      /* 读不到草稿就用服务端那份。 */
    }
  },
);

function onAnswer(next: StepAnswer): void {
  answer.value = next;
  if (feedback.value) feedback.value = { ...feedback.value, wrong: [] };
  try {
    localStorage.setItem(draftKey(), JSON.stringify(next));
  } catch {
    /* 存不了草稿不影响作答。 */
  }
}

function clearDraft(): void {
  try {
    localStorage.removeItem(draftKey());
  } catch {
    /* 同上。 */
  }
}

/** v3.9.0：互动实验步里学生此刻的参数，问教练时一并发给服务器复算。 */
const liveSimValues = computed(() =>
  current.value?.kind === "sim" ? ((answer.value as SimAnswer | null)?.values ?? null) : null,
);

const answered = computed(() => {
  const a = answer.value;
  const kind = current.value?.kind;
  if (kind === "plot") return true;
  if (kind === "sim") {
    const sim = a as SimAnswer | null;
    return (sim?.trials ?? 0) >= 1 && (!current.value?.intent || (sim?.intent?.length ?? 0) > 0);
  }
  // v4.0.0 新题型
  const obj = (a && typeof a === "object" && !Array.isArray(a) ? a : {}) as Record<string, unknown>;
  if (kind === "explain") {
    const seen = Number(obj.seen ?? 0);
    const all = seen >= (current.value?.frames?.length ?? 0);
    return all && (!current.value?.check || ((obj.check as string[] | undefined)?.length ?? 0) > 0);
  }
  if (kind === "calc_verify") {
    const vals = (obj.values ?? {}) as Record<string, string>;
    return (current.value?.params ?? []).every((p) => String(vals[p.id] ?? "").trim().length > 0);
  }
  if (kind === "diagnose") {
    return ((obj.cause as string[] | undefined)?.length ?? 0) > 0 && ((obj.fix as string[] | undefined)?.length ?? 0) > 0;
  }
  if (kind === "predict") {
    const locked = current.value?.prediction != null || !!feedback.value?.reveal;
    const pred = obj.prediction as unknown[] | undefined;
    if (!locked) return (pred?.length ?? 0) > 0;
    return String(obj.explain ?? "").trim().length > 0;
  }
  if (kind === "formula_sim") {
    return ((obj.exprs as string[] | undefined) ?? []).some((t) => t.trim().length > 0);
  }
  if (kind === "fit") return !!obj.values;
  if (a === null) return false;
  if (typeof a === "string") return a.trim().length > 0;
  if (Array.isArray(a)) return a.length > 0;
  return Object.values(a).some((v) => String(v).trim().length > 0);
});

function plotStart(step: OpenStep): Record<string, [number, number]> {
  return Object.fromEntries((step.handles ?? []).map((h) => [h.id, h.start]));
}

function submitStep(): Promise<void> {
  return act$(async () => {
    const step = current.value;
    if (!run.value || !step || !answered.value) return;
    const value = step.kind === "plot" ? (answer.value ?? plotStart(step)) : answer.value;
    const result = await checkStep(run.value.id, step.id, value);
    if (result.reveal && !step.prediction) step.prediction = result.reveal.prediction;
    if (result.passed && result.session) {
      clearDraft();
      adopt(result.session);
      await scrollToCurrentInput();
      return;
    }
    feedback.value = result;
  });
}

function skipStep(): Promise<void> {
  return act$(async () => {
    if (!run.value || !current.value) return;
    clearDraft();
    adopt(await deferStep(run.value.id, current.value.id));
  });
}

const canDefer = computed(() => feedback.value?.can_defer ?? current.value?.can_defer ?? false);

/** v4.0.0：跳过挑战步（不影响掌握度）。 */
function skipOptional(): Promise<void> {
  return act$(async () => {
    if (!run.value || !current.value) return;
    clearDraft();
    adopt(await skipChallenge(run.value.id, current.value.id));
  });
}

/** v4.0.0：卡了两次以后，提示区多一个「看动画提示」。 */
const clipOpen = ref(false);
const clipReady = computed(() => !!current.value?.clip && (feedback.value ? true : false) && (current.value?.attempts ?? 0) + (feedback.value ? 1 : 0) >= 2);
watch(
  () => current.value?.id,
  () => {
    clipOpen.value = false;
  },
);

/* ---------------- 求助 ---------------- */

const helping = ref(false);
const threadHints = ref<string[]>([]);
const exhausted = ref(false);

const hints = computed(() => (act.value === 2 ? threadHints.value : (current.value?.hints ?? [])));
const hintsOver = computed(() => {
  if (act.value === 2) return false;
  return current.value ? current.value.hints.length >= current.value.hint_levels : exhausted.value;
});

async function help(): Promise<void> {
  if (!run.value || helping.value) return;
  helping.value = true;
  actionError.value = "";
  try {
    if (act.value === 2) {
      // 提示是按服务端记着的画布算的，先把没存的改动送过去。
      dropTimer();
      await saveThread(run.value.id, { placed: placed.value, excluded: excluded.value });
    }
    const result = await askHelp(run.value.id);
    run.value.help_count = result.help_count;
    run.value.demo_ready = result.demo_ready;
    exhausted.value = result.exhausted;
    if (act.value === 2) {
      threadHints.value.push(result.text);
      at.value = result.at ?? null;
      glow.value = result.card;
      if (result.thread && run.value.thread) {
        Object.assign(run.value.thread, result.thread);
        placed.value = [...result.thread.placed];
        excluded.value = [...result.thread.excluded];
      }
    } else if (current.value && result.step === current.value.id) {
      if (!current.value.hints.includes(result.text)) current.value.hints.push(result.text);
      if (current.value.hints.length >= 3) current.value.can_defer = true;
    }
  } catch (err) {
    actionError.value = toApiError(err).message;
  } finally {
    helping.value = false;
  }
}

/* ---------------- 交付 ---------------- */

const closing = ref("");
const closingAsk = ref("");

function submitDelivery(): Promise<void> {
  return act$(async () => {
    if (!run.value) return;
    const result = await deliver(run.value.id, closing.value.trim());
    if (result.completed && result.session) {
      adopt(result.session);
      await toTop();
      return;
    }
    closingAsk.value = result.ask;
  });
}

/* ---------------- 重做、回看、投诉 ---------------- */

function again(): Promise<void> {
  return act$(async () => {
    resetInputs();
    adopt(await startRun(props.code, true));
    await toTop();
  });
}

function onAnswerRevealed(next: Run): void {
  adopt(next);
}

function reviewLast(): Promise<void> {
  return act$(async () => {
    if (micro.value?.last_completed) adopt(await fetchRun(micro.value.last_completed));
  });
}

const reporting = ref(false);
const reportSent = ref(false);
const reportBody = ref({ reason: "", contact: "" });

function sendReport(): Promise<void> {
  return act$(async () => {
    await reportMicro(props.code, reportBody.value);
    reportSent.value = true;
    reporting.value = false;
  });
}

function resetInputs(): void {
  dropTimer();
  guess.value = "";
  ratings.value = {};
  placed.value = [];
  excluded.value = [];
  ask.value = "";
  at.value = null;
  glow.value = null;
  threadHints.value = [];
  exhausted.value = false;
  feedback.value = null;
  answer.value = null;
  closing.value = "";
  closingAsk.value = "";
  actionError.value = "";
  scenarioOpen.value = false;
  coachOpen.value = false;
  filmOpen.value = false;
}

const FAMILIARITY = Object.entries(FAMILIARITY_LABELS) as [Familiarity, string][];
const STATUS_TEXT: Record<string, string> = {
  done: "完成",
  waived: "先算过",
  deferred: "先带着走",
  skipped: "跳过了挑战",
};

function day(iso: string | null): string {
  return iso ? new Date(iso).toLocaleDateString("zh-CN", { month: "long", day: "numeric" }) : "";
}

/** 宽屏双栏时，右侧步骤按去掉当前步后的顺序紧凑排列，不留空行。 */
function sideRow(index: number): number {
  const openAt = (run.value?.steps ?? []).findIndex((s) => !s.locked && s.status === "open");
  return openAt >= 0 && index > openAt ? index : index + 1;
}

watch(() => props.code, load, { immediate: true });
watch([act, done], ([currentAct, finished]) => {
  if (currentAct < 2 || finished) {
    scenarioOpen.value = false;
    coachOpen.value = false;
  }
});
onBeforeUnmount(() => {
  if (saveTimer) {
    clearTimeout(saveTimer);
    flushCanvas();
  }
});
</script>

<template>
  <div
    ref="root"
    class="micro"
    :class="{
      'micro--reading': act === 1 || done,
      'micro--steps': act === 3 && !done,
      'micro--thread': act === 2 && !done,
    }"
  >
    <div v-if="loading" class="micro__loading"><NSpin /></div>
    <div v-else-if="loadError" class="micro__missing" role="alert">
      <p>{{ loadError }}</p>
      <router-link :to="{ name: 'project' }">回到问题库</router-link>
    </div>

    <template v-else-if="micro">
      <header class="micro__head">
        <router-link class="micro__back" :to="{ name: 'project' }">← 问题库</router-link>
        <h1>{{ micro.question }}</h1>
        <p class="micro__meta">
          <span>{{ micro.title }}</span>
          <span>{{ micro.difficulty_label }}</span>
          <span>约 {{ micro.minutes }} 分钟</span>
          <span v-for="k in micro.knowledge" :key="k.name" class="micro__tag">{{ k.name }}</span>
        </p>
        <ol v-if="!done" class="micro__acts" aria-label="进度">
          <li
            v-for="(name, i) in ACTS"
            :key="name"
            :class="{ 'is-now': act === i + 1, 'is-done': act > i + 1 }"
            :aria-current="act === i + 1 ? 'step' : undefined"
          >
            {{ name }}
            <template v-if="i === 2 && act === 3">{{ stepsDone }}/{{ micro.step_count }}</template>
          </li>
        </ol>
      </header>

      <div class="micro__layout">
        <div v-if="run && act >= 2 && !done" class="micro__tools" aria-label="学习辅助面板">
          <div class="micro__tools-group">
            <button type="button" data-test="pbl-open-scenario" @click="scenarioOpen = true">
              题目概况
            </button>
            <button v-if="film" type="button" data-test="pbl-open-film" @click="filmOpen = true">
              讲解动画
            </button>
            <button type="button" data-test="pbl-open-coach" @click="coachOpen = true">
              问教练 · 提示
            </button>
          </div>
        </div>
        <main class="micro__main" :class="{ 'micro__main--reading': act === 1 || done }">
          <!-- 第一幕 -->
          <template v-if="act === 1">
            <section v-if="micro.completed_count && !run" class="micro__again">
              <p>你完成过这个问题。可以回看上次的交付，也可以换个思路再做一遍。</p>
              <button type="button" class="btn-ghost" data-test="pbl-review-last" @click="reviewLast">
                回看上次
              </button>
            </section>
            <article class="micro__paper" data-test="pbl-scenario">
              <AiMarkdown :text="micro.scenario_md" />
            </article>
            <CourseFilm v-if="film" :film="film" />
            <form class="micro__guess" @submit.prevent="submitGuess">
              <label for="pbl-guess">先别算，凭直觉说：你觉得答案会是什么，为什么？</label>
              <p class="micro__note">
                这里没有对错。做完以后，我们会把它和你的结论放在一起看。
              </p>
              <textarea
                id="pbl-guess"
                v-model="guess"
                rows="3"
                maxlength="300"
                placeholder="一两句就够"
                data-test="pbl-guess"
              />
              <fieldset v-for="k in micro.knowledge" :key="k.name" class="micro__rate">
                <legend>「{{ k.name }}」你现在有多熟？</legend>
                <label v-for="[value, label] in FAMILIARITY" :key="value">
                  <input v-model="ratings[k.name]" type="radio" :name="`rate-${k.name}`" :value="value" />
                  <span>{{ label }}</span>
                </label>
              </fieldset>
              <button
                type="submit"
                class="btn-main"
                :disabled="busy || !guess.trim()"
                data-test="pbl-start"
              >
                写好了，开始理思路
              </button>
            </form>
          </template>

          <!-- 第二幕 -->
          <template v-else-if="act === 2 && run?.thread">
            <p class="micro__lead">{{ run.thread.intro }}</p>
            <ThreadCanvas
              :thread="run.thread"
              :placed="placed"
              :excluded="excluded"
              :at="at"
              :glow="glow"
              mode="column"
              @change="onCanvas"
            />
            <p v-if="ask" class="micro__ask" role="status" data-test="pbl-ask">{{ ask }}</p>
            <button
              type="button"
              class="btn-main"
              :disabled="busy || placed.length === 0"
              data-test="pbl-check-thread"
              @click="submitThread"
            >
              这样走得通吗？
            </button>
          </template>

          <!-- 第三幕 -->
          <template v-else-if="act === 3 && run && !done">
            <details v-if="run.thread" class="micro__recap">
              <summary>看看我的思路</summary>
              <ThreadCanvas
                :thread="run.thread"
                :placed="run.thread.placed"
                :excluded="run.thread.excluded"
                readonly
              />
            </details>
            <ol
              class="steps"
              :class="{ 'steps--split': current && run.steps.length > 1 }"
              :style="{ '--step-count': Math.max(run.steps.length, 1) }"
            >
              <li
                v-for="(step, i) in run.steps"
                :key="step.id"
                class="steps__item"
                :class="{
                  'steps__item--locked': step.locked,
                  'steps__item--now': !step.locked && step.status === 'open',
                }"
                :style="{ '--step-row': sideRow(i) }"
                :data-step="step.id"
              >
                <p class="steps__head">
                  <span class="steps__no">{{ i + 1 }}</span>
                  <strong>{{ step.title }}</strong>
                  <small v-if="!step.locked && step.status !== 'open'">
                    {{ STATUS_TEXT[step.status] }}
                  </small>
                  <small v-if="!step.locked && step.optional" class="steps__challenge" data-test="pbl-challenge-tag">挑战</small>
                </p>
                <template v-if="!step.locked && step.status === 'open'">
                  <AiMarkdown class="steps__prompt" :text="step.prompt_md" />
                  <StepInput
                    :step="step"
                    :model-value="answer"
                    :wrong="feedback?.wrong"
                    :replay="feedback?.replay ?? null"
                    :reveal="feedback?.reveal ?? null"
                    @update:model-value="onAnswer"
                    @submit="submitStep"
                  />
                  <div v-if="clipReady && step.clip" class="micro__clip" data-test="pbl-clip">
                    <button type="button" class="btn-ghost" @click="clipOpen = !clipOpen">
                      {{ clipOpen ? "收起动画提示" : "🎬 看动画提示" }}
                    </button>
                    <ExplainStep
                      v-if="clipOpen"
                      :step="{ id: `${step.id}-clip`, model: step.clip.model, spec: step.clip.spec, fixed: step.clip.fixed, frames: step.clip.frames }"
                      :model-value="null"
                    />
                  </div>
                  <div v-if="feedback?.ask" class="micro__ask" role="status" data-test="pbl-ask">
                    <AiMarkdown :text="feedback.ask" />
                  </div>
                  <div class="steps__actions">
                    <button
                      type="button"
                      class="btn-main"
                      :disabled="busy || !answered"
                      data-test="pbl-check-step"
                      @click="submitStep"
                    >
                      {{ busy ? "正在看…" : "检查这一步" }}
                    </button>
                    <button
                      v-if="canDefer"
                      type="button"
                      class="btn-ghost"
                      :disabled="busy"
                      data-test="pbl-defer"
                      @click="skipStep"
                    >
                      先带着走
                    </button>
                    <button
                      v-if="step.optional"
                      type="button"
                      class="btn-ghost"
                      :disabled="busy"
                      data-test="pbl-skip-challenge"
                      @click="skipOptional"
                    >
                      跳过挑战
                    </button>
                  </div>
                  <StepAnswerPanel
                    :run-id="run.id"
                    :step="step"
                    :price="run.prices?.step_answer ?? 0"
                    @revealed="onAnswerRevealed"
                  />
                  <p v-if="canDefer" class="micro__note">
                    先往下走不算失败。这一步会记下来，过几天再请你回来试一次。
                  </p>
                </template>
                <template v-else-if="!step.locked">
                  <AiMarkdown v-if="step.success_md" class="steps__success" :text="step.success_md" />
                  <StepAnswerPanel
                    :run-id="run.id"
                    :step="step"
                    :price="run.prices?.step_answer ?? 0"
                    @revealed="onAnswerRevealed"
                  />
                  <details>
                    <summary>看题目和我的作答</summary>
                    <AiMarkdown class="steps__prompt" :text="step.prompt_md" />
                    <StepInput :step="step" :model-value="step.answer" disabled />
                  </details>
                </template>
              </li>
            </ol>

            <form v-if="run.ready_to_deliver" class="micro__guess" @submit.prevent="submitDelivery">
              <label for="pbl-closing">{{ run.delivery_prompt }}</label>
              <p class="micro__note">
                说给没做过这道题的同学听：用了什么、凭什么能用、结论在什么条件下成立。
              </p>
              <textarea
                id="pbl-closing"
                v-model="closing"
                rows="4"
                maxlength="1000"
                data-test="pbl-closing"
              />
              <p v-if="closingAsk" class="micro__ask" role="status" data-test="pbl-ask">
                {{ closingAsk }}
              </p>
              <button
                type="submit"
                class="btn-main"
                :disabled="busy || !closing.trim()"
                data-test="pbl-deliver"
              >
                {{ busy ? "正在看…" : "交付" }}
              </button>
            </form>
          </template>

          <!-- 完成 -->
          <template v-else-if="done && run?.summary">
            <section class="compare" data-test="pbl-summary">
              <div>
                <h2>一开始你猜</h2>
                <p>{{ run.prediction }}</p>
              </div>
              <div class="compare__after">
                <h2>现在你说</h2>
                <p>{{ run.delivery }}</p>
              </div>
            </section>
            <details class="micro__recap">
              <summary>看一种参考说法</summary>
              <AiMarkdown class="micro__sample" :text="run.summary.sample" />
            </details>

            <section class="gain">
              <h2>这次用到的知识</h2>
              <ul>
                <li v-for="k in run.summary.knowledge" :key="k.name">
                  <p class="gain__name">
                    <strong>{{ k.name }}</strong>
                    <span v-if="k.after" :class="`mastery mastery--${k.after}`">
                      {{ MASTERY_LABELS[k.after] }}
                    </span>
                    <small v-if="k.before">开始前：{{ FAMILIARITY_LABELS[k.before] }}</small>
                  </p>
                  <AiMarkdown class="gain__brief" :text="k.brief" />
                  <p v-if="k.next_review" class="micro__note">
                    {{ day(k.next_review) }}请你回想一次，趁还没忘。
                  </p>
                  <p v-if="k.chapters.length" class="gain__links">
                    在你的书里：
                    <router-link
                      v-for="c in k.chapters"
                      :key="c.node_id"
                      :to="{ name: 'doc', params: { slug: c.slug, nodeId: c.node_id } }"
                    >
                      {{ c.title }}
                    </router-link>
                  </p>
                </li>
              </ul>
            </section>

            <section v-if="run.summary.path" class="micro__again">
              <p>
                你已经走在「{{ run.summary.path.title }}」这条路径上，完成了
                {{ run.summary.path.done }}/{{ run.summary.path.total }}。
              </p>
              <router-link
                class="btn-ghost"
                :to="{ name: 'pbl-path', params: { code: run.summary.path.code } }"
              >
                看看这条路径
              </router-link>
            </section>

            <section v-if="run.summary.next.length" class="micro__next">
              <h2>接着做什么</h2>
              <div class="micro__cards">
                <MicroCard v-for="c in run.summary.next" :key="c.code" :card="c" />
              </div>
            </section>
            <button type="button" class="btn-ghost" data-test="pbl-again" @click="again">
              再做一遍
            </button>
          </template>

          <p v-if="actionError" class="micro__error" role="alert" data-test="pbl-error">
            {{ actionError }}
          </p>

          <footer class="micro__foot">
            <p v-if="micro.source">
              问题改编自 {{ micro.source.title }} {{ micro.source.ref }}，人物、场景与数据均已重新设定。
              <a v-if="micro.source.url" :href="micro.source.url" target="_blank" rel="noopener noreferrer">
                查看原始出处
              </a>
              <span v-if="micro.source.license">授权：{{ micro.source.license }}</span>
              <span v-if="micro.source.attribution">{{ micro.source.attribution }}</span>
            </p>
            <p v-if="reportSent" role="status">已收到，我们会尽快核实并联系你。</p>
            <button v-else type="button" class="micro__report" @click="reporting = !reporting">
              这份内容侵犯了我的权利
            </button>
            <span v-if="micro.copyright_contact">版权联系：{{ micro.copyright_contact }}</span>
            <form v-if="reporting" class="micro__guess" @submit.prevent="sendReport">
              <label for="pbl-report">请说明是哪部分内容、依据是什么</label>
              <textarea id="pbl-report" v-model="reportBody.reason" rows="3" maxlength="2000" />
              <label for="pbl-contact">怎么联系你</label>
              <input id="pbl-contact" v-model="reportBody.contact" maxlength="200" />
              <button
                type="submit"
                class="btn-ghost"
                :disabled="busy || reportBody.reason.trim().length < 5 || reportBody.contact.trim().length < 3"
              >
                提交
              </button>
            </form>
          </footer>
        </main>

      </div>
      <template v-if="run && act >= 2 && !done">
        <FloatingPanel
          v-model:open="scenarioOpen"
          title="题目概况"
          :width="400"
          test-id="pbl-floating-scenario"
        >
          <AiMarkdown :text="micro.scenario_md" />
        </FloatingPanel>
        <FloatingPanel
          v-if="film"
          v-model:open="filmOpen"
          title="讲解动画"
          :width="640"
          test-id="pbl-floating-film"
        >
          <CourseFilm :film="film" :autoplay="false" />
        </FloatingPanel>
        <FloatingPanel
          v-model:open="coachOpen"
          title="问教练 · 提示与对话"
          :width="440"
          test-id="pbl-floating-coach"
        >
          <CoachRail
            :run="run"
            :hints="hints"
            :exhausted="hintsOver"
            :helping="helping"
            :sim-values="liveSimValues"
            @help="help"
          />
        </FloatingPanel>
      </template>
    </template>
    <button v-if="!loading && loadError" type="button" class="btn-ghost" @click="router.back()">
      返回上一页
    </button>
  </div>
</template>

<style scoped>
.micro {
  height: 100%;
  padding: var(--sp-5) var(--sp-5) calc(var(--sp-7) + env(safe-area-inset-bottom, 0px));
  overflow-y: auto;
  overscroll-behavior: contain;
}
.micro__loading,
.micro__missing {
  display: grid;
  place-items: center;
  gap: var(--sp-3);
  min-height: 40vh;
}
.micro__head {
  max-width: 1520px;
  margin: 0 auto var(--sp-5);
}
.micro__back {
  display: inline-flex;
  align-items: center;
  min-height: 32px;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  text-decoration: none;
}
.micro__head h1 {
  max-width: 34em;
  margin: var(--sp-2) 0;
  font-size: var(--fs-2xl);
  line-height: 1.4;
  text-wrap: balance;
}
.micro__meta {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-4);
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.micro__tag {
  color: var(--c-project);
}
.micro__acts {
  display: flex;
  gap: var(--sp-2);
  margin: var(--sp-4) 0 0;
  padding: 0;
  list-style: none;
}
.micro__acts li {
  flex: 1;
  max-width: 200px;
  padding-top: var(--sp-2);
  border-top: 3px solid var(--c-border);
  color: var(--c-text-faint);
  font-size: var(--fs-sm);
}
.micro__acts .is-now {
  border-color: var(--c-project);
  color: var(--c-text);
  font-weight: 650;
}
.micro__acts .is-done {
  border-color: var(--c-project);
  color: var(--c-text-muted);
}
.micro__layout {
  max-width: 1520px;
  margin: 0 auto;
}
.micro--reading .micro__head,
.micro--reading .micro__layout {
  max-width: var(--prose-max);
}
.micro--steps .micro__head,
.micro--steps .micro__layout {
  max-width: 60rem;
}
.micro--steps .micro__layout {
  container-type: inline-size;
}
.micro__tools {
  position: sticky;
  top: 0;
  z-index: 8;
  display: flex;
  justify-content: flex-end;
  margin-bottom: var(--sp-3);
  padding: var(--sp-1) 0;
  background: transparent;
  pointer-events: none;
}
.micro__tools-group {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: var(--sp-2);
  width: fit-content;
  max-width: 100%;
  margin-left: auto;
  padding: var(--sp-1);
  border-radius: var(--r-lg);
  background: color-mix(in srgb, var(--c-bg) 88%, transparent);
  backdrop-filter: blur(10px);
  pointer-events: auto;
}
.micro__tools button {
  min-height: 44px;
  padding: 0 var(--sp-4);
  border: 1px solid var(--c-project);
  border-radius: 999px;
  background: var(--c-bg-elev);
  color: var(--c-project);
  font: inherit;
  font-weight: 600;
  cursor: pointer;
  box-shadow: var(--shadow-1);
}
.micro__tools button:hover {
  background: var(--c-project-soft);
}
.micro__main {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sp-5);
  min-width: 0;
}
.micro__main > * {
  width: 100%;
}
.micro--reading .micro__main {
  align-items: center;
}
.micro__main > .btn-main,
.micro__main > .btn-ghost {
  width: auto;
}
.micro__main--reading > .micro__paper,
.micro__main--reading > .film,
.micro__main--reading > .micro__guess,
.micro__main--reading > .compare,
.micro__main--reading > .gain,
.micro__main--reading > .micro__recap,
.micro__main--reading > .micro__again {
  max-width: var(--prose-max);
}
.micro__paper {
  padding: var(--sp-5);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  line-height: var(--lh-prose);
  box-shadow: var(--nm-raised);
}
.micro__lead {
  margin: 0;
  line-height: var(--lh-prose);
}
.micro__note {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.7;
}
.micro__guess {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sp-3);
}
.micro__guess > label {
  font-size: var(--fs-lg);
  font-weight: 650;
}
.micro__guess textarea,
.micro__guess > input {
  width: 100%;
  min-height: 44px;
  padding: var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: 16px;
  line-height: 1.7;
  resize: vertical;
  box-shadow: var(--nm-inset-sm);
}
.micro__guess textarea:focus-visible,
.micro__guess > input:focus-visible {
  border-color: var(--c-project);
  outline: 2px solid var(--c-project-soft);
}
.micro__rate {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin: 0;
  padding: 0;
  border: 0;
}
.micro__rate legend {
  margin-bottom: var(--sp-2);
  font-size: var(--fs-sm);
}
.micro__rate label {
  position: relative;
  cursor: pointer;
}
.micro__rate input {
  position: absolute;
  opacity: 0;
}
.micro__rate span {
  display: flex;
  align-items: center;
  min-height: 44px;
  padding: 0 var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}
.micro__rate input:checked + span {
  border-color: var(--c-project);
  background: var(--c-project-soft);
  color: var(--c-project);
  font-weight: 650;
}
.micro__rate input:focus-visible + span {
  outline: 2px solid var(--c-project);
  outline-offset: 2px;
}
.btn-main,
.btn-ghost {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 44px;
  padding: 0 var(--sp-5);
  border: 1px solid var(--c-project);
  border-radius: var(--r-md);
  background: var(--c-project);
  color: var(--c-text-inverse);
  font: inherit;
  font-weight: 650;
  text-decoration: none;
  cursor: pointer;
}
.btn-ghost {
  background: none;
  color: var(--c-project);
}
.btn-main:disabled,
.btn-ghost:disabled {
  opacity: 0.5;
  cursor: default;
}
.btn-main:focus-visible,
.btn-ghost:focus-visible {
  outline: 2px solid var(--c-project);
  outline-offset: 2px;
}
.micro__ask {
  margin: 0;
  padding: var(--sp-3) var(--sp-4);
  border-left: 3px solid var(--co-notice-edge);
  border-radius: var(--r-sm);
  background: var(--co-notice-bg);
  line-height: 1.7;
}
.micro__error {
  margin: 0;
  color: var(--c-danger);
}
.micro__recap summary,
.micro__scenario summary,
.steps summary {
  min-height: 36px;
  color: var(--c-project);
  font-size: var(--fs-sm);
  cursor: pointer;
}
.micro__again {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border-radius: var(--r-md);
  background: var(--c-project-soft);
}
.micro__again p {
  margin: 0;
}
.steps {
  margin: 0;
  padding: 0;
  list-style: none;
}
.steps__item {
  position: relative;
  padding: 0 0 var(--sp-5) 44px;
  scroll-margin-top: var(--sp-4);
}
.steps__item:not(:last-child)::before {
  content: "";
  position: absolute;
  top: 30px;
  bottom: 0;
  left: 13px;
  border-left: 2px solid var(--c-border);
}
.steps__head {
  display: flex;
  align-items: baseline;
  gap: var(--sp-3);
  min-height: 28px;
  margin: 0 0 var(--sp-2);
}
.steps__head small {
  color: var(--c-project);
}
.steps__no {
  position: absolute;
  left: 0;
  width: 28px;
  height: 28px;
  border: 1px solid var(--nm-edge);
  border-radius: 50%;
  background: var(--c-bg-elev);
  font-size: var(--fs-sm);
  line-height: 26px;
  text-align: center;
  box-shadow: var(--nm-raised);
}
.steps__item--now .steps__no {
  border-color: var(--c-project);
  background: var(--c-project);
  color: var(--c-text-inverse);
}
.steps__item--locked {
  color: var(--c-text-faint);
}
.steps__prompt {
  margin-bottom: var(--sp-3);
}
.steps__success {
  color: var(--c-text-muted);
}
.steps__actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-3);
  margin: var(--sp-4) 0 var(--sp-2);
}
.steps__item .micro__ask {
  margin-top: var(--sp-3);
}
/* 第三幕：容器够宽时当前作答在左，其余步骤紧凑收进右列；窄屏或 AI 栏占位时自动回到单列。 */
@container (min-width: 900px) {
  .steps--split {
    display: grid;
    grid-template-columns: minmax(0, 1.6fr) minmax(15rem, 1fr);
    grid-template-rows: repeat(var(--step-count), auto);
    column-gap: var(--sp-6);
    align-items: start;
  }
  .steps--split > .steps__item {
    padding-bottom: var(--sp-4);
  }
  .steps--split > .steps__item--now {
    grid-column: 1;
    grid-row: 1 / -1;
  }
  .steps--split > .steps__item:not(.steps__item--now) {
    grid-column: 2;
    grid-row: var(--step-row);
    min-width: 0;
    padding: var(--sp-3) var(--sp-3) var(--sp-3) 44px;
    border: 1px solid var(--c-border);
    border-radius: var(--r-md);
    background: color-mix(in srgb, var(--c-bg-elev) 72%, transparent);
  }
  .steps--split > .steps__item:not(.steps__item--now)::before {
    display: none;
  }
  .steps--split > .steps__item:not(.steps__item--now) .steps__no {
    top: var(--sp-3);
    left: var(--sp-3);
    width: 24px;
    height: 24px;
    line-height: 22px;
  }
  .steps--split > .steps__item:not(.steps__item--now) .steps__head {
    margin-bottom: 0;
    font-size: var(--fs-sm);
  }
  .steps--split > .steps__item:not(.steps__item--now) .steps__success {
    margin: var(--sp-2) 0 0;
    font-size: var(--fs-sm);
    line-height: 1.65;
  }
}
.compare {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: var(--sp-4);
}
.compare > div {
  padding: var(--sp-4);
  border: 1px dashed var(--c-border-strong);
  border-radius: var(--r-md);
}
.compare > .compare__after {
  border: 1px solid var(--c-project);
  background: var(--c-project-soft);
}
.compare h2,
.gain h2,
.micro__next h2 {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-base);
}
.compare p {
  margin: 0;
  line-height: 1.8;
  white-space: pre-wrap;
}
.gain ul {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  margin: 0;
  padding: 0;
  list-style: none;
}
.gain p {
  margin: 0 0 var(--sp-1);
  line-height: 1.7;
}
.gain__brief {
  margin: 0 0 var(--sp-1);
  line-height: 1.7;
}
.micro__sample {
  margin-top: var(--sp-2);
}
.gain__name {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--sp-3);
}
.gain__name small {
  color: var(--c-text-muted);
}
.gain__links {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-3);
  font-size: var(--fs-sm);
}
.mastery {
  font-size: var(--fs-sm);
  font-weight: 650;
}
.mastery--green {
  color: var(--co-answer-title);
}
.mastery--yellow {
  color: var(--co-notice-title);
}
.mastery--red {
  color: var(--co-danger-title);
}
.micro__cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: var(--sp-4);
}
.micro__foot {
  margin-top: var(--sp-5);
  padding-top: var(--sp-4);
  border-top: 1px solid var(--c-border);
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.8;
}
.micro__foot p {
  margin: 0;
}
.micro__report {
  min-height: 32px;
  margin-right: var(--sp-3);
  padding: 0;
  border: 0;
  background: none;
  color: inherit;
  font: inherit;
  text-decoration: underline;
  cursor: pointer;
}
@media (max-width: 900px) {
  .micro {
    padding: var(--sp-4) var(--sp-4) var(--sp-4);
  }
}
@media (max-width: 640px) {
  .micro__head h1 {
    font-size: var(--fs-xl);
  }
  .micro__paper {
    padding: var(--sp-4);
  }
}

/* ---------------- 第二幕：理思路铺满剩余高度 ---------------- */

.micro--thread {
  display: flex;
  flex-direction: column;
  padding: var(--sp-2) var(--sp-4) calc(var(--sp-3) + env(safe-area-inset-bottom, 0px));
}
.micro--thread > .micro__head {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1) var(--sp-3);
  width: 100%;
  margin: 0 auto var(--sp-2);
}
.micro--thread .micro__back {
  flex: none;
  min-height: 24px;
  font-size: var(--fs-xs);
}
.micro--thread .micro__head h1 {
  flex: 1 1 240px;
  min-width: 0;
  max-width: none;
  margin: 0;
  font-size: var(--fs-lg);
  line-height: 1.35;
}
.micro--thread .micro__meta {
  display: none;
}
.micro--thread .micro__acts {
  flex: none;
  gap: var(--sp-3);
  margin: 0;
}
.micro--thread .micro__acts li {
  flex: none;
  max-width: none;
  padding: 0;
  border-top: 0;
  font-size: var(--fs-xs);
  line-height: 1.4;
}
.micro--thread .micro__layout {
  position: relative;
  display: flex;
  flex-direction: column;
  flex: 1 0 auto;
  width: 100%;
  container-type: inline-size;
}
.micro--thread .micro__main {
  flex: 1 0 auto;
  gap: var(--sp-2);
}
.micro--thread .micro__lead {
  font-size: var(--fs-sm);
  line-height: 1.5;
}
.micro--thread .micro__tools {
  margin-bottom: 0;
  padding: 0;
}
.micro--thread .micro__tools-group {
  padding: 0;
}
.micro--thread .micro__ask {
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-sm);
  line-height: 1.6;
}
/* 版权与来源在阅读幕与完成页都看得到；理思路时先让位给推理画布。 */
.micro--thread .micro__foot {
  display: none;
}
@media (min-width: 720px) {
  /* 工具条叠在引导语同一行的右侧，不再单独占一条工具栏。 */
  .micro--thread .micro__tools {
    position: absolute;
    top: 0;
    right: 0;
    width: auto;
    z-index: 8;
  }
  .micro--thread .micro__lead {
    display: flex;
    align-items: center;
    min-height: 44px;
    padding-right: 248px;
  }
}
</style>
