<script setup lang="ts">
/**
 * 问题库：从「我想弄明白什么」开始，而不是从「第几章」开始。
 *
 * 搜索与筛选条件都进地址栏，所以返回时还停在刚才那一屏，也能把一组筛选发给同学。
 */
import { NSpin } from "naive-ui";
import { computed, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";

import {
  fetchFacets,
  fetchMyPbl,
  fetchPaths,
  listMicros,
  type Facets,
  type MicroCard as Card,
  type MicroQuery,
  type MyPbl,
  type PathSummary,
} from "@/api/pbl";
import { toApiError } from "@/api/client";
import MicroCard from "@/components/pbl/MicroCard.vue";
import { useAccessStore } from "@/stores/access";

const route = useRoute();
const router = useRouter();
const access = useAccessStore();

const facets = ref<Facets | null>(null);
const mine = ref<MyPbl | null>(null);
const paths = ref<PathSummary[]>([]);
const cards = ref<Card[]>([]);
const total = ref(0);
const pages = ref(1);
const page = ref(1);
const loading = ref(false);
const error = ref("");

const FILTERS = ["subject", "dimension", "difficulty", "knowledge", "progress", "max_minutes"] as const;
type Filter = (typeof FILTERS)[number];

function param(key: string): string {
  const value = route.query[key];
  return typeof value === "string" ? value : "";
}

const word = ref(param("q"));
const filtered = computed(() => FILTERS.some((k) => param(k)) || Boolean(param("q")));

const query = computed<MicroQuery>(() => ({
  q: param("q"),
  subject: param("subject"),
  dimension: param("dimension"),
  difficulty: param("difficulty"),
  knowledge: param("knowledge"),
  progress: param("progress"),
  max_minutes: param("max_minutes") ? Number(param("max_minutes")) : undefined,
  sort: param("sort") || "recommend",
}));

function apply(changes: Record<string, string>): void {
  const next: Record<string, string> = {};
  for (const [k, v] of Object.entries({ ...route.query, ...changes })) {
    if (typeof v === "string" && v) next[k] = v;
  }
  void router.replace({ name: "project", query: next });
}

function pickKnowledge(value: string): void {
  apply({ knowledge: param("knowledge") === value ? "" : value });
}

function clearAll(): void {
  word.value = "";
  void router.replace({ name: "project", query: {} });
}

let seq = 0;

async function load(more = false): Promise<void> {
  const mySeq = ++seq;
  loading.value = true;
  error.value = "";
  const target = more ? page.value + 1 : 1;
  try {
    const data = await listMicros({ ...query.value, page: target, size: 24 });
    if (mySeq !== seq) return; // 打字快时，只认最后一次的结果。
    const items = Array.isArray(data.items) ? data.items : [];
    cards.value = more ? [...cards.value, ...items] : items;
    page.value = target;
    total.value = data.meta?.total ?? items.length;
    pages.value = data.meta?.pages ?? 1;
  } catch (err) {
    if (mySeq === seq) error.value = toApiError(err).message;
  } finally {
    if (mySeq === seq) loading.value = false;
  }
}

async function loadAround(): Promise<void> {
  // 这三块各自独立：哪一块取不到，就不显示哪一块，问题列表照常能用。
  const [f, m, p] = await Promise.allSettled([fetchFacets(), fetchMyPbl(), fetchPaths()]);
  if (f.status === "fulfilled") facets.value = f.value;
  if (m.status === "fulfilled") mine.value = m.value;
  if (p.status === "fulfilled") paths.value = Array.isArray(p.value.items) ? p.value.items : [];
}

let typing: ReturnType<typeof setTimeout> | null = null;
function onWord(): void {
  if (typing) clearTimeout(typing);
  typing = setTimeout(() => apply({ q: word.value.trim() }), 300);
}

const reviewCount = computed(() => (mine.value ? mine.value.due_count + mine.value.retry_count : 0));
const topKnowledge = computed(() => (facets.value?.knowledge ?? []).slice(0, 12));

const selects = computed<{ key: Filter; label: string; options: { value: string; label: string }[] }[]>(
  () => [
    { key: "subject", label: "学科", options: facets.value?.subjects ?? [] },
    { key: "dimension", label: "练哪种能力", options: facets.value?.dimensions ?? [] },
    { key: "difficulty", label: "难度", options: facets.value?.difficulties ?? [] },
    {
      key: "max_minutes",
      label: "时间",
      options: [
        { value: "15", label: "15 分钟以内" },
        { value: "20", label: "20 分钟以内" },
        { value: "30", label: "30 分钟以内" },
      ],
    },
    {
      key: "progress",
      label: "进度",
      options: [
        { value: "new", label: "没做过" },
        { value: "active", label: "进行中" },
        { value: "done", label: "做过" },
      ],
    },
  ],
);

watch(() => JSON.stringify(query.value), () => void load());
watch(
  () => route.query.q,
  () => {
    if (param("q") !== word.value.trim()) word.value = param("q");
  },
);
onMounted(() => {
  void load();
  void loadAround();
});
</script>

<template>
  <div class="library">
    <header class="library__head">
      <h1>今天想弄明白哪个问题？</h1>
      <div class="library__search">
        <input
          v-model="word"
          type="search"
          placeholder="说说你好奇的事，比如：怎么定价、排队、预测"
          aria-label="搜索问题"
          data-test="pbl-search"
          @input="onWord"
          @keydown.enter="apply({ q: word.trim() })"
        />
      </div>
      <div v-if="topKnowledge.length" class="library__chips" aria-label="按知识点挑">
        <button
          v-for="k in topKnowledge"
          :key="k.value"
          type="button"
          :class="{ 'is-on': param('knowledge') === k.value }"
          :aria-pressed="param('knowledge') === k.value"
          @click="pickKnowledge(k.value)"
        >
          <i v-if="k.mastery" :class="`dot dot--${k.mastery}`" aria-hidden="true" />{{ k.label }}
        </button>
      </div>
    </header>

    <section class="library__own" aria-label="我的项目本">
      <div class="library__own-copy">
        <p class="library__own-title">有自己的课题要推进？</p>
      </div>
      <router-link
        class="library__own-action"
        :to="{ name: 'project-workbench' }"
        data-test="pbl-own-workbench"
      >
        {{ access.isTrial ? "激活后可用" : "打开我的项目本" }}
      </router-link>
    </section>

    <section v-if="!filtered && (mine?.active.length || reviewCount)" class="library__resume">
      <router-link
        v-for="a in (mine?.active ?? []).slice(0, 2)"
        :key="a.session_id"
        class="resume"
        :to="{ name: 'pbl-micro', params: { code: a.code } }"
        :data-test="`pbl-resume-${a.code}`"
      >
        <small>接着上次</small>
        <strong>{{ a.question }}</strong>
        <span>
          {{ a.act <= 2 ? "停在：理思路" : `停在：第 ${Math.min(a.steps_done + 1, a.step_count)} 步` }}
        </span>
      </router-link>
      <router-link
        v-if="reviewCount"
        class="resume resume--review"
        :to="{ name: 'pbl-review' }"
        data-test="pbl-review-entry"
      >
        <small>到了该回想的时候</small>
        <strong>{{ reviewCount }} 项等你复习</strong>
      </router-link>
    </section>

    <section v-if="!filtered && paths.length" class="library__paths" aria-label="学习路径">
      <h2>几个问题连成一条路</h2>
      <div class="library__path-row">
        <router-link
          v-for="p in paths"
          :key="p.code"
          class="path-chip"
          :to="{ name: 'pbl-path', params: { code: p.code } }"
          :data-test="`pbl-path-${p.code}`"
        >
          <strong>{{ p.title }}</strong>
          <span>{{ p.total }} 个问题 · 已完成 {{ p.done }}</span>
          <progress :value="p.done" :max="p.total" :aria-label="`${p.title}进度`" />
        </router-link>
      </div>
    </section>

    <section aria-label="全部问题">
      <div class="library__bar">
        <h2>{{ filtered ? `找到 ${total} 个问题` : "全部问题" }}</h2>
        <div class="library__filters">
          <select
            v-for="s in selects"
            :key="s.key"
            :value="param(s.key)"
            :aria-label="s.label"
            :class="{ 'is-on': param(s.key) }"
            :data-test="`pbl-filter-${s.key}`"
            @change="apply({ [s.key]: ($event.target as HTMLSelectElement).value })"
          >
            <option value="">{{ s.label }}</option>
            <option v-for="o in s.options" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
          <select
            :value="param('sort') || 'recommend'"
            aria-label="排序"
            @change="apply({ sort: ($event.target as HTMLSelectElement).value })"
          >
            <option value="recommend">适合我的在前</option>
            <option value="new">最新</option>
            <option value="easy">由易到难</option>
            <option value="short">用时短的在前</option>
          </select>
          <button v-if="filtered" type="button" data-test="pbl-clear" @click="clearAll">清空条件</button>
        </div>
      </div>

      <p v-if="error" class="library__error" role="alert">
        {{ error }}
        <button type="button" @click="load()">再试一次</button>
      </p>
      <div v-else-if="loading && cards.length === 0" class="library__loading"><NSpin /></div>
      <div v-else-if="cards.length === 0" class="library__empty" data-test="pbl-empty">
        <template v-if="filtered">
          <p>没有完全对得上的问题。换个说法，或者少选一个条件试试。</p>
          <button type="button" @click="clearAll">看全部问题</button>
        </template>
        <p v-else>问题库正在准备第一批内容，过几天再来看看。</p>
      </div>
      <div v-else class="library__grid kb-stagger" :aria-busy="loading">
        <MicroCard v-for="c in cards" :key="c.code" :card="c" />
      </div>
      <button
        v-if="page < pages && !error"
        type="button"
        class="library__more"
        :disabled="loading"
        @click="load(true)"
      >
        {{ loading ? "正在取…" : "再看一些" }}
      </button>
    </section>

  </div>
</template>

<style scoped>
.library {
  display: flex;
  flex-direction: column;
  gap: var(--sp-6);
  height: 100%;
  padding: var(--sp-6) max(var(--sp-5), calc((100% - 1140px) / 2))
    calc(var(--sp-7) + env(safe-area-inset-bottom, 0px));
  overflow-y: auto;
  overscroll-behavior: contain;
}
.library > * {
  flex: none;
}
.library__head h1 {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-2xl);
  line-height: 1.35;
}
.library__head p {
  max-width: 40em;
  margin: 0 0 var(--sp-4);
  color: var(--c-text-muted);
  line-height: 1.75;
}
.library__search input {
  width: min(100%, 640px);
  min-height: 52px;
  padding: 0 var(--sp-4);
  border: 1px solid transparent;
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: 17px;
  box-shadow: var(--nm-inset-sm);
}
.library__search input:focus-visible {
  border-color: var(--c-project);
  outline: 3px solid var(--c-project-soft);
}
.library__chips {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-top: var(--sp-3);
}
.library__chips button {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  min-height: 34px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: 999px;
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
  box-shadow: var(--nm-raised-sm);
}

