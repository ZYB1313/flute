<script setup lang="ts">
/**
 * AI 胶囊（v2.0.0 视觉重塑）：笔记阅读时页面底端常驻的液态玻璃输入对话框。
 *
 * 为什么是「胶囊 + 模式抽屉」而不是直接一个输入框
 * --------------------------------------------
 * 平台从「资料平台」转向「AI 功能为导向」，但笔记可读性是第一约束：
 * 对话内容以半透明气泡浮在笔记上方，并按消息年龄渐变渐隐（mask-image +
 * 逐条 opacity），读者视线扫过气泡仍能读到底下的正文。胶囊本体是长条
 * 胶囊形，液态玻璃配方沿用项目既有 blur(28px) saturate(1.6)。
 *
 * 模式闸（用户明确要求）
 * --------------------
 * 未选择模式时输入框禁用（placeholder「请先选择模式」）；点击胶囊上方拉出
 * 抽屉「请任意调用一个模式」：问答 / 命题测验 / 费曼模式。选定后胶囊最前边
 * 出现 skill 式小胶囊（chip）标注当前模式，chip 可点击重开抽屉换模式。
 * 命题测验走既有全屏浮窗（quiz.open），答题在浮窗内，胶囊输入保持禁用。
 *
 * 与既有 AiDock 的关系
 * ------------------
 * AiDock 的三按钮与右栏/抽屉容器原样保留（既有测试与完整面板依赖它们）；
 * 胶囊是新增的主入口。气泡点击展开完整面板时只写 ui.aiRailOpen 旗标并广播
 * `kbsite:capsule-open-panel` 事件，由 DocView 里的 AiDock 真正开容器——
 * 不直接改 AiDock 逻辑，避免两份容器状态打架。
 *
 * 本组件刻意不用 naive-ui：纯 HTML/CSS + 既有 store，测试无需 mock 工厂连锁。
 */
