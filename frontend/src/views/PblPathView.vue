<script setup lang="ts">
/**
 * 学习路径：几个问题连着做，把一组知识用熟。
 *
 * 走完以后有一份免费的知识清单（掌握程度 + 回到书里哪一章）；想要更细的文字反馈，
 * 可以用 Credits 换一份结项评审。闭环本身永远不收费。
 */
import { NSpin } from "naive-ui";
import { ref, watch } from "vue";

import { fetchPath, MASTERY_LABELS, requestPathReview, type PathDetail } from "@/api/pbl";
import { toApiError } from "@/api/client";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import MicroCard from "@/components/pbl/MicroCard.vue";

const props = defineProps<{ code: string }>();

const path = ref<PathDetail | null>(null);
const loading = ref(true);
const error = ref("");
const confirming = ref(false);
const reviewing = ref(false);
const reviewError = ref("");

async function load(): Promise<void> {
  loading.value = true;
  error.value = "";
  path.value = null;
  try {
    path.value = await fetchPath(props.code);
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

async function review(): Promise<void> {
  if (!path.value || reviewing.value) return;
  if (!confirming.value) {
    confirming.value = true;
    return;
  }
  reviewing.value = true;
  reviewError.value = "";
  try {
    const written = await requestPathReview(props.code);
    path.value.reviews.unshift(written);
    path.value.review_left = Math.max(0, path.value.review_left - 1);
  } catch (err) {
    reviewError.value = toApiError(err).message;
  } finally {
    reviewing.value = false;
    confirming.value = false;
  }
}

watch(() => props.code, load, { immediate: true });
</script>

<template>
  <div class="path">
    <router-link class="path__back" :to="{ name: 'project' }">← 问题库</router-link>
    <div v-if="loading" class="path__loading"><NSpin /></div>
    <p v-else-if="error" class="path__error" role="alert">{{ error }}</p>
    <template v-else-if="path">
      <h1>{{ path.title }}</h1>
      <p class="path__intro">{{ path.intro }}</p>
      <p class="path__meta">
        {{ path.total }} 个问题，约 {{ path.minutes }} 分钟，已完成 {{ path.done }} 个
      </p>

      <ol class="path__items">
        <li v-for="c in path.items" :key="c.code" :class="{ 'is-done': c.progress === 'done' }">
          <MicroCard :card="c" />
        </li>
      </ol>

      <section data-test="pbl-checklist">
        <h2>{{ path.completed ? "你把这些知识用过一遍了" : "走完会用到这些知识" }}</h2>
        <ul class="path__knowledge">
          <li v-for="k in path.checklist" :key="k.knowledge">
            <strong>{{ k.knowledge }}</strong>
            <span v-if="k.state" :class="`state state--${k.state}`">{{ MASTERY_LABELS[k.state] }}</span>
            <span v-else class="state">还没遇到</span>
            <span v-if="k.chapters.length" class="path__links">
              <router-link
                v-for="c in k.chapters"
                :key="c.node_id"
                :to="{ name: 'doc', params: { slug: c.slug, nodeId: c.node_id } }"
              >
                《{{ c.space }}》{{ c.title }}
              </router-link>
            </span>
          </li>
        </ul>
      </section>

      <section v-if="path.completed" class="path__review">
        <h2>结项评审</h2>
        <p>
          读完你在这几个问题里写下的预判、交付和反复试过的步骤，写一份具体的反馈：哪里想得清楚，
          哪里还含糊，接下来练什么。
        </p>
        <template v-if="path.review_left > 0">
          <button
            type="button"
            class="path__main"
            :disabled="reviewing"
            data-test="pbl-path-review"
            @click="review"
          >
            {{
              reviewing
                ? "正在写，大约一分钟…"
                : confirming
                  ? `确认花费 ${path.review_price} Credits`
                  : `写一份评审（${path.review_price} Credits）`
            }}
          </button>
          <button v-if="confirming && !reviewing" type="button" class="path__plain" @click="confirming = false">
            先不写
          </button>
          <p class="path__meta">没写成会自动退回 Credits。还可以写 {{ path.review_left }} 次。</p>
        </template>
        <p v-else class="path__meta">这条路径的评审次数用完了。</p>
        <p v-if="reviewError" class="path__error" role="alert">{{ reviewError }}</p>
        <article v-for="r in path.reviews" :key="r.seq" class="path__written">
          <AiMarkdown :text="r.content_md" />
        </article>
      </section>
    </template>
  </div>
</template>

<style scoped>
.path {
  height: 100%;
  padding: var(--sp-5) max(var(--sp-4), calc((100% - 860px) / 2))
    calc(var(--sp-7) + env(safe-area-inset-bottom, 0px));
  overflow-y: auto;
  overscroll-behavior: contain;
}
.path__back {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  text-decoration: none;
}
.path__loading {
  display: grid;
  place-items: center;
  min-height: 200px;
}
.path h1 {
  margin: var(--sp-2) 0;
  font-size: var(--fs-2xl);
}
.path h2 {
  margin: var(--sp-6) 0 var(--sp-3);
  font-size: var(--fs-lg);
}
.path__intro {
  max-width: 40em;
  margin: 0;
  line-height: var(--lh-prose);
}
.path__meta {
  margin: var(--sp-2) 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.path__items {
  margin: var(--sp-5) 0 0;
  padding: 0;
  list-style: none;
  counter-reset: item;
}
.path__items li {
  position: relative;
  padding: 0 0 var(--sp-4) 48px;
  counter-increment: item;
}
.path__items li::before {
  content: counter(item);
  position: absolute;
  top: var(--sp-4);
  left: 0;
  z-index: 1;
  width: 30px;
  height: 30px;
  border: 2px solid var(--c-project);
  border-radius: 50%;
  background: var(--c-bg);
  color: var(--c-project);
  font-weight: 650;
  line-height: 26px;
  text-align: center;
}
.path__items .is-done::before {
  background: var(--c-project);
  color: var(--c-text-inverse);
}
.path__items li:not(:last-child)::after {
  content: "";
  position: absolute;
  top: 46px;
  bottom: calc(-1 * var(--sp-4));
  left: 14px;
  border-left: 2px solid var(--c-border-strong);
}
.path__knowledge {
  margin: 0;
  padding: 0;
  list-style: none;
}
.path__knowledge li {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--sp-1) var(--sp-3);
  padding: var(--sp-3) 0;
  border-bottom: 1px solid var(--c-border);
}
.path__links {
  display: flex;
  flex-basis: 100%;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-3);
  font-size: var(--fs-sm);
}
.state {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.state--green {
  color: var(--co-answer-title);
}
.state--yellow {
  color: var(--co-notice-title);
}
.state--red {
  color: var(--co-danger-title);
}
.path__review p {
  max-width: 40em;
  line-height: 1.75;
}
.path__main {
  min-height: 44px;
  padding: 0 var(--sp-5);
  border: 0;
  border-radius: var(--r-md);
  background: var(--c-project);
  color: var(--c-text-inverse);
  font: inherit;
  font-weight: 650;
  cursor: pointer;
}
.path__main:disabled {
  opacity: 0.6;
  cursor: default;
}
.path__plain {
  min-height: 44px;
  padding: 0 var(--sp-4);
  border: 0;
  background: none;
  color: var(--c-text-muted);
  font: inherit;
  cursor: pointer;
}
.path__written {
  margin-top: var(--sp-4);
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}
.path__error {
  color: var(--c-danger);
}
</style>
