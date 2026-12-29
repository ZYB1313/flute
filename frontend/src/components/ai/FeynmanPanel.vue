<script setup lang="ts">
/**
 * 费曼面板（v3.3.0）：设置 → 一轮学习 → 小结。
 *
 * 题数不让用户填：选了学什么，就按里面的知识点数出题，开始前先告诉他会问几道。
 */
import { NButton, NPopconfirm, NSelect } from "naive-ui";
import { computed } from "vue";

import {
  GUIDE_HINTS,
  GUIDE_LABELS,
  LEVEL_LABELS,
  PERSONA_HINTS,
  PERSONA_LABELS,
  type FeynmanGuide,
  type FeynmanLevel,
  type FeynmanPersona,
} from "@/api/feynman";
import FeynmanTalk from "@/components/ai/FeynmanTalk.vue";
import FeynmanTree from "@/components/ai/FeynmanTree.vue";
import { useFeynmanStore } from "@/stores/feynman";
import { useReaderStore } from "@/stores/reader";
import { bodyChapters } from "@/utils/metaPage";

const MAX_CHAPTERS = 20;

const store = useFeynmanStore();
const reader = useReaderStore();

/** 只列真实存在的正文笔记：习题页和看板页不能拿来讲。 */
const chapterOptions = computed(() =>
  bodyChapters(reader.flatNodes).map((title) => ({
    value: title,
    label: title,
    disabled: store.chapters.length >= MAX_CHAPTERS && !store.chapters.includes(title),
  })),
);

function optionsOf<T extends string>(labels: Record<T, string>): { value: T; label: string }[] {
  return (Object.keys(labels) as T[]).map((value) => ({ value, label: labels[value] }));
}
const levelOptions = optionsOf<FeynmanLevel>(LEVEL_LABELS);
const personaOptions = optionsOf<FeynmanPersona>(PERSONA_LABELS);
const guideOptions = optionsOf<FeynmanGuide>(GUIDE_LABELS);

/** 本轮会考到的全部知识点。 */
const planned = computed(() => store.plan?.slots.flatMap((s) => s.points) ?? []);
const session = computed(() => store.session);
/** 小结：主线走完（或提前结束）且没有在看某个节点。 */
const showSummary = computed(
  () => session.value !== null && store.currentMain === null && store.focusId === null && !store.inFlight,
);

function resumeUnfinished(): void {
  if (store.unfinished && store.spaceSlug) {
    void store.openSession(store.spaceSlug, store.unfinished.id).then(() => store.focusOn(null));
  }
}
</script>

