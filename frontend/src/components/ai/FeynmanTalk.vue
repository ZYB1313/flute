<script setup lang="ts">
/**
 * 费曼的对话区（v3.3.0）：跟着 store 的焦点显示三种内容。
 *
 * - 主线：上一题的点评 →（如有）分叉选择 → 当前题 → 输入框；
 * - 已答的主线题：当时的问答与点评，可以从这里再开分叉；
 * - 分叉：与导师的来回对话，随问随答。
 *
 * 学习中的面板与「我的学习」共用，业务规则都在 store。
 */
import { NButton, NInput } from "naive-ui";
import { computed, nextTick, ref, watch } from "vue";

import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import { FEYNMAN_TEXT_MAX_CHARS, useFeynmanStore } from "@/stores/feynman";
import { nodeState, pathTo } from "@/utils/feynmanTree";

const store = useFeynmanStore();

const focus = computed(() => store.focusNode);
const inBranch = computed(() => focus.value?.kind === "branch");
const onMain = computed(() => focus.value === null);
const path = computed(() => (focus.value ? pathTo(store.nodes, focus.value.id) : []));
/** 正在看的节点下面长出来的分叉。 */
const children = computed(() =>
  focus.value ? store.nodes.filter((n) => n.parent_id === focus.value?.id) : [],
);
/** 主线视图里展示点评的那道题。 */
const reviewed = computed(() => (onMain.value ? store.lastJudged : focus.value));

const waiting = computed(() => {
  if (!store.inFlight) return "";
  if (store.queuePosition !== null) return `前面约 ${store.queuePosition} 个请求…`;
  if (inBranch.value) return store.liveReply === "" ? "正在想怎么讲清楚…" : "";
  if (store.pendingText !== "") return "正在看你的回答…";
  return onMain.value && store.currentMain?.question === "" ? "正在准备下一题…" : "";
});

const canWrite = computed(
  () => !store.inFlight && (inBranch.value || (onMain.value && !!store.currentMain?.question)),
);
const canBranch = computed(() => !store.inFlight && focus.value?.kind === "main");
const text = computed({ get: () => store.draft, set: (v: string) => store.setDraft(v) });
const placeholder = computed(() =>
  onMain.value
    ? "用你自己的话讲讲…（Enter 提交，Shift+Enter 换行）"
    : inBranch.value
      ? "问任何不懂的，或者讲给我听…"
      : "从这个点继续问…",
);

function send(): void {
  const value = text.value.trim();
  if (value === "") return;
  if (canWrite.value) void store.submit(value);
  else if (canBranch.value && focus.value) void store.branchFrom(focus.value.id, value);
}

function onKeydown(event: KeyboardEvent): void {
  // isComposing：中文输入法选词的回车不是提交。
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    send();
  }
}

const log = ref<HTMLElement | null>(null);
/** 换节点或有新一轮内容时滚到最新处；流式出字时不抢滚动条。 */
watch(
  () => [store.focusId, store.inFlight, focus.value?.messages.length, store.currentMain?.id],
  () =>
    void nextTick(() => {
      if (log.value) log.value.scrollTop = log.value.scrollHeight;
    }),
);
</script>

<template>
  <div class="talk">
    <div ref="log" class="talk__log" role="log" aria-live="polite">
      <nav v-if="!onMain" class="talk__path" aria-label="当前位置" data-test="talk-path">
        <button
          type="button"
          class="talk__crumb"
          data-test="back-to-main"
          :disabled="store.inFlight"
          @click="store.focusOn(null)"
        >
          {{ store.currentMain ? "← 回到主线" : "← 本轮小结" }}
        </button>
        <template v-for="(node, i) in path" :key="node.id">
          <span v-if="i > 0" class="talk__sep" aria-hidden="true">›</span>
          <button
            type="button"
            class="talk__crumb"
            :disabled="store.inFlight || i === path.length - 1"
            @click="store.focusOn(node.id)"
          >
            {{ node.concept }}
          </button>
        </template>
      </nav>

      <!-- 主线题：上一题的点评，或正在回看的题。 -->
      <article
        v-if="reviewed && reviewed.kind === 'main'"
        class="talk__review"
        data-test="talk-review"
      >
        <header class="talk__review-head">
          <strong>{{ reviewed.concept }}</strong>
          <span class="talk__chip" :data-tone="nodeState(reviewed).tone">
            {{ nodeState(reviewed).label }}
          </span>
        </header>
        <AiMarkdown v-if="!onMain" :text="reviewed.question" />
        <p class="talk__mine">{{ reviewed.answer }}</p>
        <AiMarkdown v-if="reviewed.feedback" :text="reviewed.feedback" />
      </article>

      <!-- 分叉选择：推荐继续主线，分叉之后随时能回来。 -->
      <section v-if="store.forkChoice" class="talk__fork" data-test="fork-choice">
        <p class="talk__fork-title">这里长出一条分叉：{{ store.forkChoice.concept }}</p>
        <p v-if="store.forkChoice.gap" class="talk__fork-gap">{{ store.forkChoice.gap }}</p>
        <div class="talk__actions">
          <NButton
            size="small"
            type="primary"
            data-test="fork-later"
            @click="store.deferFork(store.forkChoice.id)"
          >
            继续主线（推荐）
          </NButton>
          <NButton
            size="small"
            data-test="fork-enter"
            :disabled="store.inFlight"
            @click="store.focusOn(store.forkChoice.id)"
          >
            现在弄懂它
          </NButton>
        </div>
      </section>

      <!-- 当前题。 -->
      <article
        v-if="onMain && store.currentMain && store.currentMain.question"
        class="talk__ask"
        data-test="talk-question"
      >
        <AiMarkdown :text="store.currentMain.question" />
      </article>

      <!-- 分叉里的来回。 -->
      <template v-if="inBranch && focus">
        <template v-for="(message, i) in focus.messages" :key="i">
          <p v-if="message.role === 'user'" class="talk__mine">{{ message.content }}</p>
          <article v-else class="talk__ask"><AiMarkdown :text="message.content" /></article>
        </template>
      </template>

      <p v-if="store.pendingText" class="talk__mine" data-test="talk-pending">
        {{ store.pendingText }}
      </p>
      <article v-if="store.liveReply" class="talk__ask"><AiMarkdown :text="store.liveReply" /></article>

      <p v-if="waiting" class="talk__waiting" data-test="talk-waiting">
        <span class="talk__spinner" aria-hidden="true" />{{ waiting }}
      </p>

      <p
        v-if="inBranch && focus?.status === 'resolved' && !store.inFlight"
        class="talk__done"
        data-test="branch-resolved"
      >
        这个点弄懂了。可以继续问，也可以换一个分叉。
      </p>

      <div v-if="children.length > 0" class="talk__children" data-test="talk-children">
        <span>从这里长出的分叉</span>
        <button
          v-for="child in children"
          :key="child.id"
          type="button"
          class="talk__child"
          :disabled="store.inFlight"
          @click="store.focusOn(child.id)"
        >
          {{ child.concept }} · {{ nodeState(child).label }}
        </button>
      </div>

      <div v-if="store.error" class="talk__error" role="alert" data-test="talk-error">
        <span>{{ store.error }}</span>
        <NButton size="tiny" data-test="talk-retry" @click="store.retry()">重试</NButton>
      </div>

      <slot />
    </div>

    <div v-if="canWrite || canBranch" class="talk__composer">
      <NInput
        v-model:value="text"
        class="talk__input"
        type="textarea"
        :maxlength="FEYNMAN_TEXT_MAX_CHARS"
        :autosize="{ minRows: 2, maxRows: 6 }"
        :placeholder="placeholder"
        @keydown="onKeydown"
      />
      <NButton
        class="talk__send"
        size="small"
        type="primary"
        data-test="talk-send"
        :disabled="text.trim() === ''"
        @click="send"
      >
        {{ onMain ? "提交讲解" : inBranch ? "发送" : "开一条分叉" }}
      </NButton>
    </div>
  </div>
