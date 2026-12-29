<script setup lang="ts">
/**
 * v4.2.0 首页首屏：大问题舞台。
 *
 * 一块只放一个主张、一条证据、一个动作：
 *   主张 = 按时间的问候＋选中的大问题；
 *   证据 = 它拆成的子问题链，已解决的点亮；
 *   动作 = 接着解决下一问（或从指针停留的那一问开始）。
 * 数据来自 GET /pbl/paths（学习路径＝一个大问题拆成的一串小问题）。
 * 取不到时退回问题库入口，首页其余部分照常。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

import { fetchFacets, fetchPaths, type MicroCard, type PathSummary } from "@/api/pbl";
import { greetingFor } from "@/utils/greeting";

defineProps<{ name?: string }>();
const emit = defineEmits<{ (e: "rename"): void }>();

const router = useRouter();

/** 按进入页面时的本地时间问候；停留跨过时段时每分钟校正一次。 */
const greeting = ref(greetingFor());
let clock: ReturnType<typeof setInterval> | undefined;
onMounted(() => {
  clock = setInterval(() => (greeting.value = greetingFor()), 60_000);
});
onBeforeUnmount(() => clearInterval(clock));

const paths = ref<PathSummary[]>([]);
const total = ref<number | null>(null);
const loaded = ref(false);
const picked = ref(0);
/** 指针或焦点停在哪一问；null 表示看「下一问」。 */
const hover = ref<number | null>(null);

async function load(): Promise<void> {
  try {
    const { items } = await fetchPaths();
    // 没做完的大问题排前面：首页是来推进的。
    paths.value = [...items].sort((a, b) => Number(a.completed) - Number(b.completed));
  } catch {
    paths.value = [];
  }
  if (!paths.value.length) {
    try {
      total.value = (await fetchFacets()).total;
    } catch {
      total.value = null;
    }
  }
  loaded.value = true;
}
onMounted(load);

const path = computed<PathSummary | null>(() => paths.value[picked.value] ?? null);
watch(picked, () => (hover.value = null));

const nextIndex = computed(() => {
  const items = path.value?.items ?? [];
  const i = items.findIndex((m) => m.progress !== "done");
  return i;
});

const focusIndex = computed(() => hover.value ?? (nextIndex.value >= 0 ? nextIndex.value : null));
const focusItem = computed<MicroCard | null>(() =>
  focusIndex.value === null ? null : (path.value?.items[focusIndex.value] ?? null),
);

/** 进度线：已解决的子问题占比。 */
const fill = computed(() => {
  const p = path.value;
  if (!p || p.total <= 1) return p?.completed ? 1 : 0;
  return Math.min(1, p.done / (p.total - 1));
});

const actionLabel = computed(() => {
  const p = path.value;
  if (!p) return "挑一个问题";
  if (hover.value !== null) return `从第 ${hover.value + 1} 问开始`;
  if (p.completed) return "看结项评审";
  if (p.done === 0) return "开始解决";
  return `接着解决第 ${nextIndex.value + 1} 问`;
});

function go(index?: number): void {
  const p = path.value;
  if (!p) {
    void router.push({ name: "project" });
    return;
  }
  const i = index ?? (hover.value !== null ? hover.value : nextIndex.value);
  const item = i >= 0 ? p.items[i] : undefined;
  if (!item || (p.completed && index === undefined && hover.value === null)) {
    void router.push({ name: "pbl-path", params: { code: p.code } });
    return;
  }
  void router.push({ name: "pbl-micro", params: { code: item.code } });
}

/** 再点一次已选中的大问题：进它的全貌页。 */
function openPath(): void {
  const p = path.value;
  if (p) void router.push({ name: "pbl-path", params: { code: p.code } });
}

function onKey(event: KeyboardEvent): void {
  const n = paths.value.length;
  if (n < 2) return;
  if (event.key === "ArrowRight") picked.value = (picked.value + 1) % n;
  else if (event.key === "ArrowLeft") picked.value = (picked.value - 1 + n) % n;
  else return;
  event.preventDefault();
}
</script>

