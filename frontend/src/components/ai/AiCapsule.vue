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
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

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

/** 按年龄的透明度：最新 1.0，越旧越淡（渐变渐隐的第一层）。 */
function bubbleOpacity(index: number): number {
  const age = bubbles.value.length - 1 - index;
  return Math.max(0.3, 1 - age * 0.16);
}

/** 单行截断展示，保住笔记可读性；完整内容去面板看。 */
function bubblePreview(content: string): string {
  const flat = content.replace(/\s+/g, " ").trim();
  return flat.length > 88 ? `${flat.slice(0, 88)}…` : flat;
}

function toggleDrawer(): void {
  drawerOpen.value = !drawerOpen.value;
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
  mode.value = next;
  drawerOpen.value = false;
  text.value = "";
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
    void inputRef.value?.focus();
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

/** 气泡点击 → 展开完整面板（广播给 DocView 的 AiDock，旗标供布局让位）。 */
function expandPanel(): void {
  const tab = mode.value === "feynman" ? "feynman" : "chat";
  ui.setAiRailOpen(!isCompact.value);
  window.dispatchEvent(new CustomEvent("kbsite:capsule-open-panel", { detail: { tab } }));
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
    mode.value = null;
    drawerOpen.value = false;
    text.value = "";
  },
);

// 命题浮窗关闭后 chip 保留（用户可再次点开），但输入闸不变。

onMounted(() => {
  document.addEventListener("pointerdown", onDocumentPointerDown);
  window.addEventListener("kbsite:doc-chapter", onChapterHint);
});

onBeforeUnmount(() => {
  document.removeEventListener("pointerdown", onDocumentPointerDown);
  window.removeEventListener("kbsite:doc-chapter", onChapterHint);
});

defineExpose({ mode, drawerOpen, selectMode, submit });
</script>

<template>
  <div
    v-if="slug"
    class="ai-capsule"
    :class="{ 'ai-capsule--compact': isCompact, 'ai-capsule--narrow': isNarrow }"
    data-test="ai-capsule"
  >
    <!-- 模式抽屉：胶囊上方拉出，不铺遮罩。 -->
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

    <!-- 对话气泡：半透明玻璃 + 按龄渐隐，笔记可读性优先。 -->
    <div
      v-if="bubblesVisible"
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
        @click="expandPanel"
      >
        <span class="ai-capsule__bubble-role">{{ bubble.role === "user" ? "我" : "AI" }}</span>
        <span class="ai-capsule__bubble-text">{{ bubblePreview(bubble.content) }}</span>
      </button>
    </div>

    <!-- 胶囊本体：长条胶囊形，液态玻璃。 -->
    <div class="ai-capsule__bar" data-test="capsule-bar" @click="onCapsuleClick">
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
  cursor: not-allowed;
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
  cursor: not-allowed;
}

/* ---- 模式抽屉 ---- */
.ai-capsule__drawer {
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

/* ---- 气泡浮层：渐变渐隐，保住笔记可读性 ----
   容器 pointer-events:none——滚轮/触摸直接穿透到笔记；
   只有气泡本体可点（展开完整面板）。mask-image 让整列上缘渐隐，
   逐条 opacity 再按年龄叠加一层「旧消息淡出」。 */
.ai-capsule__bubbles {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: var(--sp-1);
  max-height: 40vh;
  overflow: hidden;
  pointer-events: none;
  padding: 0 var(--sp-2);
  mask-image: linear-gradient(to bottom, transparent 0%, rgb(0 0 0 / 55%) 26%, #000 62%);
  -webkit-mask-image: linear-gradient(
    to bottom,
    transparent 0%,
    rgb(0 0 0 / 55%) 26%,
    #000 62%
  );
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
  background: color-mix(in srgb, var(--c-bg-elev) 58%, transparent);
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
  background: color-mix(in srgb, var(--c-accent-soft) 66%, transparent);
}

.ai-capsule__bubble-role {
  flex: none;
  font-size: var(--fs-xs);
  font-weight: 700;
  color: var(--c-accent);
}

.ai-capsule__bubble-text {
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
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
}

@media (prefers-reduced-motion: reduce) {
  .capsule-drawer-enter-active,
  .capsule-drawer-leave-active,
  .ai-capsule__bar,
  .ai-capsule__bubble {
    transition: none;
  }
}
</style>