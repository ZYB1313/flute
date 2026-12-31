<script setup lang="ts">
/**
 * 大题陪写的作答框：所有输入方式合在一个框里。
 *
 * 写式子、用中文说式子、说这一步做什么，都写进同一个框；手写、点哪改哪也作用于它。
 * 其余控件用得上才出现：有中文才有「写成式子」，有历史才有撤销，写成了式子才能点选。
 *
 * 「写成式子」（说动作）：把框里的中文连同起点那一行交给后端代笔，结果替换框内
 * 文字（可撤销），并注明机器核对结论；是否提交仍由学生决定。
 */
import { NButton } from "naive-ui";
import { renderTex } from "@/composables/tex";
import { computed, onBeforeUnmount, ref, watch } from "vue";

import { toApiError } from "@/api/client";
import { writeSolveMove, type SolveMoveResult, type SolveVerdict } from "@/api/solve";
import LatexStepEditor from "@/components/solve/LatexStepEditor.vue";
import {
  createWritingTracer,
  type StepTrace,
  type TraceEventDetail,
} from "@/composables/writingTrace";

const props = defineProps<{
  modelValue: string;
  attemptId: string | null;
  ordinal: number;
  /** 「说动作」可以接着做的式子，越靠后越近。 */
  lines: string[];
  /** 判定中：暂时不能改。 */
  busy?: boolean;
  /** 已写对、已跳过、AI 已代写或整题收尾：只展示结果。 */
  settled?: boolean;
  submitLabel: string;
  hintLabel: string;
  hintBusy?: boolean;
  hintMaxed?: boolean;
  /** 一步写了多个式子时，每个式子的判定。 */
  lineVerdicts?: SolveVerdict[];
  /** v4.5.0：轮到这一步了（「动笔前想了多久」从这时算起）。缺省视为轮到。 */
  active?: boolean;
}>();
const emit = defineEmits<{
  "update:modelValue": [value: string];
  /** v4.5.0：带上这一步的书写过程（没有输入时为 undefined）。 */
  submit: [trace?: StepTrace];
  hint: [];
}>();

// v4.5.0：记这一步怎么写出来的（停顿、擦改），交给后端看掌握程度，不影响对错。
const tracer = createWritingTracer(undefined, { armed: false });
onBeforeUnmount(() => tracer.dispose());
watch(
  () => props.active !== false && !props.settled,
  (current) => {
    if (current) tracer.start();
  },
  { immediate: true },
);

function onTrace(event: Event): void {
  if (props.settled) return;
  const detail = (event as CustomEvent<TraceEventDetail>).detail;
  if (detail?.type === "stroke") tracer.input("stroke");
  else if (detail?.type === "erase") tracer.erase(detail.count ?? 1);
}

function onKey(event: KeyboardEvent): void {
  if (props.settled || event.isComposing) return;
  if (event.key === "Backspace" || event.key === "Delete") tracer.delete();
  else if (event.key.length === 1 || event.key === "Enter") tracer.input("key");
}

function submit(): void {
  emit("submit", tracer.snapshot());
}

const editor = ref<InstanceType<typeof LatexStepEditor> | null>(null);
const writing = ref(false);
const error = ref<string | null>(null);
const question = ref<{ text: string; options: string[] } | null>(null);
/** 最近一次代笔：框里还是这个式子时，显示核对结论，并作为下一个动作的起点。 */
const written = ref<{ said: string; latex: string; check: SolveMoveResult["check"] } | null>(null);
const chosen = ref<string | null>(null);

const hasWords = computed(() => /[\u3400-\u9fff]/.test(props.modelValue));
const canWrite = computed(() => !!props.attemptId && hasWords.value && !props.busy && !props.settled);
const starts = computed(() => [
  ...new Set([...props.lines, ...(written.value ? [written.value.latex] : [])]),
]);
const base = computed(() => chosen.value ?? starts.value.at(-1) ?? "");
const note = computed(() =>
  written.value && written.value.latex === props.modelValue ? written.value : null,
);

const CHECK_LABEL: Record<SolveMoveResult["check"], string> = {
  verified: "机器已核对",
  unverified: "未核对，请自己看一眼",
  mismatch: "和上一行不相等，请检查这个动作",
  none: "按你说的写出",
};

watch(
  () => props.modelValue,
  (next, prev) => {
    error.value = null;
    question.value = null;
    // 写了一截又整个清空：算一次整步重写。
    if (!next.trim() && (prev ?? "").trim().length >= 4) tracer.rewrite();
  },
);

watch(
  () => props.settled,
  (settled) => {
    if (!settled) {
      tracer.reset();
      if (props.active !== false) tracer.start();
    }
  },
);

function math(tex: string): string {
  return renderTex(tex, {
    throwOnError: false,
    output: "html",
    strict: false,
    trust: false,
  });
}

