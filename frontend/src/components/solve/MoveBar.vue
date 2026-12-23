<script setup lang="ts">
/**
 * V3.5.0「说动作，不写式子」：学生说这一步做什么，系统把式子写出来。
 *
 * * 动作作用在一行已有的式子上（题面或之前的步骤），可以换一行；
 * * 可以连着说：写出来的式子接着当下一个动作的起点；
 * * 结果带核对标记——核对不了就明说，绝不装成对的；
 * * 只有点「用这个式子」才进作答框，判定仍走原来的提交流程。
 */
import katex from "katex";
import { computed, ref, watch } from "vue";

import { writeSolveMove, type SolveMoveResult } from "@/api/solve";
import { toApiError } from "@/api/client";

const props = defineProps<{
  attemptId: string;
  ordinal: number;
  /** 可以作为起点的式子，越靠后越近。 */
  lines: string[];
  disabled?: boolean;
}>();
const emit = defineEmits<{ use: [latex: string] }>();

const text = ref("");
const busy = ref(false);
const error = ref<string | null>(null);
const chosen = ref<string | null>(null);
/** 连续动作写出的式子，最后一条是当前结果。 */
const written = ref<{ said: string; latex: string; check: SolveMoveResult["check"] }[]>([]);
const question = ref<{ text: string; options: string[] } | null>(null);

const latest = computed(() => written.value.at(-1) ?? null);
const base = computed(() => latest.value?.latex ?? chosen.value ?? props.lines.at(-1) ?? "");

watch(
  () => props.attemptId,
  () => {
    written.value = [];
    question.value = null;
    chosen.value = null;
    text.value = "";
  },
);

const CHECK_LABEL: Record<SolveMoveResult["check"], string> = {
  verified: "机器已核对",
  unverified: "未核对，请自己看一眼",
  mismatch: "和上一行不相等，请检查这个动作",
  none: "按你说的写出",
};

function math(tex: string): string {
  return katex.renderToString(tex, {
    throwOnError: false,
    output: "html",
    strict: false,
    trust: false,
  });
}

async function run(said: string): Promise<void> {
  const words = said.trim();
  if (!words || busy.value || props.disabled) return;
  busy.value = true;
  error.value = null;
  question.value = null;
  try {
    const out = await writeSolveMove(props.attemptId, props.ordinal, words, base.value);
    if (out.kind === "ask") {
      text.value = words;
      question.value = { text: out.question, options: out.options };
    } else if (out.kind === "unavailable") {
      error.value = "这句话暂时没能写成式子。换个说法再试，或者直接在下面输入。";
    } else {
      written.value = [...written.value, { said: words, latex: out.latex, check: out.check }];
      text.value = "";
    }
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = false;
  }
}

function use(): void {
  if (!latest.value) return;
  emit("use", latest.value.latex);
  written.value = [];
}
</script>

<template>
  <section class="move" :data-test="`solve-move-${ordinal}`" aria-label="说动作，自动写式子">
    <div v-if="lines.length && !written.length" class="move__bases">
      <span class="move__hint">对这一行做：</span>
      <button
        v-for="line in lines"
        :key="line"
        type="button"
        class="move__line"
        :class="{ 'move__line--on': line === base }"
        :aria-pressed="line === base"
        @click="chosen = line"
        v-html="math(line)"
      />
    </div>

    <ol v-if="written.length" class="move__chain" data-test="move-chain">
      <li v-for="(row, i) in written" :key="i" class="move__row">
        <span class="move__said">{{ row.said }}</span>
        <span class="move__math" v-html="math(row.latex)" />
        <span class="move__check" :class="`move__check--${row.check}`" data-test="move-check">
          {{ CHECK_LABEL[row.check] }}
        </span>
      </li>
    </ol>

    <form class="move__form" @submit.prevent="run(text)">
      <input
        v-model="text"
        class="move__input"
        type="text"
        maxlength="300"
        autocomplete="off"
        :disabled="disabled || busy"
        aria-label="这一步做什么"
        :placeholder="
          written.length ? '接着做什么？比如：交换上下限' : '说这一步做什么，比如：两边对x求导、令u=1-x²'
        "
        data-test="move-input"
      />
      <button
        type="submit"
        class="move__btn move__btn--main"
        :disabled="disabled || busy || !text.trim()"
        data-test="move-run"
      >
        {{ busy ? "书写中…" : "写出来" }}
      </button>
    </form>

    <div v-if="question" class="move__ask" role="status" data-test="move-ask">
      <p>{{ question.text }}</p>
      <button
        v-for="option in question.options"
        :key="option"
        type="button"
        class="move__btn"
        :disabled="busy"
        @click="run(option)"
      >
        {{ option }}
      </button>
    </div>
    <p v-if="error" class="move__error" role="alert">{{ error }}</p>

    <div v-if="written.length" class="move__actions">
      <button type="button" class="move__btn move__btn--main" data-test="move-use" @click="use">
        用这个式子
      </button>
      <button type="button" class="move__btn" data-test="move-back" :disabled="busy" @click="written = written.slice(0, -1)">
        退回一步
      </button>
    </div>
  </section>
</template>

<style scoped>
.move {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
}

.move__bases,
.move__actions,
.move__ask {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.move__hint,
.move__said {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.move__line {
  max-width: 100%;
  min-height: 36px;
  overflow-x: auto;
  padding: var(--sp-1) var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  cursor: pointer;
}

.move__line--on {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.move__chain {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  margin: 0;
  padding: 0;
  list-style: none;
}

.move__row {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

/* 式子像被人从左往右写出来，核对结果随后才浮现。 */
.move__row:last-child .move__math {
  animation: move-write 620ms cubic-bezier(0.4, 0, 0.3, 1) both;
}

.move__row:last-child .move__check {
  animation: move-check 260ms 560ms ease-out both;
}

@keyframes move-write {
  from {
    clip-path: inset(-10% 100% -10% 0);
  }
  to {
    clip-path: inset(-10% 0 -10% 0);
  }
}

@keyframes move-check {
  from {
    opacity: 0;
    transform: translateY(4px);
  }
}

@media (prefers-reduced-motion: reduce) {
  .move__row:last-child .move__math,
  .move__row:last-child .move__check {
    animation: none;
  }
}

.move__math {
  overflow-x: auto;
  overflow-y: hidden;
  padding: var(--sp-1) 0;
  font-size: 1.15rem;
}

.move__check {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.move__check--verified {
  color: var(--c-success);
}

.move__check--unverified,
.move__check--mismatch {
  color: var(--co-notice-title);
}

.move__error {
  color: var(--c-danger);
}

.move__form {
  display: flex;
  gap: var(--sp-2);
}

.move__input {
  flex: 1;
  min-width: 0;
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  /* 小于 16px 时 iOS 聚焦会整页放大。 */
  font-size: 1rem;
}

.move__input:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 1px;
}

.move__btn {
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  white-space: nowrap;
  cursor: pointer;
}

.move__btn--main {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.move__btn:disabled {
  opacity: 0.5;
  cursor: default;
}

.move__ask p,
.move__error {
  width: 100%;
  margin: 0;
  font-size: var(--fs-sm);
}
</style>
