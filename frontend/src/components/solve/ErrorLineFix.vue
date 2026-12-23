<script setup lang="ts">
/**
 * V3.5.0 改错题的「当场改」面板：选对出错的那一行后，该行原地放大，点哪改哪。
 *
 * 点选编辑是主路径；整行输入收在折叠里，公式无法拆解（纯文字步骤等）时自动展开。
 * 判定仍由后端完成，这里不知道、也不展示参考答案。
 */
import { NButton } from "naive-ui";
import { computed, ref } from "vue";

import type { SolveErrorStage, SolveVerdict } from "@/api/solve";
import LatexStepEditor from "@/components/solve/LatexStepEditor.vue";
import TapFormulaEditor from "@/components/solve/TapFormulaEditor.vue";
import { parseFormulaTree } from "@/composables/formulaTree";
import type { ErrorItemProgress } from "@/stores/solve";

const props = defineProps<{
  entry: ErrorItemProgress;
  stage: SolveErrorStage;
  /** 出错的原式；不知道是哪一行时为空（旧后端恢复进度）。 */
  original: string;
}>();
const emit = defineEmits<{ change: [latex: string]; submit: []; assist: [] }>();

const VERDICT_LABEL: Record<SolveVerdict, string> = {
  correct: "正确",
  incorrect: "错误",
  uncertain: "待确认",
  skipped: "已跳过",
};

const done = computed(() => props.stage === "corrected");
const locked = computed(() => done.value || props.entry.correcting);
/** 看过错因解释后才开放 AI 填写（与服务端守卫一致）。 */
const canAssist = computed(
  () => props.stage === "explained" || props.entry.explanation !== "",
);
const unchanged = computed(() => {
  const now = props.entry.correctedLatex.trim();
  return now === "" || now === props.original.trim();
});
const tappable = computed(() => parseFormulaTree(props.entry.correctedLatex) !== null);
const typing = ref(false);
</script>

<template>
  <div class="line-fix" :class="{ 'line-fix--done': done }" data-test="correct-line-fix">
    <TapFormulaEditor
      :model-value="entry.correctedLatex"
      :disabled="locked"
      @update:model-value="emit('change', $event)"
    />
    <details
      v-if="!done"
      class="line-fix__typing"
      :open="typing || !tappable"
      @toggle="typing = ($event.target as HTMLDetailsElement).open"
    >
      <summary>整行重写</summary>
      <LatexStepEditor
        :model-value="entry.correctedLatex"
        :disabled="locked"
        placeholder="写出这一步正确的式子，也可以直接用中文说…"
        compact
        @update:model-value="emit('change', $event)"
      />
    </details>
    <div class="line-fix__actions">
      <NButton
        v-if="!done"
        size="small"
        type="primary"
        :disabled="locked || unchanged"
        data-test="correct-submit"
        @click="emit('submit')"
      >
        {{ entry.correcting ? "验证中…" : "提交订正" }}
      </NButton>
      <NButton
        v-if="canAssist && !done"
        size="small"
        secondary
        :disabled="entry.assisting || locked"
        data-test="correct-assist"
        @click="emit('assist')"
      >
        {{ entry.assisting ? "填写中…" : "AI 填写" }}
      </NButton>
      <span
        v-if="entry.correctedVerdict"
        class="line-fix__verdict"
        :class="`line-fix__verdict--${entry.correctedVerdict}`"
        data-test="correct-verdict"
      >
        {{ VERDICT_LABEL[entry.correctedVerdict] }}
      </span>
    </div>
    <p v-if="entry.correctedVerdict === 'uncertain'" class="line-fix__note">
      这一步暂时判不了，不扣分。可以换个等价写法再试。
    </p>
    <p v-if="entry.correctedVerdict === 'incorrect'" class="line-fix__note">
      还不对，再想想这一步的依据；也可以看看下面的错因解释。
    </p>
  </div>
</template>

<style scoped>
.line-fix {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.line-fix__typing summary {
  min-height: 32px;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  cursor: pointer;
}

.line-fix__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.line-fix__verdict {
  padding: 2px 10px;
  border-radius: 999px;
  background: var(--co-neutral-bg);
  color: var(--co-neutral-title);
  font-size: var(--fs-xs);
  font-weight: 650;
}

.line-fix__verdict--correct {
  background: var(--co-answer-bg);
  color: var(--co-answer-title);
}

/* 指出错误是教学行为不是告警：用琥珀注意档，红色只留给系统故障。 */
.line-fix__verdict--incorrect {
  background: var(--co-notice-bg);
  color: var(--co-notice-title);
}

.line-fix__note {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}
</style>
