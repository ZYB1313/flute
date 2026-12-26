<script setup lang="ts">
/**
 * v4.0.1：长页面的「回到顶部」。
 *
 * 全站文档本身不滚动，滚动发生在各布局 / 各页面自己的内滚容器里，所以这里不监听
 * window。父组件传入一个宿主元素：
 * - 默认监听宿主自己的滚动（后台内容区就是滚动容器）；
 * - `deep` 时在捕获阶段监听宿主内部任何「够大」的滚动区域（阅读区每个页面自己
 *   滚动，宿主只是外壳），按钮作用于最近一次滚动的那个区域。
 * 滚过约 1.5 屏才出现，点击平滑回顶。父元素需要 `position: relative`。
 */
import { onBeforeUnmount, ref, watch } from "vue";

const props = defineProps<{
  /** 宿主元素；挂载前可能为 null。 */
  target: HTMLElement | null;
  /** 监听宿主内部的主滚动区域，而不是宿主本身。 */
  deep?: boolean;
}>();

const visible = ref(false);
let active: HTMLElement | null = null;
let frame = 0;

function measure(): void {
  frame = 0;
  const el = active;
  visible.value = !!el && el.isConnected && el.scrollTop > el.clientHeight * 1.5;
}

function onScroll(event: Event): void {
  const host = props.target;
  const el = event.target;
  if (!host || !(el instanceof HTMLElement)) return;
  if (props.deep) {
    // 只认占宿主大半高度的区域：侧栏目录、下拉菜单、代码块里的小滚动不算。
    if (el !== host && el.clientHeight < host.clientHeight * 0.6) return;
  } else if (el !== host) {
    return;
  }
  active = el;
  if (!frame) frame = requestAnimationFrame(measure);
}

watch(
  () => props.target,
  (el, old) => {
    old?.removeEventListener("scroll", onScroll, true);
    el?.addEventListener("scroll", onScroll, { passive: true, capture: true });
    active = props.deep ? null : el;
    measure();
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  props.target?.removeEventListener("scroll", onScroll, true);
  if (frame) cancelAnimationFrame(frame);
});

/** 换页后旧的滚动区域已卸载，由父组件调用以收起按钮。 */
function reset(): void {
  active = props.deep ? null : props.target;
  measure();
}

defineExpose({ reset });

function toTop(): void {
  const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  active?.scrollTo({ top: 0, behavior: reduce ? "auto" : "smooth" });
}
</script>

<template>
  <transition name="kb-scrolltop">
    <button
      v-if="visible"
      type="button"
      class="kb-scrolltop"
      title="回到顶部"
      aria-label="回到顶部"
      data-test="scroll-top"
      @click="toTop"
    >
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <path
          d="M12 19V5M5.5 11.5 12 5l6.5 6.5"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      </svg>
    </button>
  </transition>
</template>
