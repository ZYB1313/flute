<script setup lang="ts">
/**
 * AI 坞站（K5）：把问答、费曼、命题三个面板接到页面上，并按视口切换形态。
 *
 * 为什么需要这一层
 * --------------
 * 改造前 `AiPanel.vue` 与 `QuizModal.vue` **从未被任何页面挂载**（只有测试
 * 在 mount 它们）。也就是说普通问答与命题测验在真实页面上根本打不开 ——
 * 门禁三要求「小屏下命题浮窗与费曼面板均可完整操作一轮」，前提就是它们先
 * 得能打开。费曼虽有手写右栏，但引用了不存在的 `--header-h` 令牌。
 *
 * 形态切换（K5）
 * ------------
 * * 宽屏：右侧固定栏，问答与费曼可并存于同一栏（切换标签），命题走居中 modal
 *   —— 这是 E1 明确要求的形态，不能在宽屏上擅自改成抽屉。
 * * 小屏（isCompact）：三者统一变成**底部抽屉**；命题用全屏模式，
 *   因为 4 题逐屏 + 提交按钮在 82vh 里会被键盘挤掉。
 *
 * 关闭语义不变
 * ------------
 * 抽屉的关闭一律转发到各 store 自己的 close/reset —— 中止在途请求的责任
 * 仍在 store 里（A10 的槽位释放依赖它），坞站只管容器开合。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue";

import AiPanel from "@/components/ai/AiPanel.vue";
import FeynmanPanel from "@/components/ai/FeynmanPanel.vue";
import FeynmanTree, { type FeynmanTreeNodeData } from "@/components/ai/FeynmanTree.vue";
import QuizModal from "@/components/ai/QuizModal.vue";
import BottomSheet from "@/components/common/BottomSheet.vue";
import { useViewport } from "@/composables/useViewport";
import { useAiStore } from "@/stores/ai";
import { useFeynmanStore } from "@/stores/feynman";
import { useQuizStore } from "@/stores/quiz";
import { useUiStore } from "@/stores/ui";

const props = defineProps<{
  /** 当前书 slug；为空时坞站不显示入口（没进书就没有可问的内容）。 */
  slug: string;
  /** 当前章节，供费曼与命题预填。 */
  chapter?: string;
}>();

const { isCompact, isNarrow } = useViewport();
const ai = useAiStore();
const feynman = useFeynmanStore();
const quiz = useQuizStore();
const ui = useUiStore();

/** 坞站是否展开（宽屏右栏 / 小屏底部抽屉共用这一个开关）。 */
const open = ref(false);

// 1.2.1 任务七：宽屏右栏展开时主区让位（padding-right），笔记不被遮挡。
// 小屏底部抽屉天然全宽覆盖，无让位语义，旗标保持 false。
watch(
  [open, isCompact],
  ([isOpen, compact]) => {
    ui.setAiRailOpen(isOpen && !compact);
  },
  { immediate: true },
);
onBeforeUnmount(() => ui.setAiRailOpen(false));
/** 当前标签页。 */
const tab = ref<"chat" | "feynman">("chat");

/** 命题浮窗独立于坞站：E1 要求它是居中 modal，不是右栏的一个标签。 */
const quizOpen = computed(() => quiz.status !== "idle");

const title = computed(() => (tab.value === "chat" ? "AI 问答" : "费曼讲解"));

/** 打开坞站并切到指定标签。 */
function openTab(next: "chat" | "feynman"): void {
  tab.value = next;
  open.value = true;
  if (next === "chat") {
    ai.setSpace(props.slug);
    ai.setMode("chat");
  } else {
    feynman.open(props.slug, props.chapter ?? "");
  }
}

/** 打开命题浮窗（E1）。 */
function openQuiz(): void {
  quiz.open(props.slug, props.chapter ?? "");
}

function onSheetToggle(value: boolean): void {
  open.value = value;
  if (!value) {
    // 关抽屉即中断本轮：费曼的 close 会真 abort 在途请求并释放在途计数（A10）。
    feynman.close();
  }
}

function onQuizClose(): void {
  quiz.close();
}

// 费曼自身进入 idle（面板内点了关闭）时，把容器也收起，避免留一个空壳。
watch(
  () => feynman.status,
  (next) => {
    if (next === "idle" && tab.value === "feynman" && open.value) open.value = false;
  },
);

