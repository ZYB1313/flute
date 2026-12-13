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
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import { deleteManagedSpaces } from "@/api/content";
import { toApiError } from "@/api/client";
import EmptyState from "@/components/common/EmptyState.vue";
import GlassIcon from "@/components/common/GlassIcon.vue";
import { spaceInitials, spacePaletteByIndex } from "@/composables/useSpacePalette";
import { useAccessStore } from "@/stores/access";
import { useReaderStore } from "@/stores/reader";

const store = useReaderStore();
const access = useAccessStore();
const router = useRouter();

/* ------------------------------------------------------------------ */
/* V2.0.0 T3：管理知识库（多选删除自建库）                                */
/* ------------------------------------------------------------------ */

/** 管理态开关：默认关闭，普通浏览不受影响。 */
const manageMode = ref(false);
/** 已勾选的自建库 id。 */
const selectedIds = ref<string[]>([]);
/** 删除请求进行中。 */
const deleting = ref(false);
/** 删除失败的人话原因（成功/取消时为空）。 */
const manageError = ref<string | null>(null);
/** 二次确认气泡：先问再删，绝不一点即删。 */
const confirmOpen = ref(false);

/** 只有「我拥有的」库可勾选——服务端 is_owner 按访问者计算。 */
const manageableSpaces = computed(() =>
  (store.spaces ?? []).filter((s) => s.is_owner === true),
);

const allSelected = computed(
  () =>
    manageableSpaces.value.length > 0 &&
    manageableSpaces.value.every((s) => selectedIds.value.includes(s.id)),
);

function enterManage(): void {
  manageMode.value = true;
  selectedIds.value = [];
  manageError.value = null;
  confirmOpen.value = false;
}

function exitManage(): void {
  manageMode.value = false;
  selectedIds.value = [];
  manageError.value = null;
  confirmOpen.value = false;
}

function toggleManage(): void {
  if (manageMode.value) exitManage();
  else enterManage();
}

function isSelected(id: string): boolean {
  return selectedIds.value.includes(id);
}

function toggleSelect(id: string): void {
  if (isSelected(id)) {
    selectedIds.value = selectedIds.value.filter((x) => x !== id);
  } else {
    selectedIds.value = [...selectedIds.value, id];
  }
  confirmOpen.value = false;
}

function toggleSelectAll(): void {
  selectedIds.value = allSelected.value ? [] : manageableSpaces.value.map((s) => s.id);
  confirmOpen.value = false;
}

/** 管理态下点卡片=勾选；普通态=打开阅读。 */
function onCardClick(space: { id: string; slug: string; is_owner?: boolean }): void {
  if (manageMode.value) {
    if (space.is_owner === true) toggleSelect(space.id);
    return;
  }
  open(space.slug);
}

function requestDelete(): void {
  if (!selectedIds.value.length || deleting.value) return;
  manageError.value = null;
  confirmOpen.value = true;
}

function cancelDelete(): void {
  confirmOpen.value = false;
}

async function confirmDelete(): Promise<void> {
  if (!selectedIds.value.length || deleting.value) return;
  deleting.value = true;
  manageError.value = null;
  try {
    await deleteManagedSpaces([...selectedIds.value]);
    confirmOpen.value = false;
    exitManage();
    await store.loadSpaces();
  } catch (err) {
    manageError.value = toApiError(err).message;
    confirmOpen.value = false;
  } finally {
    deleting.value = false;
  }
}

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
        <div class="home__head-text">
          <h1 class="home__title">知识库</h1>
          <p class="home__subtitle">
            {{ manageMode ? "勾选要删除的自建知识库" : "选择一个知识库开始阅读" }}
          </p>
        </div>
        <button
          class="home__manage-btn"
          :class="{ 'home__manage-btn--active': manageMode }"
          type="button"
          data-test="home-manage-toggle"
          @click="toggleManage"
        >
          {{ manageMode ? "完成" : "管理知识库" }}
        </button>
      </header>

      <!-- 管理态操作条：全选 / 已选计数 / 删除（二次确认）。 -->
      <div v-if="manageMode" class="home__manage-bar" data-test="home-manage-bar">
        <label class="home__manage-all">
          <input
            type="checkbox"
            :checked="allSelected"
            :disabled="!manageableSpaces.length"
            data-test="home-manage-select-all"
            @change="toggleSelectAll"
          />
          <span>全选</span>
        </label>
        <span class="home__manage-count" data-test="home-manage-count">
          已选 {{ selectedIds.length }} 个
        </span>
        <span v-if="!manageableSpaces.length" class="home__manage-empty">
          暂无可管理的自建知识库
        </span>
        <button
          class="home__manage-delete"
          type="button"
          :disabled="!selectedIds.length || deleting"
          data-test="home-manage-delete"
          @click="requestDelete"
        >
          {{ deleting ? "删除中…" : "删除" }}
        </button>
      </div>

      <!-- 二次确认：删除不可恢复，必须明确确认。 -->
      <div v-if="confirmOpen" class="home__manage-confirm" data-test="home-manage-confirm">
        <p class="home__manage-confirm-text">
          确定删除选中的 {{ selectedIds.length }} 个知识库？库内笔记、画线与学习记录将一并删除，且不可恢复。
        </p>
        <div class="home__manage-confirm-actions">
          <button
            class="home__manage-cancel"
            type="button"
            data-test="home-manage-cancel"
            @click="cancelDelete"
          >
            取消
          </button>
          <button
            class="home__manage-confirm-btn"
            type="button"
            :disabled="deleting"
            data-test="home-manage-confirm-delete"
            @click="confirmDelete"
          >
            确认删除
          </button>
        </div>
      </div>

      <p v-if="manageError" class="home__manage-error" data-test="home-manage-error">
        {{ manageError }}
      </p>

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
            :class="{
              'space-card--selectable': manageMode && space.is_owner === true,
              'space-card--selected': manageMode && isSelected(space.id),
              'space-card--locked': manageMode && space.is_owner !== true,
            }"
            type="button"
            :style="cardVars(index)"
            :aria-label="
              manageMode && space.is_owner === true
                ? `选择知识库 ${space.name}`
                : `打开知识库 ${space.name}`
            "
            @click="onCardClick(space)"
          >
            <span
              v-if="manageMode && space.is_owner === true"
              class="space-card__check"
              :class="{ 'space-card__check--on': isSelected(space.id) }"
              aria-hidden="true"
              data-test="home-manage-check"
            >
              <svg viewBox="0 0 16 16" width="13" height="13" fill="none">
                <path
                  d="M3 8.5 6.5 12 13 4.5"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                />
              </svg>
            </span>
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
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-4);
  margin-bottom: var(--sp-5);
}

