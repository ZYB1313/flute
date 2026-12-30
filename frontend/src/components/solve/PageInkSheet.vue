<script setup lang="ts">
/**
 * v4.5.0 整页手写：像在纸上一样把整道题写完，按行识别，一次交给 AI 批改。
 *
 * 1. 大画布上写完整个解答（题面在上方，可收起）；
 * 2. 识别：自动按行分成几个式子，逐个识别（手写识别照原规则按式子计费）；认错的点一下就改；
 * 3. 「用这些行」之后可以删掉多余的行，再「交给 AI 批改」；
 * 4. 批改结果：每行对错、第一处错在哪一行、AI 点评；关键步的结论写回逐步视图。
 *
 * 书写过程（停顿、擦改）也一起交上去，用来看掌握程度，不影响对错。
 */
import { NButton } from "naive-ui";
import { computed, onBeforeUnmount, ref } from "vue";

import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import InkPad from "@/components/solve/InkPad.vue";
import { renderTex } from "@/composables/tex";
import { createWritingTracer, type TraceEventDetail } from "@/composables/writingTrace";
import { useSolveStore } from "@/stores/solve";

const props = defineProps<{ title: string; statementMd: string }>();
const emit = defineEmits<{ close: [] }>();

const store = useSolveStore();
const lines = ref<string[]>([]);
const showStatement = ref(true);
const tracer = createWritingTracer();
onBeforeUnmount(() => tracer.dispose());

function onTrace(event: Event): void {
  const detail = (event as CustomEvent<TraceEventDetail>).detail;
  if (detail?.type === "stroke") tracer.input("stroke");
  else if (detail?.type === "erase") tracer.erase(detail.count ?? 1);
}

function onUse(latex: string): void {
  const added = latex
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
  lines.value = [...lines.value, ...added].slice(0, 30);
}

function removeLine(index: number): void {
  lines.value = lines.value.filter((_, i) => i !== index);
  tracer.erase(1);
}

async function onJudge(): Promise<void> {
  await store.submitPage(lines.value, tracer.snapshot("page"));
}

function again(): void {
  store.clearPageResult();
}

function close(): void {
  store.clearPageResult();
  emit("close");
}

const result = computed(() => store.pageResult);

const VERDICT_MARK: Record<string, string> = { correct: "✓", incorrect: "✗", uncertain: "?" };
const KEY_LABEL: Record<string, string> = { correct: "写对了", incorrect: "写错了", missing: "还没写到" };

function tex(line: string): string {
  return renderTex(line, { displayMode: false, throwOnError: false, output: "html", strict: false, trust: false });
}
</script>

