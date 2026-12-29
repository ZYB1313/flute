<script setup lang="ts">
/**
 * 「刷题」大模式下的两个小模式切换条（V2.0.0 补充需求）。
 *
 * 大题陪写（/app/solve）与改错题（/app/correct）同属一个大模式，
 * 顶栏只保留一个「刷题」入口，模式切换在这里完成 —— 与 AI Agent 里
 * 大工具下选子技能的心智一致。
 *
 * 试用额度条：两小模式各 2 道、终身制。非试用态（quota.trial=false）
 * 不渲染额度条；额度只是表现层，真正的锁在后端 40313。
 *
 * 平板/电脑适配：触控目标 ≥44px，窄屏额度条换行不挤压 tab。
 */
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";

import { useSolveStore } from "@/stores/solve";

const route = useRoute();
const router = useRouter();
const store = useSolveStore();

const MODES = [
  { route: "solve", label: "大题陪写", hint: "按步骤写出推导，每步即时判定" },
  { route: "correct", label: "改错题", hint: "找出被改错的步骤，三步订正" },
] as const;

const activeRoute = computed(() => (route.name === "correct" ? "correct" : "solve"));

function go(name: string): void {
  if (route.name === name) return;
  void router.push({ name });
}

/** 试用态才展示额度；数据没拉到（null）时静默不显示。 */
const showQuota = computed(() => store.quota?.trial === true);

function usedOf(mode: "solve" | "correct"): number {
  const q = store.quota;
  if (!q) return 0;
  return mode === "solve" ? q.practice_used : q.correction_used;
}
</script>

<template>
  <div class="smt" data-test="solve-mode-tabs">
    <div class="smt__tabs" role="tablist" aria-label="刷题小模式">
      <button
        v-for="mode in MODES"
        :key="mode.route"
        type="button"
        role="tab"
        class="smt__tab"
        :class="{ 'smt__tab--active': activeRoute === mode.route }"
        :aria-selected="activeRoute === mode.route"
        :data-test="`solve-tab-${mode.route}`"
        :title="mode.hint"
        @click="go(mode.route)"
      >
        {{ mode.label }}
      </button>
    </div>
    <p v-if="showQuota" class="smt__quota" data-test="solve-quota-bar">
      试用额度：大题陪写 {{ usedOf("solve") }}/{{ store.quota?.limit ?? 2 }} ·
      改错题 {{ usedOf("correct") }}/{{ store.quota?.limit ?? 2 }}
      <span class="smt__quota-note">（各 2 道；激活后按页面定价使用 Credits）</span>
    </p>
  </div>
</template>

<style scoped>
.smt {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.smt__tabs {
  display: inline-flex;
  gap: var(--sp-1);
  padding: 3px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}

.smt__tab {
  min-height: 38px;
  padding: 0 var(--sp-4);
  border: 0;
  border-radius: 999px;
  background: none;
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
  font-weight: 560;
  cursor: pointer;
  transition:
    background 220ms ease,
    color 220ms ease;
}

.smt__tab:hover {
  color: var(--c-text);
}

.smt__tab--active {
  background: var(--c-accent);
  color: #fff;
}

.smt__quota {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.smt__quota-note {
  color: var(--c-text-faint);
}

@media (max-width: 640px) {
  .smt {
    flex-direction: column;
    align-items: stretch;
  }

  .smt__tabs {
    display: flex;
  }

  .smt__tab {
    flex: 1;
    min-height: 44px;
  }
}
</style>
