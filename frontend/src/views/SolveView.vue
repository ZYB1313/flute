<script setup lang="ts">
/**
 * V2.0.1 大题陪写：选书 → AI 生成大题 → 只写关键步（1-3 步）→ AI 补常规过程。
 * V2.0.4：默认不选书；点「生成一道大题」先弹选书窗，选定后才出题。
 *
 * 新语义（用户判定旧「全步骤填空」不达标）：
 * * 「生成一道大题」调 generate(mode=solve)，题面 AiMarkdown 渲染；
 * * 步骤区只铺 key 步输入槽；写对 → 鼓励胶囊 → reveal 补 routine（只读渲染）
 *   → 推进下一 key 槽；写错 → 指出/提示文案，停留本槽直到写对或等价；
 * * 每个 key 槽旁「提示」按钮：level 递增越来越直白，到 max 后禁用；
 * * uncertain 仍是诚实态（V-D2）：不扣分，保留申诉复核出口。
 *
 * 既有题列表通路保留（AI 题自动 published 会出现在列表里，全步骤作答）。
 *
 * 防泄露（V-F3）：generate 返回的 key 步 step_md 是参考答案，只取
 * ordinal/kind 做骨架，绝不预先渲染；routine 步只在写对后由 reveal 下发。
 *
 * 平板/电脑适配：≤900 单列、触控 ≥44px；做题区底部留白，不被胶囊遮挡。
 */
import { NButton, NSelect, NSpin } from "naive-ui";
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";

import { renderMarkdown } from "@/composables/useMarkdown";
import { useViewport } from "@/composables/useViewport";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import EmptyState from "@/components/common/EmptyState.vue";
import DrawnCheck from "@/components/solve/fx/DrawnCheck.vue";
import PaperConfetti from "@/components/solve/fx/PaperConfetti.vue";
import SealStamp from "@/components/solve/fx/SealStamp.vue";
import AiContinuePanel from "@/components/solve/AiContinuePanel.vue";
import { formulaLines } from "@/composables/formulaLines";
import StepComposer from "@/components/solve/StepComposer.vue";
import GeneratePicker from "@/components/solve/GeneratePicker.vue";
import MasteryCard from "@/components/solve/MasteryCard.vue";
import PageInkSheet from "@/components/solve/PageInkSheet.vue";
import SkeletonSheet from "@/components/solve/SkeletonSheet.vue";
import { SKELETON_ONLY } from "@/constants/solveModes";
import { setInkAttempt } from "@/composables/inkAllowance";
import SolveModeTabs from "@/components/solve/SolveModeTabs.vue";
import SolveQuotaModal from "@/components/solve/SolveQuotaModal.vue";
import { useReaderStore } from "@/stores/reader";
import { useSolveStore } from "@/stores/solve";
import { useUiStore } from "@/stores/ui";
import type { SkeletonFinishResult, SolveGenerateOptions, SolvePractice, SolveVerdict } from "@/api/solve";
import type { StepTrace } from "@/composables/writingTrace";

const store = useSolveStore();
const reader = useReaderStore();
const ui = useUiStore();
const router = useRouter();
const route = useRoute();
const { isCompact } = useViewport();

// ---- V2.1.3（需求二）：答题面板局部深浅色 ----------------------------------
// 默认跟随全局主题；右上角点一下锁定为相反色（只作用于本面板，不改全局）。
// CSS 变量在面板根按 data-solve-theme 重定义，面板内所有卡片/输入/气泡随动。
const panelLocalTheme = ref<"light" | "dark" | null>(null);
const panelTheme = computed<"light" | "dark">(
  () => panelLocalTheme.value ?? ui.resolvedTheme,
);

function togglePanelTheme(): void {
  panelLocalTheme.value = panelTheme.value === "dark" ? "light" : "dark";
}

const slug = ref<string | null>(null);

/**
 * v3.2.0：页面与后端同源的 Credits 定价说明。
 * v4.6.0：先说今天还剩几道免费、通行证还剩几道，再说之后的价格。
 */
const solvePriceText = computed(() => {
  const b = store.billing;
  const pricing = store.quota?.pricing;
  const price = b?.prices.practice ?? pricing?.practice;
  if (!price) return "";
  if (b?.pass && b.pass.left_today > 0) return `通行证生效中：今天还能做 ${b.pass.left_today} 道，不扣 Credits`;
  if (b && b.free_left > 0) {
    const after = b.trial ? "之后用试用额度" : `之后 ${price} Credits / 道`;
    return `今天还能免费做 ${b.free_left} 道 · ${after} · 生成失败不扣`;
  }
  return store.quota?.trial
    ? `试用额度内免费 · 激活后 ${price} Credits / 道`
    : `AI 命制 1 道：${price} Credits · 题里的判定、提示、补过程都不再另收 · 生成失败不扣`;
});

/** v4.6.0：每道题前几次手写识别含在题价里，超出才按次收。 */
const inkNote = computed(() => {
  const price = store.billing?.prices.ink ?? store.quota?.pricing?.ink;
  if (!price) return "";
  const included = store.billing?.ink_included ?? 0;
  const head = included > 0 ? `手写识别：每道题前 ${included} 次含在题价里，之后每次 ` : "手写识别：每次成功 ";
  return `${head}${price} Credits，没认出来不扣。键盘、口述和「点哪改哪」都免费。`;
});

const spaceOptions = computed(() =>
  reader.spaces.map((space) => ({ value: space.slug, label: space.name })),
);

/** 题面渲染（本地 KaTeX，无 CDN）。 */
function statementHtml(md: string): string {
  return renderMarkdown(md);
}

/** 参考步骤渲染。 */
function refStepHtml(md: string): string {
  return renderMarkdown(md);
}

const VERDICT_LABEL: Record<SolveVerdict, string> = {
  correct: "正确",
  incorrect: "错误",
  uncertain: "待确认",
  skipped: "已跳过",
};

function verdictClass(verdict: SolveVerdict | null): string {
  if (!verdict) return "";
  return `solve__verdict--${verdict}`;
}

async function onSpaceChange(next: string): Promise<void> {
  slug.value = next;
  await store.loadProblems(next);
}

async function onStart(problemId: string): Promise<void> {
  await store.startProblem(problemId);
}

// ---- V2.1.1（契约1）：未选书时的「最近新出 / 最近做过」 --------------------

/** 点最近新出的一道题：按投影里的 space_slug 加载该书列表后开答（点题进入）。 */
async function onStartRecent(problem: { id: string; space_slug?: string }): Promise<void> {
  const target = problem.space_slug;
  if (!target) return;
  if (slug.value !== target) {
    slug.value = target;
    await store.loadProblems(target);
  }
  await store.startProblem(problem.id);
}

/** 点最近做过的一条：回到该书题列表，找到该题续答（attempt 服务端续用）。 */
async function onResumeRecent(attempt: { problem_id: string; space_slug: string }): Promise<void> {
  slug.value = attempt.space_slug;
  await store.loadProblems(attempt.space_slug);
  await store.startProblem(attempt.problem_id);
}

/** 「最近做过」状态短语。 */
const ATTEMPT_STATUS_LABEL: Record<string, string> = {
  in_progress: "进行中",
  completed: "已完成",
};

// ---- V2.0.1 陪写流程 --------------------------------------------------------

// ---- V2.0.4 出题选书弹窗：默认不选书，点「生成」先选知识库 ------------------
const pickOpen = ref(false);
const pickedSlug = ref<string | null>(null);

/** 点「生成一道大题」：先弹选书窗，选定后才真正出题。 */
function onGenerate(): void {
  pickedSlug.value = slug.value;
  pickOpen.value = true;
}

function onPickCancel(): void {
  pickOpen.value = false;
}

/** 弹窗里点一本书：关窗 → 同步顶部选书 → 按该书生成并开答。 */
async function onPickGenerate(target: string, options?: SolveGenerateOptions): Promise<void> {
  pickOpen.value = false;
  slug.value = target;
  if (options) await store.generateSolving(target, options);
  else await store.generateSolving(target);
}

async function onHint(ordinal: number): Promise<void> {
  await store.requestHint(ordinal);
}

// ---- V2.1.1（契约3/4）/ V2.1.2：AI 写到下一关键步前 -------------------------
// 思路不再单独提交：公式框兼收中文思路，「提交本步」时后端判分通路直接理解。

/** V2.1.3（需求一）：「AI 补写到下一步」开独立只读流式面板——先填锚步
 *  参考正确内容，再流式补写到下一关键步前；绝不改动学生已输入的步骤。 */
function onRevealTo(ordinal: number): void {
  if (store.continuePanel?.streaming) return;
  void store.startContinue(ordinal);
}

/** V2.2.1（需求④）：复杂关键步「AI 帮我写」——代写本步完整解答，
 *  学生只需在框里写公式名称或思路方向，仍可自己提交判定。 */
function onComplexAssist(ordinal: number): void {
  void store.assistKeyStep(ordinal);
}

/** 本锚步的补写面板（一次一个，插在锚步行之后）。 */
function continueFor(ordinal: number) {
  const panel = store.continuePanel;
  return panel && panel.fromOrdinal === ordinal ? panel : null;
}

/** V2.1.2 门控：本步「最起码不算错误」（correct/uncertain）才允许补写。 */
function revealEligible(ordinal: number): boolean {
  const step =
    store.solvingSteps.find((s) => s.ordinal === ordinal) ??
    store.steps.find((s) => s.ordinal === ordinal);
  return step?.verdict === "correct" || step?.verdict === "uncertain";
}

/** 补写按钮用得上才出现：本步已判对/待确认，或已经补写过。 */
function showReveal(ordinal: number): boolean {
  return revealEligible(ordinal) || !!continueFor(ordinal);
}

/** 按钮禁用：未达门槛 / 本步判定中 / 全局补写中 / 已收尾。 */
function revealDisabled(ordinal: number): boolean {
  const step =
    store.solvingSteps.find((s) => s.ordinal === ordinal) ??
    store.steps.find((s) => s.ordinal === ordinal);
  return (
    !revealEligible(ordinal) ||
    !!step?.busy ||
    !!store.continuePanel?.streaming ||
    !!store.summary
  );
}

/** 列表题锚步完整解答面板（kind="key" 的补写行，只读不填框）。 */
function anchorFor(ordinal: number): { ordinal: number; step_md: string } | null {
  return (
    store.revealedSteps.find((s) => s.ordinal === ordinal && s.kind === "key") ?? null
  );
}

/**
 * 提示球文案随级别变化（契约4）：大题陪写最高级提示（level3）即代写，
 * 下一级按钮文案改成「AI 帮我写」；已代写后显示「已代写到下一关键步前」。
 */
function hintOrbLabel(ordinal: number): string {
  const h = store.hints[ordinal];
  if (!h) return "提示";
  if (practiceFor(ordinal)) {
    if (h.revealed) return "已示范";
    if (!h.busy && h.max_level === 3 && h.level === 2) return "看示范（不计次数）";
  }
  if (h.revealed) return "已代写到下一关键步前";
  if (h.max_level > 0 && h.level >= h.max_level) return "已是最直白提示";
  if (h.busy) return "提示生成中…";
  if (h.max_level === 3 && h.level === 2) return "AI 帮我写到下一关键步前";
  if (h.level > 0) return `提示 ${h.level}/${h.max_level} · 再直白一点`;
  return "提示";
}

/** 做题时间线：key 槽 + 已揭晓补写行按 ordinal 合并（只读块插在两 key 之间）。
 *  V2.1.2：kind="key" 的锚步完整解答排在同 ordinal 学生输入行之后。 */
type TimelineRow =
  | { type: "key"; ordinal: number }
  | { type: "routine"; ordinal: number; step_md: string; kind: "routine" | "key" }
  | { type: "continue"; ordinal: number };

/** 同 ordinal 内的行序：学生输入行 → 旧只读块 → 流式补写面板。 */
const ROW_RANK: Record<TimelineRow["type"], number> = { key: 0, routine: 1, continue: 2 };

const timeline = computed<TimelineRow[]>(() => {
  const rows: TimelineRow[] = [
    ...store.solvingSteps.map((s): TimelineRow => ({ type: "key", ordinal: s.ordinal })),
    ...store.revealedSteps.map(
      (s): TimelineRow => ({
        type: "routine",
        ordinal: s.ordinal,
        step_md: s.step_md,
        kind: s.kind === "key" ? "key" : "routine",
      }),
    ),
  ];
  // V2.1.3（需求一）：流式补写面板插在锚步（学生行）之后。
  if (store.continuePanel) {
    rows.push({ type: "continue", ordinal: store.continuePanel.fromOrdinal });
  }
  return rows.sort((a, b) => {
    if (a.ordinal !== b.ordinal) return a.ordinal - b.ordinal;
    return ROW_RANK[a.type] - ROW_RANK[b.type];
  });
});

/** V3.8.0：这一步是不是还要自己写的常规步，是的话返回这一类的进度。 */
function practiceFor(ordinal: number): SolvePractice | undefined {
  return (store.solvingProblem ? store.solvingSteps : store.steps).find((s) => s.ordinal === ordinal)?.practice;
}

const hasPractice = computed(() =>
  (store.solvingProblem ? store.solvingSteps : store.steps).some((s) => s.practice),
);

/** key 槽在关键步序列里的展示序（第几个关键步，从 1 起）。 */
function keyIndex(ordinal: number): number {
  return store.keyOrdinals.indexOf(ordinal) + 1;
}

