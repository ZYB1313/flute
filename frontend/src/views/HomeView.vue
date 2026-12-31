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
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

import { deleteManagedSpaces, renameManagedSpace } from "@/api/content";
import { fetchMyPbl, type MyPbl } from "@/api/pbl";
import { toApiError } from "@/api/client";
import EmptyState from "@/components/common/EmptyState.vue";
import NicknameDialog from "@/components/NicknameDialog.vue";
import BigProblemStage from "@/components/pbl/BigProblemStage.vue";
import { spacePaletteByIndex } from "@/composables/useSpacePalette";
import { useAccessStore } from "@/stores/access";
import { isNotesSlug } from "@/utils/noteText";
import { useAuthStore } from "@/stores/auth";
import { useProjectStore } from "@/stores/project";
import { useReaderStore } from "@/stores/reader";
import { useSolveStore } from "@/stores/solve";
import { shake, springFrom, tossOffScreen, zoomOpen } from "@/utils/playfulMotion";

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
/* v4.1.1：管理知识库，按 iOS 主屏的方式                                  */
/* 全部知识库抖动；自建库左上角出现减号，确认后才删；公共知识库删不掉。       */
/* ------------------------------------------------------------------ */

type Space = (typeof store.spaces)[number];

/** 管理态开关：默认关闭，普通浏览不受影响。 */
const manageMode = ref(false);
/** 等待二次确认的知识库；null 表示确认框关着。 */
const pendingDelete = ref<Space | null>(null);
/** 删除请求进行中。 */
const deleting = ref(false);
/** 删除失败的人话原因，显示在确认框里。 */
const manageError = ref<string | null>(null);
/** 标题下的一行提示；点了删不掉的公共库时换成原因。 */
const manageHint = ref("");
const gridRef = ref<HTMLElement | null>(null);
const cancelBtn = ref<HTMLButtonElement | null>(null);
/** v4.7.0：等待改名的知识库；null 表示改名框关着。 */
const pendingRename = ref<Space | null>(null);
const renameDraft = ref("");
const renaming = ref(false);
const renameError = ref<string | null>(null);
const renameInput = ref<HTMLInputElement | null>(null);
/** 与服务端同口径：最多 200 字。 */
const NAME_MAX = 200;

/** 只有自己建的私有库能删。is_owner 由服务端按访问者计算，后端删除时会再校验。 */
function canDelete(space: Space): boolean {
  return space.is_owner === true && space.visibility === "private";
}

const defaultHint = computed(() =>
  books.value.some(canDelete)
    ? "点左上角的减号删除自建知识库，点右上角的笔改名"
    : "你还没有自建知识库，公共知识库不能删除或改名",
);

/** 前端先拦一遍明显的问题（空、超长、换行、和自己的库重名）；服务端还会再校验。 */
function renameProblem(space: Space, raw: string): string | null {
  const name = raw.replace(/[ \t\u00a0\u3000]+/g, " ").trim();
  if (!name) return "名称不能为空";
  if (name.length > NAME_MAX) return `名称最多 ${NAME_MAX} 个字`;
  if (/[\r\n]/.test(raw)) return "名称不能包含换行";
  if (name === "我的笔记") return "「我的笔记」是笔记库专用的名称";
  const lower = name.toLowerCase();
  if (books.value.some((b) => b.id !== space.id && canDelete(b) && b.name.toLowerCase() === lower)) {
    return `已经有叫「${name}」的知识库了，换个名字吧`;
  }
  return null;
}

function askRename(space: Space): void {
  renameError.value = null;
  renameDraft.value = space.name;
  pendingRename.value = space;
}

function cancelRename(): void {
  if (!renaming.value) pendingRename.value = null;
}

watch(pendingRename, async (space) => {
  if (!space) return;
  await nextTick();
  renameInput.value?.focus();
  renameInput.value?.select();
});

async function confirmRename(): Promise<void> {
  const space = pendingRename.value;
  if (!space || renaming.value) return;
  const problem = renameProblem(space, renameDraft.value);
  if (problem) {
    renameError.value = problem;
    return;
  }
  renaming.value = true;
  renameError.value = null;
  try {
    const out = await renameManagedSpace(space.id, renameDraft.value);
    store.spaces = store.spaces.map((s) => (s.id === space.id ? { ...s, name: out.name } : s));
    pendingRename.value = null;
    manageHint.value = out.changed ? `已改名为「${out.name}」` : "名称没有变化";
  } catch (err) {
    renameError.value = toApiError(err).message;
  } finally {
    renaming.value = false;
  }
}

