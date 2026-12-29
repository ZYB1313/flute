<script setup lang="ts">
/**
 * 求助栏：先是分级提示（免费、不靠模型），再是教练提问，最后才是相似题示范。
 *
 * 顺序就是教学主张：能用一句反问点醒的，就不给步骤；示范在自己卡过之后才打开。
 * 扣 Credits 的动作先写明价格、再点一次确认，绝不一键扣费。
 */
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";

import { openDemo, streamCoach, type Run } from "@/api/pbl";
import { toApiError } from "@/api/client";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";

const props = defineProps<{
  run: Run;
  /** 当前这一步已经看过的提示，由浅到深。 */
  hints: string[];
  exhausted: boolean;
  helping: boolean;
  /** v3.9.0：互动实验步里学生此刻的参数，随提问一起交给服务器复算。 */
  simValues?: Record<string, number> | null;
}>();
const emit = defineEmits<{ help: []; demo: [] }>();

const HINT_NAMES = ["先想一想", "看这里", "换个熟悉的场景", "拆开一步"];

const active = computed(() => props.run.status === "active");
const turns = ref<{ q: string; a: string }[]>([]);
const question = ref("");
const asking = ref(false);
const coachError = ref("");
const log = ref<HTMLElement | null>(null);
let controller: AbortController | null = null;

watch(
  () => props.run.id,
  () => {
    turns.value = (props.run.coach_log ?? []).map((t) => ({ q: t.q, a: t.a }));
  },
  { immediate: true },
);

async function ask(): Promise<void> {
  const q = question.value.trim();
  if (!q || asking.value) return;
  asking.value = true;
  coachError.value = "";
  question.value = "";
  turns.value.push({ q, a: "" });
  const turn = turns.value[turns.value.length - 1];
  controller = new AbortController();
  try {
    for await (const event of streamCoach(props.run.id, q, controller.signal, props.simValues)) {
      if (event.type === "delta") turn.a += event.text;
      else if (event.type === "done") break;
      await nextTick();
      log.value?.scrollTo?.({ top: log.value.scrollHeight });
    }
  } catch (err) {
    if (!controller.signal.aborted) {
      coachError.value = toApiError(err).message;
      if (!turn.a) {
        turns.value.pop();
        question.value = q; // 没答成就把问题还回输入框，不让他重打。
      }
    }
  } finally {
    asking.value = false;
  }
}

/* ---- 相似题示范 ---- */

const demoText = ref("");
const demoOpen = ref(false);
const confirming = ref(false);
const unlocking = ref(false);
const demoError = ref("");
const unlocked = ref(false);

const offer = computed(() => props.run.demo);
const demoOwned = computed(() => unlocked.value || (offer.value?.unlocked ?? false));
const demoWait = computed(() => Math.max(0, props.run.demo_after - props.run.help_count));
const demoPrice = computed(() => {
  if (!offer.value || demoOwned.value) return "";
  return offer.value.free_left > 0
    ? `本次免费，还剩 ${offer.value.free_left} 次免费机会`
    : `需要 ${offer.value.price} Credits，解锁后可以反复看`;
});

async function unlock(): Promise<void> {
  if (demoText.value) {
    demoOpen.value = !demoOpen.value;
    return;
  }
  if (!demoOwned.value && !confirming.value) {
    confirming.value = true;
    return;
  }
  unlocking.value = true;
  demoError.value = "";
  try {
    demoText.value = (await openDemo(props.run.id)).demo_md;
    demoOpen.value = true;
    unlocked.value = true;
    emit("demo");
  } catch (err) {
    demoError.value = toApiError(err).message;
  } finally {
    unlocking.value = false;
    confirming.value = false;
  }
}

onBeforeUnmount(() => controller?.abort());
</script>