function solvingStep(ordinal: number) {
  return store.solvingSteps.find((s) => s.ordinal === ordinal) ?? null;
}

/** 全部步骤都是自己写对的：印章盖「全对」，再撒一把彩纸。 */
const flawless = computed(() => {
  const s = store.summary;
  return !!s && s.steps_total > 0 && s.incorrect === 0 && s.uncertain === 0 && !s.skipped;
});

/** 已写对、已跳过或整题收尾后不再改动。 */
function stepLocked(ordinal: number): boolean {
  const verdict = solvingStep(ordinal)?.verdict;
  return verdict === "correct" || verdict === "skipped" || !!store.summary;
}

/** 「说动作」可以接着做的式子：题面里的、之前写对的、AI 补写的，由远到近取最后 4 条。 */
function moveLines(ordinal: number): string[] {
  const pick = (md: string): string[] =>
    [...md.matchAll(/\$\$([\s\S]+?)\$\$|\$([^$\n]+)\$/g)].map((m) => (m[1] ?? m[2] ?? "").trim());
  const statement = store.solvingProblem?.statement_md ?? store.currentProblem?.statement_md ?? "";
  const own = (store.solvingProblem ? store.solvingSteps : store.steps)
    .filter((s) => s.ordinal < ordinal && s.verdict === "correct")
    .map((s) => ({ ordinal: s.ordinal, rows: s.latex.includes("$") ? pick(s.latex) : formulaLines(s.latex) }));
  const filled = store.revealedSteps
    .filter((s) => s.ordinal < ordinal)
    .map((s) => ({ ordinal: s.ordinal, rows: pick(s.step_md) }));
  const panel = store.continuePanel;
  if (panel && !panel.streaming && panel.fromOrdinal < ordinal) {
    filled.push({ ordinal: panel.fromOrdinal, rows: pick(panel.text) });
  }
  const steps = [...own, ...filled].sort((a, b) => a.ordinal - b.ordinal).flatMap((s) => s.rows);
  // 单个字母、数字或纯中文思路没有可操作的结构。
  const usable = [...pick(statement), ...steps].filter(
    (line) => line.length >= 4 && line.length <= 400 && !/[\u3400-\u9fff]/.test(line),
  );
  return [...new Set(usable.reverse())].slice(0, 4).reverse();
}

/** 提示按钮态：到 max_level 后禁用并改文案。 */
function hintMaxed(ordinal: number): boolean {
  const h = store.hints[ordinal];
  return !!h && h.max_level > 0 && h.level >= h.max_level;
}

/** 鼓励胶囊：写对关键步弹出，2.4s 自动收起（液态玻璃视觉，不挡滚动）。 */
const cheerVisible = ref(false);
let cheerTimer: ReturnType<typeof setTimeout> | null = null;
watch(
  () => store.cheerSeq,
  (seq) => {
    if (seq === 0) return;
    cheerVisible.value = true;
    if (cheerTimer !== null) clearTimeout(cheerTimer);
    // 练习进度的一句话比较长，多留一会儿。
    cheerTimer = setTimeout(() => {
      cheerVisible.value = false;
    }, store.cheerText.length > 14 ? 4200 : 2400);
  },
);
onBeforeUnmount(() => {
  if (cheerTimer !== null) clearTimeout(cheerTimer);
});

/** routine 只读块渲染（AiMarkdown 同管线：KaTeX 数学式/化学式正确显示）。 */
function routineHtml(md: string): string {
  return renderMarkdown(md);
}

async function onSubmitStep(ordinal: number, trace?: StepTrace): Promise<void> {
  if (trace) await store.submitStep(ordinal, trace);
  else await store.submitStep(ordinal);
}

/** v4.5.0 整页手写的弹层。 */
const pageOpen = ref(false);

/**
 * v4.6.0 作答方式：默认「骨架作答」——学生用自己的方法写，写下的就是关键步，AI 补间隙；
 * 「专项训练」是原来的 AI 挖空、学生填关键步。接着做一道已经按挖空写过的题时，默认回到专项训练。
 */
type AnswerMode = "skeleton" | "drill";
const MODE_KEY = "kbsite.solve.answerMode";
// v4.9.0：大题只保留骨架作答，开关见 constants/solveModes.ts。
const answerMode = ref<AnswerMode>("skeleton");

/** 学生上次选的作答方式（没选过就是骨架作答）。 */
function preferredMode(): AnswerMode {
  if (SKELETON_ONLY) return "skeleton";
  try {
    return globalThis.localStorage?.getItem(MODE_KEY) === "drill" ? "drill" : "skeleton";
  } catch {
    return "skeleton";
  }
}

function chooseMode(mode: AnswerMode): void {
  answerMode.value = mode;
  try {
    globalThis.localStorage?.setItem(MODE_KEY, mode);
  } catch {
    /* 隐私模式写不进去也不要紧 */
  }
}

/** 「怎么玩」第一次做题时展开，之后默认收起成一行，想看再点开。 */
const HOWTO_KEY = "kbsite.solve.howtoSeen";
const howtoOpen = ref(true);

function takeHowtoSeen(): boolean {
  try {
    const seen = globalThis.localStorage?.getItem(HOWTO_KEY) === "1";
    globalThis.localStorage?.setItem(HOWTO_KEY, "1");
    return seen;
  } catch {
    return false;
  }
}

watch(
  () => store.attemptId,
  (id) => {
    if (id) howtoOpen.value = !takeHowtoSeen();
    const list = store.solvingProblem ? store.solvingSteps : store.steps;
    answerMode.value =
      !SKELETON_ONLY && list.some((s) => s.verdict !== null || s.revealed) ? "drill" : preferredMode();
    // 手写识别带上这道题：每道题前几次识别含在题价里。
    setInkAttempt(id ?? null);
  },
  { immediate: true },
);
onBeforeUnmount(() => setInkAttempt(null));

function onSkeletonFinished(result: SkeletonFinishResult): void {
  store.applySkeletonFinish(result.complete);
}

/** 交卷后「再来一道」：回到题目页并直接打开选书出题。这道题已经交了，不用再确认离开。 */
function onSkeletonNext(): void {
  store.leaveProblem();
  onGenerate();
}

/** v4.6.0 考试季通行证。 */
const passConfirmOpen = ref(false);
/**
 * 通行证按「做满多少道就回本」来说，不先甩一个大数字：期末冲刺的学生一眼知道值不值。
 * 价格、余额在「了解」里写清楚再买。
 */
const passBreakEven = computed(() => {
  const b = store.billing;
  const per = b?.prices.practice ?? 0;
  if (!b || per <= 0 || b.pass_offer.days <= 0) return null;
  const count = Math.ceil(b.pass_offer.price / per);
  return { count, perDay: Math.max(1, Math.ceil(count / b.pass_offer.days)) };
});
const passOfferText = computed(() => {
  const b = store.billing;
  if (!b || b.trial || !b.pass_offer.enabled) return "";
  const head = `期末冲刺用考试季通行证：${b.pass_offer.days} 天每天最多 ${b.pass_offer.daily_cap} 道不扣费`;
  return passBreakEven.value ? `${head}，平均每天做 ${passBreakEven.value.perDay} 道以上就比单买划算` : head;
});
const passShortfall = computed(() => {
  const b = store.billing;
  if (!b) return 0;
  return Math.max(0, b.pass_offer.price - b.balance);
});

