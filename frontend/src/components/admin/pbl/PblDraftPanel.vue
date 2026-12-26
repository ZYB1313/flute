<script setup lang="ts">
/**
 * AI 卡点拆解：输入的是题目事实，不是原题全文。模型产物只当作草稿，
 * 不存数据库、不自动发布；操作员必须打开校样改写并审核。
 */
import { computed, ref } from "vue";

import { generatePblDrafts, type PblDraftItem, type PblMeta } from "@/api/adminPbl";
import { toApiError } from "@/api/client";

defineProps<{ meta: PblMeta }>();
const emit = defineEmits<{ edit: [pack: PblDraftItem["pack"]]; changed: [] }>();

const brief = ref("");
const count = ref(2);
const sourceCode = ref("");
const sourceRef = ref("");
/** v3.9.0：engineering 出带互动实验（sim）的工程类草稿，模型只能用已注册的仿真模型。 */
const domain = ref<"math" | "engineering">("math");
const generating = ref(false);
const error = ref("");
const reason = ref("");
const items = ref<PblDraftItem[]>([]);
const generated = ref(false);

const briefLength = computed(() => brief.value.trim().length);
const disabledReason = computed(() => {
  if (briefLength.value < 30) return "至少写 30 字，说清真实问题、对象和想问什么（不要粘贴原题全文）。";
  return "";
});

async function generate(): Promise<void> {
  if (generating.value) return;
  error.value = "";
  reason.value = "";
  if (disabledReason.value) {
    error.value = disabledReason.value;
    return;
  }
  generating.value = true;
  generated.value = false;
  items.value = [];
  try {
    const data = await generatePblDrafts({
      brief: brief.value.trim(),
      count: count.value,
      source_code: sourceCode.value.trim() || undefined,
      source_ref: sourceRef.value.trim() || undefined,
      ...(domain.value === "engineering" ? { domain: "engineering" as const } : {}),
    });
    items.value = data.items;
    reason.value = data.reason;
    generated.value = true;
    emit("changed");
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    generating.value = false;
  }
}

function edit(item: PblDraftItem): void {
  // item 来自响应式列表；JSON 克隆同时去掉 Proxy，保证编辑器拿到独立草稿。
  emit("edit", JSON.parse(JSON.stringify(item.pack)) as PblDraftItem["pack"]);
}
</script>

