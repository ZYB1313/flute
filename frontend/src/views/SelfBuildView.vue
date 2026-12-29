<script setup lang="ts">
/**
 * 自建库：上传 PDF → 平台自动解析 → 生成仅自己可见的知识库。
 *
 * 一键式是产品要求
 * --------------
 * 用户只做两件事：选文件、点开始。拆分、选令牌、解析、合并、生成笔记、建库全在
 * 后台完成，页面只把进度和结果讲清楚。原始技能里那些「呈交用户确认」的闸门，
 * 在这里变成**可见的报告**（图片收丢统计、质量校验发现），而不是打断流程的追问。
 *
 * 失败必须说清楚，并让用户决定是否重试
 * ----------------------------------
 * 后端把上游错误翻译成中文说明（拥堵/凭据/文件损坏各不同），页面原样展示，并给出
 * 重试按钮。拥堵类错误额外提示「耐心等待」，因为那不是用户的错。重试不重复扣页数。
 *
 * 帮助是站内弹窗
 * ------------
 * 站主要求「问号图标的圆形帮助按钮」，所以指南写在页面内的 modal 里，不跳转外部
 * 文档、也不下载文件。
 */
import { NButton, NModal, NProgress, NSpin } from "naive-ui";
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import EmptyState from "@/components/common/EmptyState.vue";
import {
  STAGE_LABELS,
  cancelJob,
  cancelPreview,
  fetchJob,
  fetchJobs,
  fetchQuota,
  isTerminal,
  retryJob,
  uploadFiles,
  type CancelInfo,
  type SelfBuildFileRole,
  type SelfBuildGranularity,
  type SelfBuildJob,
  type SelfBuildQuota,
} from "@/api/selfBuild";
import { toApiError } from "@/api/client";
import { fetchShopOverview } from "@/api/shop";
import { useReaderStore } from "@/stores/reader";

const router = useRouter();
const reader = useReaderStore();

const quota = ref<SelfBuildQuota | null>(null);
/** 1.2.1 需求7：/self-build/quota 被试用守卫拦截时的钱包兜底（与顶栏徽标同源）。 */
const walletBalance = ref<number | null>(null);
const jobs = ref<SelfBuildJob[]>([]);
const loading = ref(true);
const uploading = ref(false);
const uploadPercent = ref(0);
const errorMsg = ref<string | null>(null);
const noticeMsg = ref<string | null>(null);
const helpOpen = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);
/** 1.2.1 任务五b：多选文件，**列表顺序即合并顺序**（可上移/下移/移除）。 */
const pickedFiles = ref<File[]>([]);
/** v2.1.1（契约7）：与 pickedFiles 逐位对齐的角色；默认教材/PPT。 */
const pickedRoles = ref<SelfBuildFileRole[]>([]);
const bookTitle = ref("");
/** V3.6.0：建库颗粒度，三档说明写清楚差别与代价。 */
const granularity = ref<SelfBuildGranularity>("standard");
const GRANULARITIES: { value: SelfBuildGranularity; label: string; hint: string }[] = [
  { value: "coarse", label: "概览", hint: "按大主题成篇，只留主线和关键结论，适合快速了解" },
  { value: "standard", label: "标准", hint: "按小节成篇，详略适中" },
  { value: "fine", label: "精细", hint: "每个概念、公式、题型单独成篇，写得更全，用时更长" },
];
const MAX_FILES = 20;

/** 轮询间隔：与后台导入进度一致，2 秒足够顺滑又不压服务端。 */
const POLL_MS = 2000;
let timer: ReturnType<typeof setInterval> | null = null;

/** 当前正在跑的任务（页面主体展示它）。 */
const activeJob = computed(() =>
  jobs.value.find((j) => j.status === "running" || j.status === "pending") ?? null,
);

/** 最近一个终态任务（成功或失败，用于结果区）。 */
const latestFinished = computed(() => jobs.value.find((j) => isTerminal(j)) ?? null);

const stageText = computed(() => {
  const job = activeJob.value;
  if (!job) return "";
  return STAGE_LABELS[job.stage] ?? job.stage;
});

/** v2.0.1：后端细进度（旧后端/旧任务无此字段时为 null，页面使用粗进度）。 */
const detail = computed(() => activeJob.value?.progress_detail ?? null);

const hasDetail = computed(() => {
  const d = detail.value;
  return !!d && ((d.pages_total ?? 0) > 0 || (d.batches_total ?? 0) > 0);
});

/** 按页百分比：解析阶段最诚实的口径（每批完成即前进，不再冻结在 6% 地板）。 */
const pagePercent = computed(() => {
  const d = detail.value;
  if (!d || !d.pages_total) return null;
  return Math.min(100, Math.round(((d.pages_done ?? 0) / d.pages_total) * 100));
});

/**
 * 进度停滞了多少分钟。
 *
 * v2.0.1：以后端心跳 last_progress_at 为准（每批完成＋在途定期刷新），本地计时只在
 * 旧后端没有心跳时兜底。不猜上游状态，只如实报告「多久没有新进展」；真停滞时给出
 * 取消入口，看门狗也会按 selfbuild_stall_minutes（默认 30 分钟）自动停止并退 Credits。
 */
