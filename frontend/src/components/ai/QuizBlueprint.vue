<script setup lang="ts">
/**
 * 题量说明（V2.3.0）：把「为什么是这么多题」讲清楚。
 *
 * 组卷：识别到几个重点 → 本卷几题 → 怎么分区给分，并能展开看每篇贡献了哪些重点。
 * 单章速测：只告诉用户这篇识别到哪些重点，题量仍由用户自己定。
 */
import { computed } from "vue";

import { useQuizStore } from "@/stores/quiz";

const store = useQuizStore();

const isPaper = computed(() => store.mode === "comprehensive");
const plan = computed(() => store.blueprint);
const missing = computed(() => (plan.value?.chapters ?? []).filter((c) => c.missing));
const points = computed(() => (plan.value?.chapters ?? []).flatMap((c) => c.points));
</script>

<template>
  <section class="blueprint" data-test="quiz-blueprint" aria-live="polite">
    <template v-if="isPaper">
      <p v-if="store.chapters.length < 2" class="blueprint__lead">
        题数由所选笔记的重点知识点决定。先选至少 2 篇，这里会告诉你本卷有几题。
      </p>
      <p v-else-if="store.blueprintLoading" class="blueprint__lead">正在数重点知识点…</p>
      <p v-else-if="store.blueprintError" class="blueprint__lead">
        {{ store.blueprintError }}。可以直接开始，题数会在出题时确定。
      </p>
      <template v-else-if="plan">
        <p v-if="missing.length" class="blueprint__warn" role="alert">
          {{ missing.map((c) => `《${c.title}》`).join("") }}没有可用的正文，请取消勾选后再开始。
        </p>
        <template v-else>
          <p class="blueprint__lead">
            选了 {{ store.chapters.length }} 篇，识别到 {{ plan.found }} 个重点知识点，
            <strong data-test="quiz-paper-count">本卷 {{ plan.count }} 题，满分 100</strong>
          </p>
          <ul class="blueprint__sections">
            <li v-for="s in plan.sections" :key="s.level">
              {{ s.label }} {{ s.count }} 题 · {{ s.score }} 分
            </li>
          </ul>
          <p class="blueprint__rule">{{ plan.rule }}</p>
          <details class="blueprint__more">
            <summary>查看每篇考哪些重点</summary>
            <dl>
              <template v-for="c in plan.chapters" :key="c.title">
                <dt>{{ c.title }}（{{ c.questions }} 题）</dt>
                <dd>{{ c.points.join("、") || "没有单独标出的重点，按全篇内容命题" }}</dd>
              </template>
            </dl>
          </details>
        </template>
      </template>
    </template>
    <p v-else-if="plan && points.length" class="blueprint__lead">
      这篇识别到 {{ plan.found }} 个重点：{{ points.slice(0, 6).join("、")
      }}{{ points.length > 6 ? " 等" : "" }}。题目会换角度考，不出重复题。
    </p>
    <p v-else class="blueprint__lead">题目以应用为主，同一轮不出重复题。</p>
  </section>
</template>

<style scoped>
.blueprint {
  padding: var(--sp-3);
  border-left: 3px solid var(--co-hint-edge);
  border-radius: var(--r-sm);
  background: var(--co-hint-bg);
  font-size: var(--fs-sm);
  line-height: 1.7;
}
.blueprint p {
  margin: 0;
}
.blueprint__lead strong {
  color: var(--co-hint-title);
}
.blueprint__sections {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-4);
  margin: var(--sp-2) 0;
  padding: 0;
  list-style: none;
}
.blueprint__rule {
  color: var(--c-text-muted);
}
.blueprint__warn {
  color: var(--c-danger);
}
.blueprint__more {
  margin-top: var(--sp-2);
}
.blueprint__more summary {
  min-height: 32px;
  color: var(--c-accent);
  cursor: pointer;
}
.blueprint__more dl {
  max-height: 200px;
  margin: 0;
  overflow-y: auto;
}
.blueprint__more dt {
  margin-top: var(--sp-2);
  font-weight: 600;
}
.blueprint__more dd {
  margin: 0;
  color: var(--c-text-muted);
}
</style>
