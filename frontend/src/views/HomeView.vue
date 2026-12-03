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
import GlassIcon from "@/components/common/GlassIcon.vue";
import { spaceInitials, spacePaletteByIndex } from "@/composables/useSpacePalette";
import { useAccessStore } from "@/stores/access";
import { useReaderStore } from "@/stores/reader";

const store = useReaderStore();
const access = useAccessStore();
const router = useRouter();

/**
 * 每张卡片的专属配色，作为 CSS 变量注入。
 *
 * 按**列表位置**取色而不是按 slug 哈希：站主要求「配色用尽才可重复」，
 * 取模能保证前 10 本书两两不同色，第 11 本才回到第一色。
 */
function cardVars(index: number): Record<string, string> {
  const p = spacePaletteByIndex(index);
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
  // 可选链防御：接口异常/初始态下 spaces 可能为空值，读 .length 不能崩。
  if (!store.spaces?.length) {
    void store.loadSpaces();
  }
});

function open(slug: string): void {
  void router.push({ name: "space", params: { slug } });
}

/** 进入自建库页面；试用态跳试用锁落地页（v1.9，后端同步 403 TRIAL_BLOCKED）。 */
function openSelfBuild(): void {
  if (access.isTrial) {
    void router.push({ name: "self-build-locked" });
    return;
  }
  void router.push({ name: "self-build" });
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

      <!-- 没有授权书时也要能自建库：这正是自建库对新用户的价值，所以空态只作为
           列表下方的提示，不再整页替换掉入口。 -->
      <ul v-else class="home__grid">
        <!-- 自建库入口：始终排在列表最前，与其他书卡片同形状同尺寸。
             刻意不用 GlassIcon（站主要求不加液态玻璃效果），改用朴素加号图标。 -->
        <li class="home__cell" :style="{ '--enter-delay': '0ms' }">
          <button
            class="space-card space-card--create"
            type="button"
            aria-label="自建库：上传 PDF / PPT 生成我的知识库"
            @click="openSelfBuild"
          >
            <span class="space-card__plus" aria-hidden="true">
              <!-- v1.9 试用态：锁图标；激活态：加号。入口始终置顶显示。 -->
              <svg v-if="access.isTrial" viewBox="0 0 24 24" width="26" height="26" fill="none" data-test="selfbuild-lock">
                <rect x="5" y="10.5" width="14" height="9.5" rx="2" stroke="currentColor" stroke-width="2" />
                <path d="M8 10.5V8a4 4 0 0 1 8 0v2.5" stroke="currentColor" stroke-width="2" stroke-linecap="round" />
              </svg>
              <svg v-else viewBox="0 0 24 24" width="26" height="26" fill="none">
                <path
                  d="M12 5v14M5 12h14"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                />
              </svg>
            </span>
            <span class="space-card__body">
              <span class="space-card__name">自建库</span>
              <span class="space-card__desc">上传 PDF / PPT，自动解析成我的专属知识库</span>
              <span class="space-card__meta">
                <span class="space-card__count">{{ access.isTrial ? "激活后可用" : "仅自己可见" }}</span>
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
        <li
          v-for="(space, index) in store.spaces ?? []"
          :key="space.id"
          class="home__cell"
          :style="{ '--enter-delay': `${(index + 1) * 55}ms` }"
        >
          <button
            class="space-card"
            type="button"
            :style="cardVars(index)"
            :aria-label="`打开知识库 ${space.name}`"
            @click="open(space.slug)"
          >
            <GlassIcon
              :hue="spacePaletteByIndex(index).hue"
              :hue2="spacePaletteByIndex(index).hue2"
              :label="spaceInitials(space.name)"
              :size="56"
            />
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

      <EmptyState
        v-if="!store.spacesLoading && !store.spaces?.length"
        variant="no-access"
        title="暂无站长提供的知识库"
        description="你的激活码还没有关联任何知识库。你可以用上面的「自建库」上传自己的 PDF，或联系站长确认授权范围。"
      />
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

/* 图标由 GlassIcon.vue 自带样式（倾斜色卡 + 磨砂玻璃 + 边缘高光）。 */

/* 自建库卡片：与普通书卡片**同形状同尺寸**（复用 .space-card 的全部几何），
   只有配色与图标不同。站主要求不加液态玻璃效果，所以这里既不用 GlassIcon，
   也不加 backdrop-filter；色晕改用中性灰，避免抢走书卡的专属色。 */
.space-card--create {
  --space-hue: var(--c-text-muted);
  --space-soft: color-mix(in srgb, var(--c-text-muted) 8%, transparent);
  border-style: dashed;
}

.space-card__plus {
  flex: none;
  display: grid;
  place-items: center;
  width: 56px;
  height: 56px;
  border-radius: 14px;
  border: 1px solid var(--c-border-strong);
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  transition:
    color 220ms ease,
    border-color 220ms ease;
}

.space-card--create:hover .space-card__plus {
  color: var(--c-text);
  border-color: var(--c-text-muted);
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

/* 尊重系统的「减少动态效果」设置：位移与旋转全部关掉，只留颜色变化。
   玻璃图标自身的动效由 GlassIcon.vue 内部的同名媒体查询处理。 */
@media (prefers-reduced-motion: reduce) {
  .home__cell {
    animation: none;
  }
  .space-card,
  .space-card__arrow {
    transition-duration: 1ms;
  }
  .space-card:hover {
    transform: none;
  }
  .space-card:hover .space-card__arrow {
    transform: none;
  }
}
</style>
