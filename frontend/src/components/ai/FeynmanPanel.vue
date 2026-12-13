<script setup lang="ts">
/**
 * 费曼面板：把 feynman store 的状态机映射成 DOM（D5/D7/D8 的落地组件）。
 *
 * 与对话面板的根本差别：**这里没有「一条流跑到底」这回事**（A10）
 * --------------------------------------------------------------
 * 每答完一题，本轮 SSE 已经结束、通道槽已释放，面板进入「等你讲述」态。用户打字
 * 的几十秒里 `store.inFlight` 是 false —— 组件据此**不显示任何「进行中」动效**，
 * 因为确实没有请求在跑。提交讲述才重新抢槽。
 *
 * 组件不含业务逻辑：轮次推进、history 重放、静默重试、收尾解析失败的重试全在
 * store 里（feynman-store.spec.ts 已钉住）。这里只做三件接线：
 *
 * 1. setup 态渲染三个参数控件（D3：章节/熟练度/题数由控件注入，模型不追问）。
 * 2. awaiting 态渲染「用自己的话讲」输入区 + 进度（K3 的「第 N/M 题」）。
 * 3. closed 态渲染 D7 四字段清单；closing_failed 态**显式告知失败并给重试**
 *    （D7 禁止静默丢弃 —— 绝不能悄悄显示成「本轮没有薄弱点」）。
 */
import { computed, ref } from "vue";
import { NButton, NInput, NInputNumber, NPopconfirm, NSelect } from "naive-ui";

import {
  GUIDE_HINT,
  GUIDE_LABELS,
  LEVEL_LABELS,
  MAX_QUESTIONS,
  MIN_QUESTIONS,
  PERSONA_LABELS,
  type FeynmanGuide,
  type FeynmanLevel,
  type FeynmanPersona,
} from "@/api/feynman";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import ChapterMultiSelect from "@/components/ai/ChapterMultiSelect.vue";
import { FEYNMAN_TEXT_MAX_CHARS, useFeynmanStore } from "@/stores/feynman";
import { useReaderStore } from "@/stores/reader";
import { isExercisePage, isMetaPage } from "@/utils/metaPage";

const store = useFeynmanStore();
const reader = useReaderStore();

/**
 * 章节下拉选项：来自当前书**真实存在**的文档标题。
 *
 * 原来是自由输入框，用户得凭记忆手打章节名，打错一个字后端就检索不到资料，
 * 表现为「本轮中断」或拒答 —— 故障看起来像 AI 坏了，其实是输入对不上。
 * 改成下拉后只能选到真实章节，从源头消除这类失配。
 *
 * 数据源必须是 `flatNodes` 而不是 `tree`：`tree` 在本 store 里从未被组装
 * （store 注释写明"flat list 原样保存，tree 由使用方派生"），读它永远是空数组，
 * 下拉就会显示「没有可选章节」。这是上线后第一版就暴露的缺陷。
 *
 * 仍保留 `tag` + `filterable`：允许输入自定义主题（书里的小节名不在文档标题里），
 * 但**默认行为是选择**，不是打字。
 */
const chapterOptions = computed(() =>
  reader.flatNodes
    // v1.2.6 需求4：习题篇目压根不出现（原 1.2.1 是灰化禁选，用户要求隐藏）；
    // 元信息页同样不展示。后端 400 强拦仍在，手输习题名也会被拒。
    .filter(
      (n) =>
        n.kind === "md" &&
        !isMetaPage(n.title, n.path ?? "") &&
        !isExercisePage(n.title, n.path ?? ""),
    )
    .map((n) => ({ label: n.title, value: n.title })),
);

/** v1.2.4：未选章节点「开始」时的红框+提示态（选中即清除）。 */
const chapterError = ref(false);

/** 章节控件的绑定代理。 */
const chapterModel = computed<string>({
  get: () => store.chapter,
  set: (value) => {
    store.setChapter(value ?? "");
    if ((value ?? "").trim() !== "") chapterError.value = false;
  },
});

/** v1.7 需求6：切换测试模式。 */
function onMode(m: "single" | "comprehensive"): void {
  store.setMode(m, m === "comprehensive" ? store.chapters : []);
}

/** 多选章节绑定代理。 */
const chaptersModel = computed<string[]>({
  get: () => store.chapters,
  set: (value) => {
    store.setMode("comprehensive", value);
    if (value.length >= 2) chapterError.value = false;
  },
});