<template>
  <section class="feynman" aria-label="费曼讲解">
    <div v-if="store.status === 'setup'" class="feynman__setup">
      <p class="feynman__lead">你来讲，我来问。讲不清的地方会在对话树上长出分叉，之后可以逐个弄懂。</p>

      <button
        v-if="store.unfinished"
        type="button"
        class="feynman__resume"
        data-test="feynman-resume"
        @click="resumeUnfinished"
      >
        <span>接着学：{{ store.unfinished.title }}</span>
        <span class="feynman__muted">
          已答 {{ store.unfinished.answered }}/{{ store.unfinished.total }} 题
        </span>
      </button>

      <label class="feynman__field">
        <span class="feynman__label">学习内容</span>
        <NSelect
          class="feynman__chapter"
          multiple
          filterable
          :value="store.chapters"
          :options="chapterOptions"
          max-tag-count="responsive"
          placeholder="选一篇或多篇笔记，系统会找出其中的知识点"
          @update:value="(v: string[]) => store.setChapters(v)"
        >
          <template #empty>这本书还没有可以讲的正文笔记</template>
        </NSelect>
      </label>

      <div v-if="store.chapters.length > 0" class="feynman__plan" data-test="feynman-plan">
        <p v-if="store.planning" class="feynman__muted">正在找知识点…</p>
        <template v-else-if="store.plan">
          <p class="feynman__plan-count">
            {{ store.plan.point_count }} 个知识点，共 {{ store.plan.question_count }} 道题
          </p>
          <p class="feynman__muted">{{ planned.join("、") }}</p>
          <p v-if="store.plan.skipped.length > 0" class="feynman__warn" data-test="feynman-skipped">
            内容较多，这一轮考不到：{{ store.plan.skipped.join("、") }}。建议少选几篇，分几轮学。
          </p>
        </template>
      </div>

      <div class="feynman__field">
        <span class="feynman__label">AI 性格</span>
        <div class="feynman__choices" role="radiogroup" aria-label="AI 性格">
          <button
            v-for="option in personaOptions"
            :key="option.value"
            type="button"
            role="radio"
            class="feynman__choice"
            :aria-checked="store.persona === option.value"
            :data-test="`persona-${option.value}`"
            @click="store.persona = option.value"
          >
            {{ option.label }}
          </button>
        </div>
        <span class="feynman__muted">{{ PERSONA_HINTS[store.persona] }}</span>
      </div>
      <div class="feynman__field">
        <span class="feynman__label">学习模式</span>
        <div class="feynman__choices" role="radiogroup" aria-label="学习模式">
          <button
            v-for="option in guideOptions"
            :key="option.value"
            type="button"
            role="radio"
            class="feynman__choice"
            :aria-checked="store.guide === option.value"
            :data-test="`guide-${option.value}`"
            @click="store.guide = option.value"
          >
            {{ option.label }}
          </button>
        </div>
        <span class="feynman__muted">{{ GUIDE_HINTS[store.guide] }}</span>
      </div>
      <label class="feynman__field">
        <span class="feynman__label">熟练度</span>
        <NSelect v-model:value="store.level" class="feynman__level" :options="levelOptions" />
      </label>

      <p v-if="store.error" class="feynman__error" role="alert" data-test="feynman-setup-error">
        {{ store.error }}
      </p>
      <NButton
        class="feynman__start"
        type="primary"
        :loading="store.inFlight"
        :disabled="!store.plan || store.plan.question_count === 0"
        @click="store.start()"
      >
        开始
      </NButton>
    </div>

    <template v-else-if="session">
      <header class="feynman__head">
        <span class="feynman__progress" data-test="feynman-progress">{{ store.progressLabel }}</span>
        <span v-if="store.openBranches.length > 0" class="feynman__muted">
          {{ store.openBranches.length }} 条分叉待弄懂
        </span>
        <span class="feynman__head-actions">
          <NPopconfirm
            v-if="session.status === 'active'"
            positive-text="结束"
            negative-text="再想想"
            @positive-click="store.stopRound()"
          >
            <template #trigger>
              <NButton size="tiny" quaternary data-test="stop-round">结束本轮</NButton>
            </template>
            没答的题不再继续。已答的内容和分叉都会保留。
          </NPopconfirm>
          <NButton
            v-else
            size="tiny"
            quaternary
            data-test="new-round"
            @click="store.open(store.spaceSlug ?? '')"
          >
            再学一轮
          </NButton>
        </span>
      </header>

      <FeynmanTalk class="feynman__talk">
        <section v-if="showSummary" class="feynman__summary" data-test="feynman-summary">
          <h3 class="feynman__summary-title">
            {{ session.status === "stopped" ? "本轮提前结束" : "本轮完成" }}：{{ session.total }}
            个知识点里，{{ session.mastered }} 个讲清楚了
          </h3>
          <p class="feynman__muted">
            {{
              store.openBranches.length > 0
                ? "点开分叉继续追问，弄懂一个，树上就亮一个。"
                : "没有留下待弄懂的分叉。也可以点任意节点，从那里继续问。"
            }}
          </p>
          <FeynmanTree
            :nodes="store.nodes"
            :active-id="store.focusId"
            @select="(id) => store.focusOn(id)"
          />
        </section>
      </FeynmanTalk>
    </template>
  </section>
</template>

<style scoped>
.feynman {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: var(--c-bg);
  border-left: 1px solid var(--c-border);
}

/* 设置区自身内滚；外层 pane 是 overflow:hidden，不滚就点不到「开始」。 */
.feynman__setup {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  padding: var(--sp-4);
}
.feynman__lead {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.7;
}
.feynman__resume {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  min-height: 44px;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-accent);
  border-radius: var(--r-lg);
  background: var(--c-accent-soft);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  text-align: left;
  cursor: pointer;
}
.feynman__field {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}
.feynman__choices {
  display: flex;
  gap: var(--sp-2);
}
.feynman__choice {
  flex: 1;
  min-height: 44px;
  padding: 0 var(--sp-2);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
  box-shadow: var(--nm-raised);
}
.feynman__choice[aria-checked="true"] {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-weight: 600;
}
.feynman__label {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.feynman__muted {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.7;
}
.feynman__plan {
  padding: var(--sp-3);
  border-radius: var(--r-lg);
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}
.feynman__plan-count {
  margin: 0 0 var(--sp-1);
  font-weight: 600;
}
.feynman__warn {
  margin: var(--sp-2) 0 0;
  color: var(--co-notice-title);
  font-size: var(--fs-xs);
  line-height: 1.7;
}
.feynman__error {
  margin: 0;
  color: var(--c-danger);
  font-size: var(--fs-sm);
}
/* 开始按钮吸底：滚到哪里都点得到。 */
.feynman__start {
  position: sticky;
  bottom: 0;
  z-index: 1;
}

.feynman__head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-2) var(--sp-4);
  border-bottom: 1px solid var(--c-border);
}
.feynman__progress {
  font-size: var(--fs-sm);
  font-weight: 600;
}
.feynman__head-actions {
  margin-left: auto;
}
.feynman__talk {
  flex: 1;
}
.feynman__summary-title {
  margin: 0 0 var(--sp-1);
  font-size: var(--fs-base);
}
.feynman__summary {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
</style>
