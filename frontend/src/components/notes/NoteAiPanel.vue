<script setup lang="ts">
/**
 * 笔记旁的 AI：整理、改详略、解释，再把解释做成可交互模块。
 *
 * 结果只显示在这里，不碰原文；要用的话由用户点「插入」。选中的内容可以来自正文，
 * 也可以来自这里的任意一条结果。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

import type { ChartData, HtmlSpec } from "@/api/charts";
import { toApiError } from "@/api/client";
import { deleteNoteResult, streamNoteAi, type NoteAction, type NoteAiResult } from "@/api/notes";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import AnswerSources from "@/components/ai/AnswerSources.vue";
import HtmlModule from "@/components/notes/HtmlModule.vue";
import NoteIcon from "@/components/notes/NoteIcon.vue";
import { useChartStore } from "@/stores/charts";
import { moduleBlock, selectedText } from "@/utils/noteText";

const props = defineProps<{
  noteId: string;
  slug: string;
  body: string;
  /** 正文里选中的内容。 */
  selection: string;
  initial: NoteAiResult[];
}>();
const emit = defineEmits<{
  insert: [text: string, after: string];
  saveAs: [title: string, text: string];
  /** V4.3.0：进入插入位置模式，自己挑笔记和位置。 */
  place: [text: string];
}>();

const MAX = 6000;
const LEVELS = ["一句话", "精简", "适中", "详细", "非常详细"];
const charts = useChartStore();

const results = ref<NoteAiResult[]>([...props.initial]);
const level = ref(3);
const question = ref("");
const running = ref<{ label: string; text: string; wait: string } | null>(null);
const error = ref<string | null>(null);
/** 在结果里选中的内容，优先于正文选区（它是最近一次选择）。 */
const picked = ref("");
const list = ref<HTMLElement | null>(null);
const askBox = ref<HTMLInputElement | null>(null);
let controller: AbortController | null = null;

const making = ref<string | null>(null);
const asking = ref<string | null>(null);
const made = ref<Record<string, ChartData>>({});
const copied = ref<string | null>(null);

const target = computed(() => picked.value || props.selection);
const source = computed(() => target.value || props.body);
const tooLong = computed(() => source.value.trim().length > MAX);
const ready = computed(() => source.value.trim() !== "" && !tooLong.value && !running.value);
const modulePrice = computed(() => charts.meta?.interactive?.price ?? null);
const moduleOpen = computed(
  () => charts.meta?.interactive?.enabled === true && (charts.meta.trial === null || charts.meta.trial.remaining > 0),
);

watch(() => props.noteId, () => {
  controller?.abort();
  results.value = [...props.initial];
  picked.value = "";
  question.value = "";
  error.value = null;
});
watch(() => props.selection, (text) => {
  if (text) picked.value = "";
});

function onSelect(): void {
  if (!list.value) return;
  const selection = window.getSelection();
  if (!selection?.anchorNode || !list.value.contains(selection.anchorNode)) return;
  picked.value = selectedText(list.value);
}

async function run(action: NoteAction): Promise<void> {
  if (!ready.value) return;
  const text = source.value.trim();
  const id = props.noteId;
  const label = { organize: "整理", detail: "改详略", explain: "解释" }[action];
  const mine = (controller = new AbortController());
  running.value = { label, text: "", wait: "" };
  error.value = null;
  const at = props.body.indexOf(text);
  const context = action === "explain" && at >= 0 ? props.body.slice(Math.max(0, at - 700), at + text.length + 700) : "";
  try {
    for await (const event of streamNoteAi(
      id,
      { action, text, level: level.value, context, question: action === "explain" ? question.value.trim() : "" },
      mine.signal,
    )) {
      if (mine.signal.aborted) return;
      if (event.type === "delta") running.value = { label, wait: "", text: (running.value?.text ?? "") + event.text };
      else if (event.type === "queued") {
        running.value = { label, text: "", wait: event.position === null ? "正在排队…" : `前面约 ${event.position} 个请求…` };
      } else if (event.type === "saved") {
        results.value = [event.result, ...results.value];
        question.value = "";
      } else error.value = event.text;
    }
  } catch (err) {
    if (!mine.signal.aborted) error.value = toApiError(err).message;
  } finally {
    if (controller === mine) {
      controller = null;
      running.value = null;
    }
  }
}

function stop(): void {
  controller?.abort();
  controller = null;
  running.value = null;
}

async function remove(row: NoteAiResult): Promise<void> {
  try {
    await deleteNoteResult(row.id);
    results.value = results.value.filter((r) => r.id !== row.id);
  } catch (err) {
    error.value = toApiError(err).message;
  }
}