import { Transition, computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import { useViewport } from "@/composables/useViewport";
import { useAiStore } from "@/stores/ai";
import { useFeynmanStore } from "@/stores/feynman";
import { useQuizStore } from "@/stores/quiz";
import { useUiStore } from "@/stores/ui";

const props = defineProps<{
  /** 当前书 slug；为空时胶囊不显示（没进书就没有可问的内容）。 */
  slug: string;
}>();

const { isCompact, isNarrow } = useViewport();
const ai = useAiStore();
const feynman = useFeynmanStore();
const quiz = useQuizStore();
const ui = useUiStore();

/** 当前选定的模式；null = 未选（输入闸关闭）。 */
const mode = ref<"chat" | "feynman" | "quiz" | null>(null);
/** 模式抽屉开合。 */
const drawerOpen = ref(false);
/** 问答气泡是否由用户手动收起（只影响气泡显示，不改当前模式/输入）。 */
const bubblesCollapsed = ref(false);
/** 胶囊本地输入（问答/费曼共用；各 store 的草稿仍由各自面板维护）。 */
const text = ref("");
/** 章节提示：DocView 广播当前章节，供费曼/命题预填。 */
const chapterHint = ref("");
const inputRef = ref<HTMLInputElement | null>(null);

const CHIP_LABEL: Record<"chat" | "feynman" | "quiz", string> = {
  chat: "问答",
  feynman: "费曼模式",
  quiz: "命题测验",
};

const chipLabel = computed(() => (mode.value ? CHIP_LABEL[mode.value] : ""));

/**
 * AI 边栏/底部抽屉是否展开（V2.0.1 需求10）。
 * AiDock 在 open 变化（含小屏抽屉）时广播此旗标；宽屏另由 ui.aiRailOpen 表达。
 * 胶囊据此渐隐收起，边栏关闭后渐显返回。
 */
const dockOpen = ref(false);

/** 收起胶囊条与气泡：边栏/抽屉开着，或用户点气泡展开了完整面板。 */
const capsuleRetracted = ref(false);

/** 胶囊条是否隐藏（渐隐收起后不占交互）。 */
const barHidden = computed(() => dockOpen.value || ui.aiRailOpen || capsuleRetracted.value);

/** 气泡浮层是否渲染（可见且未收起）。 */
const showBubbles = computed(
  () =>
    bubblesVisible.value &&
    !capsuleRetracted.value &&
    !dockOpen.value &&
    !(mode.value === "chat" && bubblesCollapsed.value),
);

/** 命题会话是否存在（无论浮窗是否隐藏）——决定「答题窗口」按钮显隐（需求7）。 */
const quizSessionActive = computed(
  () => quiz.status !== "idle" || quiz.questions.length > 0,
);

/** 是否存在可恢复的费曼轮次（需求10，B 组契约已落地）。 */
const feynmanResumable = computed(() => feynman.hasResumableRound);

/** 边栏关闭后是否展示「回到费曼模式」按钮。 */
const showResumeFeynman = computed(
  () => !barHidden.value && mode.value === "feynman" && feynmanResumable.value,
);

/** 费曼是否已开轮（setup/idle 之外才算有会话）。 */
const feynmanActive = computed(
  () =>
    feynman.status !== "idle" &&
    feynman.status !== "setup" &&
    feynman.spaceSlug === props.slug,
);

/** 问答是否有历史（含流式中的占位）。 */
const chatActive = computed(() => ai.messages.length > 0 && ai.spaceSlug === props.slug);

/** 输入是否可用：选了问答/费曼、且当前没有流在跑。 */
const busy = computed(() => {
  if (mode.value === "chat") {
    return ai.status === "streaming" || ai.status === "queued";
  }
  if (mode.value === "feynman") {
    return feynman.inFlight || feynman.status === "streaming";
  }
  return false;
});

const canInput = computed(() => {
  if (!props.slug || mode.value === null || mode.value === "quiz") return false;
  return !busy.value;
});

const placeholder = computed(() => {
  if (mode.value === null) return "请先选择模式";
  if (mode.value === "quiz") return "命题测验请在浮窗内作答";
  if (mode.value === "feynman") {
    if (!feynmanActive.value) return "输入任意内容，开启费曼讲解";
    if (feynman.status === "awaiting") return "用自己的话讲一讲…";
    return "费曼本轮进行中…";
  }
  return "向 AI 提问，回车发送";
});

/** 气泡浮层可见：有对话内容且对应模式会话属于当前书。 */
const bubblesVisible = computed(() => {
  if (mode.value === "chat") return chatActive.value;
  if (mode.value === "feynman") return feynmanActive.value && feynmanBubbles.value.length > 0;
  return false;
});

interface Bubble {
  role: "user" | "assistant";
  content: string;
}

/** 费曼历史 + 当前助手正文映射成气泡（收尾清单不在胶囊里展开，去完整面板看）。 */
const feynmanBubbles = computed<Bubble[]>(() => {
  const items: Bubble[] = feynman.history
    .filter((m) => m.content.trim() !== "")
    .map((m) => ({
      role: m.role === "user" ? "user" : "assistant",
      content: m.content,
    }));
  if (feynman.assistantText.trim() !== "") {
    items.push({ role: "assistant", content: feynman.assistantText });
  }
  return items;
});

/** 当前模式最近 6 条气泡（旧消息渐隐，最新一条最清晰）。 */
const bubbles = computed<Bubble[]>(() => {
  const source = mode.value === "feynman" ? feynmanBubbles.value : ai.messages;
  return source
    .filter((m) => m.content.trim() !== "")
    .slice(-6)
    .map((m) => ({ role: m.role === "user" ? "user" : "assistant", content: m.content }));
});

const canToggleBubbles = computed(
  () =>
    mode.value === "chat" &&
    chatActive.value &&
    bubbles.value.length > 0 &&
    !barHidden.value,
);
const bubblesToggleLabel = computed(() => (bubblesCollapsed.value ? "展开" : "收起"));

/** 按年龄的透明度：最新 1.0，越旧越淡（渐变渐隐的第一层）。 */
function bubbleOpacity(index: number): number {
  const age = bubbles.value.length - 1 - index;
  return Math.max(0.3, 1 - age * 0.16);
}

function toggleDrawer(): void {
  drawerOpen.value = !drawerOpen.value;
}

function toggleBubbles(): void {
  if (!canToggleBubbles.value) return;
  bubblesCollapsed.value = !bubblesCollapsed.value;
}

function onCapsuleClick(): void {
  // 未选模式：点胶囊任意处拉抽屉；已选模式：聚焦输入（chip 单独处理换模式）。
  if (mode.value === null) {
    drawerOpen.value = true;
    return;
  }
  if (canInput.value) inputRef.value?.focus();
}

/** 选定模式并接通对应 store（只调既有 action，不改 store 逻辑）。 */
function selectMode(next: "chat" | "feynman" | "quiz"): void {
  const prev = mode.value;
  // 需求9：切换模式即叫停被放弃模式的在途 SSE，避免旧流继续排队输出。
  // ai.cancel / feynman.close / quiz.reset 都会真 abort 底层 fetch（释放通道槽）。
  if (prev && prev !== next) {
    if (prev === "chat") ai.cancel();
    if (prev === "feynman") feynman.close();
    // quiz.close 在 V2.0.1 已改为「只隐藏」；放弃命题模式必须 reset 真中止。
    if (prev === "quiz") quiz.reset();
  }
  mode.value = next;
  drawerOpen.value = false;
  bubblesCollapsed.value = false;
  text.value = "";
  capsuleRetracted.value = false;
  if (next === "chat") {
    ai.setSpace(props.slug);
    ai.setMode("chat");
    void inputRef.value?.focus();
    return;
  }
  if (next === "feynman") {
    // 已有属于本书的会话则沿用；否则进 setup（首次输入触发 start 默认参数）。
    if (!feynmanActive.value) {
      feynman.open(props.slug, chapterHint.value);
    }
    // 需求10：选费曼即展开费曼边栏（沿用 openTab 通路），胶囊条随之渐隐收起。
    expandPanel("feynman");
    return;
  }
  // 命题测验：既有全屏浮窗，答题在浮窗内。
  quiz.open(props.slug, chapterHint.value);
}

/** 发送：问答走 ai.send；费曼 setup 态首输开轮，awaiting 态提交讲述。 */
async function submit(): Promise<void> {
  const value = text.value.trim();
  if (!value || !canInput.value) return;
  if (mode.value === "chat") {
    ai.setInput(value);
    text.value = "";
    await ai.send();
    return;
  }
  if (mode.value === "feynman") {
    if (!feynmanActive.value) {
      // 首次输入：默认参数开轮（章节取当前笔记；无章节时提示去完整面板配置）。
      if (chapterHint.value.trim() === "") {
        feynman.open(props.slug, "");
        return;
      }
      text.value = "";
      await feynman.start();
      return;
    }
    if (feynman.status === "awaiting") {
      text.value = "";
      await feynman.submitAnswer(value);
    }
  }
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    void submit();
  }
}