/** 用户本轮的讲述草稿（组件本地态：它不是会话上下文，切模式无需保留）。 */
const draft = ref<string>("");

/** 熟练度下拉选项（三档，F23）。 */
const levelOptions = (Object.keys(LEVEL_LABELS) as FeynmanLevel[]).map((value) => ({
  value,
  label: LEVEL_LABELS[value],
}));

/** AI 性格下拉选项（两档，1.2 F63）。 */
const personaOptions = (Object.keys(PERSONA_LABELS) as FeynmanPersona[]).map((value) => ({
  value,
  label: PERSONA_LABELS[value],
}));

/** 引导档位选项（1.2.1 任务四：备考复习默认在前）。 */
const guideOptions = (["exam", "explore"] as FeynmanGuide[]).map((value) => ({
  value,
  label: GUIDE_LABELS[value],
}));

/** 档位控件的绑定代理。 */
const guideModel = computed<FeynmanGuide>({
  get: () => store.guide,
  set: (value) => store.setGuide(value),
});

/** 本轮是否正在跑（排队或出字）。思考期为 false —— A10 的可见证据。 */
const busy = computed(() => store.status === "streaming");

/** 排队文案：位次可知显示数字，否则只显示「正在排队」（A5：算不出不编）。 */
const queueText = computed(() =>
  store.queuePosition === null ? "正在排队…" : `前面约 ${store.queuePosition} 个请求…`,
);

/** 可提交讲述：非空且不在跑。 */
const canSubmit = computed(() => draft.value.trim().length > 0 && !busy.value);

/** 题数控件的绑定代理（夹取由 store 负责，组件不重复实现规则）。 */
const countModel = computed<number>({
  get: () => store.questionCount,
  set: (value) => store.setQuestionCount(value ?? MIN_QUESTIONS),
});

/** 熟练度控件的绑定代理。 */
const levelModel = computed<FeynmanLevel>({
  get: () => store.level,
  set: (value) => store.setLevel(value),
});

/** 性格控件的绑定代理（1.2 F63）。 */
const personaModel = computed<FeynmanPersona>({
  get: () => store.persona,
  set: (value) => store.setPersona(value),
});

/** 开轮：参数齐备才发第一条流。
 * v1.2.4：未选章节不再静默禁用按钮 —— 点击时给出「请选择章节」提示并红框高亮，
 * 综合模式不足 2 章同理；选中后提示自动消失。 */
function onStart(): void {
  if (store.mode === "comprehensive" ? store.chapters.length < 2 : store.chapter.trim() === "") {
    chapterError.value = true;
    return;
  }
  chapterError.value = false;
  void store.start();
}

/** 提交讲述并清空草稿（下一轮是新的讲述，不该留着上一题的文字）。 */
function onSubmit(): void {
  if (!canSubmit.value) {
    return;
  }
  const text = draft.value;
  draft.value = "";
  void store.submitAnswer(text);
}

/**
 * v1.8：主干最后一题判定完自动收尾（手动按钮已删）。
 * 判定依据：流在跑 + 已到最后一题 + 不是开轮首题（turnIndex>0）。
 * 收尾失败仍有 closing_failed 态的手动重试兜底。
 */
const autoClosing = computed(
  () => store.status === "streaming" && store.isLastTurn && store.turnIndex > 0,
);

/**
 * 回车提交、Shift+回车换行。
 *
 * Args:
 *   event: 键盘事件。
 */
function onKeydown(event: KeyboardEvent): void {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    // isComposing：中文输入法选词的回车是「确认候选词」，不是提交。
    event.preventDefault();
    onSubmit();
  }
}
</script>

