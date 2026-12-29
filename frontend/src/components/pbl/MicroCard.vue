<script setup lang="ts">
/** 微项目卡片：问题放在最前面——学生是来找问题的，不是来找标题的。 */
import { computed } from "vue";

import { MASTERY_LABELS, type MicroCard } from "@/api/pbl";

const props = defineProps<{ card: MicroCard }>();

const state = computed(() => {
  if (props.card.progress === "active") {
    return props.card.act <= 2 ? "进行中 · 理思路" : "进行中 · 落子";
  }
  if (props.card.progress === "done") {
    return props.card.mastery ? `做过 · ${MASTERY_LABELS[props.card.mastery]}` : "做过";
  }
  return "";
});
</script>

<template>
  <router-link
    class="micro-card"
    :class="`micro-card--${card.progress}`"
    :to="{ name: 'pbl-micro', params: { code: card.code } }"
    :data-test="`pbl-card-${card.code}`"
  >
    <span v-if="state" class="micro-card__state">{{ state }}</span>
    <strong class="micro-card__question">{{ card.question }}</strong>
    <span v-if="card.reason" class="micro-card__hook">{{ card.reason }}</span>
    <span class="micro-card__knowledge">
      <span v-for="k in card.knowledge" :key="k">{{ k }}</span>
    </span>
    <span class="micro-card__meta">
      <span>{{ card.title }}</span>
      <span>{{ card.difficulty_label }}</span>
      <span>约 {{ card.minutes }} 分钟</span>
    </span>
  </router-link>
</template>

<style scoped>
.micro-card {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  text-decoration: none;
  transition:
    border-color var(--t-fast),
    box-shadow 260ms var(--ease-out-soft),
    translate 260ms var(--ease-out-soft);
  box-shadow: var(--nm-raised);
}
.micro-card:hover {
  border-color: var(--c-project);
  box-shadow:
    0 10px 28px -14px color-mix(in srgb, var(--c-project) 55%, transparent),
    var(--shadow-2);
  translate: 0 -3px;
}
.micro-card:active {
  translate: 0 -1px;
}
@media (prefers-reduced-motion: reduce) {
  .micro-card:hover,
  .micro-card:active {
    translate: none;
  }
}
.micro-card:focus-visible {
  outline: 2px solid var(--c-project);
  outline-offset: 2px;
}
.micro-card--active {
  border-color: var(--c-project);
}
.micro-card__state {
  color: var(--c-project);
  font-size: var(--fs-xs);
  font-weight: 650;
}
.micro-card__question {
  font-size: var(--fs-lg);
  line-height: 1.5;
  text-wrap: pretty;
}
.micro-card__hook {
  flex: 1;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.7;
}
.micro-card__knowledge {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-2);
}
.micro-card__knowledge > span {
  padding: 1px var(--sp-2);
  border-radius: var(--r-sm);
  background: var(--c-project-soft);
  color: var(--c-project);
  font-size: var(--fs-xs);
}
.micro-card__meta {
  display: flex;
  flex-wrap: wrap;
  gap: 0 var(--sp-3);
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
}
@media (prefers-reduced-motion: reduce) {
  .micro-card {
    transition: none;
  }
}
</style>
