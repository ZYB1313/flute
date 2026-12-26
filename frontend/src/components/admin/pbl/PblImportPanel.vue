<script setup lang="ts">
/**
 * 导入与导出：先干跑，读完每一项报告，再把同一份内容写入。
 * 新内容与被改动的已发布内容都会回到待审核；写入不等于上架。
 */
import { computed, ref } from "vue";

import {
  exportPblPack,
  getPblTemplate,
  importPblPack,
  installPblStarter,
  type PblImportItem,
  type PblImportReport,
  type PblMeta,
} from "@/api/adminPbl";
import { toApiError } from "@/api/client";

const props = defineProps<{ meta: PblMeta }>();
const emit = defineEmits<{ changed: [] }>();

const text = ref("");
const update = ref(false);
const busy = ref<"" | "template" | "export" | "dry" | "write" | "starter" | "robotics" | "robotics_v2">("");
const report = ref<PblImportReport | null>(null);
const error = ref("");
const flash = ref("");
const starterConfirm = ref(false);
const dryText = ref("");
const downloaded = ref(false);

const parsed = computed<unknown>(() => {
  try {
    return JSON.parse(text.value);
  } catch {
    return null;
  }
});
const canWrite = computed(
  () => Boolean(report.value?.dry_run && dryText.value === text.value) && !busy.value,
);
const summaryLabels: { key: PblImportItem["result"]; label: string }[] = [
  { key: "created", label: "新建" },
  { key: "updated", label: "更新" },
  { key: "unchanged", label: "未变化" },
  { key: "skipped", label: "跳过" },
  { key: "invalid", label: "不合格" },
];
const resultLabels: Record<PblImportItem["result"], string> = {
  created: "新建",
  updated: "更新",
  unchanged: "未变化",
  skipped: "跳过",
  invalid: "不合格",
};
const kindLabels: Record<PblImportItem["kind"], string> = { source: "来源", micro: "微项目", path: "路径" };

const formatHint = computed(() => `当前格式：${props.meta.format}（也接受微项目数组或单个微项目对象）`);

function resultBadge(result: PblImportItem["result"]): string {
  if (result === "created") return "pblx-badge pblx-badge--ok";
  if (result === "updated") return "pblx-badge pblx-badge--info";
  if (result === "invalid") return "pblx-badge pblx-badge--bad";
  if (result === "skipped") return "pblx-badge pblx-badge--wait";
  return "pblx-badge";
}

function resetReport(): void {
  report.value = null;
  dryText.value = "";
  error.value = "";
  flash.value = "";
  downloaded.value = false;
}

async function fillTemplate(): Promise<void> {
  if (busy.value) return;
  busy.value = "template";
  error.value = "";
  flash.value = "";
  try {
    const pack = await getPblTemplate();
    text.value = JSON.stringify({ format: props.meta.format, ...pack }, null, 2);
    resetReport();
    flash.value = "已填入内置模板。务必改写题面、情境、知识点与答案，再走校验和审核。";
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = "";
  }
}

async function loadExport(): Promise<void> {
  if (busy.value) return;
  busy.value = "export";
  error.value = "";
  flash.value = "";
  try {
    const pack = await exportPblPack();
    text.value = JSON.stringify(pack, null, 2);
    resetReport();
    flash.value = "已载入全库导出，可复制备份，或修改后按新内容包导入。";
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = "";
  }
}

function parseOrReportError(): unknown | null {
  try {
    return JSON.parse(text.value);
  } catch (err) {
    error.value = `JSON 无法解析：${err instanceof Error ? err.message : "格式错误"}`;
    return null;
  }
}

async function dryRun(): Promise<void> {
  if (busy.value) return;
  error.value = "";
  flash.value = "";
  const payload = parseOrReportError();
  if (payload === null) return;
  busy.value = "dry";
  try {
    const result = await importPblPack({ payload, dry_run: true, update: update.value });
    report.value = result;
    dryText.value = text.value;
    downloaded.value = false;
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = "";
  }
}

async function write(): Promise<void> {
  if (!canWrite.value || busy.value) return;
  error.value = "";
  flash.value = "";
  const payload = parseOrReportError();
  if (payload === null) return;
  busy.value = "write";
  try {
    const result = await importPblPack({ payload, dry_run: false, update: update.value });
    report.value = result;
    dryText.value = "";
    flash.value = "内容包已写入。新建和发生改动的微项目都在待审核，需在“微项目”里逐项通过后才会发布。";
    emit("changed");
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = "";
  }
}

/** v3.9.0：机器人互动课单独装载，二次确认状态与起步包分开。 */
const roboticsConfirm = ref(false);
/** v4.0.0：深化课（PID、弹道各三节）。 */
const deepConfirm = ref(false);