<template>
  <div class="pblx-panel" data-test="pbl-draft-panel">
    <div class="pblx-panel__head">
      <div>
        <h2>AI 拆解草稿</h2>
        <p>
          给一道真实问题的“事实摘要”，让 AI 先拆出可改编的卡点候选。这里只出草稿：
          不自动入库、不自动发布，也不替代你的改写、验算和版权判断。
        </p>
      </div>
      <span class="pblx-badge pblx-badge--wait">需要已配置可用的 AI 通道</span>
    </div>

    <div class="pblx-notice pblx-notice--warning">
      <strong>只写题目事实，不贴原题全文或获奖论文。</strong>
      例如：某年某题要解决什么、变量和约束是什么、你会怎样换人物和数据。生成后仍须换皮改写、补齐知识点复习问答和每一步提示。
    </div>

    <form class="pblx-card pblx-stack" @submit.prevent="generate">
      <div class="pblx-field">
        <label for="pbl-draft-brief">题目事实摘要 *（30–6000 字）</label>
        <textarea
          id="pbl-draft-brief"
          v-model="brief"
          class="pblx-textarea"
          data-test="pbl-draft-brief"
          rows="7"
          maxlength="6000"
          placeholder="描述真实问题的目标、已知条件、约束与数据，不要粘贴原题全文。"
        />
        <span class="pblx-field__help" :style="{ color: briefLength > 0 && briefLength < 30 ? 'var(--c-warning)' : undefined }">
          {{ briefLength }} / 6000 字{{ briefLength > 0 && briefLength < 30 ? `，还差 ${30 - briefLength} 字` : "" }}
        </span>
      </div>
      <div class="pblx-field">
        <label for="pbl-draft-domain">草稿类型</label>
        <select id="pbl-draft-domain" v-model="domain" class="pblx-select" data-test="pbl-draft-domain">
          <option value="math">数学类（选择、数值、公式等题型）</option>
          <option value="engineering">工程类 · 互动实验（机器人等，含 sim 实验步）</option>
        </select>
        <span v-if="domain === 'engineering'" class="pblx-field__help">
          AI 只能使用已注册的仿真模型；每个实验的参考参数会在校验时由服务器复算，做不出来的草稿会标红。
        </span>
      </div>
      <div class="pblx-form-grid pblx-form-grid--three">
        <div class="pblx-field">
          <label for="pbl-draft-count">生成几个卡点草稿</label>
          <select id="pbl-draft-count" v-model.number="count" class="pblx-select" data-test="pbl-draft-count">
            <option :value="1">1 个</option>
            <option :value="2">2 个</option>
            <option :value="3">3 个</option>
          </select>
        </div>
        <div class="pblx-field">
          <label for="pbl-draft-source">来源编码（选填）</label>
          <input id="pbl-draft-source" v-model="sourceCode" class="pblx-input pblx-mono" data-test="pbl-draft-source" maxlength="64" placeholder="先在内容源登记，例如 cumcm-2024-c" />
        </div>
        <div class="pblx-field">
          <label for="pbl-draft-ref">出处说明（选填）</label>
          <input id="pbl-draft-ref" v-model="sourceRef" class="pblx-input" data-test="pbl-draft-ref" maxlength="200" placeholder="例如 2024 年 C 题" />
        </div>
      </div>
      <div class="pblx-actions">
        <button type="submit" class="pblx-btn pblx-btn--primary" :disabled="generating || briefLength < 30" data-test="pbl-draft-generate">
          {{ generating ? "正在拆解，可能稍等一会儿…" : "生成卡点草稿" }}
        </button>
        <span class="pblx-hint">调用会进入审计；只在内存里返回，不自动保存。</span>
      </div>
    </form>

    <p v-if="error" class="pblx-notice pblx-notice--error" role="alert" data-test="pbl-draft-error">{{ error }}</p>
    <p v-if="reason" class="pblx-notice pblx-notice--warning" role="status" data-test="pbl-draft-reason">{{ reason }}</p>

    <div v-if="generating" class="pblx-loading" role="status">
      <span class="pblx-spinner" aria-hidden="true" />AI 正在读问题、拆卡点并自检结构…
    </div>
    <div v-else-if="generated && items.length === 0" class="pblx-empty" data-test="pbl-draft-empty">
      <strong>这次没有生成可用草稿</strong>
      <span>可以收窄问题、减少数量，检查 AI 通道后再试。也可以直接在“微项目”里新建。</span>
    </div>
    <section v-else-if="items.length" class="pblx-stack" aria-live="polite">
      <div class="pblx-section-title">
        <h3>本次生成的草稿</h3>
        <span class="pblx-muted">{{ items.length }} 个 · 都还没有入库</span>
      </div>
      <article v-for="(item, index) in items" :key="`${index}-${item.pack.code}`" class="pblx-record" data-test="pbl-draft-item">
        <div class="pblx-record__top">
          <div style="min-width: 0">
            <h4 class="pblx-record__title">{{ item.pack.title || "（未命名草稿）" }}</h4>
            <div class="pblx-record__meta">
              <span class="pblx-mono">{{ item.pack.code }}</span>
              <span>{{ item.pack.subject }} · {{ item.pack.minutes }} 分钟</span>
              <span class="pblx-badge" :class="item.errors.length ? 'pblx-badge--bad' : 'pblx-badge--wait'">
                {{ item.errors.length ? `${item.errors.length} 项待修正` : "结构预检通过，仍待人工审核" }}
              </span>
            </div>
          </div>
          <button type="button" class="pblx-btn pblx-btn--primary pblx-btn--small" :data-test="`pbl-draft-edit-${index}`" @click="edit(item)">
            打开校样编辑
          </button>
        </div>
        <div v-if="item.pack.knowledge?.length" class="pblx-tag-list" style="margin-top: 12px">
          <span v-for="k in item.pack.knowledge" :key="k.name" class="pblx-badge pblx-badge--project">{{ k.name }}</span>
        </div>
        <ul v-if="item.errors.length" class="pblx-notice pblx-notice--error pblx-issues" style="margin-top: 12px">
          <li v-for="msg in item.errors" :key="msg">{{ msg }}</li>
        </ul>
        <ul v-if="item.warnings.length" class="pblx-notice pblx-notice--warning pblx-issues" style="margin-top: 12px">
          <li v-for="msg in item.warnings" :key="msg">{{ msg }}</li>
        </ul>
        <p class="pblx-footer-note">
          “打开校样编辑”只会把这一个草稿带进编辑器；点“保存”才会入库并进入待审核。
        </p>
      </article>
    </section>
  </div>
</template>
