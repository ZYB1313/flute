<script setup lang="ts">
/**
 * AI 问答面板：把 ai store 的状态机映射成 DOM（K1/K2 的落地组件）。
 *
 * 这个组件**不含业务逻辑**——状态转移、静默重试、草稿持久化全在 store 里
 * （ai-store.spec.ts 已钉住）。组件只负责三件事，每件都是「接线」：
 *
 * 1. 把 `store.messages` 渲染成气泡，streaming 时末尾挂一个打字光标（K2）。
 * 2. 把 `store.status` 映射到 UI：queued 显示位次（或「正在排队」）、streaming/queued
 *    显示取消按钮、error 显示人话错误 + 「点击重试」。
 * 3. 输入框双向绑定 `store.input`（草稿因此自动持久化，K1）；发送中禁用，防止边出
 *    字边改。
 *
 * 为什么「点击重试」调的是 `store.send()` 而不是重新走一遍错误处理
 * ----------------------------------------------------------
 * store 在失败时会把用户输入**恢复**回 `input`（门禁 6 的「输入不丢」）。所以重试
 * 只要再 `send()` 一次即可——它读的还是那份没丢的输入。组件不需要自己记住「刚才
 * 问的是什么」，那样等于把状态复制到第二个地方，两处迟早会不一致。
 *
 * 排队位次的两种显示（A5：禁止编造数字）
 * ----------------------------------
 * `queuePosition` 为数字时显示「前面约 N 个请求」；为 null 时只显示「正在排队」。
 * 绝不把 null 兜底成 0 或 1——那会让用户以为排在最前面，而 A5 明令算不出就不编。
 */
import { computed, ref } from "vue";
import { NButton, NInput } from "naive-ui";

import AnswerSources from "@/components/ai/AnswerSources.vue";
import NoteIcon from "@/components/notes/NoteIcon.vue";
import NoteInsertPicker from "@/components/notes/NoteInsertPicker.vue";
import SaveToNote from "@/components/notes/SaveToNote.vue";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import AiChartLauncher from "@/components/ai/charts/AiChartLauncher.vue";
import { AI_INPUT_MAX_CHARS, useAiStore } from "@/stores/ai";

const store = useAiStore();

/** V4.3.0 插入位置模式：正在往笔记里放的那条回答。 */
const placing = ref<string | null>(null);

/** 是否正在等（排队或出字）——决定输入框禁用与取消按钮显隐。 */
const busy = computed(() => store.status === "streaming" || store.status === "queued");

/** 排队提示文案：位次可知就显示数字，否则只显示「正在排队」（A5）。 */
const queueText = computed(() =>
  store.queuePosition === null ? "正在排队…" : `前面约 ${store.queuePosition} 个请求…`,
);

/** 输入非空才可发送（空输入 store 也不会发，这里让按钮状态与之一致）。 */
const canSend = computed(() => store.input.trim().length > 0 && !busy.value);

/** v2.0.2 需求2：接近/达到字符上限时提示，超长部分发送时会被截断。 */
const inputLimitHint = computed(() =>
  store.input.length >= AI_INPUT_MAX_CHARS
    ? `单次提问最多 ${AI_INPUT_MAX_CHARS} 字，超出部分不会被 AI 读到`
    : "",
);

/** 输入框的绑定代理：写回 store.input，从而触发草稿持久化。 */
const inputModel = computed<string>({
  get: () => store.input,
  set: (value) => store.setInput(value),
});

/**
 * 回车发送、Shift+回车换行。
 *
 * Args:
 *   event: 键盘事件。
 */
function onKeydown(event: KeyboardEvent): void {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    // isComposing：中文输入法选词时按回车是「确认候选词」，不是「发送」。不判它的话
    // 用户每选一次词就误发一次。
    event.preventDefault();
    if (canSend.value) {
      void store.send();
    }
  }
}

/** Nearest preceding learner question: the chart is saved with this answer. */
function questionFor(index: number): string {
  for (let cursor = index - 1; cursor >= 0; cursor -= 1) {
    const previous = store.messages[cursor];
    if (previous?.role === "user") return previous.content;
  }
  return "";
}
</script>

