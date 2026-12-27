<script setup lang="ts">
/**
 * 按学生视图预览每一步（v4.0.0）。题面由服务器投影生成（与学生端一致），这里用学生端同一套
 * 输入组件渲染，可以直接点、拖、填；每步附参考答案。微项目编辑器与 AI 课程工作室共用。
 */
import { onMounted, ref } from "vue";

import type { StepAnswer } from "@/api/pbl";
import { previewPblSteps, type PblMicroPack, type PblStepPreview } from "@/api/adminPbl";
import { toApiError } from "@/api/client";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import StepInput from "@/components/pbl/StepInput.vue";

const props = defineProps<{
  /** 取当前要预览的内容包（编辑器传 buildPack；工作室传当前修订）。 */
  build?: () => PblMicroPack;
  /** 已经拿到的预览结果（工作室直接传入时不再请求）。 */
  preset?: PblStepPreview | null;
  /** 一出现就自动生成预览（工作室每换一版都会重新挂载）。 */
  auto?: boolean;
}>();

const KIND: Record<string, string> = {
  choice: "选择", numeric: "数值", formula: "公式", table: "表格", plot: "图上标点", text: "一句话",
  sim: "互动实验", explain: "分镜讲解", calc_verify: "先算再验", diagnose: "故障诊断",
  predict: "先猜再验", formula_sim: "写公式", fit: "拟合数据",
};

const result = ref<PblStepPreview | null>(props.preset ?? null);
const loading = ref(false);
const error = ref("");
const answers = ref<Record<string, StepAnswer>>({});

async function refresh(): Promise<void> {
  if (!props.build || loading.value) return;
  loading.value = true;
  error.value = "";
  try {
    result.value = await previewPblSteps(props.build());
    answers.value = {};
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

defineExpose({ refresh });
onMounted(() => {
  if (props.auto) void refresh();
});
</script>

<template>
  <div class="pblx-stepprev" data-test="pbl-step-preview">
    <div v-if="build" class="pblx-actions">
      <button type="button" class="pblx-btn" :disabled="loading" data-test="pbl-step-preview-run" @click="refresh">
        {{ loading ? "正在生成…" : result ? "刷新预览" : "按学生视图预览全部步骤" }}
      </button>
      <span class="pblx-muted">题面由服务器按学生端同一套规则生成；判题以「校验」为准。</span>
    </div>
    <p v-if="error" class="pblx-notice pblx-notice--error" role="alert">{{ error }}</p>
    <template v-if="result">
      <ul v-if="result.errors.length" class="pblx-notice pblx-notice--error" data-test="pbl-step-preview-errors">
        <li v-for="e in result.errors" :key="e">{{ e }}</li>
      </ul>
      <article
        v-for="(s, k) in result.steps"
        :key="s.face.id"
        class="pblx-stepprev__item"
        :data-test="`pbl-step-preview-${s.face.id}`"
      >
        <header class="pblx-stepprev__head">
          <strong>{{ k + 1 }}. {{ s.face.title }}</strong>
          <span class="pblx-badge">{{ KIND[s.face.kind] ?? s.face.kind }}</span>
          <span v-if="s.face.optional" class="pblx-badge pblx-badge--project">挑战</span>
        </header>
        <AiMarkdown :text="s.face.prompt_md" />
        <StepInput
          :step="s.face"
          :model-value="answers[s.face.id] ?? null"
          @update:model-value="answers = { ...answers, [s.face.id]: $event }"
        />
        <details>
          <summary>参考答案</summary>
          <AiMarkdown :text="s.answer_md" />
        </details>
      </article>
    </template>
  </div>
</template>

<style scoped>
.pblx-stepprev {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.pblx-stepprev__item {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px dashed var(--c-border);
}
.pblx-stepprev__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
</style>