<template>
  <section class="feynman" aria-label="费曼讲解">
    <!-- setup：三个参数控件（D3）。未点开始不发任何请求。 -->
    <div v-if="store.status === 'setup'" class="feynman__setup">
      <p class="feynman__lead">
        你来讲，我来问。答不上来的地方就是你的盲区 —— 讲完我会给你一份薄弱点清单。
      </p>
      <label class="feynman__field">
        <span class="feynman__label">章节</span>
        <NSelect
          class="feynman__chapter"
          :class="{ 'feynman__chapter--error': chapterError && store.mode === 'single' }"
          v-model:value="chapterModel"
          :options="chapterOptions"
          :consistent-menu-width="false"
          :status="chapterError && store.mode === 'single' ? 'error' : undefined"
          filterable
          tag
          placeholder="选择要检验的章节"
          :max-tag-count="1"
        >
          <template #empty>
            <span class="feynman__chapter-empty">
              这本书还没有可选章节，可直接输入主题
            </span>
          </template>
        </NSelect>
      </label>
      <label class="feynman__field">
        <span class="feynman__label">熟练度</span>
        <NSelect
          class="feynman__level"
          v-model:value="levelModel"
          :options="levelOptions"
        />
      </label>
      <label class="feynman__field">
        <span class="feynman__label">AI 性格</span>
        <NSelect
          class="feynman__persona"
          v-model:value="personaModel"
          :options="personaOptions"
        />
      </label>
      <!-- 1.2.1 任务四：双档引导（默认备考复习）+ 需求逐字小字说明。 -->
      <div class="feynman__field">
        <span class="feynman__label">引导档位</span>
        <div class="feynman__guide" role="radiogroup" aria-label="引导档位">
          <button
            v-for="opt in guideOptions"
            :key="opt.value"
            type="button"
            class="feynman__guide-btn"
            :class="{ 'feynman__guide-btn--active': store.guide === opt.value }"
            :data-test="`feynman-guide-${opt.value}`"
            :aria-pressed="store.guide === opt.value"
            @click="guideModel = opt.value"
          >
            {{ opt.label }}
          </button>
        </div>
        <p class="feynman__guide-hint" data-test="feynman-guide-hint">{{ GUIDE_HINT }}</p>
      </div>
      <label class="feynman__field">
        <span class="feynman__label">题数</span>
        <NInputNumber
          class="feynman__count"
          v-model:value="countModel"
          :min="MIN_QUESTIONS"
          :max="MAX_QUESTIONS"
        />
      </label>
      <!-- v1.7 需求6：综合测试切换（视觉突出，与普通费曼区分）。 -->
      <div class="feynman__mode" role="radiogroup" aria-label="测试模式">
        <button
          type="button"
          class="feynman__mode-btn"
          :class="{ 'feynman__mode-btn--active': store.mode === 'single' }"
          data-test="feynman-mode-single"
          @click="onMode('single')"
        >
          单章讲解
        </button>
        <button
          type="button"
          class="feynman__mode-btn feynman__mode-btn--comp"
          :class="{ 'feynman__mode-btn--active': store.mode === 'comprehensive' }"
          data-test="feynman-mode-comp"
          @click="onMode('comprehensive')"
        >
          综合测试
        </button>
      </div>
      <ChapterMultiSelect
        v-if="store.mode === 'comprehensive'"
        v-model="chaptersModel"
      />
      <!-- 1.2.1 任务二：习题章节强触发的拦截提示（开轮前第二道闸）。 -->
      <p v-if="store.error" class="feynman__setup-error" role="alert" data-test="feynman-setup-error">
        {{ store.error }}
      </p>
      <p
        v-if="chapterError"
        class="feynman__chapter-error"
        role="alert"
        data-test="feynman-chapter-error"
      >
        {{ store.mode === "comprehensive" ? "综合测试请至少选择 2 个章节" : "请选择章节" }}
      </p>
      <NButton
        class="feynman__start"
        type="primary"
        @click="onStart"
      >
        开始
      </NButton>

      <!-- 1.2.1 任务六：关闭边栏保留的最近一轮，折叠小抽屉（仅最近一轮）。
           原生 details/summary：键盘可达、零 JS，与站内 callout 同一模式。 -->
      <details
        v-if="store.lastRound && store.lastRound.slug === store.spaceSlug"
        class="feynman__last-round"
        data-test="feynman-last-round"
      >
        <summary class="feynman__last-round-summary" data-test="feynman-last-round-toggle">
          上一轮对话 · {{ store.lastRound.chapter || "未命名章节" }}
        </summary>
        <div class="feynman__last-round-body">
          <div
            v-for="(msg, index) in store.lastRound.history"
            :key="index"
            class="feynman__last-msg"
            :class="msg.role === 'user' ? 'feynman__last-msg--user' : 'feynman__last-msg--ai'"
          >
            <span class="feynman__last-role">{{ msg.role === "user" ? "我" : "AI" }}</span>
            <AiMarkdown v-if="msg.role !== 'user'" :text="msg.content" />
            <p v-else class="feynman__last-text">{{ msg.content }}</p>
          </div>
          <!-- 最后一条助手正文可能尚未进 history（等待讲述时关闭）。 -->
          <div
            v-if="store.lastRound.assistantText && !store.lastRound.history.some((m) => m.role === 'assistant' && m.content === store.lastRound!.assistantText)"
            class="feynman__last-msg feynman__last-msg--ai"
          >
            <span class="feynman__last-role">AI</span>
            <AiMarkdown :text="store.lastRound.assistantText" />
          </div>
          <div v-if="store.lastRound.weaknesses.length" class="feynman__last-closing">
            <h4 class="feynman__last-closing-title">薄弱点清单</h4>
            <ol class="feynman__weak-list">
              <li
                v-for="(item, index) in store.lastRound.weaknesses"
                :key="index"
                class="feynman__weak"
              >
                <div class="feynman__weak-head">
                  <span class="feynman__concept">{{ item.concept_name }}</span>
                  <span class="feynman__severity" :data-severity="item.severity">{{ item.severity }}</span>
                </div>
                <!-- v2.0.1 需求14：AI 产出的证据/建议走 markdown/公式渲染。 -->
                <AiMarkdown class="feynman__evidence" :text="item.evidence" />
                <AiMarkdown class="feynman__suggestion" :text="item.suggestion" />
              </li>
            </ol>
          </div>
          <div v-if="store.lastRound.passed.length" class="feynman__passed">
            <span class="feynman__passed-label">已掌握</span>
            <span v-for="(name, index) in store.lastRound.passed" :key="index" class="feynman__passed-item">
              {{ name }}
            </span>
          </div>
        </div>
      </details>
    </div>

    <!-- 进行中 / 等待讲述 / 收尾：共用一个正文区。 -->
    <template v-else>
      <header class="feynman__head">
        <span class="feynman__progress">{{ store.progressLabel }}</span>
        <!-- v2.0.0：知识点覆盖进度（旧后端无 coverage 事件时不渲染）。 -->
        <span
          v-if="store.coverage !== null"
          class="feynman__coverage"
          data-test="coverage-progress"
          :title="store.coverage.uncovered.length ? `未考重点：${store.coverage.uncovered.join('、')}` : '重点已全部考到'"
        >{{ store.coverageLabel }}</span>
        <span class="feynman__level">{{ LEVEL_LABELS[store.level] }}</span>
        <!-- v1.8（§4.4）：任意进行态可停；轻确认防误触，已答数据照常落库。 -->
        <NPopconfirm
          v-if="store.canStopRound"
          positive-text="停止"
          negative-text="继续"
          @positive-click="store.stopRound()"
        >
          <template #trigger>
            <NButton class="feynman__stop-round" size="tiny" quaternary data-test="stop-round">
              停止本轮费曼
            </NButton>
          </template>
          停止本轮费曼？已答数据会照常保存。
        </NPopconfirm>
        <NButton class="feynman__close" size="tiny" quaternary @click="store.close()">
          关闭
        </NButton>
      </header>

      <div class="feynman__log" role="log" aria-live="polite">
        <!-- v1.8（§4.3）：偏航胶囊——文案照设计文档原文，可手动关闭，主线继续。 -->
        <div
          v-if="store.driftHintVisible"
          class="feynman__drift-pill"
          data-test="drift-pill"
          role="status"
        >
          ⚠ 这个问题有点偏离主线了——先走完原定主线，结束后点树上的 ★ 分叉继续追问它
          <button
            type="button"
            class="feynman__drift-pill-close"
            data-test="drift-pill-close"
            aria-label="关闭提示"
            @click="store.dismissDriftHint()"
          >
            ✕
          </button>
        </div>

        <!-- v1.8（§4.4）：追问态横幅——停止追问回主线，该分叉标已探究。 -->
        <div
          v-if="store.followupActive"
          class="feynman__followup"
          data-test="followup-banner"
        >
          正在追问：{{ store.followupConcept }}
          <NButton size="tiny" quaternary data-test="stop-followup" @click="store.stopFollowup()">
            停止追问
          </NButton>
        </div>
        <!-- 助手本轮的提问或讲解。 -->
        <div v-if="store.assistantText" class="feynman__turn">
          <!-- v1.7 需求4：提问/讲解走 markdown/数学渲染（**加粗**、$公式$）。 -->
          <AiMarkdown :text="store.assistantText" />
          <span
            v-if="busy"
            class="feynman__cursor"
            aria-hidden="true"
          />
        </div>

        <!-- 首字到达前的占位（K2）：出字后即让位给正文，不叠加显示。 -->
        <div v-if="busy && !store.assistantText" class="feynman__queue">
          <span class="feynman__spinner" aria-hidden="true" />
          <span v-if="autoClosing" class="feynman__auto-closing" data-test="auto-closing">
            正在生成本轮收尾清单…
          </span>
          <span v-else>{{ queueText }}</span>
        </div>

        <!-- 思考期提示：明确告诉用户此刻没有请求在跑（A10 的用户可见语义）。 -->
        <p v-if="store.status === 'awaiting'" class="feynman__hint">
          用你自己的话讲，不要背书、不要只丢结论。想好了再提交 —— 这期间不占用 AI 通道。
        </p>

        <!-- D7 收尾清单：四字段逐条展示。 -->
        <div v-if="store.status === 'closed'" class="feynman__closing">
          <h3 class="feynman__closing-title">本章薄弱点清单</h3>
          <p v-if="store.weaknesses.length === 0" class="feynman__empty">
            本轮没有发现薄弱点。
          </p>
          <!-- 1.2（F73）：判正确且复测守住的概念，全对时这里是全部概念。 -->
          <div v-if="store.passed.length > 0" class="feynman__passed">
            <span class="feynman__passed-label">已掌握</span>
            <span
              v-for="(name, index) in store.passed"
              :key="index"
              class="feynman__passed-item"
            >
              {{ name }}
            </span>
          </div>
          <ol v-if="store.weaknesses.length > 0" class="feynman__weak-list">
            <li
              v-for="(item, index) in store.weaknesses"
              :key="index"
              class="feynman__weak"
            >
              <div class="feynman__weak-head">
                <span class="feynman__concept">{{ item.concept_name }}</span>
                <span class="feynman__severity" :data-severity="item.severity">
                  {{ item.severity }}
                </span>
              </div>
              <!-- v2.0.1 需求14：AI 产出的证据/建议走 markdown/公式渲染。 -->
              <AiMarkdown class="feynman__evidence" :text="item.evidence" />
              <AiMarkdown class="feynman__suggestion" :text="item.suggestion" />
            </li>
          </ol>
        </div>

        <!-- D7：解析失败必须显式告知 + 可重试，绝不静默丢弃。 -->
        <div v-if="store.status === 'closing_failed'" class="feynman__closing-failed" role="alert">
          <p class="feynman__failed-text">
            收尾清单没能解析成功，已记录日志。可以重试一次格式纠正。
          </p>
          <NButton
            class="feynman__retry"
            size="small"
            type="primary"
            secondary
            @click="store.retryClosing()"
          >
            重试生成清单
          </NButton>
        </div>

        <!-- 错误态（K4：人话）。 -->
        <div v-if="store.status === 'error'" class="feynman__error" role="alert">
          {{ store.error }}
        </div>
      </div>

      <!-- 讲述输入区：只在等待讲述时出现。 -->
      <div v-if="store.status === 'awaiting'" class="feynman__composer">
        <NInput
          class="feynman__input"
          v-model:value="draft"
          type="textarea"
          :maxlength="FEYNMAN_TEXT_MAX_CHARS"
          :autosize="{ minRows: 2, maxRows: 6 }"
          placeholder="用你自己的话讲讲…（Enter 提交，Shift+Enter 换行）"
          @keydown="onKeydown"
        />
        <div class="feynman__actions">
          <!-- v1.8：收尾自动化——最后一题判定完自动出清单，手动按钮已删。 -->
          <NButton
            class="feynman__submit"
            size="small"
            type="primary"
            :disabled="!canSubmit"
            @click="onSubmit"
          >
            提交讲解
          </NButton>
        </div>
      </div>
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

