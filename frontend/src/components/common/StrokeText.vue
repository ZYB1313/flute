<script setup lang="ts">
/**
 * 描边文字动画 —— 用户提供的 StrokeText（React + GSAP）的 Vue 移植。
 *
 * 视觉流程与源码一致：
 *   1. 每个字的轮廓按 stroke-dashoffset 逐笔"写"出来（错峰启动）；
 *   2. 写完后一道擦除从左到右把填充色 revealed 出来；
 *   3. 可选的投影随之浮现。
 *
 * 为什么不引 GSAP
 * --------------
 * 源码用 GSAP 驱动，但这里需要的只是「若干属性随时间缓动」——浏览器原生
 * Web Animations API（element.animate）完全覆盖，且零依赖、零额外 JS 体积。
 * 服务器只有 2GB 内存、前端首屏要轻，能不加库就不加。
 *
 * 相对源码的裁剪：只保留本项目用到的 solid 描边 + wipe 填充 + mount 触发；
 * dotted/dashed、hover/scroll/loop、marching 等分支不搬（欢迎动画用不到）。
 * prefers-reduced-motion 时直接呈现完成态，不做动画。
 */
import { nextTick, onBeforeUnmount, onMounted, ref, useId, watch } from "vue";

const props = withDefaults(
  defineProps<{
    text: string;
    strokeColor?: string;
    fillColor?: string;
    strokeWidth?: number;
    drawDuration?: number;
    fillDelay?: number;
    stagger?: number;
    fontSize?: number;
    fontWeight?: number;
    fontFamily?: string;
    letterSpacing?: number;
    shadow?: boolean;
    shadowColor?: string;
  }>(),
  {
    strokeColor: "#8ab4ff",
    fillColor: "#f2f6ff",
    strokeWidth: 1.4,
    drawDuration: 1.6,
    fillDelay: 0.2,
    stagger: 0.05,
    fontSize: 96,
    fontWeight: 800,
    fontFamily: "inherit",
    letterSpacing: 0,
    shadow: true,
    shadowColor: "",
  },
);

const emit = defineEmits<{ done: [] }>();

const root = ref<HTMLElement | null>(null);
const strokeText = ref<SVGTextElement | null>(null);
const wipeRect = ref<SVGRectElement | null>(null);
const shadowFlood = ref<SVGFEDropShadowElement | null>(null);
const ready = ref(false);

const baseId = useId().replace(/[^a-zA-Z0-9_-]/g, "");
const wipeId = `stroke-wipe-${baseId}`;
const shadowId = `stroke-shadow-${baseId}`;

const chars = Array.from(props.text);
/** dash 长度取一个足够覆盖任何字形的值，与源码同策略。 */
const dash = Math.max(props.fontSize * 7, 200);

let animations: Animation[] = [];
let doneTimer: ReturnType<typeof setTimeout> | null = null;
let finished = false;

const fontStyle = {
  fontFamily: props.fontFamily,
  fontSize: `${props.fontSize}px`,
  fontWeight: String(props.fontWeight),
  letterSpacing: `${props.letterSpacing}px`,
};

function cleanup(): void {
  animations.forEach((a) => a.cancel());
  animations = [];
  if (doneTimer) clearTimeout(doneTimer);
  doneTimer = null;
}

function finish(): void {
  if (finished) return;
  finished = true;
  emit("done");
}

/** 测量字形包围盒，确定 viewBox 与擦除区域。 */
function measure(): { x: number; y: number; width: number; height: number } | null {
  const el = strokeText.value;
  if (!el) return null;
  let bbox: DOMRect;
  try {
    bbox = el.getBBox();
  } catch {
    return null;
  }
  if (!bbox || !bbox.width) return null;
  const pad = Math.max(props.strokeWidth, props.fontSize * 0.1);
  return {
    x: bbox.x - pad,
    y: bbox.y - pad,
    width: bbox.width + pad * 2,
    height: bbox.height + pad * 2,
  };
}

const box = ref<{ x: number; y: number; width: number; height: number } | null>(null);

