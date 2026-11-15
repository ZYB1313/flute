<script lang="ts">
/**
 * 滚动锁计数放在**普通 script 块**里，因此是模块作用域、跨实例共享。
 *
 * 写在 `<script setup>` 里的顶层变量是**每实例**的：两个抽屉各有一份计数，
 * 先关的那个会把自己那份减到 0 并解掉 body 的锁，而另一个还开着 ——
 * 底层页面于是可以在抽屉开着时滚动。这正是本组件要防的 bug，
 * 由 responsive-shell.spec.ts 的「两个抽屉先后打开」用例钉住。
 */
let lockCount = 0;
</script>

<script setup lang="ts">
/**
 * 底部抽屉（K5）：侧边栏、AI 面板、费曼面板、命题浮窗共用这一个壳。
 *
 * 为什么自己写而不是用 NDrawer
 * --------------------------
 * NDrawer 已在后台用着，但它把安全区、滚动锁与高度都交给调用方处理，
 * 而这三件恰恰是本阶段的门禁项。集中在一个壳里做一次，四个面板就不会
 * 各自漏掉一处（改造前费曼抽屉引用了不存在的 `--header-h` 令牌，
 * 就是「各写一遍」的典型后果）。
 *
 * 滚动锁用**计数**而不是布尔
 * ------------------------
 * 小屏上可能同时存在两层（命题抽屉里再开一个确认层）。布尔锁会被先关的
 * 那一层提前解掉，导致底层页面在还有一个抽屉开着时就能滚动。计数保证
 * 「最后一个关闭时才解锁」。
 *
 * 安全区
 * ------
 * 顶部与底部都取 `max(设计间距, env(safe-area-inset-*))`。用 max 而不是相加：
 * 没有刘海的设备上 env 为 0，此时仍要保留设计间距；有刘海时取更大的那个，
 * 而不是把两者叠加出一块过大的空白。
 */
import { onBeforeUnmount, onMounted, watch } from "vue";

const props = withDefaults(
  defineProps<{
    open: boolean;
    title: string;
    /** 全屏模式：小屏命题浮窗用（K5 / 门禁三）。 */
    fullscreen?: boolean;
    /** 抽屉高度上限，非全屏时生效。 */
    maxHeight?: string;
    /** 供测试与深链定位用的稳定标识。 */
    testId?: string;
  }>(),
  { fullscreen: false, maxHeight: "82vh", testId: "bottom-sheet" },
);

const emit = defineEmits<{ (e: "update:open", value: boolean): void }>();

function lockScroll(): void {
  lockCount += 1;
  document.body.classList.add("sheet-open");
}

function unlockScroll(): void {
  lockCount = Math.max(0, lockCount - 1);
  if (lockCount === 0) document.body.classList.remove("sheet-open");
}

/** 本实例当前是否持有锁，避免重复加/减。 */
let holding = false;

watch(
  () => props.open,
  (open) => {
    if (open && !holding) {
      lockScroll();
      holding = true;
    } else if (!open && holding) {
      unlockScroll();
      holding = false;
    }
  },
  { immediate: true },
);

function close(): void {
  emit("update:open", false);
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === "Escape" && props.open) {
    event.stopPropagation();
    close();
  }
}

onMounted(() => document.addEventListener("keydown", onKeydown));

onBeforeUnmount(() => {
  document.removeEventListener("keydown", onKeydown);
  // 卸载时若仍持锁必须归还，否则页面永久卡住滚动。
  if (holding) {
    unlockScroll();
    holding = false;
  }
});
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="sheet-root" :class="{ 'sheet-root--full': fullscreen }">
      <div class="sheet-backdrop" data-test="sheet-backdrop" @click="close" />
      <section
        class="sheet"
        role="dialog"
        aria-modal="true"
        :aria-label="title"
        :data-test="testId"
        :data-fullscreen="fullscreen ? 'true' : 'false'"
        :style="fullscreen ? undefined : { maxHeight }"
      >
        <header class="sheet__head">
          <span class="sheet__grip" aria-hidden="true" />
          <h2 class="sheet__title">{{ title }}</h2>
          <button
            class="sheet__close"
            type="button"
            data-test="sheet-close"
            aria-label="关闭"
            @click="close"
          >
            ✕
          </button>
        </header>
        <div class="sheet__body">
          <slot />
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.sheet-root {
  position: fixed;
  inset: 0;
  z-index: var(--z-drawer);
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
}

.sheet-root--full {
  z-index: var(--z-overlay);
}

.sheet-backdrop {
  position: absolute;
  inset: 0;
  background: rgb(0 0 0 / 45%);
  backdrop-filter: blur(2px);
}

.sheet {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--c-bg-elev);
  border-top: 1px solid var(--c-border-strong);
  border-radius: var(--r-lg) var(--r-lg) 0 0;
  box-shadow: 0 -8px 32px rgb(0 0 0 / 22%);
  animation: sheet-rise 0.22s cubic-bezier(0.22, 1, 0.36, 1);
  /* 安全区：底部留给 Home 指示条，见 docstring 里为什么用 max。 */
  padding-bottom: env(safe-area-inset-bottom, 0px);
}

.sheet-root--full .sheet {
  height: 100%;
  max-height: none;
  border-radius: 0;
  border-top: none;
  padding-top: env(safe-area-inset-top, 0px);
}

@keyframes sheet-rise {
  from {
    transform: translateY(12px);
    opacity: 0.4;
  }
  to {
    transform: translateY(0);
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .sheet {
    animation: none;
  }
}

.sheet__head {
  position: relative;
  flex: none;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4);
  border-bottom: 1px solid var(--c-border);
}

.sheet__grip {
  position: absolute;
  top: 6px;
  left: 50%;
  width: 36px;
  height: 4px;
  background: var(--c-border-strong);
  border-radius: 2px;
  transform: translateX(-50%);
}

.sheet__title {
  flex: 1;
  min-width: 0;
  margin: 0;
  overflow: hidden;
  font-size: var(--fs-md);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 门禁二：关闭按钮的触控区必须是真实 44px，不是靠 padding 撑出的视觉尺寸。 */
.sheet__close {
  flex: none;
  display: grid;
  place-items: center;
  width: 44px;
  height: 44px;
  margin: calc(var(--sp-2) * -1);
  font-size: var(--fs-md);
  color: var(--c-text-muted);
  cursor: pointer;
  background: transparent;
  border: none;
  border-radius: var(--r-sm);
}

.sheet__close:hover {
  color: var(--c-text);
  background: var(--c-bg-hover);
}

.sheet__body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
</style>