const lastProgressAt = ref<number>(Date.now());
const lastProgressSeen = ref<string>("");
const nowTick = ref<number>(Date.now());

const heartbeatMs = computed(() => {
  const raw = detail.value?.last_progress_at;
  if (!raw) return null;
  const t = Date.parse(raw);
  return Number.isNaN(t) ? null : t;
});

const stalledMinutes = computed(() => {
  if (!activeJob.value) return 0;
  const base = heartbeatMs.value ?? lastProgressAt.value;
  return Math.max(0, Math.floor((nowTick.value - base) / 60000));
});

/** 拥堵类错误：不是用户的错，文案要引导等待而不是责怪。 */
const isWaitError = computed(() => {
  const code = latestFinished.value?.error_code ?? "";
  return ["congested", "rate_limited", "timeout", "quota_upstream"].includes(code);
});

const canSubmit = computed(
  () =>
    pickedFiles.value.length > 0 &&
    !uploading.value &&
    !activeJob.value &&
    (quota.value?.enabled ?? false),
);

/** Credits 余额（v2.0：以右上角同源钱包 /shop/overview 为准）。
 *  额度接口的 credits_balance 仅作兜底；旧后端无字段时按页数×费率估算。 */
const creditsBalance = computed(
  () =>
    walletBalance.value ??
    quota.value?.credits_balance ??
    (quota.value?.remaining_pages ?? 0) * creditsPerPage.value,
);

/** 每页消耗多少 Credits，与后端计费同源。 */
const creditsPerPage = computed(() => quota.value?.credits_per_page ?? 10);

/** 去订阅页看 Credits 余额、费率对照与加量包。 */
function goSubscription(): void {
  void router.push({ name: "subscription" });
}

function pickFile(): void {
  errorMsg.value = null;
  fileInput.value?.click();
}

/** 校验单个文件，返回错误文案或 null。 */
function validateFile(file: File): string | null {
  const lowered = file.name.toLowerCase();
  // v2.0.2：PDF / Word（.docx/.doc）/ Markdown（.md）/ PPT（.pptx/.ppt）
  // 全部支持本地解析，可混合上传。
  const supported = [".pdf", ".pptx", ".ppt", ".docx", ".doc", ".xlsx", ".xls", ".csv", ".md", ".markdown"];
  if (!supported.some((ext) => lowered.endsWith(ext))) {
    return `「${file.name}」格式不支持：目前支持 PDF、Word（.docx/.doc）、Excel（.xlsx/.xls/.csv）、Markdown（.md）与 PPT（.pptx/.ppt），可混合上传。`;
  }
  const maxMb = quota.value?.max_upload_mb ?? 60;
  if (file.size > maxMb * 1024 * 1024) {
    return `「${file.name}」超过 ${maxMb}MB 上限，请压缩后再上传。`;
  }
  return null;
}

function onFileChange(event: Event): void {
  const input = event.target as HTMLInputElement;
  const chosen = Array.from(input.files ?? []);
  // 清空 input，否则连续选同一批文件不会触发 change。
  input.value = "";
  if (!chosen.length) return;
  for (const file of chosen) {
    const err = validateFile(file);
    if (err) {
      errorMsg.value = err;
      return;
    }
  }
  const merged = [...pickedFiles.value, ...chosen];
  if (merged.length > MAX_FILES) {
    errorMsg.value = `一次最多上传 ${MAX_FILES} 个文件，请分批建库。`;
    return;
  }
  // 追加到列表末尾：顺序即合并顺序，用户可用上移/下移调整。
  pickedFiles.value = merged;
  // v2.1.1（契约7）：新选文件默认「教材/PPT」，用户可逐个改成「习题/题库」。
  pickedRoles.value = [...pickedRoles.value, ...chosen.map(() => "textbook" as SelfBuildFileRole)];
  if (!bookTitle.value && pickedFiles.value.length) {
    bookTitle.value = pickedFiles.value[0].name.replace(/\.(pdf|pptx|ppt|docx|doc|xlsx|xls|csv|md|markdown)$/i, "");
  }
}

function removeFile(index: number): void {
  pickedFiles.value = pickedFiles.value.filter((_, i) => i !== index);
  pickedRoles.value = pickedRoles.value.filter((_, i) => i !== index);
}

function moveFile(index: number, dir: -1 | 1): void {
  const target = index + dir;
  if (target < 0 || target >= pickedFiles.value.length) return;
  const next = [...pickedFiles.value];
  const [item] = next.splice(index, 1);
  next.splice(target, 0, item);
  pickedFiles.value = next;
  const nextRoles = [...pickedRoles.value];
  const [role] = nextRoles.splice(index, 1);
  nextRoles.splice(target, 0, role);
  pickedRoles.value = nextRoles;
}

/** v2.1.1（契约7）：设置某个文件的角色（radio 二选一）。 */
function setFileRole(index: number, role: SelfBuildFileRole): void {
  const next = [...pickedRoles.value];
  next[index] = role;
  pickedRoles.value = next;
}