/** 展开完整面板（广播给 DocView 的 AiDock，旗标供布局让位）。 */
function expandPanel(tab?: "chat" | "feynman"): void {
  const target = tab ?? (mode.value === "feynman" ? "feynman" : "chat");
  // 抽屉锚定在输入条上；输入条收起后若抽屉还开着，会留下没有锚点的浮层。
  drawerOpen.value = false;
  // 需求4/10：展开边栏时气泡层与胶囊条都以渐隐动画收起，收起后不占交互。
  capsuleRetracted.value = true;
  ui.setAiRailOpen(!isCompact.value);
  window.dispatchEvent(new CustomEvent("kbsite:capsule-open-panel", { detail: { tab: target } }));
}

/** 需求7：命题会话存在时点「答题窗口」→ 重新显示命题浮窗（B 组契约 showWindow）。 */
function openQuizWindow(): void {
  quiz.showWindow();
}

/** 需求10：关闭费曼边栏后点「回到费曼模式」→ 恢复轮次并重新展开边栏。
 *  resumeRound 内部广播 kbsite:capsule-open-panel 重开边栏（既有通路），
 *  这里只同步模式 chip 与胶囊收起态，不再重复广播。 */
function resumeFeynman(): void {
  mode.value = "feynman";
  capsuleRetracted.value = true;
  ui.setAiRailOpen(!isCompact.value);
  feynman.resumeRound();
}

/** AiDock 广播的容器开合：开着→胶囊渐隐收起；关闭→渐显返回。 */
function onDockOpen(event: Event): void {
  const detail = (event as CustomEvent<{ open?: boolean }>).detail;
  dockOpen.value = detail?.open === true;
  if (!dockOpen.value) capsuleRetracted.value = false;
}

