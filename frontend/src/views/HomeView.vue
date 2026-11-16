<script setup lang="ts">
/**
 * Library index: every space the signed-in user may browse.
 *
 * The server already filtered this list by licence scope (F2 gate 2), so there
 * is no client-side hiding here -- what arrives is what the user is entitled to
 * see. An empty list therefore means "nothing licensed yet", which is a real
 * state worth explaining rather than a blank page.
 */
import { NSpin } from "naive-ui";
import { computed, onMounted } from "vue";
import { useRouter } from "vue-router";

import EmptyState from "@/components/common/EmptyState.vue";
import { spaceInitials, spacePalette } from "@/composables/useSpacePalette";
import { useReaderStore } from "@/stores/reader";

const store = useReaderStore();
const router = useRouter();

/**
 * 每张卡片的专属配色，作为 CSS 变量注入。
 *
 * 用内联变量而不是给每本书写一个 class：书的数量由站长决定，class 写不完；
 * 变量则让同一套样式规则自动适配任意配色。
 */
function cardVars(slug: string): Record<string, string> {
  const p = spacePalette(slug);
  return {
    "--space-hue": p.hue,
    "--space-hue2": p.hue2,
    "--space-soft": p.soft,
  };
}

const visibilityLabel = computed(() => {
  const map: Record<string, string> = {
    public: "公开",
    licensed: "授权可见",
    private: "私有",
  };
  return (value: string) => map[value] ?? value;
});

onMounted(() => {
  if (!store.spaces.length) {
    void store.loadSpaces();
  }
});

function open(slug: string): void {
  void router.push({ name: "space", params: { slug } });
}
</script>

<template>
  <div class="home">
    <div class="home__inner">
      <header class="home__head">
        <h1 class="home__title">知识库</h1>
        <p class="home__subtitle">选择一个知识库开始阅读</p>
      </header>

      <div v-if="store.spacesLoading" class="home__loading">
        <n-spin :size="22" />
      </div>

      <EmptyState
        v-else-if="!store.spaces.length"
        variant="no-access"
        title="暂无可访问的知识库"
        description="你的激活码还没有关联任何知识库，或内容尚未发布。请联系站长确认授权范围。"
      />

      <ul v-else class="home__grid">
        <li
          v-for="(space, index) in store.spaces"
          :key="space.id"
          class="home__cell"
          :style="{ '--enter-delay': `${index * 55}ms` }"
        >
          <button
            class="space-card"
            type="button"
            :style="cardVars(space.slug)"
            :aria-label="`打开知识库 ${space.name}`"
            @click="open(space.slug)"
          >
            <span class="space-card__mark" aria-hidden="true">
              <span class="space-card__mark-ring" />
              <span class="space-card__mark-core">{{ spaceInitials(space.name) }}</span>
            </span>
            <span class="space-card__body">
              <span class="space-card__name">{{ space.name }}</span>
              <span class="space-card__desc">
                {{ space.description || "暂无简介" }}
              </span>
              <span class="space-card__meta">
                <span class="space-card__count">{{ space.node_count }} 个条目</span>
                <span class="space-card__sep">·</span>
                <span>{{ visibilityLabel(space.visibility) }}</span>
              </span>
            </span>
            <span class="space-card__arrow" aria-hidden="true">
              <svg viewBox="0 0 16 16" width="15" height="15" fill="none">
                <path
                  d="M3 8h9M8.5 4.5 12 8l-3.5 3.5"
                  stroke="currentColor"
                  stroke-width="1.6"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                />
              </svg>
            </span>
          </button>
        </li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
/* Outer box is the full-height scroller the page-level scroll lock requires; the
   inner box is the centred column. Keeping them separate stops the scrollbar from
   being centred along with the content and drifting as the viewport widens. */
.home {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.home__inner {
  max-width: 60rem;
  margin: 0 auto;
  padding: var(--sp-7) var(--sp-5) var(--sp-6);
}

.home__head {
  margin-bottom: var(--sp-5);
}

.home__title {
  margin: 0;
  font-size: var(--fs-2xl);
  font-weight: 680;
  letter-spacing: -0.015em;
}

.home__subtitle {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-base);
  color: var(--c-text-muted);
}

.home__loading {
  display: grid;
  place-items: center;
  padding: var(--sp-7);
}

.home__grid {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: var(--sp-4);
}

/* 入场：每张卡片按索引错峰浮现，让「有几本书」这件事在第一眼就有节奏感。
   动画只跑一次（forwards），不会在滚动或重渲染时反复触发。 */