.home__head-text {
  min-width: 0;
}

/* 管理入口：朴素描边按钮，与卡片同一设计语言；激活态用强调色。 */
.home__manage-btn {
  flex: none;
  min-height: 44px;
  padding: 0 var(--sp-4);
  border: 1px solid var(--c-border-strong);
  border-radius: 999px;
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  font-family: inherit;
  cursor: pointer;
  transition:
    color 200ms ease,
    border-color 200ms ease,
    background-color 200ms ease;
}

.home__manage-btn:hover {
  color: var(--c-text);
  border-color: var(--c-text-muted);
}

.home__manage-btn--active {
  color: var(--c-accent);
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.home__manage-btn:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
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

/* ------------------------------------------------------------------ */
/* V2.0.0 T3：管理态                                                    */
/* ------------------------------------------------------------------ */

.home__manage-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-3);
  margin-bottom: var(--sp-4);
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: 14px;
  background: var(--c-bg-elev);
}

.home__manage-all {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  min-height: 44px;
  font-size: var(--fs-sm);
  color: var(--c-text);
  cursor: pointer;
}

.home__manage-all input {
  width: 18px;
  height: 18px;
  accent-color: var(--c-accent);
  cursor: pointer;
}

.home__manage-count {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.home__manage-empty {
  font-size: var(--fs-sm);
  color: var(--c-text-faint);
}

.home__manage-delete {
  margin-left: auto;
  min-height: 44px;
  padding: 0 var(--sp-5);
  border: 1px solid var(--c-danger);
  border-radius: 999px;
  background: transparent;
  color: var(--c-danger);
  font-size: var(--fs-sm);
  font-family: inherit;
  cursor: pointer;
  transition:
    background-color 200ms ease,
    color 200ms ease,
    opacity 200ms ease;
}

.home__manage-delete:hover:not(:disabled) {
  background: var(--c-danger);
  color: #fff;
}

.home__manage-delete:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.home__manage-confirm {
  margin-bottom: var(--sp-4);
  padding: var(--sp-4);
  border: 1px solid var(--c-danger);
  border-radius: 14px;
  background: color-mix(in srgb, var(--c-danger) 7%, var(--c-bg-elev));
}

.home__manage-confirm-text {
  margin: 0 0 var(--sp-3);
  font-size: var(--fs-sm);
  line-height: 1.6;
  color: var(--c-text);
}

.home__manage-confirm-actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-3);
}

.home__manage-cancel,
.home__manage-confirm-btn {
  min-height: 44px;
  padding: 0 var(--sp-5);
  border-radius: 999px;
  font-size: var(--fs-sm);
  font-family: inherit;
  cursor: pointer;
}

.home__manage-cancel {
  border: 1px solid var(--c-border-strong);
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
}

.home__manage-confirm-btn {
  border: 1px solid var(--c-danger);
  background: var(--c-danger);
  color: #fff;
}

.home__manage-confirm-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.home__manage-error {
  margin: 0 0 var(--sp-4);
  font-size: var(--fs-sm);
  color: var(--c-danger);
}

/* 卡片左上角复选标记：仅管理态的自有库显示。 */
.space-card__check {
  position: absolute;
  top: var(--sp-3);
  right: var(--sp-3);
  z-index: 1;
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  border: 1.5px solid var(--c-border-strong);
  background: var(--c-bg-elev);
  color: transparent;
  transition:
    background-color 180ms ease,
    border-color 180ms ease,
    color 180ms ease;
}

.space-card__check--on {
  border-color: var(--c-accent);
  background: var(--c-accent);
  color: #fff;
}

.space-card--selectable {
  cursor: pointer;
}

.space-card--selected {
  border-color: var(--c-accent);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--c-accent) 35%, transparent);
}

/* 管理态下不可选的库（站长授权书）：降低视觉权重，明示不可删。 */
.space-card--locked {
  opacity: 0.55;
  cursor: default;
}

.space-card--locked:hover {
  transform: none;
  border-color: var(--c-border);
  box-shadow: none;
}

/* 窄屏（平板竖屏/手机）：操作条换行不溢出，按钮保持 ≥44px 触控目标。 */
@media (max-width: 640px) {
  .home__head {
    flex-wrap: wrap;
  }
  .home__manage-bar {
    gap: var(--sp-2);
  }
  .home__manage-delete {
    margin-left: 0;
    width: 100%;
  }
  .home__manage-confirm-actions {
    flex-direction: column-reverse;
  }
  .home__manage-cancel,
  .home__manage-confirm-btn {
    width: 100%;
  }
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
