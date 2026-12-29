<script setup lang="ts">
/**
 * AI 课程工作室（v4.0.0）。三栏：
 *   左：对话（中文）+ 快捷指令 + 进度；
 *   中：大纲 / 内容块（情境、知识点、思路卡、每一步、交付），按修订高亮改动，可逐块取回上一版；
 *       修订时间线：对比、回退、分支；
 *   右：学生视图预览（每种题型都能点）+ 自检报告 + 模拟学生报告。
 * 模型调用在后台队列里跑，本页每 2 秒轮询进度。
 */
import { computed, onBeforeUnmount, onMounted, ref } from "vue";

import {
  branchStudio,
  confirmStudioOutline,
  createStudioSession,
  deleteStudio,
  editStudio,
  getStudioRevision,
  getStudioSession,
  importStudioPack,
  listStudioSessions,
  retryStudioOutline,
  revertStudio,
  saveStudio,
  sendStudioMessage,
  simulateStudioStudent,
  type PblMicroPack,
  type StudioSession,
  type StudioSessionRow,
} from "@/api/adminPbl";
import { toApiError } from "@/api/client";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";

import PblStepPreview from "./PblStepPreview.vue";

const emit = defineEmits<{ saved: [microId: string] }>();

const CHIPS = ["加一个动画讲解", "把第 2 步改成预测题", "降低难度", "加一道故障诊断", "加一个挑战步"];
const SOURCE: Record<string, string> = { ai: "AI", operator: "人工", repair: "自动修复", import: "导入" };
const STATUS: Record<string, string> = { outline: "待确认大纲", drafting: "生成中", ready: "可编辑", saved: "已保存" };

const rows = ref<StudioSessionRow[]>([]);
const current = ref<StudioSession | null>(null);
const previous = ref<PblMicroPack | null>(null);
const brief = ref("");
const input = ref("");
const outlineText = ref("");
const importText = ref("");
const error = ref("");
const notice = ref("");
const busyLocal = ref(false);
const compareN = ref<number | null>(null);
const comparePack = ref<PblMicroPack | null>(null);
let timer = 0;

const progress = computed(() => {
  const { done, total } = current.value?.progress ?? {};
  return total ? { done: done ?? 0, total, percent: Math.round(((done ?? 0) / total) * 100) } : null;
});
const busy = computed(() => busyLocal.value || !!current.value?.busy);
const pack = computed(() => current.value?.pack ?? null);
const studentReport = computed(
  () => [...(current.value?.messages ?? [])].reverse().find((m) => m.role === "student")?.content ?? "",
);

interface Block {
  path: string;
  label: string;
  value: unknown;
}

function blocksOf(p: PblMicroPack | null): Block[] {
  if (!p) return [];
  const raw = p as unknown as Record<string, unknown>;
  const out: Block[] = [
    { path: "/scenario_md", label: "情境", value: raw.scenario_md },
    { path: "/knowledge", label: "知识点", value: raw.knowledge },
    { path: "/thread", label: "思路卡", value: raw.thread },
  ];
  const steps = Array.isArray(raw.steps) ? (raw.steps as Record<string, unknown>[]) : [];
  steps.forEach((s, i) => {
    const kind = String(s.kind ?? "");
    const label = `第 ${i + 1} 步 · ${String(s.title ?? "")}（${kind}${kind === "explain" ? " 动画" : ""}）`;
    out.push({ path: `/steps/${i}`, label, value: s });
  });
  out.push({ path: "/delivery", label: "交付", value: raw.delivery });
  return out;
}

const blocks = computed(() => blocksOf(pack.value));
const changed = computed(() => {
  const before = blocksOf(previous.value);
  const map = new Map(before.map((b) => [b.path, JSON.stringify(b.value)]));
  return new Set(blocks.value.filter((b) => map.get(b.path) !== JSON.stringify(b.value)).map((b) => b.path));
});

async function run(fn: () => Promise<StudioSession | void>): Promise<void> {
  if (busyLocal.value) return;
  busyLocal.value = true;
  error.value = "";
  notice.value = "";
  try {
    const next = await fn();
    if (next) await adopt(next);
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busyLocal.value = false;
  }
}