/* v1.8（§4.3）：偏航胶囊——橙色警示、圆角胶囊、可手动关闭。 */
.feynman__drift-pill {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin: 0 0 10px;
  padding: 8px 12px;
  border: 1px solid rgba(255, 159, 67, 0.55);
  border-radius: 999px;
  background: rgba(255, 159, 67, 0.12);
  color: rgba(255, 159, 67, 0.95);
  font-size: 12px;
  line-height: 1.5;
}
.feynman__drift-pill-close {
  flex: none;
  min-width: 24px;
  min-height: 24px;
  border: none;
  border-radius: 50%;
  background: transparent;
  color: inherit;
  cursor: pointer;
  font-size: 12px;
}
.feynman__drift-pill-close:hover {
  background: rgba(255, 159, 67, 0.2);
}

/* v1.8（§4.4）：追问态横幅——紫调（与树追问连线同色系）。 */
.feynman__followup {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 10px;
  padding: 6px 12px;
  border: 1px solid rgba(155, 107, 255, 0.5);
  border-radius: 10px;
  background: rgba(155, 107, 255, 0.1);
  color: rgba(155, 107, 255, 0.95);
  font-size: 12px;
  font-weight: 600;
}

/* v1.8：停止本轮费曼——红字轻按钮（轻确认在 NPopconfirm）。 */
.feynman__stop-round {
  color: var(--c-danger, #d4380d);
}

/* 1.2.1 任务六：上一轮折叠抽屉（边栏下方，仅最近一轮）。 */
.feynman__last-round {
  margin-top: 4px;
  border: 1px solid var(--c-border);
  border-radius: 10px;
  background: var(--c-bg-sunken);
}
.feynman__last-round-summary {
  padding: 10px 12px;
  min-height: 44px;
  display: flex;
  align-items: center;
  cursor: pointer;
  font-size: 13px;
  font-weight: 600;
  color: var(--c-text-muted);
  user-select: none;
}
.feynman__last-round-summary:hover {
  color: var(--c-text);
}
.feynman__last-round-body {
  padding: 4px 12px 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 40vh;
  overflow-y: auto;
}
.feynman__last-msg {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.feynman__last-role {
  font-size: 11px;
  font-weight: 700;
  color: var(--c-text-faint);
}
.feynman__last-msg--user .feynman__last-role {
  color: var(--c-accent);
}
.feynman__last-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}
.feynman__last-closing-title {
  margin: 0 0 6px;
  font-size: 13px;
  font-weight: 700;
}

/* 1.2.1 任务四：双档引导按钮（与模式切换同形状，触控 ≥36px）。 */
.feynman__guide {
  display: flex;
  gap: 8px;
}
.feynman__guide-btn {
  flex: 1;
  min-height: 36px;
  border: 1px solid var(--c-border);
  border-radius: 8px;
  background: var(--c-bg-sunken);
  color: var(--c-text);
  cursor: pointer;
  font-size: 13px;
}
.feynman__guide-btn--active {
  background: var(--c-accent);
  border-color: var(--c-accent);
  color: #fff;
  font-weight: 600;
}
.feynman__guide-hint {
  margin: 4px 0 0;
  font-size: 11px;
  line-height: 1.5;
  color: var(--c-text-faint);
}

/* 1.2.1 任务二：设置态拦截提示（习题章节等）。 */
.feynman__setup-error {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--c-danger, #d4380d) 10%, transparent);
  color: var(--c-danger, #d4380d);
  font-size: 12px;
  line-height: 1.5;
}

/* v1.2.4：未选章节点「开始」→ 选择框红框高亮 + 内联提示。 */
.feynman__chapter--error :deep(.n-base-selection) {
  --n-border: 1px solid var(--c-danger, #d4380d) !important;
  --n-border-active: 1px solid var(--c-danger, #d4380d) !important;
  --n-border-focus: 1px solid var(--c-danger, #d4380d) !important;
  --n-box-shadow-focus: 0 0 0 2px color-mix(in srgb, var(--c-danger, #d4380d) 20%, transparent) !important;
}

.feynman__chapter-error {
  margin: 0;
  color: var(--c-danger, #d4380d);
  font-size: 12px;
  line-height: 1.5;
}

/* v1.7 需求6：模式切换（综合测试强调色，与普通模式区分）。 */
.feynman__mode {
  display: flex;
  gap: 8px;
}
.feynman__mode-btn {
  flex: 1;
  min-height: 36px;
  border: 1px solid var(--c-border);
  border-radius: 8px;
  background: var(--c-bg-sunken);
  color: var(--c-text);
  cursor: pointer;
  font-size: 13px;
}
.feynman__mode-btn--comp {
  border-color: var(--c-accent);
  color: var(--c-accent);
  font-weight: 600;
}
.feynman__mode-btn--active {
  background: var(--c-accent);
  border-color: var(--c-accent);
  color: #fff;
}

/* v1.8：setup 区自身内滚。外层 pane 是 overflow:hidden，内容超高时
   「开始」按钮排在末尾被硬裁且不可滚——用户选完章节找不到开始按钮。 */
.feynman__setup {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-4);
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

/* 开始按钮吸底：无论滚到哪里都可见可点。 */
.feynman__start {
  position: sticky;
  bottom: 0;
  z-index: 1;
  box-shadow: 0 -8px 16px var(--c-bg);
}

.feynman__lead {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.feynman__field {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

/* 章节下拉的展开动效。
   naive-ui 把菜单渲染到 body 上的 .n-base-select-menu，scoped 选择器管不到它，
   所以这里用 :deep 穿透到控件自身的触发器，菜单本体的入场由下方全局规则负责。 */
.feynman__chapter :deep(.n-base-selection) {
  transition:
    box-shadow 240ms ease,
    border-color 240ms ease;
}

.feynman__chapter :deep(.n-base-selection--active) {
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--c-accent) 16%, transparent);
}

/* 箭头随展开旋转，给出明确的方向反馈。 */
.feynman__chapter :deep(.n-base-suffix__arrow) {
  transition: transform 300ms cubic-bezier(0.22, 1, 0.36, 1);
}

.feynman__chapter :deep(.n-base-selection--active .n-base-suffix__arrow) {
  transform: rotate(180deg);
}

.feynman__chapter-empty {
  display: block;
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-sm);
  color: var(--c-text-faint);
}

.feynman__label {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.feynman__head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-3);
  border-bottom: 1px solid var(--c-border);
  font-size: var(--fs-sm);
}

.feynman__progress {
  font-weight: 600;
}

/* v2.0.0：覆盖进度胶囊——主题变量配色，深浅色/平板自适应。 */
.feynman__coverage {
  padding: 0 var(--sp-2);
  border-radius: 999px;
  border: 1px solid var(--c-border);
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  white-space: nowrap;
}

.feynman__level {
  color: var(--c-text-muted);
}

.feynman__close {
  margin-left: auto;
}

.feynman__log {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.feynman__turn {
  padding: var(--sp-3);
  border-radius: var(--sp-3);
  background: var(--c-bg-sunken);
  line-height: 1.8;
  white-space: pre-wrap;
  word-break: break-word;
  animation: feynman-turn-in 240ms cubic-bezier(0.22, 1, 0.36, 1);
}

@keyframes feynman-turn-in {
  from {
    opacity: 0;
    transform: translateY(8px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .feynman__turn {
    animation: none;
  }
}

.feynman__cursor {
  display: inline-block;
  width: 2px;
  height: 1em;
  margin-left: 2px;
  vertical-align: text-bottom;
  background: currentColor;
  animation: feynman-blink 1s steps(2, start) infinite;
}

@keyframes feynman-blink {
  to {
    visibility: hidden;
  }
}

.feynman__queue {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.feynman__spinner {
  width: 14px;
  height: 14px;
  border: 2px solid var(--c-border);
  border-top-color: var(--c-text-muted);
  border-radius: 50%;
  animation: feynman-spin 0.8s linear infinite;
}

@keyframes feynman-spin {
  to {
    transform: rotate(360deg);
  }
}

.feynman__hint {
  margin: 0;
  color: var(--c-text-faint);
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.feynman__closing-title {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-md);
}

.feynman__weak-list {
  margin: 0;
  padding-left: var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.feynman__weak-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.feynman__concept {
  font-weight: 600;
}

.feynman__severity {
  padding: 0 var(--sp-2);
  border-radius: var(--sp-2);
  background: var(--c-bg-elev);
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.feynman__evidence,
.feynman__suggestion {
  margin: var(--sp-1) 0 0;
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.feynman__suggestion {
  color: var(--c-text-muted);
}

.feynman__empty {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.feynman__passed {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  margin-top: var(--sp-2);
}

.feynman__passed-label {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.feynman__passed-item {
  padding: 0 var(--sp-2);
  border-radius: var(--sp-2);
  background: var(--c-bg-elev);
  font-size: var(--fs-xs);
  color: var(--c-success, var(--c-text));
}

.feynman__closing-failed,
.feynman__error {
  padding: var(--sp-3);
  border-radius: var(--sp-3);
  background: var(--c-bg-elev);
  color: var(--c-danger);
  font-size: var(--fs-sm);
}

.feynman__failed-text {
  margin: 0 0 var(--sp-2);
}

.feynman__composer {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3);
  border-top: 1px solid var(--c-border);
}

.feynman__actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-2);
}

@media (pointer: coarse) {
  .feynman__actions :deep(button) {
    min-height: 44px;
  }
}
</style>