/** 抽屉外点击收起（不铺遮罩，不吞笔记区的滚动与点击）。 */
function onDocumentPointerDown(event: PointerEvent): void {
  if (!drawerOpen.value) return;
  const target = event.target as HTMLElement | null;
  if (target?.closest(".ai-capsule")) return;
  drawerOpen.value = false;
}

function onChapterHint(event: Event): void {
  const detail = (event as CustomEvent<{ chapter?: string }>).detail;
  if (detail && typeof detail.chapter === "string") {
    chapterHint.value = detail.chapter;
  }
}

// 换书：复位模式闸与输入，防止上一本书的会话串到新书（C4 / H1 精神）。
watch(
  () => props.slug,
  () => {
    // 需求9：切书即叫停旧书在途 SSE（ai/feynman/quiz 各自真 abort）。
    // quiz.close 在 V2.0.1 已改为「只隐藏」，切书必须 reset（真中止+清缓存）。
    ai.cancel();
    feynman.close();
    quiz.reset();
    mode.value = null;
    drawerOpen.value = false;
    bubblesCollapsed.value = false;
    text.value = "";
    capsuleRetracted.value = false;
    dockOpen.value = false;
  },
);

// 命题浮窗关闭后 chip 保留（用户可再次点开），但输入闸不变。

onMounted(() => {
  document.addEventListener("pointerdown", onDocumentPointerDown);
  window.addEventListener("kbsite:doc-chapter", onChapterHint);
  window.addEventListener("kbsite:dock-open", onDockOpen);
});

onBeforeUnmount(() => {
  document.removeEventListener("pointerdown", onDocumentPointerDown);
  window.removeEventListener("kbsite:doc-chapter", onChapterHint);
  window.removeEventListener("kbsite:dock-open", onDockOpen);
});

defineExpose({ mode, drawerOpen, selectMode, submit, expandPanel, openQuizWindow, resumeFeynman });
</script>

