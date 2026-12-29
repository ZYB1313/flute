<script setup lang="ts">
/**
 * Blocker-scoped coach. It reuses the existing AI gateway SSE transport and
 * markdown renderer; no book/RAG context is sent, so the answer stays tied to
 * what the learner wrote for this blocker. A good idea is only saved when the
 * learner explicitly clicks “收进画板”.
 */
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from "vue";

import { toApiError } from "@/api/client";
import { streamProjectCoach } from "@/api/projectCoach";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import type { Project, ProjectBlocker } from "@/types/project";

interface CoachMessage {
  role: "user" | "assistant";
  content: string;
}

const props = defineProps<{ project: Project; blocker: ProjectBlocker | null }>();
const emit = defineEmits<{
  saveIdea: [payload: { content: string; blockerId: string }];
}>();

const threads = reactive<Record<string, CoachMessage[]>>({});
const drafts = reactive<Record<string, string>>({});
const errors = reactive<Record<string, string | null>>({});
const queues = reactive<Record<string, string>>({});
const savedIndexes = reactive<Record<string, number[]>>({});
const sending = ref(false);
/** 对话滚动容器：新消息 / 流式追加时用来贴底。 */
const threadRef = ref<HTMLElement | null>(null);
/** 用户是否停在底部附近；上翻看历史时暂停自动贴底。 */
const followThread = ref(true);
const STICK_THRESHOLD = 32;

let controller: AbortController | null = null;
let runId = 0;

const threadKey = computed(() =>
  props.blocker ? `${props.project.id}:${props.blocker.id}` : "",
);
const messages = computed<CoachMessage[]>(() => threads[threadKey.value] ?? []);
const draft = computed({
  get: () => drafts[threadKey.value] ?? "",
  set: (value: string) => {
    if (threadKey.value) drafts[threadKey.value] = value;
  },
});
const errorText = computed(() => errors[threadKey.value] ?? null);
const queueText = computed(() => queues[threadKey.value] ?? "");
const canSend = computed(
  () => !!props.blocker && !!threadKey.value && !sending.value && draft.value.trim().length > 0,
);

/** 记录用户是否还贴着底部（滚轮/触摸上翻后暂停自动跟随）。 */
function onThreadScroll(): void {
  const el = threadRef.value;
  if (!el) return;
  followThread.value = el.scrollHeight - el.scrollTop - el.clientHeight <= STICK_THRESHOLD;
}

/**
 * 等 DOM 更新后贴到最新消息。force 用于发送方刚发出问题：即使用户此前在
 * 看历史，也跟回自己的新问题；流式 delta 则尊重上翻（不把用户硬拽回底部）。
 */
async function pinThreadToBottom(force = false): Promise<void> {
  await nextTick();
  const el = threadRef.value;
  if (!el || (!force && !followThread.value)) return;
  el.scrollTop = el.scrollHeight;
  followThread.value = true;
}

function keyForCurrent(): string {
  return threadKey.value;
}

async function send(): Promise<void> {
  const key = keyForCurrent();
  const blocker = props.blocker;
  if (!key || !blocker || sending.value || !draft.value.trim()) return;
  const text = draft.value.trim().slice(0, 1200);
  if (!Array.isArray(threads[key])) threads[key] = [];
  const thread = threads[key];
  const history: CoachMessage[] = [];
  for (const item of thread.filter((entry) => entry.content.trim()).slice(-15)) {
    history.push({ role: item.role, content: item.content });
  }
  history.push({ role: "user", content: text });
  thread.push({ role: "user", content: text });
  const assistant = reactive<CoachMessage>({ role: "assistant", content: "" });
  thread.push(assistant);
  drafts[key] = "";
  errors[key] = null;
  queues[key] = "";
  const myRun = ++runId;
  const myController = new AbortController();
  controller = myController;
  sending.value = true;
  followThread.value = true;
  await pinThreadToBottom(true);
  try {
    const stream = streamProjectCoach({
      project_id: props.project.id,
      project_title: props.project.title,
      project_source: props.project.source,
      blocker_id: blocker.id,
      blocker: {
        title: blocker.title,
        source: blocker.source,
        work: blocker.work,
        next_step: blocker.nextStep,
        refs: blocker.refs,
      },
      messages: history,
      signal: myController.signal,
    });
    for await (const event of stream) {
      if (myRun !== runId) break;
      if (event.type === "delta") {
        assistant.content += event.text;
        void pinThreadToBottom();
      } else if (event.type === "queued") {
        queues[key] =
          event.position === null
            ? "正在排队…"
            : `前面约 ${event.position} 个请求，请稍候…`;
      } else if (event.type === "error") {
        errors[key] = event.text;
        break;
      } else if (event.type === "done") {
        break;
      }
    }
  } catch (err) {
    if (myRun === runId) {
      errors[key] = myController.signal.aborted ? "已停止等待" : toApiError(err).message;
    }
  } finally {
    if (myRun === runId) {
      sending.value = false;
      controller = null;
      queues[key] = "";
      // 回答结束时“正在回答…”占位会换成“收进画板”按钮，线程总高度还会再
      // 变一次；等这次 DOM 更新后重新贴底，避免最后一段被新按钮顶出视野。
      void pinThreadToBottom();
    }
    if (!assistant.content.trim()) {
      const index = thread.indexOf(assistant);
      if (index >= 0) thread.splice(index, 1);
    }
  }
}

