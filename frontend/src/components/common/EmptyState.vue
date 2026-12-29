<script setup lang="ts">
/**
 * The five empty states the reader can reach (G1).
 *
 * One component rather than five, because the shape is identical and only the
 * copy differs -- and because the copy is the point. "暂无数据" tells a user
 * nothing actionable; "订阅已到期，请联系站长续期" tells them exactly what to
 * do next. Each variant therefore pairs a message with a recommended action.
 *
 * The `expired` variant deliberately does NOT offer a login button. The user is
 * already signed in; showing a login control would imply the problem is their
 * credentials when it is their licence (A6).
 */
import { computed } from "vue";

type Variant = "empty" | "no-result" | "no-access" | "expired" | "error";

const props = withDefaults(
  defineProps<{
    variant?: Variant;
    /** Overrides the variant's default heading. */
    title?: string;
    /** Overrides the variant's default explanation. */
    description?: string;
    /** Trace id to surface on the error variant, for support reports. */
    traceId?: string | null;
  }>(),
  { variant: "empty", title: undefined, description: undefined, traceId: null },
);

/**
 * 图标用**两字文本标签**而不是 emoji。
 *
 * emoji 在不同系统上是不同的彩色图形（Windows 的Segoe、苹果的彩色字体、
 * 安卓的又一套），既无法与站点配色统一，也在深色底上显得突兀。文本标签
 * 继承主题色，跨平台一致，且语义比图形更直接。
 */
const COPY: Record<Variant, { icon: string; title: string; description: string }> = {
  empty: {
    icon: "空",
    title: "这里还没有内容",
    description: "该知识库下没有对你可见的文档，或内容尚未发布。",
  },
  "no-result": {
    icon: "无",
    title: "没有找到匹配的内容",
    description: "换个更短的关键词试试。中文搜索按词组匹配，不需要加空格或引号。",
  },
  "no-access": {
    icon: "限",
    title: "无权访问",
    description: "该内容不在你的授权范围内。如有疑问请联系站长确认激活码覆盖的知识库。",
  },
  expired: {
    icon: "期",
    title: "订阅已到期",
    description: "你的访问权限已过期，登录状态仍然有效。请联系站长续期后即可继续阅读。",
  },
  error: {
    icon: "错",
    title: "加载失败",
    description: "网络异常或服务暂时不可用，请稍后重试。",
  },
};

const copy = computed(() => COPY[props.variant]);
const heading = computed(() => props.title ?? copy.value.title);
const body = computed(() => props.description ?? copy.value.description);
</script>

<template>
  <div class="empty-state">
    <div class="empty-state__icon" aria-hidden="true">{{ copy.icon }}</div>
    <h2 class="empty-state__title">{{ heading }}</h2>
    <p class="empty-state__desc">{{ body }}</p>
    <p v-if="variant === 'error' && traceId" class="empty-state__trace">
      排障编号：<code>{{ traceId }}</code>
    </p>
    <div class="empty-state__actions">
      <slot name="action" />
    </div>
  </div>
</template>

<style scoped>
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--sp-2);
  padding: var(--sp-7) var(--sp-5);
  text-align: center;
  color: var(--c-text-muted);
}

.empty-state__icon {
  display: grid;
  place-items: center;
  width: 46px;
  height: 46px;
  border-radius: 14px;
  border: 1px solid transparent;
  background: var(--c-bg-sunken);
  color: var(--c-text-faint);
  font-size: var(--fs-lg);
  font-weight: 640;
  line-height: 1;
  margin-bottom: var(--sp-2);
  box-shadow: var(--nm-inset-sm);
}

.empty-state__title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 620;
  color: var(--c-text);
}

.empty-state__desc {
  margin: 0;
  max-width: 30rem;
  font-size: var(--fs-base);
  line-height: 1.7;
}

.empty-state__trace {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.empty-state__trace code {
  user-select: all;
  color: var(--c-text-muted);
}

.empty-state__actions {
  display: flex;
  gap: var(--sp-3);
  margin-top: var(--sp-4);
}

.empty-state__actions:empty {
  display: none;
}
</style>
