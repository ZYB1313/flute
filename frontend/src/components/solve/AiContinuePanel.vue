<script setup lang="ts">
/**
 * V2.1.3（需求一/二）：AI 补写独立只读面板。
 *
 * * 内容只进本面板，绝不改动学生已输入的步骤；
 * * AiMarkdown 渲染（KaTeX 公式 + Markdown + 化学式 \mathrm），随流式输出
 *   自然向下延伸（不限高、不内滚，页面随内容增长）；
 * * 右上角可独立切换深浅色：默认跟随全局主题，点一下锁定为相反色，
 *   再点回到跟随。局部覆盖只作用于本面板（CSS 变量在面板根重定义）。
 */
import { computed, ref } from "vue";

import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import { useUiStore } from "@/stores/ui";

const props = defineProps<{
  text: string;
  streaming: boolean;
  error?: string | null;
}>();

const emit = defineEmits<{ close: []; retry: [] }>();

const ui = useUiStore();

/** 局部主题：null=跟随全局；否则锁定为指定色。 */
const localTheme = ref<"light" | "dark" | null>(null);
const effectiveTheme = computed<"light" | "dark">(
  () => localTheme.value ?? ui.resolvedTheme,
);

function toggleTheme(): void {
  localTheme.value = effectiveTheme.value === "dark" ? "light" : "dark";
}
</script>

<template>
  <section
    class="ai-continue"
    :data-solve-theme="effectiveTheme"
    data-test="solve-continue-panel"
    aria-label="AI 补写面板"
  >
    <header class="ai-continue__head">
      <span class="ai-continue__badge">
        AI 补写 · 到下一关键步前
        <span v-if="props.streaming" class="ai-continue__live" aria-hidden="true" />
      </span>
      <div class="ai-continue__tools">
        <button
          type="button"
          class="ai-continue__tool"
          :aria-label="effectiveTheme === 'dark' ? '切换为浅色' : '切换为深色'"
          :title="localTheme === null ? '当前跟随全局主题，点击锁定相反色' : '点击切换深浅色'"
          data-test="solve-continue-theme"
          @click="toggleTheme"
        >
          <svg v-if="effectiveTheme === 'dark'" viewBox="0 0 24 24" width="16" height="16" fill="none" aria-hidden="true">
            <circle cx="12" cy="12" r="4.2" stroke="currentColor" stroke-width="1.8" />
            <path d="M12 2.5v2.4M12 19.1v2.4M2.5 12h2.4M19.1 12h2.4M5 5l1.7 1.7M17.3 17.3L19 19M19 5l-1.7 1.7M6.7 17.3L5 19" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
          </svg>
          <svg v-else viewBox="0 0 24 24" width="16" height="16" fill="none" aria-hidden="true">
            <path d="M20 13.2A8.1 8.1 0 0 1 10.8 4a8.1 8.1 0 1 0 9.2 9.2Z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" />
          </svg>
        </button>
        <button
          type="button"
          class="ai-continue__tool"
          aria-label="关闭补写面板"
          data-test="solve-continue-close"
          @click="emit('close')"
        >
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" aria-hidden="true">
            <path d="M6 6l12 12M18 6L6 18" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
          </svg>
        </button>
      </div>
    </header>

    <div class="ai-continue__body">
      <AiMarkdown :text="props.text" />
      <span v-if="props.streaming" class="ai-continue__cursor" aria-hidden="true" />
      <p v-if="!props.text && props.streaming" class="ai-continue__waiting">
        正在准备补写…
      </p>
    </div>

    <p v-if="props.error" class="ai-continue__error" role="alert" data-test="solve-continue-error">
      {{ props.error }}
      <button type="button" class="ai-continue__retry" data-test="solve-continue-retry" @click="emit('retry')">
        重试
      </button>
    </p>
  </section>
</template>

<style scoped>
.ai-continue {
  /* 默认跟随全局令牌；局部主题在下方按 data-solve-theme 覆盖。 */
  background: var(--c-bg-elev);
  color: var(--c-text);
  border: 1px solid var(--nm-edge);
  border-left: 3px solid var(--c-accent);
  border-radius: var(--r-lg);
  box-shadow: var(--shadow-1);
  padding: var(--sp-3) var(--sp-4);
  margin: var(--sp-3) 0;
}

