<script setup lang="ts">
/**
 * 划词工具条与触屏长按收藏（I1 / I3 / I5）。
 *
 * 为什么是独立组件而不是塞进 MarkdownRenderer
 * -----------------------------------------
 * 渲染器的职责是「把 Markdown 变成安全的 HTML」，它不认识登录态、不发请求。
 * 把画线塞进去会让每次渲染都耦合上用户态 store，F 组那套语料快照门禁
 * （不登录、纯渲染）就跑不动了。所以这里只做「监听选区 → 交给 store」。
 *
 * 桌面与触屏两条路径（K5 / I5 / v1.6 需求3、6）
 * -----------------------------------
 * 桌面：mouseup → 浮工具条（圆形调色盘 + 高亮 + 加批注，弹出动效）。
 * 触屏：正文恢复原生可选——单指长按选词、拖柄扩选，selectionchange 稳定后
 * 浮同一工具条；答案类 callout 仍长按 600ms 整段收藏（I3 例外保留）。
 * 双指缩放交给浏览器原生 pinch（阅读滚动容器 touch-action 显式放行）。
 *
 * 工具条位置用 fixed + 选区包围盒，只在**显示时**读一次几何量。
 * 它不参与锚点：锚点始终是纯文本（I2 禁止坐标），工具条挪到哪里都不影响回找。
 */
import { onBeforeUnmount, onMounted, ref, watch } from "vue";

import {
  collectParagraphText,
  isInsideCallout,
  selectionAnchor,
} from "@/composables/useHighlightLayer";
import type { AnchorParts } from "@/composables/useAnchor";
import { useViewport } from "@/composables/useViewport";
import type { HighlightColor } from "@/api/types";
import { useHighlightStore } from "@/stores/highlight";

/** v1.7 需求3：手机窄屏不弹批注药丸（保持现状），平板/电脑启用。 */
const { isNarrow } = useViewport();

/** v1.6 需求6：圆形调色盘的六种荧光笔色（与后端枚举一致）。 */
const HL_COLORS: { value: HighlightColor; css: string; label: string }[] = [
  { value: "yellow", css: "#ffe066", label: "黄" },
  { value: "green", css: "#8ce99a", label: "绿" },
  { value: "blue", css: "#74c0fc", label: "蓝" },
  { value: "pink", css: "#faa2c8", label: "粉" },
  { value: "orange", css: "#ffa94d", label: "橙" },
  { value: "purple", css: "#b197fc", label: "紫" },
];

const props = defineProps<{
  /** 正文容器；null 表示文档尚未渲染完。 */
  root: HTMLElement | null;
  /** 当前书 slug。 */
  slug: string;
  /** 当前文档 id。 */
  nodeId: string;
}>();

const emit = defineEmits<{
  /** 建条失败时把错误抛给视图层 toast（store 不弹 toast）。 */
  (e: "failed", message: string): void;
  /** 建条成功，供视图层刷新徽标。 */
  (e: "created"): void;
  /** 点红点：请父组件滚动定位并闪烁（它持有滚动容器）。 */
  (e: "focus", id: string): void;
  /** v1.7 需求3：平板/电脑点击高亮本体，请父组件弹批注药丸。 */
  (e: "annotate", payload: { id: string; rect: DOMRect }): void;
  /** V4.3.0：就选中的内容问 AI；question 为空时请 AI 直接解释。 */
  (e: "ask", payload: { text: string; question: string }): void;
}>();

const store = useHighlightStore();

/** 工具条是否可见。 */
const visible = ref(false);
/** 批注输入模式。 */
const annotating = ref(false);
const annotationText = ref("");
/** V4.3.0：问 AI 输入模式。 */
const asking = ref(false);
const askText = ref("");
/** 当前选区算出的锚点。 */
const pending = ref<AnchorParts | null>(null);
/** v1.6 需求6：当前荧光笔颜色（调色盘点选）。 */
const color = ref<HighlightColor>("yellow");
/** 工具条的屏幕位置（fixed 定位，仅显示时用）。 */
const pos = ref({ top: 0, left: 0 });
/** 长按收藏的提示气泡。 */
const favouriteHint = ref("");