async function installStarter(pack: "starter" | "robotics" | "robotics_v2" = "starter"): Promise<void> {
  if (busy.value) return;
  const confirm = pack === "starter" ? starterConfirm : pack === "robotics" ? roboticsConfirm : deepConfirm;
  if (!confirm.value) {
    confirm.value = true;
    return;
  }
  confirm.value = false;
  busy.value = pack;
  error.value = "";
  flash.value = "";
  try {
    const result = await installPblStarter(pack);
    report.value = result;
    dryText.value = "";
    flash.value =
      pack === "starter"
        ? "已装载内置起步包。已有的 code 不会被覆盖；新增内容仍需审核。"
        : pack === "robotics"
          ? "已装载机器人互动课（8 节 + 2 条路径）。已有的 code 不会被覆盖；内容源与微项目仍需审核后发布。"
          : "已装载机器人深化课（6 节 + 2 条新路径，两条老路径改为引用新课）。新课仍需审核后发布。";
    emit("changed");
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = "";
  }
}

async function readFile(event: Event): Promise<void> {
  const input = event.currentTarget as HTMLInputElement | null;
  const file = input?.files?.[0];
  if (input) input.value = "";
  if (!file) return;
  error.value = "";
  try {
    text.value = await file.text();
    resetReport();
    flash.value = `已读取 ${file.name}，请先干跑校验。`;
  } catch (err) {
    error.value = `读取文件失败：${err instanceof Error ? err.message : "未知错误"}`;
  }
}

function downloadJson(): void {
  const payload = parseOrReportError();
  if (payload === null) return;
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `flute-pbl-${new Date().toISOString().slice(0, 10)}.json`;
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
  downloaded.value = true;
}
</script>