<template>
  <section class="ai-panel" aria-label="AI 问答">
    <div class="ai-panel__log" role="log" aria-live="polite">
      <!-- v1.8：消息进入/离开动效（发送与回包都有反馈）。 -->
      <TransitionGroup name="ai-msg">
      <div
        v-for="(message, index) in store.messages"
        :key="index"
        class="ai-panel__bubble"
        :class="`ai-panel__bubble--${message.role}`"
      >
        <!-- v1.7 需求4：assistant 走 markdown/数学渲染；用户输入保持纯文本。 -->
        <template v-if="message.role === 'assistant'">
          <AiMarkdown class="ai-panel__text" :text="message.content" />
          <AnswerSources
            v-if="store.spaceSlug && message.sources?.length"
            :slug="store.spaceSlug"
            :sources="message.sources"
          />
          <div v-if="message.content.trim() && !(busy && index === store.messages.length - 1)" class="ai-panel__keep">
            <SaveToNote
              :slug="store.spaceSlug ?? ''"
              :question="questionFor(index)"
              :answer="message.content"
              :sources="message.sources ?? []"
            />
            <button type="button" class="note-btn note-btn--small" data-test="ai-insert-place" @click="placing = message.content">
              <NoteIcon name="place" />插到笔记里…
            </button>
          </div>
          <AiChartLauncher
            v-if="message.content.trim()"
            :question="questionFor(index)"
            :answer="message.content"
            :streaming="store.status === 'streaming' && index === store.messages.length - 1"
          />
        </template>
        <div v-else class="ai-panel__text">{{ message.content }}</div>
        <!-- 打字光标只挂在最后一条、且正在出字的 assistant 气泡上（K2：首字到达前
             显示打字光标占位）。 -->
        <span
          v-if="
            store.status === 'streaming' &&
            message.role === 'assistant' &&
            index === store.messages.length - 1
          "
          class="ai-panel__cursor"
          aria-hidden="true"
        />
      </div>
      </TransitionGroup>

      <!-- 排队提示（K2：动效 + 近似位次，绝不用静态死文字）。 -->
      <div v-if="store.status === 'queued'" class="ai-panel__queue">
        <span class="ai-panel__spinner" aria-hidden="true" />
        <span>{{ queueText }}</span>
      </div>

      <!-- 错误态（K4：人话；门禁 6：给出「点击重试」且输入已在 store 里保留）。 -->
      <div v-if="store.status === 'error'" class="ai-panel__error" role="alert">
        <span class="ai-panel__error-text">{{ store.error }}</span>
        <NButton
          class="ai-panel__retry"
          size="small"
          secondary
          type="primary"
          @click="store.send()"
        >
          点击重试
        </NButton>
      </div>
    </div>

    <NoteInsertPicker v-if="placing" :content="placing" @close="placing = null" />

    <div class="ai-panel__composer">
      <NInput
        v-model:value="inputModel"
        class="ai-panel__input"
        type="textarea"
        :disabled="busy"
        :maxlength="AI_INPUT_MAX_CHARS"
        :autosize="{ minRows: 1, maxRows: 4 }"
        placeholder="向这本书提问…（Enter 发送，Shift+Enter 换行）"
        @keydown="onKeydown"
      />
      <p v-if="inputLimitHint" class="ai-panel__limit-hint" role="status">
        {{ inputLimitHint }}
      </p>
      <div class="ai-panel__actions">
        <NButton
          v-if="busy"
          class="ai-panel__cancel"
          size="small"
          secondary
          @click="store.cancel()"
        >
          取消
        </NButton>
        <NButton
          class="ai-panel__send"
          size="small"
          type="primary"
          :disabled="!canSend"
          @click="store.send()"
        >
          发送
        </NButton>
      </div>
    </div>
  </section>
</template>

<style scoped>
.ai-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: var(--c-bg);
  border-left: 1px solid var(--c-border);
}

.ai-panel__log {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.ai-panel__bubble {
  max-width: 85%;
  padding: var(--sp-3);
  border-radius: var(--sp-3);
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

.ai-panel__keep {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  margin-top: var(--sp-1);
  white-space: normal;
}

.ai-panel__keep :deep(.save-note) {
  margin-top: 0;
}

.ai-panel__bubble--user {
  align-self: flex-end;
  background: var(--c-accent-soft);
  color: var(--c-text);
}

.ai-panel__bubble--assistant {
  align-self: flex-start;
  background: var(--c-bg-sunken);
  color: var(--c-text);
  box-shadow: var(--nm-inset-sm);
}

/* v1.8：气泡进入/离开动效。 */
.ai-msg-enter-active {
  transition:
    opacity 220ms ease,
    transform 260ms cubic-bezier(0.22, 1, 0.36, 1);
}

.ai-msg-leave-active {
  transition: opacity 160ms ease;
}

.ai-msg-enter-from {
  opacity: 0;
  transform: translateY(10px) scale(0.98);
}

.ai-msg-leave-to {
  opacity: 0;
}

@media (prefers-reduced-motion: reduce) {
  .ai-msg-enter-active,
  .ai-msg-leave-active {
    transition: none;
  }
}

/* 打字光标：一个闪烁的竖条（K2 的「首字到达前显示打字光标占位」）。 */
.ai-panel__cursor {
  display: inline-block;
  width: 2px;
  height: 1em;
  margin-left: 2px;
  vertical-align: text-bottom;
  background: currentColor;
  animation: ai-panel-blink 1s steps(2, start) infinite;
}

@keyframes ai-panel-blink {
  to {
    visibility: hidden;
  }
}

.ai-panel__queue {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.ai-panel__spinner {
  width: 14px;
  height: 14px;
  border: 2px solid var(--c-border);
  border-top-color: var(--c-text-muted);
  border-radius: 50%;
  animation: ai-panel-spin 0.8s linear infinite;
}

@keyframes ai-panel-spin {
  to {
    transform: rotate(360deg);
  }
}

.ai-panel__error {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-3);
  border-radius: var(--sp-3);
  background: var(--c-bg-elev);
  color: var(--c-danger);
}

.ai-panel__error-text {
  flex: 1;
  font-size: var(--fs-sm);
}

.ai-panel__composer {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3);
  border-top: 1px solid var(--c-border);
}

.ai-panel__actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-2);
}

/* v2.0.2 需求2：输入达到字符上限时的提示（不拦截发送，只告知截断口径）。 */
.ai-panel__limit-hint {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

/* 触屏：选项与按钮的触控区不小于 44px（E5 的同一纪律应用到发送/取消）。 */
@media (pointer: coarse) {
  .ai-panel__actions :deep(.stub-button),
  .ai-panel__actions :deep(button) {
    min-height: 44px;
  }
}
</style>