async function copy(row: NoteAiResult): Promise<void> {
  try {
    await navigator.clipboard.writeText(row.content);
    copied.value = row.id;
  } catch {
    error.value = "浏览器不允许复制，请手动选中后复制";
  }
}

/** 解释 → 可交互模块：先看清价格再点确认。 */
async function makeModule(row: NoteAiResult): Promise<void> {
  asking.value = null;
  making.value = row.id;
  error.value = null;
  const chart = await charts.generate({
    kind: "interactive_html",
    question: row.source_text.slice(0, 2000),
    answer: row.content.slice(0, 12000),
  });
  making.value = null;
  if (chart) made.value = { ...made.value, [row.id]: chart };
  else {
    const notice = charts.notices.filter((n) => n.kind === "interactive_html").at(-1);
    error.value = notice?.message ?? "暂时不能生成互动模块，请稍后再试";
  }
}

/** V4.3.0：从正文旁的「问 AI」过来，直接把光标放进提问框。 */
function focusAsk(): void {
  window.setTimeout(() => askBox.value?.focus(), 60);
}

defineExpose({ focusAsk });

onMounted(() => {
  document.addEventListener("selectionchange", onSelect);
  void charts.loadMeta(true);
});
onBeforeUnmount(() => {
  document.removeEventListener("selectionchange", onSelect);
  controller?.abort();
});
</script>

<template>
  <section class="nai" aria-label="AI 辅助">
    <div class="nai__target" :class="{ 'nai__target--on': target }" data-test="note-ai-target">
      <template v-if="target">
        <b>已选中 {{ target.length }} 字</b>
        <span class="nai__quote">{{ target.slice(0, 60) }}{{ target.length > 60 ? "…" : "" }}</span>
        <button v-if="picked" type="button" class="note-btn note-btn--small" @click="picked = ''">取消选中</button>
      </template>
      <span v-else>没有选中内容，将处理整篇笔记。选中正文或下面结果里的任意一段，可以只处理那一段。</span>
    </div>
    <p v-if="tooLong" class="nai__error" role="alert">一次最多处理 {{ MAX }} 字，请选中其中一段。</p>

    <label class="nai__level">
      <span>详略程度：<b>{{ LEVELS[level - 1] }}</b></span>
      <input
        v-model.number="level"
        type="range"
        min="1"
        max="5"
        step="1"
        :aria-valuetext="LEVELS[level - 1]"
        data-test="note-ai-level"
      />
      <span class="nai__ticks" aria-hidden="true"><i v-for="(l, k) in LEVELS" :key="l" :class="{ 'is-on': k + 1 === level }">{{ l }}</i></span>
    </label>
    <div class="nai__acts">
      <button type="button" class="note-btn" :disabled="!ready" data-test="note-ai-organize" @click="run('organize')">
        <NoteIcon name="tidy" />整理
      </button>
      <button type="button" class="note-btn" :disabled="!ready" data-test="note-ai-detail" @click="run('detail')">
        <NoteIcon name="rewrite" />按这个详略重写
      </button>
      <button type="button" class="note-btn" :disabled="!ready || !target" data-test="note-ai-explain" @click="run('explain')">
        <NoteIcon name="explain" />解释选中的
      </button>
    </div>
    <input
      v-if="target"
      ref="askBox"
      v-model="question"
      class="nai__ask"
      type="text"
      maxlength="300"
      placeholder="想问得更具体？比如：为什么要去心邻域（可不填）"
      aria-label="对选中内容的具体问题"
      @keydown.enter.prevent="run('explain')"
    />
    <p v-if="error" class="nai__error" role="alert">{{ error }}</p>

    <div ref="list" class="nai__list">
      <article v-if="running" class="nai__card nai__card--live" aria-live="polite">
        <header class="nai__head">
          <b>正在{{ running.label }}…</b>
          <button type="button" class="note-btn note-btn--small" @click="stop">停止</button>
        </header>
        <p v-if="running.wait">{{ running.wait }}</p>
        <AiMarkdown v-if="running.text" :text="running.text" />
        <span v-else class="nai__ghost" aria-hidden="true"><i /><i /><i /></span>
      </article>

      <article v-for="row in results" :key="row.id" class="nai__card" data-test="note-ai-result">
        <header class="nai__head">
          <b>{{ row.action_label }}</b><span>{{ row.level_label }}</span>
        </header>
        <details v-if="row.source_text" class="nai__source">
          <summary>原文：{{ row.source_text.slice(0, 40) }}{{ row.source_text.length > 40 ? "…" : "" }}</summary>
          <p>{{ row.source_text }}</p>
        </details>
        <AiMarkdown :text="row.content" />
        <AnswerSources :slug="slug" :sources="row.sources" />

        <div v-if="made[row.id]" class="nai__made">
          <HtmlModule :html="(made[row.id]!.spec as HtmlSpec).html" :title="made[row.id]!.title" />
          <button
            type="button"
            class="note-btn"
            data-test="note-module-insert"
            @click="emit('insert', moduleBlock(made[row.id]!.id, made[row.id]!.title), row.source_text)"
          >
            把模块插入笔记
          </button>
        </div>

        <div class="nai__row">
          <button type="button" class="note-btn" data-test="note-ai-insert" @click="emit('insert', row.content, row.source_text)">
            插在原文后
          </button>
          <button type="button" class="note-btn note-btn--soft" data-test="note-ai-place" @click="emit('place', row.content)">
            <NoteIcon name="place" />选位置插入
          </button>
          <button type="button" class="note-btn" @click="emit('saveAs', row.source_text.slice(0, 20), row.content)">
            另存为新笔记
          </button>
          <button
            v-if="row.action === 'explain' && !made[row.id]"
            type="button"
            class="note-btn"
            :disabled="making !== null || !moduleOpen"
            data-test="note-ai-interactive"
            @click="asking = asking === row.id ? null : row.id"
          >
            {{ making === row.id ? "正在制作，约一分钟…" : "做成互动模块" }}
          </button>
          <button type="button" class="note-btn note-btn--small" @click="copy(row)">{{ copied === row.id ? "已复制" : "复制" }}</button>
          <button type="button" class="note-btn note-btn--small" @click="remove(row)">删除</button>
        </div>
        <div v-if="asking === row.id" class="nai__confirm">
          <span>AI 会写一个能动手操作的小页面，{{ modulePrice }} Credits。没做成自动退回。</span>
          <button type="button" class="note-btn note-btn--main" data-test="note-ai-interactive-ok" @click="makeModule(row)">
            确认制作
          </button>
        </div>
      </article>
    </div>
  </section>
