<script setup lang="ts">
/**
 * 一步的「看答案」：首次必须二次确认，查看后由服务端持久化。
 * 查看答案不会提交作答，也不会推进步骤状态。
 */
import { ref, watch } from "vue";

import { revealStepAnswer, type OpenStep, type Run } from "@/api/pbl";
import { toApiError } from "@/api/client";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";

const props = defineProps<{
  runId: string;
  step: OpenStep;
  price: number;
}>();
const emit = defineEmits<{
  revealed: [session: Run, stepId: string];
  error: [message: string];
}>();

const confirming = ref(false);
const showing = ref(false);
const revealing = ref(false);
const error = ref("");

watch(
  () => props.step.id,
  () => {
    confirming.value = false;
    showing.value = false;
    revealing.value = false;
    error.value = "";
  },
);

function ask(): void {
  error.value = "";
  if (props.step.answer_viewed) {
    showing.value = !showing.value;
    return;
  }
  confirming.value = true;
}

function cancel(): void {
  confirming.value = false;
  error.value = "";
}

async function confirm(): Promise<void> {
  if (revealing.value) return;
  revealing.value = true;
  error.value = "";
  try {
    const result = await revealStepAnswer(props.runId, props.step.id);
    showing.value = true;
    confirming.value = false;
    emit("revealed", result.session, props.step.id);
  } catch (err) {
    error.value = toApiError(err).message;
    emit("error", error.value);
  } finally {
    revealing.value = false;
  }
}
</script>

<template>
  <div class="step-answer">
    <div class="step-answer__row">
      <button
        type="button"
        class="step-answer__toggle"
        :aria-expanded="showing"
        :data-test="`pbl-answer-${step.id}`"
        @click="ask"
      >
        {{ step.answer_viewed ? (showing ? "收起答案" : "查看答案") : "看答案" }}
      </button>
      <span class="step-answer__hint">先自己想一想；查看答案不会替你通过这一步。</span>
    </div>

    <div
      v-if="confirming"
      class="step-answer__confirm"
      role="alertdialog"
      aria-label="确认查看答案"
      :data-test="`pbl-answer-confirm-${step.id}`"
    >
      <p><strong>确认查看这一步的答案？</strong></p>
      <p class="step-answer__hint">
        {{
          price > 0
            ? `本次将消耗 ${price} Credits；同一轮同一步重看不重复扣费。`
            : "这一步查看答案免费。"
        }}
        查看后不会自动通过，也不会替你提交作答。
      </p>
      <p v-if="error" class="step-answer__error" role="alert">{{ error }}</p>
      <div class="step-answer__actions">
        <button
          type="button"
          class="step-answer__cancel"
          :data-test="`pbl-answer-cancel-${step.id}`"
          @click="cancel"
        >
          先不看，再试试
        </button>
        <button
          type="button"
          class="step-answer__confirm-btn"
          :disabled="revealing"
          :data-test="`pbl-answer-confirm-btn-${step.id}`"
          @click="confirm"
        >
          {{
            revealing
              ? "正在打开…"
              : price > 0
                ? `确认查看（${price} Credits）`
                : "确认查看"
          }}
        </button>
      </div>
    </div>

    <AiMarkdown
      v-if="step.answer_viewed && showing"
      class="step-answer__content"
      :text="step.answer_md || ''"
      :data-test="`pbl-answer-md-${step.id}`"
    />
  </div>
</template>

<style scoped>
.step-answer {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  width: 100%;
}
.step-answer__row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
}
.step-answer__toggle,
.step-answer__cancel,
.step-answer__confirm-btn {
  min-height: 40px;
  padding: 0 var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
  box-shadow: var(--nm-raised-sm);
}

.step-answer__toggle:active:not(:disabled),
.step-answer__cancel:active:not(:disabled),
.step-answer__confirm-btn:active:not(:disabled) {
  box-shadow: var(--nm-inset-sm);
}
.step-answer__toggle:hover,
.step-answer__cancel:hover {
  border-color: var(--c-project);
  color: var(--c-project);
}
.step-answer__confirm-btn {
  border-color: var(--c-project);
  background: var(--c-project);
  color: var(--c-text-inverse);
  font-weight: 600;
}
.step-answer__confirm-btn:disabled {
  opacity: 0.55;
  cursor: default;
}
.step-answer__hint {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.6;
}
.step-answer__confirm {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--co-notice-edge);
  border-radius: var(--r-md);
  background: var(--co-notice-bg);
}
.step-answer__confirm p {
  margin: 0;
}
.step-answer__error {
  color: var(--c-danger);
  font-size: var(--fs-sm);
}
.step-answer__actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}
.step-answer__content {
  width: 100%;
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-left: 3px solid var(--c-project);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  line-height: var(--lh-prose);
  box-shadow: var(--nm-raised);
}
@media (pointer: coarse) {
  .step-answer__toggle,
  .step-answer__cancel,
  .step-answer__confirm-btn {
    min-height: 44px;
  }
}
</style>
