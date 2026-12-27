<script setup lang="ts">
/**
 * 自建库试用锁落地页（v1.9 需求三）。
 *
 * 试用态点「自建库」进入这里（不是 toast）：展示自建库效果示意
 * （上传 PDF → 自动解析成你的专属知识库），主按钮「购买激活码解锁」，
 * 次按钮返回。后端同步：自建库全部接口对 trial 态返回 403 TRIAL_BLOCKED，
 * 本页只是表现层，真正的锁在后端。
 */
import { ref } from "vue";
import { NButton } from "naive-ui";
import { useRouter } from "vue-router";

import PurchaseFlow from "@/components/auth/PurchaseFlow.vue";
import CodeLookupCard from "@/components/common/CodeLookupCard.vue";
import { useAccessStore } from "@/stores/access";
import { useAuthStore } from "@/stores/auth";

const router = useRouter();
const auth = useAuthStore();
const access = useAccessStore();
const purchaseOpen = ref(false);

async function onCodeAcquired(code: string): Promise<void> {
  const ok = await auth.redeemCode(code);
  if (ok) {
    access.onActivated();
    void router.push({ name: "self-build" });
  }
}
function onActivated(): void {
  access.onActivated();
  void router.push({ name: "self-build" });
}
</script>

<template>
  <div class="sbl">
    <div class="sbl-card">
      <span class="sbl-lock" aria-hidden="true">
        <svg viewBox="0 0 24 24" width="40" height="40" fill="none">
          <rect x="5" y="10.5" width="14" height="9.5" rx="2" stroke="currentColor" stroke-width="1.8" />
          <path d="M8 10.5V8a4 4 0 0 1 8 0v2.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
        </svg>
      </span>
      <h2 class="sbl-title">自建库 · 激活后可用</h2>
      <p class="sbl-desc">
        上传你的 PDF 讲义/教材或 PPT（.pptx / .ppt，可多选按序合并），Flute 自动解析成你的专属知识库：
        章节树、全文搜索、关系图谱、AI 问答/命题/费曼全部就绪，仅自己可见。
      </p>
      <ol class="sbl-steps">
        <li>上传 PDF 或 PPT（可多选，按学习顺序整理成一个库）</li>
        <li>自动解析转写 + AI 整理成结构化知识库</li>
        <li>像官方知识库一样阅读、批注、测验、画图谱</li>
      </ol>
      <n-button type="primary" size="large" block data-test="sbl-buy" @click="purchaseOpen = true">
        购买激活码解锁
      </n-button>
      <n-button secondary size="large" block @click="router.back()">返回</n-button>
      <CodeLookupCard class="code-lookup" />
    </div>
    <PurchaseFlow v-model:open="purchaseOpen" :email="auth.user?.email ?? ''" force-afdian @acquired="onCodeAcquired" @activated="onActivated" />
  </div>
</template>

<style scoped>
.sbl { min-height: 100%; display: grid; place-items: center; padding: var(--sp-6) var(--sp-4); overflow-y: auto; }
.sbl-card {
  width: min(480px, 100%);
  padding: var(--sp-6);
  border-radius: 22px;
  background: var(--c-bg-elev);
  border: 1px solid var(--c-border);
  box-shadow: var(--shadow-1);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  text-align: center;
}
.sbl-lock { color: var(--c-warning, #b7791f); }
.sbl-title { margin: 0; font-size: var(--fs-lg); font-weight: 700; }
.sbl-desc { margin: 0; font-size: var(--fs-sm); color: var(--c-text-muted); line-height: 1.7; }
.sbl-steps {
  margin: 0;
  padding-left: var(--sp-5);
  text-align: left;
  font-size: var(--fs-sm);
  color: var(--c-text);
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}
.code-lookup { margin-top: var(--sp-2); text-align: left; }
</style>
