<script setup lang="ts">
/**
 * 微项目校样编辑器。
 *
 * 标题、出处、知识点等常用字段用表单；三幕内容是有多种分支的 JSON 契约，
 * 保持可读的 JSON 编辑器并把校验交给服务端。这样新增步骤类型时，后台无需
 * 跟着复制一套校验规则。
 */
import { computed, defineAsyncComponent, ref } from "vue";

import {
  createPblMicro,
  updatePblMicro,
  validatePblMicro,
  type PblKnowledgeDraft,
  type PblMeta,
  type PblMicroPack,
  type PblSourceRow,
} from "@/api/adminPbl";
import { toApiError } from "@/api/client";

const props = defineProps<{
  meta: PblMeta;
  sources: PblSourceRow[];
  initial: PblMicroPack;
  microId?: string | null;
  blockers?: string[];
  warnings?: string[];
  origin?: string;
}>();
const emit = defineEmits<{
  saved: [payload: { id?: string; created: boolean; warnings: string[] }];
  cancel: [];
}>();

const raw = JSON.parse(JSON.stringify(props.initial)) as Partial<PblMicroPack>;
const text = (value: unknown): string => (typeof value === "string" ? value : "");
const list = <T,>(value: unknown): T[] => (Array.isArray(value) ? (value as T[]) : []);

const code = ref(text(raw.code));
const title = ref(text(raw.title));
const hook = ref(text(raw.hook));
const question = ref(text(raw.question));
const scenarioMd = ref(text(raw.scenario_md));
const subject = ref(text(raw.subject));
const dimension = ref(text(raw.dimension));
const difficulty = ref(text(raw.difficulty));
const lang = ref(text(raw.lang) || "zh");
const minutes = ref(Number.isFinite(Number(raw.minutes)) ? Number(raw.minutes) : 25);
const tagsText = ref(list<string>(raw.tags).join("，"));
const sourceCode = ref(text(raw.source?.code));
const sourceRef = ref(text(raw.source?.ref));
const demoMd = ref(text(raw.demo_md));
const knowledge = ref<PblKnowledgeDraft[]>(
  list<PblKnowledgeDraft>(raw.knowledge).map((k) => ({
    name: text(k?.name),
    brief: text(k?.brief),
    recall_q: text(k?.recall_q),
    recall_a: text(k?.recall_a),
  })),
);
const contentJson = ref(
  JSON.stringify(
    {
      thread: raw.thread ?? {},
      steps: list(raw.steps),
      delivery: raw.delivery ?? {},
    },
    null,
    2,
  ),
);

/** v3.9.0：有互动实验时才加载预览（它会拉模型目录并带上整套实验台）。 */
const PblSimPreview = defineAsyncComponent(() => import("./PblSimPreview.vue"));
/** v4.0.0：全部步骤的学生视图预览（新题型都在这里看）。 */
const PblStepPreview = defineAsyncComponent(() => import("./PblStepPreview.vue"));
const hasSim = computed(() => {
  try {
    const parsed = JSON.parse(contentJson.value) as { steps?: unknown };
    return Array.isArray(parsed?.steps) && parsed.steps.some((s) => (s as { kind?: unknown })?.kind === "sim");
  } catch {
    return false;
  }
});

const errors = ref<string[]>(props.blockers ?? []);
const warnings = ref<string[]>(props.warnings ?? []);
const notice = ref("");
const noticeKind = ref<"info" | "success" | "warning">("info");
const saving = ref(false);
const validating = ref(false);
const editing = computed(() => Boolean(props.microId));

const sourceOptions = computed(() => {
  const rows = props.sources.map((s) => ({
    value: s.code,
    label: `${s.title}（${s.code} · ${s.review_status === "approved" ? "已通过" : s.review_status === "pending" ? "待审核" : "已驳回"}）`,
  }));
  if (sourceCode.value && !rows.some((row) => row.value === sourceCode.value)) {
    rows.push({ value: sourceCode.value, label: `${sourceCode.value}（当前引用，未在列表找到）` });
  }
  return rows;
});

function tagList(): string[] {
  return [
    ...new Set(
      tagsText.value
        .split(/[,，\n]/)
        .map((tag) => tag.trim())
        .filter(Boolean)
        .map((tag) => tag.slice(0, 24)),
    ),
  ].slice(0, 8);
}