.home__cell {
  animation: home-cell-in 460ms cubic-bezier(0.22, 1, 0.36, 1) both;
  animation-delay: var(--enter-delay, 0ms);
}

@keyframes home-cell-in {
  from {
    opacity: 0;
    transform: translateY(14px) scale(0.985);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

.space-card {
  position: relative;
  display: flex;
  align-items: flex-start;
  gap: var(--sp-4);
  width: 100%;
  padding: var(--sp-5);
  border: 1px solid var(--c-border);
  border-radius: 18px;
  background: var(--c-bg-elev);
  cursor: pointer;
  text-align: left;
  font-family: inherit;
  overflow: hidden;
  /* 非线性缓动：位移用回弹曲线，颜色用线性，两者分开才不显得机械。 */
  transition:
    border-color 220ms ease,
    box-shadow 320ms cubic-bezier(0.22, 1, 0.36, 1),
    transform 320ms cubic-bezier(0.22, 1, 0.36, 1);
}

/* 卡片左上角的专属色晕：让整张卡片带上这本书的颜色，而不只是图标有色。 */
.space-card::before {
  content: "";
  position: absolute;
  inset: 0;
  background: radial-gradient(
    120% 90% at 0% 0%,
    var(--space-soft) 0%,
    transparent 62%
  );
  opacity: 0.85;
  pointer-events: none;
  transition: opacity 320ms ease;
}

.space-card:hover {
  border-color: color-mix(in srgb, var(--space-hue) 55%, transparent);
  box-shadow:
    0 10px 30px -12px color-mix(in srgb, var(--space-hue) 45%, transparent),
    var(--shadow-2);
  transform: translateY(-3px);
}

.space-card:hover::before {
  opacity: 1;
}

.space-card:focus-visible {
  outline: 2px solid var(--space-hue);
  outline-offset: 2px;
}

/* 图标：圆角矩形 + 最外圈专属色描边。 */
.space-card__mark {
  position: relative;
  flex: none;
  width: 52px;
  height: 52px;
  display: grid;
  place-items: center;
}

.space-card__mark-ring {
  position: absolute;
  inset: 0;
  border-radius: 15px;
  padding: 2px;
  background: linear-gradient(140deg, var(--space-hue), var(--space-hue2));
  /* 用双层遮罩把渐变裁成 2px 环，而不是加一圈实心 border：
     渐变 border 在 Safari 上需要 -webkit-mask 才稳。 */
  -webkit-mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  -webkit-mask-composite: xor;
  mask-composite: exclude;
  transition: transform 380ms cubic-bezier(0.22, 1, 0.36, 1);
}

.space-card:hover .space-card__mark-ring {
  transform: rotate(-8deg) scale(1.06);
}

.space-card__mark-core {
  position: relative;
  width: 44px;
  height: 44px;
  display: grid;
  place-items: center;
  border-radius: 12px;
  background: linear-gradient(
    150deg,
    color-mix(in srgb, var(--space-hue) 22%, var(--c-bg-sunken)),
    color-mix(in srgb, var(--space-hue2) 12%, var(--c-bg-sunken))
  );
  color: var(--space-hue);
  font-size: var(--fs-base);
  font-weight: 700;
  letter-spacing: 0.02em;
}

.space-card__body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.space-card__name {
  font-size: var(--fs-lg);
  font-weight: 640;
  color: var(--c-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.space-card__desc {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  line-height: 1.6;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.space-card__meta {
  display: flex;
  gap: var(--sp-1);
  align-items: center;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  margin-top: var(--sp-1);
}

.space-card__sep {
  opacity: 0.6;
}

.space-card__count {
  color: color-mix(in srgb, var(--space-hue) 72%, var(--c-text-muted));
  font-weight: 560;
}

.space-card__arrow {
  flex: none;
  align-self: center;
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  border-radius: 50%;
  color: var(--c-text-faint);
  transition:
    transform 340ms cubic-bezier(0.22, 1, 0.36, 1),
    color 220ms ease,
    background-color 220ms ease;
}

.space-card:hover .space-card__arrow {
  transform: translateX(4px);
  color: var(--space-hue);
  background: var(--space-soft);
}

/* 尊重系统的「减少动态效果」设置：位移与旋转全部关掉，只留颜色变化。 */
@media (prefers-reduced-motion: reduce) {
  .home__cell {
    animation: none;
  }
  .space-card,
  .space-card__mark-ring,
  .space-card__arrow {
    transition-duration: 1ms;
  }
  .space-card:hover {
    transform: none;
  }
  .space-card:hover .space-card__mark-ring {
    transform: none;
  }
  .space-card:hover .space-card__arrow {
    transform: none;
  }
}
</style>