function onDraftKeydown(event: KeyboardEvent): void {
  if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
    event.preventDefault();
    void send();
  }
}

function isSaved(index: number): boolean {
  return (savedIndexes[threadKey.value] ?? []).includes(index);
}

function saveIdea(index: number): void {
  const key = threadKey.value;
  const message = messages.value[index];
  const blocker = props.blocker;
  if (!key || !blocker || !message || message.role !== "assistant" || !message.content.trim()) return;
  const saved = savedIndexes[key] ?? (savedIndexes[key] = []);
  if (saved.includes(index)) return;
  saved.push(index);
  emit("saveIdea", { content: message.content, blockerId: blocker.id });
}

watch(
  () => threadKey.value,
  (next, previous) => {
    if (next === previous) return;
    if (controller) controller.abort();
    runId += 1;
    controller = null;
    sending.value = false;
    followThread.value = true;
    void pinThreadToBottom(true);
  },
);

onBeforeUnmount(() => {
  runId += 1;
  controller?.abort();
  controller = null;
});
</script>

<template>
  <section class="coach" aria-label="围绕卡点问 AI">
    <div class="coach__heading">
      <span class="coach__mark" aria-hidden="true">AI</span>
      <div>
        <h2 class="coach__title">AI 教练</h2>
      </div>
    </div>

    <div v-if="!blocker" class="coach__empty">
      先在画板里记下一个卡点，再和 AI 一起把它想明白。AI 不会替你写完整答案。
    </div>
    <template v-else>
      <div class="coach__context" :title="blocker.title">
        <span>正在围绕</span>
        <strong>{{ blocker.title }}</strong>
      </div>

      <div
        ref="threadRef"
        class="coach__thread"
        role="log"
        aria-live="polite"
        aria-label="卡点对话"
        @scroll.passive="onThreadScroll"
      >
        <p v-if="!messages.length" class="coach__hint">
          可以直接问：“我卡在这一步，下一步该检查什么？”或者把你已经写下的思路贴过来。
        </p>
        <div
          v-for="(message, index) in messages"
          :key="index"
          class="coach__msg"
          :class="`coach__msg--${message.role}`"
        >
          <span v-if="message.role === 'assistant'" class="coach__msg-who">AI 教练</span>
          <div v-if="message.role === 'assistant'" class="coach__msg-content">
            <AiMarkdown v-if="message.content" :text="message.content" />
            <span v-else class="coach__thinking">
              {{ queueText || "正在想一想…" }}
            </span>
            <button
              v-if="message.content && !(sending && index === messages.length - 1)"
              type="button"
              class="coach__save"
              :disabled="isSaved(index)"
              :data-test="`coach-save-idea-${index}`"
              @click="saveIdea(index)"
            >
              {{ isSaved(index) ? "已收进画板" : "把这条想法收进画板" }}
            </button>
          </div>
          <p v-else class="coach__user-text">{{ message.content }}</p>
        </div>
        <div v-if="sending && messages.length && messages[messages.length - 1]?.role === 'assistant' && messages[messages.length - 1]?.content" class="coach__waiting">
          {{ queueText || "AI 正在回答…" }}
        </div>
      </div>

      <p v-if="errorText" class="coach__error" role="alert" data-test="coach-error">
        {{ errorText }}
      </p>

      <div class="coach__composer">
        <textarea
          v-model="draft"
          rows="2"
          maxlength="1200"
          placeholder="就这个卡点追问 AI…（Ctrl + Enter 发送）"
          aria-label="向 AI 教练提问"
          data-test="coach-input"
          @keydown="onDraftKeydown"
        />
        <button
          type="button"
          class="coach__send"
          :disabled="!canSend"
          data-test="coach-send"
          @click="send"
        >
          {{ sending ? "回答中…" : "发送" }}
        </button>
      </div>
      <p class="coach__note">
        回答来自 AI，只作思路提示；“收进画板”会把它保存成你的想法卡，你可以再决定用不用。
      </p>
    </template>
  </section>
</template>