async function adopt(next: StudioSession): Promise<void> {
  const prevN = current.value?.id === next.id ? current.value.current_revision : -1;
  current.value = next;
  if (next.status === "outline" && next.outline && Object.keys(next.outline).length) {
    outlineText.value = JSON.stringify(next.outline, null, 2);
  }
  if (next.current_revision !== prevN) {
    previous.value =
      next.current_revision > 1 ? (await getStudioRevision(next.id, next.current_revision - 1)).pack : null;
    comparePack.value = null;
    compareN.value = null;
  }
  schedule();
}

function schedule(): void {
  if (timer) window.clearTimeout(timer);
  if (!current.value?.busy) return;
  timer = window.setTimeout(async () => {
    if (!current.value) return;
    try {
      await adopt(await getStudioSession(current.value.id));
    } catch (err) {
      error.value = toApiError(err).message;
    }
  }, 2000);
}

async function refreshList(): Promise<void> {
  try {
    rows.value = (await listStudioSessions()).items;
  } catch (err) {
    error.value = toApiError(err).message;
  }
}

function open(id: string): Promise<void> {
  return run(() => getStudioSession(id));
}

function start(): Promise<void> {
  return run(async () => {
    const made = await createStudioSession(brief.value.trim());
    brief.value = "";
    await refreshList();
    return made;
  });
}

function importPack(): Promise<void> {
  return run(async () => {
    const parsed = JSON.parse(importText.value) as PblMicroPack;
    const made = await importStudioPack(parsed);
    importText.value = "";
    await refreshList();
    return made;
  });
}

function confirmOutline(): Promise<void> {
  return run(async () => {
    let outline: Record<string, unknown> | null = null;
    try {
      if (outlineText.value.trim()) outline = JSON.parse(outlineText.value) as Record<string, unknown>;
    } catch {
      throw new Error("大纲的 JSON 格式不对：检查一下是不是少了引号、逗号或括号");
    }
    return confirmStudioOutline(current.value!.id, outline);
  });
}

function send(text?: string): Promise<void> {
  const body = (text ?? input.value).trim();
  if (!body || !current.value) return Promise.resolve();
  return run(async () => {
    const next = await sendStudioMessage(current.value!.id, body);
    input.value = "";
    return next;
  });
}

function takeBack(path: string): Promise<void> {
  const n = (current.value?.current_revision ?? 1) - 1;
  if (n < 1) return Promise.resolve();
  return run(() => editStudio(current.value!.id, { block_from: n, block_path: path }));
}

async function compareWith(n: number): Promise<void> {
  if (!current.value) return;
  compareN.value = n;
  comparePack.value = (await getStudioRevision(current.value.id, n)).pack;
}

const compareBlocks = computed(() => {
  const old = new Map(blocksOf(comparePack.value).map((b) => [b.path, b]));
  return blocks.value
    .filter((b) => JSON.stringify(old.get(b.path)?.value) !== JSON.stringify(b.value))
    .map((b) => ({
      path: b.path,
      label: b.label,
      before: JSON.stringify(old.get(b.path)?.value ?? null, null, 1),
      after: JSON.stringify(b.value, null, 1),
    }));
});

function save(): Promise<void> {
  return run(async () => {
    const out = await saveStudio(current.value!.id);
    notice.value = "已保存为微项目并进入审核队列。可以到「微项目」页补充来源、标签后提交审核。";
    emit("saved", out.micro_id);
    await refreshList();
    return out.session;
  });
}

function remove(): Promise<void> {
  if (!current.value || !window.confirm("删除这个创作会话？保存过的微项目不受影响。")) return Promise.resolve();
  return run(async () => {
    await deleteStudio(current.value!.id);
    current.value = null;
    await refreshList();
  });
}

onMounted(refreshList);
onBeforeUnmount(() => {
  if (timer) window.clearTimeout(timer);
});
</script>