/** 长按判定阈值：短于此视为普通点击/滚动，不触发收藏。 */
const LONG_PRESS_MS = 600;
/** 手指移动超过这个距离即判为滚动，取消长按（px）。 */
const MOVE_CANCEL_PX = 12;
/** 长按触发后压制系统菜单的时间窗（ms）：菜单事件紧随长按到达。 */
const MENU_SUPPRESS_MS = 900;
let longPressTimer: number | null = null;
let hintTimer: number | null = null;
/** 按下时的手指坐标，用于位移判定。 */
let pressOrigin: { x: number; y: number } | null = null;
/** 是否处于「刚触发过长按收藏」的菜单压制窗内。 */
let suppressMenu = false;
/** 结束压制窗的定时器。 */
let menuTimer: number | null = null;

/**
 * 划词结束后重新评估选区。
 *
 * 用 setTimeout(0) 让浏览器的选区状态先稳定：mouseup 触发时 selection
 * 有时还是上一帧的值，立刻读会拿到空选区或旧选区。
 */
function onMouseUp(): void {
  window.setTimeout(evaluateSelection, 0);
}

/** 最近一次有效选区锚点：触屏点工具条按钮后浏览器会清选区，动作需兜底。 */
let lastAnchor: AnchorParts | null = null;

/** 读当前选区，决定工具条是否浮出。 */
function evaluateSelection(): void {
  const root = props.root;
  if (!root) return;
  const anchor = selectionAnchor(root);
  if (!anchor || !anchor.anchorText) {
    // 工具条在显时选区被清（触屏点按钮的 touchend 所致）：保留 pending 与
    // 可见性，等用户点高亮/批注消费；否则防抖重评会把锚点覆盖成 null。
    if (visible.value) return;
    lastAnchor = null;
    pending.value = null;
    annotating.value = false;
    return;
  }
  lastAnchor = anchor;
  pending.value = anchor;
  annotating.value = false;
  annotationText.value = "";
  asking.value = false;
  askText.value = "";

  const selection = window.getSelection();
  const rect = selection?.rangeCount ? selection.getRangeAt(0).getBoundingClientRect() : null;
  if (rect) {
    // 浮在选区上方 44px；贴近视口顶部时改浮下方，避免被裁掉。
    const above = rect.top - 44;
    pos.value = {
      top: above > 8 ? above : rect.bottom + 8,
      left: Math.max(8, Math.min(rect.left, window.innerWidth - 330)),
    };
  }
  visible.value = true;
}

/** 建条的统一出口：乐观更新在 store 里，这里只负责收尾与提示。 */
async function submit(annotation: string | null): Promise<void> {
  // 触屏上点按钮的 touchend 会先清选区（pending 被置空），用最近锚点兜底。
  const anchor = pending.value ?? lastAnchor;
  if (!anchor) return;
  visible.value = false;
  annotating.value = false;
  pending.value = null;
  lastAnchor = null;
  window.getSelection()?.removeAllRanges();

  const saved = await store.create(props.slug, {
    nodeId: props.nodeId,
    anchorText: anchor.anchorText,
    contextBefore: anchor.contextBefore,
    contextAfter: anchor.contextAfter,
    highlightedText: anchor.highlightedText,
    annotation,
    color: color.value,
  });
  if (!saved) {
    emit("failed", store.error ?? "保存画线失败，请重试");
    return;
  }
  emit("created");
}

function onHighlight(): void {
  void submit(null);
}

function onAnnotate(): void {
  annotating.value = true;
}

function onSaveAnnotation(): void {
  void submit(annotationText.value.trim() || null);
}

function onAsk(): void {
  asking.value = true;
}

/** 把选中的内容和问题交给父组件打开 AI 问答；不建画线。 */
function onSendAsk(): void {
  const anchor = pending.value ?? lastAnchor;
  if (!anchor) return;
  emit("ask", { text: anchor.highlightedText, question: askText.value.trim() });
  visible.value = false;
  asking.value = false;
  askText.value = "";
  pending.value = null;
  lastAnchor = null;
  window.getSelection()?.removeAllRanges();
}

function onCancelAnnotation(): void {
  annotating.value = false;
  annotationText.value = "";
}