function toggleManage(): void {
  manageMode.value = !manageMode.value;
  pendingDelete.value = null;
  manageHint.value = "";
}

function cells(): HTMLElement[] {
  return Array.from(gridRef.value?.querySelectorAll<HTMLElement>("[data-space-id]") ?? []);
}

/** 管理态下点卡片不打开：能删的弹确认，不能删的摇摇头说明原因。 */
function onCardClick(space: Space, event: MouseEvent): void {
  const card = event.currentTarget as HTMLElement;
  if (!manageMode.value) {
    zoomOpen(card, "var(--c-accent)");
    open(space.slug);
    return;
  }
  if (canDelete(space)) {
    askDelete(space);
    return;
  }
  manageHint.value = `「${space.name}」是公共知识库，不能删除`;
  shake(card);
}

function askDelete(space: Space): void {
  manageError.value = null;
  pendingDelete.value = space;
}

function cancelDelete(): void {
  if (!deleting.value) pendingDelete.value = null;
}

// 焦点先落在「取消」上：误按回车不会删库。
watch(pendingDelete, async (space) => {
  if (!space) return;
  await nextTick();
  cancelBtn.value?.focus();
});

async function confirmDelete(): Promise<void> {
  const space = pendingDelete.value;
  if (!space || deleting.value) return;
  deleting.value = true;
  manageError.value = null;
  try {
    await deleteManagedSpaces([space.id]);
  } catch (err) {
    manageError.value = toApiError(err).message;
    deleting.value = false;
    return;
  }
  pendingDelete.value = null;
  // 先掉下去、消失，再让后面的补上来。
  const cell = cells().find((el) => el.dataset.spaceId === space.id);
  const card = cell?.querySelector<HTMLElement>(".home__jiggle");
  const hue = spacePaletteByIndex(books.value.findIndex((b) => b.id === space.id)).hue;
  if (card) await tossOffScreen(card, hue);
  const before = new Map(cells().map((el) => [el.dataset.spaceId ?? "", el.getBoundingClientRect()]));
  // 只从本地列表摘掉，不整表重载：重载会把网格换成加载圈，补位动画就没了。
  store.spaces = store.spaces.filter((s) => s.id !== space.id);
  await nextTick();
  springFrom(cells(), before);
  manageHint.value = `已删除「${space.name}」`;
  deleting.value = false;
}

/** 鼠标划过书卡时朝指针轻轻倾斜；触屏没有悬停，不处理。 */
function onTilt(event: PointerEvent): void {
  if (event.pointerType !== "mouse" || manageMode.value) return;
  const card = event.currentTarget as HTMLElement;
  const r = card.getBoundingClientRect();
  card.style.setProperty("--tilt-y", `${((event.clientX - r.left) / r.width - 0.5) * 7}deg`);
  card.style.setProperty("--tilt-x", `${(0.5 - (event.clientY - r.top) / r.height) * 7}deg`);
}

function endTilt(event: PointerEvent): void {
  const card = event.currentTarget as HTMLElement;
  card.style.removeProperty("--tilt-x");
  card.style.removeProperty("--tilt-y");
}

