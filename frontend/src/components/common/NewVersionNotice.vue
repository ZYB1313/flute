<script setup lang="ts">
/**
 * v4.0.1：网站更新后，已打开的页面提示「有新版本」，并在合适的时机自动刷新。
 *
 * - 打包时的版本号来自 VITE_BUILD_SHA（一键更新执行器构建时传入）；本地开发为 dev，不检测。
 * - 每 5 分钟、以及切回这个标签页时，读一次 /version.json（nginx 统一 no-cache）。
 * - 发现新版本：顶部出现提示条。用户点「立即刷新」或下一次切换页面时整页刷新——
 *   切页本来就要离开当前页，这时刷新不会打断正在输入的内容。
 * - 更新后旧的 JS 分块已从服务器删除，懒加载页面会加载失败（vite:preloadError /
 *   路由报错）。这种情况直接整页刷新到目标地址，用户只会感觉“多加载了一下”。
 */
import { onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";

const BAKED = import.meta.env.VITE_BUILD_SHA ?? "";
const CHECK_EVERY_MS = 5 * 60 * 1000;
const MIN_GAP_MS = 30 * 1000;

const router = useRouter();
const available = ref(false);
const dismissed = ref(false);
let timer: number | undefined;
let lastCheck = 0;

const enabled = BAKED !== "" && BAKED !== "dev";

async function check(): Promise<void> {
  if (!enabled || available.value) return;
  const now = Date.now();
  if (now - lastCheck < MIN_GAP_MS) return;
  lastCheck = now;
  try {
    const res = await fetch(`/version.json?t=${now}`, { cache: "no-store" });
    if (!res.ok) return;
    const data = (await res.json()) as { sha?: string };
    if (data.sha && data.sha !== "dev" && data.sha !== BAKED) available.value = true;
  } catch {
    // 网络抖动或正在切换版本：下次再查。
  }
}

function onVisible(): void {
  if (document.visibilityState === "visible") void check();
}

function hardReload(path?: string): void {
  if (path && path !== window.location.pathname + window.location.search + window.location.hash) {
    window.location.assign(path);
  } else {
    window.location.reload();
  }
}

/** 旧分块加载失败：只刷新一次，避免服务器真出问题时无限循环刷新。 */
function onChunkError(path?: string): void {
  const key = "kbsite.chunk-reload";
  try {
    if (sessionStorage.getItem(key)) return;
    sessionStorage.setItem(key, "1");
    window.setTimeout(() => sessionStorage.removeItem(key), 15000);
  } catch {
    // 无痕模式下 sessionStorage 可能不可用，照样刷新一次。
  }
  hardReload(path);
}

function onPreloadError(event: Event): void {
  event.preventDefault();
  onChunkError();
}

let pendingPath: string | undefined;
const removeGuard = router.beforeEach((to) => {
  pendingPath = to.fullPath;
  if (available.value) {
    hardReload(to.fullPath);
    return false;
  }
  return true;
});
const removeError = router.onError((err: unknown) => {
  const text = String((err as Error)?.message ?? err);
  if (/dynamically imported module|Importing a module script failed|Failed to fetch/i.test(text)) {
    onChunkError(pendingPath);
  }
});

onMounted(() => {
  window.addEventListener("vite:preloadError", onPreloadError);
  if (!enabled) return;
  document.addEventListener("visibilitychange", onVisible);
  window.addEventListener("focus", onVisible);
  timer = window.setInterval(() => void check(), CHECK_EVERY_MS);
  void check();
});

onBeforeUnmount(() => {
  window.removeEventListener("vite:preloadError", onPreloadError);
  document.removeEventListener("visibilitychange", onVisible);
  window.removeEventListener("focus", onVisible);
  window.clearInterval(timer);
  removeGuard();
  removeError();
});

defineExpose({ check });
</script>

<template>
  <transition name="kb-newver">
    <div v-if="available && !dismissed" class="kb-newver" role="status" data-test="new-version">
      <span class="kb-newver__dot" aria-hidden="true" />
      <span>网站已更新到新版本</span>
      <button type="button" class="kb-newver__go" @click="hardReload()">立即刷新</button>
      <button type="button" class="kb-newver__later" aria-label="稍后再说" @click="dismissed = true">稍后</button>
    </div>
  </transition>
</template>

<style scoped>
.kb-newver {
  position: fixed;
  top: 14px;
  left: 50%;
  z-index: calc(var(--z-overlay) + 1);
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px 8px 16px;
  border: 1px solid color-mix(in srgb, var(--c-accent) 35%, var(--c-border));
  border-radius: 999px;
  background: color-mix(in srgb, var(--c-bg-elev) 92%, transparent);
  backdrop-filter: blur(10px);
  box-shadow: var(--shadow-3);
  color: var(--c-text);
  font-size: var(--fs-sm);
  translate: -50% 0;
  white-space: nowrap;
}

.kb-newver__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--c-accent);
  box-shadow: 0 0 0 4px color-mix(in srgb, var(--c-accent) 22%, transparent);
}

.kb-newver button {
  border: 0;
  border-radius: 999px;
  font: inherit;
  cursor: pointer;
  transition:
    background-color var(--t-fast),
    scale var(--t-press);
}

.kb-newver button:active {
  scale: 0.95;
}

.kb-newver__go {
  padding: 5px 12px;
  background: var(--c-accent);
  color: var(--c-text-inverse);
  font-weight: 600;
}

.kb-newver__go:hover {
  background: var(--c-accent-hover);
}

.kb-newver__later {
  padding: 5px 8px;
  background: transparent;
  color: var(--c-text-muted);
}

.kb-newver__later:hover {
  background: var(--c-bg-hover);
}

.kb-newver-enter-active,
.kb-newver-leave-active {
  transition:
    opacity 240ms ease,
    translate 320ms var(--ease-out-soft);
}

.kb-newver-enter-from,
.kb-newver-leave-to {
  opacity: 0;
  translate: -50% -12px;
}

@media (prefers-reduced-motion: reduce) {
  .kb-newver-enter-from,
  .kb-newver-leave-to {
    translate: -50% 0;
  }
}
</style>
