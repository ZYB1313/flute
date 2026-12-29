<script setup lang="ts">
/**
 * 可拖动、可折叠的悬浮面板（PBL 情境 / 教练共用）。
 *
 * 位置以视口像素保存，拖动和窗口尺寸变化时都会夹回可视范围；折叠只收内容，
 * 头部仍可作为拖动把手。关闭后由父级 v-model:open 卸载内容。
 *
 * `variant="calculator"` 仅给科学计算器使用：宽度变化时带过渡并在变宽后重新
 * 夹回视口，拖动期间不保留 left 过渡，避免指针位置与面板错位。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch, type CSSProperties } from "vue";

const props = withDefaults(
  defineProps<{
    open: boolean;
    title: string;
    width?: number;
    testId?: string;
    variant?: "default" | "calculator";
  }>(),
  { width: 400, testId: "pbl-floating-panel", variant: "default" },
);
const emit = defineEmits<{ "update:open": [value: boolean] }>();

const panel = ref<HTMLElement | null>(null);
const collapsed = ref(false);
const pos = ref({ x: 24, y: 96 });
const dragging = ref(false);
const animateLayout = ref(false);
let drag: { dx: number; dy: number } | null = null;
let layoutTimer: ReturnType<typeof setTimeout> | null = null;

const isCalculator = computed(() => props.variant === "calculator");

const effectiveWidth = computed(() => {
  if (typeof window === "undefined") return props.width;
  return Math.min(props.width, Math.max(280, window.innerWidth - 16));
});

const panelStyle = computed<CSSProperties>(() => {
  const style: CSSProperties = {
    left: `${pos.value.x}px`,
    top: `${pos.value.y}px`,
    width: `${effectiveWidth.value}px`,
  };
  if (animateLayout.value && !dragging.value) {
    style.transition =
      "left 260ms cubic-bezier(0.22, 1, 0.36, 1), width 260ms cubic-bezier(0.22, 1, 0.36, 1)";
  }
  return style;
});

function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

function clearLayoutTimer(): void {
  if (layoutTimer !== null) {
    clearTimeout(layoutTimer);
    layoutTimer = null;
  }
}

/** Calculator width is driven by props (manual resize is disabled). */
function currentWidth(el: HTMLElement | null): number {
  if (isCalculator.value) return effectiveWidth.value;
  return el?.offsetWidth || effectiveWidth.value;
}

function clamp(): void {
  if (typeof window === "undefined") return;
  const el = panel.value;
  const w = currentWidth(el);
  const h = el?.offsetHeight || 80;
  const maxX = Math.max(8, window.innerWidth - w - 8);
  const maxY = Math.max(8, window.innerHeight - Math.min(h, window.innerHeight - 16) - 8);
  pos.value = {
    x: Math.min(Math.max(8, pos.value.x), maxX),
    y: Math.min(Math.max(8, pos.value.y), maxY),
  };
}

function placeInitially(): void {
  if (typeof window === "undefined") return;
  const w = effectiveWidth.value;
  pos.value = {
    x: Math.max(8, window.innerWidth - w - 24),
    y: Math.min(108, Math.max(8, window.innerHeight * 0.13)),
  };
  void nextTick(clamp);
}

function startDrag(event: PointerEvent): void {
  if (event.button !== 0 && event.pointerType === "mouse") return;
  const el = panel.value;
  if (!el) return;
  const rect = el.getBoundingClientRect();
  // A running width transition must never lag behind the pointer.
  clearLayoutTimer();
  animateLayout.value = false;
  dragging.value = true;
  drag = { dx: event.clientX - rect.left, dy: event.clientY - rect.top };
  window.addEventListener("pointermove", onMove);
  window.addEventListener("pointerup", endDrag);
  window.addEventListener("pointercancel", endDrag);
  event.preventDefault();
}

function onMove(event: PointerEvent): void {
  if (!drag) return;
  const el = panel.value;
  if (!el) return;
  const w = currentWidth(el);
  const h = el.offsetHeight;
  const x = event.clientX - drag.dx;
  const y = event.clientY - drag.dy;
  pos.value = {
    x: Math.min(Math.max(8, x), Math.max(8, window.innerWidth - w - 8)),
    y: Math.min(
      Math.max(8, y),
      Math.max(8, window.innerHeight - Math.min(h, window.innerHeight - 16) - 8),
    ),
  };
}

function endDrag(): void {
  drag = null;
  dragging.value = false;
  window.removeEventListener("pointermove", onMove);
  window.removeEventListener("pointerup", endDrag);
  window.removeEventListener("pointercancel", endDrag);
}

function close(): void {
  emit("update:open", false);
}

function toggleCollapsed(): void {
  collapsed.value = !collapsed.value;
  void nextTick(clamp);
}

watch(
  () => props.open,
  (open) => {
    if (!open) return;
    placeInitially();
  },
);