/** 首屏大卡的点纸：指针附近的点亮起来。 */
function onHeroMove(event: PointerEvent): void {
  if (event.pointerType !== "mouse") return;
  const hero = event.currentTarget as HTMLElement;
  const r = hero.getBoundingClientRect();
  hero.style.setProperty("--mx", `${event.clientX - r.left}px`);
  hero.style.setProperty("--my", `${event.clientY - r.top}px`);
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
      <!-- v4.2.0：首屏改为大问题舞台（PBL 优先）。 -->
      <BigProblemStage :name="heroName" @rename="nicknameOpen = true" />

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

      <!-- 练：大题陪写压成一条。一个主张、一条证据、一个动作。 -->
      <section
        class="home__hero"
        aria-label="大题练习"
        data-test="home-hero"
        @pointermove="onHeroMove"
      >
        <span class="home__hero-tag">练</span>
        <div class="home__hero-body">
          <h2 class="home__hero-title">
            {{
              inProgressAttempt
                ? `「${inProgressAttempt.title}」`
                : pendingCorrection
                  ? "一道错题待订正"
                  : "大题陪写"
            }}
          </h2>
          <span v-if="heroMeta" class="home__hero-meta" data-test="home-hero-meta">
            {{ heroMeta }}
          </span>
        </div>
        <button
          v-if="!inProgressAttempt && pendingCorrection"
          class="home__hero-btn home__hero-btn--ghost"
          type="button"
          data-test="home-hero-correct"
          @click="onHeroCorrect"
        >
          去订正
        </button>
        <button
          v-else
          class="home__hero-btn home__hero-btn--primary"
          type="button"
          data-test="home-hero-primary"
          @click="onHeroPrimary"
        >
          {{ inProgressAttempt ? "继续这道题" : "开始一道新题" }}
        </button>
      </section>

      <header class="home__head">
        <div class="home__head-text">
          <h1 class="home__title">知识库</h1>
          <p v-if="manageMode" class="home__subtitle" role="status" data-test="home-manage-hint">
            {{ manageHint || defaultHint }}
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
          :style="{
            '--enter-delay': `${(index + 1) * 55}ms`,
            '--jiggle-delay': `${(index % 5) * -53}ms`,
            '--jiggle-time': `${128 + (index % 3) * 14}ms`,
          }"
        >
          <div class="home__jiggle" :class="{ 'home__jiggle--on': manageMode }">
          <button
            class="space-card"
            :class="{ 'space-card--managing': manageMode }"
            type="button"
            :style="cardVars(index)"
            :aria-label="
              !manageMode
                ? `打开知识库 ${space.name}`
                : canDelete(space)
                  ? `删除知识库 ${space.name}`
                  : `${space.name}，公共知识库，不能删除`
            "
            @click="onCardClick(space, $event)"
            @pointermove="onTilt"
            @pointerleave="endTilt"
          >
            <span class="space-card__body">
              <span class="space-card__name">{{ space.name }}</span>
              <span v-if="space.description" class="space-card__desc">
                {{ space.description }}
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
          <Transition name="minus-pop">
            <button
              v-if="manageMode && canDelete(space)"
              class="home__minus"
              type="button"
              :aria-label="`删除 ${space.name}`"
              data-test="home-minus"
              @click="askDelete(space)"
            >
              <span aria-hidden="true" />
            </button>
          </Transition>
          <Transition name="minus-pop">
            <button
              v-if="manageMode && canDelete(space)"
              class="home__rename"
              type="button"
              :aria-label="`改名 ${space.name}`"
              data-test="home-rename"
              @click="askRename(space)"
            >
              <span aria-hidden="true">
                <svg viewBox="0 0 16 16" width="13" height="13" fill="none">
                  <path
                    d="M10.5 2.5l3 3L6 13H3v-3l7.5-7.5z"
                    stroke="currentColor"
                    stroke-width="1.7"
                    stroke-linejoin="round"
                  />
                </svg>
              </span>
            </button>
          </Transition>
          </div>
        </li>
      </ul>

      <EmptyState
        v-if="!store.spacesLoading && !books.length"
        variant="no-access"
        title="暂无站长提供的知识库"
        description="你的激活码还没有关联任何知识库。你可以用上面的「自建库」上传自己的 PDF、Word、Excel、Markdown 或 PPT，或联系站长确认授权范围。"
      />
    </div>

    <!-- 二次确认：删除不可恢复。 -->
    <Teleport to="body">
      <Transition name="del-alert">
        <div
          v-if="pendingDelete"
          class="del-alert"
          data-test="home-manage-confirm"
          @click.self="cancelDelete"
          @keydown.esc="cancelDelete"
        >
          <div
            class="del-alert__box"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="del-alert-title"
            aria-describedby="del-alert-text"
          >
            <h2 id="del-alert-title">删除「{{ pendingDelete.name }}」？</h2>
            <p id="del-alert-text">
              库里的内容会删除，无法恢复。你的划线、学习记录和做题记录会保留：以后导入内容相近的库会自动接上，也可以在「我的学习」里手动指定。
            </p>
            <p v-if="manageError" class="del-alert__error" role="alert" data-test="home-manage-error">
              {{ manageError }}
            </p>
            <div class="del-alert__actions">
              <button
                ref="cancelBtn"
                type="button"
                :disabled="deleting"
                data-test="home-manage-cancel"
                @click="cancelDelete"
              >
                取消
              </button>
              <button
                class="del-alert__danger"
                type="button"
                :disabled="deleting"
                data-test="home-manage-confirm-delete"
                @click="confirmDelete"
              >
                {{ deleting ? "正在删除" : "删除" }}
              </button>
            </div>
          </div>
        </div>
      </Transition>
    </Teleport>

    <!-- v4.7.0：改名。 -->
    <Teleport to="body">
      <Transition name="del-alert">
        <div
          v-if="pendingRename"
          class="del-alert"
          data-test="home-rename-dialog"
          @click.self="cancelRename"
          @keydown.esc="cancelRename"
        >
          <form
            class="del-alert__box"
            role="dialog"
            aria-modal="true"
            aria-labelledby="rename-title"
            @submit.prevent="confirmRename"
          >
            <h2 id="rename-title">给「{{ pendingRename.name }}」改名</h2>
            <label class="rename__label" for="rename-input">新名称</label>
            <input
              id="rename-input"
              ref="renameInput"
              v-model="renameDraft"
              class="rename__input"
              type="text"
              :maxlength="NAME_MAX + 20"
              autocomplete="off"
              data-test="home-rename-input"
              @input="renameError = null"
            />
            <p class="rename__count">{{ renameDraft.trim().length }} / {{ NAME_MAX }}</p>
            <p v-if="renameError" class="del-alert__error" role="alert" data-test="home-rename-error">
              {{ renameError }}
            </p>
            <div class="del-alert__actions">
              <button type="button" :disabled="renaming" data-test="home-rename-cancel" @click="cancelRename">
                取消
              </button>
              <button
                class="del-alert__primary"
                type="submit"
                :disabled="renaming"
                data-test="home-rename-save"
              >
                {{ renaming ? "正在保存" : "保存" }}
              </button>
            </div>
          </form>
        </div>
      </Transition>
    </Teleport>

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