<template>
  <div
    v-if="slug"
    class="ai-capsule"
    :class="{ 'ai-capsule--compact': isCompact, 'ai-capsule--narrow': isNarrow }"
    data-test="ai-capsule"
  >
    <!-- 对话气泡：半透明玻璃 + 顶部小条渐隐，可上下滚动（需求4）。
         展开完整面板时整层以渐隐+下移动画收起，收起后不占交互。 -->
    <Transition name="capsule-fade">
      <div
        v-if="showBubbles"
        id="ai-capsule-bubbles"
        class="ai-capsule__bubbles"
        data-test="capsule-bubbles"
        aria-live="polite"
      >
        <button
          v-for="(bubble, i) in bubbles"
          :key="`${i}-${bubble.role}`"
          type="button"
          class="ai-capsule__bubble"
          :class="`ai-capsule__bubble--${bubble.role}`"
          :style="{ opacity: bubbleOpacity(i) }"
          :data-test="`capsule-bubble-${bubble.role}`"
          :title="bubble.content"
          @click="expandPanel()"
        >
          <span class="ai-capsule__bubble-role">{{ bubble.role === "user" ? "我" : "AI" }}</span>
          <!-- V2.0.1 需求5：助手气泡走统一渲染管线（markdown+KaTeX+净化）；
               用户输入与面板同纪律保持纯文本。内层限高截断（无独立滚动器），
               滚轮直达外层历史滚动；点击气泡展开完整面板看全文。 -->
          <AiMarkdown
            v-if="bubble.role === 'assistant'"
            class="ai-capsule__bubble-text"
            :text="bubble.content"
          />
          <span v-else class="ai-capsule__bubble-text ai-capsule__bubble-text--plain">{{
            bubble.content
          }}</span>
        </button>
      </div>
    </Transition>

    <!-- 输入锚点：模式抽屉与输入条共用同一 relative 包裹层。
         抽屉的 bottom:100% + var(--sp-2) 始终落在输入条上方 8px，
         不再以含气泡列表的整个胶囊为锚点（气泡多时不会飘到顶部）。 -->
    <div class="ai-capsule__composer">
      <!-- 模式抽屉：输入条上方拉出，不铺遮罩。 -->
      <Transition name="capsule-drawer">
        <div
          v-if="drawerOpen"
          class="ai-capsule__drawer"
          data-test="capsule-drawer"
          role="dialog"
          aria-label="请任意调用一个模式"
        >
          <p class="ai-capsule__drawer-title">请任意调用一个模式</p>
          <div class="ai-capsule__modes">
            <button
              type="button"
              class="ai-capsule__mode"
              data-test="capsule-mode-chat"
              @click="selectMode('chat')"
            >
              <span class="ai-capsule__mode-mark" aria-hidden="true">问</span>
              <span class="ai-capsule__mode-name">问答</span>
              <span class="ai-capsule__mode-desc">针对本书内容自由提问</span>
            </button>
            <button
              type="button"
              class="ai-capsule__mode"
              data-test="capsule-mode-quiz"
              @click="selectMode('quiz')"
            >
              <span class="ai-capsule__mode-mark" aria-hidden="true">测</span>
              <span class="ai-capsule__mode-name">命题测验</span>
              <span class="ai-capsule__mode-desc">AI 命题，浮窗内逐题作答</span>
            </button>
            <button
              type="button"
              class="ai-capsule__mode"
              data-test="capsule-mode-feynman"
              @click="selectMode('feynman')"
            >
              <span class="ai-capsule__mode-mark" aria-hidden="true">讲</span>
              <span class="ai-capsule__mode-name">费曼模式</span>
              <span class="ai-capsule__mode-desc">你来讲，AI 追问找薄弱点</span>
            </button>
          </div>
        </div>
      </Transition>

      <!-- 胶囊本体：长条胶囊形，液态玻璃。边栏/抽屉开着时渐隐收起（需求10）。 -->
      <Transition name="capsule-fade">
        <div
          v-if="!barHidden"
          class="ai-capsule__bar"
          :class="{ 'ai-capsule__bar--pick': mode === null }"
          data-test="capsule-bar"
          @click="onCapsuleClick"
        >
          <button
            v-if="mode"
            type="button"
            class="ai-capsule__chip"
            data-test="capsule-chip"
            :aria-label="`当前模式：${chipLabel}，点击更换`"
            @click.stop="toggleDrawer"
          >
            {{ chipLabel }}
            <svg viewBox="0 0 12 12" width="10" height="10" fill="none" aria-hidden="true">
              <path d="M3 4.5l3 3 3-3" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" />
            </svg>
          </button>
          <button
            v-else
            type="button"
            class="ai-capsule__spark"
            data-test="capsule-spark"
            aria-label="选择 AI 模式"
            @click.stop="toggleDrawer"
          >
            <svg viewBox="0 0 16 16" width="16" height="16" fill="none" aria-hidden="true">
              <path
                d="M8 1.5l1.6 4.2L14 7.3l-4.4 1.6L8 13.1 6.4 8.9 2 7.3l4.4-1.6L8 1.5z"
                fill="currentColor"
              />
            </svg>
          </button>
          <input
            ref="inputRef"
            v-model="text"
            class="ai-capsule__input"
            data-test="capsule-input"
            type="text"
            :disabled="!canInput"
            :placeholder="placeholder"
            autocomplete="off"
            enterkeyhint="send"
            @keydown="onKeydown"
            @click.stop
          />
          <!-- 需求7：命题会话存在（无论浮窗是否隐藏）时显示，点击重开答题浮窗。 -->
          <button
            v-if="quizSessionActive"
            type="button"
            class="ai-capsule__quiz-window"
            data-test="capsule-quiz-window"
            aria-label="打开答题窗口"
            @click.stop="openQuizWindow"
          >
            答题窗口
          </button>
          <!-- v2.0.5 需求2：「回到费曼模式」入条，与「答题窗口」按钮同构
               （原 bar 外独立浮按钮已移除）。显隐仍由 showResumeFeynman 决定。 -->
          <button
            v-if="showResumeFeynman"
            type="button"
            class="ai-capsule__resume"
            data-test="capsule-resume-feynman"
            aria-label="回到费曼模式"
            @click.stop="resumeFeynman"
          >
            回到费曼模式
          </button>
          <button
            v-if="canToggleBubbles"
            type="button"
            class="ai-capsule__bubbles-toggle"
            data-test="capsule-bubbles-toggle"
            :aria-label="bubblesCollapsed ? '展开 AI 对话气泡' : '收起 AI 对话气泡'"
            :aria-expanded="!bubblesCollapsed"
            aria-controls="ai-capsule-bubbles"
            @click.stop="toggleBubbles"
          >
            <svg viewBox="0 0 12 12" width="12" height="12" fill="none" aria-hidden="true">
              <path
                :d="bubblesCollapsed ? 'M2.5 7.5 6 4l3.5 3.5' : 'M2.5 4.5 6 8l3.5-3.5'"
                stroke="currentColor"
                stroke-width="1.4"
                stroke-linecap="round"
                stroke-linejoin="round"
              />
            </svg>
            <span>{{ bubblesToggleLabel }}</span>
          </button>
          <button
            type="button"
            class="ai-capsule__send"
            data-test="capsule-send"
            :disabled="!canInput || text.trim() === ''"
            aria-label="发送"
            @click.stop="submit"
          >
            <svg viewBox="0 0 16 16" width="16" height="16" fill="none" aria-hidden="true">
              <path
                d="M2.5 8h10M8.5 4l4 4-4 4"
                stroke="currentColor"
                stroke-width="1.6"
                stroke-linecap="round"
                stroke-linejoin="round"
              />
            </svg>
          </button>
        </div>
      </Transition>
    </div>
  </div>