// Only the calculator variant animates its width; other PBL callers never
// change `width` and must keep the previous instant positioning.
watch(
  () => effectiveWidth.value,
  () => {
    if (!isCalculator.value) return;
    clearLayoutTimer();
    animateLayout.value = !prefersReducedMotion();
    void nextTick(clamp);
    if (animateLayout.value) {
      layoutTimer = setTimeout(() => {
        layoutTimer = null;
        animateLayout.value = false;
        // The keypad may still have changed the panel height (narrow layout).
        clamp();
      }, 280);
    }
  },
);

onMounted(() => {
  window.addEventListener("resize", clamp);
  if (props.open) placeInitially();
});

onBeforeUnmount(() => {
  endDrag();
  clearLayoutTimer();
  window.removeEventListener("resize", clamp);
});
</script>

<template>
  <Teleport to="body">
    <Transition name="pbl-float">
      <section
        v-if="open"
        ref="panel"
        class="pbl-float"
        :class="{
          'pbl-float--collapsed': collapsed,
          'pbl-float--calculator': isCalculator,
          'pbl-float--dragging': dragging,
        }"
        :data-variant="variant"
        :style="panelStyle"
        role="dialog"
        :aria-label="title"
        :data-test="testId"
      >
        <header class="pbl-float__head" @pointerdown="startDrag">
          <span class="pbl-float__title">{{ title }}</span>
          <span class="pbl-float__actions">
            <button
              type="button"
              class="pbl-float__btn"
              :aria-expanded="!collapsed"
              :aria-label="collapsed ? '展开面板' : '收起面板'"
              :title="collapsed ? '展开' : '收起'"
              :data-test="`${testId}-collapse`"
              @pointerdown.stop
              @click="toggleCollapsed"
            >
              {{ collapsed ? "展开" : "收起" }}
            </button>
            <button
              type="button"
              class="pbl-float__btn pbl-float__btn--close"
              aria-label="关闭面板"
              title="关闭"
              :data-test="`${testId}-close`"
              @pointerdown.stop
              @click="close"
            >
              ×
            </button>
          </span>
        </header>
        <div class="pbl-float__reveal" :class="{ 'pbl-float__reveal--closed': collapsed }">
          <div class="pbl-float__body">
            <slot />
          </div>
        </div>
      </section>
    </Transition>
  </Teleport>
</template>

<style scoped>
.pbl-float {
  position: fixed;
  z-index: 76;
  display: flex;
  flex-direction: column;
  max-height: min(78dvh, calc(100dvh - 24px));
  border: 1px solid var(--nm-edge);
  border-radius: 16px;
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-3);
  color: var(--c-text);
  overflow: hidden;
  resize: both;
}
/* The calculator picks its width from the current mode, so native resize is off. */
.pbl-float--calculator {
  resize: none;
  will-change: left, width;
}
.pbl-float__head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  min-height: 48px;
  padding: 6px 8px 6px var(--sp-4);
  border-bottom: 1px solid var(--c-border);
  background: var(--c-bg-sunken);
  cursor: grab;
  touch-action: none;
  user-select: none;
  box-shadow: var(--nm-inset-sm);
}
.pbl-float__head:active {
  cursor: grabbing;
}
.pbl-float__title {
  min-width: 0;
  overflow: hidden;
  color: var(--c-text);
  font-size: var(--fs-base);
  font-weight: 650;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pbl-float__actions {
  display: flex;
  flex: none;
  gap: 4px;
}
.pbl-float__btn {
  min-width: 44px;
  min-height: 38px;
  padding: 0 10px;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
  box-shadow: var(--nm-raised-sm);
}

.pbl-float__btn:active:not(:disabled) {
  box-shadow: var(--nm-inset-sm);
}
.pbl-float__btn:hover {
  border-color: var(--c-project);
  color: var(--c-project);
}
.pbl-float__btn--close {
  min-width: 38px;
  padding: 0;
  font-size: 20px;
  line-height: 1;
}
.pbl-float__reveal {
  display: grid;
  grid-template-rows: 1fr;
  min-height: 0;
  opacity: 1;
  transition:
    grid-template-rows 220ms cubic-bezier(0.22, 1, 0.36, 1),
    opacity 180ms ease;
}
.pbl-float__reveal--closed {
  grid-template-rows: 0fr;
  opacity: 0;
}
.pbl-float__body {
  min-height: 0;
  max-height: calc(78dvh - 50px);
  padding: var(--sp-4);
  overflow-y: auto;
  overscroll-behavior: contain;
  line-height: 1.7;
}
.pbl-float-enter-active,
.pbl-float-leave-active {
  transition:
    opacity 180ms ease,
    transform 220ms cubic-bezier(0.22, 1, 0.36, 1);
}
.pbl-float-enter-from,
.pbl-float-leave-to {
  opacity: 0;
  transform: translateY(8px) scale(0.97);
}
@media (max-width: 520px) {
  .pbl-float {
    max-height: calc(100dvh - 16px);
  }
  .pbl-float__body {
    max-height: calc(100dvh - 70px);
  }
}
@media (prefers-reduced-motion: reduce) {
  .pbl-float__reveal,
  .pbl-float-enter-active,
  .pbl-float-leave-active {
    transition-duration: 1ms;
  }
}
</style>
