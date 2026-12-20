<script setup lang="ts">
/**
 * 复习：到期的回想卡，加上当时没走顺的步骤。
 *
 * 回想卡先想后看：答案默认收着，看过之后自己评一档，下次间隔由这一档决定。
 */
import { NSpin } from "naive-ui";
import { computed, onMounted, reactive, ref } from "vue";

import {
  checkRetry,
  fetchReviews,
  MASTERY_LABELS,
  rateReview,
  type RetryItem,
  type Reviews,
  type StepAnswer,
  type StepResult,
} from "@/api/pbl";
import { toApiError } from "@/api/client";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import StepInput from "@/components/pbl/StepInput.vue";

const data = ref<Reviews | null>(null);
const loading = ref(true);
const error = ref("");
const revealed = ref(false);
const rating = ref(false);
const rated = ref(0);

const RATINGS = [
  { value: "forgot", label: "没想起来" },
  { value: "fuzzy", label: "想起一部分" },
  { value: "good", label: "想起来了" },
] as const;

const card = computed(() => data.value?.cards[0] ?? null);
const finished = computed(
  () => data.value !== null && data.value.cards.length === 0 && data.value.retries.length === 0,
);

async function load(): Promise<void> {
  loading.value = true;
  error.value = "";
  try {
    data.value = await fetchReviews();
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

async function rate(value: "good" | "fuzzy" | "forgot"): Promise<void> {
  if (!card.value || !data.value || rating.value) return;
  rating.value = true;
  error.value = "";
  try {
    await rateReview(card.value.id, value);
    data.value.cards.shift();
    revealed.value = false;
    rated.value += 1;
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    rating.value = false;
  }
}

/* ---- 错步回练 ---- */

interface Attempt {
  answer: StepAnswer;
  result: StepResult | null;
  busy: boolean;
  error: string;
}
const attempts = reactive<Record<string, Attempt>>({});

function keyOf(item: RetryItem): string {
  return `${item.session_id}:${item.step.id}`;
}

function attempt(item: RetryItem): Attempt {
  const key = keyOf(item);
  attempts[key] ??= {
    answer:
      item.step.kind === "plot"
        ? Object.fromEntries((item.step.handles ?? []).map((h) => [h.id, h.start]))
        : null,
    result: null,
    busy: false,
    error: "",
  };
  return attempts[key];
}

async function submitRetry(item: RetryItem): Promise<void> {
  const mine = attempt(item);
  if (mine.busy || mine.answer === null) return;
  mine.busy = true;
  mine.error = "";
  try {
    mine.result = await checkRetry(item.session_id, item.step.id, mine.answer);
  } catch (err) {
    mine.error = toApiError(err).message;
  } finally {
    mine.busy = false;
  }
}

function day(iso: string): string {
  return new Date(iso).toLocaleDateString("zh-CN", { month: "long", day: "numeric" });
}

onMounted(load);
</script>

<template>
  <div class="review">
    <router-link class="review__back" :to="{ name: 'project' }">← 问题库</router-link>
    <h1>回想一下</h1>

    <div v-if="loading" class="review__loading"><NSpin /></div>
    <p v-else-if="error && !data" class="review__error" role="alert">
      {{ error }} <button type="button" class="review__plain" @click="load">再试一次</button>
    </p>
    <template v-else-if="data">
      <section v-if="card" class="card" data-test="pbl-recall">
        <p class="card__from">{{ card.knowledge }} · 来自「{{ card.micro.title }}」</p>
        <AiMarkdown class="card__q" :text="card.question" />
        <template v-if="revealed">
          <AiMarkdown class="card__a" :text="card.answer" data-test="pbl-recall-answer" />
          <p class="review__note">和你想的差多少？下次什么时候再来，由你说了算。</p>
          <div class="card__rate">
            <button
              v-for="r in RATINGS"
              :key="r.value"
              type="button"
              :disabled="rating"
              :data-test="`pbl-rate-${r.value}`"
              @click="rate(r.value)"
            >
              {{ r.label }}
            </button>
          </div>
        </template>
        <template v-else>
          <p class="review__note">先在心里说一遍，再看。</p>
          <button type="button" class="review__main" data-test="pbl-reveal" @click="revealed = true">
            我想好了，看看
          </button>
        </template>
        <p class="review__note">还有 {{ data.cards.length }} 张</p>
      </section>
      <p v-if="error" class="review__error" role="alert">{{ error }}</p>

      <section v-if="data.retries.length">
        <h2>当时没走顺的步骤</h2>
        <article
          v-for="item in data.retries"
          :key="keyOf(item)"
          class="retry"
          :data-test="`pbl-retry-${item.step.id}`"
        >
          <p class="card__from">来自「{{ item.micro.title }}」：{{ item.question }}</p>
          <h3>{{ item.step.title }}</h3>
          <AiMarkdown :text="item.step.prompt_md" />
          <StepInput
            :step="item.step"
            :model-value="attempt(item).answer"
            :wrong="attempt(item).result?.wrong"
            :disabled="attempt(item).result?.passed"
            @update:model-value="attempt(item).answer = $event"
            @submit="submitRetry(item)"
          />
          <p v-if="attempt(item).result?.passed" class="retry__ok" role="status">
            这次走通了。它不会再出现在这里。
          </p>
          <template v-else>
            <p v-if="attempt(item).result?.ask" class="retry__ask" role="status">
              {{ attempt(item).result?.ask }}
            </p>
            <p v-if="attempt(item).error" class="review__error" role="alert">
              {{ attempt(item).error }}
            </p>
            <button
              type="button"
              class="review__main"
              :disabled="attempt(item).busy || attempt(item).answer === null"
              @click="submitRetry(item)"
            >
              {{ attempt(item).busy ? "正在看…" : "检查" }}
            </button>
          </template>
        </article>
      </section>

      <section v-if="finished" class="review__done" data-test="pbl-review-done">
        <p>{{ rated ? `今天回想了 ${rated} 项，都安排好了下一次。` : "现在没有到期的复习。" }}</p>
        <router-link class="review__main" :to="{ name: 'project' }">去挑一个新问题</router-link>
      </section>

      <section v-if="data.upcoming.length">
        <h2>接下来</h2>
        <ul class="upcoming">
          <li v-for="u in data.upcoming" :key="u.knowledge">
            <span>{{ u.knowledge }}</span>
            <small>{{ MASTERY_LABELS[u.state] }}</small>
            <time :datetime="u.due_at">{{ day(u.due_at) }}</time>
          </li>
        </ul>
      </section>
    </template>
  </div>
</template>

<style scoped>
.review {
  height: 100%;
  padding: var(--sp-5) max(var(--sp-4), calc((100% - 720px) / 2))
    calc(var(--sp-7) + env(safe-area-inset-bottom, 0px));
  overflow-y: auto;
  overscroll-behavior: contain;
}
.review__back {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  text-decoration: none;
}
.review h1 {
  margin: var(--sp-2) 0 var(--sp-5);
  font-size: var(--fs-2xl);
}
.review h2 {
  margin: var(--sp-6) 0 var(--sp-3);
  font-size: var(--fs-lg);
}
.review__loading {
  display: grid;
  place-items: center;
  min-height: 200px;
}
.review__note {
  margin: var(--sp-3) 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.review__error {
  color: var(--c-danger);
}
.review__plain {
  min-height: 36px;
  border: 0;
  background: none;
  color: var(--c-project);
  font: inherit;
  cursor: pointer;
}
.review__main {
  display: inline-flex;
  align-items: center;
  min-height: 44px;
  padding: 0 var(--sp-5);
  border: 0;
  border-radius: var(--r-md);
  background: var(--c-project);
  color: var(--c-text-inverse);
  font: inherit;
  font-weight: 650;
  text-decoration: none;
  cursor: pointer;
}
.review__main:disabled {
  opacity: 0.5;
  cursor: default;
}
.card {
  padding: var(--sp-5);
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background-color: var(--c-paper-bg);
  background-image: radial-gradient(circle, var(--c-paper-dot) 1.1px, transparent 1.2px);
  background-size: var(--paper-dot-gap-canvas) var(--paper-dot-gap-canvas);
}
.card__from {
  margin: 0 0 var(--sp-3);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.card__q {
  font-size: var(--fs-lg);
}
.card__a {
  margin-top: var(--sp-4);
  padding: var(--sp-3) var(--sp-4);
  border-left: 3px solid var(--co-answer-edge);
  background: var(--co-answer-bg);
}
.card__rate {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: var(--sp-2);
}
.card__rate button {
  min-height: 48px;
  padding: 0 var(--sp-2);
  border: 1px solid var(--c-project);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  cursor: pointer;
}
.card__rate button:hover:not(:disabled) {
  background: var(--c-project-soft);
}
.retry {
  padding: var(--sp-4) 0;
  border-top: 1px solid var(--c-border);
}
.retry h3 {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-base);
}
.retry .review__main {
  margin-top: var(--sp-3);
}
.retry__ask {
  padding: var(--sp-3);
  border-left: 3px solid var(--co-notice-edge);
  background: var(--co-notice-bg);
}
.retry__ok {
  color: var(--co-answer-title);
}
.upcoming {
  margin: 0;
  padding: 0;
  list-style: none;
}
.upcoming li {
  display: flex;
  align-items: baseline;
  gap: var(--sp-3);
  padding: var(--sp-2) 0;
  border-bottom: 1px solid var(--c-border);
}
.upcoming small,
.upcoming time {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.upcoming time {
  margin-left: auto;
}
</style>