async function refresh(): Promise<void> {
  try {
    const [q, list] = await Promise.all([fetchQuota(), fetchJobs()]);
    quota.value = q;
    jobs.value = list;
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
  // v2.0：余额与右上角同源（/shop/overview），每次刷新都同步，不再各算各的。
  try {
    const ov = await fetchShopOverview();
    walletBalance.value = ov.wallet.balance;
    window.dispatchEvent(new Event("flute:credits-changed"));
  } catch {
    // 钱包不可读时保留上次值/额度兜底，不打断页面。
  }
}

async function startUpload(): Promise<void> {
  if (!pickedFiles.value.length || !canSubmit.value) return;
  uploading.value = true;
  uploadPercent.value = 0;
  errorMsg.value = null;
  noticeMsg.value = null;
  try {
    const job = await uploadFiles(
      pickedFiles.value,
      bookTitle.value.trim(),
      (p) => {
        uploadPercent.value = p;
      },
      pickedRoles.value,
      granularity.value,
    );
    jobs.value = [job, ...jobs.value];
    pickedFiles.value = [];
    pickedRoles.value = [];
    bookTitle.value = "";
    noticeMsg.value = "已开始解析。大文件解析需要一些时间，页面可以离开，回来还能看到进度。";
    startPolling();
    void refresh();
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  } finally {
    uploading.value = false;
  }
}

async function onRetry(job: SelfBuildJob): Promise<void> {
  errorMsg.value = null;
  try {
    const updated = await retryJob(job.id);
    jobs.value = jobs.value.map((j) => (j.id === updated.id ? updated : j));
    noticeMsg.value = "已重新开始解析，已完成的分片不会重复计费。";
    startPolling();
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  }
}

/** v2.0：取消需二次确认——误点不再直接丢掉整个解析任务。 */
const cancelTarget = ref<SelfBuildJob | null>(null);
const cancelBusy = ref(false);
/** v2.0.2：取消前预估（是否正常进行、已消耗页数、将扣多少 Credits）。 */
const cancelInfo = ref<CancelInfo | null>(null);
const cancelPreviewBusy = ref(false);

async function requestCancel(job: SelfBuildJob): Promise<void> {
  cancelTarget.value = job;
  cancelInfo.value = null;
  cancelPreviewBusy.value = true;
  try {
    cancelInfo.value = await cancelPreview(job.id);
  } catch {
    // 预估失败不挡取消：确认框退回通用文案，实际扣费以后端结算为准。
    cancelInfo.value = null;
  } finally {
    cancelPreviewBusy.value = false;
  }
}

async function confirmCancel(): Promise<void> {
  const job = cancelTarget.value;
  if (!job || cancelBusy.value) return;
  cancelBusy.value = true;
  try {
    const updated = await cancelJob(job.id);
    jobs.value = jobs.value.map((j) => (j.id === updated.id ? updated : j));
    stopPolling();
    cancelTarget.value = null;
    const info = updated.cancel_info;
    noticeMsg.value = info
      ? `已取消任务。${info.was_running ? "任务此前正常进行中" : "任务已停滞"}，`
        + `已消耗 ${info.consumed_pages} 页，按已消耗 token 折算扣除 `
        + `${info.charged_credits ?? info.cancel_charge_credits} Credits；`
        + "解析通道会尽快释放给下一个任务。"
      : (updated.error_detail || "已取消任务。");
    cancelInfo.value = null;
    void refresh();
  } catch (err) {
    errorMsg.value = toApiError(err).message;
  } finally {
    cancelBusy.value = false;
  }
}

function openBook(job: SelfBuildJob): void {
  if (!job.space_slug) return;
  // 刷新书目，否则首页与侧栏还看不到刚建好的书。
  void reader.loadSpaces();
  void router.push({ name: "space", params: { slug: job.space_slug } });
}

async function tick(): Promise<void> {
  const running = jobs.value.filter((j) => !isTerminal(j));
  if (!running.length) {
    stopPolling();
    return;
  }
  nowTick.value = Date.now();
  for (const job of running) {
    try {
      const fresh = await fetchJob(job.id);
      jobs.value = jobs.value.map((j) => (j.id === fresh.id ? fresh : j));
      // 进度、阶段或后端心跳一变就重置本地兜底计时；否则如实累计「多久没动」。
      const signature = `${fresh.id}:${fresh.stage}:${fresh.progress}:${fresh.progress_detail?.last_progress_at ?? ""}`;
      if (signature !== lastProgressSeen.value) {
        lastProgressSeen.value = signature;
        lastProgressAt.value = Date.now();
      }
      if (fresh.status === "success") {
        void reader.loadSpaces();
        void refresh();
      } else if (isTerminal(fresh)) {
        // 失败/取消也会动账（退款），余额同步刷新。
        void refresh();
      }
    } catch {
      // 单次轮询失败不中断：网络抖动不该把进度页面打成错误页。
    }
  }
}

function startPolling(): void {
  if (timer) return;
  timer = setInterval(() => void tick(), POLL_MS);
}

function stopPolling(): void {
  if (timer) {
    clearInterval(timer);
    timer = null;
  }
}

onMounted(async () => {
  await refresh();
  if (jobs.value.some((j) => !isTerminal(j))) startPolling();
});

onBeforeUnmount(stopPolling);
</script>

<template>
  <section class="sb">
    <div class="sb__inner">
      <header class="sb__head">
        <div>
          <h1 class="sb__title">自建库</h1>
          <p class="sb__subtitle">PDF · Word · Excel · Markdown · PPT</p>
        </div>
        <div class="sb__head-actions">
          <!-- 醒目积分余额：点击进余额/订阅页（明细/订阅/须知）。 -->
          <button
            class="sb__credits"
            type="button"
            data-test="sb-credits"
            title="查看积分明细与订阅"
            @click="goSubscription"
          >
            <span class="sb__credits-num">{{ creditsBalance }}</span>
            <span class="sb__credits-label">Credits 余额</span>
          </button>
          <NButton size="small" secondary @click="goSubscription">订阅</NButton>
        <!-- 站主要求：圆形问号帮助按钮，指南写在站内弹窗里。 -->
        <button
          class="sb__help"
          type="button"
          aria-label="查看自建库操作指南"
          title="操作指南"
          @click="helpOpen = true"
        >
          <svg viewBox="0 0 24 24" width="20" height="20" fill="none" aria-hidden="true">
            <path
              d="M9.2 9a2.8 2.8 0 1 1 4.3 2.4c-.9.6-1.5 1.1-1.5 2.1v.5"
              stroke="currentColor"
              stroke-width="1.8"
              stroke-linecap="round"
            />
            <circle cx="12" cy="17.4" r="1.05" fill="currentColor" />
          </svg>
        </button>
        </div>
      </header>

      <!-- 合规声明：解析页必须醒目声明，平台只做解析、与内容无关。 -->
      <div class="sb__notice" role="note">
        <strong>内容规范声明</strong>
        <p>
          严禁上传任何违反法律法规的内容，包括但不限于涉政敏感、色情低俗、暴力恐怖、
          赌博诈骗、侵权盗版及其他违法违规材料。平台仅提供文档格式解析与笔记整理服务，
          不对上传内容的立场与真实性负责，亦不参与内容创作。上传即表示你确认拥有该文件的合法使用权，
          并对内容承担全部责任。违规内容一经发现将被删除，账号可能被停用。
        </p>
      </div>

      <NSpin v-if="loading" class="sb__spin" />

      <template v-else>
        <!-- 额度条 -->
        <div v-if="quota" class="sb__quota">
          <div class="sb__quota-item">
            <span class="sb__quota-value">{{ creditsBalance }}</span>
            <span class="sb__quota-label">Credits 余额</span>
          </div>
          <div class="sb__quota-item">
            <span class="sb__quota-value">{{ quota.remaining_pages }}</span>
            <span class="sb__quota-label">约可解析页数</span>
          </div>
          <div class="sb__quota-item">
            <span class="sb__quota-value">{{ quota.month_remaining }}</span>
            <span class="sb__quota-label">本月可解析</span>
          </div>
          <div class="sb__quota-item">
            <span class="sb__quota-value">{{ quota.used_pages }}</span>
            <span class="sb__quota-label">累计已用</span>
          </div>
          <p class="sb__quota-hint">
            每解析成功 1 页消耗 {{ creditsPerPage }} Credits；失败与重试不扣。
            单份超过 {{ quota.split_pages }} 页会自动拆分后合并。
            <a class="sb__link" href="#" @click.prevent="goSubscription">查看对照表与加量包</a>
          </p>
        </div>

        <p v-if="quota && !quota.enabled" class="sb__error" role="alert">
          自建库功能当前未开放，请稍后再试或联系站长。
        </p>

        <!-- 上传区（1.2.1 任务五b：可多选，按列表顺序合并成一个库） -->
        <div v-if="!activeJob" class="sb__upload">
          <input
            ref="fileInput"
            class="sb__file"
            type="file"
            multiple
            accept="application/pdf,.pdf,application/vnd.openxmlformats-officedocument.presentationml.presentation,.pptx,application/vnd.ms-powerpoint,.ppt,application/vnd.openxmlformats-officedocument.wordprocessingml.document,.docx,application/msword,.doc,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,.xlsx,application/vnd.ms-excel,.xls,text/csv,.csv,text/markdown,.md,.markdown"
            @change="onFileChange"
          />
          <div class="sb__pick">
            <NButton secondary data-test="sb-pick" @click="pickFile">选择文件（PDF / Word / Excel / MD / PPT，可多选）</NButton>
            <span class="sb__picked sb__picked--empty">
              支持 PDF、Word（.docx/.doc）、Excel（.xlsx/.xls/.csv）、Markdown（.md）与 PPT（.pptx/.ppt），可混合上传，单个最大 {{ quota?.max_upload_mb ?? 60 }}MB
            </span>
          </div>
          <p class="sb__order-hint" data-test="sb-order-hint">
            可一次选择多个文件（最多 {{ MAX_FILES }} 个）。<strong>请按学习顺序排列</strong>：
            系统会按下方列表从上到下的顺序，把它们整理成同一个知识库。可用「上移 / 下移」调整顺序。
            每份文件请选「教材/PPT」或「习题/题库」：标为题库的文件，练习题会优先逐字保留原题。
          </p>
          <ol v-if="pickedFiles.length" class="sb__file-list" data-test="sb-file-list">
            <li v-for="(file, index) in pickedFiles" :key="`${file.name}-${index}`" class="sb__file-item">
              <span class="sb__file-order">{{ index + 1 }}</span>
              <span class="sb__file-name">
                {{ file.name }}（{{ (file.size / 1024 / 1024).toFixed(1) }}MB）
              </span>
              <!-- v2.1.1（契约7）：这份文件是教材还是题库？题库原题会被逐字保留。 -->
              <span class="sb__file-roles" role="radiogroup" :aria-label="`「${file.name}」的文件类型`">
                <label class="sb__file-role">
                  <input
                    type="radio"
                    :name="`sb-file-role-${index}`"
                    value="textbook"
                    :checked="(pickedRoles[index] ?? 'textbook') === 'textbook'"
                    :data-test="`sb-file-role-textbook-${index}`"
                    @change="setFileRole(index, 'textbook')"
                  />
                  这是教材/PPT
                </label>
                <label class="sb__file-role">
                  <input
                    type="radio"
                    :name="`sb-file-role-${index}`"
                    value="bank"
                    :checked="pickedRoles[index] === 'bank'"
                    :data-test="`sb-file-role-bank-${index}`"
                    @change="setFileRole(index, 'bank')"
                  />
                  这是习题/题库
                </label>
              </span>
              <span class="sb__file-actions">
                <button
                  type="button"
                  class="sb__file-btn"
                  :disabled="index === 0"
                  :data-test="`sb-file-up-${index}`"
                  @click="moveFile(index, -1)"
                >
                  上移
                </button>
                <button
                  type="button"
                  class="sb__file-btn"
                  :disabled="index === pickedFiles.length - 1"
                  :data-test="`sb-file-down-${index}`"
                  @click="moveFile(index, 1)"
                >
                  下移
                </button>
                <button
                  type="button"
                  class="sb__file-btn sb__file-btn--remove"
                  :data-test="`sb-file-remove-${index}`"
                  @click="removeFile(index)"
                >
                  移除
                </button>
              </span>
            </li>
          </ol>
          <label v-if="pickedFiles.length" class="sb__field">
            <span class="sb__field-label">书名</span>
            <input v-model="bookTitle" class="sb__input" type="text" maxlength="200" />
          </label>
          <fieldset v-if="pickedFiles.length" class="sb__grain" data-test="sb-granularity">
            <legend class="sb__field-label">建库颗粒度（三档同价，都按页计费）</legend>
            <label v-for="item in GRANULARITIES" :key="item.value" class="sb__grain-item">
              <input v-model="granularity" type="radio" name="sb-granularity" :value="item.value" />
              <span><strong>{{ item.label }}</strong>{{ item.hint }}</span>
            </label>
          </fieldset>
          <NProgress
            v-if="uploading"
            type="line"
            :percentage="uploadPercent"
            :height="8"
            processing
            indicator-placement="inside"
          />
          <NButton type="primary" :disabled="!canSubmit" :loading="uploading" @click="startUpload">
            开始解析并建库
          </NButton>
        </div>

        <!-- 进行中 -->
        <div v-else class="sb__running">
          <h2 class="sb__block-title">{{ activeJob.title }}</h2>
          <p class="sb__stage">{{ stageText }}</p>
          <NProgress type="line" :percentage="activeJob.progress" :height="10" processing />
          <!-- v2.0.1：解析阶段按页细进度——每批完成即前进，不冻结在 6%。 -->
          <template v-if="hasDetail">
            <p class="sb__detail" data-test="sb-progress-detail">
              <template v-if="(detail?.pages_total ?? 0) > 0">
                已解析 {{ detail?.pages_done ?? 0 }}/{{ detail?.pages_total }} 页<template v-if="pagePercent !== null">（{{ pagePercent }}%）</template>
              </template>
              <template v-if="(detail?.batches_total ?? 0) > 0">
                · 第 {{ Math.min((detail?.batches_done ?? 0) + 1, detail?.batches_total ?? 1) }}/{{ detail?.batches_total }} 批
              </template>
              <template v-if="(detail?.retries ?? 0) > 0">
                · 上游波动已自动重试 {{ detail?.retries }} 次
              </template>
            </p>
            <NProgress
              v-if="activeJob.stage === 'parsing' && pagePercent !== null"
              type="line"
              :percentage="pagePercent"
              :height="6"
              processing
            />
          </template>
          <p class="sb__hint">
            共 {{ activeJob.page_count }} 页
            <template v-if="activeJob.part_count > 1">
              ，已拆成 {{ activeJob.part_count }} 个分片
            </template>
            。解析大文件较慢，请耐心等待；可以离开本页，回来仍能看到进度。
          </p>
          <!-- 排队与降级要说清楚：进度条长时间不动时，用户需要知道「在等」而不是「坏了」。 -->
          <p v-if="activeJob.upstream_degraded" class="sb__waiting" role="status">
            解析服务今日额度已用满，正在排队处理。<strong>任务不会丢失</strong>，
            会自动继续，无需重复上传。你也可以稍后再来看进度。
          </p>
          <p v-else-if="(activeJob.queue_ahead ?? 0) > 0" class="sb__waiting" role="status">
            你前面还有 {{ activeJob.queue_ahead }} 个任务在处理，本页任务会依次开始。
          </p>
          <p v-if="stalledMinutes >= 5" class="sb__waiting" role="status" data-test="sb-stall-hint">
            已 {{ stalledMinutes }} 分钟没有新进展。大文件与上游排队都可能这样；
            若持续停滞，系统会自动停止并退还本次已扣 Credits，你也可以点下方「取消任务」后重试
            （已完成部分不重复计费）。
          </p>
          <ul v-if="activeJob.parts.length > 1" class="sb__parts">
            <li v-for="part in activeJob.parts" :key="part.index" class="sb__part">
              <span>分片 {{ part.index + 1 }}（{{ part.pages }} 页）</span>
              <span :class="['sb__part-state', part.done ? 'is-done' : '']">
                {{ part.done ? "已完成" : part.error ? "待重试" : "处理中" }}
              </span>
            </li>
          </ul>
          <NButton size="small" quaternary data-test="sb-cancel" @click="requestCancel(activeJob)">
            取消任务
          </NButton>
        </div>

        <p v-if="noticeMsg" class="sb__notice-inline">{{ noticeMsg }}</p>
        <p v-if="errorMsg" class="sb__error" role="alert">{{ errorMsg }}</p>

        <!-- 失败：说明原因 + 用户决定是否重试 -->
        <div
          v-if="latestFinished && latestFinished.status === 'failed'"
          class="sb__failed"
          role="alert"
        >
          <h2 class="sb__block-title">未能完成解析</h2>
          <p class="sb__failed-text">{{ latestFinished.error_detail }}</p>
          <p v-if="isWaitError" class="sb__hint">
            这通常是解析服务排队导致的，不是你的文件有问题。稍等一会儿再重试通常就能成功。
          </p>
          <NButton type="primary" size="small" @click="onRetry(latestFinished)">
            重试解析
          </NButton>
          <span class="sb__hint">已完成的部分不会重复计费。</span>
        </div>

        <!-- 成功：结果与报告 -->
        <div v-if="latestFinished && latestFinished.status === 'success'" class="sb__done">
          <h2 class="sb__block-title">建库完成：{{ latestFinished.title }}</h2>
          <p class="sb__hint">
            生成 {{ latestFinished.report.files ?? 0 }} 篇笔记，
            保留图片 {{ latestFinished.report.images_kept ?? 0 }} 张、
            筛除装饰图 {{ latestFinished.report.images_dropped ?? 0 }} 张，
            本次计入 {{ latestFinished.charged_pages }} 页。
          </p>
          <NButton type="primary" size="small" @click="openBook(latestFinished)">
            打开我的知识库
          </NButton>
          <details v-if="latestFinished.report.findings?.length" class="sb__findings">
            <summary>质量校验提示（{{ latestFinished.report.findings.length }} 条）</summary>
            <ul>
              <li v-for="(f, i) in latestFinished.report.findings" :key="i">
                {{ f.detail }}<span v-if="f.path">（{{ f.path }}）</span>
              </li>
            </ul>
          </details>
        </div>

        <!-- 历史任务 -->
        <section v-if="jobs.length" class="sb__block">
          <h2 class="sb__block-title">我的解析记录</h2>
          <ul class="sb__jobs">
            <li v-for="job in jobs" :key="job.id" class="sb__job">
              <span class="sb__job-name">{{ job.title }}</span>
              <span class="sb__job-meta">
                {{ job.page_count }} 页 ·
                {{ job.status === "success" ? "已完成"
                  : job.status === "failed" ? "未完成"
                  : job.status === "cancelled" ? "已取消" : "进行中" }}
              </span>
              <NButton
                v-if="job.status === 'failed'"
                size="tiny"
                secondary
                @click="onRetry(job)"
              >
                重试
              </NButton>
            </li>
          </ul>
        </section>

        <EmptyState
          v-if="!jobs.length"
          description="还没有解析记录。选择 PDF、Word、Markdown 或 PPT 文件（可混合多选）开始建立你的第一个知识库。"
        />
      </template>
    </div>

    <!-- 站内操作指南（简洁通俗） -->
    <NModal
      v-model:show="helpOpen"
      preset="card"
      title="自建库操作指南"
      class="sb__help-modal"
      :bordered="false"
      size="huge"
    >
      <div class="sb__guide">
        <h3>三步就能用</h3>
        <ol>
          <li><strong>选文件</strong>：点「选择文件」，支持 PDF、Word（.docx/.doc）、Excel（.xlsx/.xls/.csv）、Markdown（.md）与 PPT（.pptx/.ppt），可混合多选。多个文件<strong>按列表顺序</strong>整理成同一个知识库，请用「上移 / 下移」把学习顺序排好。</li>
          <li><strong>起个名</strong>：书名默认用首个文件名，可以改成你喜欢的名字。</li>
          <li><strong>点开始</strong>：剩下全自动 —— 平台会解析文字与图片，再整理成带练习题的学习笔记。</li>
        </ol>

        <h3>要等多久</h3>
        <p>
          页数越多、文件越大，解析需要的时间越长。超过
          {{ quota?.split_pages ?? 200 }} 页会自动拆成几段分别解析，再合并成一本书。
          等待期间可以离开本页，回来看进度就行。
        </p>

        <h3>额度怎么算</h3>
        <p>
          按<strong>解析成功的页数</strong>计入。解析失败、你自己重试，都<strong>不扣页数</strong>。
          <strong>中途取消</strong>会按已消耗的 token 折算扣除 Credits（确认前会先告诉你扣多少），
          已完成部分不退回，且取消扣费不会超过整单全价。
          额度分两层：一个终身总额度，加一个每月上限（防止大家挤在同一时间把解析服务占满）。
          额度用完后，已经建好的书<strong>照常阅读、测验、讲解</strong>，不受影响。
        </p>

        <h3>失败了怎么办</h3>
        <ul>
          <li>提示<strong>排队 / 请稍后</strong>：解析服务忙，等一会儿点「重试解析」即可，不是你的文件有问题。</li>
          <li>提示<strong>文件无法解析</strong>：文件可能损坏或加了密码，换一份未加密的文件；旧版 .doc 复杂格式请用 Word/WPS 另存为 .docx 再传。</li>
          <li>提示<strong>额度不足</strong>：本月可等下月，或先传页数少一些的文档。</li>
          <li>提示<strong>联系管理员</strong>：平台侧配置问题，重试也没用，请找站长。</li>
        </ul>

        <h3>建好的书在哪</h3>
        <p>
          建好后会出现在<strong>首页知识库列表</strong>里，标注「私有」，<strong>只有你自己能看到</strong>。
          它和站长的书一样支持搜索、图谱、命题测验与费曼讲解。
        </p>

        <h3>图片会被怎么处理</h3>
        <p>
          平台会先按尺寸、重复次数、图注等规则粗筛，再逐张判断是否有教学价值：
          原理图、流程图、数据图表会保留并<strong>原位嵌入</strong>笔记；
          页眉页脚、logo、二维码等装饰图会被筛掉。收丢结果都写在完成后的报告里，可以核对。
        </p>

        <h3>请注意</h3>
        <p>
          严禁上传违法违规内容。平台只做格式解析与笔记整理，不对内容负责。
          请确认你有权使用这份文件。
        </p>
      </div>
    </NModal>

    <!-- v2.0：取消任务二次确认（误点不丢任务；说清扣费与恢复口径）。 -->
    <NModal
      :show="cancelTarget !== null"
      preset="card"
      title="确认取消任务？"
      class="sb__cancel-modal"
      :bordered="false"
      :mask-closable="!cancelBusy"
      :closable="!cancelBusy"
      style="width: min(420px, 92vw)"
      @update:show="(v: boolean) => { if (!v && !cancelBusy) cancelTarget = null; }"
    >
      <p class="sb__cancel-text">
        将停止「{{ cancelTarget?.title }}」的解析。
        <template v-if="cancelPreviewBusy">正在核算已消耗的部分…</template>
        <template v-else-if="cancelInfo">
          {{ cancelInfo.message }}
        </template>
        <template v-else>
          取消将按已消耗的 token 折算扣除 Credits，已完成部分不退回；
          未解析部分不再消耗。
        </template>
        取消后解析通道会尽快释放。此操作不可撤销，之后可重新上传或重试。
      </p>
      <div class="sb__cancel-actions">
        <NButton size="small" :disabled="cancelBusy" @click="cancelTarget = null">
          继续解析
        </NButton>
        <NButton
          size="small"
          type="error"
          :loading="cancelBusy"
          data-test="sb-cancel-confirm"
          @click="confirmCancel"
        >
          确认取消
        </NButton>
      </div>
    </NModal>
  </section>
</template>

<style scoped>
.sb__grain {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  margin: 0;
  padding: 0;
  border: 0;
}

.sb__grain-item {
  display: flex;
  align-items: baseline;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  cursor: pointer;
}

.sb__grain-item strong {
  margin-right: var(--sp-2);
  color: var(--c-text);
}

/* 与「我的学习」同款双层结构：外层全高内滚，内层居中排版。 */
.sb {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.sb__inner {
  max-width: 52rem;
  margin: 0 auto;
  padding: var(--sp-7) var(--sp-5) var(--sp-7);
  display: flex;
  flex-direction: column;
  gap: var(--sp-5);
}

.sb__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-4);
}

