<script setup lang="ts">
/**
 * 在沙箱里运行一段 HTML。
 *
 * iframe 加载后端的空外壳（响应头禁网络、无同源权限），再用 postMessage 把 HTML 送进去。
 * 里面的脚本读不到登录态、碰不到外面的页面，也发不出任何请求。不要给 sandbox 加
 * allow-same-origin，那会让以上全部失效。
 */
import { onBeforeUnmount, onMounted, ref, watch } from "vue";

import { BASE_URL } from "@/api/client";

const props = defineProps<{ html: string; title?: string }>();

const frame = ref<HTMLIFrameElement | null>(null);
const height = ref(320);
const wide = ref(false);
const generation = ref(0);

/** 让外面知道内容多高；放在最后，页面自己的脚本出错也不影响它。 */
const REPORT = `<script>(function(){var last=0;function send(){var d=document.documentElement,b=document.body;
var h=Math.max(d?d.offsetHeight:0,b?b.scrollHeight:0);if(Math.abs(h-last)>6){last=h;parent.postMessage({fluteModule:"height",h:h},"*")}}
if(window.ResizeObserver&&document.body)new ResizeObserver(send).observe(document.body);addEventListener("load",send);setTimeout(send,300)})()<\/script>`;

function onMessage(event: MessageEvent): void {
  if (event.source !== frame.value?.contentWindow) return;
  const data = event.data as { fluteModule?: string; h?: number } | null;
  if (data?.fluteModule === "ready") {
    // 沙箱页的来源是 null，只能用 "*"；接收方由上面的 contentWindow 限定。
    frame.value?.contentWindow?.postMessage({ fluteHtml: props.html + REPORT }, "*");
  } else if (data?.fluteModule === "height" && Number.isFinite(data.h)) {
    height.value = Math.min(1200, Math.max(120, Math.ceil(data.h!)));
  }
}

function onKey(event: KeyboardEvent): void {
  if (event.key === "Escape") wide.value = false;
}

watch(() => props.html, () => (generation.value += 1));
onMounted(() => {
  window.addEventListener("message", onMessage);
  window.addEventListener("keydown", onKey);
});
onBeforeUnmount(() => {
  window.removeEventListener("message", onMessage);
  window.removeEventListener("keydown", onKey);
});
</script>

<template>
  <div class="module" :class="{ 'module--wide': wide }">
    <iframe
      :key="generation"
      ref="frame"
      class="module__frame"
      sandbox="allow-scripts"
      referrerpolicy="no-referrer"
      :title="title || '互动模块'"
      :src="`${BASE_URL}/ai/charts/frame`"
      :style="wide ? undefined : { height: `${height}px` }"
    />
    <div class="module__bar">
      <button type="button" @click="generation += 1">重新开始</button>
      <button type="button" @click="wide = !wide">{{ wide ? "还原" : "放大" }}</button>
    </div>
  </div>
</template>

<style scoped>
.module {
  overflow: hidden;
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: #fff;
}

.module--wide {
  position: fixed;
  inset: var(--sp-4);
  z-index: 1200;
  display: flex;
  flex-direction: column;
  box-shadow: var(--shadow-3);
}

.module__frame {
  display: block;
  width: 100%;
  border: 0;
  /* 模块自己决定配色，外面固定白底，深色主题下文字才不会看不见。 */
  background: #fff;
}

.module--wide .module__frame {
  flex: 1;
}

.module__bar {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-2);
  padding: var(--sp-1) var(--sp-2);
  border-top: 1px solid var(--c-border);
  background: var(--c-bg-sunken);
}

.module__bar button {
  min-height: 32px;
  padding: 0 var(--sp-3);
  border: 0;
  border-radius: var(--r-md);
  background: transparent;
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.module__bar button:hover {
  color: var(--c-accent);
}
</style>