</template>

<style scoped>
/* 定位：底部居中常驻。层级高于内容、低于抽屉(40)与浮窗(60)——
   命题浮窗/侧栏抽屉打开时自然盖住胶囊，不抢交互。 */
.ai-capsule {
  position: fixed;
  left: 50%;
  bottom: calc(var(--sp-4) + env(safe-area-inset-bottom, 0px));
  transform: translateX(-50%);
  z-index: calc(var(--z-header) + 5);
  width: clamp(320px, 62vw, 720px);
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: var(--sp-2);
}

/* 输入锚点：抽屉与输入条共用的 relative 包裹层。drawer 的 bottom:100% 相对此层，
   因此抽屉始终停在输入条上方 8px，与气泡列表高度无关。 */
.ai-capsule__composer {
  position: relative;
}

/* ---- 胶囊本体：液态玻璃（项目既有配方 blur(28px) saturate(1.6)） ---- */
.ai-capsule__bar {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-height: 52px;
  padding: var(--sp-1) var(--sp-2) var(--sp-1) var(--sp-3);
  border-radius: 999px;
  border: 1px solid var(--c-border);
  background: color-mix(in srgb, var(--c-bg-elev) 62%, transparent);
  backdrop-filter: blur(28px) saturate(1.6);
  -webkit-backdrop-filter: blur(28px) saturate(1.6);
  box-shadow: var(--shadow-2);
  cursor: text;
  transition: border-color var(--t-fast), box-shadow var(--t-fast);
}

.ai-capsule__bar:focus-within {
  border-color: var(--c-accent);
  box-shadow: var(--shadow-3);
}

/* v2.1.2 需求5：未选模式整条是「选模式」入口，手型提示可点。 */
.ai-capsule__bar--pick {
  cursor: pointer;
}

/* skill 式小胶囊：标注当前模式，点击重开抽屉。 */
.ai-capsule__chip {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  flex: none;
  min-height: 32px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-accent);
  border-radius: 999px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: var(--fs-sm);
  font-weight: 600;
  cursor: pointer;
}

.ai-capsule__spark {
  display: grid;
  place-items: center;
  flex: none;
  width: 36px;
  height: 36px;
  border: none;
  border-radius: 50%;
  background: transparent;
  color: var(--c-accent);
  cursor: pointer;
}

.ai-capsule__input {
  flex: 1;
  min-width: 0;
  border: none;
  outline: none;
  background: transparent;
  color: var(--c-text);
  font-size: var(--fs-base);
  line-height: var(--lh-tight);
  padding: var(--sp-2) 0;
}

.ai-capsule__input::placeholder {
  color: var(--c-text-faint);
}

.ai-capsule__input:disabled {
  /* v2.1.2 需求5：真实浏览器里 disabled 控件不冒泡 click，点输入框区域会落空。
     让点击穿透到 bar 的 onCapsuleClick——未选模式整条可点拉出模式抽屉。 */
  pointer-events: none;
}

.ai-capsule__send {
  display: grid;
  place-items: center;
  flex: none;
  width: 40px;
  height: 40px;
  border: none;
  border-radius: 50%;
  background: var(--c-accent);
  color: var(--c-text-inverse);
  cursor: pointer;
  transition: background var(--t-fast), opacity var(--t-fast);
}

