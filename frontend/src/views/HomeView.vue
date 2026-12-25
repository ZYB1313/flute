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
import { computed, nextTick, onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import { deleteManagedSpaces } from "@/api/content";
import { fetchMyPbl, type MyPbl } from "@/api/pbl";
import { toApiError } from "@/api/client";
import EmptyState from "@/components/common/EmptyState.vue";
import NicknameDialog from "@/components/NicknameDialog.vue";
import { spacePaletteByIndex } from "@/composables/useSpacePalette";
import { useAccessStore } from "@/stores/access";
import { isNotesSlug } from "@/utils/noteText";
import { useAuthStore } from "@/stores/auth";
import { useProjectStore } from "@/stores/project";
import { useReaderStore } from "@/stores/reader";
import { useSolveStore } from "@/stores/solve";

const store = useReaderStore();
const access = useAccessStore();
const solve = useSolveStore();
const auth = useAuthStore();
const projects = useProjectStore();
const router = useRouter();

/* ------------------------------------------------------------------ */
/* V2.1.2（需求6）：第三屏进行中项目条（青绿强调，数据在本机）            */
/* ------------------------------------------------------------------ */

/** 第一个有未解决卡点的项目；没有则退回第一个项目。 */
const homeProject = computed(() =>
  // 项目本激活专属：试用态不露出本机旧项目，项目条改为引导去问题库。
  access.isTrial
    ? null
    : (projects.projects.find((p) => p.blockers.some((b) => b.status !== "resolved")) ??
      projects.projects[0] ??
      null),
);

/** 该项目当前卡点：第一个未解决的。 */
const homeBlocker = computed(
  () => homeProject.value?.blockers.find((b) => b.status !== "resolved") ?? null,
);

/** 点项目条：本机课题直达它的工作台；没有课题就去问题库挑一个。 */
function openHomeProject(): void {
  const p = homeProject.value;
  void router.push(
    p ? { name: "project-workbench", query: { project: p.id } } : { name: "project" },
  );
}

/** V2.3.0：微项目进度。取不到（未开放、断网）就当没有，首页其余部分照常。 */
const pbl = ref<MyPbl | null>(null);
const pblActive = computed(() => pbl.value?.active?.[0] ?? null);
const pblReviews = computed(() => (pbl.value?.due_count ?? 0) + (pbl.value?.retry_count ?? 0));

async function loadPbl(): Promise<void> {
  try {
    pbl.value = await fetchMyPbl();
  } catch {
    pbl.value = null;
  }
}
onMounted(loadPbl);

/* ------------------------------------------------------------------ */
/* V2.1.2（需求1/2/4）：大字称呼昵称＋虚线快捷修改＋首进自动弹            */
/* ------------------------------------------------------------------ */

/** 大字里的称呼：昵称优先，未设置退回注册邮箱（邮箱太长，提示改短）。 */
const heroName = computed(() => auth.user?.nickname || auth.user?.email || "");

/** 昵称浮窗开关（手动点击与首进自动弹共用）。 */
const nicknameOpen = ref(false);

/** 「已跳过」按账号记键：跳过一次后不再自动弹，但虚线入口永远可手动改。 */
function nicknameSkippedKey(uid: string): string {
  return `kbsite.nickname.skipped.${uid}`;
}

function onNicknameSkip(): void {
  const uid = auth.user?.id;
  if (!uid) return;
  try {
    localStorage.setItem(nicknameSkippedKey(uid), "1");
  } catch {
    // 隐私模式写不进也不阻断：本次会话内浮窗已关，最多下次再弹一次。
  }
}

/* ------------------------------------------------------------------ */
/* V2.1.1（契约14）＋V2.1.2：首屏「今天做些什么，{昵称}？」米色点纸大卡      */
/* ------------------------------------------------------------------ */

/** 最近一条进行中的 attempt（后端按 created_at desc，取第一条即最新）。 */
const inProgressAttempt = computed(
  () => solve.recentAttempts.find((a) => a.status === "in_progress") ?? null,
);

/** 最近一条待订正错题（stage 未到 corrected 即待订正）。 */
const pendingCorrection = computed(
  () => solve.recentErrorItems.find((i) => i.stage !== "corrected") ?? null,
);

/** 大卡左上小字：学科（书名）· 相对时间，如「数学 · 昨天 20:15」。 */
const heroMeta = computed(() => {
  const source = inProgressAttempt.value ?? pendingCorrection.value;
  if (!source) return "";
  const name = source.space_name ?? "";
  const when = formatRecentTime(source.created_at);
  return when ? `${name} · ${when}` : name;
});

/** 时间人话化：今天/昨天 HH:mm，更早显示 M月D日；解析失败返回空串。 */
function formatRecentTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const now = new Date();
  const hm = `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  const startOfDay = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const dayDiff = Math.round((startOfDay(now) - startOfDay(d)) / 86_400_000);
  if (dayDiff === 0) return `今天 ${hm}`;
  if (dayDiff === 1) return `昨天 ${hm}`;
  return `${d.getMonth() + 1}月${d.getDate()}日`;
}

/** 主按钮：有进行中 attempt → 带 space/problem 参数直达陪写续答。 */
function onHeroPrimary(): void {
  const attempt = inProgressAttempt.value;
  if (attempt) {
    void router.push({
      name: "solve",
      query: { space: attempt.space_slug, problem: attempt.problem_id },
    });
    return;
  }
  // 都无：去陪写页开一道新题（未选书时该页展示最近两区与出题入口）。
  void router.push({ name: "solve" });
}

/** 次按钮：去订正——带 space/item 参数直达订正面板。 */
function onHeroCorrect(): void {
  const item = pendingCorrection.value;
  if (!item || !item.space_slug) {
    void router.push({ name: "correct" });
    return;
  }
  void router.push({
    name: "correct",
    query: { space: item.space_slug, item: item.id },
  });
}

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

/* ------------------------------------------------------------------ */
/* V2.0.1 需求1：管理态动效（wiggle / 删除 shrink-out / FLIP 补齐）       */
/* ------------------------------------------------------------------ */

/** 被删卡片的缩小消失时长（ms），与 CSS home-card-out 保持一致。 */
const REMOVE_ANIM_MS = 240;
/** FLIP 补齐的过渡时长（ms）。 */
const FLIP_MS = 320;
/** FLIP 补齐用的减速曲线。 */
const FLIP_EASING = "cubic-bezier(0.22, 1, 0.36, 1)";

/** 正在播放「缩小消失」的卡片 id（删除动画期间仍留在列表里）。 */
const removingIds = ref<string[]>([]);

/** 网格容器：FLIP 需要按 data-space-id 找到存活卡片。 */
const gridRef = ref<HTMLElement | null>(null);

/** 尊重系统「减少动态效果」：开了就不播位移/缩放动画，直接更新。 */
function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * 删除前记录每张存活卡片的屏幕位置（FLIP 的 First）。
 * happy-dom 不布局，getBoundingClientRect 恒 0，反演位移自然为 0，
 * 测试只断言类名/状态机，不断言坐标。
 */
function captureCardRects(): Map<string, DOMRect> {
  const map = new Map<string, DOMRect>();
  const grid = gridRef.value;
  if (!grid) return map;
  grid.querySelectorAll<HTMLElement>("[data-space-id]").forEach((el) => {
    const id = el.dataset.spaceId;
    if (id) map.set(id, el.getBoundingClientRect());
  });
  return map;
}

/**
 * DOM 更新后把存活卡片「反演」回旧位置再过渡到 0（FLIP 的 Last/Invert/Play），
 * 视觉上就是其余卡片向上/向前补齐被删卡片留下的空位。
 */
function playFlip(before: Map<string, DOMRect>): void {
  const grid = gridRef.value;
  if (!grid || prefersReducedMotion()) return;
  grid.querySelectorAll<HTMLElement>("[data-space-id]").forEach((el) => {
    const id = el.dataset.spaceId;
    const first = id ? before.get(id) : undefined;
    if (!first) return;
    const last = el.getBoundingClientRect();
    const dx = first.left - last.left;
    const dy = first.top - last.top;
    if (dx === 0 && dy === 0) return;
    // Invert：先无过渡地摆回旧位置。
    el.style.transition = "none";
    el.style.transform = `translate(${dx}px, ${dy}px)`;
    // Play：下一帧过渡到 0，卡片滑向新位置（向上/向前补齐）。
    requestAnimationFrame(() => {
      el.style.transition = `transform ${FLIP_MS}ms ${FLIP_EASING}`;
      el.style.transform = "";
      window.setTimeout(() => {
        el.style.transition = "";
      }, FLIP_MS + 40);
    });
  });
}

/** 该卡片是否正在播放删除缩小动画。 */
function isRemoving(id: string): boolean {
  return removingIds.value.includes(id);
}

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
  const ids = [...selectedIds.value];
  try {
    await deleteManagedSpaces(ids);
    confirmOpen.value = false;
    // FLIP 的 First：在列表变化前记录所有卡片位置。
    const before = captureCardRects();
    // 被删卡片先播「非线性缩小消失」，期间仍留在列表里。
    removingIds.value = ids;
    if (!prefersReducedMotion()) await sleep(REMOVE_ANIM_MS);
    exitManage();
    await store.loadSpaces();
    removingIds.value = [];
    await nextTick();
    // DOM 更新后反演存活卡片并过渡到 0：其余卡片向上/向前补齐。
    playFlip(before);
  } catch (err) {
    manageError.value = toApiError(err).message;
    confirmOpen.value = false;
    removingIds.value = [];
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
  // V2.1.1（契约14）：首屏大卡数据来自 GET /solve/recent；失败静默降级
  // 为「开始一道新题」，不影响书架浏览。
  void solve.loadRecent();
  // V2.1.2（需求2）：登录用户未设昵称且未跳过 → 首进自动弹设置浮窗。
  const u = auth.user;
  if (u && !u.nickname) {
    let skipped = false;
    try {
      skipped = localStorage.getItem(nicknameSkippedKey(u.id)) !== null;
    } catch {
      skipped = false;
    }
    if (!skipped) nicknameOpen.value = true;
  }
});

function open(slug: string): void {
  void router.push({ name: "space", params: { slug } });
}

/** 「我的笔记」有自己的入口卡片，书架里不再重复列一次。 */
const books = computed(() => (store.spaces ?? []).filter((s) => !isNotesSlug(s.slug)));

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
      <!-- V2.1.1（契约14）＋V2.1.2（需求1/4）：首屏米色点纸大卡
           「今天做些什么，{昵称}？」。称呼带虚线下划线，点击弹昵称浮窗；
           未设昵称退回邮箱。有进行中 attempt → 「继续这道题」；有待订正 →
           次按钮「去订正」；都无 → 「开始一道新题」。书架网格保留其下。 -->
      <section class="home__hero" aria-label="今天做些什么" data-test="home-hero">
        <span v-if="heroMeta" class="home__hero-meta" data-test="home-hero-meta">
          {{ heroMeta }}
        </span>
        <h2 class="home__hero-title">
          今天做些什么<template v-if="heroName">，<button
            type="button"
            class="home__hero-name"
            title="点击修改昵称"
            data-test="home-hero-nickname"
            @click="nicknameOpen = true"
          >{{ heroName }}</button></template>？
        </h2>
        <p class="home__hero-lead">
          {{
            inProgressAttempt
              ? `上次的「${inProgressAttempt.title}」还没写完，接着动手。`
              : pendingCorrection
                ? "有一道错题等着订正：找错 → 说清 → 重写，猜错不扣分。"
                : "选一道大题动手写，AI 陪你分步演算；写错的步骤自动进订正队列。"
          }}
        </p>
        <div class="home__hero-actions">
          <button
            v-if="pendingCorrection"
            class="home__hero-btn home__hero-btn--ghost"
            type="button"
            data-test="home-hero-correct"
            @click="onHeroCorrect"
          >
            去订正
          </button>
          <button
            class="home__hero-btn home__hero-btn--primary"
            type="button"
            data-test="home-hero-primary"
            @click="onHeroPrimary"
          >
            {{ inProgressAttempt ? "继续这道题" : "开始一道新题" }}
          </button>
        </div>
      </section>

      <!-- V2.1.2（需求6）：第三屏进行中项目条。青绿强调（--c-project），
           显示当前卡点与下一步；无项目时是轻量入口。数据在本机。 -->
      <section
        v-if="pblActive || pblReviews"
        class="home__project-strip"
        aria-label="进行中的微项目"
        data-test="home-pbl-strip"
      >
        <span class="home__project-tag">做 · 项目</span>
        <div class="home__project-body">
          <span v-if="pblActive" class="home__project-title">{{ pblActive.question }}</span>
          <span v-else class="home__project-title">{{ pblReviews }} 项等你复习</span>
          <span v-if="pblActive && pblReviews" class="home__project-next">
            另有 {{ pblReviews }} 项等你复习
          </span>
        </div>
        <router-link
          class="home__project-open home__project-link"
          :to="
            pblActive
              ? { name: 'pbl-micro', params: { code: pblActive.code } }
              : { name: 'pbl-review' }
          "
          data-test="home-pbl-open"
        >
          {{ pblActive ? "接着做" : "去复习" }}
        </router-link>
      </section>
      <section
        v-else-if="homeProject"
        class="home__project-strip"
        aria-label="进行中的项目"
        data-test="home-project-strip"
      >
        <span class="home__project-tag">做 · 项目</span>
        <div class="home__project-body">
          <span class="home__project-title">{{ homeProject.title }}</span>
          <span v-if="homeBlocker" class="home__project-blocker">
            当前卡点：{{ homeBlocker.title }}
          </span>
          <span v-if="homeBlocker?.nextStep" class="home__project-next">
            下一步：{{ homeBlocker.nextStep }}
          </span>
        </div>
        <button
          class="home__project-open"
          type="button"
          data-test="home-project-open"
          @click="openHomeProject"
        >
          继续推进
        </button>
      </section>
      <section
        v-else
        class="home__project-strip home__project-strip--empty"
        aria-label="项目式学习"
        data-test="home-project-strip"
      >
        <span class="home__project-tag">做 · 项目</span>
        <span class="home__project-empty-text">
          挑一个真实世界的问题，二十来分钟解决它，顺便把用到的知识学透。
        </span>
        <button
          class="home__project-open"
          type="button"
          data-test="home-project-entry"
          @click="openHomeProject"
        >
          挑一个问题
        </button>
      </section>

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

      <!-- 管理态操作条：全选 / 已选计数 / 删除（二次确认）。
           V2.0.1 需求1：从上往下推进出现（slide-down 过渡），不再 v-if 硬切。 -->
      <Transition name="manage-bar-slide">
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
      </Transition>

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
      <ul v-else ref="gridRef" class="home__grid">
        <!-- 自建库入口：始终排在列表最前，与其他书卡片同形状同尺寸。
             刻意不用液态玻璃图标（站主要求不加该效果），改用朴素加号图标。 -->
        <li class="home__cell" :style="{ '--enter-delay': '0ms' }">
          <button
            class="space-card space-card--create"
            type="button"
            aria-label="自建库：上传文档生成我的知识库"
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
              <span class="space-card__desc">上传文档，一键建成专属知识库</span>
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
        <!-- 我的笔记：每个账号都有，紧挨着自建库。 -->
        <li class="home__cell" :style="{ '--enter-delay': '30ms' }">
          <button
            class="notes-card"
            type="button"
            data-test="home-notes"
            aria-label="我的笔记：写笔记、管理文件夹"
            @click="router.push({ name: 'notes' })"
          >
            <span class="notes-card__icon" aria-hidden="true">
              <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M6 3.5h9l4 4V19a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 5 19V5A1.5 1.5 0 0 1 6 3.5z" />
                <path d="M8.5 11h7M8.5 15h4.5" />
              </svg>
            </span>
            <span class="space-card__body">
              <span class="space-card__name">我的笔记</span>
              <span class="space-card__desc">写笔记、手写公式，用文件夹整理</span>
              <span class="space-card__meta">
                <span class="notes-card__tag">仅自己可见</span>
              </span>
            </span>
            <span class="notes-card__arrow" aria-hidden="true">
              <svg viewBox="0 0 16 16" width="15" height="15" fill="none">
                <path d="M3 8h9M8.5 4.5 12 8l-3.5 3.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </span>
          </button>
        </li>
        <li
          v-for="(space, index) in books"
          :key="space.id"
          class="home__cell"
          :data-space-id="space.id"
          :class="{ 'home__cell--removing': isRemoving(space.id) }"
          :style="{
            '--enter-delay': `${(index + 1) * 55}ms`,
            '--wiggle-delay': `${(index % 4) * -70}ms`,
          }"
        >
          <button
            class="space-card"
            :class="{
              'space-card--selectable': manageMode && space.is_owner === true,
              'space-card--selected': manageMode && isSelected(space.id),
              'space-card--locked': manageMode && space.is_owner !== true,
              'space-card--removing': isRemoving(space.id),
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
            <!-- v2.1.2 需求6：液态玻璃图标删除，专属色改由常驻彩边与代表色箭头表达。
                 wiggle 壳保留：管理态抖动契约（home-manage.spec）仍挂在它上面。 -->
            <span
              class="home__icon-wiggle"
              :class="{ 'home__icon-wiggle--on': manageMode && !isRemoving(space.id) }"
              data-test="home-icon-wiggle"
            ></span>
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
        v-if="!store.spacesLoading && !books.length"
        variant="no-access"
        title="暂无站长提供的知识库"
        description="你的激活码还没有关联任何知识库。你可以用上面的「自建库」上传自己的 PDF、Word、Excel、Markdown 或 PPT，或联系站长确认授权范围。"
      />
    </div>

    <!-- V2.1.2（需求2/4）：昵称浮窗——首进自动弹＋大字虚线手动弹共用。 -->
    <NicknameDialog v-model:open="nicknameOpen" @skip="onNicknameSkip" />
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

/* ---- V2.1.1（契约14）：首屏米色点纸大卡（表面 B，与陪写/订正面板同配方） ---- */
.home__hero {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  margin-bottom: var(--sp-5);
  padding: var(--sp-5);
  border: 1px solid var(--c-paper-rule, var(--c-border));
  border-radius: 18px;
  background-color: var(--c-paper-bg, var(--c-bg-elev));
  background-image: radial-gradient(
    var(--c-paper-dot, var(--c-border)) 1px,
    transparent 1.4px
  );
  background-size: var(--paper-dot-gap, 22px) var(--paper-dot-gap, 22px);
  box-shadow: var(--shadow-2);
}

.home__hero-meta {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.home__hero-title {
  margin: 0;
  font-size: var(--fs-2xl);
  font-weight: 680;
  letter-spacing: -0.015em;
  color: var(--c-text);
}

.home__hero-lead {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  line-height: var(--lh-prose);
}

/* V2.1.2（需求4）：大字里的称呼——邮箱与昵称同等待遇，虚线下划线示意可点，
   点击弹昵称浮窗。内联在 h2 里，字号继承标题。 */
.home__hero-name {
  padding: 0;
  border: none;
  border-bottom: 2px dashed var(--c-text-muted);
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
  transition: border-color 200ms ease, color 200ms ease;
}

.home__hero-name:hover {
  border-bottom-color: var(--c-accent);
  color: var(--c-accent);
}

.home__hero-name:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

/* 按钮都在卡片右下角：主按钮实心蓝，次按钮描边。 */
.home__hero-actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-3);
  margin-top: var(--sp-3);
  flex-wrap: wrap;
}

.home__hero-btn {
  min-height: 44px;
  padding: 0 var(--sp-5);
  border-radius: 999px;
  font-size: var(--fs-base);
  font-weight: 650;
  font-family: inherit;
  cursor: pointer;
  transition:
    background-color 200ms ease,
    border-color 200ms ease,
    color 200ms ease;
}

.home__hero-btn--primary {
  border: 1px solid var(--c-accent);
  background: var(--c-accent);
  color: var(--c-text-inverse);
}

.home__hero-btn--primary:hover {
  background: var(--c-accent-hover);
  border-color: var(--c-accent-hover);
}

.home__hero-btn--ghost {
  border: 1px solid var(--c-accent);
  background: transparent;
  color: var(--c-accent);
}

.home__hero-btn--ghost:hover {
  background: var(--c-accent-soft);
}

.home__hero-btn:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

/* ---- V2.1.2（需求6）：第三屏进行中项目条（青绿＝项目语义，不与五档混用） ---- */
.home__project-strip {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
  margin-bottom: var(--sp-5);
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--c-project);
  border-left-width: 4px;
  border-radius: var(--r-md);
  background: var(--c-project-soft);
}

.home__project-tag {
  flex: none;
  padding: 2px var(--sp-2);
  border-radius: var(--r-sm);
  background: var(--c-project);
  color: var(--c-text-inverse);
  font-size: var(--fs-xs);
  font-weight: 650;
}

.home__project-body {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: baseline;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.home__project-title {
  font-weight: 650;
  color: var(--c-text);
}

.home__project-blocker,
.home__project-next,
.home__project-empty-text {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.home__project-open {
  flex: none;
  min-height: 44px;
  padding: 0 var(--sp-4);
  border: 1px solid var(--c-project);
  border-radius: 999px;
  background: transparent;
  color: var(--c-project);
  font-size: var(--fs-base);
  font-weight: 650;
  font-family: inherit;
  cursor: pointer;
  transition: background-color 200ms ease, color 200ms ease;
}

.home__project-link {
  display: inline-flex;
  align-items: center;
  text-decoration: none;
}

.home__project-open:hover {
  background: var(--c-project);
  color: var(--c-text-inverse);
}

.home__project-open:focus-visible {
  outline: 2px solid var(--c-project);
  outline-offset: 2px;
}

@media (prefers-reduced-motion: reduce) {
  .home__project-open {
    transition: none;
  }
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
  /* min(300px,100%)：窄容器里列宽不超出容器，所有卡片（含自建库）严格等宽。
     v2.1.2 需求6：间距降一档，书架不再松散。 */
  grid-template-columns: repeat(auto-fill, minmax(min(300px, 100%), 1fr));
  gap: var(--sp-3);
}

/* 入场：每张卡片按索引错峰浮现，让「有几本书」这件事在第一眼就有节奏感。
   动画只跑一次（forwards），不会在滚动或重渲染时反复触发。 */
.home__cell {
  min-width: 0;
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

/* V2.0.1 需求1：删除知识库——被删卡片以非线性加速曲线迅速缩小消失。
   动画期间卡片仍在列表里（removingIds），播完才真正从 store 移除并 FLIP 补齐。 */
.home__cell--removing {
  animation: home-card-out 240ms cubic-bezier(0.55, 0, 0.85, 0.36) forwards;
  pointer-events: none;
}

@keyframes home-card-out {
  from {
    opacity: 1;
    transform: scale(1);
  }
  to {
    opacity: 0;
    transform: scale(0.55);
  }
}

.space-card--removing {
  pointer-events: none;
}

/* V2.0.1 需求1：管理态图标轻微抖动（iOS 卸载应用式 wiggle）。
   小幅 rotate/translate，错相位由列表项上的 --wiggle-delay 注入。 */
.home__icon-wiggle {
  display: inline-grid;
  flex: none;
}

.home__icon-wiggle--on {
  animation: home-icon-wiggle 320ms ease-in-out infinite;
  animation-delay: var(--wiggle-delay, 0ms);
  transform-origin: 50% 50%;
}

@keyframes home-icon-wiggle {
  0% {
    transform: rotate(0deg) translate(0, 0);
  }
  25% {
    transform: rotate(-2.4deg) translate(-0.6px, 0.4px);
  }
  50% {
    transform: rotate(0deg) translate(0.4px, -0.4px);
  }
  75% {
    transform: rotate(2.4deg) translate(0.6px, 0.4px);
  }
  100% {
    transform: rotate(0deg) translate(0, 0);
  }
}

.space-card {
  position: relative;
  display: flex;
  align-items: flex-start;
  gap: var(--sp-3);
  width: 100%;
  /* v2.1.2 需求6：内边距降档收紧；专属色边框常驻（不再等 hover）。 */
  padding: var(--sp-4);
  border: 1px solid color-mix(in srgb, var(--space-hue) 38%, var(--c-border));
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

/* v2.1.2 需求6：书卡液态玻璃图标已删除，专属色由常驻彩边＋代表色箭头表达。 */

/* 自建库卡片：与普通书卡片**同形状同尺寸**（复用 .space-card 的全部几何），
   只有配色与图标不同。站主要求不加液态玻璃效果，所以这里用朴素加号图标，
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

/* 我的笔记：尺寸与书卡片一致，用主色填底，进首页第一眼就能看到。 */
.notes-card {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-3);
  width: 100%;
  height: 100%;
  padding: var(--sp-4);
  border: 1px solid var(--c-accent);
  border-radius: 18px;
  background: var(--c-accent-soft);
  font-family: inherit;
  text-align: left;
  cursor: pointer;
  transition:
    box-shadow 320ms cubic-bezier(0.22, 1, 0.36, 1),
    transform 320ms cubic-bezier(0.22, 1, 0.36, 1);
}

.notes-card:hover {
  box-shadow: var(--shadow-2);
  transform: translateY(-3px);
}

.notes-card:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

.notes-card__icon,
.notes-card__arrow {
  display: grid;
  flex: none;
  place-items: center;
  background: var(--c-accent);
  color: var(--c-text-inverse);
}

.notes-card__icon {
  width: 56px;
  height: 56px;
  border-radius: 14px;
}

.notes-card__arrow {
  align-self: center;
  width: 26px;
  height: 26px;
  border-radius: 50%;
}

.notes-card__tag {
  color: var(--c-accent);
  font-weight: 560;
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
  /* v2.1.2 需求6：代表色按钮常驻着色，不再等 hover 才显色。 */
  color: var(--space-hue);
  background: var(--space-soft);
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

/* V2.0.1 需求1：管理操作条从上往下推进出现（slide-down），收起时反向滑出。 */
.manage-bar-slide-enter-active {
  transition:
    opacity 220ms ease,
    transform 260ms cubic-bezier(0.22, 1, 0.36, 1);
}

.manage-bar-slide-leave-active {
  transition:
    opacity 160ms ease,
    transform 180ms cubic-bezier(0.55, 0, 0.85, 0.36);
}

.manage-bar-slide-enter-from,
.manage-bar-slide-leave-to {
  opacity: 0;
  transform: translateY(-14px);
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

/* 尊重系统的「减少动态效果」设置：位移与旋转全部关掉，只留颜色变化。 */
@media (prefers-reduced-motion: reduce) {
  .home__cell {
    animation: none;
  }
  .home__cell--removing {
    animation: none;
    opacity: 0;
  }
  .home__icon-wiggle--on {
    animation: none;
  }
  .manage-bar-slide-enter-active,
  .manage-bar-slide-leave-active {
    transition: none;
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