async function write(words = props.modelValue): Promise<void> {
  const said = words.trim();
  if (!said || writing.value || !props.attemptId) return;
  writing.value = true;
  error.value = null;
  question.value = null;
  const before = props.modelValue;
  try {
    const out = await writeSolveMove(props.attemptId, props.ordinal, said, base.value);
    // 等待期间学生又改了内容：不覆盖他正在写的东西。
    if (props.modelValue !== before) return;
    tracer.input("voice");
    if (out.kind === "ask") question.value = { text: out.question, options: out.options };
    else if (out.kind === "unavailable") {
      error.value = "这句话暂时没能写成式子。可以换个说法，或者直接提交，AI 会理解并判定。";
    } else {
      written.value = { said, latex: out.latex, check: out.check };
      chosen.value = null;
      editor.value?.replaceAll(out.latex);
    }
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    writing.value = false;
  }
}
</script>

<template>
  <div
    class="composer"
    :data-test="`solve-composer-${ordinal}`"
    @writing-trace="onTrace"
    @keydown.capture="onKey"
  >
    <LatexStepEditor
      ref="editor"
      tidy
      desktop-ink
      :settled="settled"
      :line-verdicts="lineVerdicts"
      :model-value="modelValue"
      :disabled="busy || settled"
      placeholder="写式子，或用中文说（y等于x平方、两边对x求导）；不会写就写思路，直接提交"
      @update:model-value="emit('update:modelValue', $event)"
    >
      <template #notes>
        <!-- 只有要「写成式子」时才需要知道接着哪一行做。 -->
        <div v-if="canWrite && base" class="composer__from" data-test="move-base">
          <span>接着这一行：</span>
          <button
            v-for="line in starts.slice(-3)"
            :key="line"
            type="button"
            class="composer__line"
            :class="{ 'composer__line--on': line === base }"
            :aria-pressed="line === base"
            @click="chosen = line"
            v-html="math(line)"
          />
        </div>
        <p v-if="note" class="composer__check" :class="`composer__check--${note.check}`" data-test="move-check">
          「{{ note.said }}」· {{ CHECK_LABEL[note.check] }}
        </p>
        <div v-if="question" class="composer__ask" role="status" data-test="move-ask">
          <span>{{ question.text }}</span>
          <button
            v-for="option in question.options"
            :key="option"
            type="button"
            class="composer__option"
            :disabled="writing"
            @click="write(option)"
          >
            {{ option }}
          </button>
        </div>
        <p v-if="error" class="composer__error" role="alert">{{ error }}</p>
      </template>
      <template #actions>
        <button
          type="button"
          class="composer__hint solve__hint-orb"
          :disabled="hintBusy || hintMaxed"
          :aria-label="hintMaxed ? '提示已给完' : hintLabel"
          :data-test="`solve-hint-${ordinal}`"
          @click="emit('hint')"
        >
          <span class="composer__orb" aria-hidden="true">AI</span>{{ hintLabel }}
        </button>
        <NButton
          v-if="canWrite"
          size="small"
          secondary
          type="primary"
          :disabled="writing"
          data-test="move-run"
          @click="write()"
        >
          {{ writing ? "书写中…" : "写成式子" }}
        </NButton>
        <NButton
          size="small"
          type="primary"
          :disabled="busy || writing || !modelValue.trim()"
          :data-test="`solve-submit-${ordinal}`"
          @click="submit"
        >
          {{ busy ? "判定中…" : submitLabel }}
        </NButton>
      </template>
    </LatexStepEditor>
  </div>
</template>

<style scoped>
.composer__from,
.composer__ask {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.composer__line,
.composer__option {
  max-width: 100%;
  min-height: 32px;
  overflow-x: auto;
  padding: 0 var(--sp-2);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: transparent;
  color: var(--c-text);
  font: inherit;
  cursor: pointer;
}

.composer__line--on,
.composer__option:hover:not(:disabled) {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.composer__check,
.composer__error {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.composer__check--verified {
  color: var(--c-success);
}

.composer__check--unverified,
.composer__check--mismatch {
  color: var(--co-notice-title);
}

.composer__error {
  color: var(--c-danger);
}

.composer__hint {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 32px;
  padding: 0 var(--sp-2);
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
}

.composer__hint:hover:not(:disabled) {
  color: var(--c-accent);
}

.composer__hint:disabled {
  opacity: 0.6;
  cursor: default;
}

.composer__orb {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  background: linear-gradient(135deg, #6ea1ff, #8b7bff);
  color: #10131a;
  font-size: 10px;
  font-weight: 700;
}

@media (pointer: coarse) {
  .composer__line,
  .composer__option,
  .composer__hint {
    min-height: 44px;
  }
}
</style>