</template>

<style scoped>
.nai,
.nai__list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.nai {
  font-size: var(--fs-sm);
  color: var(--c-text);
}

.nai p {
  margin: 0;
}

.nai__target {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-3);
  border-left: 3px solid var(--c-border-strong);
  border-radius: 4px 10px 10px 4px;
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  line-height: 1.65;
  transition:
    border-color var(--t-base),
    background-color var(--t-base);
  box-shadow: var(--nm-inset-sm);
}

.nai__target--on {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.nai__ticks {
  display: flex;
  justify-content: space-between;
  color: var(--c-text-faint);
  font-size: 11px;
}

.nai__ticks i {
  font-style: normal;
  transition: color var(--t-base);
}

.nai__ticks .is-on {
  color: var(--c-accent);
  font-weight: 650;
}

/* 三个动作一样宽，图标在上：窄栏里也不会挤成两行半。 */
.nai__acts {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--sp-2);
}

.nai__acts .note-btn {
  flex-direction: column;
  gap: 5px;
  padding: 10px 4px;
  font-size: var(--fs-xs);
  white-space: normal;
}

.nai__card {
  animation: kb-rise-in 320ms var(--ease-out-soft) both;
}

.nai__card--live {
  box-shadow: 0 0 0 1px var(--c-accent);
}

.nai__ghost {
  display: grid;
  gap: 9px;
}

.nai__ghost i {
  height: 9px;
  border-radius: 5px;
  background: linear-gradient(90deg, var(--c-border) 30%, var(--c-bg-hover) 50%, var(--c-border) 70%) 100% 0 / 220% 100%;
  animation: nai-shimmer 1.3s linear infinite;
}

.nai__ghost i:last-child {
  width: 60%;
}

@keyframes nai-shimmer {
  to { background-position: -120% 0; }
}

@media (prefers-reduced-motion: reduce) {
  .nai__card,
  .nai__ghost i {
    animation: none;
  }
}

.nai__target b {
  color: var(--c-accent);
}

.nai__quote {
  flex: 1 1 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nai__level {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.nai__level input {
  width: 100%;
  min-height: 28px;
  accent-color: var(--c-accent);
}

.nai__row,
.nai__confirm {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.nai__confirm {
  padding: var(--sp-3);
  border-radius: var(--r-md);
  background: var(--c-accent-soft);
}

.nai__ask {
  min-height: 40px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  box-shadow: var(--nm-raised);
}

.nai__error {
  color: var(--c-danger);
}

.nai__card,
.nai__made {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.nai__card {
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}

.nai__head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.nai__head span,
.nai__source {
  color: var(--c-text-muted);
}

.nai__source summary {
  cursor: pointer;
}

.nai__source p {
  margin-top: var(--sp-2);
  white-space: pre-wrap;
}
</style>