<template>
  <div class="page-sheet" role="dialog" aria-modal="true" :aria-label="`整页手写：${props.title}`" data-test="page-sheet">
    <header class="page-sheet__head">
      <strong class="page-sheet__title">整页手写 · {{ props.title }}</strong>
      <button type="button" class="page-sheet__toggle" data-test="page-statement-toggle" @click="showStatement = !showStatement">
        {{ showStatement ? "收起题目" : "看题目" }}
      </button>
      <button type="button" class="page-sheet__close" aria-label="关闭整页手写" data-test="page-close" @click="close">✕</button>
    </header>

    <div class="page-sheet__body">
      <AiMarkdown v-if="showStatement" class="page-sheet__statement" :text="props.statementMd" />

      <template v-if="!result">
        <p class="page-sheet__tip">
          像在纸上一样，从头到尾把解答写完，一行写一个式子或一句话。写完点「识别」，认错的地方点一下就能改。
        </p>
        <div @writing-trace="onTrace">
          <InkPad multi page use-label="用这些行" @use="onUse" @close="close" />
        </div>
        <section v-if="lines.length" class="page-sheet__lines" data-test="page-lines">
          <h4>要交的解答（{{ lines.length }} 行）</h4>
          <ol>
            <li v-for="(line, i) in lines" :key="`${i}-${line}`">
              <span class="page-sheet__tex" v-html="tex(line)" />
              <button type="button" class="page-sheet__remove" :aria-label="`删掉第 ${i + 1} 行`" @click="removeLine(i)">删掉</button>
            </li>
          </ol>
          <p v-if="store.pageError" class="page-sheet__error" role="alert">{{ store.pageError }}</p>
          <NButton type="primary" block :loading="store.pageBusy" data-test="page-judge" @click="onJudge">
            {{ store.pageBusy ? "AI 正在批改…" : "交给 AI 批改" }}
          </NButton>
          <p class="page-sheet__note">批改已含在这道题的价格里，不另收费；每道题最多整页批改 8 次。</p>
        </section>
      </template>

      <section v-else class="page-sheet__result" data-test="page-result">
        <h4>批改结果</h4>
        <ol class="page-sheet__judged">
          <li
            v-for="line in result.lines"
            :key="line.n"
            :class="[`page-sheet__line--${line.verdict}`, { 'page-sheet__line--first': result.first_error === line.n }]"
          >
            <span class="page-sheet__mark" aria-hidden="true">{{ VERDICT_MARK[line.verdict] }}</span>
            <span class="page-sheet__tex" v-html="tex(line.latex)" />
            <span v-if="result.first_error === line.n" class="page-sheet__first">第一处错在这里</span>
          </li>
        </ol>
        <AiMarkdown v-if="result.comment_md" class="page-sheet__comment" :text="result.comment_md" />
        <ul class="page-sheet__keys">
          <li v-for="key in result.keys" :key="key.ordinal" :class="`page-sheet__key--${key.verdict}`">
            第 {{ key.ordinal }} 步：{{ KEY_LABEL[key.verdict] }}<template v-if="key.line">（第 {{ key.line }} 行）</template>
          </li>
        </ul>
        <p v-if="result.trace_note" class="page-sheet__trace" data-test="page-trace">{{ result.trace_note }}</p>
        <div class="page-sheet__actions">
          <NButton secondary :disabled="result.left <= 0" data-test="page-again" @click="again">改一改再交（还能交 {{ result.left }} 次）</NButton>
          <NButton type="primary" data-test="page-back" @click="close">回到逐步视图</NButton>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.page-sheet {
  position: fixed;
  inset: 0;
  z-index: calc(var(--z-overlay) + 70);
  display: flex;
  flex-direction: column;
  background: var(--c-bg);
  color: var(--c-text);
}

.page-sheet__head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border-bottom: 1px solid var(--c-border);
}

.page-sheet__title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.page-sheet__toggle,
.page-sheet__close,
.page-sheet__remove {
  min-height: 36px;
  padding: 0 12px;
  border: 1px solid var(--c-border);
  border-radius: 999px;
  background: transparent;
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.page-sheet__body {
  flex: 1;
  overflow-y: auto;
  padding: var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  max-width: 1100px;
  width: 100%;
  margin: 0 auto;
}

.page-sheet__statement {
  padding: var(--sp-3);
  border-radius: 12px;
  background: var(--c-bg-sunken);
}

.page-sheet__tip,
.page-sheet__note,
.page-sheet__trace {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.page-sheet__trace {
  color: var(--c-warning, #b7791f);
}

.page-sheet__lines h4,
.page-sheet__result h4 {
  margin: 0 0 var(--sp-2);
}

.page-sheet__lines ol,
.page-sheet__judged {
  margin: 0 0 var(--sp-3);
  padding-left: 1.6em;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.page-sheet__lines li,
.page-sheet__judged li {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.page-sheet__tex {
  flex: 1;
  min-width: 0;
  overflow-x: auto;
}

.page-sheet__mark {
  width: 1.4em;
  font-weight: 700;
  text-align: center;
}

.page-sheet__line--correct .page-sheet__mark {
  color: var(--c-success, #2f855a);
}

.page-sheet__line--incorrect .page-sheet__mark {
  color: var(--c-danger, #c53030);
}

.page-sheet__line--first {
  padding: 4px 6px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--c-danger, #c53030) 10%, transparent);
}

.page-sheet__first {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--c-danger, #c53030);
  font-weight: 650;
}

.page-sheet__comment {
  padding: var(--sp-3);
  border-left: 3px solid var(--c-accent);
  border-radius: 8px;
  background: var(--c-accent-soft);
}

.page-sheet__keys {
  margin: 0;
  padding-left: 1.2em;
  font-size: var(--fs-sm);
}

.page-sheet__key--missing {
  color: var(--c-text-muted);
}

.page-sheet__error {
  margin: 0 0 var(--sp-2);
  color: var(--c-danger, #c53030);
  font-size: var(--fs-sm);
}

.page-sheet__actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  justify-content: flex-end;
}
</style>