<template>
  <section class="studio" data-test="pbl-studio">
    <p v-if="error" class="pblx-notice pblx-notice--error" role="alert">{{ error }}</p>
    <p v-if="notice" class="pblx-notice pblx-notice--success" role="status">{{ notice }}</p>

    <!-- 会话列表与新建 -->
    <div v-if="!current" class="studio__home">
      <div class="studio__new">
        <h3>新建一节课</h3>
        <textarea
          v-model="brief"
          rows="4"
          maxlength="2000"
          placeholder="一句需求即可，例如：教大一学生理解麦轮底盘为什么能斜着走，要有动画、要让学生自己写出轮速公式。"
          data-test="pbl-studio-brief"
        />
        <button type="button" class="pblx-btn" :disabled="busy || brief.trim().length < 10" data-test="pbl-studio-start" @click="start">
          让 AI 先拟大纲
        </button>
        <details>
          <summary>或者导入一个已有的内容包（JSON）</summary>
          <textarea v-model="importText" rows="4" placeholder="粘贴微项目 JSON" />
          <button type="button" class="pblx-btn pblx-btn--ghost" :disabled="busy || !importText.trim()" @click="importPack">导入</button>
        </details>
      </div>
      <div class="studio__list">
        <h3>最近的创作</h3>
        <p v-if="!rows.length" class="pblx-muted">还没有。</p>
        <button v-for="r in rows" :key="r.id" type="button" class="studio__row" @click="open(r.id)">
          <strong>{{ r.title }}</strong>
          <span class="pblx-badge">{{ STATUS[r.status] ?? r.status }}</span>
          <small>第 {{ r.current_revision }} 版</small>
        </button>
      </div>
    </div>

    <div v-else class="studio__grid">
      <!-- 左：对话 -->
      <aside class="studio__col studio__chat" aria-label="对话">
        <header class="studio__head">
          <button type="button" class="pblx-btn pblx-btn--ghost" @click="current = null">← 返回</button>
          <strong>{{ current.title }}</strong>
          <span class="pblx-badge">{{ STATUS[current.status] }}</span>
        </header>
        <ol class="studio__msgs">
          <li v-for="(m, k) in current.messages" :key="k" :class="`studio__msg studio__msg--${m.role}`">
            <small>{{ { user: "你", assistant: "AI", system: "系统", student: "模拟学生" }[m.role] }}{{ m.revision_n ? ` · 第 ${m.revision_n} 版` : "" }}</small>
            <AiMarkdown :text="m.content" />
          </li>
        </ol>
        <div v-if="current.busy" class="studio__progress" role="status" data-test="pbl-studio-progress">
          <span class="studio__pulse" aria-hidden="true" />
          <span>{{ current.progress.text || "AI 正在处理…" }}</span>
          <div v-if="progress" class="studio__bar" aria-hidden="true">
            <i v-for="k in progress.total" :key="k" :class="{ 'is-done': k <= progress.done, 'is-now': k === progress.done + 1 }" />
          </div>
          <small v-if="progress">写好一部分就保存一部分，可以离开这个页面，稍后再回来看。</small>
        </div>
        <div v-if="current.status !== 'outline'" class="studio__chips">
          <button v-for="c in CHIPS" :key="c" type="button" class="pblx-btn pblx-btn--ghost" :disabled="busy" @click="send(c)">
            {{ c }}
          </button>
        </div>
        <form v-if="current.status !== 'outline'" class="studio__input" @submit.prevent="send()">
          <textarea v-model="input" rows="3" maxlength="1000" placeholder="说说要怎么改…" data-test="pbl-studio-input" />
          <button type="submit" class="pblx-btn" :disabled="busy || !input.trim()" data-test="pbl-studio-send">发送</button>
        </form>
      </aside>

      <!-- 中：大纲 / 内容块 / 时间线 -->
      <main class="studio__col" aria-label="课程结构">
        <template v-if="current.status === 'outline'">
          <h3>大纲（可以直接改 JSON）</h3>
          <textarea v-model="outlineText" class="studio__code" rows="18" data-test="pbl-studio-outline" />
          <div class="pblx-actions">
            <button type="button" class="pblx-btn" :disabled="busy || !outlineText.trim()" data-test="pbl-studio-confirm" @click="confirmOutline">
              确认大纲，写全文
            </button>
            <button type="button" class="pblx-btn pblx-btn--ghost" :disabled="busy" @click="run(() => retryStudioOutline(current!.id))">
              重新拟大纲
            </button>
          </div>
        </template>
        <template v-else-if="pack">
          <h3>内容块 <small class="pblx-muted">（高亮 = 这一版改过）</small></h3>
          <details
            v-for="b in blocks"
            :key="b.path"
            class="studio__block"
            :class="{ 'studio__block--changed': changed.has(b.path) }"
            :data-test="`pbl-studio-block-${b.path.replace(/\//g, '_')}`"
          >
            <summary>
              {{ b.label }}
              <button
                v-if="changed.has(b.path) && current.current_revision > 1"
                type="button"
                class="pblx-btn pblx-btn--ghost studio__mini"
                :disabled="busy"
                @click.prevent="takeBack(b.path)"
              >
                取回上一版这块
              </button>
            </summary>
            <pre class="studio__code">{{ JSON.stringify(b.value, null, 1) }}</pre>
          </details>
          <h3>修订时间线</h3>
          <ol class="studio__timeline" data-test="pbl-studio-timeline">
            <li v-for="r in [...current.revisions].reverse()" :key="r.n" :class="{ 'is-current': r.n === current.current_revision }">
              <strong>第 {{ r.n }} 版</strong>
              <span class="pblx-badge">{{ SOURCE[r.source] }}</span>
              <span :class="r.ok ? 'studio__ok' : 'studio__bad'">{{ r.ok ? "自检通过" : `${r.errors} 处错误` }}</span>
              <small>{{ r.note }}</small>
              <span v-if="r.n !== current.current_revision" class="studio__acts">
                <button type="button" class="pblx-btn pblx-btn--ghost studio__mini" @click="compareWith(r.n)">对比</button>
                <button type="button" class="pblx-btn pblx-btn--ghost studio__mini" :disabled="busy" @click="run(() => revertStudio(current!.id, r.n))">回退</button>
                <button type="button" class="pblx-btn pblx-btn--ghost studio__mini" :disabled="busy" @click="run(() => branchStudio(current!.id, r.n))">分支</button>
              </span>
            </li>
          </ol>
          <section v-if="comparePack" class="studio__compare" data-test="pbl-studio-compare">
            <h4>第 {{ compareN }} 版 → 当前第 {{ current.current_revision }} 版</h4>
            <p v-if="!compareBlocks.length" class="pblx-muted">两版没有区别。</p>
            <div v-for="c in compareBlocks" :key="c.path" class="studio__diff">
              <strong>{{ c.label }}</strong>
              <div class="studio__sides">
                <pre class="studio__code">{{ c.before }}</pre>
                <pre class="studio__code">{{ c.after }}</pre>
              </div>
            </div>
          </section>
        </template>
        <p v-else class="pblx-muted">等 AI 写出第一版…</p>
      </main>

      <!-- 右：预览 + 自检 + 模拟学生 -->
      <aside class="studio__col" aria-label="学生视图预览">
        <h3>自检</h3>
        <template v-if="current.report">
          <p :class="current.report.ok ? 'studio__ok' : 'studio__bad'" data-test="pbl-studio-report">
            {{ current.report.ok ? "零错误，可以保存。" : `${current.report.errors.length} 处错误（AI 已自动修复最多 2 轮）` }}
          </p>
          <ul v-if="current.report.errors.length" class="studio__errs">
            <li v-for="e in current.report.errors" :key="e">{{ e }}</li>
          </ul>
          <ul v-if="current.report.warnings.length" class="studio__warns">
            <li v-for="w in current.report.warnings" :key="w">{{ w }}</li>
          </ul>
        </template>
        <div class="pblx-actions">
          <button type="button" class="pblx-btn" :disabled="busy || !current.report?.ok" data-test="pbl-studio-save" @click="save">
            保存为微项目
          </button>
          <button type="button" class="pblx-btn pblx-btn--ghost" :disabled="busy || !pack" @click="run(() => simulateStudioStudent(current!.id))">
            模拟学生试做
          </button>
          <button type="button" class="pblx-btn pblx-btn--ghost" :disabled="busy" @click="remove">删除</button>
        </div>
        <details v-if="studentReport" open class="studio__student" data-test="pbl-studio-student">
          <summary>模拟学生的报告</summary>
          <AiMarkdown :text="studentReport" />
        </details>
        <h3>学生视图</h3>
        <PblStepPreview v-if="pack" :key="`${current.id}-${current.current_revision}`" auto :build="() => pack!" />
        <p v-else class="pblx-muted">全文写好后，这里会自动显示学生看到的每一步。</p>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.studio__home {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 20px;
}
.studio__new,
.studio__list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.studio__new textarea,
.studio__input textarea,
.studio__code {
  width: 100%;
  padding: 8px;
  border: 1px solid transparent;
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-size: var(--fs-sm);
  box-shadow: var(--nm-inset-sm);
}
.studio__code {
  font-family: var(--font-mono, monospace);
  font-size: 12px;
  white-space: pre-wrap;
  max-height: 340px;
  overflow: auto;
}
.studio__row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  text-align: left;
  cursor: pointer;
  box-shadow: var(--nm-raised);
}
.studio__grid {
  display: grid;
  grid-template-columns: minmax(240px, 0.9fr) minmax(0, 1.2fr) minmax(0, 1.3fr);
  gap: 14px;
  align-items: start;
}
.studio__col {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}
.studio__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.studio__msgs {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 520px;
  margin: 0;
  padding: 0;
  overflow: auto;
  list-style: none;
}
.studio__msg {
  padding: 6px 8px;
  border-radius: var(--r-sm);
  background: var(--c-bg-sunken);
  font-size: var(--fs-sm);
  box-shadow: var(--nm-inset-sm);
}
.studio__msg--user {
  background: var(--c-bg-elev);
  border: 1px solid var(--nm-edge);
  box-shadow: var(--nm-raised);
}
.studio__msg--student {
  border-left: 3px solid var(--c-project);
}
.studio__progress {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 8px;
  align-items: center;
  padding: 10px 12px;
  border-radius: var(--r-md);
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: var(--fs-sm);
}
.studio__progress small,
.studio__bar {
  grid-column: 1 / -1;
}
.studio__progress small {
  color: var(--c-text-muted);
}
.studio__pulse {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: currentcolor;
  animation: studio-pulse 1.2s ease-in-out infinite;
}
.studio__bar {
  display: flex;
  gap: 4px;
}
.studio__bar i {
  flex: 1;
  height: 5px;
  border-radius: 3px;
  background: var(--c-border-strong);
  transition: background 300ms ease;
}
.studio__bar .is-done {
  background: var(--c-accent);
}
.studio__bar .is-now {
  background: var(--c-accent);
  animation: studio-pulse 1.2s ease-in-out infinite;
}
@keyframes studio-pulse {
  50% {
    opacity: 0.3;
  }
}
@media (prefers-reduced-motion: reduce) {
  .studio__pulse,
  .studio__bar .is-now {
    animation: none;
  }
}
.studio__chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.studio__input {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.studio__block {
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  padding: 6px 8px;
}
.studio__block--changed {
  border-color: var(--c-accent);
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}
.studio__mini {
  padding: 2px 8px;
  font-size: var(--fs-xs);
}
.studio__timeline {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
  font-size: var(--fs-sm);
}
.studio__timeline li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.studio__timeline li.is-current {
  font-weight: 600;
}
.studio__acts {
  display: inline-flex;
  gap: 4px;
}
.studio__ok {
  color: var(--c-success);
}
.studio__bad {
  color: var(--c-danger);
}
.studio__errs,
.studio__warns {
  margin: 0;
  padding-left: 18px;
  font-size: var(--fs-xs);
}
.studio__warns {
  color: var(--c-text-muted);
}
.studio__sides {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
}
@media (max-width: 1100px) {
  .studio__grid,
  .studio__home {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