<template>
  <div class="pblx-panel" data-test="pbl-import-panel">
    <div class="pblx-panel__head">
      <div>
        <h2>导入与导出</h2>
        <p>
          适合批量加内容、从模板起步和备份全库。写入前先干跑；每项独立判定，坏的那一项不会拖垮其余项。
          导入不是发布，学生端仍只看见已审核通过的内容。
        </p>
      </div>
      <div class="pblx-actions">
        <button type="button" class="pblx-btn" :disabled="Boolean(busy)" data-test="pbl-import-template" @click="fillTemplate">
          {{ busy === "template" ? "正在读取…" : "填入示例模板" }}
        </button>
        <button type="button" class="pblx-btn" :disabled="Boolean(busy)" data-test="pbl-export-load" @click="loadExport">
          {{ busy === "export" ? "正在导出…" : "导出全库 JSON" }}
        </button>
      </div>
    </div>

    <p v-if="flash" class="pblx-notice pblx-notice--success" role="status" data-test="pbl-import-flash">{{ flash }}</p>
    <p v-if="error" class="pblx-notice pblx-notice--error" role="alert" data-test="pbl-import-error">{{ error }}</p>

    <section class="pblx-card pblx-card--accent">
      <div class="pblx-form-grid">
        <div class="pblx-field pblx-span-2">
          <label for="pbl-import-text">内容包 JSON</label>
          <textarea
            id="pbl-import-text"
            v-model="text"
            class="pblx-textarea pblx-textarea--code"
            data-test="pbl-import-text"
            rows="16"
            spellcheck="false"
            :placeholder="'粘贴 flute-pbl/1 内容包，或点右上角“填入示例模板”。'"
            @input="resetReport"
          />
          <span class="pblx-field__help">{{ formatHint }}。一次最多 200 项；sources / micros / paths 均为数组。</span>
        </div>
        <div class="pblx-actions pblx-span-2">
          <label class="pblx-btn pblx-btn--small" style="cursor: pointer">
            从 .json 文件读取
            <input type="file" accept=".json,application/json" hidden data-test="pbl-import-file" @change="readFile" />
          </label>
          <button type="button" class="pblx-btn pblx-btn--small" data-test="pbl-import-download" :disabled="!parsed" @click="downloadJson">
            下载当前 JSON
          </button>
          <span v-if="downloaded" class="pblx-hint">已开始下载。</span>
          <label class="pblx-check" style="margin-left: auto">
            <input v-model="update" type="checkbox" data-test="pbl-import-update" @change="resetReport" />
            同 code 覆盖已有内容（改过的内容会回到待审核）
          </label>
        </div>
        <div class="pblx-actions pblx-span-2">
          <button type="button" class="pblx-btn" :disabled="Boolean(busy) || !text.trim()" data-test="pbl-import-dry" @click="dryRun">
            {{ busy === "dry" ? "正在干跑…" : "① 只校验（干跑，不写库）" }}
          </button>
          <button type="button" class="pblx-btn pblx-btn--primary" :disabled="!canWrite || Boolean(busy)" data-test="pbl-import-write" @click="write">
            {{ busy === "write" ? "正在写入…" : "② 确认写入数据库" }}
          </button>
          <span v-if="!report && text.trim()" class="pblx-hint">先干跑，看过报告后才能写入。</span>
        </div>
      </div>
    </section>

    <section v-if="report" class="pblx-stack" aria-live="polite">
      <div class="pblx-section-title">
        <h3>{{ report.dry_run ? "干跑报告 · 还没有写入任何内容" : "写入结果" }}</h3>
        <span class="pblx-badge" :class="report.dry_run ? 'pblx-badge--info' : 'pblx-badge--ok'">
          {{ report.dry_run ? "仅校验" : "已处理" }}
        </span>
      </div>
      <div class="pblx-metrics" data-test="pbl-import-summary">
        <div v-for="item in summaryLabels" :key="item.key" class="pblx-metric" style="padding: var(--sp-3)">
          <span class="pblx-muted">{{ item.label }}</span>
          <strong class="pblx-mono" style="font-size: 26px">{{ report.summary[item.key] ?? 0 }}</strong>
        </div>
      </div>
      <div v-if="report.items.length === 0" class="pblx-empty">内容包里没有可检查的条目。</div>
      <ul v-else class="pblx-records" data-test="pbl-import-items">
        <li v-for="(item, index) in report.items" :key="`${index}-${item.kind}-${item.code}`" class="pblx-record" data-test="pbl-import-item">
          <div class="pblx-record__top">
            <div style="min-width: 0">
              <h4 class="pblx-record__title">{{ item.title || item.code || "（未命名条目）" }}</h4>
              <div class="pblx-record__meta">
                <span class="pblx-badge" :class="resultBadge(item.result)">{{ resultLabels[item.result] }}</span>
                <span>{{ kindLabels[item.kind] }}</span>
                <span class="pblx-mono">{{ item.code }}</span>
              </div>
            </div>
          </div>
          <ul v-if="item.errors.length" class="pblx-notice pblx-notice--error pblx-issues" style="margin-top: 12px">
            <li v-for="msg in item.errors" :key="msg">{{ msg }}</li>
          </ul>
          <ul v-if="item.warnings.length" class="pblx-notice pblx-notice--warning pblx-issues" style="margin-top: 12px">
            <li v-for="msg in item.warnings" :key="msg">{{ msg }}</li>
          </ul>
        </li>
      </ul>
    </section>

    <section class="pblx-card pblx-card--quiet">
      <div class="pblx-section-title">
        <h3>内置起步内容包</h3>
        <span class="pblx-muted">空库初始化用；不会覆盖已有 code</span>
      </div>
      <p class="pblx-muted">
        把随仓库发布的首批微项目与来源登记进库，来源和微项目都先进入待审核。适合第一次部署，
        日常新增内容请优先用上面的内容包或逐个新建。
      </p>
      <div class="pblx-actions">
        <button
          type="button"
          class="pblx-btn"
          :class="starterConfirm ? 'pblx-btn--danger' : ''"
          :disabled="Boolean(busy)"
          data-test="pbl-install-starter"
          @click="installStarter('starter')"
        >
          {{ busy === "starter" ? "正在装载…" : starterConfirm ? "再点一次确认装载（不会覆盖已有内容）" : "装载内置起步包" }}
        </button>
        <button v-if="starterConfirm" type="button" class="pblx-btn pblx-btn--ghost" @click="starterConfirm = false">取消</button>
      </div>
    </section>

    <section class="pblx-card pblx-card--quiet" data-test="pbl-robotics-pack">
      <div class="pblx-section-title">
        <h3>机器人互动课</h3>
        <span class="pblx-muted">v3.9.0 · 8 节互动实验课 + 2 条路径；不会覆盖已有 code</span>
      </div>
      <p class="pblx-muted">
        以机器人竞赛中的真实技术问题为背景：云台 PID、摩擦轮射速、弹道补偿、装甲板测距、预测射击、
        麦轮底盘、功率限制、小陀螺。每节都有学生亲手调参的互动实验，判题由服务器复算。
        装载后请先审核内容源与微项目，再发布。
      </p>
      <div class="pblx-actions">
        <button
          type="button"
          class="pblx-btn"
          :class="roboticsConfirm ? 'pblx-btn--danger' : ''"
          :disabled="Boolean(busy)"
          data-test="pbl-install-robotics"
          @click="installStarter('robotics')"
        >
          {{ busy === "robotics" ? "正在装载…" : roboticsConfirm ? "再点一次确认装载" : "装载机器人互动课" }}
        </button>
        <button v-if="roboticsConfirm" type="button" class="pblx-btn pblx-btn--ghost" @click="roboticsConfirm = false">取消</button>
      </div>
      <p class="pblx-hint">
        <strong>深化课（v4.0）</strong>：云台 PID 与弹道补偿各拆成「看懂 → 算出 → 实战」三节，含分镜动画、先算再验、
        故障诊断、先猜再验、写公式、拟合数据。请先装载上面的机器人互动课。
      </p>
      <div class="pblx-actions">
        <button
          type="button"
          class="pblx-btn"
          :class="deepConfirm ? 'pblx-btn--danger' : ''"
          :disabled="Boolean(busy)"
          data-test="pbl-install-robotics-v2"
          @click="installStarter('robotics_v2')"
        >
          {{ busy === "robotics_v2" ? "正在装载…" : deepConfirm ? "再点一次确认装载" : "装载机器人深化课" }}
        </button>
        <button v-if="deepConfirm" type="button" class="pblx-btn pblx-btn--ghost" @click="deepConfirm = false">取消</button>
      </div>
    </section>
  </div>
</template>
