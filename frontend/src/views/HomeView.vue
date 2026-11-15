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
import { useReaderStore } from "@/stores/reader";

const store = useReaderStore();
const router = useRouter();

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
        <li v-for="space in store.spaces" :key="space.id">
          <button class="space-card" type="button" @click="open(space.slug)">
            <span class="space-card__icon" aria-hidden="true">📚</span>
            <span class="space-card__body">
              <span class="space-card__name">{{ space.name }}</span>
              <span class="space-card__desc">
                {{ space.description || "暂无简介" }}
              </span>
              <span class="space-card__meta">
                <span>{{ space.node_count }} 个条目</span>
                <span class="space-card__sep">·</span>
                <span>{{ visibilityLabel(space.visibility) }}</span>
              </span>
            </span>
            <span class="space-card__arrow" aria-hidden="true">→</span>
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

.space-card {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-3);
  width: 100%;
  padding: var(--sp-5);
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  cursor: pointer;
  text-align: left;
  font-family: inherit;
  transition:
    border-color var(--t-fast),
    box-shadow var(--t-fast),
    transform var(--t-fast);
}

.space-card:hover {
  border-color: var(--c-accent);
  box-shadow: var(--shadow-2);
  transform: translateY(-1px);
}

.space-card__icon {
  flex: none;
  font-size: 26px;
  line-height: 1.2;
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

.space-card__arrow {
  flex: none;
  align-self: center;
  color: var(--c-text-faint);
  font-size: var(--fs-lg);
  transition: transform var(--t-fast);
}

.space-card:hover .space-card__arrow {
  transform: translateX(3px);
  color: var(--c-accent);
}
</style>