/* ---- v4.2.0：练习条（仍走米色点纸令牌，压成一行） ---- */
.home__hero {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
  margin-bottom: var(--sp-6);
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  box-shadow: var(--nm-raised);
  background-color: var(--c-paper-bg, var(--c-bg-elev));
  background-image: radial-gradient(
    var(--c-paper-dot, var(--c-border)) 1px,
    transparent 1.4px
  );
  background-size: var(--paper-dot-gap, 22px) var(--paper-dot-gap, 22px);
  position: relative;
  isolation: isolate;
}

/* 指针附近的点变成强调色：同一张点阵换个颜色，用遮罩只露出一圈。 */
.home__hero::before {
  content: "";
  position: absolute;
  inset: 0;
  z-index: -1;
  border-radius: inherit;
  background-image: radial-gradient(var(--c-accent) 1.6px, transparent 2px);
  background-size: var(--paper-dot-gap, 22px) var(--paper-dot-gap, 22px);
  -webkit-mask-image: radial-gradient(130px circle at var(--mx, 50%) var(--my, 50%), #000, transparent);
  mask-image: radial-gradient(130px circle at var(--mx, 50%) var(--my, 50%), #000, transparent);
  opacity: 0;
  transition: opacity 320ms ease;
  pointer-events: none;
}

.home__hero:hover::before {
  opacity: 0.75;
}

.home__hero-tag {
  flex: none;
  padding: 2px var(--sp-2);
  border-radius: var(--r-sm);
  background: var(--c-accent);
  color: var(--c-text-inverse);
  font-size: var(--fs-xs);
  font-weight: 650;
}

.home__hero-body {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: baseline;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.home__hero-meta {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.home__hero-title {
  margin: 0;
  font-size: var(--fs-base);
  font-weight: 650;
  color: var(--c-text);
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
  box-shadow: var(--nm-accent-raised);
  color: var(--c-text-inverse);
}

.home__hero-btn--primary:hover {
  background: var(--c-accent-hover);
  border-color: var(--c-accent-hover);
}

.home__hero-btn--ghost {
  border: 1px solid var(--nm-edge);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised-sm);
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
  border: 1px solid var(--nm-edge);
  border-left: 4px solid var(--c-project);
  border-radius: var(--r-lg);
  background: var(--c-project-soft);
  box-shadow: var(--nm-raised);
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
  border: 1px solid var(--nm-edge);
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
  box-shadow: var(--nm-raised-sm);
}

.home__manage-btn:active:not(:disabled) {
  box-shadow: var(--nm-inset-sm);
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
  /* v4.2.0：每行同高（取最高的一张），上下两行卡片不再错位。 */
  grid-auto-rows: 1fr;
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

/* 管理态：整张卡片抖动（iOS 主屏编辑模式）。用独立的 rotate/translate 属性，
   不和卡片自己的 transform、入场动画、补位动画抢同一个属性。 */
.home__jiggle {
  position: relative;
  height: 100%;
}

.home__jiggle--on {
  animation: home-jiggle var(--jiggle-time, 140ms) ease-in-out var(--jiggle-delay, 0ms) infinite alternate;
}

@keyframes home-jiggle {
  from {
    rotate: -0.75deg;
    translate: -0.6px 0.5px;
  }
  to {
    rotate: 0.75deg;
    translate: 0.6px -0.5px;
  }
}

/* 减号：可见 26px，点击范围 44px。 */
.home__minus {
  position: absolute;
  top: -20px;
  left: -20px;
  z-index: 2;
  display: grid;
  place-items: center;
  width: 44px;
  height: 44px;
  padding: 0;
  border: 0;
  background: none;
  cursor: pointer;
}

.home__minus span {
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  border-radius: 50%;
  background: var(--c-danger);
  box-shadow: 0 2px 6px rgb(0 0 0 / 0.28);
  transition: scale 200ms cubic-bezier(0.3, 1.6, 0.5, 1);
}

.home__minus span::before {
  content: "";
  width: 12px;
  height: 2.5px;
  border-radius: 2px;
  background: #fff;
}

.home__minus:hover span {
  scale: 1.15;
}

.home__minus:active span {
  scale: 0.88;
}

.home__minus:focus-visible {
  outline: 2px solid var(--c-danger);
  outline-offset: -6px;
  border-radius: 50%;
}

/* 改名笔：右上角，与减号对称。 */
.home__rename {
  position: absolute;
  top: -20px;
  right: -20px;
  z-index: 2;
  display: grid;
  place-items: center;
  width: 44px;
  height: 44px;
  padding: 0;
  border: 0;
  background: none;
  color: #fff;
  cursor: pointer;
}

.home__rename span {
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  border-radius: 50%;
  background: var(--c-accent);
  box-shadow: 0 2px 6px rgb(0 0 0 / 0.28);
  transition: scale 200ms cubic-bezier(0.3, 1.6, 0.5, 1);
}

.home__rename:hover span {
  scale: 1.15;
}

.home__rename:active span {
  scale: 0.88;
}

.home__rename:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: -6px;
  border-radius: 50%;
}

.rename__label {
  display: block;
  margin-top: var(--sp-3);
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  text-align: left;
}

.rename__input {
  box-sizing: border-box;
  width: 100%;
  min-height: 44px;
  margin-top: var(--sp-1);
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: 12px;
  background: var(--c-bg);
  color: var(--c-text);
  font: inherit;
}

.rename__input:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 1px;
}

.del-alert__box .rename__count {
  margin-top: var(--sp-1);
  font-size: var(--fs-xs, 12px);
  text-align: right;
}

.minus-pop-enter-active {
  transition: scale 340ms cubic-bezier(0.3, 1.7, 0.5, 1);
}

.minus-pop-leave-active {
  transition: scale 140ms ease-in;
}

.minus-pop-enter-from,
.minus-pop-leave-to {
  scale: 0;
}

/* 二次确认框。 */
.del-alert {
  position: fixed;
  inset: 0;
  z-index: 1100;
  display: grid;
  place-items: center;
  padding: var(--sp-5);
  background: rgb(0 0 0 / 0.38);
}

.del-alert__box {
  width: min(320px, 100%);
  padding: var(--sp-5) var(--sp-4) var(--sp-4);
  border-radius: 20px;
  background: var(--c-bg-elev);
  color: var(--c-text);
  text-align: center;
  box-shadow: var(--shadow-2);
}

.del-alert__box h2 {
  margin: 0;
  font-size: var(--fs-lg);
  overflow-wrap: anywhere;
}

.del-alert__box p {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-sm);
  line-height: 1.6;
  color: var(--c-text-muted);
}

.del-alert__box .del-alert__error {
  color: var(--c-danger);
}

.del-alert__actions {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--sp-2);
  margin-top: var(--sp-4);
}