// 换书时收起并复位，防止上一本书的会话串到新书（C4 / H1）。
watch(
  () => props.slug,
  () => {
    open.value = false;
    feynman.close();
  },
);

/**
 * v1.8：对话树浮窗是否该出现——费曼标签开着且本轮已开跑（setup/idle 无轨迹）。
 * 宽屏悬浮笔记区上方（FeynmanTree 自带 fixed 液态玻璃）；≤900 抽屉内全屏覆盖。
 */
const treeActive = computed(
  () =>
    open.value &&
    tab.value === "feynman" &&
    feynman.status !== "idle" &&
    feynman.status !== "setup",
);

// ≤640 默认收起为角标（44px 命中区），点开才展开全屏树。
watch(
  isNarrow,
  (narrow) => {
    if (narrow) feynman.toggleTree(false);
  },
  { immediate: true },
);

/** 点 ★ 分叉（v1.8 §4.3）：恢复分叉时刻语境进入追问态，不占主题额度。 */
function onTreeFork(node: FeynmanTreeNodeData): void {
  feynman.startFollowup(node);
}

defineExpose({ openTab, openQuiz, open });
</script>

<template>
  <div class="ai-dock">
    <!-- 入口条：三个按钮，触控区由 base.css 的 coarse 基线保证 ≥44px。 -->
    <div class="ai-dock__launchers">
      <button
        class="ai-dock__launch"
        type="button"
        data-test="dock-chat"
        :disabled="!slug"
        @click="openTab('chat')"
      >
        <span class="ai-dock__launch-mark" aria-hidden="true">问</span> AI 问答
      </button>
      <button
        class="ai-dock__launch"
        type="button"
        data-test="dock-feynman"
        :disabled="!slug"
        @click="openTab('feynman')"
      >
        <span class="ai-dock__launch-mark" aria-hidden="true">讲</span> 费曼讲解
      </button>
      <button
        class="ai-dock__launch"
        type="button"
        data-test="dock-quiz"
        :disabled="!slug"
        @click="openQuiz"
      >
        <span class="ai-dock__launch-mark" aria-hidden="true">测</span> 命题测验
      </button>
    </div>

    <!-- 小屏：底部抽屉。安全区与滚动锁由 BottomSheet 统一处理。 -->
    <BottomSheet
      v-if="isCompact"
      :open="open"
      :title="title"
      max-height="88vh"
      test-id="ai-sheet"
      @update:open="onSheetToggle"
    >
      <div class="ai-dock__tabs" role="tablist">
        <button
          type="button"
          role="tab"
          class="ai-dock__tab"
          :class="{ 'ai-dock__tab--on': tab === 'chat' }"
          :aria-selected="tab === 'chat'"
          data-test="dock-tab-chat"
          @click="openTab('chat')"
        >
          问答
        </button>
        <button
          type="button"
          role="tab"
          class="ai-dock__tab"
          :class="{ 'ai-dock__tab--on': tab === 'feynman' }"
          :aria-selected="tab === 'feynman'"
          data-test="dock-tab-feynman"
          @click="openTab('feynman')"
        >
          费曼
        </button>
      </div>
      <div class="ai-dock__pane">
        <AiPanel v-if="tab === 'chat'" />
        <FeynmanPanel v-else />
        <!-- v1.8：≤900 抽屉内全屏树覆盖层；收起留角标入口。 -->
        <FeynmanTree
          v-if="treeActive && feynman.treeVisible"
          :nodes="feynman.treeNodes"
          :chapter="feynman.chapter"
          expanded
          @toggle="feynman.toggleTree"
          @fork="onTreeFork"
        />
        <button
          v-else-if="treeActive"
          type="button"
          class="ai-dock__tree-launch ai-dock__tree-launch--sheet"
          data-test="tree-launch"
          aria-label="展开对话树"
          @click="feynman.toggleTree(true)"
        >
          🌳<span v-if="feynman.forkCount > 0" class="ai-dock__tree-badge">★{{ feynman.forkCount }}</span>
        </button>
      </div>
    </BottomSheet>

    <!-- 宽屏：右侧固定栏。用真实令牌 --h-header，不再引用不存在的 --header-h。
         v1.8：滑入/滑出过渡，取代 v-if 硬切。 -->
    <Transition v-else name="dock-rail">
      <aside v-if="open" class="ai-dock__rail" data-test="ai-rail" aria-label="AI 助手">
      <div class="ai-dock__rail-head">
        <div class="ai-dock__tabs" role="tablist">
          <button
            type="button"
            role="tab"
            class="ai-dock__tab"
            :class="{ 'ai-dock__tab--on': tab === 'chat' }"
            :aria-selected="tab === 'chat'"
            data-test="dock-tab-chat"
            @click="openTab('chat')"
          >
            问答
          </button>
          <button
            type="button"
            role="tab"
            class="ai-dock__tab"
            :class="{ 'ai-dock__tab--on': tab === 'feynman' }"
            :aria-selected="tab === 'feynman'"
            data-test="dock-tab-feynman"
            @click="openTab('feynman')"
          >
            费曼
          </button>
        </div>
        <button
          class="ai-dock__rail-close"
          type="button"
          data-test="dock-rail-close"
          aria-label="收起助手"
          @click="onSheetToggle(false)"
        >
          ✕
        </button>
      </div>
      <div class="ai-dock__pane">
        <AiPanel v-if="tab === 'chat'" />
        <FeynmanPanel v-else />
      </div>
      </aside>
    </Transition>

    <!-- v1.8：宽屏树浮窗——悬浮笔记区上方（组件 fixed 液态玻璃），不挤压布局。
         收起后留明显角标入口（带 ★ 分叉数徽标）。 -->
    <template v-if="!isCompact && treeActive">
      <FeynmanTree
        v-if="feynman.treeVisible"
        :nodes="feynman.treeNodes"
        :chapter="feynman.chapter"
        @toggle="feynman.toggleTree"
        @fork="onTreeFork"
      />
      <button
        v-else
        type="button"
        class="ai-dock__tree-launch"
        data-test="tree-launch"
        aria-label="展开对话树"
        @click="feynman.toggleTree(true)"
      >
        🌳 对话树<span v-if="feynman.forkCount > 0" class="ai-dock__tree-badge">★{{ feynman.forkCount }}</span>
      </button>
    </template>

    <!-- 命题：小屏全屏抽屉，宽屏保持 E1 要求的居中 modal（组件自带样式）。 -->
    <BottomSheet
      v-if="isCompact && quizOpen"
      :open="true"
      title="命题测验"
      fullscreen
      test-id="quiz-sheet"
      @update:open="onQuizClose"
    >
      <div class="ai-dock__pane ai-dock__pane--quiz">
        <QuizModal @close="onQuizClose" />
      </div>
    </BottomSheet>
    <!-- 1.2.1 需求5：宽屏入场过渡（遮罩淡入+面板上浮缩放），取代 v-if 硬切。 -->
    <Transition v-else name="quiz-pop" appear>
      <QuizModal v-if="quizOpen" @close="onQuizClose" />
    </Transition>
  </div>