.library__chips button:active:not(:disabled) {
  box-shadow: var(--nm-inset-sm);
}
.library__chips .is-on {
  border-color: var(--c-project);
  background: var(--c-project-soft);
  color: var(--c-project);
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.dot--green {
  background: var(--c-success);
}
.dot--yellow {
  background: var(--c-warning);
}
.dot--red {
  background: var(--c-danger);
}
.library h2 {
  margin: 0;
  font-size: var(--fs-lg);
}
.library__resume {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: var(--sp-4);
}
.resume {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  padding: var(--sp-4);
  border-radius: var(--r-md);
  background: var(--c-project-soft);
  color: var(--c-text);
  text-decoration: none;
}
.resume small {
  color: var(--c-project);
  font-weight: 650;
}
.resume span {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.resume--review {
  background: var(--co-notice-bg);
}
.resume--review small {
  color: var(--co-notice-title);
}
.library__path-row {
  display: grid;
  grid-auto-columns: minmax(230px, 1fr);
  grid-auto-flow: column;
  gap: var(--sp-4);
  margin-top: var(--sp-3);
  padding-bottom: var(--sp-2);
  overflow-x: auto;
}
.path-chip {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  padding: var(--sp-3) 0;
  border-top: 2px solid var(--c-project);
  color: var(--c-text);
  text-decoration: none;
}
.path-chip span {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
.path-chip progress {
  width: 100%;
  height: 4px;
  accent-color: var(--c-project);
}
.library__bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  margin-bottom: var(--sp-4);
}
.library__filters {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}
.library__filters select,
.library__filters button,
.library__more,
.library__empty button,
.library__error button {
  min-height: 40px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
  box-shadow: var(--nm-raised-sm);
}

.library__filters select:active:not(:disabled),
.library__filters button:active:not(:disabled),
.library__more:active:not(:disabled),
.library__empty button:active:not(:disabled),
.library__error button:active:not(:disabled) {
  box-shadow: var(--nm-inset-sm);
}
.library__filters .is-on {
  border-color: var(--c-project);
  color: var(--c-project);
}
.library__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));
  gap: var(--sp-4);
}
.library__loading {
  display: grid;
  place-items: center;
  min-height: 200px;
}
.library__empty {
  padding: var(--sp-6) 0;
  color: var(--c-text-muted);
}
.library__error {
  color: var(--c-danger);
}
.library__more {
  display: block;
  margin: var(--sp-5) auto 0;
  padding: 0 var(--sp-6);
}
.library__own {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3) var(--sp-5);
  padding: var(--sp-4) var(--sp-5);
  border: 1px solid color-mix(in srgb, var(--c-project) 26%, transparent);
  border-left: 4px solid var(--c-project);
  border-radius: var(--r-lg);
  background: linear-gradient(
    100deg,
    var(--c-project-soft),
    color-mix(in srgb, var(--c-project-soft) 35%, var(--c-bg-elev))
  );
}
.library__own-copy {
  min-width: 0;
}
.library__own-title {
  margin: 0 0 var(--sp-1);
  color: var(--c-text);
  font-size: var(--fs-lg);
  font-weight: 650;
  line-height: 1.45;
}
.library__own-note {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.65;
}
.library__own-action {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 44px;
  padding: 0 var(--sp-5);
  border: 1px solid var(--c-project);
  border-radius: var(--r-md);
  background: var(--c-project);
  color: var(--c-text-inverse);
  font-weight: 650;
  text-decoration: none;
  box-shadow: var(--shadow-1);
  transition:
    transform var(--t-fast),
    box-shadow var(--t-fast);
}
.library__own-action:hover {
  transform: translateY(-1px);
  box-shadow: var(--shadow-2);
}
.library__own-action:focus-visible {
  outline: 2px solid var(--c-project);
  outline-offset: 2px;
}
@media (max-width: 640px) {
  .library {
    gap: var(--sp-5);
    padding: var(--sp-4) var(--sp-4) calc(var(--sp-6) + env(safe-area-inset-bottom, 0px));
  }
  .library__head h1 {
    font-size: var(--fs-xl);
  }
  .library__chips {
    flex-wrap: nowrap;
    overflow-x: auto;
  }
  .library__chips button {
    flex: none;
  }
  .library__own {
    align-items: flex-start;
    padding: var(--sp-3) var(--sp-4);
  }
  .library__own-action {
    width: 100%;
  }
}
@media (pointer: coarse) {
  .library__chips button,
  .library__filters select,
  .library__filters button {
    min-height: 44px;
  }
}
</style>