.ai-capsule__send:hover:not(:disabled) {
  background: var(--c-accent-hover);
}

.ai-capsule__send:disabled {
  opacity: 0.4;
  /* 与输入框同理：禁用态点击穿透到 bar，未选模式点发送区也能拉抽屉。 */
  pointer-events: none;
}

/* 需求7：答题窗口按钮——命题会话存在时显示，点击重开浮窗。 */
.ai-capsule__quiz-window {
  display: inline-flex;
  align-items: center;
  flex: none;
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-accent);
  border-radius: 999px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: var(--fs-sm);
  font-weight: 600;
  font-family: inherit;
  cursor: pointer;
  white-space: nowrap;
  transition: background var(--t-fast), color var(--t-fast);
}

.ai-capsule__quiz-window:hover {
  background: var(--c-accent);
  color: var(--c-text-inverse);
}

/* 需求10＋v2.0.5 需求2：回到费曼模式按钮——入条后与「答题窗口」同构
   （accent 边＋accent-soft 底胶囊，不再独立浮层/自带玻璃底与阴影）。 */
.ai-capsule__resume {
  display: inline-flex;
  align-items: center;
  flex: none;
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-accent);
  border-radius: 999px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: var(--fs-sm);
  font-weight: 600;
  font-family: inherit;
  cursor: pointer;
  white-space: nowrap;
  transition: background var(--t-fast), color var(--t-fast);
}

.ai-capsule__resume:hover {
  background: var(--c-accent);
  color: var(--c-text-inverse);
}

.ai-capsule__bubbles-toggle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  gap: 3px;
  min-height: 32px;
  padding: 0 9px;
  border: 1px solid var(--c-border);
  border-radius: 999px;
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-xs);
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
  transition:
    color var(--t-fast),
    border-color var(--t-fast),
    background var(--t-fast);
}

.ai-capsule__bubbles-toggle:hover {
  color: var(--c-accent);
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

/* ---- 模式抽屉 ----
   悬浮层：absolute 锚定 composer（输入条）顶边上方 8px，不再参与 flex 布局、
   不撑高输入条；z-index 高于气泡浮层，打开时浮在气泡历史底部之上
   （不改变布局，滚轮仍可滚气泡历史）。
   宽度随胶囊容器（left/right 0），圆角卡片 + 阴影，配色全部走 tokens，
   深浅色自动跟随 html[data-theme]。外点收起仍由 document pointerdown 处理。 */
.ai-capsule__drawer {
  position: absolute;
  left: 0;
  right: 0;
  bottom: calc(100% + var(--sp-2));
  z-index: 3;
  border-radius: var(--r-lg);
  border: 1px solid var(--c-border);
  background: color-mix(in srgb, var(--c-bg-elev) 78%, transparent);
  backdrop-filter: blur(28px) saturate(1.6);
  -webkit-backdrop-filter: blur(28px) saturate(1.6);
  box-shadow: var(--shadow-3);
  padding: var(--sp-3);
}

.ai-capsule__drawer-title {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  text-align: center;
}

.ai-capsule__modes {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: var(--sp-2);
}

.ai-capsule__mode {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sp-1);
  min-height: 44px;
  padding: var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  cursor: pointer;
  text-align: left;
  transition: border-color var(--t-fast), background var(--t-fast);
}