</template>

<style scoped>
/* 1.2.1 需求5：命题浮窗入场——遮罩淡入、面板微缩放上浮，关闭时快速淡出。 */
.quiz-pop-enter-active {
  transition: opacity 240ms cubic-bezier(0.25, 1, 0.35, 1);
}
.quiz-pop-leave-active {
  transition: opacity 160ms ease;
}
.quiz-pop-enter-from,
.quiz-pop-leave-to {
  opacity: 0;
}
.quiz-pop-enter-active :deep(.quiz-modal__header),
.quiz-pop-enter-active :deep(.quiz-modal__body) {
  animation: quiz-pop-rise 260ms cubic-bezier(0.22, 1, 0.36, 1);
}
@keyframes quiz-pop-rise {
  from {
    opacity: 0;
    transform: translateY(14px) scale(0.96);
  }
}
@media (prefers-reduced-motion: reduce) {
  .quiz-pop-enter-active,
  .quiz-pop-leave-active {
    transition-duration: 1ms;
  }
  .quiz-pop-enter-active :deep(.quiz-modal__header),
  .quiz-pop-enter-active :deep(.quiz-modal__body) {
    animation: none;
  }
}

.ai-dock__launchers {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.ai-dock__launch {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  min-height: 44px;
  padding: 0 var(--sp-3);
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--c-text);
  cursor: pointer;
  background: var(--c-bg-elev);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
}

.ai-dock__launch {
  transition:
    border-color 220ms ease,
    background-color 220ms ease,
    transform 300ms cubic-bezier(0.22, 1, 0.36, 1);
}

.ai-dock__launch:hover:not(:disabled) {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
  transform: translateY(-1px);
}