function goTopUp(): void {
  passConfirmOpen.value = false;
  void router.push({ name: "subscription" });
}
const passUntil = computed(() => {
  const iso = store.billing?.pass?.expires_at;
  if (!iso) return "";
  const d = new Date(iso);
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日`;
});

async function onBuyPass(): Promise<void> {
  if (await store.buyPass()) passConfirmOpen.value = false;
}

/** v4.5.0：轮到的那一步（第一个还没写对 / 跳过的），「动笔前想了多久」从这时算起。 */
const currentOrdinal = computed(() => {
  const list = store.solvingProblem ? store.solvingSteps : store.steps;
  return list.find((s) => s.verdict !== "correct" && s.verdict !== "skipped" && !s.revealed)?.ordinal ?? null;
});

async function onComplete(): Promise<void> {
  await store.completeAttempt();
}

/** 退出作答确认：先弹确认，确认才真正离开（进度已提交部分由后端保留）。 */
const leaveConfirmOpen = ref(false);

function onLeave(): void {
  leaveConfirmOpen.value = true;
}

function onLeaveCancel(): void {
  leaveConfirmOpen.value = false;
}

function onLeaveConfirm(): void {
  leaveConfirmOpen.value = false;
  store.leaveProblem();
}

/** V2.0.5 跳过本步：先弹二次确认，确认才调 store.skipStep（不扣分不产错题）。 */
const skipConfirmOrdinal = ref<number | null>(null);

function onSkipAsk(ordinal: number): void {
  skipConfirmOrdinal.value = ordinal;
}

function onSkipCancel(): void {
  skipConfirmOrdinal.value = null;
}

async function onSkipConfirm(): Promise<void> {
  const ordinal = skipConfirmOrdinal.value;
  skipConfirmOrdinal.value = null;
  if (ordinal !== null) await store.skipStep(ordinal);
}

/** V2.2.0（需求④）从头重做：先弹二次确认，确认才调 store.restartAttempt。
 *  已写步骤/提示/补写全部清空（学习台账与改错队列保留），不可撤销。 */
const restartConfirmOpen = ref(false);

function onRestartAsk(): void {
  restartConfirmOpen.value = true;
}

function onRestartCancel(): void {
  restartConfirmOpen.value = false;
}

async function onRestartConfirm(): Promise<void> {
  restartConfirmOpen.value = false;
  await store.restartAttempt();
}

/** V2.2.1（需求⑤）参考栏；v4.9.0 起默认折叠。折叠时参考 step_md
 *  完全不进 DOM（V-F3 不预渲染），学生手动折叠才退出渲染。 */
const refsOpen = ref(false);

function onRefsToggle(event: Event): void {
  refsOpen.value = (event.target as HTMLDetailsElement).open;
}

/** V2.0.5 提示气泡落地后自动下滚：滚到气泡下缘可见，保证看全提示。 */
const panelScrollRef = ref<HTMLElement | null>(null);
const lastHintSig = new Map<number, string>();
watch(
  () => store.hints,
  (hints) => {
    const entries = Object.entries(hints);
    if (entries.length === 0) {
      lastHintSig.clear();
      return;
    }
    let target: number | null = null;
    for (const [key, h] of entries) {
      const ordinal = Number(key);
      const sig = `${h.level}:${h.hint_md}`;
      if (h.hint_md && lastHintSig.get(ordinal) !== sig) {
        lastHintSig.set(ordinal, sig);
        target = ordinal;
      }
    }
    if (target === null) return;
    const ordinal = target;
    void nextTick(() => {
      const el = panelScrollRef.value?.querySelector(`[data-test="solve-hint-md-${ordinal}"]`);
      if (el && typeof (el as HTMLElement).scrollIntoView === "function") {
        (el as HTMLElement).scrollIntoView({ block: "end", behavior: "smooth" });
      }
    });
  },
  { deep: true },
);

/** 反馈气泡正文：correct 用鼓励语；wrong 优先后端 feedback_md，缺省用
 *  第一层 hint 兜底（submitStep 已自动请求）；uncertain 给申诉引导。 */
function bubbleBody(ordinal: number): string {
  const step = solvingStep(ordinal) ?? store.steps.find((s) => s.ordinal === ordinal) ?? null;
  if (!step?.verdict) return "";
  if (step.verdict === "correct") {
    const cheer = step.cheer || store.cheerText || "写对了，漂亮！继续保持这个节奏。";
    return step.traceNote ? `${cheer}\n\n${step.traceNote}` : cheer;
  }
  if (step.verdict === "uncertain") {
    return "这一步暂时判不了，记为「待确认」，不扣分。觉得写法等价可以点「申诉复核」。";
  }
  if (step.verdict === "skipped") {
    return "这一步已跳过：不扣分、不进改错队列。AI 已补写中间过程，回看一遍理解思路即可。";
  }
  const hint = store.hints[ordinal];
  if (step.feedbackMd) return step.feedbackMd;
  if (hint?.busy) return "正在生成指出与提示…";
  if (hint?.hint_md) return hint.hint_md;
  return "这一步还不对，看看提示再改一改；等价写法也算对。";
}

function goCorrect(): void {
  void router.push({ name: "correct" });
}

/** 申诉复核：把该步与参考答案再查一次（uncertain 的出口，不扣分）。 */
const appealing = ref<number | null>(null);
async function onAppeal(ordinal: number): Promise<void> {
  const step =
    store.solvingSteps.find((s) => s.ordinal === ordinal) ??
    store.steps.find((s) => s.ordinal === ordinal);
  if (!step) return;
  // 陪写题用 generate 投影里的同序参考步；列表题用公开参考步骤。
  // 参考文本只进 /solve/check 请求体，绝不渲染到 DOM（V-F3）。
  const refStep =
    store.solvingProblem?.steps.find((r) => r.ordinal === ordinal) ??
    store.currentProblem?.ref_steps.find((r) => r.ordinal === ordinal);
  if (!refStep) return;
  // V3.8.0：练习步的参考写法不下发，复核就是请服务端再判一次。
  if (!refStep.step_md) {
    await store.submitStep(ordinal);
    return;
  }
  appealing.value = ordinal;
  try {
    // 参考步骤 md 里的公式段交给后端同一套白名单解析；这里直接传 md，
    // 后端 step_latex_from_md 同口径抽取。
    const verdict = await store.appealCheck(step.latex, refStep.step_md);
    step.verdict = verdict;
  } finally {
    appealing.value = null;
  }
}

// ---- V2.1.1（契约14）：超时自愈的米色纸面 toast（顶滑入 ~2s 自动消） --------
const paperToastVisible = ref(false);
let paperToastTimer: ReturnType<typeof setTimeout> | null = null;
watch(
  () => store.paperToastSeq,
  (seq) => {
    if (seq === 0 || !store.paperToast) return;
    paperToastVisible.value = true;
    if (paperToastTimer !== null) clearTimeout(paperToastTimer);
    paperToastTimer = setTimeout(() => {
      paperToastVisible.value = false;
    }, 2000);
  },
);
onBeforeUnmount(() => {
  if (paperToastTimer !== null) clearTimeout(paperToastTimer);
});

onMounted(async () => {
  void store.loadQuota();
  if (reader.spaces.length === 0) {
    await reader.loadSpaces();
  }
  // V2.1.1（契约1）：未选书时默认展示「最近新出 / 最近做过」两区。
  void store.loadRecent();
  // 首页「继续这道题」带 problem/space 参数直达续答。
  const qSpace = route.query.space;
  const qProblem = route.query.problem;
  if (typeof qSpace === "string" && qSpace && typeof qProblem === "string" && qProblem) {
    slug.value = qSpace;
    await store.loadProblems(qSpace);
    await store.startProblem(qProblem);
  }
  // V2.0.4：默认不选书、不自动加载书目列表；出题走选书弹窗，浏览列表手动选书。
});
</script>

<template>
  <section class="solve" aria-label="刷题 · 大题陪写">
    <div class="solve__inner">
      <header class="solve__head">
        <h1 class="solve__title">刷题</h1>
        <NSelect
          class="solve__space"
          :value="slug"
          :options="spaceOptions"
          placeholder="选择一本书"
          @update:value="onSpaceChange"
        />
      </header>

      <SolveModeTabs />

      <p class="solve__intro" data-test="solve-intro">
        <template v-if="answerMode === 'skeleton'">
          <strong>用你自己的方法写</strong>，跳过的过程 AI 补；写错先给提示，让你自己改对。
        </template>
        <template v-else>
          <strong>你只写关键步骤</strong>，常规计算由 AI 补写。
        </template>
      </p>

      <!-- 陪写入口：AI 生成一道知识应用大题（独立于下方互斥链，列表照常显示） -->
      <div
        v-if="!store.attemptId && !store.featureDisabled && !store.problemsError && !store.problemsLoading"
        class="solve__generate-bar"
      >
        <NButton
          type="primary"
          :loading="store.solvingGenerating"
          :disabled="store.solvingGenerating"
          data-test="solve-generate"
          @click="onGenerate"
        >
          {{ store.solvingGenerating ? "AI 出题中…" : "生成一道大题" }}
        </NButton>
        <span
          v-if="solvePriceText"
          class="solve__generate-price"
          data-test="solve-generate-price"
        >
          {{ solvePriceText }}
        </span>
        <span class="solve__generate-hint">
          点击后在弹窗里选一本书，AI 结合该书知识出题。
        </span>
        <!-- v4.6.0 考试季通行证：期末前高频刷题，买一张就不用每道题想钱。 -->
        <span
          v-if="passOfferText"
          class="solve__pass"
          data-test="solve-pass"
        >
          <template v-if="store.billing?.pass">
            通行证到 {{ passUntil }} · 每天 {{ store.billing.pass.daily_cap }} 道
          </template>
          <template v-else>
            {{ passOfferText }}
            <button type="button" class="solve__pass-buy" data-test="solve-pass-buy" @click="passConfirmOpen = true">
              了解
            </button>
          </template>
        </span>
        <!-- V2.1.1（契约14）：超时自愈文案走米色 paper toast，不再用红错误条。 -->
        <p
          v-if="store.solvingGenerateError && store.solvingGenerateError !== store.paperToast"
          class="solve__error"
          role="alert"
        >
          {{ store.solvingGenerateError }}
        </p>
      </div>

      <!-- 功能未开放 / 加载失败 -->
      <EmptyState
        v-if="store.featureDisabled"
        variant="no-access"
        title="功能未开放"
        description="大题刷题暂未开放，请联系站主开启。"
      />
      <EmptyState
        v-else-if="store.problemsError"
        variant="error"
        title="加载失败"
        :description="store.problemsError"
      />

      <NSpin v-else-if="store.problemsLoading" class="solve__spin" />

      <!-- 题列表（列表题保留全步骤作答通路；AI 题自动 published 出现在这里） -->
      <template v-else-if="!store.attemptId">
        <!-- v4.5.0：掌握度（对错 + 提示 + 书写时的停顿与擦改）。没有数据时不显示。 -->
        <MasteryCard :space="slug" />
        <!-- V2.1.1（契约1）：未选书默认展示「最近新出 / 最近做过」，点题进入。 -->
        <template v-if="!slug">
          <p class="solve__recent-guide">
            先选一本书，或直接出题；也可以从下面的最近动态接着练。
          </p>
          <p class="solve__recent-window" data-test="solve-recent-window">
            「最近 48 小时新出」只显示最近 48 小时内新发布的题目；更早的题目可在选书后查看。
          </p>
          <NSpin v-if="store.recentLoading" class="solve__spin" />
          <template v-else>
            <section
              v-if="store.recentProblems.length"
              class="solve__recent"
              aria-label="最近 48 小时新出"
              data-test="solve-recent-problems"
            >
              <h2 class="solve__recent-title">最近 48 小时新出</h2>
              <ul class="solve__recent-list">
                <li v-for="problem in store.recentProblems" :key="problem.id">
                  <button
                    type="button"
                    class="solve__recent-item"
                    :data-test="`solve-recent-problem-${problem.id}`"
                    :disabled="store.starting"
                    @click="onStartRecent(problem)"
                  >
                    <span class="solve__recent-name">{{ problem.title }}</span>
                    <span class="solve__recent-meta">{{ problem.space_name ?? "" }}</span>
                  </button>
                </li>
              </ul>
            </section>
            <p
              v-else-if="!store.recentError"
              class="solve__recent-empty"
              data-test="solve-recent-problems-empty"
            >
              最近 48 小时暂无新发布的题目
            </p>
            <section
              v-if="store.recentAttempts.length"
              class="solve__recent"
              aria-label="最近做过"
              data-test="solve-recent-attempts"
            >
              <h2 class="solve__recent-title">最近做过</h2>
              <ul class="solve__recent-list">
                <li v-for="attempt in store.recentAttempts" :key="attempt.attempt_id">
                  <button
                    type="button"
                    class="solve__recent-item"
                    :data-test="`solve-recent-attempt-${attempt.attempt_id}`"
                    :disabled="store.starting"
                    @click="onResumeRecent(attempt)"
                  >
                    <span class="solve__recent-name">{{ attempt.title }}</span>
                    <span class="solve__recent-meta">
                      {{ attempt.space_name }} ·
                      {{ ATTEMPT_STATUS_LABEL[attempt.status] ?? attempt.status }} ·
                      已写 {{ attempt.steps_done }} 步
                    </span>
                  </button>
                </li>
              </ul>
            </section>
            <EmptyState
              v-if="!store.recentProblems.length && !store.recentAttempts.length"
              variant="empty"
              title="先选一本书，或直接出题"
              description="在上方选择一本书可浏览已有题目；点「生成一道大题」，在弹窗里选书后即刻开答。"
            />
          </template>
        </template>
        <EmptyState
          v-else-if="store.problems.length === 0"
          variant="empty"
          title="本书暂无可刷的题目"
          description="题目由系统从本书练习页自动命制，上传自定义题库的功能后续开放。"
        />
        <ul v-else class="solve__list" data-test="solve-problem-list">
          <li v-for="problem in store.problems" :key="problem.id" class="solve__problem">
            <div class="solve__problem-head">
              <span class="solve__problem-ordinal">第 {{ problem.ordinal }} 题</span>
              <h2 class="solve__problem-title">{{ problem.title }}</h2>
              <NButton
                size="small"
                type="primary"
                :disabled="store.starting"
                :data-test="`solve-start-${problem.id}`"
                @click="onStart(problem.id)"
              >
                开始作答
              </NButton>
            </div>
            <div class="solve__statement" v-html="statementHtml(problem.statement_md)" />
          </li>
        </ul>
      </template>

      <p v-if="isCompact" class="solve__compact-note">
        平板模式：编辑器单列排布，符号面板按钮已加大触控区。
      </p>
    </div>

    <!-- 全屏答题面板：米色点状纸背景（双主题 tokens），内容区独立滚动。 -->
    <Transition name="solve-panel">
      <div
        v-if="store.attemptId"
        class="solve-panel"
        :data-solve-theme="panelTheme"
        role="dialog"
        aria-modal="true"
        aria-label="作答面板"
        data-test="solve-panel"
      >
        <div ref="panelScrollRef" class="solve-panel__scroll" data-test="solve-panel-scroll">
          <div class="solve-panel__content">
            <div class="solve-panel__top">
              <button
                type="button"
                class="solve-panel__back"
                aria-label="返回题列表"
                data-test="solve-leave"
                @click="onLeave"
              >
                <svg viewBox="0 0 24 24" width="20" height="20" fill="none" aria-hidden="true">
                  <path d="M15 5l-7 7 7 7" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </button>
              <span class="solve-panel__top-label">作答中 · 进度自动保留已提交部分</span>
              <!-- V2.2.0（需求④）：从头重做（二次确认；台账与改错队列保留）。 -->
              <button
                type="button"
                class="solve-panel__restart"
                title="清空写过的每一行、判定、提示与 AI 补的过程，从空白重新写"
                data-test="solve-restart"
                @click="onRestartAsk"
              >
                从头重做
              </button>
              <!-- V2.1.3（需求二）：右上角深浅色切换（只改本面板，不动全局）。 -->
              <button
                type="button"
                class="solve-panel__theme"
                :aria-label="panelTheme === 'dark' ? '切换为浅色' : '切换为深色'"
                :title="panelLocalTheme === null ? '当前跟随全局主题，点击锁定相反色' : '点击切换深浅色'"
                data-test="solve-panel-theme"
                @click="togglePanelTheme"
              >
                <svg v-if="panelTheme === 'dark'" viewBox="0 0 24 24" width="18" height="18" fill="none" aria-hidden="true">
                  <circle cx="12" cy="12" r="4.2" stroke="currentColor" stroke-width="1.8" />
                  <path d="M12 2.5v2.4M12 19.1v2.4M2.5 12h2.4M19.1 12h2.4M5 5l1.7 1.7M17.3 17.3L19 19M19 5l-1.7 1.7M6.7 17.3L5 19" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
                </svg>
                <svg v-else viewBox="0 0 24 24" width="18" height="18" fill="none" aria-hidden="true">
                  <path d="M20 13.2A8.1 8.1 0 0 1 10.8 4a8.1 8.1 0 1 0 9.2 9.2Z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" />
                </svg>
              </button>
            </div>

      <!-- 陪写做题区（generate 进入） -->
      <template v-if="store.solvingProblem">
        <h2 class="solve__attempt-title">{{ store.solvingProblem.title }}</h2>

        <!-- 模式说明卡：进入做题界面先讲清玩法 -->
        <div class="solve__mode-card" :class="{ 'solve__mode-card--closed': !howtoOpen }" data-test="solve-mode-card">
          <div class="solve__mode-card-head">
            <h3 class="solve__mode-card-title">大题陪写怎么玩</h3>
            <button
              type="button"
              class="solve__mode-card-toggle"
              :aria-expanded="howtoOpen"
              data-test="solve-mode-card-toggle"
              @click="howtoOpen = !howtoOpen"
            >
              {{ howtoOpen ? "收起" : "展开" }}
            </button>
          </div>
          <ul v-if="answerMode === 'skeleton'" v-show="howtoOpen" class="solve__mode-card-list" data-test="skeleton-howto">
            <li><strong>用你自己的方法写</strong>，想跳步就跳：你写下的就是关键步，跳过的部分 AI 可以替你补。</li>
            <li>每写一行，行首亮一个点：<strong>绿</strong>是成立，<strong>红</strong>是推不出来，<strong>黄</strong>是没看明白（不算错，会告诉你怎么写清楚）；写一句打算或问一句「求导吗？」是<strong>思路</strong>，不判对错，AI 会回你。</li>
            <li>红点先给提示让你自己改；实在不会再看示范。觉得判错了，点「我觉得我是对的」，复核改判就退这道题的钱。</li>
            <li>打开<strong>「考场标准」</strong>：按期末阅卷标准，标出哪些省掉的过程考试必须写、不写约扣几分。</li>
            <li v-if="inkNote" data-test="ink-note">{{ inkNote }}</li>
          </ul>
          <ul v-else v-show="howtoOpen" class="solve__mode-card-list">
            <li>你只写 <strong>{{ store.keyOrdinals.length }} 个关键步骤</strong>，<strong>每个关键步骤只写一个式子或一句话</strong>；其余常规变形由 AI 补写。</li>
            <li v-if="hasPractice" data-test="earn-note"><strong>会了才省：</strong>标着「自己写」的常规步，同一类独立做对几次之后，AI 才替你写。卡住可以看提示，但看过提示的那次不计数。</li>
            <li>一个框，三种写法：直接写式子；用中文说式子；<strong>说这一步做什么</strong>（如「两边对 x 求导」），再点「写成式子」。不会写也可以只写思路，提交本步时 AI 会理解并判定。</li>
            <li>写错会指出问题，等价写法也算对；卡住就点「提示」，一次比一次直白。</li>
            <li v-if="inkNote" data-test="ink-note">{{ inkNote }}</li>
          </ul>
        </div>

        <!-- 题面：AiMarkdown 渲染（KaTeX 本地） -->
        <AiMarkdown
          class="solve__statement"
          :text="store.solvingProblem.statement_md"
          data-test="solve-statement"
        />

        <!-- v4.6.0 作答方式：骨架作答（默认）/ 专项训练（原来的挖空陪写）。 -->
        <div v-if="store.attemptId && !SKELETON_ONLY" class="solve__answer-mode" role="radiogroup" aria-label="作答方式" data-test="answer-mode">
          <button
            type="button"
            role="radio"
            class="solve__answer-mode-btn"
            :class="{ 'solve__answer-mode-btn--on': answerMode === 'skeleton' }"
            :aria-checked="answerMode === 'skeleton'"
            data-test="answer-mode-skeleton"
            @click="chooseMode('skeleton')"
          >
            骨架作答<span class="solve__answer-mode-sub">你写骨架，AI 补间隙</span>
          </button>
          <button
            type="button"
            role="radio"
            class="solve__answer-mode-btn"
            :class="{ 'solve__answer-mode-btn--on': answerMode === 'drill' }"
            :aria-checked="answerMode === 'drill'"
            data-test="answer-mode-drill"
            @click="chooseMode('drill')"
          >
            专项训练<span class="solve__answer-mode-sub">AI 挖空，只填关键步</span>
          </button>
        </div>
        <SkeletonSheet
          v-if="store.attemptId && answerMode === 'skeleton'"
          :key="`${store.attemptId}:${store.restartSeq}`"
          :attempt-id="store.attemptId"
          @finished="onSkeletonFinished"
          @next="onSkeletonNext"
          @correct="goCorrect"
        />
        <template v-if="answerMode === 'drill'">
        <!-- 开头引导只给到第一个关键步之前，放在题干之后。 -->
        <div
          v-if="store.attemptId && store.openingMd"
          class="solve__opening"
          data-test="solve-opening"
        >
          <span class="solve__opening-badge">开头引导</span>
          <AiMarkdown :text="store.openingMd" />
        </div>

        <!-- v4.5.0 整页手写：平板上像在纸上一样写完整道题，一次批改。 -->
        <div v-if="store.attemptId && !store.summary" class="solve__page-cta" data-test="solve-page-cta">
          <span>想像在纸上一样从头写到尾？</span>
          <NButton size="small" secondary type="primary" data-test="solve-page-open" @click="pageOpen = true">
            整页手写，一次批改
          </NButton>
        </div>

        <p v-if="store.attemptError" class="solve__error" role="alert">
          {{ store.attemptError }}
        </p>

        <!-- 做题时间线：key 槽 + reveal 补写的只读 routine 块 -->
        <ol class="solve__steps solve__steps--scroll solve__steps--rail" data-test="solve-steps">
          <template v-for="row in timeline" :key="`${row.type}-${row.ordinal}`">
            <!-- V2.1.3（需求一）：独立只读流式补写面板（随输出延伸，不动学生输入） -->
            <li v-if="row.type === 'continue' && continueFor(row.ordinal)" class="solve__continue-row">
              <AiContinuePanel
                :text="continueFor(row.ordinal)!.text"
                :streaming="continueFor(row.ordinal)!.streaming"
                :error="continueFor(row.ordinal)!.error"
                @close="store.dismissContinue()"
                @retry="onRevealTo(row.ordinal)"
              />
            </li>
            <li
              v-else-if="row.type === 'routine'"
              class="solve__routine"
              :class="{ 'solve__routine--anchor': row.kind === 'key' }"
              :data-test="`solve-routine-${row.ordinal}`"
            >
              <span
                v-if="row.kind === 'key'"
                class="solve__routine-badge solve__routine-badge--anchor"
                :data-test="`solve-anchor-${row.ordinal}`"
              >
                {{ keyIndex(row.ordinal) ? `AI 完整解答 · 关键步 ${keyIndex(row.ordinal)}` : `示范 · 步骤 ${row.ordinal}` }}
              </span>
              <span v-else class="solve__routine-badge">AI 补写 · 步骤 {{ row.ordinal }}</span>
              <div class="solve__routine-body" v-html="routineHtml(row.step_md)" />
            </li>
            <li
              v-else-if="solvingStep(row.ordinal)"
              class="solve__step"
              :class="{
                'solve__step--active': store.activeKeyStep?.ordinal === row.ordinal,
                'solve__step--won': solvingStep(row.ordinal)?.verdict === 'correct',
              }"
            >
              <div class="solve__step-head">
                <span class="solve__step-ordinal">
                  <span class="solve__rail-dot" aria-hidden="true" />
                  <template v-if="keyIndex(row.ordinal)">
                    关键步 {{ keyIndex(row.ordinal) }}/{{ store.keyOrdinals.length }}
                    <span class="solve__step-sub">（步骤 {{ row.ordinal }}）</span>
                  </template>
                  <template v-else>步骤 {{ row.ordinal }}</template>
                  <span v-if="practiceFor(row.ordinal)" class="solve__practice" :data-test="`solve-practice-${row.ordinal}`">
                    自己写 · {{ practiceFor(row.ordinal)!.label }} {{ practiceFor(row.ordinal)!.done }}/{{ practiceFor(row.ordinal)!.need }}
                  </span>
                </span>
                <span
                  v-if="solvingStep(row.ordinal)?.verdict"
                  class="solve__verdict"
                  :class="verdictClass(solvingStep(row.ordinal)?.verdict ?? null)"
                  :data-test="`solve-verdict-${row.ordinal}`"
                >
                  <DrawnCheck v-if="solvingStep(row.ordinal)?.verdict === 'correct'" :size="18" :rays="false" />
                  {{ VERDICT_LABEL[solvingStep(row.ordinal)!.verdict!] }}
                </span>
                <button
                  v-if="!stepLocked(row.ordinal)"
                  type="button"
                  class="solve__skip-btn"
                  :disabled="solvingStep(row.ordinal)?.busy"
                  :data-test="`solve-skip-${row.ordinal}`"
                  @click="onSkipAsk(row.ordinal)"
                >
                  跳过本步
                </button>
              </div>

              <p v-if="store.hints[row.ordinal]?.error" class="solve__hint-error" role="alert">
                {{ store.hints[row.ordinal]?.error }}
              </p>

              <StepComposer
                :model-value="solvingStep(row.ordinal)?.latex ?? ''"
                :line-verdicts="solvingStep(row.ordinal)?.partVerdicts"
                :attempt-id="store.attemptId"
                :ordinal="row.ordinal"
                :lines="moveLines(row.ordinal)"
                :busy="solvingStep(row.ordinal)?.busy"
                :settled="stepLocked(row.ordinal)"
                submit-label="提交"
                :hint-label="hintOrbLabel(row.ordinal)"
                :hint-busy="store.hints[row.ordinal]?.busy"
                :hint-maxed="hintMaxed(row.ordinal)"
                :active="currentOrdinal === row.ordinal"
                @update:model-value="store.setStepLatex(row.ordinal, $event)"
                @submit="onSubmitStep(row.ordinal, $event)"
                @hint="onHint(row.ordinal)"
              />

              <!-- V2.2.1（需求④）：复杂步输入提示气泡——只写公式名/思路，AI 代写。 -->
              <div
                v-if="
                  solvingStep(row.ordinal)?.complex &&
                  solvingStep(row.ordinal)?.verdict !== 'correct' &&
                  solvingStep(row.ordinal)?.verdict !== 'skipped'
                "
                class="solve__bubble solve__bubble--complex"
                :data-test="`solve-complex-${row.ordinal}`"
              >
                <p class="solve__complex-text">
                  这一步输入有些复杂，你只需要写出所用的公式名称或思路方向，我可以帮你完成。
                </p>
                <button
                  type="button"
                  class="solve__complex-assist"
                  :disabled="solvingStep(row.ordinal)?.assisting || solvingStep(row.ordinal)?.busy"
                  :data-test="`solve-complex-assist-${row.ordinal}`"
                  @click="onComplexAssist(row.ordinal)"
                >
                  {{ solvingStep(row.ordinal)?.assisting ? "代写中…" : "AI 帮我写" }}
                </button>
              </div>

              <!-- 提示气泡：level 递增展示，越来越直白（布局内占位，不遮挡输入） -->
              <div
                v-if="store.hints[row.ordinal]?.hint_md"
                class="solve__bubble solve__bubble--hint"
                :data-test="`solve-hint-md-${row.ordinal}`"
              >
                <span class="solve__bubble-tag">
                  提示 {{ store.hints[row.ordinal]?.level }}/{{ store.hints[row.ordinal]?.max_level }}
                </span>
                <AiMarkdown :text="store.hints[row.ordinal]?.hint_md ?? ''" />
              </div>

              <!-- 反馈气泡：判定后就地占位渲染；wrong 展示后端 feedback_md 或兜底提示 -->
              <div
                v-if="solvingStep(row.ordinal)?.verdict"
                class="solve__bubble"
                :class="`solve__bubble--${solvingStep(row.ordinal)!.verdict}`"
                :data-test="`solve-feedback-${row.ordinal}`"
              >
                <span class="solve__bubble-tag">
                  {{
                    solvingStep(row.ordinal)?.verdict === "correct"
                      ? "写对了"
                      : solvingStep(row.ordinal)?.verdict === "uncertain"
                        ? "待确认 · 不扣分"
                        : solvingStep(row.ordinal)?.verdict === "skipped"
                          ? "已跳过 · 不扣分"
                          : "再想想"
                  }}
                </span>
                <AiMarkdown :text="bubbleBody(row.ordinal)" />
                <NButton
                  v-if="solvingStep(row.ordinal)?.verdict === 'uncertain'"
                  size="small"
                  secondary
                  class="solve__appeal-btn"
                  :disabled="appealing === row.ordinal"
                  :data-test="`solve-appeal-${row.ordinal}`"
                  @click="onAppeal(row.ordinal)"
                >
                  {{ appealing === row.ordinal ? "复核中…" : "申诉复核" }}
                </NButton>
              </div>

              <div v-if="showReveal(row.ordinal)" class="solve__step-actions">
                <NButton
                  size="small"
                  secondary
                  class="solve__reveal-btn"
                  :class="{ 'solve__reveal-btn--glow': revealEligible(row.ordinal) && !revealDisabled(row.ordinal) }"
                  :disabled="revealDisabled(row.ordinal)"
                  :data-test="`solve-reveal-${row.ordinal}`"
                  @click="onRevealTo(row.ordinal)"
                >
                  {{
                    continueFor(row.ordinal)?.streaming
                      ? "AI 补写中…"
                      : continueFor(row.ordinal)
                        ? "重新补写"
                        : "AI 补写到下一步"
                  }}
                </NButton>
              </div>
            </li>
          </template>
        </ol>

        <div class="solve__footer">
          <NButton
            size="small"
            type="primary"
            :disabled="store.completing || !!store.summary || !!store.activeKeyStep"
            data-test="solve-complete"
            @click="onComplete"
          >
            {{ store.completing ? "收尾中…" : store.activeKeyStep ? (store.activeKeyStep.practice ? "先写完标着「自己写」的步骤" : "先完成全部关键步") : "完成本题" }}
          </NButton>
        </div>

        <!-- 收尾汇总：uncertain/skipped 单列，绝不并入错误数 -->
        <div v-if="store.summary" class="solve__summary" data-test="solve-summary">
          <SealStamp class="solve__seal" :text="flawless ? '全对' : '完成'" />
          <PaperConfetti v-if="flawless" />
          <h3 class="solve__summary-title">本题完成</h3>
          <p class="solve__summary-line">
            共 {{ store.summary.steps_total }} 步：
            <span class="solve__verdict solve__verdict--correct">
              正确 {{ store.summary.correct }}
            </span>
            <span class="solve__verdict solve__verdict--incorrect">
              错误 {{ store.summary.incorrect }}
            </span>
            <span class="solve__verdict solve__verdict--uncertain">
              待确认 {{ store.summary.uncertain }}
            </span>
            <span v-if="store.summary.skipped" class="solve__verdict solve__verdict--skipped">
              跳过 {{ store.summary.skipped }}
            </span>
          </p>
          <p v-if="store.summary.incorrect > 0" class="solve__summary-note">
            错误步骤已进入改错队列。
            <button type="button" class="solve__link" @click="goCorrect">去改错题</button>
          </p>
          <p v-else class="solve__summary-note">没有需要订正的步骤，继续保持。</p>
        </div>

        <!-- V2.2.1（需求⑤）：陪写参考步骤栏——统一默认展开；手动折叠时
             不渲染任何参考文本（V-F3 不预渲染）。 -->
        <details class="solve__refs" data-test="solve-refs" :open="refsOpen" @toggle="onRefsToggle">
          <summary class="solve__refs-summary">
            查看参考步骤（{{ store.solvingProblem.steps?.length ?? 0 }} 步）
          </summary>
          <ol v-if="refsOpen" class="solve__refs-list">
            <li
              v-for="refStep in store.solvingProblem.steps ?? []"
              :key="refStep.ordinal"
              class="solve__ref-step"
            >
              <span class="solve__step-ordinal">步骤 {{ refStep.ordinal }}</span>
              <p v-if="refStep.practice" class="solve__ref-hidden">这一步先自己写，写对后这里会显示参考写法。</p>
              <div v-else v-html="refStepHtml(refStep.step_md)" />
            </li>
          </ol>
        </details>
        </template>
      </template>

      <!-- 列表题作答区（全步骤） -->
      <template v-else>
        <h2 class="solve__attempt-title">
          {{ store.currentProblem?.title ?? "作答" }}
        </h2>

        <div
          v-if="store.currentProblem"
          class="solve__statement"
          v-html="statementHtml(store.currentProblem.statement_md)"
        />

        <!-- v4.6.0 作答方式：骨架作答（默认）/ 专项训练（原来的挖空陪写）。 -->
        <div v-if="store.attemptId && !SKELETON_ONLY" class="solve__answer-mode" role="radiogroup" aria-label="作答方式" data-test="answer-mode-list">
          <button
            type="button"
            role="radio"
            class="solve__answer-mode-btn"
            :class="{ 'solve__answer-mode-btn--on': answerMode === 'skeleton' }"
            :aria-checked="answerMode === 'skeleton'"
            data-test="answer-mode-skeleton"
            @click="chooseMode('skeleton')"
          >
            骨架作答<span class="solve__answer-mode-sub">你写骨架，AI 补间隙</span>
          </button>
          <button
            type="button"
            role="radio"
            class="solve__answer-mode-btn"
            :class="{ 'solve__answer-mode-btn--on': answerMode === 'drill' }"
            :aria-checked="answerMode === 'drill'"
            data-test="answer-mode-drill"
            @click="chooseMode('drill')"
          >
            专项训练<span class="solve__answer-mode-sub">AI 挖空，只填关键步</span>
          </button>
        </div>
        <SkeletonSheet
          v-if="store.attemptId && answerMode === 'skeleton'"
          :key="`${store.attemptId}:${store.restartSeq}`"
          :attempt-id="store.attemptId"
          @finished="onSkeletonFinished"
          @next="onSkeletonNext"
          @correct="goCorrect"
        />
        <template v-if="answerMode === 'drill'">
        <div
          v-if="store.attemptId && store.openingMd"
          class="solve__opening"
          data-test="solve-opening"
        >
          <span class="solve__opening-badge">开头引导</span>
          <AiMarkdown :text="store.openingMd" />
        </div>

        <p v-if="store.attemptError" class="solve__error" role="alert">
          {{ store.attemptError }}
        </p>

        <ol class="solve__steps solve__steps--rail" data-test="solve-steps">
          <li v-for="step in store.steps" :key="step.ordinal" class="solve__step">
            <div class="solve__step-head">
              <span class="solve__step-ordinal">
                <span class="solve__rail-dot" aria-hidden="true" />
                步骤 {{ step.ordinal }}
                <span v-if="step.practice" class="solve__practice" :data-test="`solve-practice-${step.ordinal}`">
                  自己写 · {{ step.practice.label }} {{ step.practice.done }}/{{ step.practice.need }}
                </span>
              </span>
              <span
                v-if="step.revealed"
                class="solve__revealed-tag"
                :data-test="`solve-revealed-tag-${step.ordinal}`"
              >
                AI 已代写
              </span>
              <span
                v-if="step.verdict"
                class="solve__verdict"
                :class="verdictClass(step.verdict)"
                :data-test="`solve-verdict-${step.ordinal}`"
              >
                <DrawnCheck v-if="step.verdict === 'correct'" :size="18" :rays="false" />
                {{ VERDICT_LABEL[step.verdict] }}
              </span>
            </div>
            <p v-if="store.hints[step.ordinal]?.error" class="solve__hint-error" role="alert">
              {{ store.hints[step.ordinal]?.error }}
            </p>
            <StepComposer
              :model-value="step.latex"
              :line-verdicts="step.partVerdicts"
              :attempt-id="store.attemptId"
              :ordinal="step.ordinal"
              :lines="moveLines(step.ordinal)"
              :busy="step.busy"
              :settled="step.revealed || !!store.summary"
              submit-label="提交"
              :hint-label="hintOrbLabel(step.ordinal)"
              :hint-busy="store.hints[step.ordinal]?.busy"
              :hint-maxed="hintMaxed(step.ordinal)"
              :active="currentOrdinal === step.ordinal"
              @update:model-value="store.setStepLatex(step.ordinal, $event)"
              @submit="onSubmitStep(step.ordinal, $event)"
              @hint="onHint(step.ordinal)"
            />
            <!-- V2.2.1（需求④）：复杂步输入提示气泡（列表题同款）。 -->
            <div
              v-if="
                step.complex &&
                !step.revealed &&
                step.verdict !== 'correct' &&
                step.verdict !== 'skipped'
              "
              class="solve__bubble solve__bubble--complex"
              :data-test="`solve-complex-${step.ordinal}`"
            >
              <p class="solve__complex-text">
                这一步输入有些复杂，你只需要写出所用的公式名称或思路方向，我可以帮你完成。
              </p>
              <button
                type="button"
                class="solve__complex-assist"
                :disabled="step.assisting || step.busy"
                :data-test="`solve-complex-assist-${step.ordinal}`"
                @click="onComplexAssist(step.ordinal)"
              >
                {{ step.assisting ? "代写中…" : "AI 帮我写" }}
              </button>
            </div>
            <!-- 提示气泡：level 递增展示（revealed 代写步已填框，气泡给说明）。 -->
            <div
              v-if="store.hints[step.ordinal]?.hint_md"
              class="solve__bubble solve__bubble--hint"
              :data-test="`solve-hint-md-${step.ordinal}`"
            >
              <span class="solve__bubble-tag">
                提示 {{ store.hints[step.ordinal]?.level }}/{{ store.hints[step.ordinal]?.max_level }}
              </span>
              <AiMarkdown :text="store.hints[step.ordinal]?.hint_md ?? ''" />
            </div>
            <!-- V2.1.2：思路不再单独提交——公式框兼收中文思路，提交本步即判定。 -->
            <!-- 反馈气泡：判定后就地占位渲染（不遮挡输入块） -->
            <div
              v-if="step.verdict"
              class="solve__bubble"
              :class="`solve__bubble--${step.verdict}`"
              :data-test="`solve-feedback-${step.ordinal}`"
            >
              <span class="solve__bubble-tag">
                {{
                  step.verdict === "correct"
                    ? "写对了"
                    : step.verdict === "uncertain"
                      ? "待确认 · 不扣分"
                      : step.verdict === "skipped"
                        ? "已跳过 · 不扣分"
                        : "再想想"
                }}
              </span>
              <AiMarkdown :text="bubbleBody(step.ordinal)" />
              <NButton
                v-if="step.verdict === 'uncertain'"
                size="small"
                secondary
                class="solve__appeal-btn"
                :disabled="appealing === step.ordinal"
                :data-test="`solve-appeal-${step.ordinal}`"
                @click="onAppeal(step.ordinal)"
              >
                {{ appealing === step.ordinal ? "复核中…" : "申诉复核" }}
              </NButton>
            </div>
            <div v-if="!step.revealed && showReveal(step.ordinal)" class="solve__step-actions">
              <NButton
                size="small"
                secondary
                class="solve__reveal-btn"
                :class="{ 'solve__reveal-btn--glow': revealEligible(step.ordinal) && !revealDisabled(step.ordinal) }"
                :disabled="revealDisabled(step.ordinal)"
                :data-test="`solve-reveal-${step.ordinal}`"
                @click="onRevealTo(step.ordinal)"
              >
                {{
                  continueFor(step.ordinal)?.streaming
                    ? "AI 补写中…"
                    : continueFor(step.ordinal)
                      ? "重新补写"
                      : "AI 补写到下一步"
                }}
              </NButton>
            </div>
            <!-- V2.1.2 锚步完整解答面板：只读，随 AI 内容长度向下延伸。 -->
            <div
              v-if="anchorFor(step.ordinal)"
              class="solve__routine solve__routine--anchor"
              :data-test="`solve-routine-${step.ordinal}`"
            >
              <span
                class="solve__routine-badge solve__routine-badge--anchor"
                :data-test="`solve-anchor-${step.ordinal}`"
              >
                AI 完整解答 · 步骤 {{ step.ordinal }}
              </span>
              <div class="solve__routine-body" v-html="routineHtml(anchorFor(step.ordinal)!.step_md)" />
            </div>
            <!-- V2.1.3（需求一）：独立只读流式补写面板（不动学生输入框） -->
            <AiContinuePanel
              v-if="continueFor(step.ordinal)"
              :text="continueFor(step.ordinal)!.text"
              :streaming="continueFor(step.ordinal)!.streaming"
              :error="continueFor(step.ordinal)!.error"
              @close="store.dismissContinue()"
              @retry="onRevealTo(step.ordinal)"
            />
          </li>
        </ol>

        <div class="solve__footer">
          <NButton size="small" secondary :disabled="!!store.summary" @click="store.addStep()">
            追加一步
          </NButton>
          <NButton
            size="small"
            type="primary"
            :disabled="store.completing || !!store.summary"
            data-test="solve-complete"
            @click="onComplete"
          >
            {{ store.completing ? "收尾中…" : "完成本题" }}
          </NButton>
        </div>

        <!-- 收尾汇总：uncertain/skipped 单列，绝不并入错误数 -->
        <div v-if="store.summary" class="solve__summary" data-test="solve-summary">
          <SealStamp class="solve__seal" :text="flawless ? '全对' : '完成'" />
          <PaperConfetti v-if="flawless" />
          <h3 class="solve__summary-title">本题完成</h3>
          <p class="solve__summary-line">
            共 {{ store.summary.steps_total }} 步：
            <span class="solve__verdict solve__verdict--correct">
              正确 {{ store.summary.correct }}
            </span>
            <span class="solve__verdict solve__verdict--incorrect">
              错误 {{ store.summary.incorrect }}
            </span>
            <span class="solve__verdict solve__verdict--uncertain">
              待确认 {{ store.summary.uncertain }}
            </span>
            <span v-if="store.summary.skipped" class="solve__verdict solve__verdict--skipped">
              跳过 {{ store.summary.skipped }}
            </span>
          </p>
          <p v-if="store.summary.incorrect > 0" class="solve__summary-note">
            错误步骤已进入改错队列。
            <button type="button" class="solve__link" @click="goCorrect">去改错题</button>
          </p>
          <p v-else class="solve__summary-note">没有需要订正的步骤，继续保持。</p>
        </div>

        <!-- V2.2.1（需求⑤）：参考栏与陪写模式统一默认展开；手动折叠时
             参考文本退出 DOM（V-F3 不预渲染）。 -->
        <details
          v-if="store.currentProblem"
          class="solve__refs"
          data-test="solve-refs"
          :open="refsOpen"
          @toggle="onRefsToggle"
        >
          <summary class="solve__refs-summary">
            查看参考步骤（{{ store.currentProblem.ref_steps.length }} 步）
          </summary>
          <ol v-if="refsOpen" class="solve__refs-list">
            <li
              v-for="refStep in store.currentProblem.ref_steps"
              :key="refStep.ordinal"
              class="solve__ref-step"
            >
              <span class="solve__step-ordinal">步骤 {{ refStep.ordinal }}</span>
              <p v-if="refStep.practice" class="solve__ref-hidden">这一步先自己写，写对后这里会显示参考写法。</p>
              <div v-else v-html="refStepHtml(refStep.step_md)" />
            </li>
          </ol>
        </details>
        </template>
      </template>
          </div>
        </div>
      </div>
    </Transition>

    <!-- 退出作答确认：取消不离开；确认才 leaveProblem（已提交进度保留）。 -->
    <Transition name="solve-panel">
      <div
        v-if="leaveConfirmOpen"
        class="solve-leave-confirm"
        role="dialog"
        aria-modal="true"
        aria-label="退出作答确认"
        data-test="solve-leave-confirm"
      >
        <div class="solve-leave-confirm__backdrop" data-test="solve-leave-backdrop" @click="onLeaveCancel" />
        <div class="solve-leave-confirm__card">
          <h3 class="solve-leave-confirm__title">退出作答？</h3>
          <p class="solve-leave-confirm__desc">
            已提交的步骤进度会保留，下次可继续；当前未提交的输入不会保存。确定回到题列表吗？
          </p>
          <div class="solve-leave-confirm__actions">
            <NButton size="small" secondary data-test="solve-leave-cancel" @click="onLeaveCancel">
              继续作答
            </NButton>
            <NButton size="small" type="primary" data-test="solve-leave-ok" @click="onLeaveConfirm">
              退出作答
            </NButton>
          </div>
        </div>
      </div>
    </Transition>

    <!-- V2.0.5 跳过本步二次确认：取消不跳；确认才 skipStep（不扣分不产错题）。 -->
    <Transition name="solve-panel">
      <div
        v-if="skipConfirmOrdinal !== null"
        class="solve-leave-confirm"
        role="dialog"
        aria-modal="true"
        aria-label="跳过本步确认"
        data-test="solve-skip-confirm"
      >
        <div class="solve-leave-confirm__backdrop" data-test="solve-skip-backdrop" @click="onSkipCancel" />
        <div class="solve-leave-confirm__card">
          <h3 class="solve-leave-confirm__title">跳过本步？</h3>
          <p class="solve-leave-confirm__desc">
            跳过后不扣分、不进改错队列；AI 会补写中间过程并推进到下一关键步。确定跳过吗？
          </p>
          <div class="solve-leave-confirm__actions">
            <NButton size="small" secondary data-test="solve-skip-cancel" @click="onSkipCancel">
              继续作答
            </NButton>
            <NButton size="small" type="primary" data-test="solve-skip-ok" @click="onSkipConfirm">
              确定跳过
            </NButton>
          </div>
        </div>
      </div>
    </Transition>

    <!-- V2.2.0（需求④）从头重做二次确认：取消不重做；确认才清空已写步骤。 -->
    <Transition name="solve-panel">
      <div
        v-if="restartConfirmOpen"
        class="solve-leave-confirm"
        role="dialog"
        aria-modal="true"
        aria-label="从头重做确认"
        data-test="solve-restart-confirm"
      >
        <div class="solve-leave-confirm__backdrop" data-test="solve-restart-backdrop" @click="onRestartCancel" />
        <div class="solve-leave-confirm__card">
          <h3 class="solve-leave-confirm__title">从头重做？</h3>
          <p class="solve-leave-confirm__desc">
            写过的每一行、判定、提示和 AI 补的过程会全部清空，从空白重新写；学习记录与错题本保留。此操作不可撤销，确定吗？
          </p>
          <div class="solve-leave-confirm__actions">
            <NButton size="small" secondary data-test="solve-restart-cancel" @click="onRestartCancel">
              继续作答
            </NButton>
            <NButton size="small" type="primary" data-test="solve-restart-ok" @click="onRestartConfirm">
              确定重做
            </NButton>
          </div>
        </div>
      </div>
    </Transition>

    <!-- V2.1.1（契约14）：超时自愈的米色纸面 toast——顶部滑入，约 2s 自动消失。
         替代红错误条：自愈不是故障，不用 danger 红。 -->
    <Transition name="solve-paper-toast">
      <div
        v-if="paperToastVisible"
        class="solve__paper-toast"
        role="status"
        aria-live="polite"
        data-test="solve-paper-toast"
      >
        {{ store.paperToast }}
      </div>
    </Transition>

    <!-- 鼓励胶囊：写对关键步弹出（液态玻璃视觉沿用 AiCapsule 配方，本地实现）。
         pointer-events:none + 顶部居中，不遮挡做题区滚动与点击。 -->
    <Transition name="solve-cheer">
      <div
        v-if="cheerVisible"
        class="solve__cheer"
        role="status"
        aria-live="polite"
        data-test="solve-cheer"
      >
        <DrawnCheck class="solve__cheer-mark" :size="26" :rays="false" aria-hidden="true" />
        {{ store.cheerText }}
      </div>
    </Transition>

    <!-- V2.0.4 出题选书弹窗：点「生成一道大题」先在这里选知识库。 -->
    <Transition name="solve-panel">
      <div
        v-if="pickOpen"
        class="solve-pick"
        role="dialog"
        aria-modal="true"
        aria-label="选择出题书籍"
        data-test="solve-pick-modal"
      >
        <div class="solve-pick__backdrop" data-test="solve-pick-backdrop" @click="onPickCancel" />
        <div class="solve-pick__card">
          <h3 class="solve-pick__title">生成一道大题</h3>
          <GeneratePicker
            :spaces="reader.spaces"
            :loading="reader.spacesLoading"
            :picked-slug="pickedSlug"
            test-prefix="solve-pick"
            @generate="onPickGenerate"
          />
          <div class="solve-pick__actions">
            <NButton size="small" secondary data-test="solve-pick-cancel" @click="onPickCancel">
              取消
            </NButton>
          </div>
        </div>
      </div>
    </Transition>

    <!-- v4.6.0 考试季通行证购买确认。 -->
    <Transition name="solve-panel">
      <div v-if="passConfirmOpen" class="solve-leave-confirm" role="dialog" aria-modal="true" aria-label="考试季通行证" data-test="solve-pass-confirm">
        <div class="solve-leave-confirm__backdrop" @click="passConfirmOpen = false" />
        <div class="solve-leave-confirm__card">
          <h3 class="solve-leave-confirm__title">考试季通行证</h3>
          <p class="solve-leave-confirm__desc">
            {{ store.billing?.pass_offer.days }} 天内，每天 {{ store.billing?.pass_offer.daily_cap }} 道大题陪写或改错题不再扣 Credits（每天的免费题照常先用）。已有通行证的话从到期那天接着算。
          </p>
          <ul class="solve__pass-facts" data-test="solve-pass-facts">
            <li>价格 <strong>{{ store.billing?.pass_offer.price }}</strong> Credits</li>
            <li v-if="passBreakEven">
              单买每道 {{ store.billing?.prices.practice }} Credits，做满约 {{ passBreakEven.count }} 道（平均每天 {{ passBreakEven.perDay }} 道）就回本，做得越多越划算
            </li>
            <li>现在余额 {{ store.billing?.balance }} Credits<template v-if="passShortfall">，还差 {{ passShortfall }}</template></li>
          </ul>
          <p v-if="store.passError" class="solve__error" role="alert">{{ store.passError }}</p>
          <div class="solve-leave-confirm__actions">
            <NButton secondary @click="passConfirmOpen = false">再想想</NButton>
            <NButton v-if="passShortfall" type="primary" data-test="solve-pass-topup" @click="goTopUp">
              去充值
            </NButton>
            <NButton v-else type="primary" :loading="store.passBuying" data-test="solve-pass-confirm-buy" @click="onBuyPass">
              买一张
            </NButton>
          </div>
        </div>
      </div>
    </Transition>

    <PageInkSheet
      v-if="pageOpen && store.solvingProblem"
      :title="store.solvingProblem.title"
      :statement-md="store.solvingProblem.statement_md"
      @close="pageOpen = false"
    />

    <SolveQuotaModal />
  </section>
</template>

<style scoped>
/* V3.8.0 会了才省：要自己写的常规步。 */
.solve__practice {
  margin-left: 8px;
  padding: 2px 10px;
  border-radius: 999px;
  background: var(--co-notice-bg);
  color: var(--co-notice-title);
  font-size: var(--fs-xs);
  font-weight: 600;
  white-space: nowrap;
}

.solve__ref-hidden {
  margin: 0;
  opacity: 0.72;
}

/* 外壳主区 overflow:hidden + body 锁滚：页面自己必须是全高滚动容器
   （与 HomeView 同惯例），否则整页滚不动。 */
.solve {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--sp-5) var(--sp-4);
}

.solve__inner {
  max-width: var(--prose-max);
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.solve__head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.solve__title {
  margin: 0;
  font-size: var(--fs-xl);
  font-weight: 700;
  color: var(--c-text);
}

.solve__space {
  min-width: 180px;
  flex: 1;
  max-width: 320px;
}

.solve__intro {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  line-height: var(--lh-prose);
}

.solve__spin {
  margin: var(--sp-6) auto;
}

.solve__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.solve__problem {
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-1);
}

.solve__problem-head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.solve__problem-ordinal {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--c-accent);
  border: 1px solid color-mix(in srgb, var(--c-accent) 40%, transparent);
  border-radius: 999px;
  padding: 2px 10px;
}

.solve__problem-title {
  margin: 0;
  flex: 1;
  font-size: var(--fs-lg);
  font-weight: 650;
  color: var(--c-text);
}

.solve__statement {
  margin-top: var(--sp-3);
  font-size: var(--fs-base);
  line-height: var(--lh-prose);
  color: var(--c-text);
  overflow-wrap: break-word;
}

.solve__attempt-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.solve__attempt-title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 650;
}

.solve__error {
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--r-md);
  background: var(--co-danger-bg);
  color: var(--co-danger-title);
  font-size: var(--fs-sm);
}

.solve__steps {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.solve__step {
  padding: var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  box-shadow: var(--nm-raised);
}

.solve__step-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.solve__step-ordinal {
  font-size: var(--fs-xs);
  font-weight: 650;
  color: var(--c-text-muted);
}

.solve__verdict {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  padding: 0 10px;
  border-radius: 999px;
  font-size: var(--fs-xs);
  font-weight: 650;
}

.solve__verdict--correct {
  background: var(--co-answer-bg);
  color: var(--co-answer-title);
}

.solve__verdict--incorrect {
  background: var(--co-danger-bg);
  color: var(--co-danger-title);
}

/* 待确认=琥珀（诚实态不是错误态，也不该长得像中性灰）。 */
.solve__verdict--uncertain {
  background: var(--co-notice-bg);
  color: var(--co-notice-title);
}

/* 已跳过=中性灰（主动放弃态，不是错误，不刺眼）。 */
.solve__verdict--skipped {
  background: color-mix(in srgb, var(--c-text-muted) 14%, transparent);
  color: var(--c-text-muted);
}

.solve__step-actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

/* ---- V2.1.1（契约14）：步骤装订线（--c-paper-rule 比纸点深一档） ---- */
.solve__steps--rail {
  position: relative;
  padding-left: var(--sp-4);
}

.solve__steps--rail::before {
  content: "";
  position: absolute;
  left: 5px;
  top: 10px;
  bottom: 10px;
  width: 2px;
  border-radius: 1px;
  background: var(--c-paper-rule, var(--c-border-strong));
}

.solve__rail-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  margin-right: 6px;
  border-radius: 50%;
  background: var(--c-paper-rule, var(--c-border-strong));
  vertical-align: middle;
}

/* AI 已代写标记（契约4）：中性蓝提示档，不是判定徽标。 */
.solve__revealed-tag {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  padding: 0 10px;
  border-radius: 999px;
  font-size: var(--fs-xs);
  font-weight: 650;
  background: var(--co-hint-bg);
  color: var(--co-hint-title);
}

/* ---- V2.1.1（契约1）：未选书时的最近两区 ---- */
.solve__recent-guide {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.solve__recent-window,
.solve__recent-empty {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.solve__recent {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.solve__recent-title {
  margin: 0;
  font-size: var(--fs-base);
  font-weight: 650;
  color: var(--c-text);
}

.solve__recent-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.solve__recent-item {
  width: 100%;
  min-height: 44px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color 160ms ease;
  box-shadow: var(--nm-raised);
}

.solve__recent-item:hover:not(:disabled) {
  border-color: var(--c-accent);
}

.solve__recent-item:disabled {
  opacity: 0.6;
  cursor: default;
}

.solve__recent-name {
  font-weight: 650;
  overflow-wrap: anywhere;
}

.solve__recent-meta {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

/* ---- V2.1.1（契约14）：米色纸面 toast（自愈提示，顶滑入自动消） ---- */
.solve__paper-toast {
  position: fixed;
  top: calc(var(--sp-4) + env(safe-area-inset-top, 0px));
  left: 50%;
  transform: translateX(-50%);
  z-index: calc(var(--z-overlay) + 45);
  max-width: min(88vw, 520px);
  padding: var(--sp-2) var(--sp-4);
  border: 1px solid var(--c-paper-rule, var(--c-border-strong));
  border-radius: 12px;
  background-color: var(--c-paper-bg, var(--c-bg-elev));
  background-image: radial-gradient(
    var(--c-paper-dot, var(--c-border)) 1px,
    transparent 1.4px
  );
  background-size: var(--paper-dot-gap, 22px) var(--paper-dot-gap, 22px);
  box-shadow: var(--shadow-2);
  color: var(--c-text);
  font-size: var(--fs-sm);
  line-height: var(--lh-prose);
  pointer-events: none;
}

.solve-paper-toast-enter-active {
  transition: opacity 220ms ease-out, transform 260ms cubic-bezier(0.22, 1, 0.36, 1);
}

.solve-paper-toast-leave-active {
  transition: opacity 240ms ease, transform 240ms ease;
}

.solve-paper-toast-enter-from,
.solve-paper-toast-leave-to {
  opacity: 0;
  transform: translateX(-50%) translateY(-14px);
}

.solve__footer {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.solve__summary {
  padding: var(--sp-4);
  border: 1px solid color-mix(in srgb, var(--c-accent) 35%, transparent);
  border-radius: var(--r-lg);
  background: var(--c-accent-soft);
}

.solve__summary-title {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-lg);
}

.solve__summary-line {
  margin: 0;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  font-size: var(--fs-sm);
}

.solve__summary-note {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.solve__link {
  border: 0;
  background: none;
  padding: 0;
  color: var(--c-accent);
  font: inherit;
  cursor: pointer;
  text-decoration: underline;
}

.solve__refs {
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  padding: var(--sp-3);
  box-shadow: var(--nm-raised);
}

.solve__refs-summary {
  cursor: pointer;
  font-size: var(--fs-sm);
  font-weight: 650;
  color: var(--c-text-muted);
  min-height: 32px;
  display: flex;
  align-items: center;
}

.solve__refs-list {
  margin: var(--sp-2) 0 0;
  padding-left: var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.solve__ref-step {
  font-size: var(--fs-sm);
  line-height: var(--lh-prose);
}

.solve__compact-note {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

/* ---- V2.0.1 陪写 ---- */
.solve__generate-bar {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.solve__generate-bar :deep(.n-button) {
  min-height: 44px;
}

.solve__generate-hint {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.solve__generate-price {
  font-size: var(--fs-xs);
  font-weight: 650;
  color: var(--c-accent);
  white-space: nowrap;
}

/* v4.6.0 作答方式切换：骨架作答（默认）/ 专项训练。 */
.solve__answer-mode {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--sp-2);
  margin: var(--sp-3) 0 0;
}

.solve__answer-mode-btn {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  min-height: 52px;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: 12px;
  background: transparent;
  color: var(--c-text);
  font: inherit;
  font-weight: 600;
  text-align: left;
  cursor: pointer;
}

.solve__answer-mode-btn--on {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.solve__answer-mode-sub {
  color: var(--c-text-muted);
  font-size: var(--fs-xs, 12px);
  font-weight: 400;
}

/* v4.6.0 考试季通行证。 */
.solve__pass {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.solve__pass-buy {
  min-height: 40px;
  padding: 0 14px;
  border: 1px solid var(--c-accent);
  border-radius: 999px;
  background: transparent;
  color: var(--c-accent);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.solve__pass-facts {
  margin: 0 0 var(--sp-3);
  padding-left: 1.2em;
  color: var(--c-text);
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.solve__generate-bar .solve__error {
  flex-basis: 100%;
}

.solve__mode-card {
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid color-mix(in srgb, var(--c-accent) 35%, transparent);
  border-radius: var(--r-lg);
  background: var(--c-accent-soft);
}

.solve__mode-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
}

.solve__mode-card--closed .solve__mode-card-head {
  margin-bottom: 0;
}

.solve__mode-card--closed {
  padding-block: var(--sp-1, 4px);
}

.solve__mode-card-toggle {
  min-width: 56px;
  min-height: 40px;
  padding: 0 12px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--c-accent);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.solve__mode-card-title {
  margin: 0;
  font-size: var(--fs-base);
  font-weight: 650;
  /* V2.2.0（需求④）：显式取面板令牌，深浅色切换后文字可读。 */
  color: var(--c-text);
}

.solve__mode-card-list {
  margin: 0;
  padding-left: var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  font-size: var(--fs-sm);
  line-height: var(--lh-prose);
  color: var(--c-text);
}

/* 做题区滚动容器：底部留出胶囊高度，滚动到底不被胶囊遮挡。 */
.solve__steps--scroll {
  padding-bottom: calc(96px + env(safe-area-inset-bottom, 0px));
}

.solve__step--active {
  border-color: var(--c-accent);
  box-shadow: var(--shadow-1);
}

.solve__step-sub {
  font-weight: 400;
  color: var(--c-text-faint);
}

.solve__hint-error {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--co-danger-title);
}

/* 跳过本步：步骤标题右侧的弱化文字按钮（触控 ≥44px）。 */
.solve__skip-btn {
  min-height: 32px;
  margin-left: auto;
  padding: 0 var(--sp-2);
  border: 0;
  background: transparent;
  color: var(--c-text-faint);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
  transition:
    color 0.15s ease,
    border-color 0.15s ease;
}

.solve__skip-btn:hover:not(:disabled) {
  color: var(--c-text);
}

@media (pointer: coarse) {
  .solve__skip-btn {
    min-height: 44px;
  }
}

.solve__skip-btn:disabled {
  opacity: 0.5;
  cursor: default;
}

/* ---- 反馈/提示气泡：布局内占位（非 overlay），带小尾巴，随主题纸感/玻璃感 ---- */
.solve__bubble {
  position: relative;
  margin-top: var(--sp-2);
  margin-left: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: 14px;
  font-size: var(--fs-sm);
  line-height: var(--lh-prose);
  color: var(--c-text);
  background: color-mix(in srgb, var(--c-bg-elev) 82%, transparent);
  backdrop-filter: blur(14px) saturate(1.3);
  -webkit-backdrop-filter: blur(14px) saturate(1.3);
}

.solve__bubble::before {
  content: "";
  position: absolute;
  top: -6px;
  left: 22px;
  width: 10px;
  height: 10px;
  transform: rotate(45deg);
  background: inherit;
  border-left: 1px solid var(--c-border);
  border-top: 1px solid var(--c-border);
}

.solve__bubble-tag {
  display: inline-block;
  margin-bottom: var(--sp-1);
  font-size: var(--fs-xs);
  font-weight: 650;
  color: var(--c-text-muted);
}

.solve__bubble--hint {
  background: color-mix(in srgb, var(--co-hint-bg) 86%, transparent);
  border-color: color-mix(in srgb, var(--co-hint-edge) 35%, transparent);
}

.solve__bubble--hint .solve__bubble-tag {
  color: var(--co-hint-title);
}

/* V2.2.1（需求④）：复杂步输入提示——沿用提示档配色，非告警。 */
.solve__bubble--complex {
  background: color-mix(in srgb, var(--co-hint-bg) 86%, transparent);
  border-color: color-mix(in srgb, var(--co-hint-edge) 35%, transparent);
}

.solve__bubble--complex .solve__bubble-tag {
  color: var(--co-hint-title);
}

.solve__complex-text {
  margin: 0 0 var(--sp-1);
  font-size: var(--fs-sm);
  line-height: 1.6;
}

.solve__complex-assist {
  padding: 4px 12px;
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--co-hint-title);
  background: color-mix(in srgb, var(--co-hint-edge) 14%, transparent);
  border: 1px solid color-mix(in srgb, var(--co-hint-edge) 45%, transparent);
  border-radius: 8px;
  cursor: pointer;
}

.solve__complex-assist:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.solve__bubble--correct {
  background: color-mix(in srgb, var(--co-answer-bg) 86%, transparent);
  border-color: color-mix(in srgb, var(--co-answer-edge) 35%, transparent);
}

.solve__bubble--correct .solve__bubble-tag {
  color: var(--co-answer-title);
}

/* V2.1.1（契约14）：指出错误是教学行为不是告警——incorrect 气泡用琥珀
   注意档（co-notice-*），红色只留给系统级故障。 */
.solve__bubble--incorrect {
  background: color-mix(in srgb, var(--co-notice-bg) 86%, transparent);
  border-color: color-mix(in srgb, var(--co-notice-edge) 35%, transparent);
}

.solve__bubble--incorrect .solve__bubble-tag {
  color: var(--co-notice-title);
}

.solve__bubble--uncertain {
  background: color-mix(in srgb, var(--co-notice-bg) 86%, transparent);
  border-color: color-mix(in srgb, var(--co-notice-edge) 35%, transparent);
}

.solve__bubble--uncertain .solve__bubble-tag {
  color: var(--co-notice-title);
}

.solve__appeal-btn {
  margin-top: var(--sp-2);
  min-height: 44px;
}

/* 已跳过气泡：中性纸感，不长得像错误。 */
.solve__bubble--skipped {
  background: color-mix(in srgb, var(--c-bg-elev) 86%, transparent);
  border-color: var(--c-border);
}

.solve__bubble--skipped .solve__bubble-tag {
  color: var(--c-text-muted);
}

/* V2.0.5 入场动画：气泡/AI 补写块/判分徽标出现时轻升淡入，交互不再生硬。 */
@keyframes solve-rise-in {
  from {
    opacity: 0;
    transform: translateY(8px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

.solve__bubble,
.solve__routine,
.solve__verdict {
  animation: solve-rise-in 0.28s ease;
}

/* AI 补写的 routine 只读块：与 key 槽视觉区分（虚线 + AI 徽标）。 */
.solve__routine {
  padding: var(--sp-3);
  border: 1px dashed color-mix(in srgb, var(--c-accent) 45%, transparent);
  border-radius: var(--r-lg);
  background: color-mix(in srgb, var(--c-accent-soft) 45%, var(--c-bg-elev));
}

/* V2.1.3（需求一）：流式补写面板行——面板自带外观，行只做占位。 */
.solve__continue-row {
  list-style: none;
}

.solve__routine-badge {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  padding: 0 10px;
  border-radius: 999px;
  font-size: var(--fs-xs);
  font-weight: 650;
  background: var(--c-accent-soft);
  color: var(--c-accent);
}

.solve__routine-body {
  margin-top: var(--sp-2);
  font-size: var(--fs-sm);
  line-height: var(--lh-prose);
  overflow-wrap: break-word;
}

/* V2.1.2：锚步完整解答面板——实线强调边＋左侧粗线，与 routine 虚线块区分。
   面板高度随 AI 内容自然增长，把下一关键步往下推。 */
.solve__routine--anchor {
  border-style: solid;
  border-left-width: 4px;
  border-color: color-mix(in srgb, var(--c-accent) 65%, transparent);
}

.solve__routine-badge--anchor {
  background: var(--c-accent);
  color: var(--c-on-accent, #fff);
}

/* V2.1.2：「写到下一步」达标后的动态高亮（脉冲光圈，供用户点击）。 */
.solve__reveal-btn--glow {
  animation: solve-reveal-pulse 1.6s ease-in-out infinite;
  border-radius: var(--r-md);
}

@keyframes solve-reveal-pulse {
  0%,
  100% {
    box-shadow: 0 0 0 0 color-mix(in srgb, var(--c-accent) 55%, transparent);
  }
  50% {
    box-shadow: 0 0 0 7px color-mix(in srgb, var(--c-accent) 10%, transparent);
  }
}

/* 鼓励胶囊：液态玻璃配方沿用 AiCapsule（blur(28px) saturate(1.6)）。 */
.solve__cheer {
  position: fixed;
  top: calc(var(--sp-5) + env(safe-area-inset-top, 0px));
  left: 50%;
  transform: translateX(-50%);
  /* 高于全屏答题面板（z-overlay+40），写对关键步时胶囊仍可见。 */
  z-index: calc(var(--z-overlay) + 45);
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  max-width: min(88vw, 480px);
  padding: var(--sp-2) var(--sp-4);
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--c-success, var(--c-accent)) 45%, transparent);
  background: color-mix(in srgb, var(--c-bg-elev) 62%, transparent);
  backdrop-filter: blur(28px) saturate(1.6);
  -webkit-backdrop-filter: blur(28px) saturate(1.6);
  box-shadow: var(--shadow-2);
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--c-text);
  pointer-events: none;
}

.solve__cheer-mark {
  margin: -2px 0;
}

/* 写对的一步：一道光从左到右扫过，像荧光笔划过纸面。 */
.solve__step--won {
  position: relative;
}

.solve__step--won::after {
  content: "";
  position: absolute;
  inset: 0;
  border-radius: inherit;
  pointer-events: none;
  background: linear-gradient(
    100deg,
    transparent 30%,
    color-mix(in srgb, var(--c-success) 20%, transparent) 50%,
    transparent 70%
  );
  background-size: 300% 100%;
  opacity: 0;
  animation: solve-sweep 900ms ease-out;
}

@keyframes solve-sweep {
  0% {
    opacity: 1;
    background-position: 120% 0;
  }
  100% {
    opacity: 1;
    background-position: -40% 0;
  }
}

.solve__summary {
  position: relative;
}

.solve__seal {
  position: absolute;
  top: calc(var(--sp-3) * -1);
  right: var(--sp-4);
}

@media (prefers-reduced-motion: reduce) {
  .solve__step--won::after {
    animation: none;
  }
}

.solve-cheer-enter-active {
  transition: opacity 200ms ease, transform 240ms cubic-bezier(0.22, 1, 0.36, 1);
}

.solve-cheer-leave-active {
  transition: opacity 260ms ease, transform 260ms ease;
}

.solve-cheer-enter-from,
.solve-cheer-leave-to {
  opacity: 0;
  transform: translateX(-50%) translateY(-10px);
}

@media (prefers-reduced-motion: reduce) {
  .solve-cheer-enter-active,
  .solve-cheer-leave-active {
    transition: none;
  }
}

@media (max-width: 900px) {
  .solve {
    padding: var(--sp-4) var(--sp-3);
  }

  .solve__space {
    max-width: none;
  }

  /* 平板单列：生成条与步骤头竖排，触控目标 ≥44px。 */
  .solve__generate-bar {
    flex-direction: column;
    align-items: stretch;
  }

  .solve__generate-bar :deep(.n-button) {
    width: 100%;
  }

  .solve__hint-btn {
    min-height: 44px;
  }

  /* V2.1.1：平板主操作按钮（提交/补写）触控 ≥44px。 */
  .solve__step-actions :deep(.n-button) {
    min-height: 44px;
  }
}

@media (max-width: 640px) {
  .solve__head {
    flex-direction: column;
    align-items: stretch;
  }

  .solve__footer {
    justify-content: stretch;
  }

  .solve__footer :deep(.n-button),
  .solve__step-actions :deep(.n-button) {
    min-height: 44px;
    flex: 1;
  }

  .solve__step-head :deep(.n-button) {
    min-height: 44px;
  }
}

/* ---- 全屏答题面板：米色点状纸背景（浅色纸感 / 深色同配方，双主题 tokens） ---- */
.solve-panel {
  position: fixed;
  inset: 0;
  /* 高于外壳（header/drawer/overlay），低于额度购买弹窗（190）与水印。 */
  z-index: calc(var(--z-overlay) + 40);
  /* V2.2.0（需求④）：面板根显式取文字令牌——局部主题切换后，
     未单独设色的文字（玩法卡/参考栏等）也随面板深浅色可读。 */
  color: var(--c-text);
  background-color: var(--c-paper-bg, var(--c-bg));
  background-image: radial-gradient(
    var(--c-paper-dot, var(--c-border)) 1px,
    transparent 1.4px
  );
  background-size: 22px 22px;
}

.solve-panel__scroll {
  height: 100%;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.solve-panel__content {
  max-width: 860px;
  margin: 0 auto;
  padding: var(--sp-5) var(--sp-5) calc(var(--sp-7) + env(safe-area-inset-bottom, 0px));
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.solve-panel__top {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
}

.solve-panel__back {
  flex: none;
  width: 44px;
  height: 44px;
  border-radius: 50%;
  border: 1px solid var(--nm-edge);
  background: var(--c-bg-elev);
  color: var(--c-text);
  display: grid;
  place-items: center;
  cursor: pointer;
  box-shadow: var(--shadow-1);
}

.solve-panel__back:hover {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.solve-panel__top-label {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  flex: 1;
  min-width: 0;
}

/* V2.1.3（需求二）：右上角深浅色切换按钮（触控 ≥44px）。 */
.solve-panel__theme {
  flex: none;
  width: 44px;
  height: 44px;
  border-radius: 50%;
  border: 1px solid var(--nm-edge);
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  display: grid;
  place-items: center;
  cursor: pointer;
  box-shadow: var(--shadow-1);
  transition: background var(--t-fast), color var(--t-fast), border-color var(--t-fast);
}

.solve-panel__theme:hover {
  border-color: var(--c-accent);
  color: var(--c-accent);
  background: var(--c-bg-hover);
}

/* V2.2.0（需求④）：从头重做文字胶囊（触控 ≥44px，深浅色随面板令牌）。 */
.solve-panel__restart {
  flex: none;
  min-height: 44px;
  padding: 0 var(--sp-3);
  border-radius: var(--r-pill, 999px);
  border: 1px solid var(--nm-edge);
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  font-weight: 600;
  cursor: pointer;
  box-shadow: var(--shadow-1);
  transition: background var(--t-fast), color var(--t-fast), border-color var(--t-fast);
}

.solve-panel__restart:hover {
  border-color: var(--c-accent);
  color: var(--c-accent);
  background: var(--c-bg-hover);
}

/* V2.2.0（需求⑬）：开头引导块——题面之后、第一个关键步之前的一小段散文。 */
.solve__opening {
  border-left: 3px solid var(--c-accent);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  padding: var(--sp-3) var(--sp-4);
  color: var(--c-text);
  font-size: var(--fs-sm);
  line-height: var(--lh-prose);
  box-shadow: var(--shadow-1);
}

.solve__opening-badge {
  display: inline-block;
  margin-bottom: var(--sp-1);
  font-size: var(--fs-xs);
  font-weight: 650;
  color: var(--c-accent);
}

/* ---- V2.1.3（需求二）：答题面板局部主题覆盖 ----
   默认继承全局令牌（html[data-theme]）；点右上角按钮后在面板根重定义
   整套颜色令牌，面板内所有卡片/输入/气泡/公式随动，不影响面板外页面。
   值与 styles/tokens.css 的 :root / html[data-theme="dark"] 逐字一致。 */
/* v4.4.1：深色不用新拟态——客户反馈深色下凹凸投影发虚、难读。改成
   高对比、硬边：更深的底、更亮的字、清楚的 1px 线，投影全部去掉。 */
.solve-panel[data-solve-theme="dark"] {
  --c-paper-bg: #0c0e11;
  --c-paper-dot: #20242b;
  --c-paper-rule: #4a525e;
  --c-project: #3ec9b0;
  --c-project-soft: #12312b;
  --c-bg: #0c0e11;
  --c-bg-elev: #15181d;
  --c-bg-sunken: #08090b;
  --c-bg-hover: #222831;
  --c-border: #3b424d;
  --c-border-strong: #5f6976;
  --c-text: #f5f7fa;
  --c-text-muted: #c4cbd5;
  --c-text-faint: #949dab;
  --c-text-inverse: #0c0e11;
  --c-accent: #7fb2ff;
  --c-accent-hover: #a3c7ff;
  --c-accent-soft: #16243d;
  --c-mark: #6b5a12;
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
  --shadow-2: none;
  --shadow-3: 0 0 0 1px var(--c-border-strong);
  --nm-edge: var(--c-border);
  --nm-raised-sm: none;
  --nm-raised: none;
  --nm-raised-lg: none;
  --nm-inset-sm: none;
  --nm-inset: none;
  --nm-accent-raised: none;
  --nm-accent-pressed: none;
  --r-sm: 4px;
  --r-md: 6px;
  --r-lg: 8px;
}

.solve-panel[data-solve-theme="light"] {
  --c-paper-bg: #f6f1e7;
  --c-paper-dot: #d8cdb8;
  --c-paper-rule: #bfb094;
  --c-project: #0f7b6c;
  --c-project-soft: #e2f4f0;
  --c-bg: #f7f8fa;
  --c-bg-elev: #ffffff;
  --c-bg-sunken: #eef0f3;
  --c-bg-hover: #f0f2f5;
  --c-border: #e2e5ea;
  --c-border-strong: #cdd2da;
  --c-text: #1f2328;
  --c-text-muted: #616a76;
  --c-text-faint: #8b939e;
  --c-text-inverse: #ffffff;
  --c-accent: #2f6feb;
  --c-accent-hover: #2459c9;
  --c-accent-soft: #e8f0fe;
  --c-mark: #ffe9a8;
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
  --shadow-2: 0 3px 10px rgb(16 22 26 / 10%);
  --shadow-3: 0 12px 32px rgb(16 22 26 / 14%);
  --nm-dark: rgb(163 174 192 / 62%);
  --nm-light: rgb(255 255 255 / 92%);
  --nm-edge: rgb(255 255 255 / 55%);
  --nm-raised-sm: 3px 3px 7px var(--nm-dark), -3px -3px 7px var(--nm-light);
  --nm-raised: 6px 6px 14px var(--nm-dark), -6px -6px 14px var(--nm-light);
  --nm-raised-lg: 12px 12px 28px var(--nm-dark), -10px -10px 26px var(--nm-light);
  --nm-inset-sm: inset 2px 2px 5px var(--nm-dark), inset -2px -2px 5px var(--nm-light);
  --nm-inset: inset 4px 4px 9px var(--nm-dark), inset -4px -4px 9px var(--nm-light);
  --nm-accent-raised: 4px 4px 10px var(--nm-dark), -4px -4px 10px var(--nm-light), inset 1px 1px 0 rgb(255 255 255 / 22%);
  --nm-accent-pressed: inset 3px 3px 7px rgb(0 0 0 / 28%), inset -2px -2px 6px rgb(255 255 255 / 18%);
}

/* v4.4.1 深色硬边：卡片、输入、气泡都用清楚的线，不靠投影成形。 */
.solve-panel[data-solve-theme="dark"] .solve__statement,
.solve-panel[data-solve-theme="dark"] .solve__mode-card,
.solve-panel[data-solve-theme="dark"] .solve__opening,
.solve-panel[data-solve-theme="dark"] .solve-panel__theme,
.solve-panel[data-solve-theme="dark"] .solve-panel__restart {
  border-color: var(--c-border-strong);
}

.solve-panel[data-solve-theme="dark"] .solve__statement,
.solve-panel[data-solve-theme="dark"] .solve__mode-card {
  border-radius: var(--r-lg);
}

.solve-panel[data-solve-theme="dark"] :deep(.solve-editor--tidy) {
  border-color: var(--c-border-strong);
}

.solve-panel[data-solve-theme="dark"] :deep(.solve-editor--tidy:focus-within),
.solve-panel[data-solve-theme="dark"] :deep(.solve-editor__input:focus) {
  border-color: var(--c-accent);
}

.solve-panel[data-solve-theme="dark"] :deep(.solve-editor__input),
.solve-panel[data-solve-theme="dark"] :deep(.solve-editor__panel),
.solve-panel[data-solve-theme="dark"] :deep(.solve-editor__symbol),
.solve-panel[data-solve-theme="dark"] :deep(.solve-editor__preview) {
  border-color: var(--c-border);
}

.solve-panel[data-solve-theme="dark"] :deep(.solve-editor--tidy .solve-editor__input) {
  border-color: transparent;
}

.solve-panel[data-solve-theme="dark"] :deep(.solve-editor__panel-toggle) {
  border-color: var(--c-border);
}

/* 面板内卡片：圆角 14-16px、细边框；步骤输入块浅色纸底/深色玻璃底随主题。 */
.solve-panel .solve__statement,
.solve-panel .solve__mode-card {
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: 16px;
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-1);
}

.solve-panel .solve__statement:active:not(:disabled),
.solve-panel .solve__mode-card:active:not(:disabled) {
  box-shadow: var(--nm-inset-sm);
}

.solve-panel .solve__mode-card {
  border-color: color-mix(in srgb, var(--c-accent) 35%, transparent);
  background: var(--c-accent-soft);
}

.solve-panel .solve__step {
  border-radius: 16px;
  background: color-mix(in srgb, var(--c-bg-elev) 92%, transparent);
  box-shadow: var(--shadow-1);
}

.solve-panel .solve__step :deep(.solve-editor__input) {
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}

/* 合并框里的输入：外框已经是凹槽，这里再凹一层就成了「框里套框」。 */
.solve-panel .solve__step :deep(.solve-editor--tidy .solve-editor__input) {
  background: transparent;
  box-shadow: none;
}

.solve-panel .solve__routine {
  border-radius: 16px;
}

/* 进入动效：0.92 缩放 + 透明 → 1，ease-out（prefers-reduced-motion 关闭）。 */
.solve-panel-enter-active {
  transition: opacity 340ms ease-out, transform 340ms ease-out;
}

.solve-panel-leave-active {
  transition: opacity 200ms ease-in, transform 200ms ease-in;
}

.solve-panel-enter-from,
.solve-panel-leave-to {
  opacity: 0;
  transform: scale(0.92);
}

/* ---- 退出作答确认弹窗 ---- */
.solve-leave-confirm {
  position: fixed;
  inset: 0;
  z-index: calc(var(--z-overlay) + 60);
  display: grid;
  place-items: center;
  padding: var(--sp-4);
}

.solve-leave-confirm__backdrop {
  position: absolute;
  inset: 0;
  background: color-mix(in srgb, var(--c-bg-sunken) 62%, transparent);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}

.solve-leave-confirm__card {
  position: relative;
  width: min(420px, 100%);
  padding: var(--sp-5);
  border: 1px solid var(--nm-edge);
  border-radius: 16px;
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-3);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.solve-leave-confirm__title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 700;
}

.solve-leave-confirm__desc {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  line-height: var(--lh-prose);
}

.solve-leave-confirm__actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-2);
}

.solve-leave-confirm__actions :deep(.n-button) {
  min-height: 44px;
}

/* V2.0.4 出题选书弹窗（沿用退出确认的遮罩/卡片配方）。 */
.solve__page-cta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border: 1px dashed var(--c-border);
  border-radius: 12px;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.solve-pick {
  position: fixed;
  inset: 0;
  z-index: calc(var(--z-overlay) + 60);
  display: grid;
  place-items: center;
  padding: var(--sp-4);
}

.solve-pick__backdrop {
  position: absolute;
  inset: 0;
  background: color-mix(in srgb, var(--c-bg-sunken) 62%, transparent);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}

.solve-pick__card {
  position: relative;
  width: min(440px, 100%);
  max-height: min(70vh, 560px);
  overflow-y: auto;
  padding: var(--sp-5);
  border: 1px solid var(--nm-edge);
  border-radius: 16px;
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-3);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.solve-pick__title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 700;
}

.solve-pick__desc {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  line-height: var(--lh-prose);
}

.solve-pick__spin {
  margin: var(--sp-4) auto;
}

.solve-pick__empty {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.solve-pick__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.solve-pick__item {
  width: 100%;
  min-height: 44px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.solve-pick__item:hover {
  border-color: var(--c-accent);
}

.solve-pick__item--picked {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.solve-pick__name {
  font-weight: 650;
  overflow-wrap: anywhere;
}

.solve-pick__count {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.solve-pick__actions {
  display: flex;
  justify-content: flex-end;
}

@media (prefers-reduced-motion: reduce) {
  .solve-panel-enter-active,
  .solve-panel-leave-active {
    transition: none;
  }

  .solve__bubble,
  .solve__routine,
  .solve__verdict {
    animation: none;
  }

  /* V2.1.2：脉冲高亮降级为静态描边（仍可点击，状态不丢）。 */
  .solve__reveal-btn--glow {
    animation: none;
    box-shadow: 0 0 0 2px color-mix(in srgb, var(--c-accent) 45%, transparent);
  }

  .solve-paper-toast-enter-active,
  .solve-paper-toast-leave-active {
    transition: none;
  }
}

@media (max-width: 900px) {
  .solve-panel__content {
    padding: var(--sp-4) var(--sp-3) calc(var(--sp-6) + env(safe-area-inset-bottom, 0px));
    gap: var(--sp-3);
  }

  .solve-panel .solve__statement {
    font-size: var(--fs-sm);
  }
}

@media (max-width: 640px) {
  .solve-panel__content {
    padding: var(--sp-3) var(--sp-2) calc(var(--sp-6) + env(safe-area-inset-bottom, 0px));
  }

  .solve__bubble {
    margin-left: var(--sp-1);
  }
}
</style>