.del-alert__actions button {
  min-height: 46px;
  border: 0;
  border-radius: 13px;
  background: var(--c-bg-sunken);
  color: var(--c-text);
  font: inherit;
  font-weight: 600;
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.del-alert__actions .del-alert__primary {
  background: var(--c-accent);
  color: #fff;
}

.del-alert__actions .del-alert__danger {
  background: var(--c-danger);
  color: #fff;
}

.del-alert__actions button:disabled {
  opacity: 0.6;
  cursor: default;
}

.del-alert__actions button:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

.del-alert-enter-active,
.del-alert-leave-active {
  transition: opacity 180ms ease;
}

.del-alert-enter-active .del-alert__box {
  transition: transform 340ms cubic-bezier(0.3, 1.5, 0.5, 1);
}

.del-alert-enter-from,
.del-alert-leave-to {
  opacity: 0;
}

.del-alert-enter-from .del-alert__box {
  transform: scale(1.14);
}

.space-card {
  position: relative;
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  width: 100%;
  height: 100%;
  /* v2.1.2 需求6：内边距降档收紧；专属色边框常驻（不再等 hover）。 */
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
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
  box-shadow: var(--nm-raised-lg);
  transform: perspective(700px) translateY(-3px) rotateX(var(--tilt-x, 0deg)) rotateY(var(--tilt-y, 0deg));
}

/* 管理态下卡片只抖不浮。 */
.space-card--managing:hover {
  transform: none;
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
  border-color: transparent;
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset);
}