/**
 * 触屏长按（v1.6 需求3 改造）。
 *
 * 答案类 callout 仍走整段收藏（I3 例外，I5 保留）；普通正文的长按交给
 * 浏览器原生划词（CSS 已恢复 user-select:text），选区稳定后由
 * selectionchange 浮出调色盘/批注工具条——即「单指长按画线、批注」。
 * 其余 callout 一律不响应 —— 那里的手势属于展开/折叠。
 */
function onTouchStart(event: Event): void {
  const touch = event as TouchEvent;
  // 多指 = 缩放或双指滚动，不是长按。不判这个的话双指缩放会收藏一堆段落。
  if (touch.touches && touch.touches.length > 1) {
    cancelLongPress();
    return;
  }

  const target = event.target as HTMLElement | null;
  // 链接、按钮、输入框上的长按属于「点击目标」，让浏览器处理。
  if (target?.closest?.("a, button, input, textarea, select, summary")) return;

  const block = target?.closest?.("p, li, td, th, h1, h2, h3, h4, h5, h6") as HTMLElement | null;
  if (!block || !props.root?.contains(block)) return;

  const inCallout = isInsideCallout(block);
  if (inCallout && collectParagraphText(block) === null) return;

  const point = touch.touches?.[0];
  pressOrigin = point ? { x: point.clientX, y: point.clientY } : null;

  if (!inCallout) {
    // 正文：不接管手势，原生长按选词；这里只记录按压供位移取消判定。
    return;
  }

  longPressTimer = window.setTimeout(() => {
    // 触发即进入「已消费」窗口：紧随而来的 contextmenu 要被吃掉，
    // 否则系统选择菜单会盖住收藏提示，用户以为没成功（门禁一）。
    //
    // 用定时器而不是 Date.now() 时间戳：墙上时钟在系统休眠/校时后会跳，
    // 而这里的语义本来就是「触发后的一小段时间」，交给定时器更准确，
    // 也让测试能用同一套假计时器驱动。
    suppressMenu = true;
    if (menuTimer !== null) window.clearTimeout(menuTimer);
    menuTimer = window.setTimeout(() => {
      suppressMenu = false;
      menuTimer = null;
    }, MENU_SUPPRESS_MS);
    void favouriteParagraph(block, inCallout);
  }, LONG_PRESS_MS);
}

/**
 * 触屏选区稳定后浮工具条（v1.6 需求3）。
 *
 * 原生长按选词/拖柄扩选都会触发 selectionchange；防抖 250ms 等选区稳定，
 * 避免拖动过程中工具条乱跳。选区为空时收起。
 */
let touchSelectionTimer: number | null = null;
function onDocumentSelectionChange(): void {
  if (!window.matchMedia("(pointer: coarse)").matches) return;
  if (touchSelectionTimer !== null) window.clearTimeout(touchSelectionTimer);
  touchSelectionTimer = window.setTimeout(() => {
    touchSelectionTimer = null;
    evaluateSelection();
  }, 250);
}

/** 触屏抬起手指：取消未触发的长按，并尽快评估一次选区。 */
function onTouchEnd(): void {
  cancelLongPress();
  if (window.matchMedia("(pointer: coarse)").matches) {
    window.setTimeout(evaluateSelection, 60);
  }
}

/**
 * 手指移动超过阈值即取消。
 *
 * 没有这个判断时，用户在正文上滑动滚动会被判成长按，一路收藏十几个段落。
 * 阈值取 12px：手指按住时天然有几像素抖动，取太小会让正常长按频繁失败。
 */
function onTouchMove(event: Event): void {
  if (longPressTimer === null || !pressOrigin) return;
  const point = (event as TouchEvent).touches?.[0];
  if (!point) return;
  const dx = point.clientX - pressOrigin.x;
  const dy = point.clientY - pressOrigin.y;
  if (Math.hypot(dx, dy) > MOVE_CANCEL_PX) cancelLongPress();
}

/**
 * 吃掉长按触发后紧随的系统菜单事件。
 *
 * 只在「刚刚触发过收藏」的短窗口内生效，其余时候一律放行 ——
 * 桌面的正常右键、以及 ReaderLayout 的版权提示都不受影响。
 */