<template>
  <div class="coach">
    <section v-if="active && run.act >= 2" class="coach__block">
      <h3>卡住了？</h3>
      <ol v-if="hints.length" class="coach__hints" data-test="pbl-hints">
        <li v-for="(h, i) in hints" :key="i">
          <span>{{ HINT_NAMES[i] ?? "再进一步" }}</span>
          <AiMarkdown :text="h" />
        </li>
      </ol>
      <button
        type="button"
        class="coach__help"
        data-test="pbl-help"
        :disabled="helping || exhausted"
        @click="emit('help')"
      >
        {{ exhausted ? "提示都看过了" : hints.length ? "再给一点提示" : "给我一个提示" }}
      </button>
      <p class="coach__note">提示由浅到深，一次一条，不限次数，不花 Credits。</p>
    </section>

    <section v-if="offer" class="coach__block">
      <h3>看一道相似的题</h3>
      <p class="coach__note">
        同样的方法、不同的情境，从头走一遍。不是这道题的答案。
      </p>
      <p v-if="!demoOwned && !run.demo_ready" class="coach__note" data-test="pbl-demo-wait">
        先自己试试，再看 {{ demoWait }} 次提示就会打开。
      </p>
      <template v-else>
        <p v-if="demoPrice" class="coach__note" data-test="pbl-demo-price">{{ demoPrice }}</p>
        <button
          type="button"
          class="coach__ghost"
          data-test="pbl-demo"
          :disabled="unlocking"
          @click="unlock"
        >
          {{
            unlocking
              ? "正在打开…"
              : demoOpen
                ? "收起示范"
                : confirming && !demoOwned
                  ? "确认打开"
                  : "打开示范"
          }}
        </button>
        <button v-if="confirming" type="button" class="coach__link" @click="confirming = false">
          先不看
        </button>
      </template>
      <p v-if="demoError" class="coach__error" role="alert">
        {{ demoError }}
        <router-link v-if="demoError.includes('Credits')" :to="{ name: 'subscription' }">
          去看看 Credits
        </router-link>
      </p>
      <AiMarkdown v-if="demoOpen" class="coach__demo" :text="demoText" data-test="pbl-demo-text" />
    </section>

    <section class="coach__block coach__chat">
      <h3>问教练</h3>
      <div v-if="turns.length" ref="log" class="coach__log" aria-live="polite">
        <div v-for="(t, i) in turns" :key="i" class="coach__turn">
          <p class="coach__q">{{ t.q }}</p>
          <AiMarkdown v-if="t.a" :text="t.a" />
          <p v-else class="coach__note">正在想…</p>
        </div>
      </div>
      <p v-else class="coach__note">
        教练会陪你把卡住的地方说清楚，不会直接给答案。说说你现在想到哪了。
      </p>
      <p v-if="coachError" class="coach__error" role="alert">{{ coachError }}</p>
      <form v-if="active" class="coach__form" @submit.prevent="ask">
        <textarea
          v-model="question"
          rows="2"
          maxlength="600"
          placeholder="比如：为什么要先算这个？"
          aria-label="问教练"
          data-test="pbl-coach-input"
          @keydown.enter.exact.prevent="ask"
        />
        <button type="submit" :disabled="asking || !question.trim()" data-test="pbl-coach-send">
          {{ asking ? "回答中" : "发送" }}
        </button>
      </form>
    </section>
  </div>
</template>

<style scoped>
.coach {
  display: flex;
  flex-direction: column;
  gap: var(--sp-5);
}
.coach h3 {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-base);
  font-weight: 650;
}
.coach__note {
  margin: var(--sp-2) 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.7;
}
.coach__hints {
  margin: 0 0 var(--sp-3);
  padding: 0;
  list-style: none;
}
.coach__hints li {
  padding: var(--sp-2) var(--sp-3);
  border-left: 3px solid var(--co-hint-edge);
  background: var(--co-hint-bg);
  font-size: var(--fs-sm);
}
.coach__hints li + li {
  margin-top: var(--sp-2);
}
.coach__hints span {
  color: var(--co-hint-title);
  font-size: var(--fs-xs);
  font-weight: 650;
}
.coach__help,
.coach__ghost {
  min-height: 44px;
  padding: 0 var(--sp-4);
  border: 1px solid var(--c-project);
  border-radius: var(--r-md);
  background: var(--c-project-soft);
  color: var(--c-project);
  font: inherit;
  font-weight: 600;
  cursor: pointer;
}
.coach__ghost {
  margin-top: var(--sp-2);
  background: none;
}
.coach__help:disabled,
.coach__ghost:disabled {
  opacity: 0.55;
  cursor: default;
}
.coach__link {
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 0;
  background: none;
  color: var(--c-text-muted);
  font: inherit;
  cursor: pointer;
}
.coach__demo {
  margin-top: var(--sp-3);
  padding: var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg);
  font-size: var(--fs-sm);
}
.coach__error {
  margin: var(--sp-2) 0 0;
  color: var(--c-danger);
  font-size: var(--fs-sm);
}
.coach__log {
  max-height: 46vh;
  overflow-y: auto;
  overscroll-behavior: contain;
  font-size: var(--fs-sm);
}
.coach__turn + .coach__turn {
  margin-top: var(--sp-4);
}
.coach__q {
  margin: 0 0 var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  white-space: pre-wrap;
  box-shadow: var(--nm-inset-sm);
}
.coach__form {
  display: flex;
  align-items: flex-end;
  gap: var(--sp-2);
  margin-top: var(--sp-3);
}
.coach__form textarea {
  flex: 1;
  min-width: 0;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-md);
  background: var(--c-bg);
  color: var(--c-text);
  font: inherit;
  font-size: 16px;
  resize: vertical;
}
.coach__form button {
  flex: none;
  min-height: 44px;
  padding: 0 var(--sp-4);
  border: 0;
  border-radius: var(--r-md);
  background: var(--c-project);
  color: var(--c-text-inverse);
  font: inherit;
  cursor: pointer;
}
.coach__form button:disabled {
  opacity: 0.5;
  cursor: default;
}
</style>