</template>

<style scoped>
.talk {
  display: flex;
  flex-direction: column;
  min-height: 0;
  height: 100%;
}
.talk__log {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-4);
}

.talk__path {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1);
  font-size: var(--fs-xs);
}
.talk__crumb {
  padding: var(--sp-1) var(--sp-2);
  border: 0;
  border-radius: var(--r-sm);
  background: none;
  color: var(--c-accent);
  font: inherit;
  cursor: pointer;
}
.talk__crumb:hover:not(:disabled) {
  background: var(--c-bg-hover);
}
.talk__crumb:disabled {
  color: var(--c-text-muted);
  cursor: default;
}
.talk__sep {
  color: var(--c-text-faint);
}

.talk__review,
.talk__fork {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3);
  border-radius: var(--r-lg);
}
.talk__review {
  border: 1px solid var(--c-border);
  font-size: var(--fs-sm);
}
.talk__review-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}
.talk__chip {
  flex: none;
  padding: 1px var(--sp-2);
  border-radius: 999px;
  background: var(--co-neutral-bg);
  color: var(--co-neutral-title);
  font-size: var(--fs-xs);
}
.talk__chip[data-tone="good"] {
  background: var(--co-answer-bg);
  color: var(--co-answer-title);
}
.talk__chip[data-tone="half"] {
  background: var(--co-notice-bg);
  color: var(--co-notice-title);
}
.talk__chip[data-tone="bad"] {
  background: var(--co-danger-bg);
  color: var(--co-danger-title);
}

.talk__fork {
  background: var(--co-summary-bg);
}
.talk__fork-title {
  margin: 0;
  color: var(--co-summary-title);
  font-weight: 600;
}
.talk__fork-gap {
  margin: 0;
  font-size: var(--fs-sm);
}
.talk__actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.talk__ask {
  max-width: 100%;
  padding: var(--sp-3);
  border-radius: var(--r-lg);
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}
.talk__mine {
  align-self: flex-end;
  max-width: 88%;
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--r-lg);
  background: var(--c-accent-soft);
  font-size: var(--fs-sm);
  line-height: 1.7;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.talk__waiting {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.talk__spinner {
  width: 14px;
  height: 14px;
  border: 2px solid var(--c-border);
  border-top-color: var(--c-accent);
  border-radius: 50%;
  animation: talk-spin 0.8s linear infinite;
}
@keyframes talk-spin {
  to {
    transform: rotate(360deg);
  }
}
.talk__done {
  margin: 0;
  color: var(--co-answer-title);
  font-size: var(--fs-sm);
}
.talk__children {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
}
.talk__child {
  padding: var(--sp-1) var(--sp-3);
  border: 1px solid var(--co-summary-edge);
  border-radius: 999px;
  background: none;
  color: var(--co-summary-title);
  font: inherit;
  cursor: pointer;
}
.talk__error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--r-md);
  background: var(--co-danger-bg);
  color: var(--co-danger-title);
  font-size: var(--fs-sm);
}

.talk__composer {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4);
  border-top: 1px solid var(--c-border);
}
.talk__send {
  align-self: flex-end;
}

@media (pointer: coarse) {
  .talk__crumb,
  .talk__child,
  .talk__send,
  .talk__actions :deep(button) {
    min-height: 44px;
  }
}
@media (prefers-reduced-motion: reduce) {
  .talk__spinner {
    animation-duration: 3s;
  }
}
</style>