<template>
  <section class="stage" aria-labelledby="stage-title" data-test="home-big">
    <h1 id="stage-title" class="stage__title">
      {{ greeting }}<template v-if="name">，<button
        type="button"
        class="stage__name"
        title="点击修改昵称"
        data-test="home-hero-nickname"
        @click="emit('rename')"
      >{{ name }}</button></template>
    </h1>

    <div
      v-if="paths.length > 1"
      class="stage__tabs"
      role="tablist"
      aria-label="大问题"
      @keydown="onKey"
    >
      <button
        v-for="(p, i) in paths"
        :key="p.code"
        type="button"
        role="tab"
        class="stage__tab"
        :class="{ 'is-on': i === picked, 'is-done': p.completed }"
        :aria-selected="i === picked"
        :tabindex="i === picked ? 0 : -1"
        :data-test="`home-big-tab-${p.code}`"
        :title="i === picked ? '查看全貌' : undefined"
        @click="i === picked ? openPath() : (picked = i)"
      >
        {{ p.title }}
      </button>
    </div>

    <Transition name="stage-swap" mode="out-in">
      <div v-if="path" :key="path.code" class="stage__card">
        <router-link
          v-if="paths.length < 2"
          class="stage__problem"
          :to="{ name: 'pbl-path', params: { code: path.code } }"
          data-test="home-big-title"
        >
          {{ path.title }}
        </router-link>

        <ol
          class="stage__chain"
          :style="{ '--fill': fill }"
          :aria-label="`${path.total} 个子问题，已解决 ${path.done} 个`"
          @pointerleave="hover = null"
        >
          <li
            v-for="(m, i) in path.items"
            :key="m.code"
            class="stage__node"
            :class="[
              `is-${m.progress}`,
              { 'is-next': i === nextIndex, 'is-focus': i === focusIndex },
            ]"
            :style="{ '--i': i }"
          >
            <button
              type="button"
              :aria-label="`第 ${i + 1} 问：${m.question}`"
              :data-test="`home-big-node-${i}`"
              @pointerenter="hover = i"
              @focus="hover = i"
              @blur="hover = null"
              @click="go(i)"
            >
              <svg v-if="m.progress === 'done'" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                <path d="m3.5 8.5 3 3 6-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
              <span v-else aria-hidden="true">{{ i + 1 }}</span>
            </button>
          </li>
        </ol>

        <div class="stage__foot">
          <p class="stage__focus" aria-live="polite" data-test="home-big-focus">
            <span class="stage__count">{{ path.done }}/{{ path.total }}</span>
            <span class="stage__q">{{ focusItem ? focusItem.question : "全部子问题已解决" }}</span>
          </p>

          <button type="button" class="stage__go" data-test="home-big-go" @click="go()">
            {{ actionLabel }}
            <svg viewBox="0 0 16 16" width="15" height="15" fill="none" aria-hidden="true">
              <path d="M3 8h9M8.5 4.5 12 8l-3.5 3.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </div>
      </div>

      <div v-else-if="loaded" key="empty" class="stage__card stage__card--empty">
        <p class="stage__focus">
          <span v-if="total" class="stage__count">{{ total }}</span>
          <span class="stage__q">{{ total ? "个来自竞赛与工程的真实问题" : "问题库" }}</span>
        </p>
        <button type="button" class="stage__go" data-test="home-big-go" @click="go()">
          {{ actionLabel }}
          <svg viewBox="0 0 16 16" width="15" height="15" fill="none" aria-hidden="true">
            <path d="M3 8h9M8.5 4.5 12 8l-3.5 3.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
      </div>
    </Transition>
  </section>
</template>

<style scoped>
.stage {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  margin-bottom: var(--sp-5);
}

.stage__title {
  margin: 0;
  font-size: clamp(1.6rem, 1.2rem + 1.6vw, 2.3rem);
  font-weight: 720;
  letter-spacing: -0.02em;
  line-height: 1.25;
  color: var(--c-text);
}

.stage__name {
  padding: 0;
  border: none;
  border-bottom: 2px dashed var(--c-text-muted);
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
  transition: border-color 200ms ease, color 200ms ease;
}
.stage__name:hover {
  border-bottom-color: var(--c-project);
  color: var(--c-project);
}

.stage__tabs {
  display: flex;
  gap: var(--sp-2);
  overflow-x: auto;
  scrollbar-width: none;
}
.stage__tab {
  flex: none;
  min-height: 36px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: 999px;
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
  transition: color 200ms ease, border-color 200ms ease, background-color 200ms ease;
  box-shadow: var(--nm-raised-sm);
}
.stage__tab:hover {
  color: var(--c-text);
  border-color: var(--c-project);
}
/* 选中的大问题 = 按下去的键：凹陷，文字换项目色。 */
.stage__tab.is-on {
  border-color: transparent;
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
  color: var(--c-project);
  font-weight: 650;
}
.stage__tab.is-done:not(.is-on) {
  text-decoration: line-through;
  text-decoration-color: color-mix(in srgb, var(--c-text-muted) 60%, transparent);
}

.stage__card {
  display: grid;
  gap: var(--sp-4);
  padding: clamp(var(--sp-4), 3vw, var(--sp-6));
  border: 1px solid var(--nm-edge);
  border-radius: 24px;
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised-lg);
}