function onContextMenuCapture(event: MouseEvent): void {
  if (!suppressMenu) return;
  const target = event.target as HTMLElement | null;
  if (!props.root?.contains(target)) return;
  event.preventDefault();
  event.stopPropagation();
}

function cancelLongPress(): void {
  if (longPressTimer !== null) {
    window.clearTimeout(longPressTimer);
    longPressTimer = null;
  }
  pressOrigin = null;
}

async function favouriteParagraph(block: HTMLElement, inCallout: boolean): Promise<void> {
  longPressTimer = null;
  const text = inCallout ? collectParagraphText(block) : paragraphText(block);
  if (!text) return;

  const saved = await store.create(props.slug, {
    nodeId: props.nodeId,
    anchorText: text,
    contextBefore: "",
    contextAfter: "",
    highlightedText: text,
    annotation: null,
  });
  if (!saved) {
    emit("failed", store.error ?? "收藏失败，请重试");
    return;
  }
  favouriteHint.value = "已收藏该段";
  if (hintTimer !== null) window.clearTimeout(hintTimer);
  hintTimer = window.setTimeout(() => {
    favouriteHint.value = "";
  }, 1600);
  emit("created");
}

/** 取一个普通段落的纯文本（不含红点等注入元素）。 */
function paragraphText(block: HTMLElement): string | null {
  const clone = block.cloneNode(true) as HTMLElement;
  clone.querySelectorAll(".hl-dot").forEach((node) => node.remove());
  const text = (clone.textContent ?? "").replace(/\s+/g, " ").trim();
  return text || null;
}

/** 点击正文以外处收起工具条。 */
function onDocumentMouseDown(event: MouseEvent): void {
  const target = event.target as HTMLElement | null;
  if (target?.closest?.("[data-test='hl-toolbar']")) return;
  if (visible.value && !annotating.value && !asking.value) visible.value = false;
}

/** 红点点击：交给父组件滚动定位（它持有正文容器与滚动区）。 */
function onClickCapture(event: MouseEvent): void {
  const target = event.target as HTMLElement | null;
  const dot = target?.closest?.(".hl-dot") as HTMLElement | null;
  if (dot) {
    event.preventDefault();
    const ids = (dot.getAttribute("data-highlight-ids") ?? "").split(",").filter(Boolean);
    if (ids.length > 0) emit("focus", ids[0]);
    return;
  }
  // v1.7 需求3：点击高亮本体弹批注药丸（平板/电脑；手机窄屏保持现状）。
  const mark = target?.closest?.("mark.hl-mark") as HTMLElement | null;
  if (!mark || isNarrow.value) return;
  const id = mark.getAttribute("data-highlight-id");
  if (!id || id.startsWith("tmp-")) return; // 乐观项未落库，无可 PATCH 的行
  event.preventDefault();
  visible.value = false; // 与选区工具条互斥
  annotating.value = false;
  emit("annotate", { id, rect: mark.getBoundingClientRect() });
}

watch(
  () => props.root,
  (next, previous) => {
    previous?.removeEventListener("mouseup", onMouseUp);
    previous?.removeEventListener("touchstart", onTouchStart);
    previous?.removeEventListener("touchend", onTouchEnd);
    previous?.removeEventListener("touchmove", onTouchMove);
    previous?.removeEventListener("touchcancel", cancelLongPress);
    previous?.removeEventListener("click", onClickCapture, true);
    previous?.removeEventListener("contextmenu", onContextMenuCapture, true);
    previous?.removeAttribute("data-touch-favourite");
    next?.addEventListener("mouseup", onMouseUp);
    next?.addEventListener("touchstart", onTouchStart, { passive: true });
    next?.addEventListener("touchend", onTouchEnd);
    // touchmove 换成带位移阈值的判定：原来直接 cancelLongPress 会让任何
    // 一像素抖动都取消长按，真机上手指不可能绝对静止。passive 保证滚动跟手。
    next?.addEventListener("touchmove", onTouchMove, { passive: true });
    next?.addEventListener("touchcancel", cancelLongPress);
    next?.addEventListener("click", onClickCapture, true);
    // 捕获阶段：要赶在 ReaderLayout 的 document 级 contextmenu 之前决定。
    next?.addEventListener("contextmenu", onContextMenuCapture, true);
    // 标记容器，CSS 据此关掉原生长按选择（否则系统会先选中整段文字）。
    next?.setAttribute("data-touch-favourite", "on");
    visible.value = false;
  },
  { immediate: true },
);