async function play(): Promise<void> {
  cleanup();
  finished = false;
  await nextTick();
  const b = measure();
  if (!b) return;
  box.value = b;
  ready.value = true;
  await nextTick();

  const rootEl = root.value;
  if (!rootEl) return;
  const strokes = Array.from(rootEl.querySelectorAll<SVGTSpanElement>("[data-stroke-char]"));
  const wipe = wipeRect.value;
  const drop = shadowFlood.value;
  if (!strokes.length) return;

  const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
  const fillDuration = Math.max(0.4, props.drawDuration * 0.5);
  const lift = props.fontSize * 0.06;

  if (reduce) {
    // 直接完成态：描边画满、擦除全开、投影浮现。
    strokes.forEach((s) => {
      s.style.strokeDasharray = String(dash);
      s.style.strokeDashoffset = "0";
    });
    if (wipe) {
      wipe.setAttribute("x", String(b.x));
      wipe.setAttribute("width", String(b.width));
    }
    if (drop) {
      drop.setAttribute("dx", String(lift));
      drop.setAttribute("dy", String(lift));
      drop.setAttribute("flood-opacity", "0.5");
    }
    finish();
    return;
  }

  // 起始态：描边全部藏进 dashoffset，擦除宽度为 0。
  strokes.forEach((s) => {
    s.style.strokeDasharray = String(dash);
    s.style.strokeDashoffset = String(dash);
  });
  if (wipe) {
    wipe.setAttribute("x", String(b.x));
    wipe.setAttribute("y", String(b.y));
    wipe.setAttribute("height", String(b.height));
    wipe.setAttribute("width", "0");
  }

  const ease = "cubic-bezier(0.22, 1, 0.36, 1)";
  strokes.forEach((s, i) => {
    animations.push(
      s.animate(
        [{ strokeDashoffset: String(dash) }, { strokeDashoffset: "0" }],
        {
          duration: props.drawDuration * 1000,
          delay: i * props.stagger * 1000,
          easing: ease,
          fill: "forwards",
        },
      ),
    );
  });

  const wipeStart = (props.drawDuration + props.fillDelay) * 1000;
  if (wipe) {
    animations.push(
      wipe.animate(
        [{ width: "0px" }, { width: `${b.width}px` }],
        { duration: fillDuration * 1000, delay: wipeStart, easing: "ease-in-out", fill: "forwards" },
      ),
    );
  }
  if (drop && props.shadow) {
    animations.push(
      drop.animate(
        [
          { dx: "0px", dy: "0px", floodOpacity: "0" },
          { dx: `${lift}px`, dy: `${lift}px`, floodOpacity: "0.5" },
        ],
        {
          duration: fillDuration * 1400,
          delay: wipeStart + fillDuration * 300,
          easing: "cubic-bezier(0.16, 1, 0.3, 1)",
          fill: "forwards",
        },
      ),
    );
  }

  // 总时长 = 最后一个字的描边结束 与 擦除+投影结束 的较大者。
  const drawEnd = (strokes.length - 1) * props.stagger + props.drawDuration;
  const fillEnd = props.drawDuration + props.fillDelay + fillDuration * 1.7;
  const totalMs = Math.max(drawEnd, fillEnd) * 1000 + 60;
  doneTimer = setTimeout(finish, totalMs);
}

onMounted(() => {
  void play();
  // 字体晚到时重新测量并重播，避免按回退字体量出的盒子裁字。
  document.fonts?.ready.then(() => {
    if (!finished) void play();
  }).catch(() => undefined);
});

watch(() => props.text, () => void play());

onBeforeUnmount(cleanup);

defineExpose({ replay: play });
</script>

<template>
  <span
    ref="root"
    class="stroke-text"
    role="img"
    :aria-label="text"
    :style="{ '--stroke-text-width': `${box ? box.width : 600}px` }"
  >
    <svg
      class="stroke-text__svg"
      :viewBox="box ? `${box.x} ${box.y} ${box.width} ${box.height}` : `0 ${-fontSize} 600 ${fontSize * 1.3}`"
      preserveAspectRatio="xMidYMid meet"
      aria-hidden="true"
      :style="ready ? undefined : { visibility: 'hidden' }"
    >
      <defs>
        <clipPath :id="wipeId" clipPathUnits="userSpaceOnUse">
          <rect ref="wipeRect" :x="box?.x ?? 0" :y="box?.y ?? 0" width="0" :height="box?.height ?? 0" />
        </clipPath>
        <filter
          v-if="shadow"
          :id="shadowId"
          filterUnits="userSpaceOnUse"
          color-interpolation-filters="sRGB"
          :x="(box?.x ?? 0) - fontSize"
          :y="(box?.y ?? 0) - fontSize"
          :width="(box?.width ?? 600) + fontSize * 2"
          :height="(box?.height ?? 200) + fontSize * 2"
        >
          <feDropShadow
            ref="shadowFlood"
            dx="0"
            dy="0"
            :stdDeviation="fontSize * 0.016"
            :flood-color="shadowColor || strokeColor"
            flood-opacity="0"
          />
        </filter>
      </defs>

      <!-- 描边层：逐字 tspan，供 WAAPI 分别驱动 dashoffset。 -->
      <text
        ref="strokeText"
        class="stroke-text__stroke"
        x="0"
        y="0"
        fill="none"
        :stroke="strokeColor"
        :stroke-width="strokeWidth"
        stroke-linejoin="round"
        stroke-linecap="round"
        :style="fontStyle"
      >
        <tspan v-for="(ch, i) in chars" :key="`s-${i}`" data-stroke-char>{{ ch }}</tspan>
      </text>

      <!-- 填充层：被擦除 clipPath 逐渐揭示。 -->
      <g :filter="shadow ? `url(#${shadowId})` : undefined">
        <text
          class="stroke-text__fill"
          x="0"
          y="0"
          :fill="fillColor"
          stroke="none"
          :style="fontStyle"
          :clip-path="`url(#${wipeId})`"
        >
          <tspan v-for="(ch, i) in chars" :key="`f-${i}`">{{ ch }}</tspan>
        </text>
      </g>
    </svg>
  </span>
</template>

<style scoped>
.stroke-text {
  display: block;
  width: 100%;
  line-height: 0;
}

.stroke-text__svg {
  display: block;
  width: 100%;
  max-width: var(--stroke-text-width, 600px);
  height: auto;
  margin: 0 auto;
  overflow: visible;
}

.stroke-text__stroke,
.stroke-text__fill {
  user-select: none;
}
</style>