.stage__problem {
  font-size: clamp(1.25rem, 1rem + 1vw, 1.7rem);
  font-weight: 700;
  line-height: 1.35;
  color: var(--c-text);
  text-decoration: none;
}
.stage__problem:hover {
  color: var(--c-project);
}

/* 子问题链：一条底线＋按完成度填充的进度线，节点等距排开。 */
.stage__chain {
  --node: 40px;
  position: relative;
  display: flex;
  justify-content: space-between;
  gap: var(--sp-2);
  margin: 0;
  padding: 0;
  list-style: none;
}
.stage__chain::before,
.stage__chain::after {
  content: "";
  position: absolute;
  top: calc(var(--node) / 2 - 3px);
  left: calc(var(--node) / 2);
  right: calc(var(--node) / 2);
  height: 6px;
  border-radius: 6px;
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}
.stage__chain::after {
  background: var(--c-project);
  transform-origin: left;
  transform: scaleX(var(--fill));
  animation: chain-grow 900ms var(--ease-out-soft, ease-out) both;
}
@keyframes chain-grow {
  from {
    transform: scaleX(0);
  }
}

.stage__node {
  position: relative;
  z-index: 1;
}
.stage__node button {
  display: grid;
  place-items: center;
  width: var(--node);
  height: var(--node);
  border: 2px solid transparent;
  border-radius: 50%;
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised-sm);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
  font-weight: 700;
  cursor: pointer;
  animation: node-pop 420ms var(--ease-out-soft, ease-out) both;
  animation-delay: calc(var(--i) * 70ms);
  transition: transform 200ms ease, border-color 200ms ease, background-color 200ms ease, color 200ms ease;
}
@keyframes node-pop {
  from {
    opacity: 0;
    transform: scale(0.6);
  }
}
.stage__node.is-done button {
  border-color: var(--c-project);
  background: var(--c-project);
  color: var(--c-text-inverse);
}
.stage__node.is-active button {
  border-color: var(--c-project);
  color: var(--c-project);
}
.stage__node.is-next button {
  border-color: var(--c-project);
  color: var(--c-project);
  box-shadow: 0 0 0 0 color-mix(in srgb, var(--c-project) 45%, transparent);
  animation:
    node-pop 420ms var(--ease-out-soft, ease-out) both,
    node-pulse 2s ease-out 1s infinite;
  animation-delay: calc(var(--i) * 70ms), 1s;
}
@keyframes node-pulse {
  0% {
    box-shadow: 0 0 0 0 color-mix(in srgb, var(--c-project) 45%, transparent);
  }
  70%,
  100% {
    box-shadow: 0 0 0 12px transparent;
  }
}
.stage__node.is-focus button {
  transform: scale(1.14);
}
.stage__node button:focus-visible {
  outline: 2px solid var(--c-project);
  outline-offset: 3px;
}

.stage__foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-4);
}

.stage__focus {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: baseline;
  gap: var(--sp-3);
  min-height: 1.6em;
  margin: 0;
}
.stage__count {
  flex: none;
  font-size: var(--fs-lg);
  font-weight: 750;
  font-variant-numeric: tabular-nums;
  color: var(--c-project);
}
.stage__q {
  min-width: 0;
  font-size: var(--fs-base);
  color: var(--c-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stage__go {
  flex: none;
  justify-self: end;
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  min-height: 48px;
  padding: 0 var(--sp-5);
  border: none;
  border-radius: 999px;
  background: var(--c-project);
  color: var(--c-text-inverse);
  box-shadow: var(--nm-accent-raised);
  font: inherit;
  font-size: var(--fs-base);
  font-weight: 700;
  cursor: pointer;
  transition: filter 200ms ease, transform 200ms ease, box-shadow 160ms ease;
}

.stage__go:active {
  box-shadow: var(--nm-accent-pressed);
  transform: none;
}
.stage__go:hover {
  filter: brightness(1.08);
  transform: translateX(2px);
}
.stage__go:focus-visible {
  outline: 2px solid var(--c-project);
  outline-offset: 3px;
}

.stage__card--empty {
  grid-template-columns: 1fr auto;
  align-items: center;
}

.stage-swap-enter-active,
.stage-swap-leave-active {
  transition: opacity 200ms ease, transform 200ms ease;
}
.stage-swap-enter-from {
  opacity: 0;
  transform: translateY(6px);
}
.stage-swap-leave-to {
  opacity: 0;
  transform: translateY(-6px);
}

@media (max-width: 560px) {
  .stage__chain {
    --node: 32px;
  }
  .stage__foot {
    flex-direction: column;
    align-items: stretch;
  }
  .stage__go {
    justify-self: stretch;
    justify-content: center;
  }
}

@media (prefers-reduced-motion: reduce) {
  .stage__chain::after,
  .stage__node button,
  .stage__node.is-next button {
    animation: none;
  }
}
</style>