.ai-capsule__mode:hover {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.ai-capsule__mode-mark {
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  border-radius: 50%;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: var(--fs-sm);
  font-weight: 700;
}

.ai-capsule__mode-name {
  font-size: var(--fs-base);
  font-weight: 600;
}

.ai-capsule__mode-desc {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  line-height: var(--lh-tight);
}

.capsule-drawer-enter-active,
.capsule-drawer-leave-active {
  transition: opacity 180ms ease, transform 220ms cubic-bezier(0.22, 1, 0.36, 1);
}

.capsule-drawer-enter-from,
.capsule-drawer-leave-to {
  opacity: 0;
  transform: translateY(10px);
}

/* 需求4/10：胶囊条与气泡浮层的渐隐收起/渐显返回（opacity + translateY）。
   收起后 v-if 移除元素，不占交互。 */
.capsule-fade-enter-active {
  transition: opacity 200ms ease, transform 240ms cubic-bezier(0.22, 1, 0.36, 1);
}

.capsule-fade-leave-active {
  transition: opacity 180ms ease, transform 200ms cubic-bezier(0.55, 0, 0.85, 0.36);
}

.capsule-fade-enter-from,
.capsule-fade-leave-to {
  opacity: 0;
  transform: translateY(12px);
}

/* ---- 气泡浮层（V2.0.1 需求4）----
   只有最顶部一小条渐隐（transparent 0 → #000 12%），其余清晰；
   容器可上下滚动（overflow-y:auto + pointer-events:auto），滚轮不再穿透到笔记；
   最大高度保留约 40vh。逐条 opacity 仍按年龄叠加一层「旧消息淡出」。 */
.ai-capsule__bubbles {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: var(--sp-1);
  max-height: 40vh;
  overflow-y: auto;
  overscroll-behavior: contain;
  pointer-events: auto;
  padding: 0 var(--sp-2);
  mask-image: linear-gradient(to bottom, transparent 0%, #000 12%);
  -webkit-mask-image: linear-gradient(to bottom, transparent 0%, #000 12%);
}

.ai-capsule__bubble {
  pointer-events: auto;
  display: inline-flex;
  align-items: baseline;
  gap: var(--sp-2);
  max-width: 82%;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--r-lg);
  border: 1px solid var(--c-border);
  background: color-mix(in srgb, var(--c-bg-elev) 82%, transparent);
  backdrop-filter: blur(18px) saturate(1.4);
  -webkit-backdrop-filter: blur(18px) saturate(1.4);
  color: var(--c-text);
  font-size: var(--fs-sm);
  line-height: var(--lh-tight);
  text-align: left;
  cursor: pointer;
  transition: opacity var(--t-base);
}

.ai-capsule__bubble--user {
  align-self: flex-start;
  background: color-mix(in srgb, var(--c-accent-soft) 82%, transparent);
}

.ai-capsule__bubble-role {
  flex: none;
  font-size: var(--fs-xs);
  font-weight: 700;
  color: var(--c-accent);
}

/* 滚轮断链修复：内层不再自建滚动器（此前 overflow-y:auto +
   overscroll-behavior:contain 会在气泡上截获滚轮，外层历史滚不动）。
   点击气泡本就是「展开完整面板看全文」，所以内层限高 + overflow:hidden
   截断展示即可，纵向滚动统一交给 .ai-capsule__bubbles。 */
.ai-capsule__bubble-text {
  min-width: 0;
  max-height: 32vh;
  overflow: hidden;
}

.ai-capsule__bubble-text--plain {
  white-space: pre-wrap;
  word-break: break-word;
}

.ai-capsule__bubble-text :deep(pre),
.ai-capsule__bubble-text :deep(.katex-display) {
  max-width: 100%;
  overflow-x: auto;
}

/* ---- 平板 / 窄屏适配 ---- */
@media (max-width: 900px) {
  .ai-capsule {
    /* 左下角有目录抽屉按钮（44px），胶囊左缘让开它。 */
    left: calc(60px + env(safe-area-inset-left, 0px));
    right: var(--sp-3);
    width: auto;
    transform: none;
    bottom: calc(var(--sp-3) + env(safe-area-inset-bottom, 0px));
  }

  .ai-capsule__modes {
    grid-template-columns: 1fr;
  }

  .ai-capsule__mode {
    flex-direction: row;
    align-items: center;
    min-height: 48px;
  }

  .ai-capsule__mode-desc {
    margin-left: auto;
  }
}

@media (max-width: 640px) {
  .ai-capsule__bar {
    min-height: 48px;
  }

  .ai-capsule__bubble {
    max-width: 94%;
  }

  .ai-capsule__mode-desc {
    display: none;
  }

  .ai-capsule__bubbles-toggle {
    width: 32px;
    padding: 0;
  }

  .ai-capsule__bubbles-toggle span {
    display: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .capsule-drawer-enter-active,
  .capsule-drawer-leave-active,
  .capsule-fade-enter-active,
  .capsule-fade-leave-active,
  .ai-capsule__bar,
  .ai-capsule__bubbles-toggle,
  .ai-capsule__bubble {
    transition: none;
  }
}
</style>