.sb__title {
  margin: 0;
  font-size: var(--fs-2xl);
}

.sb__subtitle {
  margin: var(--sp-1) 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

/* 圆形问号帮助按钮。 */
.sb__help {
  flex: none;
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border-radius: 50%;
  border: 1px solid var(--nm-edge);
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  cursor: pointer;
  transition:
    color 200ms ease,
    border-color 200ms ease;
  box-shadow: var(--nm-raised);
}

.sb__help:hover {
  color: var(--c-text);
  border-color: var(--c-text-muted);
}

.sb__notice {
  padding: var(--sp-4);
  border: 1px solid color-mix(in srgb, var(--c-warning) 40%, transparent);
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--c-warning) 10%, transparent);
  font-size: var(--fs-sm);
  line-height: 1.8;
}

.sb__notice strong {
  display: block;
  margin-bottom: var(--sp-1);
  color: var(--c-warning);
}

.sb__notice p {
  margin: 0;
}

.sb__quota {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-5);
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}

.sb__quota-item {
  display: flex;
  flex-direction: column;
}

.sb__quota-value {
  font-size: var(--fs-xl);
  font-weight: 680;
}

.sb__quota-label {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.sb__quota-hint {
  flex-basis: 100%;
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.sb__upload,
.sb__running,
.sb__failed,
.sb__done {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}

.sb__head-actions {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex: none;
}

.sb__link {
  color: var(--c-text-muted);
  text-decoration: underline;
}

.sb__file {
  display: none;
}

.sb__pick {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.sb__picked {
  font-size: var(--fs-sm);
  word-break: break-all;
}

.sb__picked--empty {
  color: var(--c-text-faint);
}

/* 1.2.1 任务五b：多选有序文件列表。 */
.sb__order-hint {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.6;
  color: var(--c-text-muted);
}
.sb__file-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
.sb__file-item {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}
/* v2.1.1（契约7）：教材/题库二选一。 */
.sb__file-roles {
  flex: none;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}
.sb__file-role {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  cursor: pointer;
  white-space: nowrap;
}
.sb__file-role input {
  accent-color: var(--c-accent);
  cursor: pointer;
}
.sb__file-order {
  flex: none;
  width: 22px;
  height: 22px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  background: var(--c-accent);
  color: #fff;
  font-size: var(--fs-xs);
  font-weight: 700;
}
.sb__file-name {
  flex: 1;
  min-width: 0;
  font-size: var(--fs-sm);
  word-break: break-all;
}
.sb__file-actions {
  flex: none;
  display: flex;
  gap: var(--sp-1);
}
.sb__file-btn {
  min-height: 32px;
  padding: 2px 8px;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
  box-shadow: var(--nm-raised-sm);
}

.sb__file-btn:active:not(:disabled) {
  box-shadow: var(--nm-inset-sm);
}
.sb__file-btn:disabled {
  opacity: 0.4;
  cursor: default;
}
.sb__file-btn--remove {
  color: var(--c-danger, #d4380d);
}

.sb__field {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.sb__field-label {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.sb__input {
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-sm);
  background: var(--c-bg);
  color: var(--c-text);
  font-family: inherit;
  font-size: var(--fs-sm);
}

.sb__block-title {
  margin: 0;
  font-size: var(--fs-md);
}

.sb__stage {
  margin: 0;
  font-weight: 600;
}

.sb__hint {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  line-height: 1.7;
}

/* v2.0.1：页/批细进度行。 */
.sb__detail {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  line-height: 1.7;
}

.sb__credits {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  padding: 5px 14px;
  border: 1px solid color-mix(in srgb, var(--c-accent) 45%, transparent);
  border-radius: 999px;
  background: color-mix(in srgb, var(--c-accent) 14%, transparent);
  color: var(--c-accent);
  font: inherit;
  cursor: pointer;
  transition: background 200ms ease, transform 200ms ease;
}

.sb__credits:hover {
  background: color-mix(in srgb, var(--c-accent) 24%, transparent);
  transform: translateY(-1px);
}

.sb__credits-num {
  font-size: var(--fs-lg);
  font-weight: 800;
  letter-spacing: 0.02em;
}

.sb__credits-label {
  font-size: var(--fs-xs);
  opacity: 0.85;
}

/* 等待类提示：中性色，不用告警红。排队不是错误，不该让用户以为出了故障。 */
.sb__waiting {
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border-left: 3px solid var(--c-border-strong);
  background: var(--c-bg-sunken);
  border-radius: var(--r-sm);
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  line-height: 1.8;
  box-shadow: var(--nm-inset-sm);
}

.sb__parts {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  font-size: var(--fs-xs);
}

.sb__part {
  display: flex;
  justify-content: space-between;
  gap: var(--sp-3);
}

.sb__part-state {
  color: var(--c-text-faint);
}

.sb__part-state.is-done {
  color: var(--c-success, var(--c-text));
}

.sb__notice-inline {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.sb__error {
  margin: 0;
  padding: var(--sp-3);
  border-radius: var(--r-sm);
  background: color-mix(in srgb, var(--c-danger) 12%, transparent);
  color: var(--c-danger);
  font-size: var(--fs-sm);
}

/* v2.0：取消确认弹窗。 */
.sb__cancel-text {
  margin: 0 0 var(--sp-4);
  font-size: var(--fs-sm);
  line-height: 1.8;
}

.sb__cancel-actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-3);
}

/* v2.0：平板/窄屏适配——额度条换行、按钮触控可达。 */
@media (max-width: 900px) {
  .sb__quota {
    flex-wrap: wrap;
    gap: var(--sp-3);
  }

  .sb__head {
    flex-wrap: wrap;
    gap: var(--sp-3);
  }

  .sb__cancel-actions .n-button {
    min-height: 40px;
  }
}

.sb__failed-text {
  margin: 0;
  font-size: var(--fs-sm);
  line-height: 1.8;
}

.sb__findings {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.sb__findings ul {
  margin: var(--sp-2) 0 0;
  padding-left: var(--sp-4);
}

.sb__block {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.sb__jobs {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.sb__job {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  font-size: var(--fs-sm);
}

.sb__job-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sb__job-meta {
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
}

.sb__guide {
  font-size: var(--fs-sm);
  line-height: 1.9;
  max-height: 70vh;
  overflow-y: auto;
}

.sb__guide h3 {
  margin: var(--sp-4) 0 var(--sp-1);
  font-size: var(--fs-md);
}

.sb__guide h3:first-child {
  margin-top: 0;
}

.sb__guide ol,
.sb__guide ul {
  margin: 0;
  padding-left: var(--sp-5);
}

.sb__guide p {
  margin: 0 0 var(--sp-2);
}
</style>