.space-card--create:hover {
  box-shadow: var(--nm-inset-sm);
  transform: none;
}

.space-card__plus {
  flex: none;
  display: grid;
  place-items: center;
  width: 56px;
  height: 56px;
  border-radius: 14px;
  border: 1px solid transparent;
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  transition:
    color 220ms ease,
    border-color 220ms ease;
  box-shadow: var(--nm-inset-sm);
}

.space-card__plus svg {
  transition: rotate 520ms cubic-bezier(0.3, 1.6, 0.5, 1);
}

.space-card--create:hover .space-card__plus svg:not([data-test]) {
  rotate: 180deg;
}

.notes-card:hover .notes-card__icon svg {
  animation: notes-wobble 620ms ease-in-out;
}

@keyframes notes-wobble {
  20% { rotate: -14deg; }
  45% { rotate: 11deg; }
  70% { rotate: -6deg; }
}

.space-card--create:hover .space-card__plus {
  color: var(--c-text);
  border-color: var(--c-text-muted);
}

/* 我的笔记：尺寸与书卡片一致，用主色填底，进首页第一眼就能看到。 */
.notes-card {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  width: 100%;
  height: 100%;
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-accent-soft);
  box-shadow: var(--nm-raised);
  font-family: inherit;
  text-align: left;
  cursor: pointer;
  transition:
    box-shadow 320ms cubic-bezier(0.22, 1, 0.36, 1),
    transform 320ms cubic-bezier(0.22, 1, 0.36, 1);
}

.notes-card:hover {
  box-shadow: var(--nm-raised-lg);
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

/* 窄屏：标题与管理按钮换行不溢出。 */
@media (max-width: 640px) {
  .home__head {
    flex-wrap: wrap;
  }
}

/* 尊重系统的「减少动态效果」设置：位移与旋转全部关掉，只留颜色变化。 */
@media (prefers-reduced-motion: reduce) {
  .home__cell {
    animation: none;
  }
  .home__jiggle--on,
  .notes-card:hover .notes-card__icon svg {
    animation: none;
  }
  .minus-pop-enter-active,
  .minus-pop-leave-active,
  .del-alert-enter-active .del-alert__box,
  .space-card__plus svg {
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