onMounted(() => {
  document.addEventListener("mousedown", onDocumentMouseDown);
  document.addEventListener("selectionchange", onDocumentSelectionChange);
});

onBeforeUnmount(() => {
  document.removeEventListener("mousedown", onDocumentMouseDown);
  document.removeEventListener("selectionchange", onDocumentSelectionChange);
  if (touchSelectionTimer !== null) window.clearTimeout(touchSelectionTimer);
  cancelLongPress();
  if (hintTimer !== null) window.clearTimeout(hintTimer);
  if (menuTimer !== null) window.clearTimeout(menuTimer);
  menuTimer = null;
  suppressMenu = false;
  const root = props.root;
  root?.removeEventListener("mouseup", onMouseUp);
  root?.removeEventListener("touchstart", onTouchStart);
  root?.removeEventListener("touchend", onTouchEnd);
  root?.removeEventListener("touchmove", onTouchMove);
  root?.removeEventListener("touchcancel", cancelLongPress);
  root?.removeEventListener("click", onClickCapture, true);
  root?.removeEventListener("contextmenu", onContextMenuCapture, true);
  root?.removeAttribute("data-touch-favourite");
});

defineExpose({ evaluateSelection });
</script>

<template>
  <transition name="hl-pop">
  <div
    v-if="visible"
    data-test="hl-toolbar"
    class="hl-toolbar"
    :style="{ top: `${pos.top}px`, left: `${pos.left}px` }"
    @mousedown.stop
  >
    <template v-if="!annotating && !asking">
      <!-- v1.6 需求6：圆形调色盘，点选即换荧光笔色。 -->
      <div class="hl-toolbar__palette" role="radiogroup" aria-label="荧光笔颜色">
        <button
          v-for="c in HL_COLORS"
          :key="c.value"
          type="button"
          class="hl-toolbar__color"
          :class="{ 'hl-toolbar__color--on': color === c.value }"
          :style="{ background: c.css }"
          :aria-label="`${c.label}色荧光笔`"
          :aria-checked="color === c.value"
          role="radio"
          :data-test="`hl-color-${c.value}`"
          @click="color = c.value"
        />
      </div>
      <button type="button" data-test="hl-highlight" class="hl-toolbar__btn" @click="onHighlight">
        <span class="hl-toolbar__swatch" :style="{ background: HL_COLORS.find((c) => c.value === color)?.css }" aria-hidden="true" />高亮
      </button>
      <button type="button" data-test="hl-annotate" class="hl-toolbar__btn" @click="onAnnotate">
        加批注
      </button>
      <button type="button" data-test="hl-ask" class="hl-toolbar__btn hl-toolbar__btn--ask" @click="onAsk">
        问 AI
      </button>
    </template>
    <div v-else-if="asking" class="hl-toolbar__editor">
      <input
        v-model="askText"
        data-test="hl-ask-input"
        class="hl-toolbar__input hl-toolbar__input--line"
        type="text"
        maxlength="300"
        placeholder="想问什么？不填就请 AI 讲讲这段"
        @keydown.enter.prevent="onSendAsk"
      />
      <div class="hl-toolbar__actions">
        <button type="button" class="hl-toolbar__btn" @click="asking = false">取消</button>
        <button type="button" data-test="hl-ask-send" class="hl-toolbar__btn hl-toolbar__btn--primary" @click="onSendAsk">
          问 AI
        </button>
      </div>
    </div>
    <div v-else class="hl-toolbar__editor">
      <textarea
        v-model="annotationText"
        data-test="hl-annotation-input"
        class="hl-toolbar__input"
        rows="3"
        placeholder="写下你的理解、疑问或提醒…"
      />
      <div class="hl-toolbar__actions">
        <button type="button" class="hl-toolbar__btn" @click="onCancelAnnotation">取消</button>
        <button
          type="button"
          data-test="hl-annotation-save"
          class="hl-toolbar__btn hl-toolbar__btn--primary"
          @click="onSaveAnnotation"
        >
          保存批注
        </button>
      </div>
    </div>
  </div>
  </transition>

  <transition name="hl-hint">
    <div v-if="favouriteHint" class="hl-hint" role="status">{{ favouriteHint }}</div>
  </transition>
