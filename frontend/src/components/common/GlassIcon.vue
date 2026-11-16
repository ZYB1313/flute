<script setup lang="ts">
/**
 * 玻璃质感图标（参照 reactbits Glass Icons 的结构与参数）。
 *
 * 三层叠出来的效果，而不是一个带阴影的圆角块：
 *   1. plate  —— 垫在后面的**倾斜彩色卡片**（默认倾角 30°），提供色彩来源
 *   2. glass  —— 半透明磨砂面板，backdrop-filter 模糊它背后的色卡与页面
 *   3. shine  —— 沿边缘的一道高光，让玻璃有厚度而不是贴纸
 *
 * 悬停时色卡轻微摆动 + 玻璃抬起（对应原组件的 hover='lift'），并跟随指针
 * 做小幅视差（parallax）。所有动效都尊重 prefers-reduced-motion。
 *
 * 为什么不直接引原组件
 * ------------------
 * 那是 React 组件，本项目是 Vue 3。按它的**视觉规格**用 CSS 重实现，比为此
 * 引入 React 运行时或找第三方移植更轻，也没有版本兼容风险。
 */
import { computed, ref } from "vue";

const props = withDefaults(
  defineProps<{
    /** 主色，来自该书专属色板。 */
    hue: string;
    /** 渐变第二色。 */
    hue2: string;
    /** 图标内的文字缩写。 */
    label: string;
    /** 边长（px）。原组件默认 82，列表里用 56 更克制。 */
    size?: number;
    /** 色卡倾角（度），原组件默认 30。 */
    tilt?: number;
  }>(),
  { size: 56, tilt: 30 },
);

const root = ref<HTMLElement | null>(null);
/** 指针视差偏移，单位 px。范围刻意小，避免图标看起来在乱跑。 */
const px = ref(0);
const py = ref(0);

const vars = computed(() => ({
  "--gi-size": `${props.size}px`,
  "--gi-hue": props.hue,
  "--gi-hue2": props.hue2,
  "--gi-tilt": `${props.tilt}deg`,
  "--gi-px": `${px.value}px`,
  "--gi-py": `${py.value}px`,
  // 圆角按边长比例走，对应原组件 roundness=0.6 的观感。
  "--gi-radius": `${Math.round(props.size * 0.3)}px`,
}));

function onMove(e: PointerEvent): void {
  const el = root.value;
  if (!el) return;
  const r = el.getBoundingClientRect();
  // 归一化到 [-1,1]，再乘一个很小的幅度（3px）。
  px.value = ((e.clientX - r.left) / r.width - 0.5) * 6;
  py.value = ((e.clientY - r.top) / r.height - 0.5) * 6;
}

function onLeave(): void {
  px.value = 0;
  py.value = 0;
}
</script>

<template>
  <span
    ref="root"
    class="gi"
    :style="vars"
    aria-hidden="true"
    @pointermove="onMove"
    @pointerleave="onLeave"
  >
    <span class="gi__plate" />
    <span class="gi__glass">
      <span class="gi__shine" />
      <span class="gi__label">{{ label }}</span>
    </span>
  </span>
</template>

<style scoped>
.gi {
  position: relative;
  display: inline-grid;
  place-items: center;
  width: var(--gi-size);
  height: var(--gi-size);
  flex: none;
  /* 给色卡倾斜后留出溢出空间，否则会被卡片裁掉一角。 */
  isolation: isolate;
}

/* 倾斜色卡：颜色本体。它比玻璃略小并旋转，从玻璃四边探出来。 */
.gi__plate {
  position: absolute;
  inset: 12%;
  border-radius: calc(var(--gi-radius) * 0.8);
  background: linear-gradient(140deg, var(--gi-hue), var(--gi-hue2));
  transform: rotate(var(--gi-tilt)) translate(var(--gi-px), var(--gi-py));
  transition: transform 420ms cubic-bezier(0.22, 1, 0.36, 1);
  box-shadow: 0 6px 18px -8px color-mix(in srgb, var(--gi-hue) 70%, transparent);
  z-index: 0;
}

/* 玻璃面板：半透明 + 背景模糊。tint 用主色低浓度染一点，避免纯灰。 */
.gi__glass {
  position: relative;
  z-index: 1;
  display: grid;
  place-items: center;
  width: 100%;
  height: 100%;
  border-radius: var(--gi-radius);
  background: color-mix(in srgb, var(--gi-hue) 12%, rgba(255, 255, 255, 0.1));
  backdrop-filter: blur(6px) saturate(1.25);
  border: 1px solid rgba(255, 255, 255, 0.28);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.4),
    inset 0 -1px 0 rgba(0, 0, 0, 0.12),
    0 8px 22px -12px rgba(0, 0, 0, 0.5);
  transition: transform 420ms cubic-bezier(0.22, 1, 0.36, 1);
  overflow: hidden;
}

/* 边缘高光：一道斜向渐变，模拟光从左上打到玻璃边上。 */
.gi__shine {
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background: linear-gradient(
    135deg,
    rgba(255, 255, 255, 0.5) 0%,
    rgba(255, 255, 255, 0.08) 32%,
    transparent 55%
  );
  pointer-events: none;
}

.gi__label {
  position: relative;
  font-size: calc(var(--gi-size) * 0.3);
  font-weight: 700;
  letter-spacing: 0.02em;
  color: #fff;
  text-shadow: 0 1px 3px rgba(0, 0, 0, 0.45);
  line-height: 1;
}

/* 悬停：玻璃抬起、色卡反向摆一点，形成层次错动。 */
.gi:hover .gi__glass {
  transform: translateY(-3px);
}

.gi:hover .gi__plate {
  transform: rotate(calc(var(--gi-tilt) * -0.55))
    translate(var(--gi-px), var(--gi-py)) scale(1.04);
}

@media (prefers-reduced-motion: reduce) {
  .gi__plate,
  .gi__glass {
    transition: none;
  }
  .gi:hover .gi__glass,
  .gi:hover .gi__plate {
    transform: rotate(var(--gi-tilt));
  }
}
</style>