function buildPack(): PblMicroPack {
  let parsed: unknown;
  try {
    parsed = JSON.parse(contentJson.value);
  } catch (err) {
    throw new Error(`三幕内容 JSON 无法解析：${err instanceof Error ? err.message : "格式错误"}`);
  }
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("三幕内容 JSON 必须是一个对象，包含 thread、steps、delivery");
  }
  const content = parsed as { thread?: unknown; steps?: unknown; delivery?: unknown };
  return {
    code: code.value.trim(),
    title: title.value.trim(),
    hook: hook.value.trim(),
    question: question.value.trim(),
    scenario_md: scenarioMd.value.trim(),
    subject: subject.value.trim(),
    dimension: dimension.value,
    difficulty: difficulty.value,
    lang: lang.value,
    minutes: Number(minutes.value),
    tags: tagList(),
    source: { code: sourceCode.value.trim(), ref: sourceRef.value.trim() },
    knowledge: knowledge.value.map((k) => ({
      name: k.name.trim(),
      brief: k.brief.trim(),
      recall_q: k.recall_q.trim(),
      recall_a: k.recall_a.trim(),
    })),
    thread: (content.thread ?? {}) as Record<string, unknown>,
    steps: (Array.isArray(content.steps) ? content.steps : []) as Record<string, unknown>[],
    delivery: (content.delivery ?? {}) as Record<string, unknown>,
    demo_md: demoMd.value.trim(),
  };
}

function showReport(ok: boolean, nextErrors: string[], nextWarnings: string[]): void {
  errors.value = nextErrors;
  warnings.value = nextWarnings;
  noticeKind.value = ok ? "success" : "warning";
  notice.value = ok ? "校验通过。保存后仍需按流程人工审核，学生目前还看不到。" : "还没有通过校验，请按下面的条目修改。";
}

async function validate(): Promise<void> {
  if (validating.value) return;
  validating.value = true;
  notice.value = "";
  try {
    const report = await validatePblMicro(buildPack());
    showReport(report.ok, report.errors, report.warnings);
  } catch (err) {
    if (err instanceof SyntaxError || (err instanceof Error && err.message.startsWith("三幕内容"))) {
      errors.value = [err.message];
      noticeKind.value = "warning";
      notice.value = "三幕内容 JSON 还没有改对。";
    } else {
      errors.value = [toApiError(err).message];
      noticeKind.value = "warning";
      notice.value = "校验请求没有完成。";
    }
  } finally {
    validating.value = false;
  }
}

async function save(): Promise<void> {
  if (saving.value) return;
  saving.value = true;
  notice.value = "";
  let pack: PblMicroPack;
  try {
    pack = buildPack();
  } catch (err) {
    errors.value = [err instanceof Error ? err.message : "三幕内容 JSON 格式错误"];
    noticeKind.value = "warning";
    notice.value = "三幕内容 JSON 还没有改对，未发送保存。";
    saving.value = false;
    return;
  }
  try {
    const report = await validatePblMicro(pack);
    errors.value = report.errors;
    warnings.value = report.warnings;
    if (!report.ok) {
      noticeKind.value = "warning";
      notice.value = "校验没有通过，已停止保存；下面列出了要改的地方。";
      return;
    }
    const result = props.microId
      ? await updatePblMicro(props.microId, pack)
      : await createPblMicro(pack);
    if (!result.ok) {
      errors.value = result.errors;
      warnings.value = result.warnings;
      noticeKind.value = "warning";
      notice.value = "服务端没有接受这次保存。";
      return;
    }
    emit("saved", {
      id: result.id ?? props.microId ?? undefined,
      created: !props.microId,
      warnings: result.warnings,
    });
  } catch (err) {
    const message = err instanceof Error && err.message.startsWith("三幕内容") ? err.message : toApiError(err).message;
    errors.value = [message];
    noticeKind.value = "warning";
    notice.value = "保存没有完成，当前编辑还在本页。";
  } finally {
    saving.value = false;
  }
}

function addKnowledge(): void {
  if (knowledge.value.length >= 2) return;
  knowledge.value.push({ name: "", brief: "", recall_q: "", recall_a: "" });
}