<style scoped>
.coach {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.coach__heading {
  display: flex;
  align-items: flex-start;
  gap: 9px;
}

.coach__mark {
  display: grid;
  place-items: center;
  flex: none;
  width: 30px;
  height: 30px;
  border-radius: 10px;
  background: var(--c-project);
  color: #fff;
  font-size: 10px;
  font-weight: 800;
  letter-spacing: 0.03em;
}

.coach__title {
  margin: 0;
  color: var(--c-text);
  font-size: var(--fs-sm);
  font-weight: 700;
  line-height: 1.45;
}

.coach__heading p {
  margin: 2px 0 0;
  color: var(--c-text-faint);
  font-size: 11.5px;
  line-height: 1.55;
}

.coach__context {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  padding: 6px 9px;
  border-left: 2px solid var(--c-project);
  border-radius: 0 8px 8px 0;
  background: color-mix(in srgb, var(--c-project) 7%, transparent);
  color: var(--c-text-muted);
  font-size: 11.5px;
}

.coach__context strong {
  overflow: hidden;
  color: var(--c-text);
  font-weight: 650;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.coach__context span {
  flex: none;
}

.coach__thread {
  display: flex;
  flex-direction: column;
  gap: 9px;
  max-height: 360px;
  overflow-y: auto;
  /* 滚到边界后让滚轮/触摸继续链到外层 .project__rail（其自身仍是 contain，
     所以不会继续传到页面）；此前 contain 会把滚动截断在对话内，rail 滚不动。 */
  overscroll-behavior-y: auto;
  padding: 2px 1px;
}

.coach__hint,
.coach__empty {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.7;
}

.coach__empty {
  padding: 10px 11px;
  border: 1px dashed var(--c-border);
  border-radius: 10px;
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}

.coach__msg {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.coach__msg-who {
  color: var(--c-text-faint);
  font-size: 10.5px;
  font-weight: 650;
}

.coach__msg-content {
  padding: 8px 10px;
  border: 1px solid var(--nm-edge);
  border-radius: 4px 12px 12px 12px;
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-size: var(--fs-xs);
  line-height: 1.7;
  overflow-wrap: anywhere;
  box-shadow: var(--nm-raised);
}

.coach__msg-content :deep(.ai-md) {
  line-height: 1.7;
}

.coach__msg-content :deep(.ai-md > :last-child) {
  margin-bottom: 0;
}

.coach__user-text {
  margin: 0;
  padding: 7px 10px;
  border-radius: 12px 4px 12px 12px;
  background: var(--c-accent-soft);
  color: var(--c-text);
  font-size: var(--fs-xs);
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.coach__thinking,
.coach__waiting {
  color: var(--c-text-muted);
  font-size: 11.5px;
  line-height: 1.6;
}

.coach__waiting {
  padding-left: 3px;
}

.coach__save {
  display: inline-flex;
  align-items: center;
  min-height: 28px;
  margin-top: 7px;
  padding: 2px 8px;
  border: 1px solid color-mix(in srgb, var(--c-project) 40%, var(--c-border));
  border-radius: 7px;
  background: color-mix(in srgb, var(--c-project) 9%, var(--c-bg-elev));
  color: var(--c-project);
  font: inherit;
  font-size: 11.5px;
  font-weight: 650;
  cursor: pointer;
}

.coach__save:hover:not(:disabled) {
  background: color-mix(in srgb, var(--c-project) 15%, var(--c-bg-elev));
}

.coach__save:disabled {
  border-color: var(--c-border);
  background: var(--c-bg-sunken);
  color: var(--c-text-faint);
  cursor: default;
  box-shadow: var(--nm-inset-sm);
}

.coach__error {
  margin: 0;
  padding: 7px 9px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--c-danger) 9%, transparent);
  color: var(--c-danger);
  font-size: var(--fs-xs);
  line-height: 1.6;
}

.coach__composer {
  display: flex;
  align-items: flex-end;
  gap: 7px;
}

.coach__composer textarea {
  flex: 1;
  min-width: 0;
  min-height: 58px;
  max-height: 140px;
  resize: vertical;
  padding: 8px 9px;
  border: 1px solid transparent;
  border-radius: 9px;
  outline: none;
  background: var(--c-bg-sunken);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-xs);
  line-height: 1.55;
  box-shadow: var(--nm-inset-sm);
}

.coach__composer textarea:focus {
  border-color: var(--c-project);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--c-project) 18%, transparent);
}

.coach__send {
  flex: none;
  min-height: 36px;
  padding: 0 11px;
  border: 0;
  border-radius: 9px;
  background: var(--c-project);
  color: #fff;
  font: inherit;
  font-size: var(--fs-xs);
  font-weight: 650;
  cursor: pointer;
}

.coach__send:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.coach__note {
  margin: -2px 0 0;
  color: var(--c-text-faint);
  font-size: 10.5px;
  line-height: 1.6;
}

@media (pointer: coarse) {
  .coach__save,
  .coach__send {
    min-height: 44px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .coach__save,
  .coach__send {
    transition: none;
  }
}
</style>