</template>

<style scoped>
.hl-toolbar {
  position: fixed;
  z-index: var(--z-overlay);
  display: flex;
  align-items: center;
  gap: var(--sp-1);
  padding: var(--sp-1);
  background: var(--c-bg-elev);
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-md);
  box-shadow: 0 6px 20px rgb(0 0 0 / 18%);
}

/* v1.6 需求6：选定文字后动效弹出（缩放+淡入）。 */
.hl-pop-enter-active {
  transition:
    opacity 0.16s ease,
    transform 0.16s cubic-bezier(0.34, 1.56, 0.64, 1);
}

.hl-pop-leave-active {
  transition:
    opacity 0.12s ease,
    transform 0.12s ease;
}

.hl-pop-enter-from,
.hl-pop-leave-to {
  opacity: 0;
  transform: translateY(6px) scale(0.85);
}

/* 圆形调色盘（需求6）。 */
.hl-toolbar__palette {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 var(--sp-1);
}

.hl-toolbar__color {
  width: 22px;
  height: 22px;
  padding: 0;
  border: 2px solid transparent;
  border-radius: 50%;
  cursor: pointer;
  box-shadow: inset 0 0 0 1px rgb(0 0 0 / 15%);
}

.hl-toolbar__color--on {
  border-color: var(--c-text);
  transform: scale(1.12);
}

@media (pointer: coarse) {
  .hl-toolbar__color {
    width: 28px;
    height: 28px;
  }
}

.hl-toolbar__btn {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  min-height: 32px;
  padding: 0 var(--sp-3);
  font-size: var(--fs-sm);
  color: var(--c-text);
  cursor: pointer;
  background: transparent;
  border: none;
  border-radius: var(--r-sm);
}

.hl-toolbar__btn:hover {
  background: var(--c-bg-hover);
}

.hl-toolbar__btn--primary {
  color: var(--c-text-inverse);
  background: var(--c-accent);
}

.hl-toolbar__btn--primary:hover {
  background: var(--c-accent-hover);
}

/* V4.3.0：问 AI 用强调色，和画线类按钮分开。 */
.hl-toolbar__btn--ask {
  color: var(--c-accent);
  font-weight: 600;
  border-left: 1px solid var(--c-border);
  border-radius: 0 var(--r-sm) var(--r-sm) 0;
}

@media (pointer: coarse) {
  .hl-toolbar__btn {
    min-height: 40px;
  }
}

.hl-toolbar__input--line {
  min-height: 38px;
  font-size: 1rem;
}

.hl-toolbar__swatch {
  width: 12px;
  height: 12px;
  background: var(--c-mark);
  border: 1px solid var(--c-border-strong);
  border-radius: 3px;
}

.hl-toolbar__editor {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  width: 260px;
}

.hl-toolbar__input {
  padding: var(--sp-2);
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--c-text);
  resize: vertical;
  background: var(--c-bg);
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
}

.hl-toolbar__input:focus {
  border-color: var(--c-accent);
  outline: none;
}

.hl-toolbar__actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-1);
}

.hl-hint {
  position: fixed;
  bottom: calc(var(--sp-6) + env(safe-area-inset-bottom, 0px));
  left: 50%;
  z-index: var(--z-overlay);
  padding: var(--sp-2) var(--sp-4);
  font-size: var(--fs-sm);
  color: var(--c-text-inverse);
  background: var(--c-accent);
  border-radius: var(--r-lg);
  transform: translateX(-50%);
}

.hl-hint-enter-active,
.hl-hint-leave-active {
  transition: opacity 0.18s ease;
}

.hl-hint-enter-from,
.hl-hint-leave-to {
  opacity: 0;
}
</style>