function removeKnowledge(index: number): void {
  if (knowledge.value.length <= 1) return;
  knowledge.value.splice(index, 1);
}
</script>

<template>
  <section class="pblx-panel" data-test="pbl-editor" aria-labelledby="pbl-editor-title">
    <div class="pblx-panel__head">
      <div>
        <h2 id="pbl-editor-title">{{ editing ? `校样：${title || code || "未命名微项目"}` : "新建微项目" }}</h2>
        <p>
          带 <span aria-hidden="true">*</span> 的内容由服务端校验。新增和改动都要经过人工审核才能发布。
          <span v-if="origin" class="pblx-mono"> 来源：{{ origin }}</span>
        </p>
      </div>
      <span class="pblx-badge" :class="editing ? 'pblx-badge--info' : 'pblx-badge--project'">
        {{ editing ? "编辑已有微项目" : "新建 · 保存后进入待审核" }}
      </span>
    </div>

    <div v-if="errors.length" class="pblx-notice pblx-notice--error" role="alert" data-test="pbl-editor-errors">
      <strong>还需要处理：</strong>
      <ul class="pblx-issues">
        <li v-for="item in errors" :key="item">{{ item }}</li>
      </ul>
    </div>
    <div v-if="warnings.length" class="pblx-notice pblx-notice--warning" role="status" data-test="pbl-editor-warnings">
      <strong>提醒（不阻止保存）：</strong>
      <ul class="pblx-issues">
        <li v-for="item in warnings" :key="item">{{ item }}</li>
      </ul>
    </div>
    <p v-if="notice" class="pblx-notice" :class="`pblx-notice--${noticeKind}`" role="status" data-test="pbl-editor-notice">
      {{ notice }}
    </p>

    <details class="pblx-details" open>
      <summary>基本信息与出处</summary>
      <div class="pblx-details__body pblx-form-grid">
        <div class="pblx-field">
          <label for="pbl-ed-code">项目编码 code *</label>
          <input
            id="pbl-ed-code"
            v-model="code"
            class="pblx-input pblx-mono"
            data-test="pbl-editor-code"
            :disabled="editing"
            placeholder="例如 price-elasticity"
            autocomplete="off"
          />
          <span class="pblx-field__help">
            {{ editing ? "code 是学习记录与路径的引用键，保存后不能改。" : "小写字母、数字、短横线，3–64 位。" }}
          </span>
        </div>
        <div class="pblx-field">
          <label for="pbl-ed-title">标题 *</label>
          <input id="pbl-ed-title" v-model="title" class="pblx-input" data-test="pbl-editor-title" maxlength="120" />
        </div>
        <div class="pblx-field pblx-span-2">
          <label for="pbl-ed-hook">一句话钩子</label>
          <input id="pbl-ed-hook" v-model="hook" class="pblx-input" data-test="pbl-editor-hook" maxlength="200" />
        </div>
        <div class="pblx-field pblx-span-2">
          <label for="pbl-ed-question">核心问题 *</label>
          <input id="pbl-ed-question" v-model="question" class="pblx-input" data-test="pbl-editor-question" maxlength="300" />
        </div>
        <div class="pblx-field">
          <label for="pbl-ed-subject">学科 *</label>
          <input
            id="pbl-ed-subject"
            v-model="subject"
            class="pblx-input"
            data-test="pbl-editor-subject"
            list="pbl-subject-options"
            placeholder="可选已有学科，也可输入新工科学科"
            maxlength="32"
          />
          <datalist id="pbl-subject-options">
            <option v-for="item in meta.subjects" :key="item" :value="item" />
          </datalist>
        </div>
        <div class="pblx-field">
          <label for="pbl-ed-dimension">能力维度 *</label>
          <select id="pbl-ed-dimension" v-model="dimension" class="pblx-select" data-test="pbl-editor-dimension">
            <option value="" disabled>请选择</option>
            <option v-for="item in meta.dimensions" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
        </div>
        <div class="pblx-field">
          <label for="pbl-ed-difficulty">难度 *</label>
          <select id="pbl-ed-difficulty" v-model="difficulty" class="pblx-select" data-test="pbl-editor-difficulty">
            <option value="" disabled>请选择</option>
            <option v-for="item in meta.difficulties" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
        </div>
        <div class="pblx-field">
          <label for="pbl-ed-lang">语言 *</label>
          <select id="pbl-ed-lang" v-model="lang" class="pblx-select" data-test="pbl-editor-lang">
            <option v-for="item in meta.langs" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
        </div>
        <div class="pblx-field">
          <label for="pbl-ed-minutes">建议时长（分钟）*</label>
          <input
            id="pbl-ed-minutes"
            v-model.number="minutes"
            class="pblx-input"
            data-test="pbl-editor-minutes"
            type="number"
            min="5"
            max="30"
            step="1"
          />
          <span class="pblx-field__help">认知负荷硬顶 30 分钟。</span>
        </div>
        <div class="pblx-field">
          <label for="pbl-ed-tags">标签</label>
          <input
            id="pbl-ed-tags"
            v-model="tagsText"
            class="pblx-input"
            data-test="pbl-editor-tags"
            placeholder="用逗号分隔，最多 8 个"
          />
        </div>
        <div class="pblx-field">
          <label for="pbl-ed-source">内容源</label>
          <select id="pbl-ed-source" v-model="sourceCode" class="pblx-select" data-test="pbl-editor-source">
            <option value="">不绑定（可以保存，但不能发布）</option>
            <option v-for="item in sourceOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
          <span class="pblx-field__help">发布前必须绑定一个审核通过、带官方链接的来源。</span>
        </div>
        <div class="pblx-field">
          <label for="pbl-ed-source-ref">出处说明</label>
          <input
            id="pbl-ed-source-ref"
            v-model="sourceRef"
            class="pblx-input"
            data-test="pbl-editor-source-ref"
            placeholder="例如 2023 年 C 题（题目事实，情境已改写）"
            maxlength="200"
          />
        </div>
      </div>
    </details>

    <details class="pblx-details" open>
      <summary>知识点（1–2 个）</summary>
      <div class="pblx-details__body pblx-stack">
        <article v-for="(item, index) in knowledge" :key="index" class="pblx-card pblx-card--quiet">
          <div class="pblx-section-title">
            <h3>知识点 {{ index + 1 }}</h3>
            <button
              type="button"
              class="pblx-btn pblx-btn--ghost pblx-btn--small"
              :disabled="knowledge.length <= 1"
              :data-test="`pbl-editor-remove-knowledge-${index}`"
              @click="removeKnowledge(index)"
            >
              移除此知识点
            </button>
          </div>
          <div class="pblx-form-grid">
            <div class="pblx-field pblx-span-2">
              <label :for="`pbl-ed-k-name-${index}`">知识点名称 *</label>
              <input
                :id="`pbl-ed-k-name-${index}`"
                v-model="item.name"
                class="pblx-input"
                :data-test="`pbl-editor-knowledge-name-${index}`"
                maxlength="80"
              />
            </div>
            <div class="pblx-field pblx-span-2">
              <label :for="`pbl-ed-k-brief-${index}`">一句话说明 *（发布闸门要求）</label>
              <textarea
                :id="`pbl-ed-k-brief-${index}`"
                v-model="item.brief"
                class="pblx-textarea"
                :data-test="`pbl-editor-knowledge-brief-${index}`"
                rows="2"
              />
            </div>
            <div class="pblx-field">
              <label :for="`pbl-ed-k-q-${index}`">复习问答 · 问题 *（发布闸门要求）</label>
              <textarea
                :id="`pbl-ed-k-q-${index}`"
                v-model="item.recall_q"
                class="pblx-textarea"
                :data-test="`pbl-editor-knowledge-q-${index}`"
                rows="2"
              />
            </div>
            <div class="pblx-field">
              <label :for="`pbl-ed-k-a-${index}`">复习问答 · 参考答案 *（发布闸门要求）</label>
              <textarea
                :id="`pbl-ed-k-a-${index}`"
                v-model="item.recall_a"
                class="pblx-textarea"
                :data-test="`pbl-editor-knowledge-a-${index}`"
                rows="2"
              />
            </div>
          </div>
        </article>
        <div>
          <button
            type="button"
            class="pblx-btn pblx-btn--small"
            :disabled="knowledge.length >= 2"
            data-test="pbl-editor-add-knowledge"
            @click="addKnowledge"
          >
            ＋ 再加一个知识点
          </button>
          <span class="pblx-hint" style="margin-left: 8px">每个微项目最多两个，避免认知过载。</span>
        </div>
      </div>
    </details>

    <details class="pblx-details" open>
      <summary>情境文字（学生第一幕读到）</summary>
      <div class="pblx-details__body pblx-stack">
        <div class="pblx-field">
          <label for="pbl-ed-scenario">改写后的情境 Markdown *</label>
          <textarea
            id="pbl-ed-scenario"
            v-model="scenarioMd"
            class="pblx-textarea pblx-textarea--code"
            data-test="pbl-editor-scenario"
            rows="10"
            placeholder="只写改写后的场景，不贴原题全文；公式可用 $...$。"
          />
          <span class="pblx-field__help">{{ scenarioMd.length }} 字；建议 700 字内，一页读完。</span>
        </div>
      </div>
    </details>

    <details class="pblx-details" open>
      <summary>三幕内容 JSON（理思路 · 落子 · 交付）</summary>
      <div class="pblx-details__body pblx-stack">
        <p class="pblx-notice pblx-notice--warning">
          这里包含答案与判定依据，只存在于管理后台。顶层三个键：
          <code>thread</code>（卡片、顺序、干扰项）、<code>steps</code>（步骤）、
          <code>delivery</code>（交付句关键词与参考说法）。保存前先点“校验”，服务端会逐项说明哪里不合契约。
        </p>
        <div class="pblx-field">
          <label for="pbl-ed-content">三幕内容 JSON *</label>
          <textarea
            id="pbl-ed-content"
            v-model="contentJson"
            class="pblx-textarea pblx-textarea--code"
            data-test="pbl-editor-content"
            rows="24"
            spellcheck="false"
            aria-describedby="pbl-ed-content-help"
          />
          <span id="pbl-ed-content-help" class="pblx-field__help">
            保留 JSON 双引号；公式反斜杠需写成两个。可直接从 AI 拆解草稿或“导入与导出”模板复制结构。
          </span>
        </div>
      </div>
    </details>

    <details v-if="hasSim" class="pblx-details" open data-test="pbl-editor-sim-preview">
      <summary>互动实验预览</summary>
      <div class="pblx-details__body">
        <PblSimPreview :content-json="contentJson" />
      </div>
    </details>

    <details class="pblx-details" data-test="pbl-editor-step-preview">
      <summary>全部步骤预览（学生视图，含分镜动画、先算再验、诊断、预测、写公式、拟合）</summary>
      <div class="pblx-details__body">
        <PblStepPreview :build="buildPack" />
      </div>
    </details>

    <details class="pblx-details">
      <summary>付费示范原文（选填，学生解锁 L4 后才可见）</summary>
      <div class="pblx-details__body">
        <div class="pblx-field">
          <label for="pbl-ed-demo">相似题示范 Markdown</label>
          <textarea
            id="pbl-ed-demo"
            v-model="demoMd"
            class="pblx-textarea pblx-textarea--code"
            data-test="pbl-editor-demo"
            rows="8"
            placeholder="没有示范就留空；不要在这里抄原题或论文全文。"
          />
        </div>
      </div>
    </details>

    <div class="pblx-card pblx-actions" style="position: sticky; bottom: 0; z-index: 2">
      <button
        type="button"
        class="pblx-btn pblx-btn--primary"
        :disabled="saving || validating"
        data-test="pbl-editor-save"
        @click="save"
      >
        {{ saving ? "正在保存…" : "校验并保存" }}
      </button>
      <button
        type="button"
        class="pblx-btn"
        :disabled="saving || validating"
        data-test="pbl-editor-validate"
        @click="validate"
      >
        {{ validating ? "正在校验…" : "只校验，不保存" }}
      </button>
      <button type="button" class="pblx-btn pblx-btn--ghost" :disabled="saving" data-test="pbl-editor-cancel" @click="emit('cancel')">
        返回列表
      </button>
      <span class="pblx-hint" style="margin-left: auto">未保存的修改只留在本页，离开前请先保存。</span>
    </div>
  </section>
</template>