/* 文本标签取代 emoji：单字方块，继承主题色，跨平台一致。 */
.ai-dock__launch-mark {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  border-radius: 6px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: var(--fs-xs);
  font-weight: 680;
  line-height: 1;
}

.ai-dock__launch:disabled .ai-dock__launch-mark {
  background: var(--c-bg-sunken);
  color: var(--c-text-faint);
}

.ai-dock__launch:disabled {
  color: var(--c-text-faint);
  cursor: not-allowed;
}

.ai-dock__tabs {
  flex: none;
  display: flex;
  gap: var(--sp-1);
  padding: var(--sp-2) var(--sp-3) 0;
}

.ai-dock__tab {
  min-height: 44px;
  padding: 0 var(--sp-4);
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  cursor: pointer;
  background: transparent;
  border: none;
  border-bottom: 2px solid transparent;
}

.ai-dock__tab--on {
  color: var(--c-accent);
  border-bottom-color: var(--c-accent);
  font-weight: 600;
}

/* 面板自己负责内滚，这里只给它一个有界高度。
   v1.8：relative 作为抽屉内全屏树覆盖层的定位上下文。 */
.ai-dock__pane {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.ai-dock__pane > :deep(*) {
  flex: 1;
  min-height: 0;
}

/* 命题组件自带 fixed inset:0 的 modal 壳；放进抽屉时要把那层壳中和掉，
   否则它会在抽屉里再铺满整个视口，把抽屉标题与关闭按钮盖住。 */
.ai-dock__pane--quiz > :deep(.quiz-modal) {
  position: static;
  inset: auto;
  height: 100%;
  background: transparent;
}

.ai-dock__rail {
  position: fixed;
  top: var(--h-header);
  right: 0;
  bottom: 0;
  z-index: var(--z-drawer);
  display: flex;
  flex-direction: column;
  /* 1.2.1 任务七：加宽（420→clamp(420,42vw,560)）；主区同步让位不遮挡笔记。 */
  width: min(var(--w-ai-rail), 100vw);
  background: var(--c-bg-elev);
  border-left: 1px solid var(--c-border);
  box-shadow: -6px 0 24px rgb(0 0 0 / 12%);
}

.ai-dock__rail-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--c-border);
}

.ai-dock__rail-close {
  display: grid;
  place-items: center;
  width: 44px;
  height: 44px;
  margin-right: var(--sp-2);
  font-size: var(--fs-md);
  color: var(--c-text-muted);
  cursor: pointer;
  background: transparent;
  border: none;
  border-radius: var(--r-sm);
}

.ai-dock__rail-close:hover {
  color: var(--c-text);
  background: var(--c-bg-hover);
}

/* v1.8：右栏滑入/滑出（宽屏）；小屏走 BottomSheet 自带 rise 动效。 */
.dock-rail-enter-active,
.dock-rail-leave-active {
  transition:
    transform 300ms cubic-bezier(0.22, 1, 0.36, 1),
    opacity 240ms ease;
}

.dock-rail-enter-from,
.dock-rail-leave-to {
  transform: translateX(28px);
  opacity: 0;
}

@media (prefers-reduced-motion: reduce) {
  .dock-rail-enter-active,
  .dock-rail-leave-active {
    transition: none;
  }
}

/* v1.8：树收起态的明显入口（宽屏浮角标；≤640 保证 44px 命中区）。 */
.ai-dock__tree-launch {
  position: fixed;
  top: 84px;
  right: calc(var(--w-ai-rail, 480px) + 12px);
  z-index: var(--z-drawer, 40);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 44px;
  min-height: 44px;
  padding: 8px 14px;
  font-size: 13px;
  color: var(--c-text, #e8ecf6);
  cursor: pointer;
  border: 1px solid rgb(255 255 255 / 14%);
  border-radius: 14px;
  background: rgb(15 19 33 / 55%);
  backdrop-filter: blur(28px) saturate(1.6);
  box-shadow: 0 8px 24px rgb(0 0 0 / 30%);
}

/* 抽屉内角标：贴 pane 右上，不遮正文。 */
.ai-dock__tree-launch--sheet {
  position: absolute;
  top: 8px;
  right: 8px;
}

.ai-dock__tree-badge {
  padding: 1px 7px;
  font-size: 11px;
  color: #ffd76a;
  border: 1px solid rgb(255 215 106 / 45%);
  border-radius: 999px;
}
</style>