/* ---- 局部深色覆盖（值与 tokens.css html[data-theme="dark"] 一致） ---- */
.ai-continue[data-solve-theme="dark"] {
  --c-bg-elev: #15181d;
  --c-bg-sunken: #08090b;
  --c-bg-hover: #222831;
  --c-border: #3b424d;
  --c-border-strong: #5f6976;
  --c-text: #f5f7fa;
  --c-text-muted: #c4cbd5;
  --c-text-faint: #949dab;
  --c-accent: #7fb2ff;
  --c-accent-hover: #8ab4ff;
  --c-accent-soft: #1e2a41;
  --c-success: #4cc38a;
  --c-warning: #e0b356;
  --c-danger: #f07178;
  --co-answer-edge: #4cc38a;
  --co-answer-bg: #16281f;
  --co-answer-title: #7fdcae;
  --co-hint-edge: #6ea1ff;
  --co-hint-bg: #172236;
  --co-hint-title: #9dc0ff;
  --co-summary-edge: #a78bfa;
  --co-summary-bg: #211c33;
  --co-summary-title: #c4b0ff;
  --co-notice-edge: #e0b356;
  --co-notice-bg: #2c2416;
  --co-notice-title: #f0cd85;
  --co-danger-edge: #f07178;
  --co-danger-bg: #2e1a1c;
  --co-danger-title: #ffa3a8;
  --co-neutral-edge: #7b838e;
  --co-neutral-bg: #22252b;
  --co-neutral-title: #b3bac4;
  --shadow-1: none;
  --nm-edge: var(--c-border-strong);
  --nm-raised-sm: none;
  --nm-raised: none;
  --nm-inset-sm: none;
  --nm-inset: none;
  --r-lg: 8px;
}

/* ---- 局部浅色覆盖（值与 tokens.css :root 一致） ---- */
.ai-continue[data-solve-theme="light"] {
  --c-bg-elev: #ffffff;
  --c-bg-sunken: #eef0f3;
  --c-bg-hover: #f0f2f5;
  --c-border: #e2e5ea;
  --c-border-strong: #cdd2da;
  --c-text: #1f2328;
  --c-text-muted: #616a76;
  --c-text-faint: #8b939e;
  --c-accent: #2f6feb;
  --c-accent-hover: #2459c9;
  --c-accent-soft: #e8f0fe;
  --c-success: #1f9d55;
  --c-warning: #b7791f;
  --c-danger: #c62f2f;
  --co-answer-edge: #1f9d55;
  --co-answer-bg: #eaf7f0;
  --co-answer-title: #14713d;
  --co-hint-edge: #2f6feb;
  --co-hint-bg: #eaf1fe;
  --co-hint-title: #1f4fa8;
  --co-summary-edge: #7c5cd6;
  --co-summary-bg: #f1edfc;
  --co-summary-title: #55399e;
  --co-notice-edge: #b7791f;
  --co-notice-bg: #fdf4e3;
  --co-notice-title: #8a5a12;
  --co-danger-edge: #c62f2f;
  --co-danger-bg: #fdedec;
  --co-danger-title: #9c2020;
  --co-neutral-edge: #8b939e;
  --co-neutral-bg: #f0f2f5;
  --co-neutral-title: #4a525c;
  --shadow-1: 0 1px 2px rgb(16 22 26 / 7%);
}

.ai-continue__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
}

.ai-continue__badge {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--c-accent);
  background: var(--c-accent-soft);
  border-radius: 999px;
  padding: 2px var(--sp-3);
}

.ai-continue__live {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--c-accent);
  animation: ai-continue-pulse 1.1s ease-in-out infinite;
}

@keyframes ai-continue-pulse {
  0%, 100% { opacity: 0.35; }
  50% { opacity: 1; }
}

.ai-continue__tools {
  display: inline-flex;
  gap: var(--sp-1);
}

/* 触控目标 ≥44px（平板/电脑统一，与答题面板主题按钮一致）。 */
.ai-continue__tool {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  cursor: pointer;
  transition: background var(--t-fast), color var(--t-fast);
  box-shadow: var(--nm-raised);
}

.ai-continue__tool:hover {
  background: var(--c-bg-hover);
  color: var(--c-text);
}

.ai-continue__body {
  font-size: var(--fs-base);
  line-height: var(--lh-prose);
  overflow-wrap: anywhere;
}

.ai-continue__cursor {
  display: inline-block;
  width: 8px;
  height: 1.05em;
  margin-left: 2px;
  vertical-align: text-bottom;
  background: var(--c-accent);
  animation: ai-continue-pulse 0.9s ease-in-out infinite;
}

.ai-continue__waiting {
  color: var(--c-text-faint);
  font-size: var(--fs-sm);
  margin: var(--sp-2) 0 0;
}

.ai-continue__error {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-sm);
  color: var(--c-danger);
}

.ai-continue__retry {
  margin-left: var(--sp-2);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-size: var(--fs-xs);
  padding: 2px var(--sp-2);
  cursor: pointer;
  box-shadow: var(--nm-raised);
}
</style>